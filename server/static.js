// 静态资源服务：MIME、ETag、路径穿越防护
import fs from 'node:fs';
import path from 'node:path';
import { WEB_DIR } from './config.js';

export const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.ico': 'image/x-icon',
  '.woff2': 'font/woff2',
  '.map': 'application/json',
};

export function resolveSafe(urlPath) {
  let p = decodeURIComponent((urlPath || '/').split('?')[0]);
  if (p === '/' || p === '') p = '/index.html';
  // 规范化并确认仍在 WEB_DIR 内
  const full = path.normalize(path.join(WEB_DIR, p));
  if (!full.startsWith(WEB_DIR)) return null;
  return full;
}

export function serveStatic(req, res, urlPath) {
  const full = resolveSafe(urlPath);
  if (!full) {
    res.writeHead(403, { 'Content-Type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify({ ok: false, error: { code: 'forbidden', message: '非法路径' } }));
    return true;
  }
  let stat;
  try {
    stat = fs.statSync(full);
    if (stat.isDirectory()) return false;
  } catch {
    return false;
  }
  const ext = path.extname(full).toLowerCase();
  const etag = `W/"${stat.size}-${Math.floor(stat.mtimeMs)}"`;
  if (req.headers['if-none-match'] === etag) {
    res.writeHead(304, { ETag: etag });
    res.end();
    return true;
  }
  res.writeHead(200, {
    'Content-Type': MIME[ext] || 'application/octet-stream',
    'Content-Length': stat.size,
    ETag: etag,
    'Cache-Control': ext === '.html' ? 'no-cache' : 'public, max-age=60',
  });
  fs.createReadStream(full).pipe(res);
  return true;
}
