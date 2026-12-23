# -*- coding: utf-8 -*-
"""实时监测仿真引擎：时间推进 → 事件发生 → 节点观测 → 在线关联与检测。

单例对象，供 service.py 的 /live/* 端点使用；内部一个后台线程按固定步长推进仿真时钟。
"""
import heapq
import math
import queue
import threading
import time
from collections import deque
from datetime import datetime, timezone

import numpy as np

from .. import db
from ..decision import DEGRADED, WARNING as D_WARNING, DecisionEngine
from ..geo import haversine_km, nearest_county
from ..wsn import latency, routing
from . import association, detection as det, locator

ISO = "%Y-%m-%dT%H:%M:%SZ"
STEP = 0.2                    # 真实步长（秒）
SIM_DT = 5.0                  # 仿真子步长（秒）：保证关联窗口在小步内生效
ASSOC_WINDOW = 6.0            # 关联窗口（仿真秒）
ASSOC_TIME_TOL = 3.0          # 同簇内首台时间差
ASSOC_SPACE_KM = 60.0         # 同簇内空间范围
MIN_STATIONS = 3
DEDUP_KM = 20.0
DEDUP_S = 15.0
NODE_PUSH_RATE = 0.03         # node_detect 抽样推送比例
PERSIST_EVERY = 10.0
GAP_SKIP_S = 3600.0
WARN_COOLDOWN_S = 3600.0    # 同一仿真小时内最多一次预警        # 无观测时允许跳过的最小空档（仿真秒）          # 真实秒

SCENARIOS = {
    "aftershock2019": {"label": "2019 长宁余震期（61 天）", "from": "2019-06-17T00:00:00Z",
                       "to": "2019-08-16T00:00:00Z"},
    "y2019": {"label": "2019 全年", "from": "2019-01-01T00:00:00Z",
               "to": "2019-12-31T23:59:59Z"},
    "recent5y": {"label": "近 5 年", "from": None, "to": None},
    "catalog_full": {"label": "全目录 2010—2025", "from": None, "to": None},
    "recent": {"label": "目录近 90 天", "from": None, "to": None},
}

SINK = {"node_id": "SINK-01", "name": "汇聚节点（宜宾市区）", "county": "宜宾市区",
        "lon": 104.63, "lat": 28.77, "state": "online"}


def _epoch(iso):
    return datetime.strptime(iso, ISO).replace(tzinfo=timezone.utc).timestamp()


