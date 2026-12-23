# -*- coding: utf-8 -*-
"""阶段一（P0）回归测试：定位口径、事件关联、路由可靠性、Mc 特征、AE 推理一致性。

这些测试检查**数值与状态**，而不只是"不报错"：
* 定位：绝对/相对口径结果一致、噪声增大误差单调变大、几何退化显式失败；
* 关联：时空联合、一对一约束、误报分类、事件级指标；
* 路由：逐跳距离上限、不可达必须失败、LEACH 成员→簇头路径；
* 特征：Mc 截断只影响完备计数与 b 值，不影响原始计数；
* AE：训练阈值与线上推理同一口径，保存/加载后结果不变。
"""
import os
import unittest

import numpy as np

from core import features
from core.geo import haversine_km
from core.live import association, locator
from core.models.autoencoder import AutoEncoder, causal_smooth
from core.wsn import routing

TRUTH = (104.90, 28.60)
STATIONS = [(104.62, 28.77), (104.53, 28.69), (104.98, 28.85),
            (105.07, 28.73), (104.52, 28.44)]
V = locator.P_SPEED_KM_S


def _obs(kind, noise=0.0, clock=0.0, seed=1, stations=None):
    rng = np.random.default_rng(seed)
    stations = stations or STATIONS
    out = []
    for k, (lon, lat) in enumerate(stations):
        d = float(haversine_km(TRUTH[0], TRUTH[1], lon, lat))
        t = d / V + clock + (rng.normal() * noise if noise else 0.0)
        out.append({"station_id": "S%d" % k, "lon": lon, "lat": lat,
                    "arrival_time": t, "time_reference": kind})
    if kind == locator.REL:
        m = min(o["arrival_time"] for o in out)
        for o in out:
            o["arrival_time"] -= m
    return out


class LocatorTest(unittest.TestCase):
    def test_绝对与相对口径结果一致(self):
        a = locator.locate(_obs(locator.ABS))
        b = locator.locate(_obs(locator.REL))
        self.assertTrue(a.success and b.success)
        self.assertLess(haversine_km(a.longitude, a.latitude,
                                     b.longitude, b.latitude), 0.01)

    def test_无噪声定位精度(self):
        r = locator.locate(_obs(locator.ABS))
        self.assertTrue(r.success)
        self.assertLess(haversine_km(r.longitude, r.latitude, *TRUTH), 0.5)
        self.assertLess(r.residual_rms_s, 0.05)
        self.assertEqual(r.station_count, 5)
        self.assertEqual(len(r.used_station_ids), 5)

    def test_时钟偏置不影响定位(self):
        r0 = locator.locate(_obs(locator.ABS))
        r1 = locator.locate(_obs(locator.ABS, clock=7.5))
        self.assertLess(haversine_km(r0.longitude, r0.latitude,
                                     r1.longitude, r1.latitude), 0.05)

    def test_噪声增大误差单调(self):
        errs = []
        for noise in (0.02, 0.05, 0.10):
            e = [haversine_km(locator.locate(_obs(locator.ABS, noise=noise, seed=s)).longitude,
                              locator.locate(_obs(locator.ABS, noise=noise, seed=s)).latitude,
                              *TRUTH) for s in (1, 2, 3)]
            errs.append(float(np.mean(e)))
        self.assertLess(errs[0], errs[1])
        self.assertLess(errs[1], errs[2])

    def test_台站不足显式失败(self):
        r = locator.locate(_obs(locator.ABS)[:2])
        self.assertFalse(r.success)
        self.assertEqual(r.failure_reason, locator.F_TOO_FEW)

    def test_共线几何显式失败(self):
        obs = [{"lon": 104.0 + i * 0.3, "lat": 28.5,
                "arrival_time": i * 0.5, "time_reference": locator.ABS} for i in range(4)]
        r = locator.locate(obs)
        self.assertFalse(r.success)
        self.assertEqual(r.failure_reason, locator.F_DEGENERATE)

    def test_缺字段显式失败(self):
        r = locator.locate([{"lon": 104.5, "lat": 28.5}])
        self.assertFalse(r.success)
        self.assertEqual(r.failure_reason, locator.F_BAD_OBS)

    def test_发震时刻可反推(self):
        r = locator.locate(_obs(locator.REL))
        self.assertTrue(r.success)
        # 相对首台的发震时刻应为负的走时
        self.assertLess(r.origin_time_offset_s, 0.0)


