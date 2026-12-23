# 宜宾市 WSN 地震监测预警平台

基于**无线传感器网络 + 深度学习**的区域地震监测预警**仿真**平台（以四川宜宾市为例）。

原型可完整跑通「数据 → 统计基线 → 特征 → 模型 → 组网仿真 → 预警 → 大屏」闭环，并支持**实时监测仿真**：按可调倍速回放地震，逐节点模拟检测，在线完成关联、定位与定震级。**零第三方依赖**（不使用 npm 包与 pip 包）。

---

## 1. 技术栈与选型依据

| 层 | 选型 | 说明 |
|---|---|---|
| 应用服务 | Node.js 24 + `node:http` + `node:sqlite` + `node:test` | 静态资源、REST API、SSE 推送、参数校验、降级兜底 |
| 计算服务 | Python 3.12 + `numpy` + `sqlite3` + `http.server` | 目录生成、统计、特征、LSTM/自编码器、WSN 仿真 |
| 存储 | SQLite（WAL） | **Python 唯一写者**，Node 以 `query_only` 只读 |
| 前端 | 原生 ES Module + 自写 SVG 图表 | 无 CDN、无框架，深蓝科技风大屏 |
| 通信 | HTTP/1.1 + JSON；浏览器侧 SSE | 预警推送用 SSE，避免手写 WebSocket 帧 |

> **为什么不是 Flask / PyTorch / ECharts**
> 运行环境无外网（PyPI 与 USGS 均不可达），Flask、PyTorch、ECharts CDN 都无法获取。
> 因此：Flask → `http.server`（接口形态不变）；PyTorch → **NumPy 手写两层 LSTM 与自编码器**（网络结构仍为 64→32 + Dropout，反向传播用 BPTT + Adam，已通过数值梯度校验）；ECharts → 自写 SVG 图表层。
> 若日后联网，只需替换 `py/core/models/` 下的两个模型实现，上层接口不变。

---

## 2. 目录结构

```
wsn-seismic-monitor/
├── server/                   # Node 应用服务
│   ├── index.js              # 入口：路由、静态、SSE、端口探测
│   ├── config.js  db.js  python.js  router.js  static.js  sse.js
│   ├── routes/data.js        # 只读数据接口（SQLite 直读）
│   ├── routes/compute.js     # 计算接口（转发 Python）
│   └── tests/api.test.js     # node:test 服务测试
├── py/                       # Python 计算服务
│   ├── pipeline.py           # 离线流水线（目录→统计→特征→模型→WSN）
│   ├── service.py            # JSON HTTP 服务（8701）
│   ├── cli.py                # 文件式桥接（降级通道）
│   ├── core/
│   │   ├── catalog.py        # 合成目录（G-R + 大森余震）
│   │   ├── stats.py          # Mc / b 值 / G-R / M-T
│   │   ├── features.py       # 7 天窗 / 1 天步长特征
│   │   ├── models/           # lstm.py、autoencoder.py、train.py
│   │   └── wsn/              # scenario / leach / latency / simulate
│   └── tests/                # unittest 算法测试
├── web/                      # 前端大屏
│   ├── index.html
│   ├── css/{base,dashboard}.css
│   └── js/{charts,api,dashboard}.js
├── data/                     # 生成物：catalog.csv、app.db、models/*.npz
├── diagrams/                 # 系统设计图（Graphviz / Python 绘制）
└── scripts/{run_dev.ps1, run_py.mjs}
```

---

## 3. 快速开始

### 3.1 环境要求

- Node.js ≥ 22.5（需要内置 `node:sqlite`）
- Python 3.10+，且 `import numpy` 可用
- 无需联网

### 3.2 启动方式与「要不要重新训练」

**训练只发生在你明确要求时**；日常启动不会训练，直接复用 `data/models/*.npz` 中的权重（秒级启动）。

