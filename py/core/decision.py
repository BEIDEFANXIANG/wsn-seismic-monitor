# -*- coding: utf-8 -*-
"""综合预警决策中心（T07）。

输入来自四路证据，输出**状态机状态 + 原因码 + 证据链**：

===========  ==================================================
输入          用途
===========  ==================================================
LSTM          未来窗口的活动趋势（统计量，**不是**地震时刻/地点预测）
AE            活动模式异常分数（关注信号，不等同于地震发生）
实时检测      多台站触发 + 关联 + 定位质量（事件确认的主要依据）
WSN 网络      路径可达性、在线节点数、时延（决定能否真正发布预警）
===========  ==================================================

状态迁移：NORMAL → WATCH → EVENT_CANDIDATE → CONFIRMED_EVENT → WARNING，
任一环节证据不足或网络不可达时进入 DEGRADED，并给出明确原因码。

**约束**：LSTM 的"预测"是未来时间窗的统计量，AE 的"异常"是模式异常，
二者都不能单独触发地震预警；只有多台站观测 + 成功定位 + 可用链路才发布 WARNING。
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field

SIMULATION = True

NORMAL = "NORMAL"
WATCH = "WATCH"
EVENT_CANDIDATE = "EVENT_CANDIDATE"
CONFIRMED_EVENT = "CONFIRMED_EVENT"
WARNING = "WARNING"
DEGRADED = "DEGRADED"

# 原因码（稳定枚举，前端直接展示）
R_AE_ANOMALY = "AE_ANOMALY_PERSISTENT"
R_AE_RECOVERED = "AE_RECOVERED"
R_LSTM_UP = "LSTM_ACTIVITY_UP"
R_LSTM_DOWN = "LSTM_ACTIVITY_DOWN"
R_MULTI_STATION = "MULTI_STATION_TRIGGER"
R_LOCATION_OK = "LOCATION_OK"
R_LOCATION_FAIL = "LOCATION_FAILED"
R_LOCATION_POOR = "LOCATION_QUALITY_LOW"
R_NET_DEGRADED = "NETWORK_DEGRADED"
R_ROUTE_FAIL = "ROUTE_UNAVAILABLE"
R_NODES_LOW = "ONLINE_NODES_LOW"
R_MAG_THRESHOLD = "MAGNITUDE_ABOVE_WARNING_THRESHOLD"
R_MAG_BELOW = "MAGNITUDE_BELOW_WARNING_THRESHOLD"
R_QUIET = "NO_EVIDENCE"
R_MODEL_MISSING = "MODEL_UNAVAILABLE"
R_HOLD = "WARNING_HOLD"


@dataclass
class DecisionConfig:
    """决策门限（可配置、随结果记录）。"""

    min_stations: int = 3
    max_rms_s: float = 0.6          # 定位残差上限，超过判为质量不足
    warn_mag: float = 3.5           # 发布预警的最低估计震级
    min_online_nodes: int = 10      # 低于该在线节点数视为网络降级
    ae_persist_windows: int = 2     # 连续多少个窗口异常才算持续异常
    lstm_up_ratio: float = 1.5      # 预测频次/训练均值 超过该倍数视为活动上升
    hold_s: float = 8.0             # 预警状态保持时间（秒）

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class DecisionResult:
    decision_state: str
    reason_codes: list = field(default_factory=list)
    evidence: dict = field(default_factory=dict)
    confidence: float | None = None          # 未校准，保持 None
    quality_level: str = "uncalibrated"
    model_versions: dict = field(default_factory=dict)
    network_status: str = "unknown"
    simulation: bool = SIMULATION
    created_at: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


class DecisionEngine:
    """轻量状态机：每次有事件/异常/网络变化时调用 :meth:`update`。"""

    def __init__(self, cfg: DecisionConfig | None = None):
        self.cfg = cfg or DecisionConfig()
        self.state = NORMAL
        self.last = DecisionResult(NORMAL, [R_QUIET], {}, None, "uncalibrated",
                                   {}, "unknown", SIMULATION, time.time())
        self._warn_until = 0.0
        self._ae_streak = 0
        self._history = []          # 最近若干次状态（供 /api/decision 展示）

    # ------------------------------------------------------------ 状态迁移
    def _set(self, state, codes, evidence, network="online", models=None):
        self.state = state
        self.last = DecisionResult(
            decision_state=state, reason_codes=list(dict.fromkeys(codes)),
            evidence=evidence, confidence=None, quality_level="uncalibrated",
            model_versions=models or self.last.model_versions,
            network_status=network, simulation=SIMULATION, created_at=time.time())
        self._history.append({"state": state, "codes": list(self.last.reason_codes),
                              "at": self.last.created_at})
        self._history = self._history[-50:]
        return self.last

    def update(self, ae=None, lstm=None, detection=None, location=None,
               network=None, models=None, now=None):
        """计算当前决策。

        参数均为可选 dict，缺省表示"该路证据缺失"，不会因此升级状态；
        但模型缺失且网络也不可用时会明确进入 DEGRADED。
        """
        cfg = self.cfg
        now = time.time() if now is None else now
        codes, evidence = [], {}

        # ---- 网络状态 ---
        net_status = "online"
        if network:
            ev_net = {
                "online_nodes": network.get("online_nodes"),
                "route_success": network.get("route_success"),
                "latency_ms": network.get("latency_ms"),
                "packet_loss": network.get("packet_loss"),
            }
            evidence.update(ev_net)
            if network.get("route_success") is False:
                net_status = "degraded"
                codes.append(R_ROUTE_FAIL)
            if (network.get("online_nodes") is not None
                    and int(network["online_nodes"]) < cfg.min_online_nodes):
                net_status = "degraded"
                codes.append(R_NODES_LOW)

        # ---- AE 异常 ---
        if ae:
            thr = ae.get("threshold")
            sm = ae.get("smoothed_score")
            flag = ae.get("anomaly_flag")
            if flag is None and thr is not None and sm is not None:
                flag = float(sm) > float(thr)
            self._ae_streak = self._ae_streak + 1 if flag else 0
            evidence.update({"ae_score": sm, "ae_threshold": thr,
                             "ae_streak": self._ae_streak})
            if self._ae_streak >= cfg.ae_persist_windows:
                codes.append(R_AE_ANOMALY)
            elif flag:
                codes.append(R_AE_ANOMALY + "_SINGLE")

        # ---- LSTM 趋势（只作风险提示）----
        if lstm:
            pred = lstm.get("predicted_count")
            base = lstm.get("baseline_count")
            evidence.update({"lstm_predicted_count": pred, "lstm_baseline": base})
            if pred is not None and base:
                ratio = float(pred) / max(1e-6, float(base))
                if ratio >= cfg.lstm_up_ratio:
                    codes.append(R_LSTM_UP)
            elif lstm.get("activity") == "up":
                codes.append(R_LSTM_UP)

        # ---- 实时检测 + 定位 ----
        confirmed = False
        if detection:
            n_st = int(detection.get("station_count") or 0)
            evidence["triggered_stations"] = n_st
            if n_st >= cfg.min_stations:
                codes.append(R_MULTI_STATION)
            if location:
                ok = bool(location.get("success"))
                rms = location.get("residual_rms_s")
                evidence.update({"location_success": ok,
                                 "residual_rms_s": rms,
                                 "location_uncertainty_km": location.get("uncertainty_km"),
                                 "origin_time": location.get("origin_time_utc")})
                if not ok:
                    codes.append(R_LOCATION_FAIL)
                elif rms is not None and float(rms) > cfg.max_rms_s:
                    codes.append(R_LOCATION_POOR)
                elif n_st >= cfg.min_stations:
                    codes.append(R_LOCATION_OK)
                    confirmed = True

        # ---- 预警发布 ---
        mag = None
        if detection:
            mag = detection.get("mag")
        warning = False
        if confirmed and net_status == "online" and mag is not None:
            if float(mag) >= cfg.warn_mag:
                codes.append(R_MAG_THRESHOLD)
                warning = True
                self._warn_until = now + cfg.hold_s
            else:
                codes.append(R_MAG_BELOW)
        elif confirmed and net_status != "online":
            codes.append(R_NET_DEGRADED)

        # ---- 状态判定（优先级从高到低）----
        if net_status == "degraded" and (confirmed or warning):
            return self._set(DEGRADED, codes + [R_NET_DEGRADED], evidence,
                             net_status, models)
        if warning:
            evidence["magnitude"] = mag
            return self._set(WARNING, codes, evidence, net_status, models)
        if now < self._warn_until:
            return self._set(WARNING, codes + [R_HOLD], evidence, net_status, models)
        if confirmed:
            evidence["magnitude"] = mag
            return self._set(CONFIRMED_EVENT, codes, evidence, net_status, models)
        if detection and int(detection.get("station_count") or 0) >= cfg.min_stations:
            return self._set(EVENT_CANDIDATE, codes, evidence, net_status, models)
        if R_AE_ANOMALY in codes or R_LSTM_UP in codes:
            return self._set(WATCH, codes, evidence, net_status, models)
        if net_status == "degraded":
            return self._set(DEGRADED, codes + [R_NET_DEGRADED], evidence,
                             net_status, models)
        codes.append(R_QUIET)
        return self._set(NORMAL, codes, evidence, net_status, models)

    # ------------------------------------------------------------ 查询
    def snapshot(self) -> dict:
        d = self.last.to_dict()
        d["config"] = self.cfg.to_dict()
        d["history"] = self._history[-10:]
        d["states"] = [NORMAL, WATCH, EVENT_CANDIDATE, CONFIRMED_EVENT, WARNING, DEGRADED]
        return d

    def reset(self):
        self.state = NORMAL
        self._ae_streak = 0
        self._warn_until = 0.0
        self._history.clear()
        self.last = DecisionResult(NORMAL, [R_QUIET], {}, None, "uncalibrated",
                                   {}, "unknown", SIMULATION, time.time())


DECISION = DecisionEngine()
