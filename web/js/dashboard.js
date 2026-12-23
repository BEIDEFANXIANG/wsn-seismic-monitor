// 大屏主逻辑：加载数据、渲染 7 个面板、SSE 预警推送
import { api } from './api.js';
import { Chart, projector, svgEl } from './charts.js';

const $ = (id) => document.getElementById(id);

const state = {
  meta: null,
  topo: null,
  events: [],
  mapEvents: [],
  mapBase: [],
  mapFocus: null,
  mapWindow: null,
  mapMode: 'catalog',            // catalog | live | focus
  mtPoints: [],                  // 全量 M-T（复位用）
  significant: [],
  topoEls: new Map(),
  live: { running: false, seq: 0, items: [], speed: 1800, scenario: 'aftershock2019' },
  liveView: {
    active: false, events: [], after: 0, fetching: false,
    lastFetch: 0, lastRender: 0, stopped: false, total: 0, simTime: null,
  },
  charts: {},
  health: null,
  lastLocalWarnAt: 0,
  lastWarnToastAt: 0,
  countdownTimer: null,
};

const COLORS = {
  accent: '#4ea1ff',
  cyan: '#37d0c8',
  danger: '#e05a4f',
  warn: '#e0a13a',
  green: '#4cc38a',
  muted: '#7c8da6',
  ink: '#dbe7f5',
};

// 达到该震级才可能触发预警（与后端 DecisionConfig.warn_mag 一致）
const WARN_MAG = 3.5;
// 地图单次最多绘制的点数（预警事件不受此限制）
const MAX_DOTS = 1500;

/* ------------------------------------------------------------ 工具 */
function toast(msg, isErr = false, ms = 3600) {
  const t = $('toast');
  t.textContent = msg;
  t.className = `toast${isErr ? ' err' : ''}`;
  t.hidden = false;
  clearTimeout(t._timer);
  t._timer = setTimeout(() => { t.hidden = true; }, ms);
}

function mountSVG(host, draw) {
  const svg = svgEl('svg', {});
  host.innerHTML = '';
  host.appendChild(svg);
  let current = draw;                 // 可变引用：重绘时换成最新的 draw 闭包
  const render = () => {
    const r = host.getBoundingClientRect();
    const w = Math.max(140, Math.round(r.width));
    const h = Math.max(90, Math.round(r.height));
    svg.setAttribute('viewBox', `0 0 ${w} ${h}`);
    svg.setAttribute('width', w);
    svg.setAttribute('height', h);
    while (svg.firstChild) svg.removeChild(svg.firstChild);
    current(svg, w, h);
  };
  const ro = new ResizeObserver(render);
  ro.observe(host);
  render();
  return { svg, render, setDraw: (fn) => { current = fn; }, destroy: () => ro.disconnect() };
}

const energyColor = (pct, isHead) => {
  if (pct < 5) return '#e05a4f';
  if (pct < 30) return '#e0a13a';
  if (isHead) return '#37d0c8';
  return '#4ea1ff';
};

/* ------------------------------------------------------------ 顶部状态 */
function renderBadges() {
  const { meta, health } = state;
  if (meta?.data) {
    $('badge-data').textContent =
      `${meta.data.events} 条事件 · ${meta.data.from?.slice(0, 7)} ~ ${meta.data.to?.slice(0, 7)}`;
  }
  if (meta?.model?.version) {
    const m = meta.model.metrics || {};
    const imp = m.improvement_pct?.count;
    $('badge-model').textContent =
      `模型 ${meta.model.version.split('@')[0]}${imp ? ` · 频次 RMSE −${imp}%` : ''}`;
  }
  const conn = $('conn-status');
  if (!health) {
    conn.className = 'badge conn bad';
    conn.innerHTML = '<i></i> 服务未连接';
    return;
  }
  const ok = health.status === 'ok';
  const py = health.python?.ready;
  conn.className = `badge conn ${ok ? 'ok' : 'bad'}`;
  conn.innerHTML = `<i></i> ${ok ? '运行中' : '降级运行'}${py ? ' · 计算服务在线' : ' · 计算服务离线'}`;
}

/* ------------------------------------------------------------ 底部统计条 */
function renderStats(s) {
  const cards = [
    { k: '事件总数', v: s.count, x: `${s.span_days} 天 · 2010—2025`, cls: 'accent' },
    { k: '完备震级 Mc', v: s.mc?.toFixed(2), x: '最大曲率法估计' },
    { k: 'b 值（MLE）', v: s.b_value?.toFixed(3), x: `最小二乘 b=${s.gr_b ?? '—'} · R²=${s.gr_r2}` },
    { k: '最大震级', v: s.max_mag?.toFixed(1), x: `能量 ${(s.max_energy_j / 1e12).toFixed(1)} TJ` },
    { k: '近 7 天速率', v: s.rate_7d?.toFixed(2), x: '起 / 天', cls: 'warn' },
    { k: '余震事件', v: s.aftershock_count, x: '4 次主震序列', cls: 'danger' },
  ];
  $('stat-strip').innerHTML = cards.map((c) => `
    <div class="stat ${c.cls || ''}">
      <div class="k">${c.k}</div>
      <div class="v">${c.v ?? '—'}<small>${c.x || ''}</small></div>
    </div>`).join('');
}

