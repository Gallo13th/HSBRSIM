# CURRENT_STATE — 2026-11-23（基线重置）

> 本文件是**唯一现状来源**；历史过程与已被取代的方案在 [`_history/`](_history/README.md)。
> 每个数字都带口径；没有口径的数字一律不引用。
> 本次基线重置的决策见 [DECISIONS.md](DECISIONS.md) D-20261123-01 起 6 条；清理的完整记录见
> [_history/CLEANUP_BASELINE_RESET_2026-11-23.md](_history/CLEANUP_BASELINE_RESET_2026-11-23.md)。
>
> **2026-11-23 晚些时候的方向决定（D-20261123-07）**：依据 [RL_FORMALIZATION.md](RL_FORMALIZATION.md)，
> 项目所有者定下四项——对手强度跟随 learner、允许改引擎、critic 可用全量信息、预算按 100M–300M 一个 stage。
> 2026-11-24 已落地：评测协议 v2、引擎的 `reseed` 与 `observe_privileged`、冻结席位的显式开关、度量审计
> （D-20261124-07）；特权 critic 的离线检验没有收益，不采纳（D-20261124-08）。
> **相对对手世界（跑步机）不采纳**：W1 训练到 18.8M 时对固定对手显著变差（D-20261124-05 的结果）。
> **现行试跑**：固定参考 × 倍率 + 大批量（D-20261124-10）。20M 的 pilot 在留出集面板上比 SOTA 好 0.21 名
> （三个 seed 面板合并 7,680 局，[−0.267, −0.152]），已按预注册续训到 100M。工作顺序见 [ROADMAP.md](ROADMAP.md)。
>
> **2026-11-24 晚的目标重申（D-20261124-11）**：项目所有者只关心让强度逼近人类高手。尺子换成人类强度
> （`data/human_reference_p50.json`、7 席人类参照阶梯、`scripts/human_gap.py`）。现状：learner 的强度中位数在 t12 是人类的
> 0.17、t15 是 0.03（t9–t15 几何平均 0.14），整局停在酒馆 3 级。修正口径（注入前清掉待定选择，D-20261124-13）下
> SOTA 的 L50 是 **0.54**（旧口径 0.63，偏松）。固定参考世界再训 38M 只在弱对手上量得出进步，
> 所以 stage 在 59.4M 处（`step_000361`）改成**只升不降的棘轮**：对手的参考表只在 learner 扛得住时向人类强度抬，
> 永不下调。棘轮 stage `runs/fr_stage_100m` 在 `step_000461`（约 75.5M）处停。
> **大批量线上策略几乎不动**（D-20261124-12）：74M decisions 的步后 KL 累计 0.028 nats。学习率提到 3e-5 的块
> （`runs/lr30_30m`，30M）让策略动了 0.093 nats、到过 4 级的局从 20% 升到 45%，**强度没有变**（对起点 ΔL50 −0.014 [−0.054, +0.023]）。
> **现行试跑**（D-20261124-14）：训练世界的形状直接取人类曲线（人类表 × 0.6^(1−s)，注入前清掉待定选择），学习率 3e-5，
> `data/baseline_human_shape_lr30.json`，`runs/hs_30m`，2026-11-25 08:24 启动。
> **what-if**（D-20261124-15）：learner 的战团 ×1.5 就能和人类中位的对手打平（名次 6.11 → 4.60）——
> 差的是随从本身的质量。接着要试的是把战团强度放进奖励（单变量 A/B，对照是学习率 3e-5 那一块）。

## 0. 一句话

- **引擎**：`rust/` 的 `hsbg_engine`（AutoTavern TavernGym fork），数据 **37.0.2.256589**（3983 卡）。
  动作 0..244 与 AutoTavern 逐位一致；245..273 只在 Python 侧声明，引擎未实现。观测 3227 floats + 124 cards。
  2026-11-24 新增 `Game.reseed(seed)` 与 `Game.observe_privileged(seat)`（特权观测 4,440 floats + 231 cards，
  只给 critic 用），都不改变任何现有对局。
- **训练方法**：纯 PPO，单 learner。对手是 2 席网络席位加 5 席人类盘面注入（full、p75、p0.9、cap1.15），奖励只有终局名次；
  `--sims 0`；没有塑形、强制升本、买卡或阵容偏置、BC、DPO、KL anchor、搜索。
  **更正（2026-11-24）**：那 2 席网络席位名义上是「冻结 checkpoint」，实际由 **learner 的当前权重**驱动；而且它们的策略对象
  从不 reset，回合动作计数跨局累加，**从第 2 个 iteration 起每回合只按一次 EndTurn**（见 §8 第 11 条）。
  也就是说 SOTA 的训练对手实际是「5 席人类盘面 + 2 席不买东西的空壳」。
- **SOTA**：`runs/b15_16m_dynamic_frozen_block2/model.pt`，sha256 `9ee2b16c77cadf258f8bc5c64729a1fddda5757fa4a9db60995c74eac7908be5`。
  评测协议 v2（留出集、每局重播种）下 7,680 局 mean_rank **4.523 ± 0.023**；固定阶梯 `L50 = 0.97`。
  旧协议的 320 局面板是 4.4875 / 46.875%，那是 8 个块里挑出的最小值，只用于核对基线清单。
- **基线**：配方固化在 `data/baseline_sota.json`（含 `eval_v2` 块）。训练入口 `scripts/train_baseline.sh`，
  判定面板 `scripts/eval_panel_sharded.py`，进度尺子 `scripts/eval_ladder.py`。操作见 [TRAINING.md](TRAINING.md)。
