// 计算类接口：转发给 Python 服务，并统一降级语义
import { all, get } from '../db.js';
import { liveBridgeState } from '../live.js';
import { pyCall, pyState, waitForPython } from '../python.js';
import { ApiError } from '../router.js';
import { broadcast, clientCount } from '../sse.js';

let pythonReady = false;
let pythonInfo = null;

export function setPythonReady(ready, info) {
  pythonReady = ready;
  pythonInfo = info || null;
}

export async function health() {
  const py = pyState();
  let dbInfo = { ok: false };
  try {
    const ev = get('SELECT COUNT(*) AS n FROM events');
    const st = get('SELECT COUNT(*) AS n FROM stations');
    dbInfo = { ok: true, events: ev.n, stations: st.n };
  } catch (e) {
    dbInfo = { ok: false, error: e.message };
  }
  const ok = dbInfo.ok && (pythonReady || py.ok);
  return {
    status: ok ? 'ok' : 'degraded',
    python: { ready: pythonReady, ...py, info: pythonInfo },
    db: dbInfo,
    live: liveBridgeState(),
    sse_clients: clientCount(),
    uptime_s: Math.round(process.uptime()),
  };
}

export async function simulateWarning(ctx) {
  const eventId = ctx.body?.event_id ?? null;
  let data;
  try {
    data = await pyCall('/simulate/warning', { method: 'POST', body: { event_id: eventId } });
  } catch (e) {
    throw new ApiError(503, 'py_unavailable',
      `预警计算服务不可用：${e.message}。请确认 Python 服务已启动（npm run py）`);
  }
  // 记录到最近事件表（只读库不能写，因此放在内存缓存）
  recent.unshift({ at: new Date().toISOString(), level: data.level, event: data.event,
    latency_ms: data.latency_ms?.total, countdown: data.cities?.[0]?.countdown_s });
  if (recent.length > 20) recent.pop();
  broadcast('warning', data);
  return data;
}

const recent = [];

export function recentWarnings() {
  return { items: recent.slice(0, 10) };
}

export async function refresh(ctx) {
  const stage = ctx.body?.stage || 'wsn';
  try {
    const data = await pyCall('/analysis/refresh', {
      method: 'POST',
      body: { stage, rounds: ctx.body?.rounds, epochs: ctx.body?.epochs },
    });
    broadcast('refresh', { stage, at: new Date().toISOString() });
    return data;
  } catch (e) {
    throw new ApiError(503, 'py_unavailable', `重算失败：${e.message}`);
  }
}

export async function probePython() {
  const r = await waitForPython(15000);
  setPythonReady(r.ready, r.health || r.error);
  return r;
}

export function counts() {
  const ev = get('SELECT COUNT(*) AS n FROM events');
  const st = get('SELECT COUNT(*) AS n FROM stations');
  return { events: ev.n, stations: st.n, anomalies: all('SELECT COUNT(*) AS n FROM anomaly_scores WHERE is_anomaly=1')[0]?.n ?? 0 };
}
