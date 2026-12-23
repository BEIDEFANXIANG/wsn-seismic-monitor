# -*- coding: utf-8 -*-
"""SQLite 访问层。Python 侧为唯一写者（WAL + 批量导入）。"""
import json
import os
import sqlite3

from . import schema

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA_DIR = os.path.join(ROOT, "data")
DB_PATH = os.path.join(DATA_DIR, "app.db")
CATALOG_CSV = os.path.join(DATA_DIR, "catalog.csv")
MODEL_DIR = os.path.join(DATA_DIR, "models")


def ensure_dirs():
    for d in (DATA_DIR, MODEL_DIR):
        os.makedirs(d, exist_ok=True)


def connect(path=None, write=True):
    """打开数据库；write=False 时以只读方式（供服务/校验使用）。"""
    path = path or DB_PATH
    ensure_dirs()
    conn = sqlite3.connect(path, timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    if not write:
        conn.execute("PRAGMA query_only=1")
    return conn


def init_db(conn):
    for ddl in schema.DDL:
        conn.execute(ddl)
    # 版本迁移：老库补列（幂等，不动已有数据）
    ensure_columns(conn, "features", {
        "raw_count": "REAL", "complete_count": "REAL", "mc": "REAL"})
    conn.execute("PRAGMA user_version=%d" % schema.META["schema_version"])


def reset_db(conn):
    """清空业务表（保留结构），用于幂等重建。"""
    for t in ("events", "features", "predictions", "anomaly_scores",
              "stations", "wsn_snapshots", "stats_cache", "model_meta"):
        conn.execute("DELETE FROM %s" % t)


EVENT_COLS = ("id", "time_utc", "lon", "lat", "depth_km", "mag", "place",
              "source", "seq_id", "is_aftershock")


def insert_events(conn, rows):
    payload = [tuple(r[c] for c in EVENT_COLS) for r in rows]
    conn.executemany(
        "INSERT OR REPLACE INTO events (%s) VALUES (%s)"
        % (",".join(EVENT_COLS), ",".join("?" * len(EVENT_COLS))), payload)


def fetch_events(conn, t0=None, t1=None, min_mag=None, limit=None):
    sql = "SELECT * FROM events WHERE 1=1"
    args = []
    if t0:
        sql += " AND time_utc >= ?"
        args.append(t0)
    if t1:
        sql += " AND time_utc <= ?"
        args.append(t1)
    if min_mag is not None:
        sql += " AND mag >= ?"
        args.append(min_mag)
    sql += " ORDER BY time_utc"
    if limit:
        sql += " LIMIT ?"
        args.append(int(limit))
    return [dict(r) for r in conn.execute(sql, args)]


def count_events(conn):
    return int(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0])


# ---------------------------------------------------------------- 特征/结果表
FEATURE_COLS = ("win_start", "win_end", "freq", "max_mag", "mean_mag",
                "log_energy", "b_value", "gap_days", "n_ge3", "std_mag",
                "raw_count", "complete_count", "mc")


def ensure_columns(conn, table, columns):
    """轻量 schema 迁移：缺哪列补哪列，不删数据、不改已有列。

    ``columns``：{列名: 类型声明}。返回本次实际新增的列名列表。
    """
    existing = {r[1] for r in conn.execute("PRAGMA table_info(%s)" % table)}
    added = []
    for name, decl in columns.items():
        if name not in existing:
            conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, name, decl))
            added.append(name)
    if added:
        conn.commit()
    return added


def replace_features(conn, rows):
    conn.execute("DELETE FROM features")
    conn.executemany(
        "INSERT INTO features (%s) VALUES (%s)"
        % (",".join(FEATURE_COLS), ",".join("?" * len(FEATURE_COLS))),
        [tuple(r[c] for c in FEATURE_COLS) for r in rows])


def fetch_features(conn):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM features ORDER BY win_start")]