- **门禁**：不是全绿。Rust 0 项失败、pytest 18 项失败，这 18 项都早于清理或与其无关（§7）。
- **训练侧已经量到的事实**（2026-11-24，[DECISIONS.md](DECISIONS.md) D-20261124-07/08）：
  - 一个 Adam 步约 9.6 局，梯度噪声尺度的临界批量至少约 600 局（外推 1,400–6,200 局），一步的信噪比平方只有 0.004–0.009；
  - 价值项占 trunk 梯度的 1.000（范数是策略项的三千倍量级），策略参数往哪走基本由 critic 的拟合决定；
  - 流水线 lag 1 带来一项与批次无关、加大批量压不掉的恢复力，是策略自己的更新量的十倍量级；
  - 特权 critic（对手真实随从 / 手牌 / 卡池）对终局名次没有超出 learner 自己观测的预测力，不做；
  - **相对对手世界（跑步机）不采纳**：W1 在 18.8M 处对固定对手显著变差（留出集配对 Δrank +0.19 [+0.09, +0.29]，
    阶梯 L=1 +0.22 [+0.12, +0.32]），57.8M 处仍然差（+0.16、+0.30）；learner 自己中后期的强度中位数掉了 13%–22%。
    目标取 learner 自己的分布，是对「整体水平」中性的世界（D-20261124-05 的结果）。
- **现行试跑（D-20261124-10）**：`data/baseline_fixed_reference.json`。
  对手 = 旧封顶世界里对手的实际强度 × 0.7 / 0.9 / 1.1 / 1.3 / 1.5，参考表固定、不依赖 learner；
  一个 iteration 768 局、只走一步（约 16 万个决策），lr 1.2e-5，无流水线，每个 iteration 重热 critic 头。
  **20M pilot 的结果**（`runs/fw_w2_20m/model.pt`）：留出集面板与 SOTA 同 seed 配对，三个面板合并 7,680 局
  Δrank **−0.210 [−0.267, −0.152]**（单面板 −0.18 / −0.22 / −0.23）；固定阶梯四个 level 的点估计都是变好
  （−0.11 / −0.07 / −0.05 / −0.01），只有 L=0.5 显著；ΔL50 +0.040 [−0.012, +0.089]。
  这是基线建立以来第一次在留出集面板上显著超过 SOTA。变好来自少升本、多铺场（每局升本 1.83 对 2.30）。
  固定参考的 stage（`runs/fw_stage_100m`，13:03–18:20）在 `step_000361`（59.42M decisions）处停，
  iteration 361–376 丢弃，换成下面的棘轮。
  **基线仍是 SOTA 配方**（`data/baseline_sota.json`）：pilot 的模型满足刷新规则，但项目所有者不再要求刷新登记
  （D-20261124-11）；候选权重备份在 `checkpoints/candidate_fw_w2_20m/`。
- **离人类高手还有多远**（D-20261124-11；人类表是 10k+ MMR 玩家回合末战团强度的中位数，t8 266 → t14 21,136，每回合翻一倍）：

  | | SOTA | W2-20M | W2@58M（`step_000361`） | 棘轮 75M（`step_000461`） |
  |---|---:|---:|---:|---:|
  | 强度比值 t9 / t12 / t15（留出集面板） | 0.48 / 0.16 / 0.03 | 0.49 / 0.17 / 0.03 | 未评 | 未评 |
  | 强度比值 t9–t15 几何平均（留出集） | 0.135 | 0.143 | | |
  | 回合差 t12 / t15（留出集） | 落后 2.6 / 5.4 回合 | 2.5 / 5.3 | | |
  | 7 席人类阶梯的名次 ℓ=0.125 / 0.5 / 1 / 2 | 2.58 / 4.08 / 5.34 / 7.03 | | 2.43 / 4.06 / 5.30 / 7.01 | 2.44 / 4.03 / 5.30 / 7.01 |
  | 7 席人类阶梯的 L50（名次 4.5 对应的人类强度倍数） | 0.629 [0.616, 0.642] | | 0.641 [0.626, 0.655] | 0.647 [0.634, 0.661] |
  | 同上，**修正口径**（注入前清掉待定选择，D-20261124-13） | **0.536** [0.527, 0.546] | | | 0.550 [0.541, 0.560] |
  | 学习率 3e-5 的块末（D-20261124-12）：修正口径的 L50 / 旧口径 L50 / 到过 4 级的局（旧口径 L1） | | | | 0.542 [0.532, 0.552] / 0.641 / 45.2% |
  | L1 面板上强度比值的几何平均 | 0.135 | | 0.139 | 0.138 |
  | 到过酒馆 4 级的局（7 席阶梯 L1） | 38.4% | | 9.0% | 20.3% |
  | 每局升本次数（7 席阶梯 L1） | 2.33 | | 1.83 | 2.07 |

  W2@58M 对 SOTA 的配对 ΔL50 是 +0.027（log2）[−0.012, +0.065]，不显著；Δrank 只在 ℓ ≤ 0.25 显著。
  **旧口径在 ℓ ≥ 0.5 偏松**（t6、t9 的注入从来没有成功过）：修正口径下 SOTA 的 L50 是 0.536 [0.527, 0.546]，
  ℓ=1 的名次是 6.15（旧口径 5.34）；棘轮 stage 的终点是 0.550 [0.541, 0.560]。此后以修正口径为准。
  棘轮 stage 的终点（75M）对它的起点 W2@58M：ΔL50 +0.014 [−0.023, +0.051]，各档 Δrank 都不显著——**没有更接近人类**；
  对 SOTA：ΔL50 +0.041 [+0.005, +0.079]。唯一量到的朝目标的机制变化是升本周数：到过 4 级的局 9.0% → 20.3%，
  主要发生在对手参考表的下限抬到 0.30 之后（D-20261124-11 的结果）。
- **现行试跑（D-20261124-11）**：`data/baseline_ratchet10_floor30.json` = 固定参考配方 + 棘轮 + `s` 的下限。
  对手的参考表 `表[t] = 基准[t]^(1−s) × 人类[t]^s`；learner 在训练世界里连续 10 个 iteration 的平均名次 ≤ 4.0 时 `s` 加 0.05，
  上限 1.0（= 每个回合都是人类中位数），永不下调。`s = 0` 与固定参考逐位相同。
  stage `runs/fr_stage_100m` 分三段：18:43 从 `step_000361` 起训（窗口 20 轮，升到 0.05）；19:18 起换成窗口 10 轮，
  升到 0.15 后在阈值上停了三轮、第四轮按噪声升到 0.20；20:36 起加下限 0.30，从 `step_000441`（72.20M）续训，
  对手参考表是 t8 307、t10 925、t12 1,781、t14 3,396。
  加下限的原因：训练世界的名次对对手强度不敏感（§8 第 14 条），只靠名次门槛世界会停在 learner 不需要升本就能应付的强度。
  stage 在 `step_000461`（75.1M）处停、没有跑满 100M：按预注册的读法没有更接近人类（见上表），原因见下一条。
