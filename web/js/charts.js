// 轻量 SVG 图表库（零依赖）：折线 / 散点 / 柱状 / 混合 + 阈值线 + 悬浮提示
const NS = 'http://www.w3.org/2000/svg';

function svgEl(tag, attrs = {}, parent = null) {
  const node = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined) continue;
    node.setAttribute(k, String(v));
  }
  if (parent) parent.appendChild(node);
  return node;
}

const fmtNum = (v) => {
  if (v === null || v === undefined || Number.isNaN(v)) return '—';
  const a = Math.abs(v);
  if (a >= 10000) return (v / 1000).toFixed(1) + 'k';
  if (a >= 100) return v.toFixed(0);
  if (a >= 10) return v.toFixed(1);
  if (a >= 1) return v.toFixed(1);
  return v.toFixed(2);
};

const fmtTime = (t, span) => {
  const d = new Date(t);
  if (Number.isNaN(d.getTime())) return String(t);
  const p = (n) => String(n).padStart(2, '0');
  if (span > 400 * 864e5) return `${d.getFullYear()}-${p(d.getMonth() + 1)}`;
  if (span > 40 * 864e5) return `${p(d.getMonth() + 1)}-${p(d.getDate())}`;
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}h`;
};

function niceTicks(min, max, count = 5) {
  if (!Number.isFinite(min) || !Number.isFinite(max) || min === max) {
    return { ticks: [min], min: min - 1, max: max + 1 };
  }
  const span = max - min;
  const step0 = span / count;
  const mag = Math.pow(10, Math.floor(Math.log10(step0)));
  const norm = step0 / mag;
  const step = (norm >= 5 ? 10 : norm >= 2 ? 5 : norm >= 1 ? 2 : 1) * mag;
  const start = Math.floor(min / step) * step;
  const end = Math.ceil(max / step) * step;
  const ticks = [];
  for (let v = start; v <= end + step * 0.5; v += step) ticks.push(v);
  return { ticks, min: start, max: end };
}

export class Chart {
  constructor(container, opts = {}) {
    this.host = container;
    this.opts = { legend: true, padding: { l: 46, r: 14, t: 12, b: 24 }, ...opts };
    this.host.classList.add('chart-host');
    this.svg = svgEl('svg', { class: 'chart' }, this.host);
    this.tip = document.createElement('div');
    this.tip.className = 'chart-tip';
    this.tip.style.display = 'none';
    this.host.appendChild(this.tip);
    this.ro = new ResizeObserver(() => this.render());
    this.ro.observe(this.host);
    this.spec = { series: [] };
  }

  setData(spec) {
    this.spec = spec || { series: [] };
    this.render();
  }

  _size() {
    const r = this.host.getBoundingClientRect();
    return { w: Math.max(160, r.width), h: Math.max(90, r.height) };
  }

  render() {
    const { w, h } = this._size();
    const spec = this.spec || {};
    const series = spec.series || [];
    const pad = { ...this.opts.padding, ...(spec.padding || {}) };
    this.svg.setAttribute('viewBox', `0 0 ${w} ${h}`);
    this.svg.setAttribute('width', w);
    this.svg.setAttribute('height', h);
    this.svg.innerHTML = '';

    const pts = [];
    series.forEach((s) => (s.points || []).forEach((p) => {
      if (p && Number.isFinite(p[0]) && Number.isFinite(p[1])) pts.push(p);
    }));
    const bands = spec.bands || [];

    if (!pts.length) {
      svgEl('text', {
        x: w / 2, y: h / 2, 'text-anchor': 'middle', class: 'chart-empty',
        fill: '#6B7A8F', 'font-size': 12,
      }, this.svg).textContent = spec.empty || '暂无数据';
      return;
    }

    let x0 = Math.min(...pts.map((p) => p[0]));
    let x1 = Math.max(...pts.map((p) => p[0]));
    let y0 = Math.min(...pts.map((p) => p[1]));
    let y1 = Math.max(...pts.map((p) => p[1]));
    bands.forEach((b) => { y0 = Math.min(y0, b.y); y1 = Math.max(y1, b.y); });
    if (spec.x?.min !== undefined) x0 = spec.x.min;
    if (spec.x?.max !== undefined) x1 = spec.x.max;
    if (spec.y?.min !== undefined) y0 = spec.y.min;
    if (spec.y?.max !== undefined) y1 = spec.y.max;
    if (y0 === y1) { y0 -= 1; y1 += 1; }

    const xIsTime = spec.x?.type === 'time';
    const span = x1 - x0;
    const xt = xIsTime ? niceTicks(x0, x1, 4) : niceTicks(x0, x1, 5);
    const yt = niceTicks(y0, y1, 4);
    const X = (v) => pad.l + ((v - xt.min) / (xt.max - xt.min || 1)) * (w - pad.l - pad.r);
    const Y = (v) => h - pad.b - ((v - yt.min) / (yt.max - yt.min || 1)) * (h - pad.t - pad.b);

    // 网格与坐标轴
    const grid = svgEl('g', { class: 'grid' }, this.svg);
    yt.ticks.forEach((v) => {
      svgEl('line', { x1: pad.l, x2: w - pad.r, y1: Y(v), y2: Y(v), stroke: '#22334a', 'stroke-width': 1 }, grid);
      svgEl('text', {
        x: pad.l - 6, y: Y(v) + 3.5, 'text-anchor': 'end', 'font-size': 9.5, fill: '#7C8DA6',
      }, grid).textContent = (spec.y?.format || fmtNum)(v);
    });
    xt.ticks.forEach((v) => {
      if (v < xt.min || v > xt.max) return;
      svgEl('line', { x1: X(v), x2: X(v), y1: pad.t, y2: h - pad.b, stroke: '#1a2940', 'stroke-width': 1 }, grid);
      svgEl('text', {
        x: X(v), y: h - pad.b + 13, 'text-anchor': 'middle', 'font-size': 9.5, fill: '#7C8DA6',
      }, grid).textContent = xIsTime ? fmtTime(v, span) : (spec.x?.format || fmtNum)(v);
    });

    // 阈值线
    bands.forEach((b) => {
      svgEl('line', {
        x1: pad.l, x2: w - pad.r, y1: Y(b.y), y2: Y(b.y),
        stroke: b.color || '#B8912B', 'stroke-width': 1.2, 'stroke-dasharray': '5 4', opacity: 0.9,
      }, this.svg);
      if (b.label) {
        svgEl('text', {
          x: w - pad.r - 4, y: Y(b.y) - 4, 'text-anchor': 'end', 'font-size': 9,
          fill: b.color || '#B8912B',
        }, this.svg).textContent = b.label;
      }
    });

    // 数据系列
    const g = svgEl('g', { class: 'series' }, this.svg);
    series.forEach((s, si) => {
      const color = s.color || '#4EA1FF';
      const type = s.type || spec.type || 'line';
      const data = (s.points || []).filter((p) => p && Number.isFinite(p[0]) && Number.isFinite(p[1]));

      if (type === 'bar') {
        const bw = Math.max(2, (w - pad.l - pad.r) / Math.max(12, data.length) * 0.62);
        data.forEach((p) => {
          const y = Y(p[1]);
          const base = Y(Math.max(yt.min, 0));
          svgEl('rect', {
            x: X(p[0]) - bw / 2, y, width: bw, height: Math.max(0.6, base - y),
            fill: color, opacity: s.opacity ?? 0.55, rx: 1,
          }, g);
        });
      } else if (type === 'scatter') {
        data.forEach((p) => {
          svgEl('circle', {
            cx: X(p[0]), cy: Y(p[1]), r: s.radius || 2.4, fill: color,
            opacity: s.opacity ?? 0.75,
          }, g);
        });
      } else {
        let d = '';
        data.forEach((p, i) => {
          d += `${i === 0 ? 'M' : 'L'}${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`;
        });
        svgEl('path', {
          d, fill: 'none', stroke: color, 'stroke-width': s.width || 1.8,
          'stroke-dasharray': s.dashed ? '5 4' : null,
          'stroke-linejoin': 'round', 'stroke-linecap': 'round',
        }, g);
        if (s.dot) {
          data.forEach((p) => svgEl('circle', { cx: X(p[0]), cy: Y(p[1]), r: 2, fill: color }, g));
        }
      }
    });

    // 图例
    if (this.opts.legend && series.filter((s) => s.name).length) {
      const lg = svgEl('g', { class: 'legend' }, this.svg);
      let lx = pad.l + 2;
      series.filter((s) => s.name).forEach((s) => {
        const item = svgEl('g', {}, lg);
        svgEl('rect', { x: lx, y: pad.t - 8, width: 8, height: 8, rx: 2, fill: s.color || '#4EA1FF' }, item);
        const t = svgEl('text', { x: lx + 12, y: pad.t - 0.5, 'font-size': 9.5, fill: '#9FB2C9' }, item);
        t.textContent = s.name;
        lx += 12 + t.getComputedTextLength() + 12;
      });
    }

    // 悬浮提示
    const hover = svgEl('line', { y1: pad.t, y2: h - pad.b, stroke: '#4EA1FF', 'stroke-width': 1, opacity: 0, 'pointer-events': 'none' }, this.svg);
    const overlay = svgEl('rect', { x: pad.l, y: pad.t, width: w - pad.l - pad.r, height: h - pad.t - pad.b, fill: 'transparent' }, this.svg);
    const allForTip = series.filter((s) => (s.points || []).length);
    overlay.addEventListener('mousemove', (ev) => {
      const rect = this.svg.getBoundingClientRect();
      const px = ((ev.clientX - rect.left) / rect.width) * w;
      let best = null;
      allForTip.forEach((s) => {
        (s.points || []).forEach((p) => {
          if (!Number.isFinite(p[0])) return;
          const dx = Math.abs(X(p[0]) - px);
          if (!best || dx < best.dx) best = { dx, p, s };
        });
      });
      if (!best || best.dx > 40) { this.tip.style.display = 'none'; hover.setAttribute('opacity', 0); return; }
      hover.setAttribute('opacity', 0.35);
      hover.setAttribute('x1', X(best.p[0])); hover.setAttribute('x2', X(best.p[0]));
      const rows = allForTip.map((s) => {
        const near = (s.points || []).reduce((acc, p) => (
          Math.abs(p[0] - best.p[0]) < (acc ? Math.abs(acc[0] - best.p[0]) : Infinity) ? p : acc), null);
        return near ? `<div class="tip-row"><i style="background:${s.color}"></i>${s.name || ''}<b>${(spec.y?.format || fmtNum)(near[1])}</b></div>` : '';
      }).join('');
      const label = xIsTime ? fmtTime(best.p[0], span) : best.p[0];
      this.tip.innerHTML = `<div class="tip-head">${label}</div>${rows}`;
      this.tip.style.display = 'block';
      const hostRect = this.host.getBoundingClientRect();
      const left = Math.min(hostRect.width - 130, Math.max(4, ev.clientX - hostRect.left + 12));
      this.tip.style.left = `${left}px`;
      this.tip.style.top = `${Math.max(4, ev.clientY - hostRect.top - 10)}px`;
    });
    overlay.addEventListener('mouseleave', () => {
      this.tip.style.display = 'none';
      hover.setAttribute('opacity', 0);
    });
  }

  destroy() {
    this.ro.disconnect();
    this.host.innerHTML = '';
  }
}

export function mount(container, spec) {
  const c = new Chart(container, spec?.opts || {});
  c.setData(spec);
  return c;
}

// 经纬度 → SVG 投影（等距近似，保持纵横比）
export function projector(bbox, width, height, pad = 12) {
  const [lon0, lat0, lon1, lat1] = bbox;
  const midLat = (lat0 + lat1) / 2;
  const kx = Math.cos((midLat * Math.PI) / 180);
  const dx = (lon1 - lon0) * kx;
  const dy = lat1 - lat0;
  const scale = Math.min((width - pad * 2) / dx, (height - pad * 2) / dy);
  const ox = (width - dx * scale) / 2;
  const oy = (height - dy * scale) / 2;
  return {
    x: (lon) => ox + (lon - lon0) * kx * scale,
    y: (lat) => height - oy - (lat - lat0) * scale,
    scale,
  };
}

export { svgEl, fmtNum, fmtTime };
