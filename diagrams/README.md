# 系统设计图集 · 源文件说明

本目录存放《基于无线传感器网络与深度学习的地震监测预警平台（以四川宜宾市为例）》
系统流程图、时序图与 UML 图的全部源文件与输出图片。

成品文档：`../docs/系统设计图集.docx`（8 幅图 + 图示说明 + 要素表）

## 图目录

| 图号 | 文件 | 类型 | 生成方式 |
| --- | --- | --- | --- |
| 图 1 | `out/图1_系统数据采集与预警流程图.png/.svg` | 流程图 | Graphviz（`src/图1_*.dot`） |
| 图 2 | `out/图2_平台数据分析与可视化流程图.png/.svg` | 流程图 | Graphviz（`src/图2_*.dot`） |
| 图 3 | `out/图3_地震事件采集与预警时序图.png` | 时序图 | Python 脚本（`gen_sequence.py`） |
| 图 4 | `out/图4_平台数据查询与模型推理时序图.png` | 时序图 | Python 脚本（`gen_sequence.py`） |
| 图 5 | `out/图5_UML用例图.png/.svg` | UML 用例图 | Graphviz（`src/图5_*.dot`） |
| 图 6 | `out/图6_UML类图.png/.svg` | UML 类图 | Graphviz（`src/图6_*.dot`） |
| 图 7 | `out/图7_UML部署图.png/.svg` | UML 部署图 | Graphviz（`src/图7_*.dot`） |
| 图 8 | `out/图8_UML状态图.png/.svg` | UML 状态图 | Graphviz（`src/图8_*.dot`） |

## 重新生成

```bash
# 0) 依赖：Graphviz（dot 命令）、Python 3 + Pillow、python-docx
python diagrams/gen_assets.py      # 生成 UML 参与者图标 assets/actor.png
python diagrams/gen_graphviz.py    # 渲染 src/*.dot -> out/*.png (240 dpi) + out/*.svg
python diagrams/gen_sequence.py    # 渲染图 3、图 4
python scripts/gen_diagram_docx.py # 重新生成 docs/系统设计图集.docx
```

Windows 下若 `dot` 未加入 PATH，可把 `gen_graphviz.py` 中的 `DOT` 变量改为
`C:\Program Files\Graphviz\bin\dot.exe` 的实际路径。

## 修改约定

1. **只改源文件**：.dot 改文字/配色/结构，时序图改 `gen_sequence.py` 中的 `messages` 列表，不要直接编辑 PNG。
2. **配色语义固定**：深蓝=通用处理与感知层，青色=汇聚层与深度学习模型，橙色=触发与判定，
   红色=预警/异常/告警，灰色=存储与外部数据源，浅黄便签=注释。
3. **术语与正文一致**：簇头 CH、汇聚节点 Sink、监测服务器、监测大屏。
4. **编号连续**：时序图消息编号 1→14 与正文描述一一对应。

## 目录结构

```
diagrams/
├── assets/actor.png          # UML 参与者（火柴人）图标
├── src/*.dot                 # 流程图、UML 图的 Graphviz 源文件
├── out/*.png / *.svg         # 输出图片
├── lib_canvas.py             # 时序图画布（字体、圆角矩形、箭头、虚线等图元）
├── lib_seq.py                # 时序图引擎（生命线、激活条、opt 片段、注释框）
├── gen_assets.py             # 辅助素材生成
├── gen_graphviz.py           # Graphviz 批量渲染
└── gen_sequence.py           # 图 3、图 4 的数据与渲染入口
```