def _cluster(t0, lon, lat, n=4, amp=40.0):
    members = [{"node_id": "N%d" % i, "lon": lon + 0.02 * i, "lat": lat + 0.01 * i,
                "t_abs": t0 + 0.4 * i, "dist_km": 12.0 + i, "amp": amp}
               for i in range(n)]
    return association.Cluster(cluster_id=0, t0=t0, seed_lon=members[0]["lon"],
                               seed_lat=members[0]["lat"], members=members)


class AssociationTest(unittest.TestCase):
    def test_时空联合聚簇(self):
        cfg = association.AssocConfig()
        base = 1000.0
        obs = [{"node_id": "A", "lon": 104.8, "lat": 28.5, "t_abs": base, "amp": 1.0},
               {"node_id": "B", "lon": 104.81, "lat": 28.51, "t_abs": base + 1.0, "amp": 1.0},
               {"node_id": "C", "lon": 104.82, "lat": 28.52, "t_abs": base + 2.0, "amp": 1.0}]
        clusters = association.cluster_observations(obs, cfg)
        self.assertEqual(len(clusters), 1)
        self.assertEqual(clusters[0].station_count, 3)

    def test_同时不同地分成两簇(self):
        cfg = association.AssocConfig()
        base = 1000.0
        obs = [{"node_id": "A", "lon": 104.0, "lat": 28.0, "t_abs": base, "amp": 1.0},
               {"node_id": "B", "lon": 104.01, "lat": 28.01, "t_abs": base + 0.5, "amp": 1.0},
               {"node_id": "C", "lon": 104.02, "lat": 28.02, "t_abs": base + 1.0, "amp": 1.0},
               {"node_id": "D", "lon": 106.0, "lat": 29.0, "t_abs": base + 0.6, "amp": 1.0},
               {"node_id": "E", "lon": 106.01, "lat": 29.01, "t_abs": base + 0.8, "amp": 1.0},
               {"node_id": "F", "lon": 106.02, "lat": 29.02, "t_abs": base + 1.2, "amp": 1.0}]
        clusters = association.cluster_observations(obs, cfg)
        self.assertEqual(len(clusters), 2)

    def test_一对一匹配与误报(self):
        cfg = association.AssocConfig()
        matcher = association.EventMatcher(cfg)
        c1 = _cluster(1000.0, 104.8, 28.5)
        c1.cluster_id = 1
        truths = [{"id": 7, "t": 1001.0, "lon": 104.81, "lat": 28.51, "mag": 4.2}]
        m1 = matcher.match(c1, truths, 104.81, 28.51)
        self.assertEqual(m1.status, association.M_OK)
        self.assertEqual(m1.truth["id"], 7)

        # 同真值的第二个簇：不得再次匹配成功（一对一约束）
        c2 = _cluster(1002.0, 104.82, 28.52)
        c2.cluster_id = 2
        m2 = matcher.match(c2, truths, 104.82, 28.52)
        self.assertEqual(m2.status, association.FALSE_ALARM)
        self.assertIn(m2.reason, (association.M_TAKEN, association.M_NO_TRUTH))

    def test_时间窗外的簇记误报(self):
        cfg = association.AssocConfig()
        matcher = association.EventMatcher(cfg)
        c = _cluster(5000.0, 104.8, 28.5)
        truths = [{"id": 9, "t": 1000.0, "lon": 104.8, "lat": 28.5, "mag": 5.0}]
        m = matcher.match(c, truths, 104.8, 28.5)
        self.assertEqual(m.status, association.FALSE_ALARM)
        self.assertEqual(m.reason, association.M_NO_TRUTH)

    def test_事件级指标(self):
        cfg = association.AssocConfig()
        mon = association.EventMonitor(cfg)
        for mag in (2.0, 3.0, 4.0, 5.0):
            mon.on_truth_event({"id": mag, "mag": mag, "t": 0.0, "lon": 104.8, "lat": 28.5})
        ok = association.MatchResult(association.M_OK,
                                     truth={"id": 4.0, "mag": 4.0, "t": 0.0,
                                            "lon": 104.8, "lat": 28.5})
        mon.on_detection(ok, loc_err_km=2.0, mag_err=0.1)
        mon.on_detection(association.MatchResult(association.FALSE_ALARM,
                                                 reason=association.M_NO_TRUTH))
        snap = mon.snapshot(sim_seconds=3600.0)
        self.assertEqual(snap["detected"], 1)
        self.assertEqual(snap["false_alarms"], 1)
        self.assertEqual(snap["events_detectable"], 2)     # M>=3.5 的两起
        self.assertEqual(snap["missed"], 1)
        self.assertAlmostEqual(snap["precision"], 0.5, places=3)
        self.assertAlmostEqual(snap["recall"], 0.5, places=3)
        self.assertAlmostEqual(snap["f1"], 0.5, places=3)
        self.assertAlmostEqual(snap["false_alarms_per_hour"], 1.0, places=3)


