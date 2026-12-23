# -*- coding: utf-8 -*-
"""两层 LSTM 回归模型（NumPy 手写前向/反向 + Adam）。

结构：输入 (T, F) → LSTM(64) → Dropout → LSTM(32) → 全连接(2)。
输出为下一个窗口的 [频次, 最大震级]（标准化空间）。
"""
import numpy as np


def sigmoid(x):
    return 1.0 / (1.0 + np.exp(-np.clip(x, -30.0, 30.0)))


def _glorot(rng, n_in, n_out):
    lim = np.sqrt(6.0 / (n_in + n_out))
    return rng.uniform(-lim, lim, (n_in, n_out)).astype(np.float64)


def _cell_forward(x, h, c, W, b, H):
    z = np.concatenate([h, x], axis=1)
    g = z @ W + b
    i = sigmoid(g[:, :H])
    f = sigmoid(g[:, H:2 * H])
    o = sigmoid(g[:, 2 * H:3 * H])
    gg = np.tanh(g[:, 3 * H:])
    c_new = f * c + i * gg
    tc = np.tanh(c_new)
    h_new = o * tc
    return h_new, c_new, (z, i, f, o, gg, tc, c, c_new)


def _cell_backward(dh, dc, cache, W, H):
    z, i, f, o, gg, tc, c_prev, c_new = cache
    do = dh * tc
    dc = dc + dh * o * (1.0 - tc ** 2)
    di = dc * gg
    dgg = dc * i
    df = dc * c_prev
    dc_prev = dc * f
    dz = np.concatenate([di * i * (1.0 - i),
                         df * f * (1.0 - f),
                         do * o * (1.0 - o),
                         dgg * (1.0 - gg ** 2)], axis=1)
    dW = z.T @ dz
    db = dz.sum(axis=0)
    dzp = dz @ W.T
    return dzp[:, H:], dzp[:, :H], dc_prev, dW, db


class LSTM2Regressor:
    """两层 LSTM + Dropout + 全连接回归器。"""

    def __init__(self, f_dim=8, h1=64, h2=32, out_dim=2, dropout=0.2, seed=7):
        rng = np.random.default_rng(seed)
        self.cfg = dict(f_dim=f_dim, h1=h1, h2=h2, out_dim=out_dim, dropout=dropout)
        self.params = {
            "W1": _glorot(rng, f_dim + h1, 4 * h1), "b1": np.zeros(4 * h1),
            "W2": _glorot(rng, h1 + h2, 4 * h2), "b2": np.zeros(4 * h2),
            "Wo": _glorot(rng, h2, out_dim), "bo": np.zeros(out_dim),
        }
        self._rng = np.random.default_rng(seed + 1)

    # ------------------------------------------------------------ 前向
    def forward(self, X, training=False):
        """X: (B, T, F) → y: (B, out_dim)"""
        B, T, F = X.shape
        h1n, h2n = self.cfg["h1"], self.cfg["h2"]
        p = self.cfg["dropout"]
        W1, b1 = self.params["W1"], self.params["b1"]
        W2, b2 = self.params["W2"], self.params["b2"]

        mask = None
        if training and p > 0:
            mask = (self._rng.random(h1n) > p).astype(np.float64) / (1.0 - p)

        h1 = np.zeros((B, h1n)); c1 = np.zeros((B, h1n))
        h2 = np.zeros((B, h2n)); c2 = np.zeros((B, h2n))
        caches1, caches2 = [], []
        for t in range(T):
            h1, c1, ca1 = _cell_forward(X[:, t, :], h1, c1, W1, b1, h1n)
            fed = h1 * mask if mask is not None else h1
            h2, c2, ca2 = _cell_forward(fed, h2, c2, W2, b2, h2n)
            caches1.append(ca1); caches2.append(ca2)
        y = h2 @ self.params["Wo"] + self.params["bo"]
        cache = dict(caches1=caches1, caches2=caches2, mask=mask, h2T=h2, T=T)
        return y, cache

    # ------------------------------------------------------------ 反向
    def backward(self, cache, dy):
        grads = {k: np.zeros_like(v) for k, v in self.params.items()}
        W1, W2, Wo = self.params["W1"], self.params["W2"], self.params["Wo"]
        h1n, h2n = self.cfg["h1"], self.cfg["h2"]
        mask = cache["mask"]
        T = cache["T"]

        grads["Wo"] = cache["h2T"].T @ dy
        grads["bo"] = dy.sum(axis=0)

        dh2_next = np.zeros_like(cache["h2T"])
        dc2_next = np.zeros((dy.shape[0], h2n))
        dh1_next = np.zeros((dy.shape[0], h1n))
        dc1_next = np.zeros((dy.shape[0], h1n))

        for t in reversed(range(T)):
            dh2 = dh2_next + (dy @ Wo.T if t == T - 1 else 0.0)
            dx2, dh2_prev, dc2_prev, dW2, db2 = _cell_backward(
                dh2, dc2_next, cache["caches2"][t], W2, h2n)
            grads["W2"] += dW2
            grads["b2"] += db2

            dh1 = (dx2 * mask if mask is not None else dx2) + dh1_next
            _, dh1_prev, dc1_prev, dW1, db1 = _cell_backward(
                dh1, dc1_next, cache["caches1"][t], W1, h1n)
            grads["W1"] += dW1
            grads["b1"] += db1

            dh2_next, dc2_next = dh2_prev, dc2_prev
            dh1_next, dc1_next = dh1_prev, dc1_prev
        return grads

    # ------------------------------------------------------------ 推理
    def predict(self, X):
        y, _ = self.forward(X, training=False)
        return y

    # ------------------------------------------------------------ 存取
    def state(self):
        return {k: v.copy() for k, v in self.params.items()}

    def load_state(self, state):
        for k in list(self.params):
            self.params[k] = np.array(state[k], dtype=np.float64)

    def save(self, path):
        np.savez(path, **self.params, __cfg__=np.array([self.cfg], dtype=object))

    @classmethod
    def load(cls, path):
        z = np.load(path, allow_pickle=True)
        cfg = dict(z["__cfg__"][0])
        m = cls(**cfg)
        m.load_state({k: z[k] for k in ("W1", "b1", "W2", "b2", "Wo", "bo")})
        return m


