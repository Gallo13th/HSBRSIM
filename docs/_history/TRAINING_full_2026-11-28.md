# 训练：从基线出发训练一块

> 本文是操作指南。基线是什么、为什么是它、已知风险，见 [CURRENT_STATE.md](CURRENT_STATE.md)。
> 搜索与自对弈的设计（尚未进入训练主线）见 [AZ_MCTS_SELFPLAY_DESIGN.md](AZ_MCTS_SELFPLAY_DESIGN.md)。

## 0. 当前训练方法是什么

- **纯 PPO，单 learner**：`--sims 0`，lockstep 采集，每局只有 learner 座位产生训练轨迹。
- **对手**：2 席网络席位加 5 席人类盘面注入（`library_real_quasi_full`，full 保真、p75、p=0.9），
  人类随从身材按 cap1.15 缩放（只缩不放）。
  那 2 席网络席位在参数上写作「冻结 checkpoint」，实际由 **learner 的当前权重**驱动（D-20261124-01）；
  而且策略对象从不 reset、回合动作计数跨局累加，从第 2 个 iteration 起每回合只按一次 EndTurn，
  等于两席不买东西的空壳（[CURRENT_STATE.md](CURRENT_STATE.md) §8 第 11 条）。基线命令原样保留这个行为。
- **奖励**：只有终局名次效用。没有塑形、强制升本、买卡或阵容偏置、BC、DPO、KL anchor、搜索。
- **一块** = 10M decisions，从 SOTA 权重以 fresh optimizer 起训；是否刷新 SOTA 由留出集上的配对面板决定（§2）。

这不是「8 座自对弈 + MCTS」。纯自博弈采集在当前入口跑不起来（OOM 或卡住），搜索因 RNG 泄漏不能当教师，
两者都是未完成的方向，不是现状。

**正在试跑的配方**（[ROADMAP.md](ROADMAP.md) 第 4、6 项）：对手的目标强度改为固定参考 × 倍率，加上大批量，
见 §1.1。它过预注册的规则之前，基线和下面的流程都不变。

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
| `MANIFEST` | 配方清单 | `data/baseline_sota.json` |
| `CK` | 起点权重 | 清单里的 SOTA 权重 |
| `TS` | trainer 状态；空 = fresh optimizer，给路径 = 精确续训 | 空 |
| `FROZEN_OPPONENT` | 冻结对手，逗号分隔多个时按冻结席轮换 | 同 `CK` |
| `STOP_DECISIONS`、`MINUTES` | 本块预算 | 清单的 `block_defaults`（SOTA 清单：10000000、1200） |
| `GPUS`、`DEVICE`、`PROCESSES`、`THREADS`、`EVAL_DEVICE` | GPU 布局 | `5,6`、`cuda:7`、`16`、`1`、`cuda:0` |

冻结对手可以从池里抽：`python scripts/sample_sota_pool.py`（池定义在 `data/sota_pool.json`）。

launcher 会先清掉 shell 里残留的 `HSBG_*` / `HSBRSIM_*`，再导出清单规定的环境变量
（`HSBRSIM_BAN_TRINKETS`、cap 的变量、各项偏置为 0），并把它们写进 `BLOCK_INFO.txt`。

训练结束后 launcher 自动跑 96 局库内面板（`runs/eval_panel/<TAG>_panel.json`），那只是趋势参考。

### 1.1 固定参考 × 倍率 + 大批量，加只升不降的棘轮（现行）

