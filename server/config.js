// 运行时配置：端口、路径、Python 解释器解析
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));

export const ROOT = path.resolve(__dirname, '..');

// 读取项目根目录下的 .env（若存在），仅填充尚未设置的环境变量
function loadEnv() {
  const file = path.join(ROOT, '.env');
  if (!fs.existsSync(file)) return;
  for (const line of fs.readFileSync(file, 'utf8').split(/\r?\n/)) {
    const m = /^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)\s*$/.exec(line);
    if (!m || line.trim().startsWith('#')) continue;
    const key = m[1];
    let val = m[2].replace(/^["']|["']$/g, '');
    if (process.env[key] === undefined) process.env[key] = val;
  }
}
loadEnv();
export const WEB_DIR = path.join(ROOT, 'web');
export const DATA_DIR = path.join(ROOT, 'data');
export const DB_PATH = process.env.DB_PATH || path.join(DATA_DIR, 'app.db');
export const MODEL_DIR = path.join(DATA_DIR, 'models');

export const PORT = Number(process.env.PORT || 8700);
export const HOST = process.env.HOST || '127.0.0.1';
export const PY_PORT = Number(process.env.PY_PORT || 8701);
export const PY_BASE = process.env.PY_BASE || `http://127.0.0.1:${PY_PORT}`;
export const PY_BRIDGE = (process.env.PY_BRIDGE || 'http').toLowerCase(); // http | cli
export const PY_TIMEOUT = Number(process.env.PY_TIMEOUT || 8000);

const PY_CANDIDATES = [
  process.env.PYTHON,
  'python',
  'python3',
].filter(Boolean);

export const PYTHON = PY_CANDIDATES.find((p) => {
  if (p.includes('\\') || p.includes('/')) return fs.existsSync(p);
  return true; // 交给 PATH 解析
}) || 'python';

export const CONFIG = { ROOT, WEB_DIR, DB_PATH, PORT, HOST, PY_PORT, PY_BASE, PY_BRIDGE, PY_TIMEOUT, PYTHON };
