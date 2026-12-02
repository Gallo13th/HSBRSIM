# 数据

当前唯一基线：官方 **37.2.0.258741**（2026-12-02 项目所有者批准的全量引擎补全；替换 37.0.2.256589）。
旧的两套表（37.0.0 / 37.0.2）**冻结保留、字节不动**，用于复现历史结果。

## 1. 引擎数据：37.2.0.258741（规则与数值的唯一权威）

- 文件：`rust/crates/hsbg-engine/data/cards.json`。
- 规模：**4293 卡**（mapped 4005 + compat 288），`N_CARDS=4294`；`game_version()` = `37.2.0.258741`。
- 池：minion **256**、spell **77**、hero 120、trinket 234、tier7 12、timewarp **505**。
- Duos 独占内容不入池（135 张 BGDUO：`pools=[]`、`reachable=false`）。
- 生成链（本仓库内可复现）：
  ```bash
  python tools/generate_bg_data.py --tag 258741 --out data/bg_372   # hsdata XML → data/bg_372/
  python tools/p2_data/gen_carddb_372.py                            # → data/p2_372/（含 cards_372.json）
  # 引擎表 = data/p2_372/cards_372.json（字节相同，sha256 见 MANIFEST）
  cd rust && python -m pip install -e .                             # include_str! 重新编译
  ```
- 原始快照：`reversed/hsdata_258741/`（`CardDefs.Bacon.xml`，build=258741，
  sha256 `839b37f3…`；`RaceTagMap.xml` + `README.md` + `source.json`）。该目录不入库（`.gitignore`）。
- 换数据/改机制必须登记 `rust/FORK.md`，并跑 `cargo test --release -p hsbg-engine`。

## 2. 模型输入表与映射

- 文件：`data/p2_372/cards_372.json`（同一份 schema，4293 卡）；`data/p2_372/MANIFEST.json` 记生成命令、
  计数、池口径、字段来源与产物 sha256；`--check` 幂等。
- 卡牌下标：`cards[i] = CardId + 1`，0 = 空槽。**跨数据版本下标不可复用**；
  `data/p2_372/index_map.json` 给 old 3983（37.0.2）↔ card id ↔ new 4293 的映射（moved 3434、197 张
  new_index ≥4096；引擎 `CardId` 已扩到 u32）。
- 中文：`data/p2_372/card_zhcn_372.json` 从 258741 XML 的 `<zhCN>` 重建（4293 条）。
- 37.2 新字段：`mission` / `deity` / `bg_cost` / `script_data[6]`（新卡脚本的 {0}..{5} 数值）。

## 3. 冻结的旧表（历史复现，不要覆盖）

| 文件 | 版本 | 用途 |
|---|---|---|
| `data/bg_*.json`、`pool_minion_texts.json` | 37.0.0.255790 | 旧官方派生数据 |
| `data/p2/cards_37.json`、`p2/MANIFEST.json` | 37.0.0.255790 | 旧模型输入表（3983 卡） |
| `reversed/hsdata_255790/` | 255790 | 旧原始快照 |
| `data/baseline_sota.json` | — | 旧 SOTA 清单（37.0.2 引擎 + 37.0.0 输入表） |
| `data/baseline_sota_372.json` | 37.2 骨架 | 新基线骨架（remap/重标定 pending） |

## 4. 训练与评测依赖的本地数据

| 文件 | 用途 | 入库 |
|---|---|---|
| `data/real_library/library_real_quasi_full.jsonl` | 人类盘面注入库（训练对手分布的核心输入） | 否（`*.jsonl` 被忽略，只在本机） |
| `data/real_library/library_real_degraded.jsonl` | 训练内 dev 面板的默认库 | 否 |
| `data/b13_model_p90.json` | cap1.15 的 p90 表 | 是 |
| `data/sota_pool.json`、`data/baseline_sota.json` | 旧冻结对手池/基线清单 | 是 |
| `data/baseline_sota_372.json` | 37.2 新基线骨架（version 块/card_table/index_map） | 是 |
| `data/comp_*.json` | 休眠特性（买卡规则、阵容偏置）的默认规格路径 | 是 |
| `data/scaling/carriers.json` | `quality_monitor.py --carriers` 的默认输入 | 是 |
| `data/board_problems/` | 场面题线（休眠）的数据 | 仅 meta |

未入库的文件在 `checkpoints/baseline_sota_block2/inputs/` 有备份（该目录被忽略）；
`python scripts/baseline.py check` 会校验它们的 sha256。来源与许可说明见 `data/real_library/README.md`。

## 5. 约束

- 规则与数值以引擎的 37.2.0.258741 数据为准；`hsbg/az/train/common.py` 的 `DATA_VERSION` 与
  `version_lock.py` 的 `RUNTIME_BASELINE` 都锁 `37.2.0.258741`。
- 换卡表后旧 checkpoint 的卡牌 embedding / 观测特征列需要按 `index_map` + layout v2 迁移
  （`hsbg/az/train/card_index_map.py`；旧 state 会因卡表 fingerprint 被拒绝）。
- TavernBench 的 36.6.3 states 不能加载到 37.2 引擎；仓库里的 TavernBench 只做评分复现。
- 37.2 的 timewarp 池按官方 `BACON_TIMEWARPED`（505）重算；trinket 池沿用 37.0.2 基线（37.2 无官方
  offering 表），MANIFEST 已记录该口径。