熵系数 0 的那一块（D-20261124-24，`runs/pace1e0_60m`，跑满 60M，两条预注册的读法都成立：late 阶梯 L50 0.3746 → 0.4748）的清单是 `data/baseline_ratchet_pace1_lr30_e0.json`：与 `data/baseline_ratchet_pace1_lr30.json`（人类节奏第一阶段）只差 `--entropy-coef 0`；从 `step_000461` 起 60M，不开换位守卫。现行试跑是 `data/baseline_ratchet_pace1_vtg.json`（D-20261124-26，`runs/pace1vtg_60m`，2026-11-28 05:17 起）。已停用的两份：`data/baseline_ratchet_pace1e4_s2mg.json`（D-20261124-23，`runs/pace2_30m`；换位守卫 + 早期的对手换成人类中位数，不采纳）与 `data/baseline_ratchet_pace1_lr30_e4.json`（D-20261124-22 的 100M 长块 `runs/pace1e4_100m`）只差 `--move-guard 1` 和对手表 `data/pace_stage2_base.json`（t ≤ 9 = 人类中位数，t ≥ 10 = 第一阶段的表）；从那一块 30M 处的快照续训（`CK` 与 `TS` 都取 `runs/pace1e4_100m/snapshots/step_000261`）。`data/baseline_ratchet_pace1_lr30_e4.json` 与 `data/baseline_ratchet_pace1_lr30.json`（D-20261124-20 的 30M 块、D-20261124-21 的 100M 长块 `runs/pace1_100m`——30M → 60M 变好、60M 之后熵的漂移把策略散掉）只差 `--entropy-coef 1e-4`。下面是那份清单的内容：固定的参考 × 倍率配方（不带棘轮）+
**按人类的节奏强制升本**（`HSBRSIM_FORCE_UPGRADE=1`、`HSBRSIM_FORCE_UPGRADE_CURVE=2:2,4:3,6:4,8:5,10:6`、
`HSBRSIM_FORCE_UPGRADE_MAX_TIER=6`；到了曲线上的回合、酒馆还没到那一本，买得起就只许升本）+ **对手表换成
`data/pace_stage1_base.json`**（`scripts/build_pace_table.py`：起点权重在这条曲线下的回合末强度中位数 × 0.8（t9 及以前）/
1.15（t10 起），固定、不随 learner 更新）；奖励只有终局名次，学习率 3e-5。
它的对照是 `data/baseline_ratchet_f30_lr30.json`（D-20261124-12，已跑完），棘轮 stage 的续训用的是 `data/baseline_ratchet10_floor30.json`。
带曲线强制的另外三块（`…_turn.json`、`…_turnr.json`、`…_owned3.json`）都已停用：Σ(攻+血) 的强度信用四种记法全部停用（D-20261124-15 到 -18）。那份清单的默认预算是 100M decisions / 兜底 1080 分钟；30M 的块是 launcher 的覆盖。

**评测编排的一次性脚本**（`/tmp/hsbrsim_lead/`，不入库）在 2026-11-27 犯过两处错，写新的时候要避开：函数只定义一次（同名函数后定义的盖住先定义的）；输出会被 `$(…)` 捕获的函数（取设备、取快照）不能往 stdout 打说明，要打就打到 stderr。另外训练期间的停法（熵的看门狗）要独立于阶梯：阶梯要等空闲的 GPU，一等就是几个小时。第三处错在 2026-11-27 的第二阶段：
取「到达某个决策数的快照」时，累计数要按快照序号过滤，否则取到的是第一个快照；函数的参数序号要在用之前对一个真实的
ladder.json / history.jsonl 试一次。第四处：`pkill -f` 的模式会匹配到自己的命令行（同一条命令里再写到那个脚本名，
就把自己杀掉了）——模式用 bracket 技巧，同一条命令里不再出现原名。
第五、六处（2026-11-28，D-20261124-26 的 30M 核对）：别的用户的作业占着大半张卡时，按「占用 < 3000 MiB」排卡的链一等就是
一小时以上；分片评测对每张卡同时启动「分片数 ÷ 卡数」个进程（每个约 0.6 GB），64 个分片挤在一两张卡上、或与别人
占用 > 8 GB 的卡共用，会直接 CUDA out of memory。现行规则（`eval_pace1vtg_v3.sh`）：按**空闲显存**挑非训练卡
（空闲 ≥ 7000 MiB，从最空的开始，训练用的 4–6 永远不用），每个设备 8 个分片。另外：不要在链正在等的同一个输出目录上
手动起阶梯——失败的分片会留下半截目录，和链自己写的分片编号重叠；要提前跑就先按 PID 把链（主脚本、看门狗、排卡的子壳）
停掉、删掉半截目录、改好规则再重启链，并停掉盯旧输出文件的 waiter。