- **大批量线上策略几乎不动**（D-20261124-12）：pilot 20M 到棘轮 stage 共 460 步、约 74M decisions，步后 KL 累计只有 **0.028 nats**，
  每步从 7.5e-4 掉到 2–3e-5（学习率退火 + Adam 稳态下有效步长正比于梯度的一致性）。pilot 头几步之后，
  每局升本次数（1.83 → 1.83 → 1.87）和强度比值（0.143 → 0.139 → 0.138）都没有再变。所以在当前配方下，世界设计不可能起作用。
  棘轮 stage 在 `step_000461`（约 75.5M）处停。
- **学习率 3e-5 的块（D-20261124-12，已跑完）**：`data/baseline_ratchet_f30_lr30.json` = 棘轮世界（`s` 的下限 0.30）+ 学习率 3e-5
  （原 1.2e-5 的 2.5 倍）、按块长退火。从 `step_000461` 的权重以 fresh optimizer 起新块（续训时改不了学习率），30M decisions
  （`runs/lr30_30m`，中途因共享内存被单测清掉崩过一次，从 10M 快照续跑）。**结果：主判据没有达到**——
  对起点的 ΔL50 旧口径 −0.014 [−0.054, +0.023]、修正口径 −0.022 [−0.054, +0.011]；逐回合的强度没有变（t12 的中位数 778 → 783）。
  步后 KL 累计 0.093 nats（之前 74M 的 3.3 倍）；到过 4 级的局 20.3% → 45.2%，每局升本 2.07 → 2.46。
  对 SOTA：留出集 Δrank −0.091 [−0.195, +0.013]，胜率 +5.1 pp [+3.4, +6.8]。读法：策略在动、升本在涨，强度没有跟着变。
- **现行试跑（D-20261124-14）**：`data/baseline_human_shape_lr30.json`——训练世界的形状直接取人类曲线：
  人类席的参考表 = 人类强度表 × 0.6^(1−s)（5 个席位是它的 0.5–1.3 倍，棘轮把倍数从 0.6 抬到 1），注入前先清掉席位待定的选择，
  学习率 3e-5、fresh optimizer，30M，`runs/hs_30m`（2026-11-25 08:24 起）。从 lr 3e-5 那一块的终点起。
  冒烟：注入成功 82%（被拒的全是已出局席位），训练世界名次 3.5，活到 t12 的局 72%。
  预注册：**修正口径**的 7 席阶梯对起点的配对 ΔL50 与强度比值；10M 处的早停核对没有触发
  （对起点 ΔL50 −0.017 [−0.050, +0.017]；ℓ=1 的名次 +0.140 [+0.063, +0.214]；升本回落到 11%）。
- **战团强度换得来名次**（D-20261124-15，what-if 探针 `scripts/board_mult_probe.py`）：把 learner 的战团在每个回合末
  设成自然强度的 k 倍，对人类中位强度的 7 席对手（修正口径，每个点 1,280 局、同 seed 配对）：

  | k | 1 | 1.25 | 1.5 | 2 | 3 |
  |---|---:|---:|---:|---:|---:|
  | 平均名次 | 6.11 | 5.21 | **4.60** | 3.90 | 3.28 |
  | 对 ×1 的配对 Δ | — | +0.90 [+0.80, +1.00] | +1.51 [+1.41, +1.61] | +2.21 [+2.11, +2.30] | +2.83 [+2.73, +2.92] |

  8 席里名次 4.5 是打平：**战团强度比现在高 50%，learner 就能与人类中位的对手打平**；翻倍就明显占优。
  强度比值这把尺子成立，训练要找的是每个回合 +50% 的强度（t12 780 → 1,170），不是 6 倍。
- **塑形 A/B（D-20261124-15，待启动）**：`data/baseline_ratchet_f30_lr30_shape.json`——学习率 3e-5 那一块的清单
  + 战团强度的势函数塑形（`--shaping-coef 5e-4`，升本项关，世界固定在 `s = 0.30`）。对照就是那一块
  （同起点、同世界、同 seed），唯一变量是奖励。本配方的 critic 是名次交叉熵，塑形项不会被抵消，
  等价于「名次 + 线性的强度奖励」——这一臂**改了奖励口径**，是否作为默认由项目所有者定。

## 1. SOTA 与评测口径

### 1.1 数字（协议 v2，2026-11-24）

留出集（库里 `split=evaluation` 的 316 行）、每局重播种策略随机数、对手 5 席人类盘面 full p75 p0.9、旧封顶语义
（cap1.15）、ban 饰品、无搜索。每个面板 2,560 局。

| seed_base | rank ± SE | top4 | win | survive12 | tier≥4 |
|---|---:|---:|---:|---:|---:|
| 520000 | 4.505 ± 0.040 | 49.5% | 9.6% | 64.3% | 36.6% |
| 522560 | 4.511 ± 0.040 | 49.7% | 9.1% | 64.0% | 37.0% |
| 525120 | 4.554 ± 0.040 | 49.3% | 9.0% | 63.4% | 37.4% |
| **合并 7,680 局** | **4.523 ± 0.023** | | | | |

固定阶梯（对手目标强度 = level × 参考表，参考表是旧封顶的数值）：

| level | 0.5 | 1 | 2 | 4 |
|---|---:|---:|---:|---:|
| rank ± SE | 2.753 ± 0.035 | 4.589 ± 0.042 | 6.772 ± 0.029 | 7.504 ± 0.017 |
| top4 | 82.8% | 47.8% | 10.0% | 1.2% |

`L50 = 0.97`（bootstrap 95% 区间 0.94–1.00）。这是以后量绝对进度的尺子。
产物在 `runs/eval_v2/`（`d0_<seed_base>/`、`d0_ladder/`），哈希记在 `data/baseline_sota.json` 的 `inputs` 里。

