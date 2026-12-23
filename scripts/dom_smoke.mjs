// 前端 DOM 冒烟测试：用最小 DOM 桩在 Node 中跑通 dashboard.js 的渲染逻辑
// 用法：先启动服务，然后 node scripts/dom_smoke.mjs [baseUrl]
import assert from 'node:assert/strict';

const BASE = process.argv[2] || 'http://127.0.0.1:8700';

/* ---------------------------------------------------------------- DOM 桩 */
class El {
  constructor(tag = 'div') {
    this.tagName = tag;
    this.children = [];
    this.attrs = {};
    this.style = {};
    this.dataset = {};
    this.listeners = {};
    this._text = '';
    this._html = '';
    this._class = '';
    this.hidden = false;
    this.classList = {
      add: (c) => { if (!this._class.includes(c)) this._class += ` ${c}`; },
      remove: (c) => { this._class = this._class.replace(c, '').trim(); },
      toggle: () => {},
      contains: (c) => this._class.includes(c),
    };
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k]; }
  appendChild(c) { this.children.push(c); c.parentNode = this; return c; }
  removeChild(c) { this.children = this.children.filter((x) => x !== c); return c; }
  get firstChild() { return this.children[0] || null; }
  set innerHTML(v) { this._html = String(v); this.children = []; }
  get innerHTML() { return this._html; }
  set textContent(v) { this._text = String(v); }
  get textContent() { return this._text; }
  addEventListener(t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); }
  dispatch(t, ev = {}) { (this.listeners[t] || []).forEach((fn) => fn(ev)); }
  getBoundingClientRect() { return { width: 520, height: 260, left: 0, top: 0, right: 520, bottom: 260 }; }
  querySelectorAll() { return []; }
  getComputedTextLength() { return 24; }
  set className(v) { this._class = String(v); }
  get className() { return this._class; }
}

const IDS = ['badge-data', 'badge-model', 'conn-status', 'btn-warn', 'topo-sub', 'topo',
  'energy-bars', 'map-sub', 'map', 'map-reset', 'pred-sub', 'pred', 'pred-metrics', 'mt-sub', 'mt',
  'anom-sub', 'anom', 'gr-sub', 'gr', 'stat-strip', 'event-pick', 'live-sub', 'live-scenario', 'live-speed', 'live-speed-val',
  'live-toggle', 'live-clock', 'live-feed', 'live-wave', 'live-stats', 'modal', 'modal-level', 'modal-close',
  'modal-body', 'toast'];

const registry = new Map(IDS.map((id) => [id, new El('div')]));

globalThis.document = {
  getElementById: (id) => registry.get(id) || null,
  createElementNS: (ns, tag) => new El(tag),
  createElement: (tag) => new El(tag),
  addEventListener: () => {},
  querySelectorAll: () => [],
  body: new El('body'),
};

class ResizeObserver {
  constructor(cb) { this.cb = cb; }
  observe(t) { setTimeout(() => { try { this.cb([{ target: t }]); } catch { /* ignore */ } }, 0); }
  disconnect() {}
}
globalThis.ResizeObserver = ResizeObserver;

class EventSourceStub {
  constructor() { this.handlers = {}; }
  addEventListener(t, fn) { this.handlers[t] = fn; }
  close() {}
}
globalThis.EventSource = EventSourceStub;
globalThis.window = { EventSource: EventSourceStub, location: { reload: () => {} } };

const realFetch = globalThis.fetch;
const calls = [];
globalThis.fetch = (url, opts) => {
  const target = String(url).startsWith('http') ? url : BASE + url;
  calls.push(target);
  return realFetch(target, opts);
};

/* ---------------------------------------------------------------- 执行 */
const errors = [];
process.on('unhandledRejection', (e) => errors.push(e));
process.on('uncaughtException', (e) => errors.push(e));

console.log(`\n前端 DOM 冒烟测试 → ${BASE}\n`);
await import('../web/js/dashboard.js');

// 等待 boot() 内的并行请求返回
await new Promise((r) => setTimeout(r, 3500));

const id = (x) => registry.get(x);
const checks = [
  ['统计条已渲染', () => assert.match(id('stat-strip').innerHTML, /事件总数/)],
  ['模型徽标已填充', () => assert.match(id('badge-model').textContent, /模型/)],
  ['数据徽标已填充', () => assert.match(id('badge-data').textContent, /条事件/)],
  ['连接状态已更新', () => assert.match(id('conn-status').innerHTML, /运行中|降级|未连接/)],
  ['拓扑副标题', () => assert.match(id('topo-sub').textContent, /节点/)],
  ['能耗条已渲染', () => assert.ok(id('energy-bars').innerHTML.includes('bar'))],
  ['地图副标题', () => assert.match(id('map-sub').textContent, /事件|实时仿真/)],
  ['LSTM 指标卡', () => assert.match(id('pred-metrics').innerHTML, /RMSE/)],
  ['预测副标题', () => assert.match(id('pred-sub').textContent, /预测/)],
  ['异常副标题', () => assert.match(id('anom-sub').textContent, /异常/)],
  ['G-R 副标题', () => assert.match(id('gr-sub').textContent, /b=/)],
  ['M-T 副标题', () => assert.match(id('mt-sub').textContent, /点|实时仿真|达预警/)],
  ['实时面板已初始化', () => assert.match(id('live-sub').textContent, /已停止|不可用|余震|天/)],
  ['实时列表占位', () => assert.ok(id('live-feed').innerHTML.length > 0)],
  ['无未捕获异常', () => assert.equal(errors.length, 0, errors.map((e) => e.message).join('; '))],
];

let failed = 0;
for (const [name, fn] of checks) {
  try { fn(); console.log(`✔  ${name}`); } catch (e) {
    failed += 1;
    console.log(`✘  ${name} — ${e.message}`);
  }
}

// 触发一次「模拟地震预警」，验证弹窗渲染与倒计时
try {
  id('btn-warn').dispatch('click', { currentTarget: id('btn-warn') });
  await new Promise((r) => setTimeout(r, 2500));
  assert.match(id('modal-level').textContent, /预警/);
  assert.match(id('modal-body').innerHTML, /目标区倒计时/);
  assert.equal(id('modal').hidden, false);
  console.log('✔  预警弹窗渲染与倒计时');
} catch (e) {
  failed += 1;
  console.log(`✘  预警弹窗渲染与倒计时 — ${e.message}`);
}

console.log(`\n共 ${checks.length + 1} 项，失败 ${failed}；接口调用 ${calls.length} 次`);
if (failed) process.exit(1);
console.log('前端冒烟测试通过 ✅\n');
process.exit(0);