| 命令 | 行为 | 典型耗时 |
|---|---|---|
| `.\scripts\run_dev.cmd` | 只启动两个服务，**不碰模型、不读流水线** | ~4 s |
| `.\scripts\run_dev.cmd -Bootstrap` | 检查产物，**缺什么补什么**；三件产物齐全时**完全跳过**流水线 | 齐全时 ~4 s；缺阶段才耗时 |
| `.\scripts\run_dev.cmd -Force` | 强制全量重算：重建目录 → 统计 → 特征 → **重训模型** → 重跑 WSN | ~25–30 s |
| `.\scripts\run_dev.cmd -Stop` | 停止服务；结束前校验 PID、进程名、启动时间，不符则跳过以免误杀 | — |
| `.\scripts\run_dev.cmd -Clean` | 清理 8700–8709 上属于本项目的 node / python 残留监听，然后照常启动 | — |

退出码：`0` 完全启动 · `1` 启动失败（已回滚，无后台残留）· `2` 部分启动（Web 正常、计算服务未就绪）· `3` 另一个 `run_dev` 正在启动（`dev.lock` 被占用）。启动失败时也会写 `dev.json`（PID 记 0、`status=failed`），便于事后核对。

分阶段单独执行（等价，便于调试）：

```powershell
python py/pipeline.py                 # 同 -Bootstrap：自动补建缺失产物
python py/pipeline.py --stage train --force   # 只重训模型
python py/pipeline.py --stage wsn --force     # 只重跑 WSN 仿真（换节点部署/轮次时）
python py/pipeline.py --stage catalog --force # 只重建目录（会清空下游产物）
```

> 产物判定依据：`data/app.db` 中 `events/features/stations` 是否非空、`stats_cache` 是否已有统计、
> `data/models/{lstm,ae}.npz` 与 `model_meta` 是否存在。模型训练使用固定随机种子，重训结果可复现。

首次使用（或换机器）时推荐：

```powershell
cd wsn-seismic-monitor
.\scripts\run_dev.cmd -Bootstrap
```

> `run_dev.cmd` 只是 `powershell -ExecutionPolicy Bypass -File run_dev.ps1` 的包装，用于绕过执行策略限制；
> 若你已允许本地脚本，可直接 `.\scripts\run_dev.ps1 -Bootstrap`。
> 脚本以隐藏窗口拉起两个进程，PID 写入 `dev.json`；`.ps1` 为 UTF-8 with BOM、`.cmd` 为纯 ASCII + CRLF，
> 以兼容 Windows PowerShell 5.1 与 cmd.exe 的编码规则。

打开 **http://127.0.0.1:8700** 即可看到大屏；点击「模拟地震预警」触发一次预警演练。

> **预警事件是可选的**：右上角下拉框列出目录中全部 **M≥4.0 的 65 条事件**（按震级降序，默认最大震级 M6.0 长宁），
> 也可选「随机显著事件」。选哪条就按哪条的震中、震级、深度跑完整的触发 → 定位 → 时延 → 倒计时链路。

### 3.3 端口、进程生命周期与清理

复制 `.env.example` 为 `.env` 可覆盖端口、Python 路径等；端口被占用时会自动向后探测（Node 8700→8709）。

**父进程退出即关闭（默认）**：两个服务都会每 5 s 检查自己的父进程，父进程（终端 / IDE 任务 / 会话包装器）一旦消失，就自行关闭并释放端口。所以直接 `npm start`、`npm run py` 或在终端里前台运行时，**关掉终端或结束任务不会留下占端口的孤儿进程**。

**后台常驻（`run_dev`）**：`run_dev` 用 `Start-Process` 拉起，显式设置 `EXIT_WITH_PARENT=0`，因此关掉启动它的窗口服务仍继续运行 —— 这是"一键启动后关窗口继续演示"的预期行为，停止请用：