**trunk 归 critic（D-20261124-25）与 `--value-trunk-grad`（D-20261124-26，默认 1 = 现状、逐位不变）**：价值项在 trunk 上的梯度是
策略项的 2.4e4–4.6e4 倍，由策略主导的 trunk 参数 0.0%——策略只能通过最后的线性头学习（100M 之后头动了 1–2%，每一步里策略自己的
部分约 1%）。`--value-trunk-grad s` 让价值头看 trunk 输出的一个「梯度按比例」的视图：前向逐位不变，价值项流回 trunk 的梯度乘 `s`。
它不是参数，不进 model.pt / trainer.pt：**从带这个参数的快照续训时要重新给**，否则回到 1（现状）。D-20261124-26 取 1.5e-5
（策略占 trunk 梯度的 74%）并把学习率降到 1e-5（策略拿到 trunk 之后同样一个学习率的步子大两个数量级；冒烟按第 5 轮起的步后 KL 读，
头两轮有编译后的数值地板），并且不许换位（`--move-guard 1 --move-cap 0`：D-20261124-24 在 30M 处熵系数 0 之下每局换位还是
3.12 → 17.6，同一个快照不许换位名次 6.166 对 6.220）。清单 `data/baseline_ratchet_pace1_vtg.json`。
**`--accum-iters K`**（D-20261124-26；默认 1 = 每个 iteration 一步、逐位不变）：K 个 iteration 的整批梯度取平均之后才走一步 Adam
（`DeferredAdamStep`）；这些批次之间权重不更新，都是在同一个策略下采的。被推迟的 iteration 权重逐位不变、history 的
`ppo.epochs[0]` 里没有 `post_step_kl`、`ppo.optimizer_stepped` 是 false；学习率按真实的 Adam 步数退火（`--max-updates` 数的是真实的步）。
累加的缓冲不进 `trainer.pt`（半路崩了，这一组里已累加的梯度丢掉）。依据：不许换位时 768 局分成两半的可复现份额没有一致的方向
（−0.66 / −0.53 / +0.54），3,072 局分成两半是 +0.80 / +0.63 / +0.75。D-20261124-26 取 K=4、`--max-updates 135`。
读步后 KL 只看真的走了步的 iteration（`"post_step_kl" in epoch`）。
**`--resume-schedule-updates N`**（D-20261128-01；默认 0 = 沿用 trainer.pt 里存的调度）：只在 `--trainer-state` 非空时有意义，
读入之后把「学习率退火到一半所用的步数」换成 N（`PPOTrainer.reschedule`）——基准学习率、已走的步数、Adam 的状态不变。
旧块走满 `max_updates` 之后学习率停在 `lr_min_ratio` 上，要带着优化器状态接着长跑就得拉长这一段。不带 TS 给它会报错退出。
**评测这一臂的权重除了 `--manifest` 还要透传 `--move-guard 1 --move-cap 0`**，参照用带守卫的阶梯（`*_mg0/`）。

**换位去抖守卫（`--move-guard 1`）在 2026-11-27 之前于主训练路径里不生效**（lockstep / 逐局采集不向守卫报「执行了哪个动作」，
只计数不拦截；只有串行采集与 `quality_monitor` 是对的）。D-20261124-23 的冒烟里查出来并修掉
（`PPOSelfPlayPolicy.note_guard_execution`、`tests/test_move_guard_lockstep.py`）。此前没有哪份基线开着守卫，不受影响。
**评测 `runs/pace1_30m`、`runs/pace1_100m`、`runs/pace1e4_100m`、`runs/pace1e0_60m` 这一类带硬行为改写的权重时必须带 `--manifest <那一臂的清单>`；`runs/pace2_30m` 还要透传 `--move-guard 1 --move-cap 3 --move-repeat-limit 2`（换位守卫是命令行参数，不在清单的环境变量白名单里；`eval_ladder.py` 会把不认识的参数原样透传给分片评测，面板记 `move_guard`，「行为改写」一行里写着「换位守卫 cap=3」）**（`eval_ladder.py` 会把它透传给
分片评测；`eval_panel_sharded.py` 直接有这个参数）：分片评测会清掉继承的 `HSBG_*` / `HSBRSIM_*`，再套清单白名单
（`child_env`），所以只在 shell 里 export 是没用的——2026-11-25 的第一次起点阶梯就是这样评成了不带强制的策略。
面板的 `panel_free` 会是 false、`free_config.force_upgrade_curve` 记着曲线；比较输出与阶梯报告里有一行「行为改写」。
人类形状的世界 `data/baseline_human_shape_lr30.json`（D-20261124-14，`runs/hs_30m`）已跑完、**不采纳**：对起点 ΔL50 −0.179，
升本塌到每局 0.52 次。塑形的两版（`data/baseline_ratchet_f30_lr30_shape.json`：塑形进回报、由 GAE 累加，冒烟没有通过；
`data/baseline_ratchet_f30_lr30_direct.json`：直接记分，跑满 30M，强度比值 0.128 → 0.109）都已停用：逐决策的即时信用
歧视回报延迟的动作、偏袒当场记分的动作、不计战斗损失（D-20261124-15 的结果）。
固定参考的配方在 `data/baseline_fixed_reference.json`，由 SOTA 清单机械派生
（`python scripts/build_relative_manifest.py --variant fixed --check` 核对派生规则；差别是清单里
`derived_from.diff_from_sota` 的 22 项，见 [DECISIONS.md](DECISIONS.md) D-20261124-10）。

