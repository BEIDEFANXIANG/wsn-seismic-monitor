# -*- coding: utf-8 -*-
"""Python 计算服务（仅标准库 http.server）。

职责：目录/统计/特征/预测/异常/拓扑的只读查询，以及预警模拟与重算触发。
写库仍由 pipeline 完成，本服务默认以只读方式打开数据库。
"""
import argparse
import json
import os
import queue
import sys
import threading
import time
import traceback
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core import db                                     # noqa: E402
from core.live.engine import ENGINE                     # noqa: E402
from core.wsn import simulate as wsn_sim                 # noqa: E402

START_TS = time.time()


def _int(q, key, default):
    try:
        return int(q.get(key, [default])[0])
    except (TypeError, ValueError):
        return default


def _float(q, key, default):
    try:
        return float(q.get(key, [default])[0])
    except (TypeError, ValueError):
        return default


def _conn(write=False):
    return db.connect(write=write)


# ---------------------------------------------------------------- 路由处理
def handle_health(q, body):
    status = {"status": "ok", "service": "wsn-py", "uptime_s": round(time.time() - START_TS, 1)}
    try:
        conn = _conn()
        status["events"] = db.count_events(conn)
        status["model"] = (db.fetch_model_meta(conn) or {}).get("version")
        status["db"] = os.path.basename(db.DB_PATH)
        conn.close()
    except Exception as e:
        status["status"] = "degraded"
        status["error"] = str(e)
    return status


def handle_catalog(q, body):
    t0 = q.get("from", [None])[0]
    t1 = q.get("to", [None])[0]
    min_mag = q.get("min_mag", [None])[0]
    limit = _int(q, "limit", 800)
    conn = _conn()
    rows = db.fetch_events(conn, t0=t0, t1=t1,
                           min_mag=float(min_mag) if min_mag else None,
                           limit=max(1, min(limit, 5000)))
    total = db.count_events(conn)
    conn.close()
    return {"events": rows, "total": total, "returned": len(rows)}


def handle_summary(q, body):
    conn = _conn()
    s = db.cache_get(conn, "summary")
    conn.close()
    if not s:
        raise RuntimeError("统计缓存为空，请先运行 pipeline")
    return s


def handle_gr(q, body):
    conn = _conn()
    g = db.cache_get(conn, "gr")
    conn.close()
    if not g:
        raise RuntimeError("G-R 缓存为空")
    return g


def handle_mt(q, body):
    conn = _conn()
    m = db.cache_get(conn, "mt") or {"points": []}
    conn.close()
    return m


def handle_features(q, body):
    conn = _conn()
    rows = db.fetch_features(conn)
    conn.close()
    limit = _int(q, "limit", 0)
    if limit:
        rows = rows[-limit:]
    return {"rows": rows, "count": len(rows)}


def handle_predict(q, body):
    conn = _conn()
    rows = db.fetch_predictions(conn)
    metrics = db.cache_get(conn, "model_metrics") or {}
    conn.close()
    n = _int(q, "range", 120)
    rows = rows[-n:] if n > 0 else rows
    return {"points": rows, "metrics": metrics.get("lstm"),
            "naive": metrics.get("naive"),
            "improvement_pct": metrics.get("improvement_pct"),
            "version": metrics.get("version")}


def handle_anomaly(q, body):
    conn = _conn()
    rows = db.fetch_anomalies(conn)
    metrics = db.cache_get(conn, "model_metrics") or {}
    conn.close()
    n = _int(q, "range", 0)
    if n > 0:
        rows = rows[-n:]
    ae = metrics.get("ae") or {}
    return {"points": rows, "threshold": ae.get("threshold"),
            "evaluation": ae, "count": len(rows)}


def handle_topology(q, body):
    conn = _conn()
    stations = db.fetch_stations(conn)
    snap = db.fetch_wsn_snapshot(conn)
    summary = db.cache_get(conn, "wsn_summary")
    conn.close()
    if not stations:
        raise RuntimeError("尚未生成 WSN 拓扑，请运行 pipeline 的 wsn 阶段")
    return {"stations": stations, "snapshot": snap, "summary": summary}


