// 服务层测试：路由、参数校验、静态资源与降级语义
import assert from 'node:assert/strict';
import test from 'node:test';
import { dbReady } from '../db.js';
import { createApp } from '../index.js';

async function withServer(fn) {
  const app = createApp();
  await new Promise((r) => app.listen(0, '127.0.0.1', r));
  const base = `http://127.0.0.1:${app.address().port}`;
  try {
    await fn(base);
  } finally {
    await new Promise((r) => app.close(r));
  }
}

const json = async (url, opts) => {
  const res = await fetch(url, opts);
  const body = await res.json().catch(() => null);
  return { res, body };
};

test('健康检查返回统一信封', async () => {
  await withServer(async (base) => {
    const { res, body } = await json(`${base}/api/health`);
    assert.equal(res.status, 200);
    assert.equal(body.ok, true);
    assert.ok(body.data.status === 'ok' || body.data.status === 'degraded');
    assert.ok('python' in body.data && 'db' in body.data);
  });
});

test('未知接口返回 404 与错误码', async () => {
  await withServer(async (base) => {
    const { res, body } = await json(`${base}/api/does-not-exist`);
    assert.equal(res.status, 404);
    assert.equal(body.ok, false);
    assert.equal(body.error.code, 'not_found');
  });
});

test('方法不匹配不会误命中 GET 路由', async () => {
  await withServer(async (base) => {
    const { res } = await json(`${base}/api/stats/summary`, { method: 'POST', body: '{}' });
    assert.equal(res.status, 404);
  });
});

test('非法参数被拒绝', async () => {
  await withServer(async (base) => {
    const bad = await json(`${base}/api/events?min_mag=abc`);
    assert.equal(bad.res.status, 400);
    assert.equal(bad.body.error.code, 'bad_param');

    const badDate = await json(`${base}/api/events?from=2019-13-40`);
    assert.equal(badDate.res.status, 400);
  });
});

test('limit 被夹紧到上限', async () => {
  if (!dbReady()) return;
  await withServer(async (base) => {
    const { res, body } = await json(`${base}/api/events?limit=99999`);
    assert.equal(res.status, 200);
    assert.ok(body.data.returned <= 5000);
  });
});

test('静态首页与脚本可访问', async () => {
  await withServer(async (base) => {
    const page = await fetch(`${base}/`);
    assert.equal(page.status, 200);
    assert.match(page.headers.get('content-type'), /text\/html/);
    const html = await page.text();
    assert.match(html, /宜宾市 WSN 地震监测预警平台/);

    const js = await fetch(`${base}/js/dashboard.js`);
    assert.equal(js.status, 200);
    assert.match(js.headers.get('content-type'), /javascript/);
  });
});

test('路径穿越被拦截', async () => {
  await withServer(async (base) => {
    for (const p of ['/../package.json', '/..%2fpackage.json', '/css/../../server/index.js']) {
      const res = await fetch(`${base}${p}`);
      assert.ok([403, 404].includes(res.status), `${p} 返回 ${res.status}`);
    }
  });
});

test('ETag 命中返回 304', async () => {
  await withServer(async (base) => {
    const first = await fetch(`${base}/css/base.css`);
    const etag = first.headers.get('etag');
    assert.ok(etag);
    const second = await fetch(`${base}/css/base.css`, { headers: { 'If-None-Match': etag } });
    assert.equal(second.status, 304);
  });
});

test('坏 JSON 请求体返回 400', async () => {
  await withServer(async (base) => {
    const res = await fetch(`${base}/api/simulate/warning`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{bad',
    });
    assert.equal(res.status, 400);
  });
});

test('数据接口在依赖缺失时给出 503 而非崩溃', async () => {
  await withServer(async (base) => {
    const res = await fetch(`${base}/api/stats/summary`);
    assert.ok([200, 503].includes(res.status));
    const body = await res.json();
    if (res.status === 503) {
      assert.equal(body.ok, false);
      assert.equal(body.error.code, 'not_ready');
    }
  });
});
