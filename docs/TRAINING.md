# 训练：从基线出发训练一块

> 操作指南（压缩版，2026-11-28）。带各试跑臂配方与过程的全文在 [`_history/TRAINING_full_2026-11-28.md`](_history/TRAINING_full_2026-11-28.md)。
> 基线是什么、已知风险见 [CURRENT_STATE.md](CURRENT_STATE.md)；决定与结论见 [DECISIONS.md](DECISIONS.md)；
> 搜索与自对弈的设计（尚未进入训练主线）见 [AZ_MCTS_SELFPLAY_DESIGN.md](AZ_MCTS_SELFPLAY_DESIGN.md)。

## 0. 当前训练方法是什么

- **纯 PPO，单 learner**：`--sims 0`，lockstep 采集，每局只有 learner 座位产生训练轨迹。
- **对手**：2 席网络席位加 5 席人类盘面注入（`library_real_quasi_full`，full 保真、p75、p=0.9），人类随从身材按 cap1.15 缩放。
  那 2 席网络席位实际是空壳（由 learner 的当前权重驱动、从第 2 个 iteration 起只按 EndTurn；
  [CURRENT_STATE.md](CURRENT_STATE.md) §8 第 7 条）。基线命令原样保留这个行为。
- **奖励**：只有终局名次效用。没有塑形、强制升本、买卡或阵容偏置、BC、DPO、KL anchor、搜索。
- **一块** = 10M decisions，从 SOTA 权重以 fresh optimizer 起训；是否刷新 SOTA 由留出集上的配对面板决定（§2），
  绝对进度看主尺子（修正口径的 7 席人类阶梯）。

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
| `MANIFEST` | 配方清单 | `data/baseline_sota.json`（仓库里唯一的一份） |
| `CK` | 起点权重 | 清单里的 SOTA 权重 |
| `TS` | trainer 状态；空 = fresh optimizer，给路径 = 精确续训 | 空 |
| `FROZEN_OPPONENT` | 冻结对手，逗号分隔多个时按冻结席轮换 | 同 `CK` |
| `STOP_DECISIONS`、`MINUTES` | 本块预算 | 清单的 `block_defaults`（SOTA 清单：10000000、1200） |
| `GPUS`、`DEVICE`、`PROCESSES`、`THREADS`、`EVAL_DEVICE` | GPU 布局 | `5,6`、`cuda:7`、`16`、`1`、`cuda:0` |

冻结对手可以从池里抽：`python scripts/sample_sota_pool.py`（池定义在 `data/sota_pool.json`）。
launcher 会先清掉 shell 里残留的 `HSBG_*` / `HSBRSIM_*`，再导出清单规定的环境变量，并把它们写进 `BLOCK_INFO.txt`。
训练结束后 launcher 自动跑 96 局库内面板（`runs/eval_panel/<TAG>_panel.json`），那只是趋势参考。

### 1.1 精确续训与几个默认关的入口

```bash
# 从某个快照接着跑（同目录续训要 FORCE=1，launcher 只拒绝「非空 OUT」这一种情况）
CK=runs/x/snapshots/step_000441/model.pt TS=runs/x/snapshots/step_000441/trainer.pt \
  OUT=runs/x SEED=220002 FORCE=1 bash scripts/train_baseline.sh
```

| 参数 | 作用 | 备注 |
|---|---|---|
| `--trainer-state` | 恢复 optimizer / scheduler / RNG | **`--lr` 在续训时不生效**（优化器里存着原来的基准）：换基准学习率用 `--resume-lr`（默认 0 = 沿用） |
| `--resume-schedule-updates N` | 续训时把「退火到一半所用的步数」换成 N | 默认 0 = 沿用存下来的调度（旧块走满后学习率停在一半不动）。只在 `--trainer-state` 非空时有意义 |
| `--accum-iters K` | K 个 iteration 的整批梯度平均之后才走一步 Adam | 默认 1 = 逐位不变。被推迟的 iteration 没有步后 KL；学习率按真实的步数退火 |
| `--value-trunk-grad s` | 价值项流回 trunk 的梯度乘 s | 默认 1 = 逐位不变；**不是参数，不进 model.pt / trainer.pt，续训要重新给** |
| `--move-guard 1 --move-cap 0` | 不许换位 | SOTA 配方里守卫为 0 |
| `--frozen-seats-use-checkpoint 1` | 冻结席由传入的权重驱动（不随 learner 变） | 默认 0 = as-trained；计数不按局隔离的问题还没修 |

这几项只在试跑臂里用过（配方与结论见 [DECISIONS.md](DECISIONS.md) §2.3），都不要在基线块里打开。

跑的时候看这几处：

- `[ppo] epoch 1/1 … post_kl=…`（history 里是 `ppo.epochs[0].post_step_kl`）：这一步策略移动了多少。KL 与学习率的平方成正比。
- `[value-warmup] … loss A -> B`：critic 头重拟合后的 B 应在 1.2 附近。
- 快照在 `<OUT>/snapshots/step_<iteration>/model.pt`，每 20 个 iteration 一个。