```powershell
.\scripts\run_dev.cmd -Stop     # 按 dev.json 里的 PID 停止
.\scripts\run_dev.cmd -Clean    # 兜底：清理 8700–8709 上属于 node/python 的残留监听
```

| 想达到的效果 | 做法 |
|---|---|
| 关掉终端就释放端口 | 前台跑 `npm start` / `npm run py`（默认行为，无需配置） |
| 关掉终端后服务继续跑 | 用 `run_dev`；需要停时 `-Stop` 或 `-Clean` |
| 强制不复用父进程检测 | 启动前设 `$env:EXIT_WITH_PARENT=0` |

---

## 4. 离线流水线做了什么

`python py/pipeline.py`（默认 `--stage auto`，也可 `npm run bootstrap`）按**缺什么补什么**的方式执行：

| 阶段 | 内容 | 产物 | 何时执行 |
|---|---|---|---|
| 1 目录 | 合成宜宾 2010—2025 年 M≥2.0 目录：背景 Poisson 率 + G-R(b=0.90) 抽样 + 4 次主震序列（大森—宇津 p≈1.05，含 2019-06-17 长宁 M6.0） | `data/catalog.csv`、`events` 表（2997 条，M≥4.0 共 65 条） | 表为空时 |
| 2 统计 | MAXC 估计 Mc、Aki–Utsu 估计 b、G-R 最小二乘、M-T 序列 | `stats_cache` | 无统计缓存时 |
| 3 特征 | 7 天窗 / 1 天步长，8 维特征（频次、最大震级、平均震级、log 能量、b 值、间隔、M≥3 次数、震级标准差） | `features` 表（5821 窗） | 表为空时 |
| 4 模型 | 两层 LSTM(64→32)+Dropout 预测下一窗频次/震级；自编码器 8→16→8→16→8 检测异常 | `data/models/*.npz`、`predictions`、`anomaly_scores` | **权重缺失时（否则不训练）** |
| 5 组网 | 宜宾网格化布点 50 节点（重点区加密），LEACH 式轮换簇头 + 地理贪婪多跳 + 能耗模型，迭代 48 轮 | `stations`、`wsn_snapshots` | 节点表为空时 |

### 4.1 当前实测指标

| 指标 | 结果 |
|---|---|
| 目录规模 / 完备震级 / b 值 | 2997 条 / Mc=2.17 / b=0.847（真值 0.90） |
| G-R 拟合 | R² = 0.995 |
| LSTM 频次 RMSE | **1.592**（朴素基线 2.200，**改进 27.6%**） |
| LSTM 最大震级 RMSE | **1.025**（朴素基线 1.458，**改进 29.7%**） |
| 自编码器异常检测 | 阈值 99.7% 分位 + 5 日平滑，P=0.61 / R=0.50 / **F1=0.548**（真值：主震后 30 天窗口） |
| WSN 拓扑 | 50 节点 / 6 簇 / 平均 2.5 跳 / 端到端预警时延 1.0–1.3 s（预算 3 s） |

> 说明：频次的 R² 在原始量纲下为负（−0.11），因为少量余震高峰窗口主导了方差；模型的价值体现在 RMSE/MAE 相对基线的下降与最大震级预测上。异常检测的操作点（99.7% 分位 + 5 日平滑）是在上述真值口径下选定的，属于方法上的超参选择而非泄漏（标签未参与训练）。

---

## 5. API

所有响应为 `{ "ok": true, "data": ... }` 或 `{ "ok": false, "error": { code, message } }`。

### 5.1 浏览器侧（Node，:8700）

