// 端到端自检：逐个接口 + SSE 预警链路
// 用法： node scripts/e2e_check.mjs [baseUrl]
const BASE = process.argv[2] || 'http://127.0.0.1:8700';

const results = [];
function record(name, ok, detail) {
  results.push({ name, ok, detail });
  console.log(`${ok ? '✔' : '✘'}  ${name}${detail ? '  — ' + detail : ''}`);
}

async function getJson(path) {
  const res = await fetch(BASE + path, { signal: AbortSignal.timeout(15000) });
  const body = await res.json();
  return { res, body };
}

async function checkEndpoint(path, validate) {
  try {
    const { res, body } = await getJson(path);
    if (!res.ok || !body.ok) {
      record(`${path}`, false, `HTTP ${res.status} ${body?.error?.code || ''}`);
      return null;
    }
    const detail = validate ? validate(body.data) : '';
    record(`${path}`, true, detail || `HTTP 200`);
    return body.data;
  } catch (e) {
    record(`${path}`, false, e.message);
    return null;
  }
}

async function main() {
  console.log(`\n端到端自检 → ${BASE}\n`);

  const health = await checkEndpoint('/api/health', (d) =>
    `status=${d.status} python=${d.python?.ready ? 'ready' : 'down'} db=${d.db?.ok ? 'ok' : 'bad'}`);

  await checkEndpoint('/api/meta', (d) => `${d.data?.events} 条事件 / 模型 ${d.model?.version || '—'}`);
  await checkEndpoint('/api/events?limit=5', (d) => `${d.returned}/${d.total} 条`);
  await checkEndpoint('/api/stats/summary', (d) => `Mc=${d.mc} b=${d.b_value}`);
  await checkEndpoint('/api/stats/gr', (d) => `b=${d.b} R²=${d.r2} 点=${d.points?.length}`);
  await checkEndpoint('/api/stats/mt', (d) => `${d.points?.length} 点`);
  const topo = await checkEndpoint('/api/topology', (d) =>
    `${d.stations?.length} 节点 / ${d.snapshot?.clusters?.length} 簇 / ${d.snapshot?.links?.length} 边`);
  await checkEndpoint('/api/predict?range=20', (d) => `${d.points?.length} 点, 改进 ${d.improvement_pct?.count}%`);
  const anom = await checkEndpoint('/api/anomaly', (d) => `${d.anomalies}/${d.count} 异常, F1=${d.evaluation?.f1}`);
  await checkEndpoint('/api/warnings/recent', (d) => `${d.items?.length} 条`);

  // 静态资源
  for (const p of ['/', '/js/dashboard.js', '/js/charts.js', '/css/dashboard.css']) {
    try {
      const r = await fetch(BASE + p, { signal: AbortSignal.timeout(10000) });
      record(`静态 ${p}`, r.ok, `${r.status} ${r.headers.get('content-type')}`);
    } catch (e) {
      record(`静态 ${p}`, false, e.message);
    }
  }

  // SSE + 预警
  if (!health?.python?.ready) {
    record('SSE 预警链路', false, 'Python 计算服务未就绪，跳过');
  } else {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 12000);
    try {
      const stream = await fetch(`${BASE}/api/stream`, { signal: ctrl.signal });
      if (!stream.ok || !stream.body) throw new Error(`SSE HTTP ${stream.status}`);
      const reader = stream.body.getReader();
      const dec = new TextDecoder();
      let buf = '';
      const ssePromise = (async () => {
        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          buf += dec.decode(value, { stream: true });
          const m = /event: warning\ndata: (.+)\n\n/.exec(buf);
          if (m) return JSON.parse(m[1]);
        }
        return null;
      })();

      await new Promise((r) => setTimeout(r, 300));
      const t0 = Date.now();
      const res = await fetch(`${BASE}/api/simulate/warning`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: '{}', signal: AbortSignal.timeout(20000),
      });
      const body = await res.json();
      record('/api/simulate/warning', res.ok && body.ok,
        body.ok ? `${body.data.level.name} · ${body.data.latency_ms.total}ms · ${body.data.hops} 跳` : body.error?.message);

      const evt = await Promise.race([ssePromise, new Promise((r) => setTimeout(() => r(null), 6000))]);
      record('SSE 预警事件', !!evt, evt ? `延迟 ${Date.now() - t0} ms · ${evt.level?.name}` : '未收到事件');
      ctrl.abort();
    } catch (e) {
      record('SSE 预警链路', false, e.message);
    } finally {
      clearTimeout(timer);
    }
  }

  const failed = results.filter((r) => !r.ok);
  console.log(`\n共 ${results.length} 项，通过 ${results.length - failed.length}，失败 ${failed.length}`);
  if (failed.length) {
    console.log('\n失败项：');
    failed.forEach((f) => console.log(`  · ${f.name} — ${f.detail}`));
    process.exit(1);
  }
  console.log('端到端自检通过 ✅\n');
}

main().catch((e) => { console.error(e); process.exit(1); });
