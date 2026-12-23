# -*- coding: utf-8 -*-
"""宜宾区域地震目录生成。

无外网时用合成目录（默认）：背景地震 + G-R 震级分布 + 大森余震序列，
覆盖 2010-01-01 至 2025-12-31、M ≥ 2.0，含 2019-06-17 长宁 M6.0 序列。
联网时可用 ``--online`` 从 USGS FDSNWS 拉取真实目录（失败自动回退）。
"""
import csv
import json
import math
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import numpy as np

from .geo import COUNTIES, km_per_deg_lon, nearest_county

MC = 2.0
B_VALUE = 0.90
RATE_PER_YEAR = 110.0
START = datetime(2010, 1, 1, tzinfo=timezone.utc)
END = datetime(2025, 12, 31, 23, 59, 59, tzinfo=timezone.utc)

# 震源区：(名称, 经度, 纬度, 权重, 空间散布 km)
ZONES = [
    ("长宁—双河", 104.90, 28.34, 0.36, 6.0),
    ("珙县", 104.75, 28.30, 0.16, 5.0),
    ("兴文", 105.12, 28.20, 0.18, 5.5),
    ("筠连", 104.52, 28.14, 0.16, 7.0),
    ("屏山", 104.03, 28.60, 0.14, 8.0),
]

# 主震—余震序列
SEQUENCES = [
    dict(seq_id=1, name="长宁", t0="2019-06-17T22:55:43", lon=104.90, lat=28.34,
         depth=16.0, mag=6.0, days=150, n_aft=820, p=1.05, c=0.05, sigma=5.0,
         mag_cap=5.0, place="长宁县",          # 震中位于长宁县双河镇一带
         extra=[("2019-06-22T16:49:00", 104.75, 28.31, 10.0, 5.4, "珙县"),
                ("2019-07-04T02:21:00", 104.77, 28.29, 12.0, 5.6, "珙县")]),
    dict(seq_id=2, name="兴文2013", t0="2013-04-25T06:10:00", lon=105.05, lat=28.22,
         depth=9.0, mag=4.8, days=40, n_aft=180, p=1.02, c=0.05, sigma=4.0,
         mag_cap=4.2, place="兴文县", extra=[]),
    dict(seq_id=3, name="兴文2021", t0="2021-09-16T04:33:00", lon=105.12, lat=28.16,
         depth=11.0, mag=4.6, days=40, n_aft=150, p=1.02, c=0.05, sigma=4.0,
         mag_cap=4.0, place="兴文县", extra=[]),
    dict(seq_id=4, name="筠连2016", t0="2016-01-15T17:10:00", lon=104.55, lat=28.12,
         depth=8.0, mag=4.2, days=30, n_aft=60, p=1.0, c=0.05, sigma=3.5,
         mag_cap=3.6, extra=[]),
]


def _norm_iso(ts):
    """统一 ISO 时间格式（补 Z 后缀）。"""
    ts = ts.strip()
    return ts if ts.endswith("Z") else ts + "Z"


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _sample_mags(rng, n, mc=MC, b=B_VALUE, cap=8.0):
    """按 G-R 关系逆变换抽样（b 为拟合得到的 b 值）。"""
    u = rng.random(n)
    mags = mc - np.log10(1.0 - u) / b
    return np.round(np.clip(mags, mc, cap), 1)


def _omori_offsets(rng, n, days, p=1.05, c=0.05):
    """大森—宇津定律 n(t)=K/(t+c)^p 的到达时间抽样（天）。"""
    u = rng.random(n)
    if abs(1.0 - p) < 1e-9:
        # p = 1 时累积强度为对数形式 A(t)=ln((t+c)/c)
        ln_span = math.log((days + c) / c)
        return np.clip(c * np.exp(u * ln_span) - c, 0.0, days)
    a0 = c ** (1.0 - p)
    aT = (days + c) ** (1.0 - p)
    span = a0 - aT
    base = np.clip(a0 - u * span, 1e-9, None)
    t = np.power(base, 1.0 / (1.0 - p)) - c
    return np.clip(t, 0.0, days)