/* ------------------------------------------------------------ 拓扑 */
function renderTopo(topo) {
  state.topo = topo;
  state.topoEls.clear();
  const stations = topo.stations || [];
  const snap = topo.snapshot || {};
  const links = snap.links || [];
  const sink = snap.sink || { lon: 104.63, lat: 28.77 };
  const lons = stations.map((s) => s.lon).concat([sink.lon]);
  const lats = stations.map((s) => s.lat).concat([sink.lat]);
  const pad = 0.08;
  const bbox = [Math.min(...lons) - pad, Math.min(...lats) - pad,
    Math.max(...lons) + pad, Math.max(...lats) + pad];

  mountSVG($('topo'), (svg, w, h) => {
    const P = projector(bbox, w, h, 14);
    const byId = new Map(stations.map((s) => [s.node_id, s]));
    links.forEach(([a, b]) => {
      const A = byId.get(a) || sink;
      const B = byId.get(b) || sink;
      svgEl('line', {
        x1: P.x(A.lon), y1: P.y(A.lat), x2: P.x(B.lon), y2: P.y(B.lat),
        class: 'topo-link',
      }, svg);
    });
    stations.forEach((s) => {
      const color = energyColor(s.energy_pct, s.is_head);
      const r = s.is_head ? 5 : 3.4;
      const g = svgEl('g', {}, svg);
      if (s.is_head) {
        svgEl('circle', {
          cx: P.x(s.lon), cy: P.y(s.lat), r: r + 3.5,
          fill: 'none', stroke: 'rgba(55,208,200,.45)', 'stroke-width': 1,
        }, g);
      }
      const dot = svgEl('circle', {
        cx: P.x(s.lon), cy: P.y(s.lat), r, fill: color, class: 'topo-node',
        'fill-opacity': .92, stroke: 'rgba(6,12,22,.8)', 'stroke-width': .8,
      }, g);
      dot.appendChild(Object.assign(document.createElementNS('http://www.w3.org/2000/svg', 'title'), {
        textContent: `${s.node_id} ${s.name}\n${s.county} · 电量 ${s.energy_pct}%\n` +
          `${s.is_head ? '簇头' : '成员'} · 距 Sink ${s.hops_to_sink || 0} 跳`,
      }));
      state.topoEls.set(s.node_id, dot);
    });
    // Sink
    svgEl('rect', {
      x: P.x(sink.lon) - 5, y: P.y(sink.lat) - 5, width: 10, height: 10, rx: 2,
      fill: '#cfe6ff', stroke: '#4ea1ff', 'stroke-width': 1.2,
    }, svg);
    svgEl('text', {
      x: P.x(sink.lon) + 9, y: P.y(sink.lat) + 4, fill: '#9fc7ff', 'font-size': 9,
    }, svg).textContent = 'Sink';
  });

  const st = topo.summary || {};
  $('topo-sub').textContent =
    `${stations.length} 节点 · ${st.cluster_count || (snap.clusters || []).length} 簇 · 平均 ${st.avg_hops ?? '—'} 跳`;

  // 能耗条
  const sorted = [...stations].sort((a, b) => b.energy_pct - a.energy_pct);
  $('energy-bars').innerHTML = sorted.map((s) => {
    const cls = s.state === 'dead' ? 'dead' : s.energy_pct < 30 ? 'low' : '';
    return `<span class="bar ${cls}" style="height:${Math.max(6, s.energy_pct)}%"
              title="${s.node_id} ${s.energy_pct}%"></span>`;
  }).join('');
}