旧协议的 320 局面板（全库、全进程一条随机数流）是 4.4875 / 46.875% / win 14.69% / survive12 53.44%，
出处 `runs/b15_search_eval/dynamic_block2_320.json`。`scripts/eval_sota_panel.sh`（`--policy-rng legacy`）
在重建后的引擎上仍然逐局复现（2026-11-24：320/320 相同）。它只用于核对基线清单，不再用于判定。

### 1.2 各种面板不可混用

| 面板 | 命令 | 对手 | 用途 |
|---|---|---|---|
| **人类参照的 7 席阶梯**（D-20261124-11） | `scripts/eval_ladder.py` + `scripts/human_gap.py` | 7 席全部注入，目标强度 = level × 人类中位数（`data/human_reference_p50.json`） | **主尺子**：`L50`、逐回合强度比值、酒馆等级 |
| **留出集判定面板** | `scripts/eval_panel_sharded.py` | 5 席人类盘面 full p75 p0.9，cap1.15，ban 饰品，留出集 | 候选与现任的同 seed 配对判定；现在只作回归核对 |
| **固定阶梯** | `scripts/eval_ladder.py` | 目标强度 = level × 参考表 | 回归核对（`L50`） |
| 库内趋势面板 | `scripts/eval_panel.sh`（launcher 收尾自动跑） | 不带 cap，96 局，`legacy` 随机数 | 只看趋势 |
| 训练内 dev 面板 | `train_entity_sync.py --eval-*` | `library_real_degraded`，8 席，分位 auto，96 局 | 只看趋势 |

判定规则（预注册，D-20261124-02）：候选与现任同 seed 配对，每臂不少于 2,560 局；配对 Δrank 的 95% 单侧上界小于 0
且点估计不高于 −0.10 才算通过；通过后再在两个未见过的 seed 面板上复核，回吐不超过 +0.10 才刷新。
一个 2,560 局面板用 64 分片、4 张卡约 3.7 分钟。细节见 [EVAL_PANELS.md](EVAL_PANELS.md)。

### 1.3 冻结对手池（`data/sota_pool.json`）

| 成员 | checkpoint | 320 局 rank / top4 |
|---|---|---|
| block2（SOTA） | `runs/b15_16m_dynamic_frozen_block2/model.pt` | 4.4875 / 46.9% |
| 20M | `runs/b15_16m_frozen_league_110_anchor0/eval/ckpt_020020446.pt` | 4.666 / 45.6% |
| 50M | `runs/b15_16m_frozen_league_110_anchor0/eval/ckpt_050014872.pt` | 4.716 / 45.9% |
| old80M | `runs/b15_16m_frozen_league_300m_v3/eval/ckpt_080009795.pt` | 4.803 / 40.6% |
| old110M | `runs/b15_16m_frozen_league_300m_v3/eval/ckpt_110023474.pt` | 4.788 / 38.4% |
| block5 | `runs/b15_16m_dynamic_frozen_block5/model.pt` | 4.522 / 48.1% |

block5 的 rank 没有超过 SOTA，但 top4 与 survive12 更高，所以入池。

## 2. 基线配方

完整内容在 `data/baseline_sota.json`，这里只列要点。命令逐字取自 SOTA run 的 `BLOCK_INFO.txt`（342 项参数）。

| 项 | 取值 |
|---|---|
| 采集 | lockstep，192 局/iteration（约 3.8 万个 learner 决策），16 个 actor 进程，`--sims 0` |
| 更新 | 每个 iteration 17–19 次 Adam 步，每次 2,048 个决策，约等于 10 局（[RL_FORMALIZATION.md](RL_FORMALIZATION.md) §8.2） |
| 对手 | `--frozen-seats 2`；`--human-board-seats 5`、p0.9、`full`、`p75`、`--human-board-fast-inject 1` |
| PPO | epochs 1，minibatch 512 × grad-accum 4，lr 3e-6（`lr_min_ratio` 0.5），clip 0.2，target KL 0.02，λ 0.995，γ 1.0，entropy 0.001 |
| 关闭 | `move_guard 0`、`anchor_beta 0`、`forced_upgrade 0`、`comp_buy_bias 0`、`comp_plan_w 0`、`bc_coef 0`、`dpo_coef 0`、`pi_coef 0` |
| 环境变量 | `HSBRSIM_BAN_TRINKETS=BG36_MagicItem_414`；`HSBRSIM_HUMAN_BOARD_CAP_JSON=data/b13_model_p90.json`；`HSBRSIM_HUMAN_BOARD_CAP_FACTOR=1.15` |

环境变量的证据等级：ban 饰品有 launcher 和面板 JSON 两处落盘证据；cap 的两个变量在评测侧已有实测支持
（重跑逐项相同），在训练侧只有文档依据（当时的 run 元数据与 `train.log` 都没有记录）。

一块只允许改这些：输出目录、seed、decisions 上限、时长、起点权重、trainer 状态、冻结对手、GPU 布局。
`python scripts/baseline.py check` 会校验权重与输入的 sha256，并确认渲染出的命令与清单只差这些参数。

### 2.1 训练一块

```bash
bash scripts/train_baseline.sh --check
OUT=runs/b15_block11 SEED=100011 bash scripts/train_baseline.sh --dry-run
OUT=runs/b15_block11 SEED=100011 bash scripts/train_baseline.sh          # 10M decisions，fresh optimizer

# 判定：留出集、同 seed 配对、每臂 2,560 局（约 4 分钟）
python scripts/eval_panel_sharded.py --checkpoint runs/b15_block11/model.pt \
  --games 2560 --seed-base 520000 --shards 64 --devices cuda:0,cuda:1,cuda:2,cuda:3 \
  --human-board-split evaluation --out-dir runs/eval_v2/b15_block11_520000 \
  --compare runs/eval_v2/d0_520000/panel.json
python scripts/eval_ladder.py --checkpoint runs/b15_block11/model.pt \
  --out-dir runs/eval_v2/b15_block11_ladder --compare runs/eval_v2/d0_ladder/ladder.json
```

