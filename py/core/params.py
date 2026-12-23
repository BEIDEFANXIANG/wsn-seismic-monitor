# -*- coding: utf-8 -*-
"""集中参数表：传播速度、检测/定位阈值、处理时延预算、WSN 射频与路由上限。

所有参数集中在此，便于在定位结果、预警响应与实验结果里整体记录参数快照。
**这些是仿真设定值，不是真实台站实测标定值**（见 SIMULATION 标记）。
"""
from __future__ import annotations

SIMULATION = True
PARAMS_VERSION = "sim-params/1.0"

# ---------------------------------------------------------------- 地震波速
P_SPEED_KM_S = 6.0            # P 波（初至）速度
S_SPEED_KM_S = 3.5            # S 波（破坏性）平均速度

# ---------------------------------------------------------------- 台站检测
DETECT_RADIUS_KM = 130.0      # 超过该距离不产生观测
TRIGGER_SNR = 4.0             # 触发概率 50% 对应的信噪比
DETECT_DELAY_S = 0.30         # STA/LTA 窗 + 打包
DETECT_JITTER_S = 0.05        # 指数抖动均值

# ---------------------------------------------------------------- 定位
LOC_SPAN_DEG = 0.8            # 粗搜索半宽（约 ±88 km）
LOC_COARSE_DEG = 0.05         # 粗搜索步长
LOC_FINE_DEG = 0.005          # 细搜索步长
LOC_MIN_STATIONS = 3          # 至少 3 台才能定位
LOC_MAX_RMS_S = 1.5           # 残差 RMS 超过该值判为不收敛
LOC_MIN_AZ_SPREAD_DEG = 25.0  # 台站方位覆盖不足视为几何退化
LOC_BOUNDS = (103.4, 27.6, 105.9, 29.4)   # 允许的搜索范围（lon0, lat0, lon1, lat1）

# ---------------------------------------------------------------- 处理时延（设定值，非实测）
T_DETECT_S = 0.35
T_AGG_PER_HOP_S = 0.05
T_RADIO_PER_HOP_S = 0.01
T_RADIO_PER_KM_S = 0.0005     # 10 km 约 5 ms
T_SERVER_S = 0.40
T_PUSH_S = 0.15
LATENCY_BUDGET_MS = 3000

# ---------------------------------------------------------------- WSN
MAX_HOPS = 6
MAX_RANGE_KM = 34.0
E_ELEC = 50e-9                # 收发电路 50 nJ/bit
E_AMP = 10e-12                # 功放 10 pJ/bit/m²
PACKET_BITS = 1600
IDLE_J_PER_ROUND = 18.0
CH_EXTRA_J = 2.5
CH_PROB = 0.12

# ---------------------------------------------------------------- 事件关联
ASSOC_WINDOW_S = 6.0          # 同一事件簇的时间窗
ASSOC_RADIUS_KM = 60.0        # 首台与后续台的聚簇半径
ASSOC_MIN_STATIONS = 3
MATCH_TIME_TOL_S = 25.0       # 事件级真值匹配时间门限
MATCH_DIST_TOL_KM = 120.0     # 事件级真值匹配空间门限
DEDUP_WINDOW_S = 30.0         # 同一真值事件的重复报出抑制


def snapshot() -> dict:
    """返回当前参数快照，随结果一起入库/推送，保证可复现。"""
    return {k: v for k, v in globals().items()
            if k.isupper() and isinstance(v, (int, float, str, bool, tuple))}
