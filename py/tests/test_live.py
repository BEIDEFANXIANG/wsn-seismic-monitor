# -*- coding: utf-8 -*-
"""实时监测仿真测试：检测模型、关联逻辑与引擎生命周期。"""
import time
import unittest

import numpy as np

from core import db
from core.live import detection as det
from core.live import engine as eng


class DetectionTest(unittest.TestCase):
    def test_触发概率单调(self):
        self.assertLess(det.trigger_probability(1.0), 0.05)
        self.assertAlmostEqual(det.trigger_probability(4.0), 0.5, places=6)
        self.assertGreater(det.trigger_probability(40.0), 0.99)

    def test_衰减随距离递减(self):
        self.assertGreater(det.attenuation_log10(5.0, 10.0),
                           det.attenuation_log10(5.0, 100.0))
        self.assertGreater(det.attenuation_log10(6.0, 30.0),
                           det.attenuation_log10(4.0, 30.0))

    def test_噪声可复现(self):
        self.assertAlmostEqual(det.node_noise("N07"), det.node_noise("N07"), places=12)
        self.assertNotAlmostEqual(det.node_noise("N07"), det.node_noise("N08"), places=3)

    def test_观测超距返回空(self):
        rng = np.random.default_rng(1)
        node = {"node_id": "N01", "lon": 104.90, "lat": 28.34, "state": "online"}
        ev = {"lon": 104.90, "lat": 28.34, "mag": 6.0}
        near = det.observe(node, ev, rng)
        self.assertIsNotNone(near)
        self.assertAlmostEqual(near["dist_km"], 0.0, places=2)
        self.assertTrue(near["triggered"])
        far = det.observe({"node_id": "N99", "lon": 120.0, "lat": 30.0}, ev, rng)
        self.assertIsNone(far)

    def test_波形形状(self):
        w = det.waveform(5.0, 30.0, 20.0, np.random.default_rng(2))
        self.assertEqual(len(w["points"]), det.WAVE_POINTS)
        self.assertLessEqual(max(abs(x) for x in w["points"]), 1.0)
        self.assertGreater(w["s_idx"], w["p_idx"])
        self.assertGreaterEqual(w["p_idx"], 0)


class AssociationTest(unittest.TestCase):
    def setUp(self):
        stations = [{"node_id": "A", "lon": 104.80, "lat": 28.30, "state": "online"},
                    {"node_id": "B", "lon": 104.95, "lat": 28.35, "state": "online"},
                    {"node_id": "C", "lon": 104.88, "lat": 28.22, "state": "online"}]
        self.engine = eng.LiveEngine()
        self.engine._stations = stations
        self.engine.sim_time = 1_600_000_000.0
        self.engine.sim_start = self.engine.sim_time

    def test_三台可定位(self):
        base = 1_600_000_000.0
        truth = {"id": 1, "time_utc": eng._iso(base), "lon": 104.88, "lat": 28.30, "mag": 4.5}
        self.engine._register_truth(base, truth)
        for st, dly in zip(self.engine._stations, (0.0, 0.4, 0.8)):
            obs = {"node_id": st["node_id"], "lon": st["lon"], "lat": st["lat"],
                   "dist_km": 10.0, "snr": 12.0, "amp": 50.0, "triggered": True,
                   "t_p": 1.0, "t_detect": 1.0, "t_abs": base + 1.0 + dly}
            self.engine._assoc.append((obs, truth))
        emitted = []
        self.engine._emit = lambda kind, payload: emitted.append((kind, payload))
        self.engine._associate()
        kinds = [k for k, _ in emitted]
        self.assertIn("event", kinds)
        evt = next(p for k, p in emitted if k == "event")
        self.assertEqual(evt["estimate"]["stations"], 3)
        self.assertLess(evt["error"]["loc_km"], 40.0)
        self.assertIsNotNone(evt["truth"])

    def test_两台不成事件(self):
        base = 1_600_000_000.0
        for st in self.engine._stations[:2]:
            obs = {"node_id": st["node_id"], "lon": st["lon"], "lat": st["lat"],
                   "dist_km": 10.0, "snr": 12.0, "amp": 50.0, "triggered": True,
                   "t_p": 1.0, "t_detect": 1.0, "t_abs": base + 1.0}
            self.engine._assoc.append((obs, None))
        emitted = []
        self.engine._emit = lambda kind, payload: emitted.append((kind, payload))
        self.engine._associate()
        self.assertFalse([k for k, _ in emitted if k == "event"])


class EngineLifecycleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            conn = db.connect(write=False)
            cls.stations = db.fetch_stations(conn)
            cls.events = db.count_events(conn)
            conn.close()
        except Exception:
            cls.stations, cls.events = [], 0

    def test_启停与产出(self):
        if not self.stations or not self.events:
            self.skipTest("缺少数据库产物，跳过引擎测试")
        e = eng.LiveEngine()
        st = e.start("aftershock2019", 7200)
        self.assertTrue(st["running"])
        time.sleep(4.0)
        s = e.status()
        e.stop()
        self.assertFalse(e.status()["running"])
        self.assertGreaterEqual(s["stats"]["replayed"], 1, "4 秒内应回放出事件")
        self.assertGreaterEqual(s["stats"]["node_detections"], 1, "应产生节点级检测")

    def test_重复启动幂等(self):
        if not self.stations:
            self.skipTest("缺少数据库产物")
        e = eng.LiveEngine()
        e.start("aftershock2019", 600)
        a = e.start("aftershock2019", 3000)      # 同场景 → 只调速
        self.assertEqual(a["speed"], 3000)
        self.assertTrue(a["running"])
        e.stop()

    def test_非法场景回退(self):
        if not self.stations:
            self.skipTest("缺少数据库产物")
        e = eng.LiveEngine()
        st = e.start("not-a-scenario", 1)
        self.assertEqual(st["scenario"], "aftershock2019")
        e.stop()

    # ------------------------------------------------ 时间线（M-T/地图联动）
    def test_时间线初始为空(self):
        if not self.stations:
            self.skipTest("缺少数据库产物")
        e = eng.LiveEngine()
        e._stations = list(self.stations)
        e._events = [(1_600_000_000.0 + i * 3600, {"id": i, "time_utc": "2020-09-13T12:00:00Z",
                                                   "lon": 104.8, "lat": 28.5, "mag": 3.0,
                                                   "place": "长宁县"}) for i in range(5)]
        e._cursor = 0
        t = e.timeline()
        self.assertEqual(t["released"], 0)
        self.assertEqual(t["events"], [])
        self.assertEqual(t["total"], 5)

    def test_时间线只返回已释放事件(self):
        if not self.stations:
            self.skipTest("缺少数据库产物")
        e = eng.LiveEngine()
        e._events = [(1_600_000_000.0 + i * 3600,
                      {"id": i, "time_utc": "2020-09-13T12:00:00Z", "lon": 104.8 + i * 0.01,
                       "lat": 28.5, "mag": 2.5 + i * 0.1, "place": "长宁县"})
                     for i in range(6)]
        e._cursor = 0
        e.sim_time = e._events[0][0]
        e._release()
        self.assertEqual(e._cursor, 1)
        t = e.timeline()
        self.assertEqual(t["released"], 1)
        self.assertEqual(len(t["events"]), 1)
        self.assertEqual(t["events"][0]["mag"], 2.5)
        self.assertFalse(t["truncated"])
        # 推进到第 4 个事件
        e.sim_time = e._events[3][0]
        e._release()
        t2 = e.timeline()
        self.assertEqual(t2["released"], 4)
        # 增量：after=2 只回 2 条，序号连续
        t3 = e.timeline(after=2)
        self.assertEqual(len(t3["events"]), 2)
        self.assertEqual([x["i"] for x in t3["events"]], [2, 3])
        # 截断标记
        t4 = e.timeline(after=0, limit=2)
        self.assertTrue(t4["truncated"])
        self.assertEqual(len(t4["events"]), 2)

    def test_时间线不依赖数据库(self):
        """continuation 场景的事件是内存生成的，时间线仍应有数据。"""
        if not self.stations:
            self.skipTest("缺少数据库产物")
        e = eng.LiveEngine()
        e._events = [(1_700_000_000.0 + i * 60,
                      {"id": None, "time_utc": "2026-01-01T00:00:00Z", "lon": 104.7,
                       "lat": 28.6, "mag": 3.2, "place": "珙县"}) for i in range(3)]
        e._cursor = 3
        t = e.timeline()
        self.assertEqual(t["released"], 3)
        self.assertEqual(len(t["events"]), 3)
        self.assertIsNone(t["events"][0].get("id") if "id" in t["events"][0] else None)


if __name__ == "__main__":
    unittest.main()