/* ------------------------------------------------------------ 事件地图 */
function renderMap(events) {
  if (events && state.mapMode !== 'live') state.mapEvents = events;
  const evs = state.mapMode === 'live'
    ? (state.liveView.events || [])
    : (state.mapEvents || []);
  const focus = state.mapFocus;
  const emptyLive = state.mapMode === 'live' && evs.length === 0;
  if (!evs.length && !focus && !emptyLive) return;

  let bbox;
  if (evs.length) {
    const lons = evs.map((e) => e.lon);
    const lats = evs.map((e) => e.lat);
    const padLon = 0.12, padLat = 0.10;
    bbox = [Math.min(...lons) - padLon, Math.min(...lats) - padLat,
      Math.max(...lons) + padLon, Math.max(...lats) + padLat];
  } else if (focus) {
    bbox = [focus.lon - 0.3, focus.lat - 0.3, focus.lon + 0.3, focus.lat + 0.3];
  } else {
    // 实时仿真刚开始、尚无事件：给一个研究区的空视图，避免停留在旧画面
    bbox = [103.83, 28.07, 105.43, 29.47];
  }

  const draw = (svg, w, h) => {
    const P = projector(bbox, w, h, 16);
    // 网格
    for (let i = 1; i < 4; i += 1) {
      svgEl('line', { x1: 0, y1: (h / 4) * i, x2: w, y2: (h / 4) * i, stroke: '#12203a', 'stroke-width': 1 }, svg);
      svgEl('line', { x1: (w / 4) * i, y1: 0, x2: (w / 4) * i, y2: h, stroke: '#12203a', 'stroke-width': 1 }, svg);
    }
    // 点数过多时等间隔抽稀，保证渲染不卡（预警事件不参与抽稀）
    let show = evs;
    if (evs.length > MAX_DOTS) {
      const k = Math.ceil(evs.length / MAX_DOTS);
      show = evs.filter((_, i) => i % k === 0);
    }
    const byMag = [...show].sort((a, b) => a.mag - b.mag);
    byMag.forEach((e) => {
      const r = 1.4 + Math.pow(Math.max(0, e.mag - 1.8), 1.9) * 1.1;
      const c = e.depth_km < 8 ? '#ff8f6b' : e.depth_km < 14 ? '#ffc46b' : '#4ea1ff';
      const node = svgEl('circle', {
        cx: P.x(e.lon), cy: P.y(e.lat), r: Math.min(r, 16), fill: c,
        'fill-opacity': .55, stroke: c, 'stroke-opacity': .35, 'stroke-width': .6,
      }, svg);
      node.appendChild(Object.assign(document.createElementNS('http://www.w3.org/2000/svg', 'title'), {
        textContent: `M${e.mag.toFixed(1)} ${e.time_utc.replace('T', ' ').slice(0, 16)}\n` +
          `${e.place} · 深 ${e.depth_km} km`,
      }));
    });
    // 达预警震级的事件：红色双环标记（不参与抽稀）
    evs.filter((e) => e.mag >= WARN_MAG).forEach((e) => {
      const cx = P.x(e.lon);
      const cy = P.y(e.lat);
      svgEl('circle', {
        cx, cy, r: 7.5, fill: 'none', stroke: '#e05a4f', 'stroke-width': 1.3, opacity: .85,
      }, svg);
      svgEl('circle', {
        cx, cy, r: 11.5, fill: 'none', stroke: '#e05a4f', 'stroke-width': .7, opacity: .35,
      }, svg);
    });
    // 聚焦的预警事件：十字准星 + 双环 + 标注
    if (focus) {
      const g = svgEl('g', {}, svg);
      const cx = P.x(focus.lon);
      const cy = P.y(focus.lat);
      svgEl('circle', { cx, cy, r: 18, fill: 'none', stroke: '#e05a4f', 'stroke-width': 1.4, opacity: .75 }, g);
      svgEl('circle', { cx, cy, r: 10, fill: 'none', stroke: '#e05a4f', 'stroke-width': 1, opacity: .45 }, g);
      svgEl('line', { x1: cx - 24, y1: cy, x2: cx + 24, y2: cy, stroke: '#e05a4f', 'stroke-width': 1, opacity: .55 }, g);
      svgEl('line', { x1: cx, y1: cy - 24, x2: cx, y2: cy + 24, stroke: '#e05a4f', 'stroke-width': 1, opacity: .55 }, g);
      svgEl('circle', { cx, cy, r: 4.5, fill: '#e05a4f' }, g);
      svgEl('text', { x: cx + 22, y: cy - 9, fill: '#ffb3ad', 'font-size': 10.5 }, g)
        .textContent = `M${focus.mag.toFixed(1)} ${focus.place || ''}`;
      svgEl('text', { x: cx + 22, y: cy + 4, fill: '#9FB2C9', 'font-size': 9 }, g)
        .textContent = (focus.time_utc || '').slice(0, 16).replace('T', ' ');
    }
  };
  if (!state.mapMounter) state.mapMounter = mountSVG($('map'), draw);
  else {
    state.mapMounter.setDraw(draw);
    state.mapMounter.render();
  }

  if (state.mapMode === 'live') {
    const lv = state.liveView;
    const t = (lv.simTime || '').slice(11, 16);
    const wn = evs.filter((e) => e.mag >= WARN_MAG).length;
    $('map-sub').textContent = `实时仿真 · ${evs.length} 起 · 预警 ${wn} 起`
      + (t ? ` · 至 ${t}` : '') + (lv.stopped ? '（已停止）' : '');
  } else if (state.mapWindow) {
    $('map-sub').textContent =
      `聚焦 M${focus.mag.toFixed(1)} ${focus.place || ''} · 前后 30 天（${evs.length} 起）`;
  } else {
    $('map-sub').textContent = `${evs.length} 个事件 · 2010—2025 抽样 · 圆点大小=震级`;
  }
  const resetBtn = $('map-reset');
  if (resetBtn) resetBtn.hidden = !(focus || state.liveView.active);
}

/** 选择事件后：地图切到“该事件前后 30 天”的窗口并高亮震中 */
async function focusMapOnEvent(ev) {
  if (!ev || ev.lon == null) return;
  state.mapFocus = ev;
  state.mapMode = 'focus';
  const t = Date.parse(ev.time_utc);
  const iso = (ms) => new Date(ms).toISOString().slice(0, 19) + 'Z';
  try {
    const d = await api.events(`?from=${iso(t - 30 * 864e5)}&to=${iso(t + 30 * 864e5)}&limit=2000`);
    state.mapEvents = d.events;
    state.mapWindow = { from: iso(t - 30 * 864e5), to: iso(t + 30 * 864e5), n: d.returned };
  } catch {
    state.mapEvents = [];
    state.mapWindow = { from: null, to: null, n: 0 };
  }
  renderMap();
}

