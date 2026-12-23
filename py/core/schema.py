# -*- coding: utf-8 -*-
"""SQLite 表结构定义。Python 为唯一写者，Node 只读。"""

DDL = [
    # 地震事件目录
    """
    CREATE TABLE IF NOT EXISTS events (
        id           INTEGER PRIMARY KEY,
        time_utc     TEXT    NOT NULL,
        lon          REAL    NOT NULL,
        lat          REAL    NOT NULL,
        depth_km     REAL    NOT NULL,
        mag          REAL    NOT NULL,
        place        TEXT    NOT NULL,
        source       TEXT    NOT NULL DEFAULT 'synthetic',
        seq_id       INTEGER NOT NULL DEFAULT 0,
        is_aftershock INTEGER NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_events_time ON events(time_utc)",
    "CREATE INDEX IF NOT EXISTS idx_events_mag  ON events(mag)",

    # 滑动窗口特征（7 天窗 / 1 天步长）
    """
    CREATE TABLE IF NOT EXISTS features (
        win_start   TEXT PRIMARY KEY,
        win_end     TEXT NOT NULL,
        freq        REAL NOT NULL,
        max_mag     REAL NOT NULL,
        mean_mag    REAL NOT NULL,
        log_energy  REAL NOT NULL,
        b_value     REAL NOT NULL,
        gap_days    REAL NOT NULL,
        n_ge3       REAL NOT NULL,
        std_mag     REAL NOT NULL
    )
    """,

    # LSTM 预测结果（含事后回填的实际值，便于前端对比）
    """
    CREATE TABLE IF NOT EXISTS predictions (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        made_at        TEXT NOT NULL,
        target_start   TEXT NOT NULL,
        target_end     TEXT NOT NULL,
        pred_count     REAL NOT NULL,
        pred_max_mag   REAL NOT NULL,
        actual_count   REAL,
        actual_max_mag REAL,
        model_version  TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_pred_target ON predictions(target_start)",

    # 自编码器异常分数
    """
    CREATE TABLE IF NOT EXISTS anomaly_scores (
        win_start    TEXT PRIMARY KEY,
        recon_error  REAL NOT NULL,
        score_smooth REAL,
        threshold    REAL NOT NULL,
        is_anomaly   INTEGER NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_anom_flag ON anomaly_scores(is_anomaly)",

    # WSN 节点状态
    """
    CREATE TABLE IF NOT EXISTS stations (
        node_id     TEXT PRIMARY KEY,
        name        TEXT NOT NULL,
        county      TEXT NOT NULL,
        lon         REAL NOT NULL,
        lat         REAL NOT NULL,
        energy_pct  REAL NOT NULL,
        state       TEXT NOT NULL DEFAULT 'online',
        cluster_id  INTEGER NOT NULL DEFAULT -1,
        is_head     INTEGER NOT NULL DEFAULT 0,
        hops_to_sink INTEGER NOT NULL DEFAULT 0
    )
    """,

    # WSN 分簇快照（整张拓扑一次性存入）
    """
    CREATE TABLE IF NOT EXISTS wsn_snapshots (
        round        INTEGER PRIMARY KEY,
        payload_json TEXT NOT NULL,
        created_at   TEXT NOT NULL
    )
    """,

    # 统计结果缓存
    """
    CREATE TABLE IF NOT EXISTS stats_cache (
        key         TEXT PRIMARY KEY,
        payload_json TEXT NOT NULL,
        computed_at TEXT NOT NULL
    )
    """,

    # 模型元信息
    """
    CREATE TABLE IF NOT EXISTS model_meta (
        version      TEXT PRIMARY KEY,
        trained_at   TEXT NOT NULL,
        arch_json    TEXT NOT NULL,
        metrics_json TEXT NOT NULL
    )
    """,
]

META = {"schema_version": 1, "built_by": "py/pipeline.py"}
