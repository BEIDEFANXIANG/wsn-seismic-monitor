# -*- coding: utf-8 -*-
"""节点级观测模拟：地震动衰减、本底噪声、触发判据与波形合成。

一次"事件发生"在这里被翻译成若干净观测：
  距离 → P 波到时 → 幅值（含衰减与噪声）→ SNR → 是否触发 → 检测时延
"""
import math
import zlib

import numpy as np

from ..geo import haversine_km

P_SPEED = 6.0                 # km/s
S_SPEED = 3.5                 # km/s
DETECT_RADIUS_KM = 130.0      # 超过该距离不产生观测
TRIGGER_SNR = 4.0             # 6 dB 处触发概率 50%
DETECT_DELAY = 0.30           # STA/LTA 窗 + 打包（秒）
DETECT_JITTER = 0.05          # 指数抖动均值（秒）
FALSE_ALARM_RATE = 5e-7       # 每节点每秒的随机误触发概率（全网约 0.09 次/仿真小时）

WAVE_FS = 100.0
WAVE_DUR = 20.0
WAVE_POINTS = 200


ATT_A = 0.6                   # 幅值截距
ATT_B = 1.75                  # 几何衰减指数
ATT_M = 0.85                  # 震级系数


def attenuation_log10(mag, dist_km):
    """幅值代理：log10 A = 0.6 + 0.85·M − 1.75·log10(R+5)。

    标定目标：M6@100 km 约 2 个数量级信噪比；M3@30 km 刚好在阈值附近；
    M2@30 km 基本检不到（与低密度 MEMS 网的实际能力一致）。
    """
    return ATT_A + ATT_M * float(mag) - ATT_B * math.log10(max(float(dist_km), 0.5) + 5.0)


def magnitude_from_amplitude(amp, dist_km):
    """按上述衰减关系的逆解估计震级（与正演模型自洽，无系统偏差）。"""
    lg = math.log10(max(float(amp), 1e-12))
    return (lg - ATT_A + ATT_B * math.log10(max(float(dist_km), 0.5) + 5.0)) / ATT_M


def amplitude(mag, dist_km, rng, sigma=0.08):
    return float(10.0 ** (attenuation_log10(mag, dist_km) + rng.normal(0.0, sigma)))


def node_noise(node_id):
    """每节点固定的本底噪声（场地差异），由 id 的 CRC 决定，可复现。"""
    r = np.random.default_rng(zlib.crc32(str(node_id).encode("utf-8")))
    return float(10.0 ** r.normal(0.0, 0.25))


def trigger_probability(snr):
    """SNR 越高越可能触发；SNR=4（6 dB）时 50%，曲线在阈值附近较陡。"""
    x = math.log10(max(float(snr), 1e-9)) - math.log10(TRIGGER_SNR)
    return float(1.0 / (1.0 + math.exp(-6.0 * x)))


def observe(node, event, rng, noise=None):
    """单个节点对一个事件的观测。返回 None 表示超距。"""
    d = float(haversine_km(event["lon"], event["lat"], node["lon"], node["lat"]))
    if d > DETECT_RADIUS_KM:
        return None
    noise = node_noise(node["node_id"]) if noise is None else noise
    amp = amplitude(event["mag"], d, rng)
    snr = amp / max(noise, 1e-9)
    p = trigger_probability(snr)
    triggered = bool(rng.random() < p)
    t_p = d / P_SPEED
    delay = DETECT_DELAY + float(rng.exponential(DETECT_JITTER))
    return {
        "node_id": node["node_id"],
        "name": node.get("name"),
        "county": node.get("county"),
        "lon": node["lon"], "lat": node["lat"],
        "dist_km": round(d, 2),
        "snr": round(snr, 3),
        "amp": amp,
        "prob": round(p, 4),
        "triggered": triggered,
        "t_p": round(t_p, 4),
        "t_detect": round(t_p + delay, 4),
    }


def waveform(mag, dist_km, snr, rng):
    """合成展示用波形：噪声底 + P 波（5 Hz）+ S 波（2 Hz，幅值更大）。"""
    n = int(WAVE_FS * WAVE_DUR)
    t = np.arange(n) / WAVE_FS
    d = max(1.0, float(dist_km))
    tp = d / P_SPEED
    ts = d / S_SPEED
    noise = rng.normal(0.0, 1.0, n) * 0.35

    level = max(0.4, math.log10(max(float(snr), 1.0)))
    amp_p = 0.35 * level
    amp_s = 0.9 * level

    def wav(t0, freq, amp, decay):
        x = np.clip(t - t0, 0.0, None)
        env = np.where(t >= t0, np.exp(-x / decay), 0.0)
        return amp * env * np.sin(2.0 * np.pi * freq * x)

    y = noise + wav(tp, 5.0, amp_p, 0.9) + wav(ts, 2.0, amp_s, 1.6)
    peak = float(np.max(np.abs(y))) + 1e-9
    y = y / peak
    idx = np.linspace(0, n - 1, WAVE_POINTS).astype(int)
    pts = [round(float(v), 3) for v in y[idx]]
    return {
        "points": pts,
        "p_idx": int(min(WAVE_POINTS - 1, max(0, tp / WAVE_DUR * (WAVE_POINTS - 1)))),
        "s_idx": int(min(WAVE_POINTS - 1, max(0, ts / WAVE_DUR * (WAVE_POINTS - 1)))),
        "fs": WAVE_FS, "dur": WAVE_DUR,
    }