/** 「显示全部」：聚焦 → 回到实时（若在运行）或全量；实时 → 退出实时，回到全量 */
function resetMap() {
  const wasFocus = state.mapMode === 'focus';
  state.mapFocus = null;
  state.mapWindow = null;
  if (wasFocus && state.liveView.active) {
    state.mapMode = 'live';
    renderMap();
    return;
  }
  state.liveView.active = false;
  state.mapMode = 'catalog';
  state.mapEvents = state.mapBase && state.mapBase.length ? state.mapBase : state.events;
  renderMap();
  if (state.mtPoints && state.mtPoints.length) renderMT(state.mtPoints);
}

/* ------------------------------------------------------------ 实时视图（仿真联动） */
function resetLiveView() {
  const lv = state.liveView;
  lv.events = [];
  lv.after = 0;
  lv.total = 0;
  lv.simTime = null;
  lv.stopped = false;
  lv.lastRender = 0;
  lv.lastFetch = 0;
  lv.renderedCount = 0;
}

function startLiveView() {
  state.liveView.active = true;
  state.mapMode = 'live';
  state.mapFocus = null;
  state.mapWindow = null;
  resetLiveView();
  renderMap();
  pullTimeline();
}

function stopLiveView() {
  state.liveView.stopped = true;
  state.liveView.lastRender = 0;
  renderLiveCharts(true);
}

/** 增量拉取“已发生”事件；高倍速下自动续拉（最多 3 轮） */
async function pullTimeline() {
  const lv = state.liveView;
  if (!lv.active || lv.fetching) return;
  lv.fetching = true;
  try {
    for (let round = 0; round < 3; round += 1) {
      const d = await api.liveTimeline(lv.after, 5000);
      lv.simTime = d.sim_time || lv.simTime;
      lv.total = d.released ?? lv.total;
      if (d.events && d.events.length) {
        for (const e of d.events) lv.events.push(e);
        lv.after = lv.events.length;
      }
      if (!d.truncated) break;
    }
    renderLiveCharts();
  } catch {
    /* 计算服务不可用：保持当前画面，不打断演示 */
  } finally {
    lv.fetching = false;
  }
}

/** 节流渲染（≤2 次/秒）；聚焦模式下只更新 M-T，不抢地图 */
function renderLiveCharts(force = false) {
  const lv = state.liveView;
  if (!lv.active) return;
  const now = Date.now();
  if (!force && now - lv.lastRender < 800) return;
  if (!force && lv.events.length === lv.renderedCount) return;   // 没有新增就不重绘
  lv.lastRender = now;
  lv.renderedCount = lv.events.length;
  const t = (lv.simTime || '').slice(11, 16);
  const warn = lv.events.filter((e) => e.mag >= WARN_MAG);
  // M-T 只画达到预警震级的事件，避免几千个点拖慢渲染
  renderMT(warn.map((e) => [e.time_utc, e.mag]),
    `达预警 ${warn.length} 起 · 仿真共 ${lv.events.length} 起`
    + (t ? ` · 至 ${t}` : '') + (lv.stopped ? '（已停止）' : ''));
  if (state.mapMode === 'live') renderMap();
}

/* ------------------------------------------------------------ 图表 */
function renderMT(points, sub) {
  const pts = (points || []).map((p) => [Date.parse(p[0]), p[1]]);
  state.charts.mt = state.charts.mt || new Chart($('mt'));
  state.charts.mt.setData({
    type: 'scatter',
    x: { type: 'time' },
    y: { format: (v) => v.toFixed(1) },
    series: [{ name: '震级', color: COLORS.accent, points: pts, radius: 2.1, opacity: .75 }],
  });
  $('mt-sub').textContent = sub || `${pts.length} 点 · 2010—2025`;
}

function renderPredict(data) {
  const rows = data.points || [];
  const actual = rows.filter((r) => r.actual_count !== null)
    .map((r) => [Date.parse(r.target_start), r.actual_count]);
  const pred = rows.map((r) => [Date.parse(r.target_start), r.pred_count]);
  state.charts.pred = state.charts.pred || new Chart($('pred'));
  state.charts.pred.setData({
    x: { type: 'time' },
    y: { format: (v) => v.toFixed(1) },
    series: [
      { name: '实际频次', color: '#4ea1ff', points: actual, width: 1.6 },
      { name: 'LSTM 预测', color: '#37d0c8', points: pred, width: 1.5, dashed: true },
    ],
  });
  const m = data.metrics || {};
  const imp = data.improvement_pct || {};
  $('pred-sub').textContent = `未来 7 天窗口 · ${rows.length} 个预测点`;
  $('pred-metrics').innerHTML = `
    <div class="metric"><div class="k">频次 RMSE</div><div class="v">${m.count?.rmse ?? '—'}</div>
      <div class="d">−${imp.count ?? 0}% vs 朴素</div></div>
    <div class="metric"><div class="k">震级 RMSE</div><div class="v">${m.max_mag?.rmse ?? '—'}</div>
      <div class="d">−${imp.max_mag ?? 0}% vs 朴素</div></div>
    <div class="metric"><div class="k">R²</div><div class="v">${m.count?.r2 ?? '—'}</div>
      <div class="d">测试集</div></div>`;
}

