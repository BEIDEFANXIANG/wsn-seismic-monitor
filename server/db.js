// SQLite 只读访问层（node:sqlite，Node ≥ 22.5 内置）
import fs from 'node:fs';
import { DatabaseSync } from 'node:sqlite';
import { DB_PATH } from './config.js';

let db = null;

export function dbReady() {
  return fs.existsSync(DB_PATH);
}

export function open() {
  if (!dbReady()) {
    throw Object.assign(new Error('数据库不存在，请先运行 npm run bootstrap'), { code: 'db_missing' });
  }
  if (!db) {
    db = new DatabaseSync(DB_PATH);
    db.exec('PRAGMA query_only=1');   // 只读：写库由 Python 侧负责
  }
  return db;
}

export function all(sql, params = []) {
  return open().prepare(sql).all(...params).map((r) => ({ ...r }));
}

export function get(sql, params = []) {
  const row = open().prepare(sql).get(...params);
  return row ? { ...row } : null;
}

export function close() {
  if (db) { try { db.close(); } catch {} db = null; }
}