def _zone_pick(rng, n):
    w = np.array([z[3] for z in ZONES], dtype=float)
    w = w / w.sum()
    idx = rng.choice(len(ZONES), size=n, p=w)
    return idx


def _scatter(rng, lon0, lat0, sigma_km, n):
    dx = rng.normal(0.0, sigma_km, n)
    dy = rng.normal(0.0, sigma_km, n)
    return (lon0 + dx / km_per_deg_lon(lat0), lat0 + dy / 111.2)


def _background(rng):
    years = (END - START).days / 365.25
    n = int(rng.poisson(RATE_PER_YEAR * years))
    secs = rng.random(n) * (END - START).total_seconds()
    times = [START + timedelta(seconds=float(s)) for s in secs]
    zin = _zone_pick(rng, n)
    lons = np.empty(n)
    lats = np.empty(n)
    for k, z in enumerate(ZONES):
        m = zin == k
        if m.any():
            lons[m], lats[m] = _scatter(rng, z[1], z[2], z[4], int(m.sum()))
    depth = np.clip(rng.lognormal(mean=math.log(9.0), sigma=0.45, size=n), 2.0, 25.0)
    mags = _sample_mags(rng, n, cap=5.0)
    out = []
    for i in range(n):
        place, _ = nearest_county(lons[i], lats[i])
        out.append(dict(time_utc=_iso(times[i]), lon=round(float(lons[i]), 3),
                        lat=round(float(lats[i]), 3), depth_km=round(float(depth[i]), 1),
                        mag=float(mags[i]), place=place, source="synthetic",
                        seq_id=0, is_aftershock=0))
    return out