def _nodes(coords, **kw):
    out = []
    for i, (lon, lat) in enumerate(coords):
        n = {"node_id": "N%d" % i, "lon": lon, "lat": lat, "state": "online"}
        n.update(kw)
        out.append(n)
    return out


SINK = {"node_id": "SINK", "lon": 104.63, "lat": 28.77}


class RoutingTest(unittest.TestCase):
    def test_可达链路每跳不超过最大距离(self):
        nodes = _nodes([(105.30, 28.30), (105.05, 28.50), (104.85, 28.65), (104.70, 28.74)])
        res = routing.greedy_route(nodes[0], nodes, SINK, max_range=34.0)
        self.assertTrue(res.success)
        self.assertLessEqual(max(res.link_distances_km), 34.0)
        self.assertEqual(res.path[0], "N0")
        self.assertEqual(res.path[-1], "SINK")
        self.assertGreater(res.energy_j, 0.0)
        self.assertGreater(res.latency_ms, 0.0)

    def test_无中继必须失败(self):
        nodes = _nodes([(107.5, 29.5)], state="online")
        res = routing.greedy_route(nodes[0], nodes, SINK, max_range=34.0)
        self.assertFalse(res.success)
        self.assertEqual(res.failure_reason, routing.F_UNREACHABLE)

    def test_超距链路不算成功(self):
        # 只有一个中继，但距源节点 60 km（远超 34 km 上限）
        nodes = _nodes([(104.63, 29.30), (104.70, 28.80)])
        res = routing.greedy_route(nodes[0], nodes, SINK, max_range=34.0)
        self.assertFalse(res.success)

    def test_簇头失效时失败(self):
        nodes = _nodes([(104.90, 28.60), (104.80, 28.70)])
        nodes[1]["state"] = "dead"
        res = routing.leach_route("N0", nodes, SINK, cluster_of={"N0": "N1"})
        self.assertFalse(res.success)
        self.assertEqual(res.failure_reason, "cluster_head_unavailable")

    def test_leach_成员经簇头到sink(self):
        nodes = _nodes([(104.90, 28.60), (104.80, 28.70), (104.72, 28.75)])
        res = routing.leach_route("N0", nodes, SINK, cluster_of={"N0": "N1"})
        self.assertTrue(res.success)
        self.assertEqual(res.path[0], "N0")
        self.assertEqual(res.path[1], "N1")
        self.assertEqual(res.path[-1], "SINK")


