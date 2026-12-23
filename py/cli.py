# -*- coding: utf-8 -*-
"""文件式桥接入口（Node ↔ Python 的降级通道，或批处理调用）。

用法：
    python py/cli.py health --out tmp/health.json
    python py/cli.py simulate --args "{\"event_id\": 1200}" --out tmp/warn.json
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core import db                                    # noqa: E402
from core.wsn import simulate as wsn_sim                # noqa: E402

COMMANDS = {
    "health": lambda body: _health(),
    "catalog": lambda body: _catalog(body),
    "summary": lambda body: _cache("summary"),
    "gr": lambda body: _cache("gr"),
    "mt": lambda body: _cache("mt"),
    "predict": lambda body: _predict(body),
    "anomaly": lambda body: _anomaly(body),
    "topology": lambda body: _topology(),
    "model": lambda body: _model(),
    "simulate": lambda body: _simulate(body),
}


def _conn(write=False):
    return db.connect(write=write)


def _health():
    conn = _conn()
    out = {"status": "ok", "events": db.count_events(conn),
           "model": (db.fetch_model_meta(conn) or {}).get("version")}
    conn.close()
    return out


def _catalog(body):
    conn = _conn()
    rows = db.fetch_events(conn, t0=body.get("from"), t1=body.get("to"),
                           min_mag=body.get("min_mag"), limit=int(body.get("limit", 800)))
    out = {"events": rows, "total": db.count_events(conn)}
    conn.close()
    return out


def _cache(key):
    conn = _conn()
    val = db.cache_get(conn, key)
    conn.close()
    return val or {}


def _predict(body):
    conn = _conn()
    rows = db.fetch_predictions(conn)
    metrics = db.cache_get(conn, "model_metrics") or {}
    conn.close()
    n = int(body.get("range", 120))
    return {"points": rows[-n:] if n else rows,
            "metrics": metrics.get("lstm"),
            "improvement_pct": metrics.get("improvement_pct")}


def _anomaly(body):
    conn = _conn()
    rows = db.fetch_anomalies(conn)
    metrics = db.cache_get(conn, "model_metrics") or {}
    conn.close()
    return {"points": rows, "evaluation": metrics.get("ae")}


def _topology():
    conn = _conn()
    out = {"stations": db.fetch_stations(conn),
           "snapshot": db.fetch_wsn_snapshot(conn),
           "summary": db.cache_get(conn, "wsn_summary")}
    conn.close()
    return out


def _model():
    conn = _conn()
    out = {"meta": db.fetch_model_meta(conn), "history": db.cache_get(conn, "history") or []}
    conn.close()
    return out


def _simulate(body):
    conn = _conn()
    event = None
    if body.get("event_id"):
        row = conn.execute("SELECT * FROM events WHERE id=?", (int(body["event_id"]),)).fetchone()
        event = dict(row) if row else None
    out = wsn_sim.warning(conn, event)
    conn.close()
    return out


def main():
    ap = argparse.ArgumentParser(description="Python 计算服务 CLI 桥接")
    ap.add_argument("command", choices=sorted(COMMANDS))
    ap.add_argument("--args", default="{}")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    db.ensure_dirs()
    conn = db.connect()
    db.init_db(conn)
    conn.close()

    try:
        body = json.loads(a.args)
        data = COMMANDS[a.command](body)
        payload = {"ok": True, "data": data}
        code = 0
    except Exception as e:
        payload = {"ok": False, "error": {"code": "cli", "message": str(e)}}
        code = 1
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    sys.exit(code)


if __name__ == "__main__":
    main()
