# -*- coding: utf-8 -*-
"""WSN 仿真测试：部署、成簇、路由与预警时延。"""
import unittest

import numpy as np

from core.geo import haversine_km
from core.wsn import latency, leach, scenario


class DeployTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dep = scenario.deploy(2024)
        cls.nodes = cls.dep["nodes"]
        cls.sink = cls.dep["sink"]

    def test_节点规模与编号(self):
        n = len(self.nodes)
        self.assertGreaterEqual(n, 40, "节点数 %d 少于 40" % n)
        self.assertLessEqual(n, 60, "节点数 %d 多于 60" % n)
        ids = [x["node_id"] for x in self.nodes]
        self.assertEqual(len(ids), len(set(ids)))

    def test_覆盖研究区(self):
        for x in self.nodes:
            self.assertGreater(x["lon"], 103.0)
            self.assertLess(x["lon"], 106.0)
            self.assertGreater(x["lat"], 27.0)
            self.assertLess(x["lat"], 30.0)

    def test_重点区加密(self):
        dense = [x for x in self.nodes
                 if float(haversine_km(x["lon"], x["lat"], 104.90, 28.34)) < 15]
        self.assertGreaterEqual(len(dense), 3, "长宁—双河附近应加密布点")


class ClusterTest(unittest.TestCase):
    def test_成簇覆盖与能耗单调(self):
        dep = scenario.deploy(2024)
        nodes, sink = dep["nodes"], dep["sink"]
        rng = np.random.default_rng(1)
        energy0 = [n["energy_j"] for n in nodes]
        res = leach.cluster_round(nodes, sink, 0, rng)

        assigned = {m for c in res["clusters"] for m in c["members"]}
        online = {n["node_id"] for n in nodes if n["state"] == "online"}
        self.assertEqual(assigned, online, "存在未入簇节点")
        self.assertEqual(len(res["heads"]), len(res["clusters"]))
        for c in res["clusters"]:
            self.assertEqual(c["members"][0], c["head"])
            self.assertLessEqual(c["hops"], leach.MAX_HOPS + 1)

        for n, e0 in zip(nodes, energy0):
            self.assertLessEqual(n["energy_j"], e0 + 1e-9, "能耗不应为负增长")
            self.assertGreaterEqual(n["energy_j"], 0.0)
        self.assertLess(sum(n["energy_j"] for n in nodes), sum(energy0))

    def test_多轮后簇头轮换(self):
        dep = scenario.deploy(2024)
        nodes, sink = dep["nodes"], dep["sink"]
        rng = np.random.default_rng(2)
        heads = set()
        for r in range(12):
            res = leach.cluster_round(nodes, sink, r, rng)
            heads.update(res["heads"])
        self.assertGreater(len(heads), 3, "簇头应在节点间轮换")


class LatencyTest(unittest.TestCase):
    def test_预警时延在预算内(self):
        dep = scenario.deploy(2024)
        nodes, sink = dep["nodes"], dep["sink"]
        for n in nodes:
            n["state"] = "online"
        event = {"id": 1, "time_utc": "2019-06-17T22:55:43Z", "lon": 104.90,
                 "lat": 28.34, "depth_km": 16.0, "mag": 6.0, "place": "长宁县"}
        w = latency.simulate_warning(event, nodes, sink, np.random.default_rng(3))
        self.assertTrue(w["ok"])
        self.assertLessEqual(w["latency_ms"]["total"], 3000, "端到端时延超预算")
        self.assertGreaterEqual(w["detected_total"], 3)
        self.assertTrue(w["cities"])
        self.assertLessEqual(w["hops"], leach.MAX_HOPS + 1)
        self.assertGreater(w["estimated"]["lon"], 104.5)
        self.assertLess(w["estimated"]["lon"], 105.3)

    def test_远震不触发(self):
        dep = scenario.deploy(2024)
        nodes, sink = dep["nodes"], dep["sink"]
        for n in nodes:
            n["state"] = "online"
        event = {"id": 2, "time_utc": "2020-01-01T00:00:00Z", "lon": 100.0,
                 "lat": 25.0, "depth_km": 10.0, "mag": 4.0, "place": "区外"}
        w = latency.simulate_warning(event, nodes, sink, np.random.default_rng(3))
        self.assertFalse(w["ok"])


if __name__ == "__main__":
    unittest.main()