def handle_model(q, body):
    conn = _conn()
    meta = db.fetch_model_meta(conn)
    hist = db.cache_get(conn, "history") or []
    conn.close()
    return {"meta": meta, "history": hist}


def handle_simulate(q, body):
    event_id = (body or {}).get("event_id")
    conn = _conn()
    event = None
    if event_id:
        row = conn.execute("SELECT * FROM events WHERE id=?", (int(event_id),)).fetchone()
        event = dict(row) if row else None
    res = wsn_sim.warning(conn, event)
    conn.close()
    return res


def handle_refresh(q, body):
    """触发重算：目前支持 wsn 与 train 两个阶段。"""
    stage = (body or {}).get("stage", "wsn")
    from core.models import train as train_mod
    from core.wsn import simulate as sim

    conn = db.connect()          # 需要写权限
    db.init_db(conn)
    events = db.fetch_events(conn)
    if not events:
        raise RuntimeError("目录为空")
    out = {}
    if stage in ("wsn", "all"):
        r = sim.run(conn, events, rounds=int((body or {}).get("rounds", 48)))
        out["wsn"] = r["summary"]
    if stage in ("train", "all"):
        m, _, _, _ = train_mod.run(events, conn, epochs=int((body or {}).get("epochs", 60)),
                                   verbose=False)
        out["metrics"] = m
    conn.close()
    return out


def handle_live_status(q, body):
    return ENGINE.status()


def handle_live_start(q, body):
    body = body or {}
    return ENGINE.start(body.get("scenario", "aftershock2019"), body.get("speed", 1800))


def handle_live_stop(q, body):
    return ENGINE.stop()


def handle_live_feed(q, body):
    since = _int(q, "since", 0)
    items = ENGINE.feed(since, limit=_int(q, "limit", 100))
    return {"items": items, "seq": ENGINE.status()["seq"], "running": ENGINE.running}


def handle_live_timeline(q, body):
    """已释放的场景事件（仿真已发生），供 M-T 图与事件地图使用。"""
    return ENGINE.timeline(after=_int(q, "after", 0), limit=_int(q, "limit", 3000))


def handle_decision(q, body):
    """综合决策状态：状态机 + 原因码 + 证据链（T07）。"""
    snap = ENGINE.decision.snapshot()
    snap["live_running"] = ENGINE.running
    snap["sim_time"] = ENGINE.status().get("sim_time")
    try:
        conn = db.connect(write=False)
        try:
            meta = db.fetch_model_meta(conn) or {}
        finally:
            conn.close()
        snap["model_versions"] = {"model": meta.get("version"), "simulation": True}
    except Exception:
        snap["model_versions"] = {"model": None, "simulation": True}
    return snap


ROUTES = [
    ("GET", "/health", handle_health),
    ("GET", "/catalog", handle_catalog),
    ("GET", "/stats/summary", handle_summary),
    ("GET", "/stats/gr", handle_gr),
    ("GET", "/stats/mt", handle_mt),
    ("GET", "/features", handle_features),
    ("GET", "/predict", handle_predict),
    ("GET", "/anomaly", handle_anomaly),
    ("GET", "/topology", handle_topology),
    ("GET", "/model", handle_model),
    ("POST", "/simulate/warning", handle_simulate),
    ("POST", "/analysis/refresh", handle_refresh),
    ("GET", "/live/status", handle_live_status),
    ("POST", "/live/start", handle_live_start),
    ("POST", "/live/stop", handle_live_stop),
    ("GET", "/live/feed", handle_live_feed),
    ("GET", "/live/timeline", handle_live_timeline),
    ("GET", "/decision", handle_decision),
]


