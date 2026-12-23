// 实时仿真桥接：订阅 Python 的 /live/stream，再广播给所有浏览器
import { PY_BASE, PY_BRIDGE } from './config.js';
import { broadcast } from './sse.js';

const state = { connected: false, attempts: 0, lastError: null, received: 0 };
let started = false;
let controller = null;

export function liveBridgeState() {
  return { ...state, bridge: PY_BRIDGE };
}

export function startLiveBridge() {
  if (PY_BRIDGE === 'cli') return;      // 命令行桥接不支持长连接
  if (started) return;
  started = true;
  connect();
}

export function stopLiveBridge() {
  started = false;
  if (controller) {
    try { controller.abort(); } catch { /* ignore */ }
    controller = null;
  }
  state.connected = false;
}

async function connect() {
  if (!started) return;
  controller = new AbortController();
  try {
    const res = await fetch(`${PY_BASE}/live/stream`, {
      headers: { Accept: 'text/event-stream' },
      signal: controller.signal,
    });
    if (!res.ok || !res.body) throw new Error(`SSE HTTP ${res.status}`);
    state.connected = true;
    state.attempts = 0;
    state.lastError = null;

    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    while (started) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let cut;
      while ((cut = buf.indexOf('\n\n')) >= 0) {
        const chunk = buf.slice(0, cut);
        buf = buf.slice(cut + 2);
        const line = chunk.split('\n').find((l) => l.startsWith('data: '));
        if (!line) continue;                       // 心跳/注释行
        try {
          const item = JSON.parse(line.slice(6));
          state.received += 1;
          broadcast('live', item);
        } catch { /* 跳过坏帧 */ }
      }
    }
  } catch (e) {
    state.lastError = e.name === 'AbortError' ? null : String(e.message || e);
  } finally {
    state.connected = false;
    if (started) scheduleReconnect();
  }
}

function scheduleReconnect() {
  state.attempts += 1;
  const delay = [1000, 3000, 10000][Math.min(state.attempts - 1, 2)];
  setTimeout(() => { if (started) connect(); }, delay).unref?.();
}
