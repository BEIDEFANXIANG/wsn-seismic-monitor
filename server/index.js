// 应用服务入口：静态资源 + REST API + SSE 推送
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { HOST, PORT, PY_PORT, ROOT, WEB_DIR } from './config.js';
import { close as closeDb, dbReady } from './db.js';
import { liveBridgeState, startLiveBridge } from './live.js';
import { probeHealth } from './python.js';
import * as compute from './routes/compute.js';
import * as data from './routes/data.js';
import * as live from './routes/live.js';
import { ApiError, createRouter } from './router.js';
import { addClient, startHeartbeat } from './sse.js';
import { serveStatic } from './static.js';

const router = createRouter();

router.get('/api/health', () => compute.health());
router.get('/api/meta', () => data.meta());
router.get('/api/events', (c) => data.events(c));
router.get('/api/stats/summary', () => data.summary());
router.get('/api/stats/gr', () => data.gr());
router.get('/api/stats/mt', () => data.mt());
router.get('/api/topology', () => data.topology());
router.get('/api/predict', (c) => data.predict(c));
router.get('/api/anomaly', (c) => data.anomaly(c));
router.get('/api/warnings/recent', () => compute.recentWarnings());
router.post('/api/simulate/warning', (c) => compute.simulateWarning(c));
router.post('/api/analysis/refresh', (c) => compute.refresh(c));
router.get('/api/live/status', () => live.status());
router.post('/api/live/start', (c) => live.start(c));
router.post('/api/live/stop', () => live.stop());
router.get('/api/live/feed', (c) => live.feed(c));
router.get('/api/live/timeline', (c) => live.timeline(c));
router.get('/api/decision', () => live.decision());

export function sendJson(res, status, payload) {
  const raw = JSON.stringify(payload);
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Content-Length': Buffer.byteLength(raw),
    'Cache-Control': 'no-store',
  });
  res.end(raw);
}

function readBody(req, limit = 1_000_000) {
  return new Promise((resolve, reject) => {
    let size = 0;
    const chunks = [];
    req.on('data', (c) => {
      size += c.length;
      if (size > limit) { reject(new ApiError(413, 'too_large', '请求体过大')); req.destroy(); return; }
      chunks.push(c);
    });
    req.on('end', () => {
      if (!chunks.length) return resolve(null);
      try { resolve(JSON.parse(Buffer.concat(chunks).toString('utf8'))); }
      catch { reject(new ApiError(400, 'bad_json', 'JSON 解析失败')); }
    });
    req.on('error', reject);
  });
}

async function handleApi(req, res, url) {
  const route = router.match(req.method, url.pathname);
  if (!route) {
    sendJson(res, 404, { ok: false, error: { code: 'not_found', message: `未知接口 ${url.pathname}` } });
    return;
  }
  try {
    const body = req.method === 'POST' ? await readBody(req) : null;
    const out = await route({ req, res, query: url.searchParams, body: body || {} });
    sendJson(res, 200, { ok: true, data: out });
  } catch (e) {
    const status = e instanceof ApiError ? e.status : 500;
    if (status >= 500) console.error('[api]', url.pathname, e.message);
    sendJson(res, status, {
      ok: false,
      error: { code: e.code || 'internal', message: e.message || '服务器内部错误' },
    });
  }
}

export async function handler(req, res) {
  const url = new URL(req.url, `http://${req.headers.host || 'localhost'}`);
  if (url.pathname === '/api/stream') { addClient(res); return; }
  if (url.pathname.startsWith('/api/')) { await handleApi(req, res, url); return; }
  if (serveStatic(req, res, url.pathname)) return;
  if (url.pathname === '/favicon.ico') { res.writeHead(204); res.end(); return; }
  res.writeHead(404, { 'Content-Type': 'text/html; charset=utf-8' });
  res.end('<h1>404</h1><p>资源不存在。请访问 <a href="/">/</a></p>');
}

export function createApp() {
  return http.createServer((req, res) => {
    handler(req, res).catch((e) => {
      console.error('[fatal]', e);
      try { sendJson(res, 500, { ok: false, error: { code: 'internal', message: String(e) } }); } catch { /* ignore */ }
    });
  });
}

