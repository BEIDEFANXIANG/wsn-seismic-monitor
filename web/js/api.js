// 后端 API 客户端
const BASE = '';

async function request(path, opts = {}) {
  const res = await fetch(BASE + path, {
    headers: { 'Content-Type': 'application/json' },
    ...opts,
  });
  let json;
  try { json = await res.json(); } catch {
    throw new Error(`接口返回非 JSON（${res.status}）`);
  }
  if (!json.ok) {
    const msg = json.error?.message || `请求失败（${res.status}）`;
    const err = new Error(msg);
    err.code = json.error?.code;
    err.status = res.status;
    throw err;
  }
  return json.data;
}

export const api = {
  health: () => request('/api/health'),
  meta: () => request('/api/meta'),
  events: (q = '') => request(`/api/events${q}`),
  significant: () => request('/api/events?min_mag=4&limit=200'),
  summary: () => request('/api/stats/summary'),
  gr: () => request('/api/stats/gr'),
  mt: () => request('/api/stats/mt'),
  topology: () => request('/api/topology'),
  predict: (range = 120) => request(`/api/predict?range=${range}`),
  anomaly: () => request('/api/anomaly'),
  recentWarnings: () => request('/api/warnings/recent'),
  liveStatus: () => request('/api/live/status'),
  liveStart: (scenario, speed) => request('/api/live/start', {
    method: 'POST',
    body: JSON.stringify({ scenario, speed }),
  }),
  liveStop: () => request('/api/live/stop', { method: 'POST', body: '{}' }),
  liveFeed: (since = 0) => request(`/api/live/feed?since=${since}`),
  liveTimeline: (after = 0, limit = 3000) =>
    request(`/api/live/timeline?after=${after}&limit=${limit}`),
  simulateWarning: (eventId = null) => request('/api/simulate/warning', {
    method: 'POST',
    body: JSON.stringify({ event_id: eventId }),
  }),
  refresh: (stage = 'wsn') => request('/api/analysis/refresh', {
    method: 'POST',
    body: JSON.stringify({ stage }),
  }),
};