# ---------------------------------------------------------------- 训练
class Adam:
    def __init__(self, params, lr=1e-3, beta1=0.9, beta2=0.999, eps=1e-8):
        self.lr, self.b1, self.b2, self.eps = lr, beta1, beta2, eps
        self.m = {k: np.zeros_like(v) for k, v in params.items()}
        self.v = {k: np.zeros_like(v) for k, v in params.items()}
        self.t = 0

    def step(self, params, grads, clip=5.0):
        norm = np.sqrt(sum(float(np.sum(g ** 2)) for g in grads.values()))
        scale = 1.0 if norm <= clip else clip / (norm + 1e-12)
        self.t += 1
        for k, g in grads.items():
            g = g * scale
            self.m[k] = self.b1 * self.m[k] + (1 - self.b1) * g
            self.v[k] = self.b2 * self.v[k] + (1 - self.b2) * (g ** 2)
            mh = self.m[k] / (1 - self.b1 ** self.t)
            vh = self.v[k] / (1 - self.b2 ** self.t)
            params[k] -= self.lr * mh / (np.sqrt(vh) + self.eps)


def mse(y, yhat):
    return float(np.mean((y - yhat) ** 2))


def train(model, Xtr, Ytr, Xva, Yva, epochs=200, batch=32, lr=1e-3,
          patience=15, verbose=False):
    """训练并返回 (history, best_state)。"""
    opt = Adam(model.params, lr=lr)
    best = {"loss": float("inf"), "state": None, "epoch": 0}
    hist = []
    n = Xtr.shape[0]
    idx = np.arange(n)
    rng = np.random.default_rng(11)

    for ep in range(1, epochs + 1):
        rng.shuffle(idx)
        tr_loss, nb = 0.0, 0
        for i in range(0, n, batch):
            sel = idx[i:i + batch]
            if len(sel) < 2:
                continue
            y, cache = model.forward(Xtr[sel], training=True)
            dy = 2.0 * (y - Ytr[sel]) / y.size
            grads = model.backward(cache, dy)
            opt.step(model.params, grads)
            tr_loss += mse(Ytr[sel], y)
            nb += 1
        yv, _ = model.forward(Xva, training=False)
        va = mse(Yva, yv)
        tr = tr_loss / max(1, nb)
        hist.append({"epoch": ep, "train": round(tr, 6), "val": round(va, 6)})
        if verbose and (ep % 10 == 0 or ep == 1):
            print("  epoch %3d  train %.5f  val %.5f" % (ep, tr, va))
        if va < best["loss"] - 1e-7:
            best = {"loss": va, "state": model.state(), "epoch": ep}
        elif ep - best["epoch"] > patience:
            break
    if best["state"] is not None:
        model.load_state(best["state"])
    return hist, best