判定规则是预注册的（§1.2，D-20261124-02）：配对 Δrank 的 95% 单侧上界小于 0 且点估计不高于 −0.10，
再在两个未见过的 seed 面板上复核。旧协议的 320 局面板仍然逐局复现，只用于核对基线清单。
**现行试跑（固定参考 × 倍率 + 大批量 + 棘轮，[ROADMAP.md](ROADMAP.md) 第 1、4、6 项）的主尺子是 7 席人类阶梯（D-20261124-11），
留出集面板只作回归核对；SOTA 登记簿记不再要求。**
刷新后要同时更新 `data/baseline_sota.json`、`data/sota_pool.json`，并在 `DECISIONS.md` 登记。

### 2.2 已验证

- 冒烟（2026-11-23）：`OUT=runs/_smoke_baseline SEED=99993 STOP_DECISIONS=1000000`，rc=0，1,014,726 decisions，
  24 iterations，421 s；`illegal_actions=0`、`truncated_games=0`、`restarts=0`；冻结对手每轮约 4,100 个决策。
  收尾的 96 局面板 rank 4.49 / top4 50%。
- SOTA 之后训练栈的改动只有一次提交（`faae6f7`）：`parallel_collect.py` 删掉 comp 匹配奖励的辅助函数，
  `process_pool.py` 加多冻结对手轮换；lockstep 主路径未改。
- 引擎重建后的旧协议复现（2026-11-24，提交 `f141946` 之后）：`scripts/eval_sota_panel.sh` 320 局逐局名次与
  `runs/b15_search_eval/dynamic_block2_320.json` 相同（320/320），79 个标量键相等，`mean_rank` 4.4875。
  也就是说 `reseed`、`observe_privileged` 与收窄的 `A_CANCEL` 没有改变基线对局。

## 3. 血统

```text
runs/az_stage300m_b13_base.pt                      （来源无记录）
  → runs/az_stage300m_b13          eval/ckpt_080005726.pt    B13 的 80M 点
  → runs/b15_16m_cap_ppo_100m      eval/ckpt_020043328.pt    干净 PPO 100M 的 20M 峰值
  → runs/b15_16m_frozen_league_300m_v3   80M / 110M          冻结联赛（旧池成员）
  → runs/b15_16m_frozen_league_110_anchor0   20M / 50M       取消 KL anchor
  → runs/b15_16m_dynamic_frozen_block2   SOTA
```

每一步的 sha256 都与下一步 `BLOCK_INFO` 里记录的值吻合，记在 `data/baseline_sota.json` 的 `files` 里。
这 10 个权重文件是 `runs/` 下仅存的权重；其余 1,623 个权重与 npz 已在清理时删除，日志保留。

## 4. 动态冻结联赛的实际情况

2026-11-21 至 11-22 的做法：每块 10M decisions，从 SOTA 权重以 fresh optimizer 起训，冻结对手取当前 SOTA 或池成员，
块末跑 320 局决定是否刷新。

| 块 | 冻结对手 | 320 局 rank / top4 | 配方 | 判定 |
|---|---|---|---|---|
| block1 | 20M | 5.119 / 34.1% | 同 SOTA | 失败 |
| **block2** | 20M | **4.4875 / 46.9%** | — | **SOTA** |
| block3 | block2 | 4.766 / 42.2% | 同 SOTA | 失败 |
| block4_v2 | block2 + 50M | 4.675 / 43.75% | **不同** | 失败 |
| block5 | 50M + old80M | 4.522 / 48.1% | **不同** | 入池 |
| block6 | old110M + block5 | 4.7125 / 43.4% | **不同** | 失败 |
| block7 | block5 + old110M | 4.556 / 45.3% | **不同** | 失败 |
| block8 | 50M + 20M | 4.7875 / 42.5% | **不同** | 失败 |

「不同」指 block4_v2 到 block8 用的是 `faae6f7` 之后的 launcher，其中 `--move-guard 1`、`--human-board-sample auto`、
`--anchor-beta 0.1`（全程）被写死，与 SOTA 的 0 / p75 / 0 相反（D-20261123-02）。
所以只有 block3 是同配方对照；联赛本身有没有收益，目前没有干净的证据。
11-23 的 `b15_16m_selfplay_block9`、`b15_16m_selfplay_block10_30m` 同样带着写死的值，没有见到 320 局记录。

**更正（2026-11-24，D-20261124-01）**：上表「冻结对手」一列记的是 `--frozen-opponent` 传入的 checkpoint。
由于 §8 第 11 条的问题，这两个席位在训练里实际由 learner 的当前权重驱动，并不是那个 checkpoint。
所以「换个冻结对手」这一步在这些块里没有真的生效，各块之间真正的差别只有起点、seed 和写死的三个参数。

## 5. 已退役线路

结论都已登记；细节在 `docs/_history/` 下各线路的设计文档。代码大多还在（主脚本顶层 import），基线中全部关闭。

| 线路 | 结论 |
|---|---|
| 势函数奖励塑形、tier-target 奖励 | 通路有效、无可测收益（D-20261030-01、-03） |
| BC 预训练 warm-start、全模型 BC / 蒸馏 | 强度或名次崩溃；BC 辅助正则中性（D-20261030-05，B09、B15） |
| upgrade DPO、流派软偏置、move guard | s 系列曾采纳；SOTA 配方里全为 0（D-20261123-04） |
| 镜像快照、镜像对手库、轨迹库 | 终审不通过，未启用 |
| 强制升本、买卡规则、`comp_fit`、阵容脚本席、`comp_plan_bias` | 升本问题解决但其余中性或无效（B08–B14） |
| 冻结克隆对手（B04） | 明确更差，157M 停 |
| 长强局 advantage 加权（B06） | 目标指标变差，关闭 |
| 阵容课程（B15） | 严格口径 0 合格；7 轮评审无一放行 |
| 搜索蒸馏、搜索标签训练、ExIt、小专家课程 | 未迁移；搜索教师因 RNG 泄漏不可用 |
| 复利 / 经济 / 战斗沙盒 | 完全不迁移 |
| Firestone 混池、Firestone BC、12000 复盘 BC | 稀释高回合样本或无提升，不接入 |
| 90M 外部模型、TavernAgent v0.3、GRPO pilot | 未超过 SOTA / 适配失败 / 无稳定信号 |

