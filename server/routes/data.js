// 只读数据接口：直接从 SQLite 读取（Python 停机时依然可用）
import { all, get } from '../db.js';
import { ApiError, isoParam, num } from '../router.js';

function cache(key) {
  const row = get('SELECT payload_json FROM stats_cache WHERE key = ?', [key]);
  return row ? JSON.parse(row.payload_json) : null;
}

export function events(ctx) {
  const q = ctx.query;
  const t0 = isoParam(q, 'from');
  const t1 = isoParam(q, 'to');
  const minMag = num(q, 'min_mag', null, { min: 0, max: 9 });
  const limit = num(q, 'limit', 800, { min: 1, max: 5000 });
  const sample = num(q, 'sample', 0, { min: 0, max: 50000 });
  const where = [];
  const args = [];
  if (t0) { where.push('time_utc >= ?'); args.push(t0); }
  if (t1) { where.push('time_utc <= ?'); args.push(t1); }
  if (minMag !== null) { where.push('mag >= ?'); args.push(minMag); }
  const whereSql = where.length ? ` WHERE ${where.join(' AND ')}` : '';
  const total = get(`SELECT COUNT(*) AS n FROM events${whereSql}`, args).n;

  // sample=N：按 id 等间隔抽稀，保证地图覆盖整个时间范围而不是只取最早的一段
  if (sample > 0 && total > sample) {
    const k = Math.max(1, Math.ceil(total / sample));
    if (k > 1) { where.push('(id % ?) = 0'); args.push(k); }
  }

  const sql = `SELECT id, time_utc, lon, lat, depth_km, mag, place, seq_id, is_aftershock
               FROM events ${where.length ? 'WHERE ' + where.join(' AND ') : ''}
               ORDER BY time_utc LIMIT ?`;
  args.push(sample > 0 ? Math.max(limit, sample * 2) : limit);
  const rows = all(sql, args);
  return { events: rows, total, returned: rows.length };
}

export function summary() {
  const s = cache('summary');
  if (!s) throw new ApiError(503, 'not_ready', '统计数据未生成，请先运行 bootstrap');
  return s;
}

export function gr() {
  const g = cache('gr');
  if (!g) throw new ApiError(503, 'not_ready', 'G-R 统计未生成');
  return g;
}

export function mt() {
  const m = cache('mt');
  if (!m) throw new ApiError(503, 'not_ready', 'M-T 序列未生成');
  return m;
}

export function topology() {
  const stations = all('SELECT * FROM stations ORDER BY node_id');
  if (!stations.length) throw new ApiError(503, 'not_ready', 'WSN 拓扑未生成');
  const snap = get('SELECT payload_json, round FROM wsn_snapshots ORDER BY round DESC LIMIT 1');
  const summary = cache('wsn_summary');
  return {
    stations,
    snapshot: snap ? JSON.parse(snap.payload_json) : null,
    round: snap ? snap.round : null,
    summary,
  };
}

export function predict(ctx) {
  const range = num(ctx.query, 'range', 120, { min: 1, max: 5000 });
  const rows = all(`SELECT * FROM predictions ORDER BY id DESC LIMIT ?`, [range]).reverse();
  const metrics = cache('model_metrics') || {};
  return {
    points: rows,
    metrics: metrics.lstm || null,
    naive: metrics.naive || null,
    improvement_pct: metrics.improvement_pct || null,
    version: metrics.version || null,
    samples: metrics.samples || null,
  };
}

export function anomaly(ctx) {
  const range = num(ctx.query, 'range', 0, { min: 0, max: 10000 });
  const rows = range > 0
    ? all('SELECT * FROM anomaly_scores ORDER BY win_start DESC LIMIT ?', [range]).reverse()
    : all('SELECT * FROM anomaly_scores ORDER BY win_start');
  const metrics = cache('model_metrics') || {};
  const ae = metrics.ae || {};
  return {
    points: rows,
    threshold: ae.threshold ?? null,
    evaluation: ae,
    anomalies: rows.filter((r) => r.is_anomaly).length,
    count: rows.length,
  };
}

export function meta() {
  const metrics = cache('model_metrics') || {};
  const wsn = cache('wsn_summary') || {};
  const ev = get('SELECT COUNT(*) AS n, MIN(time_utc) AS t0, MAX(time_utc) AS t1 FROM events');
  return {
    app: 'wsn-seismic-monitor',
    version: '0.1.0',
    data: { events: ev.n, from: ev.t0, to: ev.t1, source: 'synthetic' },
    model: { version: metrics.version || null, metrics },
    wsn: { nodes: wsn.node_count || 0, clusters: wsn.cluster_count || 0 },
  };
}
