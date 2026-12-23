# -*- coding: utf-8 -*-
"""LSTM 与自编码器的单元测试（梯度正确性、可训练性、阈值行为）。"""
import unittest

import numpy as np

from core.models.autoencoder import AutoEncoder
from core.models.lstm import LSTM2Regressor, mse


class LSTMGradientTest(unittest.TestCase):
    def test_数值梯度一致(self):
        np.random.seed(0)
        m = LSTM2Regressor(f_dim=4, h1=5, h2=3, out_dim=2, dropout=0.0, seed=3)
        X = np.random.randn(2, 3, 4)
        Y = np.random.randn(2, 2)
        y, cache = m.forward(X, training=False)
        grads = m.backward(cache, 2.0 * (y - Y) / y.size)

        def loss():
            yy, _ = m.forward(X, training=False)
            return float(np.mean((yy - Y) ** 2))

        eps = 1e-6
        rng = np.random.default_rng(1)
        worst = 0.0
        for k, g in grads.items():
            P = m.params[k]
            for _ in range(4):
                ix = tuple(int(rng.integers(0, s)) for s in P.shape)
                old = P[ix]
                P[ix] = old + eps
                lp = loss()
                P[ix] = old - eps
                lm = loss()
                P[ix] = old
                num = (lp - lm) / (2 * eps)
                ana = g[ix]
                rel = abs(num - ana) / max(1e-9, abs(num) + abs(ana))
                worst = max(worst, rel)
        self.assertLess(worst, 1e-4, "梯度相对误差 %.2e 过大" % worst)


class LSTMTrainTest(unittest.TestCase):
    def test_损失下降且优于均值基线(self):
        rng = np.random.default_rng(2)
        # 构造强自相关的序列：y[t] = 0.9*y[t-1] + 噪声
        n, T, F = 240, 6, 3
        y = np.zeros(n)
        for i in range(1, n):
            y[i] = 0.9 * y[i - 1] + 0.1 * rng.normal()
        X = rng.normal(size=(n, T, F)).astype(np.float64)
        for t in range(T):
            X[:, t, 0] = y * 0.8 + 0.2 * rng.normal(size=n)
        Y = np.stack([y, y * 0.5], axis=1)

        m = LSTM2Regressor(f_dim=F, h1=16, h2=8, out_dim=2, dropout=0.0, seed=4)
        from core.models.lstm import train
        hist, best = train(m, X[:180], Y[:180], X[180:], Y[180:],
                           epochs=60, batch=32, lr=3e-3, patience=10)
        self.assertLess(hist[-1]["train"], hist[0]["train"])
        pred = m.predict(X[180:])
        base = np.zeros_like(Y[180:])            # 均值基线（标准化空间下≈0）
        self.assertLess(mse(Y[180:], pred), mse(Y[180:], base))


class AutoEncoderTest(unittest.TestCase):
    def test_阈值覆盖率与异常识别(self):
        rng = np.random.default_rng(5)
        normal = rng.normal(0, 1, (400, 8))
        ae = AutoEncoder(f_dim=8, h=16, latent=8, seed=3)
        ae.fit(normal, epochs=80, batch=64, lr=2e-3, patience=10)
        thr = ae.set_threshold_from(normal, q=95.0)
        flag, err = ae.predict(normal)
        self.assertLess(abs(flag.mean() - 0.05), 0.03, "训练集误报率应接近 5%")

        outliers = rng.normal(0, 1, (40, 8))
        outliers[:, 0] += 6.0                     # 明显偏离
        flag_o, _ = ae.predict(outliers)
        self.assertGreater(flag_o.mean(), 0.9, "异常样本应基本被检出")
        self.assertTrue(np.all(err >= 0))

    def test_存取一致(self):
        import os
        from core import db as dbmod
        rng = np.random.default_rng(6)
        X = rng.normal(size=(120, 8))
        ae = AutoEncoder(f_dim=8, h=16, latent=8, seed=9)
        ae.fit(X, epochs=30, batch=32, lr=2e-3)
        ae.set_threshold_from(X, q=90)
        before = ae.score(X)
        dbmod.ensure_dirs()
        path = os.path.join(dbmod.MODEL_DIR, "_test_ae.npz")
        try:
            ae.save(path)
            loaded = AutoEncoder.load(path)
        finally:
            if os.path.exists(path):
                os.remove(path)
        after = loaded.score(X)
        self.assertAlmostEqual(loaded.threshold, ae.threshold, places=6)
        self.assertTrue(np.allclose(before, after, atol=1e-10))


if __name__ == "__main__":
    unittest.main()