def replace_predictions(conn, rows):
    conn.execute("DELETE FROM predictions")
    conn.executemany(
        "INSERT INTO predictions (made_at, target_start, target_end, pred_count,"
        " pred_max_mag, actual_count, actual_max_mag, model_version)"
        " VALUES (?,?,?,?,?,?,?,?)",
        [(r["made_at"], r["target_start"], r["target_end"], r["pred_count"],
          r["pred_max_mag"], r.get("actual_count"), r.get("actual_max_mag"),
          r["model_version"]) for r in rows])


def fetch_predictions(conn):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM predictions ORDER BY target_start")]


def replace_anomalies(conn, rows):
    conn.execute("DELETE FROM anomaly_scores")
    conn.executemany(
        "INSERT INTO anomaly_scores (win_start, recon_error, score_smooth, threshold, is_anomaly)"
        " VALUES (?,?,?,?,?)",
        [(r["win_start"], r["recon_error"], r.get("score_smooth"),
          r["threshold"], int(r["is_anomaly"])) for r in rows])


def fetch_anomalies(conn):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM anomaly_scores ORDER BY win_start")]


# ---------------------------------------------------------------- WSN
STATION_COLS = ("node_id", "name", "county", "lon", "lat", "energy_pct",
                "state", "cluster_id", "is_head", "hops_to_sink")


def replace_stations(conn, stations):
    conn.execute("DELETE FROM stations")
    conn.executemany(
        "INSERT INTO stations (%s) VALUES (%s)"
        % (",".join(STATION_COLS), ",".join("?" * len(STATION_COLS))),
        [tuple(s[c] for c in STATION_COLS) for s in stations])


def fetch_stations(conn):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM stations ORDER BY node_id")]


def save_wsn_snapshot(conn, round_no, payload):
    conn.execute(
        "INSERT OR REPLACE INTO wsn_snapshots (round, payload_json, created_at)"
        " VALUES (?,?,datetime('now'))", (round_no, json.dumps(payload, ensure_ascii=False)))
    conn.execute("DELETE FROM wsn_snapshots WHERE round NOT IN "
                 "(SELECT round FROM wsn_snapshots ORDER BY round DESC LIMIT 20)")


def fetch_wsn_snapshot(conn, round_no=None):
    if round_no is None:
        row = conn.execute(
            "SELECT payload_json FROM wsn_snapshots ORDER BY round DESC LIMIT 1").fetchone()
    else:
        row = conn.execute(
            "SELECT payload_json FROM wsn_snapshots WHERE round=?", (round_no,)).fetchone()
    return json.loads(row[0]) if row else None


# ---------------------------------------------------------------- 缓存/元信息
def cache_put(conn, key, payload):
    conn.execute(
        "INSERT OR REPLACE INTO stats_cache (key, payload_json, computed_at)"
        " VALUES (?,?,datetime('now'))", (key, json.dumps(payload, ensure_ascii=False)))


def cache_get(conn, key):
    row = conn.execute(
        "SELECT payload_json FROM stats_cache WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def save_model_meta(conn, version, arch, metrics):
    conn.execute(
        "INSERT OR REPLACE INTO model_meta (version, trained_at, arch_json, metrics_json)"
        " VALUES (?, datetime('now'), ?, ?)",
        (version, json.dumps(arch, ensure_ascii=False),
         json.dumps(metrics, ensure_ascii=False)))


def fetch_model_meta(conn):
    row = conn.execute(
        "SELECT * FROM model_meta ORDER BY trained_at DESC LIMIT 1").fetchone()
    if not row:
        return None
    return {"version": row["version"],
            "trained_at": row["trained_at"],
            "arch": json.loads(row["arch_json"]),
            "metrics": json.loads(row["metrics_json"])}


def checkpoint(conn):
    """把 WAL 落盘，保证其他进程（Node）立即读到最新数据。"""
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except Exception:
        pass
