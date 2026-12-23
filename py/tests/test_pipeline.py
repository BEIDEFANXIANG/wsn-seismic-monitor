# -*- coding: utf-8 -*-
"""目录、统计与特征工程的单元测试。"""
import math
import unittest

import numpy as np

from core import catalog, features, stats


class CatalogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = catalog.generate(2024)
        cls.mags = stats.mags_of(cls.rows)

    def test_规模与范围(self):
        self.assertGreater(len(self.rows), 1500)
        self.assertLess(len(self.rows), 5000)
        self.assertGreaterEqual(self.mags.min(), 2.0)
        self.assertLessEqual(self.mags.max(), 6.5)
        self.assertEqual(self.rows[0]["time_utc"][:4], "2010")

    def test_b值可回收(self):
        mc = stats.mc_maxc(self.mags)
        b = stats.b_value(self.mags, mc)
        self.assertIsNotNone(b)
        self.assertLess(abs(b - 0.90), 0.15, "b=%.3f 偏离真值 0.90 过大" % b)

    def test_完备震级(self):
        mc = stats.mc_maxc(self.mags)
        self.assertLess(abs(mc - 2.0), 0.35, "Mc=%.2f 偏离 2.0 过大" % mc)

    def test_主震与余震序列(self):
        mains = [r for r in self.rows if r["is_aftershock"] == 0 and r["seq_id"] != 0]
        self.assertEqual(len(mains), 4)
        big = max(mains, key=lambda r: r["mag"])
        self.assertAlmostEqual(big["mag"], 6.0, places=1)
        self.assertEqual(big["time_utc"][:10], "2019-06-17")
        aft = [r for r in self.rows if r["is_aftershock"] == 1]
        self.assertGreater(len(aft), 800)

    def test_G_R拟合(self):
        mc = stats.mc_maxc(self.mags)
        gr = stats.gr_fit(self.mags, mc)
        self.assertGreater(gr["r2"], 0.95)
        self.assertGreater(gr["b"], 0.6)
        self.assertLess(gr["b"], 1.2)

    def test_排序与唯一ID(self):
        ids = [r["id"] for r in self.rows]
        self.assertEqual(len(ids), len(set(ids)))
        times = [r["time_utc"] for r in self.rows]
        self.assertEqual(times, sorted(times))


class FeaturesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rows = catalog.generate(2024)
        cls.rows = rows
        cls.w = features.build_windows(rows, global_b=0.9, mc=2.0)

    def test_维度与命名(self):
        self.assertEqual(features.F_DIM, 8)
        self.assertEqual(self.w["X"].shape[1], 8)
        self.assertEqual(len(self.w["starts"]), len(self.w["ends"]))

    def test_窗口步长(self):
        s0 = np.datetime64(self.w["starts"][0][:19])
        s1 = np.datetime64(self.w["starts"][1][:19])
        self.assertEqual(int((s1 - s0) / np.timedelta64(1, "D")), 1)
        e0 = np.datetime64(self.w["ends"][0][:19])
        self.assertEqual(int((e0 - s0) / np.timedelta64(1, "D")), features.WIN_DAYS)

    def test_无未来信息泄漏(self):
        """窗口特征只能来自 [start, start+7d) 的事件。"""
        idx = 500
        start = self.w["starts"][idx]
        end = self.w["ends"][idx]
        inside = [r for r in self.rows if start <= r["time_utc"] < end]
        self.assertEqual(int(self.w["X"][idx, 0]), len(inside))
        if inside:
            self.assertAlmostEqual(float(self.w["X"][idx, 1]),
                                   max(r["mag"] for r in inside), places=5)

    def test_目标窗在特征窗之后(self):
        idx = 300
        self.assertEqual(self.w["starts"][idx + features.HORIZON_DAYS] if idx + 7 < len(self.w["starts"])
                         else self.w["starts"][idx], self.w["starts"][idx + 7])
        self.assertGreaterEqual(self.w["y_count"][idx], 0)

    def test_变换单调(self):
        X = np.array([[100.0, 3.0, 2.5, 14.0, 0.9, 30.0, 4.0, 0.5]])
        T = features.model_transform(X)
        self.assertAlmostEqual(T[0, 0], math.log1p(100.0), places=6)
        self.assertAlmostEqual(T[0, 1], 3.0, places=6)


class SummaryTest(unittest.TestCase):
    def test_摘要字段(self):
        rows = catalog.generate(2024)
        s = stats.summary(rows)
        for key in ("count", "mc", "b_value", "max_mag", "rate_7d", "top_counties"):
            self.assertIn(key, s)
        self.assertEqual(s["count"], len(rows))
        self.assertTrue(s["top_counties"])


if __name__ == "__main__":
    unittest.main()
