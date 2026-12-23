// 实时监测仿真端到端自检：启动 → 收 SSE → 校验检出质量 → 停止
// 用法： node scripts/live_check.mjs [baseUrl]
const BASE = process.argv[2] || 'http://127.0.0.1:8700';
const SPEED = 7200;
const RUN_MS = 12000;

async function j(path, opts) {
  const res = await fetch(BASE + path, { signal: AbortSignal.timeout(20000), ...opts });
  const body = await res.json().catch(() => null);
  return { res, body };
}

const results = [];
const ok = (name, pass, detail = '') => {
  results.push({ name, pass, detail });
  console.log(`${pass ? '✔' : '✘'}  ${name}${detail ? '  — ' + detail : ''}`);
};

async function main() {
  console.log(`\n实时仿真自检 → ${BASE}\n`);

  const st0 = await j('/api/live/status');
  ok('初始状态可读', st0.res.ok && st0.body?.ok === true,
    `running=${st0.body?.data?.running}`);

  // 订阅 SSE
  const ctrl = new AbortController();
  const frames = [];
  const sse = (async () => {
    try {
      const res = await fetch(`${BASE}/api/stream`, { signal: ctrl.signal });
      const reader = res.body.getReader();
      const dec = new TextDecoder();
      let buf = '';
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let cut;
        while ((cut = buf.indexOf('\n\n')) >= 0) {
          const chunk = buf.slice(0, cut);
          buf = buf.slice(cut + 2);
          const line = chunk.split('\n').find((l) => l.startsWith('data: '));
          if (!line) continue;
          try { frames.push(JSON.parse(line.slice(6))); } catch { /* ignore */ }
        }
      }
    } catch { /* 中止 */ }
  })();

  const start = await j('/api/live/start', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ scenario: 'aftershock2019', speed: SPEED }),
  });
  ok('启动仿真', start.res.ok && start.body?.data?.running === true,
    `speed=${start.body?.data?.speed}`);

  await new Promise((r) => setTimeout(r, RUN_MS));

  const st = await j('/api/live/status');
  const d = st.body?.data || {};
  const s = d.stats || {};
  ok('时钟在推进', Number(d.elapsed_sim_s) > 3600, `已推进 ${Math.round(d.elapsed_sim_s / 3600)} 模拟小时`);
  ok('有事件被回放', s.replayed > 5, `回放 ${s.replayed} 起`);
  ok('有节点级检测', s.node_detections > 20, `触发 ${s.node_detections} 次`);
  ok('有关联结果', s.associations > 0, `成事件 ${s.associations} 起`);
  ok('检出能与真值匹配', s.matched > 0, `匹配 ${s.matched} 起`);
  ok('定位误差合理', s.mean_loc_err === null || s.mean_loc_err < 40,
    `平均 ${s.mean_loc_err} km`);
  ok('震级误差合理', s.mean_mag_err === null || s.mean_mag_err < 1.0,
    `平均 ${s.mean_mag_err}`);

  const kinds = frames.reduce((acc, f) => { acc[f.kind] = (acc[f.kind] || 0) + 1; return acc; }, {});
  ok('收到 SSE live 帧', frames.length > 0,
    `tick=${kinds.tick || 0} node_detect=${kinds.node_detect || 0} event=${kinds.event || 0} warning=${kinds.warning || 0}`);
  ok('SSE 含逐条检出', (kinds.event || 0) > 0, `event 帧 ${kinds.event || 0} 条`);

  const ev = frames.filter((f) => f.kind === 'event' && f.waveform);
  ok('检出带合成波形', ev.length > 0, ev.length ? `${ev[0].waveform.points.length} 点` : '未收到');

  // ---- 时间线：M-T 图与事件地图的数据源 ----
  const tl1 = await j('/api/live/timeline?after=0&limit=5000');
  const t1 = tl1.body?.data || {};
  ok('时间线返回已发生事件', tl1.res.ok && t1.released > 0,
    `released=${t1.released} / total=${t1.total}`);
  const first = (t1.events || [])[0];
  ok('时间线字段完整', !!first && first.time_utc && first.lon != null
    && first.lat != null && first.mag != null, first ? `M${first.mag} ${first.time_utc}` : '空');
  ok('时间线事件数不超过已释放', (t1.events || []).length <= t1.released);

  await new Promise((r) => setTimeout(r, 1500));
  const tl2 = await j('/api/live/timeline?after=0&limit=5000');
  const t2 = tl2.body?.data || {};
  ok('时间线单调增长', t2.released >= t1.released, `${t1.released} → ${t2.released}`);
  const from = Math.max(0, (t1.events || []).length - 1);
  const tl3 = await j(`/api/live/timeline?after=${from}&limit=5000`);
  const t3 = tl3.body?.data || {};
  ok('增量拉取序号连续', (t3.events || []).length === Math.max(0, t3.released - from),
    `after=${from} 回 ${(t3.events || []).length} 条`);

  const stop = await j('/api/live/stop', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
  ok('停止仿真', stop.res.ok && stop.body?.data?.running === false);

  await new Promise((r) => setTimeout(r, 2500));
  const before = frames.length;
  await new Promise((r) => setTimeout(r, 2000));
  ok('停止后不再有新帧', frames.length === before, `停后新增 ${frames.length - before} 帧`);

  ctrl.abort();
  await sse;

  const failed = results.filter((r) => !r.pass);
  console.log(`\n共 ${results.length} 项，通过 ${results.length - failed.length}，失败 ${failed.length}`);
  if (failed.length) {
    failed.forEach((f) => console.log(`  · ${f.name} — ${f.detail}`));
    process.exit(1);
  }
  console.log('实时仿真自检通过 ✅\n');
}

main().catch((e) => { console.error(e); process.exit(1); });