class McFeatureTest(unittest.TestCase):
    """窗口跨度必须大于 win+horizon，否则 build_windows 会没有可用窗口。"""

    def _events(self, mags, day=0.5, tail_days=(20, 30)):
        base = 1_600_000_000
        rows = [{"time_utc": features._iso(base + day * 86400 + i), "mag": m}
                for i, m in enumerate(mags)]
        rows += [{"time_utc": features._iso(base + d * 86400), "mag": 3.0}
                 for d in tail_days]
        return rows

    def test_完备计数只统计_mc_以上(self):
        mags = [1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0]
        w = features.build_windows(self._events(mags), win_days=7, step_days=1,
                                   mc=2.2)
        self.assertGreater(len(w["starts"]), 0)
        raw = w["raw_count"][0]
        comp = w["complete_count"][0]
        self.assertEqual(raw, 7.0)
        self.assertEqual(comp, 4.0)          # >=2.2 的是 2.5/3.0/3.5/4.0 → 4 个
        self.assertEqual(w["mc"], 2.2)

    def test_b值只由完备事件决定(self):
        base = [2.5, 2.6, 2.7, 2.8, 2.9, 3.0, 3.1, 3.2, 3.3, 3.4, 3.5, 3.6]
        w1 = features.build_windows(self._events(base), win_days=7, step_days=1, mc=2.0)
        w2 = features.build_windows(self._events(base + [1.0, 1.2, 1.4]),
                                    win_days=7, step_days=1, mc=2.0)
        # 加入低于 Mc 的事件后 b 值不变，但 raw_count 增加
        self.assertAlmostEqual(w1["X"][0, 4], w2["X"][0, 4], places=6)
        self.assertNotAlmostEqual(w1["raw_count"][0], w2["raw_count"][0])

    def test_窗口特征维度与名称一致(self):
        w = features.build_windows(self._events([2.0, 3.0]), win_days=7,
                                   step_days=1, mc=2.0)
        self.assertEqual(w["X"].shape[1], features.F_DIM)
        rows = features.to_rows(w)
        for name in ("raw_count", "complete_count", "mc"):
            self.assertIn(name, rows[0])


class AutoEncoderTest(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(3)
        self.train = rng.normal(0.0, 1.0, (120, 8))
        self.test = np.vstack([rng.normal(0.0, 1.0, (40, 8)),
                               rng.normal(3.0, 0.3, (10, 8))])

    def test_因果平滑不使用未来数据(self):
        x = np.array([1.0, 2.0, 3.0, 100.0])
        sm = causal_smooth(x, 3)
        self.assertAlmostEqual(sm[0], 1.0)
        self.assertAlmostEqual(sm[1], 1.5)
        self.assertAlmostEqual(sm[2], 2.0)
        self.assertAlmostEqual(sm[3], (3.0 + 100.0 + 2.0) / 3.0)

    def test_训练阈值与推理同口径(self):
        ae = AutoEncoder(f_dim=8)
        ae.fit(self.train, epochs=12, batch=32, verbose=False)
        thr = ae.set_threshold_from(self.train, q=99.0)
        d = ae.detect(self.train)
        self.assertAlmostEqual(d["threshold"], thr)
        # 用同一阈值手动复算，必须与 detect 的 flag 完全一致
        manual = causal_smooth(ae.score(self.train), ae.smooth_k) > thr
        np.testing.assert_array_equal(d["flag"], manual)

    def test_保存加载结果不变(self):
        ae = AutoEncoder(f_dim=8)
        ae.fit(self.train, epochs=12, batch=32, verbose=False)
        ae.set_threshold_from(self.train, q=99.0)
        before = ae.detect(self.test)
        path = os.path.join("data", "_ae_test.npz")
        os.makedirs("data", exist_ok=True)
        ae.save(path)
        try:
            loaded = AutoEncoder.load(path)
            after = loaded.detect(self.test)
            self.assertAlmostEqual(loaded.threshold, ae.threshold, places=9)
            self.assertEqual(loaded.smooth_k, ae.smooth_k)
            np.testing.assert_allclose(after["smoothed"], before["smoothed"], rtol=1e-9)
            np.testing.assert_array_equal(after["flag"], before["flag"])
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    def test_异常样本得分更高(self):
        ae = AutoEncoder(f_dim=8)
        ae.fit(self.train, epochs=15, batch=32, verbose=False)
        ae.set_threshold_from(self.train, q=99.0)
        d = ae.detect(self.test)
        normal = d["smoothed"][:40].mean()
        abnormal = d["smoothed"][40:].mean()
        self.assertGreater(abnormal, normal)


if __name__ == "__main__":
    unittest.main()
