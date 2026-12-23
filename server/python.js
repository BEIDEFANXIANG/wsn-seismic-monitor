// Python 计算服务客户端：HTTP 优先，失败可降级为命令行文件桥接
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { PY_BASE, PY_BRIDGE, PY_TIMEOUT, PYTHON, ROOT } from './config.js';

const state = { failures: 0, openedAt: 0, nextProbeAt: 0, lastError: null, ok: null, latency: null };
const BREAK_MS = 5000;      // 熔断后每 5 s 放行一次探测，Python 一恢复就能自动接上
const MAX_FAIL = 3;

const CLI_MAP = {
  '/health': 'health',
  '/catalog': 'catalog',
  '/stats/summary': 'summary',
  '/stats/gr': 'gr',
  '/stats/mt': 'mt',
  '/predict': 'predict',
  '/anomaly': 'anomaly',
  '/topology': 'topology',
  '/model': 'model',
  '/simulate/warning': 'simulate',
};

export function pyState() {
  const open = shouldBreak();
  return {
    ok: state.ok,
    latency_ms: state.latency,
    last_error: state.lastError,
    breaker_open: open,
    retry_in_s: open ? Math.max(0, Math.ceil((state.nextProbeAt - Date.now()) / 1000)) : 0,
    target: PY_BASE,
    failures: state.failures,
    bridge: PY_BRIDGE,
  };
}

function shouldBreak() {
  return state.failures >= MAX_FAIL && Date.now() < state.nextProbeAt;
}

function noteOk(ms) {
  state.ok = true;
  state.latency = ms;
  state.failures = 0;
  state.openedAt = 0;
  state.nextProbeAt = 0;
  state.lastError = null;
}

function noteFail(err) {
  state.ok = false;
  state.failures += 1;
  state.lastError = String(err && err.message ? err.message : err).slice(0, 300);
  if (state.failures >= MAX_FAIL) state.nextProbeAt = Date.now() + BREAK_MS;
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

async function httpCall(apiPath, { method = 'GET', body = null, query = '', timeoutMs = PY_TIMEOUT } = {}) {
  const url = PY_BASE + apiPath + (query ? `?${query}` : '');
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetch(url, {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: body ? JSON.stringify(body) : undefined,
      signal: ctrl.signal,
    });
    const text = await res.text();
    let json;
    try { json = JSON.parse(text); } catch {
      if (/<html|<h1>|<body/i.test(text)) {
        throw new Error(
          `目标地址 ${PY_BASE} 返回的是网页而不是计算服务（HTTP ${res.status}）；`
          + '该端口很可能被另一个 Web 实例（如本项目的 Node）占用');
      }
      throw new Error(`Python 返回非 JSON（${res.status}）：${text.slice(0, 120)}`);
    }
    if (!json.ok) {
      throw Object.assign(new Error(json.error?.message || 'Python 计算失败'), {
        code: json.error?.code || 'py_error',
      });
    }
    return json.data;
  } catch (e) {
    if (e.name === 'AbortError') {
      throw new Error(`请求超时（${timeoutMs} ms）：${apiPath}`);
    }
    const code = e.cause?.code || '';
    if (code === 'ECONNREFUSED' || e.message === 'fetch failed') {
      throw new Error(`无法连接计算服务 ${PY_BASE}（${code || '连接被拒绝'}）`);
    }
    throw e;
  } finally {
    clearTimeout(timer);
  }
}

function cliCall(apiPath, { body = null, query = '' } = {}) {
  const cmd = CLI_MAP[apiPath];
  if (!cmd) throw new Error(`CLI 桥接不支持路径 ${apiPath}`);
  const dir = path.join(os.tmpdir(), 'wsn-py-bridge');
  fs.mkdirSync(dir, { recursive: true });
  const out = path.join(dir, `out-${process.pid}-${Date.now()}.json`);
  const argsObj = { ...(body || {}) };
  if (query) {
    for (const [k, v] of new URLSearchParams(query)) argsObj[k] = v;
  }
  const r = spawnSync(PYTHON, ['py/cli.py', cmd, '--args', JSON.stringify(argsObj), '--out', out],
    { cwd: ROOT, stdio: 'ignore', timeout: PY_TIMEOUT * 3, windowsHide: true });
  if (r.error) throw new Error(`CLI 桥接失败: ${r.error.message}`);
  if (!fs.existsSync(out)) throw new Error(`CLI 桥接未产出结果（exit=${r.status}）`);
  const json = JSON.parse(fs.readFileSync(out, 'utf8'));
  fs.unlinkSync(out);
  if (!json.ok) throw Object.assign(new Error(json.error?.message || 'CLI 计算失败'), { code: 'py_cli' });
  return json.data;
}

/**
 * 调用 Python 计算服务。
 * @param {string} apiPath 形如 '/predict'
 */
export async function pyCall(apiPath, opts = {}) {
  if (PY_BRIDGE === 'cli') {
    const t0 = Date.now();
    try {
      const data = cliCall(apiPath, opts);
      noteOk(Date.now() - t0);
      return data;
    } catch (e) {
      noteFail(e);
      throw e;
    }
  }
  if (shouldBreak()) {
    const wait = Math.max(1, Math.ceil((state.nextProbeAt - Date.now()) / 1000));
    throw Object.assign(new Error(
      `计算服务正在熔断重试（约 ${wait} s 后自动放行）。目标地址 ${PY_BASE}；`
      + `最近错误：${state.lastError || '连接失败'}`), {
      code: 'py_breaker',
      retryIn: wait,
    });
  }
  const attempts = 3;
  let lastErr;
  for (let i = 0; i < attempts; i += 1) {
    const t0 = Date.now();
    try {
      const data = await httpCall(apiPath, opts);
      noteOk(Date.now() - t0);
      return data;
    } catch (e) {
      lastErr = e;
      if (i < attempts - 1) await sleep(200 * (i + 1));
    }
  }
  noteFail(lastErr);
  // 最终降级尝试：CLI 桥接（若已安装 Python 且数据库可用）
  if (CLI_MAP[apiPath]) {
    try {
      const data = cliCall(apiPath, opts);
      noteOk(0);
      return data;
    } catch { /* 忽略，抛出 HTTP 错误 */ }
  }
  throw Object.assign(new Error(`Python 服务不可用：${lastErr.message}`), { code: 'py_unreachable' });
}

export async function waitForPython(maxWaitMs = 20000) {
  const t0 = Date.now();
  while (Date.now() - t0 < maxWaitMs) {
    try {
      const d = await httpCall('/health', {});
      noteOk(0);
      return { ready: true, health: d };
    } catch (e) {
      if (PY_BRIDGE === 'cli') {
        try { cliCall('/health', {}); noteOk(0); return { ready: true, health: { mode: 'cli' } }; }
        catch { /* 继续重试 */ }
      }
      await sleep(700);
    }
  }
  return { ready: false, error: state.lastError };
}

/** 轻量探活：成功即关闭熔断，失败只更新状态，不计入熔断计数。 */
export async function probeHealth(timeoutMs = 2500) {
  try {
    const data = await httpCall('/health', { timeoutMs });
    noteOk(0);
    return { ok: true, info: data };
  } catch (e) {
    state.ok = false;
    state.lastError = String(e && e.message ? e.message : e).slice(0, 300);
    return { ok: false, error: state.lastError };
  }
}
