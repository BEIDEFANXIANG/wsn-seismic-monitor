# -*- coding: utf-8 -*-
"""震中与发震时刻反演。

## 到时口径（T02 的核心）

观测到时有两种常见口径，混用会让定位系统性偏移：

* ``absolute_utc``：各台站记录同一个时钟下的绝对到时 ``t_i``（秒或 ISO 字符串）。
  此时 ``t_i = t0 + d_i / v``，t0 未知。
* ``relative_to_first_arrival``：已减去首台到时，``t_i - t_min``。

本模块**只用差分走时**做反演：

    (t_i - t_ref) = (d_i - d_ref) / v

其中 ref 为最先到时的台站。这样无论输入是绝对还是相对口径，都能先归一到
"相对首台"再求解，不依赖未知的 t0；解出位置后再反推 t0：

    t0 = t_ref - d_ref / v

方法：两级网格搜索（粗 0.05° → 细 0.005°）最小化残差平方和。
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import numpy as np

from ..geo import haversine_km
from ..params import (
    LOC_BOUNDS, LOC_COARSE_DEG, LOC_FINE_DEG, LOC_MAX_RMS_S,
    LOC_MIN_AZ_SPREAD_DEG, LOC_MIN_STATIONS, LOC_SPAN_DEG,
    P_SPEED_KM_S, SIMULATION,
)

ABS = "absolute_utc"
REL = "relative_to_first_arrival"
TIME_REFS = (ABS, REL)

# 失败原因（稳定枚举，前端/API 直接展示）
F_NO_OBS = "no_observations"
F_BAD_OBS = "invalid_observation"
F_TOO_FEW = "too_few_stations"
F_DEGENERATE = "degenerate_geometry"
F_HIGH_RESIDUAL = "high_residual"
F_OUT_OF_BOUNDS = "out_of_bounds"
F_NUMERIC = "numerical_failure"


@dataclass
class LocationResult:
    """定位结果（字段与需求文档 §7.2 对齐）。"""

    success: bool
    longitude: float | None = None
    latitude: float | None = None
    origin_time_offset_s: float | None = None   # 相对首台到时的发震时刻（负值）
    origin_time_utc: str | None = None          # 输入为绝对口径时可给出
    residual_rms_s: float | None = None
    station_count: int = 0
    used_station_ids: list[str] = None
    uncertainty_km: float | None = None
    failure_reason: str | None = None
    method: str = "differential_travel_time"
    p_speed_km_s: float = P_SPEED_KM_S
    azimuth_gap_deg: float | None = None
    simulation: bool = SIMULATION

    def to_dict(self) -> dict:
        d = asdict(self)
        d["used_station_ids"] = list(self.used_station_ids or [])
        return d


def _parse_time(value):
    """接受秒数、毫秒时间戳或 ISO 字符串，统一成秒。"""
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return float(value)
    if isinstance(value, str):
        s = value.strip().replace("Z", "+00:00")
        from datetime import datetime
        return datetime.fromisoformat(s).timestamp()
    raise ValueError("arrival_time 必须是数值或 ISO 8601 字符串")


def _azimuth_gap(lons, lats):
    """台站相对质心的方位角覆盖：返回最大空档（度）。空档越小覆盖越好。"""
    clon, clat = float(np.mean(lons)), float(np.mean(lats))
    az = []
    for lon, lat in zip(lons, lats):
        dx = (lon - clon) * 111.2 * math.cos(math.radians(clat))
        dy = (lat - clat) * 111.2
        az.append(math.degrees(math.atan2(dy, dx)) % 360.0)
    if len(az) < 2:
        return 360.0
    az.sort()
    gaps = [az[i + 1] - az[i] for i in range(len(az) - 1)]
    gaps.append(az[0] + 360.0 - az[-1])
    return max(gaps)


def _grid_search(lons, lats, rel, ref_idx, step, span, center, p_speed):
    """在 center 附近 span 范围、step 步长上搜索，返回 (lon, lat, rms)。"""
    clon, clat = center
    lo = np.arange(clon - span, clon + span + 1e-12, step)
    la = np.arange(clat - span, clat + span + 1e-12, step)
    if lo.size == 0 or la.size == 0:
        raise ValueError("空网格")
    LO, LA = np.meshgrid(lo, la)
    # 参考台的走时随候选震中变化，必须逐点计算
    d_ref = np.asarray(haversine_km(LO, LA, lons[ref_idx], lats[ref_idx]), dtype=float)
    cost = np.zeros(LO.shape, dtype=float)
    for i in range(len(rel)):
        if i == ref_idx:
            continue
        d = np.asarray(haversine_km(LO, LA, lons[i], lats[i]), dtype=float)
        resid = (rel[i] - rel[ref_idx]) - (d - d_ref) / p_speed
        cost += resid ** 2
    idx = int(np.argmin(cost))
    return (float(LO.ravel()[idx]), float(LA.ravel()[idx]),
            float(np.sqrt(cost.ravel()[idx] / max(1, len(rel) - 1))))


def _collinearity(lons, lats):
    """台站分布的共线程度：次轴/主轴标准差之比，0 表示完全共线。"""
    clon, clat = float(np.mean(lons)), float(np.mean(lats))
    x = (np.asarray(lons) - clon) * 111.2 * math.cos(math.radians(clat))
    y = (np.asarray(lats) - clat) * 111.2
    if len(x) < 3:
        return 0.0
    cov = np.cov(np.vstack([x, y]))
    w = np.sort(np.maximum(np.linalg.eigvalsh(cov), 0.0))
    if w[1] <= 1e-12:
        return 0.0
    return float(math.sqrt(w[0] / w[1]))


def locate(observations, p_speed=P_SPEED_KM_S, params=None) -> LocationResult:
    """反演震中与发震时刻。

    参数
    ----
    observations : list[dict]
        每项至少包含 ``lon``、``lat``、``arrival_time``；可选 ``station_id``、
        ``time_reference``（默认 absolute_utc）、``uncertainty_s``、``snr``。
    """
    if not observations:
        return LocationResult(False, failure_reason=F_NO_OBS)

    lons, lats, rel, ids, refs, abs_times = [], [], [], [], [], []
    for k, ob in enumerate(observations):
        try:
            lon = float(ob["lon"])
            lat = float(ob["lat"])
            t = _parse_time(ob["arrival_time"])
        except (KeyError, TypeError, ValueError):
            return LocationResult(False, failure_reason=F_BAD_OBS,
                                  station_count=len(observations))
        if not (np.isfinite(lon) and np.isfinite(lat) and np.isfinite(t)):
            return LocationResult(False, failure_reason=F_BAD_OBS,
                                  station_count=len(observations))
        ref = ob.get("time_reference", ABS)
        if ref not in TIME_REFS:
            return LocationResult(False, failure_reason=F_BAD_OBS,
                                  station_count=len(observations))
        lons.append(lon)
        lats.append(lat)
        rels_t = t
        ids.append(str(ob.get("station_id") or f"obs-{k}"))
        refs.append(ref)
        abs_times.append(t)

    n = len(lons)
    if n < LOC_MIN_STATIONS:
        return LocationResult(False, failure_reason=F_TOO_FEW, station_count=n,
                              used_station_ids=ids)

    # 统一口径 → 相对首台
    if any(r == ABS for r in refs):
        t_min = min(abs_times)
    else:
        t_min = min(0.0, min(abs_times))
    rel = [t - t_min for t in abs_times]

    gap = _azimuth_gap(lons, lats)
    collinear = _collinearity(lons, lats)
    if gap > 360.0 - LOC_MIN_AZ_SPREAD_DEG * 2 or collinear < 0.03:
        return LocationResult(False, failure_reason=F_DEGENERATE, station_count=n,
                              used_station_ids=ids, azimuth_gap_deg=round(gap, 1))

    ref_idx = int(np.argmin(rel))
    center = (float(np.mean(lons)), float(np.mean(lats)))

    try:
        lon_c, lat_c, rms_c = _grid_search(lons, lats, rel, ref_idx, LOC_COARSE_DEG,
                                           LOC_SPAN_DEG, center, p_speed)
        lon_f, lat_f, rms = _grid_search(lons, lats, rel, ref_idx, LOC_FINE_DEG,
                                         LOC_COARSE_DEG * 2, (lon_c, lat_c), p_speed)
    except (ValueError, FloatingPointError) as exc:      # 不静默吞：记录原因
        return LocationResult(False, failure_reason=F_NUMERIC, station_count=n,
                              used_station_ids=ids)

    if not (np.isfinite(lon_f) and np.isfinite(lat_f) and np.isfinite(rms)):
        return LocationResult(False, failure_reason=F_NUMERIC, station_count=n,
                              used_station_ids=ids)

    lon0, lat0, lon1, lat1 = LOC_BOUNDS
    if not (lon0 <= lon_f <= lon1 and lat0 <= lat_f <= lat1):
        return LocationResult(False, longitude=round(lon_f, 4), latitude=round(lat_f, 4),
                              residual_rms_s=round(rms, 3), station_count=n,
                              used_station_ids=ids, failure_reason=F_OUT_OF_BOUNDS,
                              azimuth_gap_deg=round(gap, 1))

    # 反推发震时刻（相对首台），绝对口径时再折算成 UTC
    d_ref = float(haversine_km(lon_f, lat_f, lons[ref_idx], lats[ref_idx]))
    offset = -d_ref / p_speed
    origin_utc = None
    if all(r == ABS for r in refs):
        from datetime import datetime, timezone
        origin_utc = datetime.fromtimestamp(abs_times[ref_idx] + offset,
                                            tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    success = rms <= LOC_MAX_RMS_S
    return LocationResult(
        success=success,
        longitude=round(lon_f, 4),
        latitude=round(lat_f, 4),
        origin_time_offset_s=round(offset, 3),
        origin_time_utc=origin_utc,
        residual_rms_s=round(rms, 3),
        station_count=n,
        used_station_ids=ids,
        uncertainty_km=round(rms * p_speed, 2),
        failure_reason=None if success else F_HIGH_RESIDUAL,
        azimuth_gap_deg=round(gap, 1),
    )


def locate_epicenter(detections):
    """向后兼容包装：输入 [{lon, lat, arrival}]（相对首台到时），返回 (lon, lat, rms)。

    失败时抛 ValueError，错误信息即 failure_reason（旧调用方按异常处理）。
    """
    obs = [{"lon": d["lon"], "lat": d["lat"], "arrival_time": d["arrival"],
            "time_reference": REL, "station_id": d.get("node_id")} for d in detections]
    res = locate(obs)
    if not res.success:
        raise ValueError(res.failure_reason or "location_failed")
    return res.longitude, res.latitude, res.residual_rms_s