- **对手**：参考表是旧封顶世界里人类席注入后强度的中位数（`data/relative_world_floor_cap115.json`），
  5 个席位分别是它的 0.7 / 0.9 / 1.1 / 1.3 / 1.5 倍，每局打乱。参考表不依赖 learner。
- **批量**：一个 iteration 768 局，只走一步（约 16 万个决策）；lr 1.2e-5；无流水线；
  每个 iteration 更新前重热 critic 头。
- **棘轮**（`ratchet10_floor30` 多出来的 6 个参数）：交给采集的参考表在基准表与人类强度表
  （`data/human_reference_p50.json`）之间逐回合按对数插值，`表[t] = 基准[t]^(1−s) × 人类[t]^s`。
  learner 连续 10 个 iteration 的平均终局名次 ≤ 4.0 时 `s` 加 0.05，上限 1.0，**永不下调**；`s = 0` 与固定参考逐位相同。
  `--human-board-ratchet-min-s 0.30` 是 `s` 的下限：启动与续训时 `s` 至少是 0.30。
  `s` 与没判定的窗口随表落在 `<OUT>/strength_table.json` 的 `meta.ratchet_state`，续训时自动恢复。
- **学习率**：`--lr` 只在 fresh optimizer（`TS` 留空）时生效——续训从 `trainer.pt` 恢复优化器与调度器，改 `--lr` 没有用。
  lr 1.2e-5 时每步的步后 KL 只有 3e-5–9e-5（74M decisions 累计 0.028 nats），策略几乎不动；现行试跑用 3e-5（4e-5 的冒烟偏热），
  `--max-updates 180` 让学习率在 30M 的块里退火到一半。
- **训练世界里的名次对对手强度不敏感**（对手参考表从基准表抬到人类中位数，平均名次只差 0.18）：它只是棘轮的判据，
  不是进度。进度看 7 席人类阶梯与 `scripts/human_gap.py`。
- **基线没有变**：SOTA 配方仍是 `data/baseline_sota.json`；所有配对比较都以 SOTA 的面板为参照。

```bash
MANIFEST=data/baseline_ratchet10_floor30.json bash scripts/train_baseline.sh --check
MANIFEST=data/baseline_ratchet10_floor30.json OUT=runs/x SEED=220002 bash scripts/train_baseline.sh --dry-run

# 精确续训（从某个快照接着跑；同目录续训要 FORCE=1，launcher 只拒绝「非空 OUT」这一种情况）
MANIFEST=data/baseline_ratchet10_floor30.json OUT=runs/fr_stage_100m SEED=220002 \
  CK=runs/fr_stage_100m/snapshots/step_000441/model.pt TS=runs/fr_stage_100m/snapshots/step_000441/trainer.pt \
  STOP_DECISIONS=27803900 MINUTES=480 GPUS=4,5 DEVICE=cuda:6 EVAL_DEVICE=cuda:7 FORCE=1 \
  bash scripts/train_baseline.sh
```

跑的时候看这几处：

- `[ppo] epoch 1/1 … post_kl=…`（history 里是 `ppo.epochs[0].post_step_kl`）：这一步策略移动了多少。
  大批量 + 无流水线时同一行里的 `kl=` 恒是地板，没有信息。冒烟里 `post_kl` 约 1e-3。
- `[value-warmup] … loss A -> B`：每个 iteration 重热 critic 头，B 应在 1.1 附近。
- `[relative-world] iter i 表 sha=… 棘轮 s=… 名次 …（窗口 k 轮）`：`名次` 是本轮 learner 的训练世界平均名次
  （history 里是 `relative_world.learner_rank_mean`），窗口满 10 轮时 ≤ 4.0 就会看到 `s` 上调、sha 变化。
  同一行后面是逐回合的「表值（learner 中位，n）」；晚回合的 n 小是幸存者，不要当成强度。
  下限把 `s` 抬上去时，`strength_table.json` 的判定记录里会多一条 `kind: "floor"`。
- 快照在 `<OUT>/snapshots/step_<iteration>/model.pt`，每 20 个 iteration 一个。

训练在跑的时候可以跑全量 pytest。2026-11-24 22:44 之前不行：一项单测会在真的 /dev/shm 上按 1 小时阈值清共享内存，
把跑了超过 1 小时的训练块的段删掉（D-20261124-12 的事故）；现在有 owner 文件的族不会被按时间删。