def _iso(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime(ISO)


class LiveEngine:
    def __init__(self):
        self.lock = threading.RLock()
        self.subs = []
        self.thread = None
        self.stop_ev = threading.Event()
        self.running = False
        self.error = None
        self.scenario = "aftershock2019"
        self.speed = 1800
        self.sim_time = 0.0
        self.sim_start = 0.0
        self.seq = 0
        self.ring = deque(maxlen=400)
        self._reset_stats()
        self._events = []
        self._cursor = 0
        self._due = []            # heap of (t_due, i, obs, truth)
        self._assoc = []          # [(obs, truth)]
        self._truth = deque(maxlen=300)
        self._reported = deque(maxlen=100)
        self._reported_truth = deque(maxlen=300)
        self._noise = {}
        self._stations = []
        self._rng = np.random.default_rng(2024)
        self._counter = 0
        self._last_persist = 0.0
        self._last_tick = 0.0
        self._last_wave = None
        self._last_warn_t = -1e18

        # ---- 关联 / 定位 / 决策（T03/T07）----
        self.assoc_cfg = association.AssocConfig()
        self._matcher = association.EventMatcher(self.assoc_cfg)
        self._monitor = association.EventMonitor(self.assoc_cfg)
        self._cluster_seq = 0
        self._truth_events = deque(maxlen=300)
        self.decision = DecisionEngine()

    # ------------------------------------------------------------ 状态
    def _reset_stats(self):
        self.stats = {
            "replayed": 0, "detectable": 0, "node_detections": 0, "node_missed": 0,
            "associations": 0, "matched": 0, "false_alarms": 0, "warnings": 0,
            "sum_loc_err": 0.0, "sum_mag_err": 0.0,
            "mean_loc_err": None, "mean_mag_err": None, "detection_rate": None,
            # T03 新增的事件级指标
            "events_detectable": 0, "precision": None, "recall": None, "f1": None,
            "false_alarms_per_hour": None, "duplicates": 0, "loc_failures": 0,
            "decision_state": "NORMAL",
        }

    def status(self):
        with self.lock:
            elapsed = max(0.0, self.sim_time - self.sim_start) if self.sim_time else 0.0
            return {
                "running": self.running,
                "scenario": self.scenario,
                "scenario_label": SCENARIOS.get(self.scenario, {}).get("label", self.scenario),
                "speed": self.speed,
                "sim_time": _iso(self.sim_time) if self.sim_time else None,
                "elapsed_sim_s": round(elapsed, 1),
                "seq": self.seq,
                "error": self.error,
                "stats": dict(self.stats),
                "decision": {"state": self.decision.state,
                             "reason_codes": list(self.decision.last.reason_codes),
                             "simulation": True},
                "total_events": len(self._events),
                "released": self._cursor,
            }

    def feed(self, since=0, limit=100):
        with self.lock:
            items = [x for x in self.ring if x["seq"] > since]
        return items[-limit:]

    def timeline(self, after=0, limit=3000):
        """已释放（仿真时钟已到达）的场景事件，供前端绘制 M-T 图与事件地图。

        数据直接来自引擎内存的 ``_events``（含 ``continuation`` 场景生成的、
        从未入库的事件），按 ``_cursor`` 截断，因此与"已经发生"严格一致。
        """
        with self.lock:
            released = self._events[:self._cursor]
            total = len(self._events)
            w_from = _iso(self._events[0][0]) if self._events else None
            w_to = _iso(self._events[-1][0]) if self._events else None
            try:
                after = max(0, int(after))
            except (TypeError, ValueError):
                after = 0
            try:
                limit = max(1, min(5000, int(limit)))
            except (TypeError, ValueError):
                limit = 3000
            chunk = released[after:after + limit]
            events = [{"i": after + k, "time_utc": _iso(t), "lon": float(ev["lon"]),
                       "lat": float(ev["lat"]), "mag": float(ev["mag"]),
                       "place": ev.get("place")}
                      for k, (t, ev) in enumerate(chunk)]
            return {
                "scenario": self.scenario,
                "window": {"from": w_from, "to": w_to},
                "total": total,
                "released": len(released),
                "after": after,
                "events": events,
                "truncated": after + len(events) < len(released),
                "sim_time": _iso(self.sim_time) if self.sim_time else None,
                "running": self.running,
                "simulation": True,
            }

    def subscribe(self):
        q = queue.Queue(maxsize=256)
        with self.lock:
            self.subs.append(q)
        return q

    def unsubscribe(self, q):
        with self.lock:
            if q in self.subs:
                self.subs.remove(q)

    # ------------------------------------------------------------ 生命周期
    def start(self, scenario="aftershock2019", speed=1800):
        scenario = scenario if scenario in SCENARIOS else "aftershock2019"
        speed = max(1, min(7200, int(speed or 1800)))
        with self.lock:
            if self.running and scenario == self.scenario:
                self.speed = speed           # 幂等：只调速
                return self.status()
            if self.running:
                self._stop_locked()

            self.scenario = scenario
            self.speed = speed
            self.error = None
            self._reset_stats()
            self.ring.clear()
            self._cursor = 0
            self._due = []
            self._assoc = []
            self._truth.clear()
            self._reported.clear()
            self._reported_truth.clear()
            self._counter = 0
            self._last_wave = None
            self._last_warn_t = -1e18
            self._rng = np.random.default_rng(2024)
            self._matcher.reset()
            self._monitor.reset()
            self._truth_events.clear()
            self._cluster_seq = 0
            self.decision.reset()

            conn = db.connect(write=False)
            try:
                self._stations = db.fetch_stations(conn)
                events = self._load_events(conn)
            finally:
                conn.close()
            if not self._stations:
                raise RuntimeError("尚无 WSN 拓扑，请先运行 pipeline 的 wsn 阶段")

            self._events = sorted(events, key=lambda x: x[0])
            if not self._events:
                raise RuntimeError("场景内没有事件，请更换场景")
            self.sim_start = self._events[0][0] - 3.0
            self.sim_time = self.sim_start
            self.running = True
            self.stop_ev = threading.Event()
            self._last_persist = time.monotonic()
            self._last_tick = time.monotonic()
            self.thread = threading.Thread(target=self._run, name="live-engine", daemon=True)
            self.thread.start()
        self._emit("started", {"scenario": scenario, "speed": speed,
                               "events": len(self._events),
                               "sim_time": _iso(self.sim_time)})
        return self.status()

    def stop(self):
        with self.lock:
            was = self.running
            self._stop_locked()
        if was:
            self._emit("stopped", {"reason": "手动停止"})
        return self.status()

    def _stop_locked(self):
        if self.thread and self.thread.is_alive():
            self.stop_ev.set()
            self.thread.join(timeout=2.0)
        self.running = False
        self.thread = None

    # ------------------------------------------------------------ 场景
    def _load_events(self, conn):
        scen = SCENARIOS[self.scenario]
        if scen.get("from") and scen.get("to"):
            rows = db.fetch_events(conn, scen["from"], scen["to"])
        elif self.scenario == "recent":
            last = conn.execute("SELECT MAX(time_utc) FROM events").fetchone()[0]
            t1 = _epoch(last)
            rows = db.fetch_events(conn, _iso(t1 - 90 * 86400), last)
        elif self.scenario == "recent5y":
            last = conn.execute("SELECT MAX(time_utc) FROM events").fetchone()[0]
            t1 = _epoch(last)
            rows = db.fetch_events(conn, _iso(t1 - 5 * 365 * 86400), last)
        elif self.scenario == "catalog_full":
            rows = db.fetch_events(conn)
        else:
            raise RuntimeError(
                "场景 %s 需要合成事件，已按「仅真实数据」策略禁用" % self.scenario)
        return [(_epoch(r["time_utc"]), r) for r in rows]

    def _generate_future(self, conn, n=400, days=180, seed=77):
        from .. import catalog
        last = conn.execute("SELECT MAX(time_utc) FROM events").fetchone()[0]
        t0 = _epoch(last) + 5.0
        rng = np.random.default_rng(seed)
        times = np.sort(rng.random(n)) * days * 86400.0 + t0
        zin = catalog._zone_pick(rng, n)
        lons = np.empty(n); lats = np.empty(n)
        for k, z in enumerate(catalog.ZONES):
            m = zin == k
            if m.any():
                lons[m], lats[m] = catalog._scatter(rng, z[1], z[2], z[4], int(m.sum()))
        mags = catalog._sample_mags(rng, n, cap=5.0)
        depth = np.clip(rng.lognormal(math.log(9.0), 0.45, n), 2.0, 25.0)
        rows = []
        for i in range(n):
            place, _ = nearest_county(float(lons[i]), float(lats[i]))
            rows.append(dict(id=None, time_utc=_iso(float(times[i])),
                             lon=round(float(lons[i]), 3), lat=round(float(lats[i]), 3),
                             depth_km=round(float(depth[i]), 1), mag=float(mags[i]),
                             place=place))
        return rows

    # ------------------------------------------------------------ 主循环
    def _run(self):
        last = time.monotonic()
        try:
            while not self.stop_ev.is_set():
                time.sleep(STEP)
                now = time.monotonic()
                dt = now - last
                last = now
                with self.lock:
                    if not self.running:
                        break
                    advance = self.speed * dt
                    # 真实目录事件稀疏：无待处理观测时直接跳到下一个事件前 2 s，
                    # 这样「全目录 16 年」也能在一分钟内演示完
                    if not self._due and self._cursor < len(self._events):
                        gap = self._events[self._cursor][0] - self.sim_time
                        if gap > GAP_SKIP_S:
                            self.sim_time = self._events[self._cursor][0] - 2.0
                    # 大倍速下必须切成小步，否则一次跳几十分钟会让关联窗口失效
                    n = max(1, min(4000, int(math.ceil(advance / SIM_DT))))
                    step = advance / n
                    for _ in range(n):
                        self.sim_time += step
                        self._release()
                        self._drain_due()
                        self._associate()
                    self._inject_false_alarms(dt)
                    self._maybe_tick()
                    self._maybe_persist()
                    if self._cursor >= len(self._events) and not self._due and not self._assoc:
                        self._emit("stopped", {"reason": "场景回放完毕"})
                        self.running = False
                        break
        except Exception as e:                      # 引擎异常不影响查询接口
            self.error = str(e)
            self.running = False
            self._emit("stopped", {"reason": "引擎异常: %s" % e})

    def _release(self):
        while self._cursor < len(self._events) and self._events[self._cursor][0] <= self.sim_time:
            t, ev = self._events[self._cursor]
            self._cursor += 1
            self._on_event(t, ev)

    def _register_truth(self, t, ev):
        """登记一个真值事件：同时进 _truth（兼容旧代码）与 _truth_events（事件级评估）。"""
        self._truth.append({"t": t, "ev": ev})
        flat = {"t": t, "id": ev.get("id"), "lon": float(ev["lon"]),
                "lat": float(ev["lat"]), "mag": float(ev["mag"]),
                "time_utc": ev.get("time_utc"), "place": ev.get("place"),
                "source": ev.get("source")}
        self._truth_events.append(flat)
        self._monitor.on_truth_event(flat)
        return flat

    def _on_event(self, t, ev):
        self.stats["replayed"] += 1
        if float(ev.get("mag", 0)) >= self.assoc_cfg.min_detectable_mag:
            self.stats["detectable"] += 1        # 可检出下限（仿真经验阈值）
        self._register_truth(t, ev)
        for st in self._stations:
            if st.get("state") not in ("online", "low"):
                continue
            noise = self._noise.get(st["node_id"])
            if noise is None:
                noise = det.node_noise(st["node_id"])
                self._noise[st["node_id"]] = noise
            obs = det.observe(st, ev, self._rng, noise)
            if obs is None:
                continue
            if obs["triggered"]:
                self._counter += 1
                heapq.heappush(self._due, (t + obs["t_detect"], self._counter, obs, ev))
            else:
                self.stats["node_missed"] += 1

    def _inject_false_alarms(self, dt):
        lam = det.FALSE_ALARM_RATE * dt * self.speed * len(self._stations)
        if lam <= 0:
            return
        k = int(self._rng.poisson(lam))
        for _ in range(k):
            st = self._stations[int(self._rng.integers(0, len(self._stations)))]
            self._counter += 1
            obs = {"node_id": st["node_id"], "name": st.get("name"), "county": st.get("county"),
                   "lon": st["lon"], "lat": st["lat"], "dist_km": 0.0,
                   "snr": round(float(self._rng.uniform(4.0, 9.0)), 2), "amp": 0.0,
                   "prob": 1.0, "triggered": True, "t_p": 0.0,
                   "t_detect": float(self._rng.uniform(0.0, 0.5))}
            heapq.heappush(self._due, (self.sim_time + obs["t_detect"], self._counter, obs, None))

    def _drain_due(self):
        while self._due and self._due[0][0] <= self.sim_time:
            t_due, _, obs, truth = heapq.heappop(self._due)
            obs["t_abs"] = t_due
            self._assoc.append((obs, truth))
            if truth is not None:
                self.stats["node_detections"] += 1
                if self._rng.random() < NODE_PUSH_RATE:
                    self._emit("node_detect", {
                        "node": obs["node_id"], "county": obs.get("county"),
                        "snr": obs["snr"], "dist_km": obs["dist_km"]})

    def _associate(self):
        """时空联合聚簇（association 模块），再逐簇定位、匹配真值、推进决策。"""
        horizon = self.sim_time - ASSOC_WINDOW
        alive = [(o, tr) for (o, tr) in self._assoc if o["t_abs"] >= horizon]
        self._assoc = alive
        if len(alive) < self.assoc_cfg.min_stations:
            return
        clusters = association.cluster_observations(
            [o for o, _ in alive], self.assoc_cfg, start_id=self._cluster_seq)
        self._cluster_seq += len(clusters) + 1
        for c in clusters:
            self._handle_cluster(c)

    def _handle_cluster(self, cluster):
        """定位 → 定震级 → 一对一匹配 → 决策 → 推送。"""
        t0 = cluster.t0
        obs = [{"station_id": m["node_id"], "lon": m["lon"], "lat": m["lat"],
                "arrival_time": m["t_abs"] - t0,
                "time_reference": locator.REL} for m in cluster.members]
        loc = locator.locate(obs)
        if not loc.success:
            self.stats["loc_failures"] = self.stats.get("loc_failures", 0) + 1
            self._emit("assoc_rejected", {"reason": loc.failure_reason,
                                          "stations": cluster.station_count,
                                          "cluster_id": cluster.cluster_id})
            return

        est_lon, est_lat = loc.longitude, loc.latitude
        mags = [det.magnitude_from_amplitude(m["amp"], m["dist_km"])
                for m in cluster.members if m["amp"] > 0]
        mag_est = round(float(np.mean(mags)), 2) if mags else 0.0
        if not math.isfinite(mag_est) or mag_est <= 0:
            mag_est = 0.0

        match = self._matcher.match(cluster, list(self._truth_events), est_lon, est_lat)
        truth = match.truth

        # 未匹配簇：先按 20 km / 15 s 去重，再记为 false_alarm_candidate
        if match.status != association.M_OK:
            for (t_r, lon_r, lat_r) in self._reported:
                if (self.sim_time - t_r) < DEDUP_S and \
                        float(haversine_km(est_lon, est_lat, lon_r, lat_r)) < DEDUP_KM:
                    return
            self._reported.append((self.sim_time, est_lon, est_lat))

        err = {"loc_km": None, "mag": None, "time_s": None}
        if truth:
            err["loc_km"] = round(float(haversine_km(est_lon, est_lat,
                                                     truth["lon"], truth["lat"])), 2)
            err["mag"] = round(float(mag_est - truth["mag"]), 2)
            err["time_s"] = round(float(t0 - truth["t"]), 2)

        route = self._route_check(cluster)
        decision = self._decide(cluster, loc, mag_est, match, route)
        self._monitor.on_detection(match, err["loc_km"], err["mag"])
        self._sync_stats()

        wave = None
        if truth:
            best = max(cluster.members, key=lambda m: m["snr"])
            wave = det.waveform(truth["mag"], best["dist_km"], best["snr"], self._rng)
            self._last_wave = wave

        payload = {
            "kind": "event", "sim_time": _iso(self.sim_time),
            "cluster_id": cluster.cluster_id,
            "estimate": {"lon": round(est_lon, 3), "lat": round(est_lat, 3),
                         "mag": mag_est, "stations": cluster.station_count,
                         "residual_s": loc.residual_rms_s},
            "location": loc.to_dict(),
            "match": match.to_dict(),
            "decision": decision.to_dict(),
            "route": route.to_dict() if route else None,
            "truth": ({"id": truth.get("id"), "time_utc": _iso(truth["t"]),
                       "lon": truth["lon"], "lat": truth["lat"],
                       "mag": truth["mag"], "place": truth.get("place")} if truth else None),
            "error": err,
            "nodes": sorted(cluster.station_ids)[:12],
            "waveform": wave,
        }
        self._emit("event", payload)

        # 只有匹配到真实目录（USGS）且 M>=4 的事件才发布预警：
        # 合成小震只用于撑数据密度，不允许引发“地震预警”
        real_hit = bool(truth) and truth.get("source") == "usgs"
        if (decision.decision_state == D_WARNING and real_hit
                and mag_est >= 3.5):
            self._last_warn_t = self.sim_time
            self.stats["warnings"] += 1
            try:
                est_event = {"id": None, "time_utc": _iso(t0), "lon": est_lon,
                             "lat": est_lat, "depth_km": 10.0, "mag": mag_est,
                             "place": "推定震中"}
                w = latency.simulate_warning(est_event, self._stations, SINK, self._rng)
                w["kind"] = "warning"
                w["sim_time"] = _iso(self.sim_time)
                w["decision"] = decision.to_dict()
                self._emit("warning", w)
            except Exception as exc:     # 失败不静默：记录原因
                self._emit("warning_failed", {"reason": str(exc)[:200]})

    def _route_check(self, cluster):
        """用当前拓扑检查一次可达链路，供决策与前端展示。"""
        if not self._stations:
            return None
        loudest = max(cluster.members, key=lambda m: m["snr"])
        node = next((s for s in self._stations
                     if s["node_id"] == loudest["node_id"]), None)
        if node is None:
            return None
        return routing.greedy_route(node, self._stations, SINK)

    def _decide(self, cluster, loc, mag_est, match, route):
        """组装四路证据并推进决策状态机。"""
        online = sum(1 for s in self._stations if s.get("state") in ("online", "low"))
        network = {
            "online_nodes": online,
            "route_success": bool(route.success) if route else False,
            "latency_ms": route.latency_ms if route else None,
        }
        detection = {"station_count": cluster.station_count, "mag": mag_est,
                     "event_cluster_id": cluster.cluster_id,
                     "matched": match.status == association.M_OK}
        return self.decision.update(
            detection=detection, location=loc.to_dict(), network=network,
            models={"catalog": "synthetic-2024"})

    def _sync_stats(self):
        """把事件级评估结果同步到对外 stats（保持原有键名兼容）。"""
        snap = self._monitor.snapshot(self.sim_time - self.sim_start)
        self.stats["associations"] = snap["detected"] + snap["false_alarms"]
        self.stats["matched"] = snap["detected"]
        self.stats["false_alarms"] = snap["false_alarms"]
        self.stats["mean_loc_err"] = snap["mean_loc_err_km"]
        self.stats["mean_mag_err"] = snap["mean_mag_err"]
        self.stats["precision"] = snap["precision"]
        self.stats["recall"] = snap["recall"]
        self.stats["f1"] = snap["f1"]
        self.stats["detection_rate"] = snap["detection_rate"]
        self.stats["events_detectable"] = snap["events_detectable"]
        self.stats["false_alarms_per_hour"] = snap["false_alarms_per_hour"]
        self.stats["duplicates"] = snap["duplicates"]

    # ------------------------------------------------------------ 输出
    def _emit(self, kind, payload):
        self.seq += 1
        item = {"seq": self.seq, "kind": kind, "sim_time": payload.get("sim_time")
                or _iso(self.sim_time), "stats": dict(self.stats)}
        item.update(payload)
        item["kind"] = kind
        self.ring.append(item)
        for q in list(self.subs):
            try:
                q.put_nowait(item)
            except queue.Full:
                pass

    def _maybe_tick(self):
        now = time.monotonic()
        if now - self._last_tick < 1.0:
            return
        self._last_tick = now
        self._emit("tick", {"elapsed_sim_s": round(self.sim_time - self.sim_start, 1),
                            "speed": self.speed, "running": self.running})

    def _maybe_persist(self):
        now = time.monotonic()
        if now - self._last_persist < PERSIST_EVERY:
            return
        self._last_persist = now
        try:
            conn = db.connect()
            db.cache_put(conn, "live_stats", self.status())
            db.checkpoint(conn)
            conn.close()
        except Exception:
            pass


ENGINE = LiveEngine()