**长块里熵的漂移是必须盯的量**（最近 10 轮的均值 > 0.80 就停，要在训练期间看，不能等阶梯）。

**停一块**：对准快照——先确认 `snapshots/step_XXXXXX/{model.pt,trainer.pt}` 都已落盘，再给 trainer 发 `SIGTERM`
（`SIGINT` 停不住，它在等采集）。launcher 会在 trainer 退出后收掉采集子进程。同一个目录里续训时，`history.jsonl` 是追加式的，
要把超过快照的行移到备份文件，否则同一个 iteration 会有两行。

## 2. 判定是否刷新 SOTA

判定用协议 v2（[EVAL_PANELS.md](EVAL_PANELS.md)）：留出集、每局重播种策略随机数、候选与现任同 seed 配对。

```bash
# 留出集判定面板：2,560 局，64 分片，4 张卡约 3.7 分钟
python scripts/eval_panel_sharded.py --checkpoint runs/b15_block11/model.pt \
  --games 2560 --seed-base 520000 --shards 64 --devices cuda:0,cuda:1,cuda:2,cuda:3 \
  --human-board-split evaluation --out-dir runs/eval_v2/b15_block11_520000 \
  --compare runs/eval_v2/d0_520000/panel.json

# 主尺子：修正口径的 7 席人类阶梯（命令见 EVAL_PANELS.md §4）
```

规则是预注册的（D-20261124-02）：配对 Δrank（候选 − 现任）的 95% 单侧 bootstrap 上界小于 0，**且**点估计不高于 −0.10；
通过之后在两个候选没见过的 seed 面板上复核，回吐不超过 +0.10，才刷新 `data/baseline_sota.json` 与 `data/sota_pool.json`，
并在 `DECISIONS.md` 登记。参照值：留出集 4.523 ± 0.023，主尺子 L50 0.536。

96 局库内面板不带 cap、标准误约 0.10–0.15，只看趋势，不用于判定。

旧协议的 320 局面板仍然可以跑，只用于核对基线清单是否完好：

```bash
DEVICE=cuda:2 bash scripts/eval_sota_panel.sh runs/b15_16m_dynamic_frozen_block2/model.pt sota_block2
# -> runs/sota_eval/<TAG>_320.json，应逐局复现 runs/b15_search_eval/dynamic_block2_320.json（4.4875）
```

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

主脚本里有大量默认关闭的 flag 属于已退役线路。基线把它们全部关为 0；在基线块里不要打开。

## 4. 搜索与自对弈的冒烟路径

```bash
python scripts/az_selfplay_smoke.py --games 2 --epochs 2 --arch tiny --device cpu
python scripts/train_az_ppo.py --games 2 --epochs 1 --arch tiny --device cpu
python scripts/az_eval_search.py --help
```

它们只验证搜索栈能跑通，与当前训练主线无关。推理期搜索（`train/infer_search.py`）的 rollout 副本每个都用 `Game.reseed` 重播种；
`hsbg/az/search.py`、`belief.py` 的副本还没有，结果会偏向「已实现的未来」。

## 5. 常见问题

- **已有 trainer 在跑**：launcher 默认拒绝并行启动。`ALLOW_RUNNING=1` 可以强行，但会抢 GPU。
- **`OUT` 非空**：换一个目录，或 `FORCE=1` 明确复用。
- **渲染失败**：launcher 会直接中止，不会带着空参数启动训练。
- **换了机器**：`runs/`、`*.jsonl` 不入库。SOTA 权重与未入库输入的备份在 `checkpoints/baseline_sota_block2/`（同样不入库），
  拷过去后用 `--check` 核对。
- **改配方**：不要直接改 `data/baseline_sota.json` 里的命令。另存一份清单，用 `MANIFEST=<路径>` 指定，
  并在 `DECISIONS.md` 登记改动与判据（读法要在结果出来之前写定）。

## 6. 评测编排的教训（2026-11-27 / 28 各错过一次）

- 脚本里每个函数只定义一份；输出被 `$(…)` 捕获的函数不能往 stdout 打说明；取快照时累计决策数要按快照序号过滤。
- `pkill -f` 的模式会匹配到自己的命令行——用 bracket 技巧（`eval_ladde[r]`），同一条命令里不再出现原名。
- **两条链不要同时往一个评测目录里写**（分片文件按「分片数 × 每片局数」布局，互相覆盖）。一条链正在等的目录上也不要手动起阶梯。
- 共享的卡按**空闲显存** ≥ 7 GB 挑非训练卡（训练用的卡永远不用）、从最空的开始、每个设备 8 个分片；`--resume 1` 跳过已完成的分片。
- 带守卫评的阶梯与不带守卫的不可比；分片评测会清掉 `HSBRSIM_*`，规则要靠 `--manifest` 带进去。