中途要停就对准快照：先确认 `snapshots/step_XXXXXX/{model.pt,trainer.pt}` 都已落盘，再给 trainer 发 `SIGTERM`
（`SIGINT` 停不住，它在等采集）。launcher 会在 trainer 退出后收掉采集子进程；重启时从最新的快照续训，
两次快照之间的 iteration 丢弃。`history.jsonl` 是追加式的：同一个目录里续训时，把超过快照的行移到备份文件，
否则同一个 iteration 会有两行。

已经停用的清单：`data/baseline_relative_world.json`（相对对手世界 / 跑步机，W1 训练到 18.8M 时显著变差，
D-20261124-05 的结果），保留作记录，不要再拿它起训。`data/baseline_ratchet.json` 是棘轮的第一段
（判定窗口 20 轮，只跑了 iteration 361–380），`data/baseline_ratchet10.json` 是第二段（窗口 10 轮，381–440），
再由 `ratchet_f30_lr30` 接替；`data/baseline_fixed_reference.json` 是 20M pilot 与前 59M 用的配方。
开着 `--shaping-coef` 时，history 的采集段带塑形统计：量级核对看 `reward_shaping_abs_max_per_game_mean`
（每局 `|F|` 最大值的平均），`reward_shaping_abs_max` 是全体决策里的最大值，会被个别大战团的局末项拉高。
两种记分方式：`--shaping-credit return`（默认）把塑形项放进回报、由 GAE 累加，局末 Φ=0；`--shaping-credit direct`（D-20261124-15 修订）
只把同一回合内相邻两次决策之间的 Φ 变化记给前一条决策，不进 GAE，建批时逐决策加到名次优势上，采集 meta 带
`shaping_direct_reward_leak_max`（回报里漏进塑形项的最大值，应为 0）。两种口径：`--shaping-mode sigma` 只算战团，
`owned` 算战团 + 手牌里随从。默认口径（塑形进回报、由 GAE 累加）不采纳：塑形项经 GAE 累加后几乎是纯噪声（优势标准差 0.21 → 0.44）。
直接记分（D-20261124-15）会动策略，但有偏袒：零信用的升本被排挤、法术的信用晚一步、刷新不花钱、买进手牌就拿满信用。
`owned` 口径的三项计价（D-20261124-18）补这些偏袒：`--shaping-hand-spell-value`（手牌法术的记分价值）、
`--shaping-gold-value`（每金币折多少强度）、`--shaping-hand-factor`（手牌折扣，打出时记剩下的部分）。
**以上塑形与下面的回合末强度项都已停用**（D-20261124-15 到 -18：四种记法要么把行为改坏、要么 10M 处强度不动；
D-20261124-19 说明 Σ(攻+血) 量不出人类强度从哪里来）。代码与开关保留，默认全关，不要再拿它们起训。
**回合末强度项**（`--turn-strength-coef`、`--turn-strength-mode`，D-20261124-16/-17）不走塑形器。`residual`（默认）：
同一回合上用整批的 (局, 回合) 段回归掉回合开始时的战团，残差拉到标准差 `--turn-strength-target-std`（默认 0.25，0 = 不拉平）
后 × λ 记给该回合的每一条决策、直接加到优势上；
`level`（D-20261124-16 的第一次启动，只占优势方差的 3%，太弱）：回合最后一条决策加 λ ×（对数强度 − 同回合的同批局均值)，
进回报与 GAE。进程池里各 worker 建批时不加这一项，父进程在合并后的整批上加（回归要用整批算，各 worker 只有几十局）。
采集 meta 带 `turn_strength`（口径、段数、各回合的局数 / 回合开始与回合末的强度中位 / 回归斜率 / 残差标准差）
与 `turn_strength_pairs`（必须等于段数，否则训练直接报错）。
训练里开着 `--human-board-resolve-pending 3` 时，采集 meta 在有席位被清过待定选择之后多一个键 `human_board_resolve_pending`。

## 2. 判定是否刷新 SOTA

判定用协议 v2（[EVAL_PANELS.md](EVAL_PANELS.md)）：留出集、每局重播种策略随机数、候选与现任同 seed 配对。