function renderAnomaly(data) {
  const rows = data.points || [];
  const score = rows.map((r) => [Date.parse(r.win_start), r.score_smooth ?? r.recon_error]);
  const flags = rows.filter((r) => r.is_anomaly)
    .map((r) => [Date.parse(r.win_start), r.score_smooth ?? r.recon_error]);
  const thr = data.threshold;
  state.charts.anom = state.charts.anom || new Chart($('anom'));
  state.charts.anom.setData({
    x: { type: 'time' },
    y: { format: (v) => v.toFixed(4) },
    bands: thr ? [{ y: thr, color: '#e0a13a', label: '阈值' }] : [],
    series: [
      { name: '重构误差(5日平滑)', color: '#4ea1ff', points: score, width: 1.3 },
      { name: '异常窗口', color: '#e05a4f', points: flags, type: 'scatter', radius: 2.6 },
    ],
  });
  const ev = data.evaluation || {};
  $('anom-sub').textContent =
    `异常 ${data.anomalies} 个 · P ${ev.precision ?? '—'} / R ${ev.recall ?? '—'} / F1 ${ev.f1 ?? '—'}`;
}

function renderGR(data) {
  const pts = data.points || [];
  const bars = pts.map((p) => [p.m, p.n]);
  const fit = pts.map((p) => [p.m, Math.pow(10, data.a - data.b * p.m)]);
  state.charts.gr = state.charts.gr || new Chart($('gr'), { padding: { l: 40, r: 12, t: 10, b: 20 } });
  state.charts.gr.setData({
    x: { format: (v) => v.toFixed(1) },
    y: { format: (v) => (v >= 10 ? v.toFixed(0) : v.toFixed(1)) },
    series: [
      { name: '累积频次', color: '#2f5f9e', points: bars, type: 'bar' },
      { name: `拟合 b=${data.b}`, color: '#37d0c8', points: fit, width: 1.6 },
    ],
  });
  $('gr-sub').textContent = `最小二乘 b=${data.b} · a=${data.a} · R²=${data.r2}`;
}

/* ------------------------------------------------------------ 预警弹窗 */
function openWarning(w) {
  state.warning = w;
  focusMapOnEvent(w.event);          // 地图切到该事件前后 30 天并高亮震中
  const ev = w.event || {};
  const est = w.estimated || {};
  const lat = w.latency_ms || {};
  const lv = w.level || {};
  const lvCls = `lv${lv.code || 4}`;
  $('modal-level').className = `modal-level ${lvCls}`;
  $('modal-level').textContent = `${lv.name || '预警'} · M${(ev.mag ?? 0).toFixed(1)}`;
  const cities = w.cities || [];
  const det = (w.detected || []).slice(0, 6);
  const budget = lat.budget || 3000;
  const pct = Math.min(100, Math.round(((lat.total || 0) / budget) * 100));

  $('modal-body').innerHTML = `
    <div class="warn-grid">
      <div class="warn-block">
        <h4>震源参数</h4>
        <div class="warn-kv"><span>发震时刻</span><b>${(ev.time_utc || '').replace('T', ' ').slice(0, 19)}</b></div>
        <div class="warn-kv"><span>震中位置</span><b>${est.lon?.toFixed(3)}, ${est.lat?.toFixed(3)}</b></div>
        <div class="warn-kv"><span>定位误差</span><b>${est.loc_error_km ?? '—'} km</b></div>
        <div class="warn-kv"><span>震源深度</span><b>${ev.depth_km ?? '—'} km</b></div>
        <div class="warn-kv"><span>测试区域</span><b>${ev.place || '—'}</b></div>
      </div>
      <div class="warn-block">
        <h4>链路时延（预算 ${budget} ms）</h4>
        <div class="warn-kv"><span>检测 + 打包</span><b>${lat.detect} ms</b></div>
        <div class="warn-kv"><span>簇内汇聚</span><b>${lat.aggregate} ms</b></div>
        <div class="warn-kv"><span>无线传输</span><b>${lat.radio} ms</b></div>
        <div class="warn-kv"><span>服务器计算</span><b>${lat.server} ms</b></div>
        <div class="warn-kv"><span>推送</span><b>${lat.push} ms</b></div>
        <div class="lat-bar"><span style="width:${pct}%"></span></div>
        <div class="warn-kv"><span>端到端</span><b style="color:#7ce0a8">${lat.total} ms</b></div>
      </div>
    </div>
    <div class="warn-grid" style="margin-top:14px">
      <div class="warn-block">
        <h4>目标区倒计时（S 波到达前）</h4>
        ${cities.map((c) => `
          <div class="count-row">
            <span class="count-city">${c.city}<br/><small style="color:#5f7593">${c.dist_km} km</small></span>
            <span class="count-num ${c.warning ? '' : 'off'}" data-countdown="${c.countdown_s}">
              ${c.warning ? c.countdown_s.toFixed(1) + ' s' : '已到达'}
            </span>
          </div>`).join('')}
      </div>
      <div class="warn-block">
        <h4>触发与路由（${w.detected_total} 个节点触发，${w.hops} 跳）</h4>
        <div class="detected-list">
          ${det.map((d) => `<span class="chip">${d.node_id} · ${d.dist_km}km</span>`).join('')}
        </div>
        <div class="path-list">路径：${(w.path || []).map((p) => `<b>${p}</b>`).join(' → ')} → <b>SINK-01</b></div>
        <div class="warn-kv" style="margin-top:6px"><span>震级反演</span><b>M${est.mag}</b></div>
      </div>
    </div>`;

  $('modal').hidden = false;
  startCountdown(cities);
}