export async function start(preferred = PORT, tries = 10, exclude = new Set()) {
  const server = createApp();
  for (let i = 0; i < tries; i += 1) {
    const tryPort = preferred + i;
    if (exclude.has(tryPort)) continue;      // 绝不占用计算服务的端口
    try {
      await new Promise((resolve, reject) => {
        const onError = (err) => { server.removeListener('listening', onOk); reject(err); };
        const onOk = () => { server.removeListener('error', onError); resolve(); };
        server.once('error', onError);
        server.once('listening', onOk);
        server.listen(tryPort, HOST);
      });
      return { server, port: tryPort };
    } catch (e) {
      if (e.code !== 'EADDRINUSE') throw e;
      console.warn(`端口 ${tryPort} 被占用，尝试 ${tryPort + 1}`);
    }
  }
  throw new Error(`端口 ${preferred}~${preferred + tries} 均被占用`);
}

function parentAlive(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch (e) {
    return e.code !== 'ESRCH';      // 只有 ESRCH（进程不存在）才判死；EPERM 等视为存活
  }
}

/** 父进程（终端 / 会话 / 任务包装器）退出后自动关闭，释放端口。 */
function watchParent(server) {
  if ((process.env.EXIT_WITH_PARENT ?? '1') === '0') return;
  const ppid = process.ppid;
  if (!parentAlive(ppid)) return;   // 启动时父进程就不可见 → 不启用看门狗
  let misses = 0;
  const timer = setInterval(() => {
    if (parentAlive(ppid)) { misses = 0; return; }
    misses += 1;
    if (misses < 2) return;          // 连续两次判定才动作，避免误杀
    clearInterval(timer);
    console.log('\n[watch] 父进程已退出，关闭 Node 服务（释放端口）');
    server.close(() => { closeDb(); process.exit(0); });
    setTimeout(() => process.exit(0), 1500).unref?.();
  }, 5000);
  timer.unref?.();
}

async function main() {
  startHeartbeat();
  startLiveBridge();
  if (!dbReady()) {
    console.error('数据库不存在：请先执行  npm run bootstrap  （生成目录 / 训练模型 / WSN 仿真）');
  }
  const { server, port } = await start(PORT, 10, new Set([PY_PORT]));
  if (port === PY_PORT) {
    console.error(`Web 端口与计算服务端口相同（${port}），请调整 PORT 或 PY_PORT`);
    process.exit(1);
  }
  watchParent(server);
  const url = `http://${HOST}:${port}`;
  fs.writeFileSync(path.join(ROOT, 'runtime.json'),
    JSON.stringify({ url, port, web_dir: WEB_DIR, started_at: new Date().toISOString() }, null, 2));

  console.log('');
  console.log('  宜宾 WSN 地震监测预警平台 · 原型');
  console.log('  ──────────────────────────────────────');
  console.log(`  大屏地址   ${url}`);
  console.log(`  数据文件   ${dbReady() ? 'data/app.db' : '(缺失，请先 bootstrap)'}`);
  console.log('');
  compute.probePython().then((r) => {
    if (r.ready) console.log('  Python 计算服务：已连接');
    else console.log('  Python 计算服务：未连接（预警模拟不可用，其余功能正常）');
  });

  // 每 15 s 轻量探活：Python 恢复后自动关闭熔断，徽标状态也随之更新
  setInterval(async () => {
    const r = await probeHealth();
    compute.setPythonReady(r.ok, r.ok ? r.info : r.error);
  }, 15000).unref?.();

  const shutdown = () => {
    console.log('\n正在关闭服务…');
    server.close(() => { closeDb(); process.exit(0); });
    setTimeout(() => process.exit(0), 3000).unref();
  };
  process.on('SIGINT', shutdown);
  process.on('SIGTERM', shutdown);
}

const isMain = process.argv[1] && path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url));
if (isMain) {
  main().catch((e) => { console.error(e); process.exit(1); });
}