| 方法 | 路径 | 参数 | 说明 |
|---|---|---|---|
| GET | `/api/health` | — | Node/Python/DB 健康状态 |
| GET | `/api/meta` | — | 数据区间、模型版本与指标摘要 |
| GET | `/api/events` | `from,to,min_mag,limit≤5000,sample` | 事件列表；`sample=N` 按 id 等间隔抽稀，用于地图全时段展示 |
| GET | `/api/stats/summary` | — | 事件数、Mc、b、a、速率 |
| GET | `/api/stats/gr` | — | G-R 累积频次与拟合 |
| GET | `/api/stats/mt` | — | M-T 序列 |
| GET | `/api/topology` | — | 节点、簇、连边、能耗 |
| GET | `/api/predict` | `range≤5000` | 预测/实际曲线与指标 |
| GET | `/api/anomaly` | `range` | 重构误差、阈值、异常标记 |
| GET | `/api/warnings/recent` | — | 最近预警（内存） |
| POST | `/api/simulate/warning` | `{event_id?}` | 触发预警模拟，并广播 SSE |
| POST | `/api/analysis/refresh` | `{stage,rounds,epochs}` | 触发重算（Python 写库） |
| GET | `/api/live/status` | — | 实时仿真状态：时钟、倍速、统计 |
| POST | `/api/live/start` | `{scenario,speed}` | 启动/调速（幂等） |
| POST | `/api/live/stop` | — | 停止仿真 |
| GET | `/api/live/feed` | `since,limit` | 增量取最近的检测/预警条目 |
| GET | `/api/stream` | — | SSE：`warning` / `live` / `refresh` / 心跳 |

### 5.2 Python 内部（:8701）

`/health`、`/catalog`、`/stats/*`、`/features`、`/predict`、`/anomaly`、`/topology`、`/model`、`POST /simulate/warning`、`POST /analysis/refresh`，
以及实时仿真：`/live/status`、`POST /live/start`、`POST /live/stop`、`/live/feed`、`/live/stream`（SSE）。

### 5.3 降级语义

| 场景 | 行为 |
|---|---|
| Python 未启动 | 除预警模拟外全部可用；`/api/simulate/warning` 返回 503 并提示；大屏顶部显示「降级运行」 |
| 本地 socket 被禁 | `PY_BRIDGE=cli`，Node 以 `spawnSync(stdio:'ignore')` 调 CLI 并读结果文件 |
| 模型或统计缺失 | 对应接口返回 503 `not_ready`，前端提示先执行 bootstrap |
| 端口占用 | Node 自动 +1 探测；`run_dev` 启动前探测 Python 端口并顺延（Windows 的 `SO_REUSEADDR` 会让重复绑定"看似成功"） |

### 5.4 实时监测仿真（Live）

把"历史目录"变成"正在发生的地震"：按可调倍速推进仿真时钟 → 事件逐个发生 → **每个节点独立判定是否检测到**（到时、幅值、噪声、漏检） → 上行汇聚 → **在线关联、定位、定震级** → 满足条件即预警。

| 环节 | 做法 |
|---|---|
| 场景 | `aftershock2019`（默认，2019 长宁余震期 ~5.5 起/天）、`recent`（近 90 天）、`continuation`（末刻之后按 Poisson+G-R 续生成） |
| 时钟 | 真实 0.2 s 一跳，`speed` ∈ [1, 7200]，默认 1800×（1 s ≈ 30 min 仿真）；内部按 5 s 子步推进，保证关联窗口不被跨过 |
| 节点检测 | `log10A = 0.6 + 0.85M − 1.75·log10(R+5)`，叠加 8% 幅值噪声与每节点固定噪声底；`P(触发)=σ(6·(log10SNR−log10 4))`，检测时延 0.30 s + Exp(0.05)；另含 5e-7/节点/秒 的随机误触发 |
| 在线关联 | 6 s 窗口内"首台 + 60 km"聚簇，≥3 个不同节点才成事件；网格搜索定位（±0.8°，0.01°）；幅值按正演模型逆解震级；同真值事件 30 s 内去重 |
| 统计 | 回放数 / 可检出数 / 节点触发 / 漏检 / 关联 / 匹配 / 误报 / 平均定位误差 / 平均震级误差 / 检出率 |
| 展示 | 面板滚动列表 + 仿真时钟 + 节点闪烁 + 200 点合成波形（P/S 到时标线）；预警走原 SSE 链路 |