function startCountdown(cities) {
  clearInterval(state.countdownTimer);
  const t0 = performance.now();
  const nodes = [...document.querySelectorAll('[data-countdown]')];
  state.countdownTimer = setInterval(() => {
    const elapsed = (performance.now() - t0) / 1000;
    let alive = false;
    nodes.forEach((el) => {
      const total = Number(el.dataset.countdown) - elapsed;
      if (total > 0) {
        alive = true;
        el.textContent = `${total.toFixed(1)} s`;
        el.classList.remove('off');
      } else {
        el.textContent = '已到达';
        el.classList.add('off');
      }
    });
    if (!alive) clearInterval(state.countdownTimer);
  }, 100);
}

/* ------------------------------------------------------------ 事件绑定 */
function bindUI() {
  $('btn-warn').addEventListener('click', async (ev) => {
    const btn = ev.currentTarget;
    btn.disabled = true;
    btn.textContent = '计算中…';
    try {
      const sel = $('event-pick');
      const pick = sel ? sel.value : '';
      let eventId = null;
      if (pick === 'random') {
        const pool = state.significant || [];
        if (pool.length) eventId = pool[Math.floor(Math.random() * pool.length)].id;
      } else if (pick) {
        eventId = Number(pick);
      }
      const w = await api.simulateWarning(eventId);
      state.lastLocalWarnAt = Date.now();
      openWarning(w);
      loadRecent();
    } catch (e) {
      toast(e.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = '模拟地震预警';
    }
  });

  $('modal-close').addEventListener('click', () => { $('modal').hidden = true; });
  $('modal').addEventListener('click', (e) => { if (e.target.id === 'modal') $('modal').hidden = true; });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') $('modal').hidden = true; });
  $('map-reset').addEventListener('click', resetMap);
}

async function loadRecent() {
  try {
    const r = await api.recentWarnings();
    if (r.items?.length) {
      const last = r.items[0];
      $('anom-sub').title = `最近预警：${last.event?.place} M${last.event?.mag} @ ${last.at}`;
    }
  } catch { /* 忽略 */ }
}

/* 填充“预警模拟事件”下拉框：M≥4.0 的显著事件，默认取最大震级 */
function fillEventPicker(sig) {
  const sel = $('event-pick');
  if (!sel) return;
  const items = (sig.events || []).slice().sort(
    (a, b) => b.mag - a.mag || (a.time_utc < b.time_utc ? 1 : -1));
  state.significant = items;
  const opts = ['<option value="random">随机显著事件（M≥4.0）</option>'];
  items.slice(0, 80).forEach((e) => {
    opts.push(`<option value="${e.id}">M${e.mag.toFixed(1)} · ${e.time_utc.slice(0, 10)} · ${e.place}</option>`);
  });
  sel.innerHTML = opts.join('');
  if (items.length) sel.value = String(items[0].id);
  sel.title = `可选 ${items.length} 条 M≥4.0 事件（默认最大震级）`;
}

/* ------------------------------------------------------------ 实时监测仿真 */
function fmtClock(iso) {
  if (!iso) return '—';
  return iso.replace('T', ' ').replace('Z', '').slice(0, 19);
}

function fmtDur(sec) {
  const s = Math.max(0, Math.round(sec || 0));
  if (s >= 3600) return `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
  if (s >= 60) return `${Math.floor(s / 60)} min ${s % 60} s`;
  return `${s} s`;
}

function flashNodes(ids) {
  (ids || []).forEach((id) => {
    const el = state.topoEls.get(id);
    if (!el) return;
    el.setAttribute('class', 'topo-node hot');
    clearTimeout(el._hotT);
    el._hotT = setTimeout(() => el.setAttribute('class', 'topo-node'), 1200);
  });
}

function drawWave(wf) {
  const host = $('live-wave');
  if (!host || !wf || !wf.points || !wf.points.length) return;
  const w = Math.max(120, Math.round(host.clientWidth || 240));
  const h = 44;
  const pts = wf.points;
  const step = w / Math.max(1, pts.length - 1);
  const y = (v) => h / 2 - v * (h / 2 - 3);
  let d = '';
  pts.forEach((v, i) => { d += `${i ? 'L' : 'M'}${(i * step).toFixed(1)},${y(v).toFixed(1)}`; });
  const px = Math.min(w - 2, Math.max(2, (wf.p_idx || 0) * step));
  const sx = Math.min(w - 2, Math.max(2, (wf.s_idx || 0) * step));
  host.innerHTML = `<svg viewBox="0 0 ${w} ${h}" width="100%" height="${h}">
    <line x1="0" y1="${h / 2}" x2="${w}" y2="${h / 2}" stroke="#1a2b42" stroke-width="1"/>
    <path d="${d}" fill="none" stroke="#4ea1ff" stroke-width="1.1" stroke-linejoin="round"/>
    <line x1="${px}" y1="0" x2="${px}" y2="${h}" stroke="#37d0c8" stroke-dasharray="3 3" opacity=".8"/>
    <line x1="${sx}" y1="0" x2="${sx}" y2="${h}" stroke="#e0a13a" stroke-dasharray="3 3" opacity=".8"/>
    <text x="${px + 2}" y="9" fill="#37d0c8" font-size="8">P</text>
    <text x="${Math.min(w - 9, sx + 2)}" y="9" fill="#e0a13a" font-size="8">S</text>
  </svg>`;
}

function renderLiveRow(item) {
  if (item.kind === 'warning') {
    const lv = item.level || {};
    const city = (item.cities || [])[0] || {};
    return `<div class="live-item warn"><b>⚠ ${lv.name || '预警'}</b>
      <span>M${(item.event?.mag ?? 0).toFixed(1)}</span>
      <i>${city.city || ''}</i><em>${city.countdown_s ?? '—'} s</em></div>`;
  }
  const est = item.estimate || {};
  const err = item.error || {};
  const place = item.truth?.place || '—';
  const loc = (err.loc_km === null || err.loc_km === undefined) ? '未匹配' : `±${err.loc_km} km`;
  return `<div class="live-item"><b>M${(est.mag ?? 0).toFixed(1)}</b>
    <span>${place}</span><i>${est.stations ?? '?'} 台</i><em>${loc}</em></div>`;
}

function renderLiveFeed() {
  const host = $('live-feed');
  if (!host) return;
  if (!state.live.items.length) {
    host.innerHTML = '<div class="live-empty">点击「开始」：按场景回放地震 → 节点检测 → 关联定位</div>';
    return;
  }
  host.innerHTML = state.live.items.map(renderLiveRow).join('');
}

function pushLiveItem(item) {
  state.live.items.unshift(item);
  if (state.live.items.length > 30) state.live.items.pop();
  renderLiveFeed();
}

function renderLiveStats(st, decision) {
  const host = $('live-stats');
  if (!host) return;
  if (!st) { host.innerHTML = ''; return; }
  const f = (v, s = '') => (v === null || v === undefined ? '—' : `${v}${s}`);
  const state = decision?.state || '—';
  const tone = state === 'WARNING' ? 'warn' : state === 'DEGRADED' ? 'bad'
    : state === 'CONFIRMED_EVENT' ? 'ok' : state === 'WATCH' ? 'watch' : '';
  host.innerHTML = `<span class="decision-chip ${tone}" title="${(decision?.reason_codes || []).join(' · ')}">${state}</span>`
    + `<span>回放 <b>${f(st.replayed)}</b></span>`
    + `<span>触发 <b>${f(st.node_detections)}</b></span>`
    + `<span>成事件 <b>${f(st.associations)}</b></span>`
    + `<span>误报 <b>${f(st.false_alarms)}</b></span>`
    + `<span>定位 <b>${st.mean_loc_err != null ? st.mean_loc_err + ' km' : '—'}</b></span>`
    + `<span>震级 <b>${st.mean_mag_err != null ? '±' + st.mean_mag_err : '—'}</b></span>`;
}

function applyLiveStatus(s) {
  const wasRunning = state.live.running;
  state.live.running = !!s.running;
  state.live.speed = s.speed || state.live.speed;
  if (s.scenario) state.live.scenario = s.scenario;
  $('live-sub').textContent = s.running
    ? `${s.scenario_label || s.scenario} · ${s.speed}×`
    : (s.error ? `异常：${s.error}` : '已停止');
  const btn = $('live-toggle');
  btn.textContent = s.running ? '停止' : '开始';
  btn.classList.toggle('active', !!s.running);
  if (s.sim_time) {
    $('live-clock').textContent =
      `${fmtClock(s.sim_time)} · 已推进 ${fmtDur(s.elapsed_sim_s || 0)}`;
  }
  renderLiveStats(s.stats, s.decision);

  // 仿真启停 → M-T 图与事件地图跟随切换
  if (state.live.running && !wasRunning) startLiveView();
  else if (!state.live.running && wasRunning && state.liveView.active) stopLiveView();
}

async function refreshLiveStatus() {
  try {
    applyLiveStatus(await api.liveStatus());
  } catch {
    $('live-sub').textContent = '计算服务不可用';
    state.live.running = false;
  }
}

function bindLiveUI() {
  let speedTimer = null;
  const speed = $('live-speed');
  speed.addEventListener('input', (e) => {
    const v = Number(e.target.value);
    $('live-speed-val').textContent = `${v}×`;
    state.live.speed = v;
    if (!state.live.running) return;
    clearTimeout(speedTimer);
    speedTimer = setTimeout(() => {
      api.liveStart($('live-scenario').value, v).catch((err) => toast(err.message, true));
    }, 400);
  });

  $('live-toggle').addEventListener('click', async () => {
    const btn = $('live-toggle');
    btn.disabled = true;
    try {
      if (state.live.running) await api.liveStop();
      else await api.liveStart($('live-scenario').value, Number(speed.value));
      await refreshLiveStatus();
    } catch (e) {
      toast(e.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  $('live-scenario').addEventListener('change', async (e) => {
    if (!state.live.running) return;
    try {
      state.live.items = [];
      renderLiveFeed();
      resetLiveView();                 // 换场景：清空上一场景已显示的事件
      state.mapMode = 'live';
      await api.liveStart(e.target.value, Number(speed.value));
      await refreshLiveStatus();
      if (state.liveView.active) pullTimeline();
    } catch (err) {
      toast(err.message, true);
    }
  });
}

async function initLive() {
  bindLiveUI();
  renderLiveFeed();                    // 先渲染占位，接口不可用时面板也不会空白
  await refreshLiveStatus();
  try {
    const f = await api.liveFeed(0);
    const items = (f.items || []).filter((x) => x.kind === 'event' || x.kind === 'warning');
    state.live.seq = f.seq || 0;
    if (items.length) {
      state.live.items = items.slice(-20).reverse();
      renderLiveFeed();
      const last = state.live.items[0];
      if (last?.waveform) drawWave(last.waveform);
    }
  } catch { /* 忽略：计算服务未就绪 */ }
  setInterval(refreshLiveStatus, 4000);
}

function handleLiveItem(item) {
  state.live.seq = Math.max(state.live.seq, item.seq || 0);
  if (item.kind === 'tick') {
    if (item.sim_time) {
      $('live-clock').textContent =
        `${fmtClock(item.sim_time)} · 已推进 ${fmtDur(item.elapsed_sim_s || 0)}`;
    }
    if (item.stats) renderLiveStats(item.stats, item.decision);
    // 每秒最多拉一次增量事件，驱动 M-T 图与事件地图
    if (state.liveView.active && state.live.running) {
      const now = Date.now();
      if (now - state.liveView.lastFetch >= 1000) {
        state.liveView.lastFetch = now;
        pullTimeline();
      }
    }
    return;
  }
  if (item.kind === 'node_detect') {
    flashNodes([item.node]);
    return;
  }
  if (item.kind === 'started' || item.kind === 'stopped') {
    if (item.kind === 'stopped') toast(`实时仿真结束：${item.reason || '已停止'}`);
    refreshLiveStatus();
    return;
  }
  if (item.kind === 'event') {
    flashNodes(item.nodes || []);
    pushLiveItem(item);
    if (item.waveform) drawWave(item.waveform);
    if (item.stats) renderLiveStats(item.stats, item.decision);
    return;
  }
  if (item.kind === 'warning') {
    pushLiveItem(item);
    const now = Date.now();
    if (now - state.lastWarnToastAt > 20000) {
      state.lastWarnToastAt = now;
      toast(`⚠ ${item.level?.name || '预警'}：M${item.event?.mag ?? '?'} · 倒计时 ${item.cities?.[0]?.countdown_s ?? '—'} s`, true, 5000);
    }
  }
}

function initSSE() {
  if (!window.EventSource) return;
  const es = new EventSource('/api/stream');
  es.addEventListener('warning', (ev) => {
    if (Date.now() - state.lastLocalWarnAt < 1800) return;   // 本地按钮已弹窗
    try { openWarning(JSON.parse(ev.data)); } catch { /* ignore */ }
  });
  es.addEventListener('live', (ev) => {
    try { handleLiveItem(JSON.parse(ev.data)); } catch { /* ignore */ }
  });
  es.addEventListener('refresh', () => {
    toast('分析结果已更新，正在刷新…');
    setTimeout(() => location.reload(), 900);
  });
}

/* ------------------------------------------------------------ 启动 */
async function boot() {
  bindUI();
  renderBadges();

  const health = await api.health().catch(() => null);
  state.health = health;
  renderBadges();

  const results = await Promise.allSettled([
    api.meta(), api.summary(), api.gr(), api.mt(),
    api.topology(), api.predict(160), api.anomaly(),
    api.events('?sample=1500'), api.significant(),
  ]);
  const [meta, summary, gr, mt, topo, pred, anom, events, sig] = results;

  const get = (r) => (r.status === 'fulfilled' ? r.value : null);
  if (get(meta)) { state.meta = get(meta); renderBadges(); }
  if (get(summary)) renderStats(get(summary));
  if (get(gr)) renderGR(get(gr));
  if (get(mt)) {
    state.mtPoints = get(mt).points || [];
    renderMT(state.mtPoints);
  }
  if (get(topo)) renderTopo(get(topo));
  if (get(pred)) renderPredict(get(pred));
  if (get(anom)) renderAnomaly(get(anom));
  if (get(events)) {
    state.events = get(events).events;
    state.mapBase = state.events;
    state.mapEvents = state.events;
    renderMap(state.events);
  }
  if (get(sig)) fillEventPicker(get(sig));

  const failed = results.filter((r) => r.status === 'rejected');
  if (failed.length) {
    toast(`有 ${failed.length} 个面板加载失败：${failed[0].reason?.message || ''}`, true, 6000);
  }

  initSSE();
  initLive();
  setInterval(async () => {
    try {
      state.health = await api.health();
    } catch {
      state.health = null;
    }
    renderBadges();
  }, 30000);
}

boot();