反复出现的工程问题比算法问题更值得防：以为开了其实没开（`COMP_BUY_PARTNER` 没 export、ramp 没传入、
辅助头的训练目标在进程间丢失）、评测与训练的环境变量不同源、评到错误的权重。
launcher 把环境变量写进 `BLOCK_INFO.txt`、`baseline.py check` 校验哈希，都是为了堵这类问题。

## 6. 暂停中的线路

- **B15 回放课程**：模块、脚本、测试保留（`hsbg/az/train/{comp_replay,comp_curriculum,target_*,replay_capture,
  observed_offers,version_lock,free_protocol,upgrade_action_bias}.py`），默认关闭。评审记录在 `docs/_history/`。
  它的 capture 数据（原 `artifacts/`，237 GB）已删除，重启用需要重新采集。
- **GRPO pilot**：`scripts/grpo_comp_pilot.py`；结论是暂停不接入。
- **实时代打**（`hsbg/live/`）：Windows 上的脚本式机器人，不加载模型，与训练栈没有代码连接。
  `live_pilot.py`、`live_bridge_pilot.py`、`hsbg/live/turn_search_live.py` 目前 import 会失败（依赖仓库里不存在的模块）。

## 7. 门禁现状（2026-11-24 实测；pytest 为提交 `df2f554` 之后的全量运行）

| 项 | 清理前（`768c732`） | 清理后（11-23） | 现在（11-24） |
|---|---|---|---|
| `cargo test --release --no-fail-fast -p hsbg-engine` | 45 个目标：44 通过，1 失败 | 相同 | **0 项失败**（`f141946` 实测；此后引擎没有改动） |
| `pytest tests -q` | 1 个收集错误 + 27 项失败 | 19 项失败 | **18 项失败**（都是下面登记过的），1395 通过，20 跳过 |
| `run_tavernbench.py --check` | 26/26 | 26/26 | 26/26 |
| `train_baseline.sh --check` | — | 通过 | 通过（`baseline.py check` 同） |

**2026-11-24 22:44 的事故（已修）**：`tests/test_train_throughput.py` 的一项在真的 /dev/shm 上调共享内存的陈旧清理，
按 1 小时的阈值把一个在跑的训练块（段已建 78 分钟）的段全删了，trainer 崩溃（D-20261124-12）。有 owner 文件的族现在永远不按时间删，
单测改在临时目录里跑。此前的两次门禁运行（19:27、22:13）没出事只是因为当时训练块的段还不到 1 小时。
清理没有引入新的失败；减少的 9 项是 1 个收集错误、1 项随线路删除的测试、7 项因修复 `--help` 崩溃而通过的测试。
11-24 又减少 2 项（下面两条）。此后新增的测试（相对对手世界的接线、跑步机、评测预设与口径守卫、
度量审计、特权 critic、步后 KL 诊断）全部通过。


### 7.1 Rust：0 项（已解决）

`cards_diagnostics::no_action_step_and_environment_done_agree_without_terminal_reward` 原先失败。
根因是 11-08 的空 mask 逃生口比 `cancel()` 支持的范围宽：`actions.rs` 对任何「无可选」的待选都放行 `A_CANCEL`，
而 `cancel()` 只处理买不起的饰品单，于是出现了「合法却不被接受」的动作。
已把逃生口收窄到「付费饰品单且无可选项」（`f141946`），两条测试都通过。

### 7.2 pytest：18 项

| 数量 | 测试 | 原因 |
|---:|---|---|
| 9 | `test_sandbox_gate_action_buff`、`test_sandbox_hand_slot`、`test_sandbox_trinkets` | 沙盒模块（只作为 `infer_search.py` 的依赖保留）的行为断言 |
| 6 | `test_human_arena_ui`、`test_human_arena_undo`、`test_human_arena_v2` | 断言的是旧的 HTML 文本 |
| 1 | `test_az_ppo::test_ppo_trainer_state_roundtrip` | 仅凭 trainer 状态重建 `PPOConfig` 失败（`comp_match_schema` 是构造后加的属性） |
| 1 | `test_ceiling_aux::test_attach_ceiling_head_zero_init` | 测试还按 1 维头写，实现已是 4 维 |
| 1 | `test_move_guard::test_lockstep_meta_has_guard_stats` | `move_guard=0` 时的 meta 断言 |

`test_fast_injection::test_fast_inject_stdlib_backend_identical` 原先记作「fast 注入路径与参考路径不一致」，
11-24 查清了：两条路径的结果一致，失败是因为测试构造的局面带着待选饰品单，引擎拒绝注入（`pending_choice`）。
测试已改成从可注入的座位里取局面（`bdb752b`），通过。基线用的 fast 路径没有问题。

## 8. 未决风险

1. **搜索的 RNG 泄漏**。`hsbg/az/search.py`、`belief.py` 在 `game.copy()` 之后不重播种，
   搜索世界与真实对局共享同一条随机流：搜索里 Refresh 看到的商店就是真实对局随后会刷出的商店，战斗与 Discover 同理。
   推理期搜索（`train/infer_search.py`）已在 `f141946` 里改成每个 rollout 副本用 `Game.reseed` 重播种，
   并在 `DECISIONS.md` D-20261124-03 登记；`search.py` 那一套与 Rust 侧 `search.rs` 的副本还没有改。
   另有残余隐藏信息（对手奥秘、饰品、任务计数、共享卡池）没有被 determinization 覆写。
   在全部改完并加上「随机流独立」的测试之前，搜索不能用作教师，基于搜索的诊断也要打折看。
2. **SOTA 的统计基础**。协议 v2 下已重估：留出集 7,680 局 4.523 ± 0.023，三个 seed 面板两两之差不超过 0.048（§1.1）。
   但它是 8 个块里按 320 局面板挑出的最小值，`RL_FORMALIZATION.md` §9.4 估计真实水平在 4.56–4.69；
   池成员 block5 与它在旧协议下只差 0.035，远小于 320 局的标准误，两者是否可分没有检验过。
