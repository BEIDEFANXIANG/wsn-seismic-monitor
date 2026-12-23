// SSE 推送：预警广播与心跳
const clients = new Set();

export function addClient(res) {
  res.writeHead(200, {
    'Content-Type': 'text/event-stream; charset=utf-8',
    'Cache-Control': 'no-cache, no-transform',
    Connection: 'keep-alive',
    'X-Accel-Buffering': 'no',
  });
  res.write(': connected\n\n');
  clients.add(res);
  const kick = () => { try { res.write(': ping\n\n'); } catch { /* ignore */ } };
  kick();
  res.on('close', () => clients.delete(res));
}

export function broadcast(event, data) {
  const payload = `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
  for (const c of clients) {
    try { c.write(payload); } catch { clients.delete(c); }
  }
}

export function clientCount() {
  return clients.size;
}

export function startHeartbeat() {
  setInterval(() => {
    for (const c of clients) {
      try { c.write(': heartbeat\n\n'); } catch { clients.delete(c); }
    }
  }, 15000).unref?.();
}