def _sequence(rng, spec):
    t0 = datetime.strptime(spec["t0"], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    # 主震的行政归属按序列定义（震中可能靠近县界，最近县治不一定正确）
    place0 = spec.get("place") or nearest_county(spec["lon"], spec["lat"])[0]
    out = [dict(time_utc=_iso(t0), lon=spec["lon"], lat=spec["lat"],
                depth_km=spec["depth"], mag=spec["mag"], place=place0,
                source="synthetic", seq_id=spec["seq_id"], is_aftershock=0)]

    n = spec["n_aft"]
    offs = _omori_offsets(rng, n, spec["days"], p=spec["p"], c=spec["c"])
    lons, lats = _scatter(rng, spec["lon"], spec["lat"], spec["sigma"], n)
    depth = np.clip(rng.normal(spec["depth"] + 2.0, 3.0, n), 2.0, 25.0)
    mags = _sample_mags(rng, n, cap=spec["mag_cap"])

    for i in range(n):
        t = t0 + timedelta(days=float(offs[i]))
        if t > END:
            continue
        place, _ = nearest_county(lons[i], lats[i])
        out.append(dict(time_utc=_iso(t), lon=round(float(lons[i]), 3),
                        lat=round(float(lats[i]), 3), depth_km=round(float(depth[i]), 1),
                        mag=float(mags[i]), place=place, source="synthetic",
                        seq_id=spec["seq_id"], is_aftershock=1))

    for item in spec["extra"]:
        ts, lon, lat, dep, mag = item[:5]
        place = item[5] if len(item) > 5 else nearest_county(lon, lat)[0]
        out.append(dict(time_utc=_norm_iso(ts), lon=lon, lat=lat, depth_km=dep, mag=mag,
                        place=place, source="synthetic",
                        seq_id=spec["seq_id"], is_aftershock=1))
    return out


def generate(seed=2024):
    """返回按时间排序的事件列表（含 id）。"""
    rng = np.random.default_rng(seed)
    rows = _background(rng)
    for spec in SEQUENCES:
        rows.extend(_sequence(rng, spec))

    rows.sort(key=lambda r: r["time_utc"])
    for i, r in enumerate(rows, 1):
        r["id"] = i
    return rows


def write_csv(rows, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    cols = ["id", "time_utc", "lon", "lat", "depth_km", "mag", "place",
            "source", "seq_id", "is_aftershock"]
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({k: r[k] for k in cols})
    return path


def load_csv(path):
    with open(path, "r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        r["id"] = int(r["id"])
        for k in ("lon", "lat", "depth_km", "mag"):
            r[k] = float(r[k])
        r["seq_id"] = int(r["seq_id"])
        r["is_aftershock"] = int(r["is_aftershock"])
    return rows


# ---------------------------------------------------------------- 联网抓取
def fetch_usgs(t0="2010-01-01", t1="2025-12-31", min_mag=2.0, timeout=10):
    """从 USGS FDSNWS 拉取目录；无网络时抛异常，由调用方回退合成数据。"""
    params = {
        "format": "geojson", "starttime": t0, "endtime": t1,
        "minmagnitude": str(min_mag),
        "minlatitude": "27.5", "maxlatitude": "29.5",
        "minlongitude": "103.5", "maxlongitude": "105.5",
        "orderby": "time-asc",
    }
    url = "https://earthquake.usgs.gov/fdsnws/event/1/query?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    rows = []
    for feat in data.get("features", []):
        p = feat["properties"]
        c = feat["geometry"]["coordinates"]
        t = datetime.fromtimestamp(p["time"] / 1000.0, tz=timezone.utc)
        lon, lat, depth = float(c[0]), float(c[1]), float(c[2])
        rows.append(dict(time_utc=_iso(t), lon=lon, lat=lat, depth_km=depth,
                         mag=float(p["mag"]) if p.get("mag") is not None else 2.0,
                         place=(p.get("place") or nearest_county(lon, lat)[0]),
                         source="usgs", seq_id=0, is_aftershock=0))
    rows.sort(key=lambda r: r["time_utc"])
    for i, r in enumerate(rows, 1):
        r["id"] = i
    return rows


if __name__ == "__main__":  # 便于单独调试
    import argparse
    from . import db

    ap = argparse.ArgumentParser(description="生成/抓取宜宾地震目录")
    ap.add_argument("--seed", type=int, default=2024)
    ap.add_argument("--online", action="store_true", help="尝试从 USGS 拉取")
    ap.add_argument("--out", default=db.CATALOG_CSV)
    a = ap.parse_args()

    db.ensure_dirs()
    rows = None
    if a.online:
        try:
            rows = fetch_usgs()
            print("USGS 拉取成功: %d 条" % len(rows))
        except Exception as e:  # 网络不可用时回退
            print("USGS 不可用(%s)，回退合成目录" % e)
    if rows is None:
        rows = generate(a.seed)
    write_csv(rows, a.out)
    print("已写入 %s：%d 条事件" % (a.out, len(rows)))


def mix_real_synthetic(real_rows, seed=2024, max_syn_mag=4.0,
                       dedup_days=2.0, dedup_km=50.0):
    """真实事件 + 合成小震补齐（演示用混合目录，靠 source 字段区分真伪）。

    · 真实事件（source='usgs'）全部保留；
    · 合成事件只取 M < max_syn_mag 的部分，避免与真实大震重复；
    · 与真实事件在 dedup_days 天 / dedup_km 内重合的合成事件丢弃；
    · 地名统一改为中文县名（USGS 给的是英文 "22 km ESE of Xunchang"）。
    """
    from datetime import datetime

    from .geo import haversine_km, nearest_county

    def ep(s):
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()

    real_t = sorted((ep(r["time_utc"]), float(r["lon"]), float(r["lat"]))
                    for r in real_rows)
    span = dedup_days * 86400
    syn = generate(seed)
    kept = []
    for r in syn:
        if float(r["mag"]) >= max_syn_mag:
            continue
        t = ep(r["time_utc"])
        lon, lat = float(r["lon"]), float(r["lat"])
        dup = False
        for (t0, lo0, la0) in real_t:
            if t0 < t - span:
                continue
            if t0 > t + span:
                break
            if haversine_km(lon, lat, lo0, la0) <= dedup_km:
                dup = True
                break
        if dup:
            continue
        kept.append(dict(r))

    out = []
    for r in list(real_rows) + kept:
        rr = dict(r)
        rr["place"] = nearest_county(float(rr["lon"]), float(rr["lat"]))[0]
        out.append(rr)
    out.sort(key=lambda x: x["time_utc"])
    for i, r in enumerate(out, 1):
        r["id"] = i
    return out
