# -*- coding: utf-8 -*-
"""事件关联（T03）：时空联合聚簇 + 一对一真值匹配 + 事件级评估。

替换原先"只按时间窗匹配真值"的做法：

1. **聚簇**：按到时排序，先卡时间窗（默认 6 s），再卡距首台的空间半径（默认 60 km）。
2. **匹配**：候选先按时间门限筛，再按空间门限筛；同一真值事件只能匹配一个簇，
   同一簇也只能匹配一个真值事件（一对一约束由 ``EventMatcher`` 维护）。
3. **代价**：时间差与空间距离各自归一化后加权，取最小代价的候选。
4. **无法匹配**的簇标记为 ``false_alarm_candidate``，并给出原因，不强行匹配。

所有门限来自 :class:`AssocConfig`，随场景一起记录，便于复现。
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field

from ..geo import haversine_km
from ..params import (
    ASSOC_MIN_STATIONS, ASSOC_RADIUS_KM, ASSOC_WINDOW_S,
    DEDUP_WINDOW_S, MATCH_DIST_TOL_KM, MATCH_TIME_TOL_S,
)

# 匹配结果原因
M_OK = "matched"
M_NO_TRUTH = "no_truth_in_window"
M_TOO_FAR = "truth_too_far"
M_TAKEN = "truth_already_matched"
M_DUPLICATE = "duplicate_of_matched"

FALSE_ALARM = "false_alarm_candidate"
UNMATCHED = "unmatched"


@dataclass
class AssocConfig:
    """关联与匹配门限（随场景记录）。"""

    time_window_s: float = ASSOC_WINDOW_S
    radius_km: float = ASSOC_RADIUS_KM
    min_stations: int = ASSOC_MIN_STATIONS
    match_time_s: float = MATCH_TIME_TOL_S
    match_dist_km: float = MATCH_DIST_TOL_KM
    dedup_s: float = DEDUP_WINDOW_S
    weight_time: float = 0.5
    weight_dist: float = 0.5
    min_detectable_mag: float = 3.5     # 事件级"可检测"参考震级（低密度网的经验阈值）

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Cluster:
    """一次多台站事件簇。"""

    cluster_id: int
    t0: float                     # 首台绝对到时（秒）
    seed_lon: float
    seed_lat: float
    members: list = field(default_factory=list)   # [{node_id, lon, lat, t_abs, amp, dist_km}]

    @property
    def station_ids(self):
        seen, out = set(), []
        for m in self.members:
            if m["node_id"] not in seen:
                seen.add(m["node_id"])
                out.append(m["node_id"])
        return out

    @property
    def station_count(self):
        return len(self.station_ids)

    def centroid(self):
        lon = sum(m["lon"] for m in self.members) / len(self.members)
        lat = sum(m["lat"] for m in self.members) / len(self.members)
        return lon, lat


@dataclass
class MatchResult:
    status: str                    # matched / false_alarm_candidate
    truth: dict | None = None
    reason: str = M_NO_TRUTH
    cost: float | None = None
    dt_s: float | None = None
    dist_km: float | None = None

    def to_dict(self) -> dict:
        return {"status": self.status, "reason": self.reason, "cost": self.cost,
                "dt_s": self.dt_s, "dist_km": self.dist_km,
                "truth_id": (self.truth or {}).get("id")}


def cluster_observations(observations, cfg: AssocConfig | None = None, start_id=0):
    """把节点观测聚成事件簇。

    ``observations``：``[{node_id, lon, lat, t_abs, amp, dist_km}]``，按到时升序。
    """
    cfg = cfg or AssocConfig()
    clusters: list[Cluster] = []
    for ob in sorted(observations, key=lambda o: o["t_abs"]):
        placed = False
        for c in clusters:
            if abs(ob["t_abs"] - c.t0) > cfg.time_window_s:
                continue
            if float(haversine_km(ob["lon"], ob["lat"], c.seed_lon, c.seed_lat)) > cfg.radius_km:
                continue
            if ob["node_id"] in c.station_ids:      # 同一节点的重复观测并入
                c.members.append(ob)
                placed = True
                break
            c.members.append(ob)
            placed = True
            break
        if not placed:
            clusters.append(Cluster(cluster_id=start_id + len(clusters), t0=ob["t_abs"],
                                    seed_lon=ob["lon"], seed_lat=ob["lat"], members=[ob]))
    return [c for c in clusters if c.station_count >= cfg.min_stations]


def _truth_time(tr):
    """真值事件的时间字段：支持 t（秒）或 time_utc（ISO）。"""
    if "t" in tr and tr["t"] is not None:
        return float(tr["t"])
    from datetime import datetime
    s = str(tr["time_utc"]).replace("Z", "+00:00")
    return datetime.fromisoformat(s).timestamp()


class EventMatcher:
    """一对一真值匹配器。"""

    def __init__(self, cfg: AssocConfig | None = None):
        self.cfg = cfg or AssocConfig()
        self._matched: dict = {}          # truth_key -> cluster_id
        self._cluster_truth: dict = {}    # cluster_id -> truth_key

    @staticmethod
    def _key(tr):
        return tr.get("id") if tr.get("id") is not None else (round(_truth_time(tr), 3),
                                                               round(float(tr["lon"]), 3),
                                                               round(float(tr["lat"]), 3))

    def match(self, cluster: Cluster, truths, est_lon=None, est_lat=None) -> MatchResult:
        """为事件簇寻找唯一真值；找不到则返回 false_alarm_candidate 及原因。"""
        cfg = self.cfg
        t_cluster = cluster.t0
        lon = est_lon if est_lon is not None else cluster.centroid()[0]
        lat = est_lat if est_lat is not None else cluster.centroid()[1]

        if cluster.cluster_id in self._cluster_truth:
            return MatchResult(FALSE_ALARM, reason=M_DUPLICATE)

        best, best_cost, best_dt, best_dist = None, 1e9, None, None
        too_far = False
        taken = False
        for tr in truths:
            try:
                dt = abs(_truth_time(tr) - t_cluster)
            except (KeyError, ValueError, TypeError):
                continue
            if dt > cfg.match_time_s:
                continue
            d = float(haversine_km(lon, lat, float(tr["lon"]), float(tr["lat"])))
            if d > cfg.match_dist_km:
                too_far = True
                continue
            key = self._key(tr)
            if key in self._matched:
                taken = True
                continue
            cost = (cfg.weight_time * dt / max(1e-6, cfg.match_time_s)
                    + cfg.weight_dist * d / max(1e-6, cfg.match_dist_km))
            if cost < best_cost:
                best, best_cost, best_dt, best_dist = tr, cost, dt, d

        if best is None:
            reason = M_TAKEN if taken else (M_TOO_FAR if too_far else M_NO_TRUTH)
            return MatchResult(FALSE_ALARM, reason=reason)

        key = self._key(best)
        self._matched[key] = cluster.cluster_id
        self._cluster_truth[cluster.cluster_id] = key
        return MatchResult(M_OK, truth=best, reason=M_OK,
                           cost=round(best_cost, 4), dt_s=round(best_dt, 2),
                           dist_km=round(best_dist, 2))

    def matched_truth_keys(self):
        return set(self._matched.keys())

    def reset(self):
        self._matched.clear()
        self._cluster_truth.clear()


class EventMonitor:
    """事件级评估：检出率、漏检、误报、P/R/F1、误报率、定位与震级误差。"""

    def __init__(self, cfg: AssocConfig | None = None):
        self.cfg = cfg or AssocConfig()
        self.reset()

    def reset(self):
        self.events_total = 0
        self.events_detectable = 0
        self.matched = 0
        self.missed = 0
        self.false_alarms = 0
        self.duplicates = 0
        self.sum_loc_err = 0.0
        self.sum_mag_err = 0.0
        self.loc_n = 0
        self.mag_n = 0
        self.sim_seconds = 0.0
        self.matched_truth = set()

    def on_truth_event(self, truth):
        self.events_total += 1
        if float(truth.get("mag", 0.0)) >= self.cfg.min_detectable_mag:
            self.events_detectable += 1

    def on_detection(self, match: MatchResult, loc_err_km=None, mag_err=None):
        if match.status == M_OK:
            key = EventMatcher._key(match.truth)
            if key in self.matched_truth:      # 一对一约束下的重复报出
                self.duplicates += 1
                return
            self.matched_truth.add(key)
            self.matched += 1
            if loc_err_km is not None:
                self.sum_loc_err += float(loc_err_km)
                self.loc_n += 1
            if mag_err is not None:
                self.sum_mag_err += abs(float(mag_err))
                self.mag_n += 1
        else:
            self.false_alarms += 1

    def finalize(self, sim_seconds=None):
        """结算漏检与派生指标。"""
        if sim_seconds is not None:
            self.sim_seconds = float(sim_seconds)
        self.missed = max(0, self.events_detectable - self.matched)

    def snapshot(self, sim_seconds=None) -> dict:
        self.finalize(sim_seconds)
        precision = (self.matched / (self.matched + self.false_alarms)
                     if (self.matched + self.false_alarms) else None)
        recall = (self.matched / self.events_detectable
                  if self.events_detectable else None)
        f1 = (2 * precision * recall / (precision + recall)
              if precision and recall else None)
        hours = self.sim_seconds / 3600.0 if self.sim_seconds else None
        return {
            "events_total": self.events_total,
            "events_detectable": self.events_detectable,
            "detected": self.matched,
            "missed": self.missed,
            "false_alarms": self.false_alarms,
            "duplicates": self.duplicates,
            "detection_rate": round(recall, 3) if recall is not None else None,
            "precision": round(precision, 3) if precision is not None else None,
            "recall": round(recall, 3) if recall is not None else None,
            "f1": round(f1, 3) if f1 is not None else None,
            "false_alarms_per_hour": (round(self.false_alarms / hours, 3)
                                      if hours else None),
            "mean_loc_err_km": (round(self.sum_loc_err / self.loc_n, 2)
                                if self.loc_n else None),
            "mean_mag_err": (round(self.sum_mag_err / self.mag_n, 3)
                             if self.mag_n else None),
            "evaluated_sim_hours": round(hours, 2) if hours else None,
            "simulation": True,
            "config": self.cfg.to_dict(),
        }