3. **强度差距**（2026-11-24 重新量过，D-20261124-11）。按 `docs/_history/BOARD_PROBLEMS.md` 的口径（10 月底的模型），
   t15 强度约为真实 10k+ 玩家的 3–4%。现行 SOTA 用人类强度表重新量：留出集面板上 t9 / t12 / t15 的比值是 0.48 / 0.16 / 0.03，
   t9–t15 几何平均 0.135；7 席人类阶梯的 L50 是 0.629。差距的直接来源见第 16 条。
4. **训练侧的 cap 只有文档依据**（§2）。
5. **两个数据版本并存**。引擎是 37.0.2.256589，模型的卡牌文本表来自 37.0.0（`data/p2/cards_37.json`），
   2832 张卡的条目不同。改动这张表等于换基线。
6. **训练入口的参数面**。342 个 argparse 参数里约 260 个属于默认关闭的退役线路。它们在基线里全是 0，
   但任何一次误开都会让块偏离配方。
7. **纯自博弈采集不可用**（32 个 actor OOM，16 个起来后没有第一个 iteration）。要走自对弈需要换采集路径。
8. **fork 基点的记录对不上**。`rust/FORK.md` 写上游 commit `1c2086a` 是 TavernGym 1.1.0，
   而本地那份同 commit 的快照里 `Cargo.toml` 是 1.0.0。没有上游 checkout 可以核对。
9. **人类数据的授权没有记录**。`data/real_library/obs/`（Firestone 脱敏副本）等数据的使用许可与再分发条款在仓库里查不到。
10. **37.0.2 的引擎数据无法在仓库内重新生成**（本机没有对应的 hsdata 快照）。
11. **「冻结对手」席位不是冻结的**（2026-11-24 发现，D-20261124-01）。`hsbg/az/train/process_pool.py:720-725` 把这两个席位
    建成 `PPOSelfPlayPolicy(om, eval_fn=evaluator, ...)`，`evaluator` 是包着 **learner 模型**的共享评估器；基线开着
    `--fast-act 1`，`decide()` 走 `ppo.py:4510` 的快路径直接调 `eval_fn.act`，不使用冻结权重 `om`。流水线每次重载权重，
    这两个席位也跟着换。实测：该策略的输出与 learner 模型最大差 8e-7，与传入的 checkpoint 最大差 3.8 nats。
    后果：(a) §4 的联赛记录里「换冻结对手」没有生效；(b) 没有任何测试覆盖冻结席的权重来源。
    评测面板不含网络席位，不受影响。
    **再更正（2026-11-24 晚些时候，第 4 期的度量审计发现，Lead 复核）**：这两个席位连「learner 镜像」也算不上。
    `collect_ppo_lockstep` 调冻结策略时是 `frozen_by_seat[q].decide(g, q)`（`parallel_collect.py` 的座位推进循环），
    不传 `game_id`，也从不 `reset()`；`PPOSelfPlayPolicy._finish` 的回合动作计数按 `(game_id, seat, turn)` 记，
    `game_id` 恒为 0，计数在 worker 里跨局、跨 iteration 累加，超过 `--max-actions-per-turn 40` 之后每个决策
    都被强制 EndTurn（`ppo.py` 的 `_finish`）。SOTA run 的 `history.jsonl`：`collect.frozen_decisions` 第 1 个 iteration
    是 18,357，之后每个 iteration 约 4,080（192 局，平均每局 21.2 个，即两个席位各每回合一次）。
    所以基线的训练对手实际是「5 席人类盘面 + 2 席不买东西的空壳」。它们不参与名次竞争（很早被淘汰），
    这一点在解读训练名次时要记住。
    **修正（权重来源）**：`process_pool.py` 的 `build_frozen_policies` 把两种来源显式分开，
    `CollectConfig.frozen_seats_use_checkpoint`（默认 0 = 保持 as-trained 行为；1 = 由传入的权重驱动，不随 learner 变），
    `tests/test_frozen_seats_weights.py` 钉住两种模式；训练入口的开关是 `--frozen-seats-use-checkpoint`。
    **还没有修的**：上面说的计数不按局隔离。两种模式下冻结席从第 2 个 iteration 起都只按 EndTurn；
    要让网络席位真的下场打，需要按局隔离计数（传 `game_id` 并清理计数表），这是另一项改动，尚未做。
    W1 与现行试跑都保持 as-trained 行为（`--frozen-seats-use-checkpoint 0`）。
12. **留出集对现行 SOTA 不是真正的留出**。协议 v2 的判定面板只用库里 `split=evaluation` 的 316 行（29 局），
    而现行 SOTA 与它之前的所有块都是用全库训练的，这些盘面它都当对手见过。这个偏差的方向对 SOTA 有利、对今后的候选不利，
    量级没有测过。`data/baseline_relative_world.json` 起只用 `train,calibration` 训练，对那些候选才是真留出。
13. **优化器的结构性问题**（D-20261124-07）。(a) 步批量远小于临界批量：现行试跑用「一个 iteration 768 局、只走一步」
    （约 768 局）来处理，20M 的 pilot 没有变差、留出集变好 0.21 名；(b) 价值与策略共用 trunk 而价值项梯度占 1.000，没有处理；
    (c) pipeline 的 lag 1 有恢复力：现行试跑关了流水线。
    大批量带来两个新现象（D-20261124-10）：critic 头跟不上 trunk 的移动，需要每个 iteration 重热；
    Adam 的步长由学习率决定，步数少了两个数量级之后学习率要放大，否则策略几乎不动。
    (d) **学习率仍然太小**（D-20261124-12）：lr 1.2e-5 下每步的步后 KL 只有 3e-5–9e-5，74M decisions 累计 0.028 nats；
    KL 与学习率的平方成正比。现行试跑把学习率提到 3e-5。
