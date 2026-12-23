# -*- coding: utf-8 -*-
"""自编码器异常检测（NumPy 手写）。

结构：F → 16 → 8（潜变量）→ 16 → F，tanh 隐层、线性输出。
以训练集重构误差的 95% 分位数作为异常阈值。
"""
import numpy as np

from .lstm import Adam


def _glorot(rng, n_in, n_out):
    lim = np.sqrt(6.0 / (n_in + n_out))
    return rng.uniform(-lim, lim, (n_in, n_out)).astype(np.float64)


def causal_smooth(values, k=5):
    """因果滑动平均：第 i 点只用 i-k+1..i 的数据，线上推理不会看到未来。

    与原先的全窗口 ``_smooth``（居中/双向）不同，这里保证**不引入未来信息**，
    因此训练期阈值与线上推理可以共用同一套分数。
    """
    a = np.asarray(values, dtype=float)
    k = max(1, int(k))
    if k == 1 or a.size == 0:
        return a.copy()
    out = np.empty_like(a)
    acc = 0.0
    for i in range(a.size):
        acc += a[i]
        if i >= k:
            acc -= a[i - k]
        out[i] = acc / min(i + 1, k)
    return out


class AutoEncoder:
    def __init__(self, f_dim=8, h=16, latent=8, seed=5, smooth_k=5):
        rng = np.random.default_rng(seed)
        self.cfg = dict(f_dim=f_dim, h=h, latent=latent, smooth_k=int(smooth_k))
        self.params = {
            "W1": _glorot(rng, f_dim, h), "b1": np.zeros(h),
            "W2": _glorot(rng, h, latent), "b2": np.zeros(latent),
            "W3": _glorot(rng, latent, h), "b3": np.zeros(h),
            "W4": _glorot(rng, h, f_dim), "b4": np.zeros(f_dim),
        }
        self.threshold = None
        self.threshold_pct = None
        self.smooth_k = int(smooth_k)

    # ------------------------------------------------------------ 前向
    def forward(self, X):
        W1, b1, W2, b2, W3, b3, W4, b4 = (self.params[k] for k in
                                          ("W1", "b1", "W2", "b2", "W3", "b3", "W4", "b4"))
        h1 = np.tanh(X @ W1 + b1)
        z = np.tanh(h1 @ W2 + b2)
        h3 = np.tanh(z @ W3 + b3)
        out = h3 @ W4 + b4
        return out, (X, h1, z, h3)

    def backward(self, cache, grad_out):
        X, h1, z, h3 = cache
        W2, W3, W4 = self.params["W2"], self.params["W3"], self.params["W4"]
        grads = {}
        grads["W4"] = h3.T @ grad_out
        grads["b4"] = grad_out.sum(0)
        dh3 = (grad_out @ W4.T) * (1.0 - h3 ** 2)
        grads["W3"] = z.T @ dh3
        grads["b3"] = dh3.sum(0)
        dz = (dh3 @ W3.T) * (1.0 - z ** 2)
        grads["W2"] = h1.T @ dz
        grads["b2"] = dz.sum(0)
        dh1 = (dz @ W2.T) * (1.0 - h1 ** 2)
        grads["W1"] = X.T @ dh1
        grads["b1"] = dh1.sum(0)
        return grads

    # ------------------------------------------------------------ 接口
    def reconstruct(self, X):
        out, _ = self.forward(X)
        return out

    def score(self, X):
        """逐样本重构误差（MSE）。"""
        out = self.reconstruct(X)
        return np.mean((X - out) ** 2, axis=1)

    def predict(self, X):
        """兼容旧接口：返回 (是否异常, 平滑后的分数)。判定口径与 :meth:`detect` 一致。"""
        d = self.detect(X)
        return d["flag"], d["smoothed"]

    def detect(self, X, smooth_k=None, threshold=None):
        """统一推理口径：raw 重构误差 → 因果平滑 → 与阈值比较。

        训练期求阈值、离线评估与线上推理都走这里，保证三者完全同口径。
        返回 dict：raw / smoothed / flag / threshold / smooth_k。
        """
        k = self.smooth_k if smooth_k is None else int(smooth_k)
        raw = self.score(X)
        sm = causal_smooth(raw, k)
        thr = self.threshold if threshold is None else float(threshold)
        if thr is None:
            thr = float(np.percentile(sm, 99.7))     # 未训练时退化为高百分位
        return {"raw": raw, "smoothed": sm, "flag": sm > thr,
                "threshold": float(thr), "smooth_k": k}

    # ------------------------------------------------------------ 训练
    def fit(self, X, epochs=200, batch=64, lr=1e-3, patience=20, verbose=False):
        opt = Adam(self.params, lr=lr)
        n = X.shape[0]
        rng = np.random.default_rng(9)
        idx = np.arange(n)
        best = {"loss": float("inf"), "state": None, "epoch": 0}
        hist = []
        for ep in range(1, epochs + 1):
            rng.shuffle(idx)
            tot, nb = 0.0, 0
            for i in range(0, n, batch):
                sel = idx[i:i + batch]
                out, cache = self.forward(X[sel])
                diff = out - X[sel]
                loss = float(np.mean(diff ** 2))
                grad_out = 2.0 * diff / diff.size
                grads = self.backward(cache, grad_out)
                opt.step(self.params, grads)
                tot += loss
                nb += 1
            avg = tot / max(1, nb)
            hist.append({"epoch": ep, "loss": round(avg, 6)})
            if verbose and (ep % 20 == 0 or ep == 1):
                print("  AE epoch %3d  loss %.6f" % (ep, avg))
            if avg < best["loss"] - 1e-7:
                best = {"loss": avg, "state": {k: v.copy() for k, v in self.params.items()},
                        "epoch": ep}
            elif ep - best["epoch"] > patience:
                break
        if best["state"]:
            for k, v in best["state"].items():
                self.params[k] = v
        return hist

    def set_threshold_from(self, X, q=95.0, smooth=True):
        """用校准数据的**平滑后**分数定阈值（与线上口径一致）。"""
        if smooth:
            sm = causal_smooth(self.score(X), self.smooth_k)
        else:
            sm = self.score(X)
        self.threshold = float(np.percentile(sm, q))
        self.threshold_pct = float(q)
        return self.threshold

    # ------------------------------------------------------------ 存取
    def save(self, path):
        payload = dict(self.params)
        payload["__cfg__"] = np.array([self.cfg], dtype=object)
        payload["threshold"] = np.array([self.threshold if self.threshold is not None else np.nan])
        payload["threshold_pct"] = np.array([self.threshold_pct if self.threshold_pct is not None else np.nan])
        np.savez(path, **payload)

    @classmethod
    def load(cls, path):
        z = np.load(path, allow_pickle=True)
        cfg = dict(z["__cfg__"][0])
        m = cls(**cfg)
        for k in list(m.params):
            m.params[k] = np.array(z[k], dtype=np.float64)
        thr = float(z["threshold"][0])
        m.threshold = None if np.isnan(thr) else thr
        if "threshold_pct" in z:
            pct = float(z["threshold_pct"][0])
            m.threshold_pct = None if np.isnan(pct) else pct
        return m