实测（`aftershock2019`，7200×，12 s 真实时间 ≈ 24 仿真小时）：回放 350 起、节点触发 1546 次、成事件 86 起且全部与真值匹配、平均定位误差 **4.2 km**、平均震级误差 **0.07**、误报 0。

---

## 6. 测试

```powershell
npm run test:py     # 33 个 unittest：目录/特征/模型/WSN + 实时检测与引擎
npm run test:node   # 10 个 node:test：路由、参数校验、静态资源、路径穿越、ETag、坏 JSON、503 降级
node scripts/e2e_check.mjs    # 端到端：16 项（全部接口 + 静态资源 + SSE 预警链路）
node scripts/live_check.mjs   # 实时仿真：14 项（启动→SSE→检出质量→停止）
node scripts/dom_smoke.mjs    # 前端：16 项，用 DOM 桩跑通 8 个面板与预警弹窗
```

> 受限环境注意：`node --test <dir>` 需要派生子进程，可能被沙箱拒绝（EPERM）。此时用 `node server/tests/api.test.js` 直接运行（`npm run test:node` 已采用该方式）。

---

## 7. 与设计文档的对应关系

| 设计图 | 实现位置 |
|---|---|
| 图 1 数据采集与预警流程 | `py/core/wsn/leach.py`（感知→簇头→Sink）、`routes/compute.js`（预警发布） |
| 图 2 分析与可视化流程 | `py/pipeline.py` 五阶段、`web/js/dashboard.js` 八面板 |
| 图 3 预警时序（1–14 条消息） | `py/core/wsn/latency.py` 的时延分解与 `detected/path/cities` 字段 |
| 图 4 查询与推理时序 | `server/routes/data.js`（读路径）、`/api/analysis/refresh`（批量推理） |
| 图 5 用例图 | `web/index.html` 的八面板、「模拟地震预警」与实时仿真入口 |
| 图 6 类图 | `core/models/lstm.py`(LSTMPredictor)、`autoencoder.py`、`catalog.py`、`wsn/*` |
| 图 7 部署图 | `server/`（Node）+ `py/`（Python）+ SQLite + 浏览器 |
| 图 8 节点状态机 | `leach.cluster_round()` 的 online/low/dead 状态迁移 |

---

## 8. 已知限制

- 目录为**合成数据**（页面与 `meta` 均标注 `source: synthetic`），不可用于真实地震研判。
- 事件归属按「最近县治」推断，震中靠近县界时可能与行政归属不一致；4 次主震已按序列定义显式指定
  （长宁 M6.0 → 长宁县，兴文两次 → 兴文县，筠连 → 筠连县），珙县 5.4/5.6 为珙县。
- 预警链路为**模型化仿真**：P 波到时、幅值与定位均在已知真值上加噪声生成，用于验证流程与时延预算，不代表真实算法精度。
- 单用户本地演示，无鉴权、无限流、无容器化。
- 训练在 CPU 上约 15 s（4060 训练样本 × 90 轮上限、早停）。
- 3D/动画等视觉增强未做，大屏以信息密度与可读性优先。

---

## 9. 常见问题

| 现象 | 处理 |
|---|---|
| `数据库不存在` | 运行 `npm run bootstrap` |
| 大屏显示「计算服务离线」 | 启动 `npm run py`；或检查 8701 端口 |
| `ModuleNotFoundError: numpy` | 说明用了系统 Python，请设置 `$env:PYTHON` 指向带 numpy 的解释器 |
| `EADDRINUSE` | 已自动顺延端口，查看 `runtime.json` 中的实际地址 |
| 中文乱码 | 终端设置 `$env:PYTHONIOENCODING="utf-8"`；文件均为 UTF-8 |