14. **跟随 learner 的目标不产生变强的压力**（W1 已证实，D-20261124-05 的结果）。目标取 learner 自己的中位数，是自指的：
    均衡点上对手永远处在自己的典型水平，名次信号只奖励在自己分布里偏上；W1 里 learner 中后期的强度掉了 13%–22%。
    现行试跑改成固定参考 × 倍率（D-20261124-10）。「打得好才升级」的棘轮（参考表只在 learner 对固定对手的名次好过阈值时
    才上调）**已实现并在跑**（D-20261124-11）：参考表在基准表与人类强度表之间按对数插值，`s` 只升不降，
    训练世界里的名次同时是判据和监控量。锚定跑步机（下限以下固定、以上跟随，D-20261124-09）在下限以上仍然是中性的，
    不建议用。
    **训练世界的名次对对手强度不敏感**（D-20261124-11 的探针）：对手参考表从基准表抬到人类中位数，learner 的平均名次只差 0.18；
    注入席位互相打、按与自身强度无关的节奏出局。所以这个名次当不了「learner 扛得住的最高强度」的门槛，
    棘轮只是停在 4.0 附近（`s` 0.15 停了三轮之后靠噪声升到 0.20）。现行试跑因此给 `s` 加了下限 0.30
    （最弱的注入席位在 t12 / t14 比 learner 高约 8% / 23%）。更灵敏的门槛（learner 强度 ÷ 最弱注入席位）还没有实现。
15. **现役 critic 头略有落后**（D-20261124-08 的副产物）：在冻结的 SOTA 主干上离线重拟合一个头，验证 CE 低 0.078 [−0.126, −0.034]。
    只是一个便宜的候选，没有在线检验。
16. **learner 整局停在酒馆 3 级**（D-20261124-11）。SOTA 与固定参考世界的两个权重（20M、58M）的等级中位数从 t8 到 t16 都是 3；
    人类中位强度从 t8 到 t14 每回合翻一倍，靠的是升本。固定参考世界还让升本次数从 2.30 降到 1.83、到过 4 级的局从 37% 降到 11%
    （留出集面板）：基准表在 t8 比人类高、在 t14 只有人类的 1/13.6，3 级战团从 t14 起就能压住对手。
    棘轮 stage 要回答的就是：把后期对手抬向人类之后，只有终局名次的 PPO 能不能学会升本。
    **答案的一半已经有了**：能。下限 0.30 加学习率 3e-5 之后，到过 4 级的局从 9% 升到 45%（D-20261124-11/12）。
    **另一半没有**：强度不变（t12 的中位数 780 左右）。战团上 4 本以上随从的占比 t12 是 23%（人类 64%），单个随从的
    平均强度 t12 是 179（人类 1,216）；一局直接买 7.9 个随从、18 个法术、刷新 22 次，靠发现拿随从
    （D-20261124-12 的探针）。瓶颈从「升不升本」挪到了「随从本身的质量」：纯 PPO + 终局名次在 30M decisions 里
    没有把「买更好的随从」学出来。
    what-if 探针（D-20261124-15）把这一条钉死了：同一个策略、战团 ×1.5，对人类中位的对手名次就从 6.11 到 4.60。
    所以差的只是随从本身的质量；终局名次对「买哪个随从」几乎没有信用，是学习信号的问题，不是策略表达能力的问题。
17. **注入被拒的比例不小，而且集中在固定的回合**（D-20261124-11 的已知限制）。回合一开始席位有待定的选择
    （t6、t9 是饰品 4 选 1，全 bot 对局里 98% / 93% 的存活席位如此）时注入被拒，所以这两天 100% 被拒；席位出局后也被拒
    （`not_alive`）。7 席阶梯 ℓ=2 的面板里全部尝试的 36% 被拒。对手带着上一回合的战团打 t6、t9 的战斗，
    所以阶梯在这两场系统性偏松。修法已实现、默认关（D-20261124-13）：`--human-board-resolve-pending 3`，
    注入被挡住时先让引擎 bot 替该席位走一个动作再注入；评测与训练入口都接了。现行参照阶梯与现行块都是不清的口径。

## 9. 本地文件

不入库、但基线依赖的文件：

| 文件 | 用途 | 备份 |
|---|---|---|
| `data/real_library/library_real_quasi_full.jsonl` | 训练用的人类盘面库 | `checkpoints/baseline_sota_block2/inputs/` |
| `data/real_library/library_real_degraded.jsonl` | 训练内评测的默认库 | 同上 |
| `runs/` 下 10 个权重（§3 与 §1.3） | SOTA、池成员、血统锚点 | SOTA 的两个在 `checkpoints/baseline_sota_block2/` |
| `runs/b15_search_eval/`、`runs/sota_eval/`、`runs/eval_panel/`、`runs/b15_sota_report/` | 评测证据 | 无 |
| `runs/eval_v2/`（`d0_520000/`、`d0_522560/`、`d0_525120/`、`d0_ladder/`） | 协议 v2 的 SOTA 面板与阶梯，判定时的配对参照 | 无（`panel.json` 与 `ladder.json` 的 sha256 记在 `data/baseline_sota.json` 的 `inputs` 里） |
| `runs/eval_v2/d0_human7/`、`runs/eval_v2/fw_w2_58m_human7/` | 7 席人类参照阶梯：SOTA 与棘轮 stage 的起点，主尺子的配对参照 | 无 |
| `runs/fw_stage_100m/snapshots/step_000361/` | 固定参考世界的终点（59.42M），棘轮 stage 的起点 | 无 |

`checkpoints/` 被 `.gitignore` 排除，备份只在本机。换机器时拷过去，再跑 `python scripts/baseline.py check`。
`_incoming/`（第三方外部资产，已评估为不接入）留在本机，不入库。

## 10. 仓库卫生（清理后）

- 入库文件 2844 → 765，入库体积 472.5 MB → 40.6 MB。`scripts/` 下不再有整仓镜像，只剩 110 个入口与工具脚本。
  （2026-11-24 是 774 个，多出来的是评测底座与引擎接口的脚本和测试。）
- `docs/` 顶层 42 份现行文档，126 份在 `_history/`。现行文档之间没有断链。
- `runs/` 7.6 GB：10 个权重（0.74 GB）加旧实验的日志；`data/` 1.2 GB；`artifacts/` 已清空。
- 已知遗留：`hsbg/live/` 的 3 个 import 断链文件；保留代码的 docstring 里约 20 处提到已删除的脚本；
  `.git` 里 443 MB 松散对象未 gc。
