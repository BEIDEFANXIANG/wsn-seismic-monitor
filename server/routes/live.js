// 实时仿真控制接口：转发到 Python 的 /live/*
import { pyCall } from '../python.js';
import { ApiError, num } from '../router.js';

function wrap(e) {
  return new ApiError(503, 'py_unavailable',
    `实时仿真不可用：${e.message}。请确认 Python 计算服务已启动`);
}

export async function status() {
  try {
    return await pyCall('/live/status');
  } catch (e) {
    throw wrap(e);
  }
}

export async function start(ctx) {
  const scenario = ctx.body?.scenario || 'aftershock2019';
  const speed = num({ get: (k) => (ctx.body?.[k] ?? null) }, 'speed', 1800,
    { min: 1, max: 7200 });
  try {
    return await pyCall('/live/start', { method: 'POST', body: { scenario, speed } });
  } catch (e) {
    throw wrap(e);
  }
}

export async function stop() {
  try {
    return await pyCall('/live/stop', { method: 'POST', body: {} });
  } catch (e) {
    throw wrap(e);
  }
}

export async function feed(ctx) {
  const since = Number(ctx.query.get('since') || 0);
  const limit = Number(ctx.query.get('limit') || 100);
  try {
    return await pyCall('/live/feed', {
      query: `since=${Math.max(0, since | 0)}&limit=${Math.min(400, Math.max(1, limit | 0))}`,
    });
  } catch (e) {
    throw wrap(e);
  }
}

/** 已释放的场景事件（仿真已发生），供前端 M-T 图与事件地图 */
export async function timeline(ctx) {
  const after = Math.max(0, Number(ctx.query.get('after') || 0) | 0);
  const limit = Math.min(5000, Math.max(1, Number(ctx.query.get('limit') || 3000) | 0));
  try {
    return await pyCall('/live/timeline', { query: `after=${after}&limit=${limit}` });
  } catch (e) {
    throw wrap(e);
  }
}

/** 综合决策状态（T07）：状态机、原因码、证据链 */
export async function decision() {
  try {
    return await pyCall('/decision');
  } catch (e) {
    throw new ApiError(503, 'py_unavailable',
      `决策状态不可用：${e.message}。请确认 Python 计算服务已启动`);
  }
}
