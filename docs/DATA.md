# 数据

仓库里有**两套**卡牌数据，版本不同、用途不同，不要混为一谈。

## 1. 引擎数据：37.0.2.256589（规则与数值的唯一权威）

- 文件：`rust/crates/hsbg-engine/data/cards.json`（1,754,150 字节，sha256 `7a02d107…`）。
- 来源：上游 AutoTavern 的 37.0.2 发布物，2026-11-05 由提交 `263f3f2` 移植；2026-11-16 用户授权为唯一运行时基线。
- 规模：3983 卡；池计数 minion 245、hero 116、spell 70、trinket 234、tier7 12、timewarp 253。
- **不在本仓库生成**：本机只有 37.0.0 的 hsdata 快照（`reversed/hsdata_255790/`），37.0.2 的原始快照没有拉取。
  `tools/p2_data/gen_carddb_37.py` 生成的是 37.0.0 的表（见下），不是引擎用的这份。
- 换数据：替换 JSON → `cd rust && python -m pip install -e .` → `cargo test --release -p hsbg-engine`，并登记 `rust/FORK.md`。

## 2. 模型输入表：37.0.0.255790（冻结，不要重新生成）

- 文件：`data/p2/cards_37.json`（1,741,174 字节，sha256 `26e40386…`）及 `data/bg_*.json`、`pool_minion_texts.json`、`card_zhcn.json`。
- 生成链（37.0.0 口径）：`tools/rea_fetch_hsdata.py --tag 255790` → `reversed/hsdata_255790/CardDefs.Bacon.xml`
  → `tools/generate_bg_data.py` → `data/bg_*.json` → `tools/p2_data/gen_carddb_37.py` → `data/p2/`。
- **用途**：`hsbg/az/train/entity_model.py` 启动时从 `data/p2/cards_37.json` 读卡牌文本与静态特征，构成模型的
  `card_text` / `card_static` 缓冲。当前基线 SOTA 就是在这张表上训练的。重新生成或改动它会改变模型输入，
  等于让 SOTA 的行为偏离 `data/baseline_sota.json` 记录的状态。
- 与引擎数据的关系：卡牌 ID 与顺序完全一致（所以旧 checkpoint 能直接加载），但有 2832 张卡的条目内容不同
  （主要是生成器的字段映射口径，如 `cost`、`keywords`，不是数值改动）。
- 37.0.0 口径下的构成：3983 = 3695 张 37 映射 + 288 张 36.6.3 compat（`pools=[] / reachable=false`，
  只为让 AutoTavern 的脚本 registry 能解析全部 card id）。

## 3. 训练与评测依赖的本地数据

| 文件 | 用途 | 入库 |
|---|---|---|
| `data/real_library/library_real_quasi_full.jsonl` | 人类盘面注入库（训练对手分布的核心输入） | 否（`*.jsonl` 被忽略，只在本机） |
| `data/real_library/library_real_degraded.jsonl` | 训练内 dev 面板的默认库 | 否 |
| `data/b13_model_p90.json` | cap1.15 的 p90 表 | 是 |
| `data/sota_pool.json`、`data/baseline_sota.json` | 冻结对手池、基线清单 | 是 |
| `data/comp_*.json` | 休眠特性（买卡规则、阵容偏置）的默认规格路径，启动时按默认值引用 | 是 |
| `data/scaling/carriers.json` | `quality_monitor.py --carriers` 的默认输入 | 是 |
| `data/board_problems/` | 场面题线（休眠）的数据 | 仅 meta |

未入库的文件在 `checkpoints/baseline_sota_block2/inputs/` 有备份（该目录被忽略）；
`python scripts/baseline.py check` 会校验它们的 sha256。来源与许可说明见 `data/real_library/README.md`。

## 4. 约束

- 规则与数值以引擎的 37.0.2 数据为准；模型输入表以冻结的 37.0.0 表为准。两者都不许手改。
- 卡牌下标跨版本不可复用；换引擎数据后旧 checkpoint 的卡牌 embedding 需要映射或重训。
- TavernBench 的 36.6.3 states 不能加载到 37 引擎（卡表 fingerprint 会拒绝）；仓库里的 TavernBench 只做评分复现。
- `hsbg/az/train/common.py` 的 `DATA_VERSION` 是 `37.0.2.256589`，与引擎一致；引擎版本以 `E.game_version()` 为准。