class Handler(BaseHTTPRequestHandler):
    server_version = "wsn-py/0.1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):      # 精简日志
        sys.stderr.write("[py] %s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, code, payload):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _dispatch(self, method):
        t0 = time.time()
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        q = parse_qs(parsed.query)

        if method == "GET" and path == "/live/stream":
            self._serve_live_stream()
            return

        body = {}
        if method == "POST":
            n = int(self.headers.get("Content-Length") or 0)
            if n:
                try:
                    body = json.loads(self.rfile.read(n).decode("utf-8"))
                except Exception:
                    body = {}
        for (m, p, fn) in ROUTES:
            if m == method and p == path:
                try:
                    data = fn(q, body)
                    self._send(200, {"ok": True, "data": data,
                                     "meta": {"took_ms": int((time.time() - t0) * 1000)}})
                except Exception as e:
                    traceback.print_exc()
                    self._send(500, {"ok": False, "error": {
                        "code": "internal", "message": str(e)}})
                return
        self._send(404, {"ok": False, "error": {
            "code": "not_found", "message": "%s %s" % (method, path)}})

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _serve_live_stream(self):
        """SSE：把引擎事件流写给订阅方（Node 只开一条连接再广播给浏览器）。"""
        q = ENGINE.subscribe()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "close")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.close_connection = True
        try:
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while True:
                try:
                    item = q.get(timeout=15.0)
                    data = json.dumps(item, ensure_ascii=False)
                    self.wfile.write(("event: live\ndata: %s\n\n" % data).encode("utf-8"))
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            ENGINE.unsubscribe(q)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")
        self.end_headers()


def _already_serving(host, port):
    """端口上是否已有实例在应答（Windows 的 SO_REUSEADDR 会让重复绑定"看似成功"）。"""
    import urllib.request
    try:
        with urllib.request.urlopen("http://%s:%d/health" % (host, port), timeout=1.2) as r:
            return r.status == 200
    except Exception:
        return False


def _parent_alive(ppid):
    """父进程是否还活着。只有"进程不存在"才判死；无权限查询时保守地认为存活。"""
    if os.name != "nt":
        try:
            os.kill(ppid, 0)
            return True
        except PermissionError:
            return True
        except OSError:
            return False
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    ERROR_INVALID_PARAMETER = 87
    handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(ppid))
    if not handle:
        return ctypes.get_last_error() != ERROR_INVALID_PARAMETER
    try:
        code = ctypes.c_ulong()
        if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True                      # 查不到就保守地认为还活着
        return code.value == STILL_ACTIVE
    finally:
        k32.CloseHandle(handle)


def _watch_parent(httpd, interval=5.0, strikes=2):
    """启动它的终端/会话/任务包装器一旦退出，本服务随之关闭并释放端口。

    连续两次判定为"已退出"才动作，避免权限受限或瞬时错误导致误杀。
    """
    ppid = os.getppid()
    if ppid <= 0 or not _parent_alive(ppid):
        return          # 启动时父进程就不可见（容器/包装器场景）→ 不启用看门狗
    misses = 0
    while True:
        time.sleep(interval)
        if _parent_alive(ppid):
            misses = 0
            continue
        misses += 1
        if misses >= strikes:
            print("父进程已退出，计算服务自动关闭（释放端口）", flush=True)
            httpd.shutdown()
            return


def serve(port=8701, host="127.0.0.1"):
    db.ensure_dirs()
    if _already_serving(host, port):
        print("错误：端口 %d 上已有计算服务在运行。" % port, flush=True)
        print("      请先停止旧实例（scripts\\run_dev.cmd -Stop 或结束对应 python 进程），"
              "或改用 --port 指定其他端口。", flush=True)
        sys.exit(2)
    conn = db.connect()
    db.init_db(conn)
    conn.close()
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    if os.environ.get("EXIT_WITH_PARENT", "1") != "0":
        threading.Thread(target=_watch_parent, args=(httpd,), daemon=True).start()
    print("Python 计算服务已启动: http://%s:%d" % (host, port), flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=int(os.environ.get("PY_PORT", 8701)))
    ap.add_argument("--host", default="127.0.0.1")
    a = ap.parse_args()
    serve(a.port, a.host)