```bash
# 留出集判定面板：2,560 局，64 分片，4 张卡约 3.7 分钟
python scripts/eval_panel_sharded.py --checkpoint runs/b15_block11/model.pt \
  --games 2560 --seed-base 520000 --shards 64 --devices cuda:0,cuda:1,cuda:2,cuda:3 \
  --human-board-split evaluation --out-dir runs/eval_v2/b15_block11_520000 \
  --compare runs/eval_v2/d0_520000/panel.json
# -> runs/eval_v2/b15_block11_520000/panel.json（含与现任的配对 Δrank、bootstrap 区间、verdict）

# 固定阶梯：绝对进度（level 0.5 / 1 / 2 / 4）
python scripts/eval_ladder.py --checkpoint runs/b15_block11/model.pt \
  --out-dir runs/eval_v2/b15_block11_ladder --compare runs/eval_v2/d0_ladder/ladder.json
```

规则是预注册的（D-20261124-02）：

1. 配对 Δrank（候选 − 现任，越低越好）的 95% 单侧 bootstrap 上界小于 0，**且**点估计不高于 −0.10；
2. 通过之后，在两个候选没见过的 seed 面板上复核，回吐不超过 +0.10，才刷新 `data/baseline_sota.json`
   与 `data/sota_pool.json`，并在 `DECISIONS.md` 登记。

现行 SOTA 的参照值：留出集 4.523 ± 0.023（三个面板合并 7,680 局），`L50 = 0.97`
（`runs/eval_v2/`，哈希记在 `data/baseline_sota.json` 的 `inputs`）。

**主尺子是 7 席人类参照阶梯**（2026-11-24 晚起，[EVAL_PANELS.md](EVAL_PANELS.md) §4）：目标是让强度逼近人类高手，
留出集面板只作回归核对。SOTA 在这条阶梯上的 L50 是 0.629 [0.616, 0.642]（`runs/eval_v2/d0_human7/`）。

```bash
python scripts/eval_ladder.py --checkpoint runs/x/model.pt --games 2560 --seed-base 520000 \
  --shards 64 --devices cuda:0,cuda:1,cuda:2,cuda:3 \
  --reference-table data/human_reference_p50.json --reference-factor 1.0 \
  --levels 0.125,0.25,0.5,1,2 --human-board-seats 7 \
  --out-dir runs/eval_v2/x_human7 --compare runs/eval_v2/d0_human7/ladder.json
python scripts/human_gap.py runs/eval_v2/d0_human7/level_1 runs/eval_v2/x_human7/level_1 --label SOTA --label X
```

两点限制：

- 96 局库内面板不带 cap、标准误约 0.10–0.15，只看趋势，不用于判定；不要和留出集面板混算。
- 现行试跑的块不单独刷新 `data/baseline_sota.json`（项目所有者不再要求簿记，D-20261124-11）；
  SOTA 的权重与面板是所有配对比较的参照，保持不动。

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

主脚本里有大量默认关闭的 flag 属于已退役线路（塑形、tier-target、DPO、BC、阵容偏置等）。
基线把它们全部关为 0；在基线块里不要打开，否则就不再是基线配方。

## 4. 搜索与自对弈的冒烟路径

AGENTS.md 规定的搜索栈（`hsbg/az/{search,belief,puct,env_api,policy}.py`）仍然保留并有冒烟入口：

```bash
python scripts/az_selfplay_smoke.py --games 2 --epochs 2 --arch tiny --device cpu
python scripts/train_az_ppo.py --games 2 --epochs 1 --arch tiny --device cpu
python scripts/az_eval_search.py --help
```

它们只验证搜索栈能跑通，与当前训练主线无关。推理期搜索（`train/infer_search.py`）的 rollout 副本现在每个都
用 `Game.reseed` 重播种；`hsbg/az/search.py`、`belief.py` 的副本还没有，结果会偏向「已实现的未来」。
引擎没有 `reseed` 时推理期搜索直接报错，不会悄悄退化。

## 5. 常见问题

- **已有 trainer 在跑**：launcher 默认拒绝并行启动。`ALLOW_RUNNING=1` 可以强行，但会抢 GPU。
- **`OUT` 非空**：换一个目录，或 `FORCE=1` 明确复用。
- **渲染失败**：launcher 会直接中止，不会带着空参数启动训练。
- **换了机器**：`runs/`、`*.jsonl` 不入库。SOTA 权重与未入库输入的备份在 `checkpoints/baseline_sota_block2/`
  （同样不入库），拷过去后用 `--check` 核对。
- **改配方**：不要直接改 `data/baseline_sota.json` 里的命令。另存一份清单，用 `MANIFEST=<路径>` 指定，
  并在 `DECISIONS.md` 登记改动与判据。
