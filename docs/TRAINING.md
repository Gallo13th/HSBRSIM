# 训练：从基线出发训练一块

> 本文是操作指南。基线是什么、为什么是它、已知风险，见 [CURRENT_STATE.md](CURRENT_STATE.md)。
> 搜索与自对弈的设计（尚未进入训练主线）见 [AZ_MCTS_SELFPLAY_DESIGN.md](AZ_MCTS_SELFPLAY_DESIGN.md)。

## 0. 当前训练方法是什么

- **纯 PPO，单 learner**：`--sims 0`，lockstep 采集，每局只有 learner 座位产生训练轨迹。
- **对手**：2 席由冻结的网络 checkpoint 驱动，5 席在每回合开始前注入人类盘面（`library_real_quasi_full`，
  full 保真、p75、p=0.9），人类随从身材按 cap1.15 缩放。
- **奖励**：只有终局名次效用。没有塑形、强制升本、买卡或阵容偏置、BC、DPO、KL anchor、搜索。
- **一块** = 10M decisions，从 SOTA 权重以 fresh optimizer 起训；块末用 320 局面板决定是否刷新 SOTA。

这不是「8 座自对弈 + MCTS」。纯自博弈采集在当前入口跑不起来（OOM 或卡住），搜索因 RNG 泄漏不能当教师，
两者都是未完成的方向，不是现状。

## 1. 训练一块

```bash
# 0) 先确认基线文件完好（权重与输入的 sha256、命令一致性）
bash scripts/train_baseline.sh --check

# 1) 预览：环境变量、块级参数、最终命令
OUT=runs/b15_block11 SEED=100011 bash scripts/train_baseline.sh --dry-run

# 2) 真跑（GPU 布局默认同 SOTA：actor 用 5,6，learner cuda:7，评测 cuda:0）
OUT=runs/b15_block11 SEED=100011 bash scripts/train_baseline.sh
```

可覆盖的只有这些环境变量，其余参数一律取基线值：

| 变量 | 含义 | 默认 |
|---|---|---|
| `OUT`、`SEED` | 输出目录、seed（必填） | — |
| `CK` | 起点权重 | SOTA 权重 |
| `TS` | trainer 状态；空 = fresh optimizer，给路径 = 精确续训 | 空 |
| `FROZEN_OPPONENT` | 冻结对手，逗号分隔多个时按冻结席轮换 | 同 `CK` |
| `STOP_DECISIONS`、`MINUTES` | 本块预算 | 10000000、1200 |
| `GPUS`、`DEVICE`、`PROCESSES`、`THREADS`、`EVAL_DEVICE` | GPU 布局 | `5,6`、`cuda:7`、`16`、`1`、`cuda:0` |

冻结对手可以从池里抽：`python scripts/sample_sota_pool.py`（池定义在 `data/sota_pool.json`）。

launcher 会先清掉 shell 里残留的 `HSBG_*` / `HSBRSIM_*`，再导出基线规定的环境变量
（`HSBRSIM_BAN_TRINKETS`、cap 的两个变量、各项偏置为 0），并把它们写进 `BLOCK_INFO.txt`。

训练结束后 launcher 自动跑 96 局库内面板（`runs/eval_panel/<TAG>_panel.json`），那只是趋势参考。

## 2. 判定是否刷新 SOTA

```bash
DEVICE=cuda:2 bash scripts/eval_sota_panel.sh runs/b15_block11/model.pt b15_block11
# -> runs/sota_eval/b15_block11_320.json 与 .env.json（命令、环境变量、权重哈希）
```

320 局、seed 520000、5 席 p0.9 full p75、cap1.15、ban 饰品、无搜索。输出会并排打印当前 SOTA 的数字。
`mean_rank` 低于 SOTA 才刷新：改 `data/baseline_sota.json` 的 `files` 与 `eval.metrics`，
改 `data/sota_pool.json`，在 `DECISIONS.md` 登记。

两个面板不可混算：96 局库内面板不带 cap，同一个 B13 在两种口径下是 5.688 对 5.302。

## 3. 代码在哪

| 环节 | 位置 |
|---|---|
| 入口与参数校验 | `scripts/train_entity_sync.py`（342 个 argparse 参数；基线只用其中约 80 个） |
| 采集 | `hsbg/az/train/parallel_collect.py::collect_ppo_lockstep`、`process_pool.py::ProcessActorPool` |
| 人类盘面注入与 cap | `hsbg/az/train/human_board_pool.py`、`human_obs_full.py` |
| 冻结对手 | `process_pool.py`（多模型按席轮换） |
| PPO | `hsbg/az/train/ppo.py`（loss、GAE、mask）、`ppo_trainer.py`（optimizer/scheduler/状态） |
| 网络 | `hsbg/az/train/entity_model.py`（384d/8L/8H，49 token，pointer head） |
| 规则开关 | `hsbg/az/train/game_rules.py`（ban 饰品、升本折扣、加金币） |

主脚本里有大量默认关闭的 flag 属于已退役线路（塑形、tier-target、DPO、BC、阵容偏置等）。
基线把它们全部关为 0；在基线块里不要打开，否则就不再是基线配方。

## 4. 搜索与自对弈的冒烟路径

AGENTS.md 规定的搜索栈（`hsbg/az/{search,belief,puct,env_api,policy}.py`）仍然保留并有冒烟入口：

```bash
python scripts/az_selfplay_smoke.py --games 2 --epochs 2 --arch tiny --device cpu
python scripts/train_az_ppo.py --games 2 --epochs 1 --arch tiny --device cpu
python scripts/az_eval_search.py --help
```

它们只验证搜索栈能跑通，与当前训练主线无关。搜索在副本上不重播种 RNG，结果会偏向「已实现的未来」。

## 5. 常见问题

- **已有 trainer 在跑**：launcher 默认拒绝并行启动。`ALLOW_RUNNING=1` 可以强行，但会抢 GPU。
- **`OUT` 非空**：换一个目录，或 `FORCE=1` 明确复用。
- **渲染失败**：launcher 会直接中止，不会带着空参数启动训练。
- **换了机器**：`runs/`、`*.jsonl` 不入库。SOTA 权重与未入库输入的备份在 `checkpoints/baseline_sota_block2/`
  （同样不入库），拷过去后用 `--check` 核对。
- **改配方**：不要直接改 `data/baseline_sota.json` 里的命令。另存一份清单，用 `MANIFEST=<路径>` 指定，
  并在 `DECISIONS.md` 登记改动与判据。
