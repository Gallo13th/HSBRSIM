# 评测面板

> **2026-11-24 起的口径（协议 v2）**。依据 `RL_FORMALIZATION.md` §9：旧协议 320 局面板的标准误是 0.12，
> 只能检出 0.44 以上的差异；训练和评测用同一份盘面库；策略采样随机数不按局重置，无法并行。

## 1. 四种面板

| 面板 | 命令 | 规模 | 对手 | 用途 |
|---|---|---|---|---|
| **留出集判定面板** | `scripts/eval_panel_sharded.py` | 默认 2,560 局，seed 520000，留出集 | 5 席人类盘面 full、p75、p0.9，cap1.15，ban 饰品，无搜索 | 候选与现任的同 seed 配对判定；2026-11-24 晚起只作回归核对 |
| **人类参照的 7 席阶梯**（§4） | `scripts/eval_ladder.py` + `scripts/human_gap.py` | level 0.125 / 0.25 / 0.5 / 1 / 2，各 2,560 局 | 7 席全部注入，目标强度 = level × 人类中位数 | **主尺子**：`L50`、逐回合强度比值、酒馆等级 |
| 固定阶梯 | `scripts/eval_ladder.py` | level 0.5 / 1 / 2 / 4，各 2,560 局 | 目标强度 = level × 参考表，双向缩放 | 回归核对（`L50`） |
| 库内趋势面板 | `scripts/eval_panel.sh` | 96 局，`legacy` 随机数 | 不带 cap | 只看趋势 |

协议 v2 的四个变化：

1. **每局重播种策略随机数**（`quality_monitor.py --policy-rng per_game`，默认）。单局结果只由它的 seed 决定，
   所以可以按 seed 分片并行：64 分片约 3.7 分钟跑完 2,560 局。旧协议保留为 `--policy-rng legacy`，
   `scripts/eval_sota_panel.sh` 仍然用它逐局复现 4.4875，只用于核对基线清单。
2. **留出集**：`--human-board-split evaluation`，只用库里 `split=evaluation` 的 316 行（29 局）。训练用其余的行。
3. **判定规则**（预注册）：候选与现任同 seed 配对，每臂不少于 2,560 局；配对 Δrank 的 95% 单侧上界小于 0
   且点估计不高于 −0.10 才算通过；通过后再在两个未见过的 seed 面板上复核，回吐不超过 +0.10 才刷新。
4. **固定阶梯**：参考表是 `data/b13_model_p90.json` × 1.15（即旧封顶的数值），对手战团按目标强度双向缩放。
   `L50` 是 mean_rank = 4.5 对应的 level（按 log2 插值）。
5. **阶梯的配对比较**：`eval_ladder.py --compare` 除了逐 level 的配对 Δrank，还给出两条阶梯整体的配对
   ΔL50（Δ = 候选 − 参照，log2 单位，正值 = 变强；各 level 用同一组 seed 和同一组重采样下标，
   写在 `ladder.json` 的 `compare_L50`）。座位乘数按座位在本轮抽取名单里的序号取，没被注入的座位
   不改变后面座位的乘数（2026-11-24 修正，`6171832`；只用一个乘数的阶梯不受影响）。
6. **标准对手参数是预设的，口径守卫在配对比较里**（2026-11-24 修正，D-20261124-06）。
   `eval_panel_sharded.py` 默认 `--preset holdout`：命令里没有 `--human-boards` 时补上标准对手参数
   （`library_real_quasi_full`、5 席、p0.9、full、p75、`--human-board-set-tier 1`、无搜索、`move-guard 0`），
   用了人类盘面而没说 split 时默认 `evaluation`。`--compare` 会先比两个面板的口径
   （`panel_signature`：人类盘面开关 / 席数 / p / 分位 / 保真度、split、封顶、目标强度、ban、搜索、policy_rng），
   不同就写「不可比」且不给通过 / 不通过；口径相同但不是留出集判定面板的，写「非判定口径」。
   起因：之前文档里的短命令漏了对手参数，评测出来对手全是引擎 bot（名次 1.52、top4 99.3%），
   与 D0 配对还给出「Δ = −2.99，通过」。要完全自己给对手参数用 `--preset none`。

```bash
# 留出集判定面板（64 分片、4 张卡约 3.7 分钟；标准对手参数与留出集由预设补上）
python scripts/eval_panel_sharded.py --checkpoint runs/x/model.pt --games 2560 --seed-base 520000 \
  --shards 64 --devices cuda:0,cuda:1,cuda:2,cuda:3 \
  --out-dir runs/eval_v2/x_520000 \
  --compare runs/eval_v2/d0_520000/panel.json
# 固定阶梯（4 个 level 各 2,560 局，约 15 分钟）
python scripts/eval_ladder.py --checkpoint runs/x/model.pt --games 2560 --seed-base 520000 \
  --shards 64 --devices cuda:0,cuda:1,cuda:2,cuda:3 --out-dir runs/eval_v2/x_ladder \
  --compare runs/eval_v2/d0_ladder/ladder.json
# 跑完先看 compare 输出里的「候选口径」一行和判定；写「不可比」或「非判定口径」时数字不能用
```

## 2. SOTA 在协议 v2 下的水平（D0，2026-11-23）

留出集、旧封顶语义、每局重播种，三个不相交的 seed 面板各 2,560 局：

| seed_base | mean_rank ± SE | top4 | win | survive12 | tier≥4 |
|---|---:|---:|---:|---:|---:|
| 520000 | 4.505 ± 0.040 | 49.5% | 9.6% | 64.3% | 36.6% |
| 522560 | 4.511 ± 0.040 | 49.7% | 9.1% | 64.0% | 37.0% |
| 525120 | 4.554 ± 0.040 | 49.3% | 9.0% | 63.4% | 37.4% |
| 合并 7,680 局 | **4.523 ± 0.023** | | | | |

三个面板两两之差最大 0.048。旧协议的 4.4875 是 8 个块里挑出的最小值，`RL_FORMALIZATION.md` §9.4 估计
真实水平在 4.56–4.69，实测比那个估计略好。

固定阶梯（seed 520000）：

| level | mean_rank ± SE | top4 | win | survive12 | tier≥4 |
|---|---:|---:|---:|---:|---:|
| 0.5 | 2.753 ± 0.035 | 82.8% | 34.4% | 92.0% | 44.7% |
| 1 | 4.589 ± 0.042 | 47.8% | 9.3% | 61.6% | 34.8% |
| 2 | 6.772 ± 0.029 | 10.0% | 0.2% | 14.0% | 16.0% |
| 4 | 7.504 ± 0.017 | 1.2% | 0.0% | 1.5% | 7.3% |

`L50 = 0.97`（bootstrap 95% 区间 0.94–1.00）。level 1 比旧封顶面板难 0.08，因为双向缩放会把早期偏弱的盘面放大。
产物在 `runs/eval_v2/`（`d0_<seed_base>/`、`d0_ladder/`）。

## 3. 旧口径（2026-11-19 至 11-23）

| 面板 | 命令 | 规模 | 对手 | 用途 |
|---|---|---|---|---|
| SOTA 判定面板 | `scripts/eval_sota_panel.sh`（`--policy-rng legacy`） | 320 局，seed 520000 | 5 席人类盘面 full、p75、p0.9，cap1.15，ban 饰品 | 只用于核对基线清单 |
| 库内标准面板 | `scripts/eval_panel.sh` | 96 局，`legacy` | 同上，但**不带 cap** | 只看趋势 |
| 训练内 dev 面板 | `train_entity_sync.py --eval-*` | 96 局 | `library_real_degraded`，8 席，分位 auto | 只看趋势 |

旧口径下 SOTA（block2）：320 局 rank 4.4875 / top4 46.875% / win 14.7% / survive12 53.4%。
同一个 B13 在带 cap 与不带 cap 的 96 局面板上是 5.302 对 5.688。

## 4. 人类参照的 7 席阶梯与「离人类还有多远」（2026-11-24 晚，D-20261124-11）

项目所有者只关心让强度逼近人类高手，所以从 2026-11-24 晚起**主尺子是这一条阶梯**；留出集面板与旧固定阶梯只作回归核对。

- **参考表**：`data/human_reference_p50.json`——10k+ MMR 玩家回合末战团 Σ(攻击 + 生命) 的中位数。
  t8 266、t9 546.5、t10 1,128.5、t12 4,458、t14 21,136、t15 26,516；从 t8 到 t14 每回合翻一倍。
- **对手**：7 席**全部**注入，目标强度 = level × 人类表（`--reference-factor 1.0`；默认的 1.15 是旧固定阶梯的口径）。
  留 2 席弱 bot 的 5 席版不要用：SOTA 在 ℓ=0.25 / 0.5 / 1 / 2 的名次是 2.87 / 3.59 / 4.54 / 6.13，L50 0.973——ℓ=1 就已经在
  「平均第 4.5」附近，弱 bot 席把名次托在 6 以内。7 席版是 2.58 / 3.19 / 4.08 / 5.34 / 7.03（ℓ=0.125–2），L50 0.629。
- **`L50` 的含义**：learner 平均排第 4.5 时，对手是人类中位数的多少倍。

```bash
# 7 席人类参照阶梯（5 个 level 各 2,560 局，4 张卡约 22 分钟），与 SOTA 的阶梯同 seed 配对
python scripts/eval_ladder.py --checkpoint runs/x/model.pt --games 2560 --seed-base 520000 \
  --shards 64 --devices cuda:0,cuda:1,cuda:2,cuda:3 \
  --reference-table data/human_reference_p50.json --reference-factor 1.0 \
  --levels 0.125,0.25,0.5,1,2 --human-board-seats 7 \
  --out-dir runs/eval_v2/x_human7 --compare runs/eval_v2/d0_human7/ladder.json
# 离人类还有多远：逐回合强度比值、回合差、存活率 / 掉血率、酒馆等级（对手 = 人类中位数的那一档最有代表性）
python scripts/human_gap.py runs/eval_v2/d0_human7/level_1 runs/eval_v2/x_human7/level_1 --label SOTA --label X
```

参照阶梯：SOTA `runs/eval_v2/d0_human7/`、固定参考世界的终点 `runs/eval_v2/fw_w2_58m_human7/`。

`human_gap.py` 的读法：

| 量 | 含义 | 怎么读 |
|---|---|---|
| 强度比值 `ratio` | learner 回合末战团强度中位数 ÷ 人类中位数 | 主指标；表底给 t9–t15 的几何平均 |
| 回合差 `behind` | learner 在回合 t 的强度相当于人类曲线上的第几回合 | 正数 = 落后几个回合 |
| `alive` | 回合 t 开始时 learner 还活着的局的比例 | 晚回合的 `ours`、`ratio` 都是幸存者的数字 |
| `loss` | 相邻两回合开始时血量下降的比例（≈ 这场战斗输了） | 样本不够时只给局数 `—(n)`，不给比率 |
| `tier` | 回合 t 的酒馆等级中位数 | 整局停在 3 = 强度曲线在 t10 以后是平的 |

掉血率的样本门槛是「相邻两回合都活着的局数 ≥ max(50, 5% × 局数)」。起因：ℓ=2 的面板里 SOTA 中位第 9 回合出局，
t13 / t14 只剩 73 / 9 局，曾把那几十局的 50% 读成「对手再强也只输一半」。

现状（SOTA）：L1 面板上强度比值 t9 / t10 / t12 / t15 = 0.48 / 0.39 / 0.17 / 0.03，几何平均 0.135；活过 t12 63%、t15 1%；
到过 4 级的局 38.4%，每局升本 2.33 次。

**这把尺子成不成立**（D-20261124-15，`scripts/board_mult_probe.py`）：把 learner 的战团在每个回合末设成自然强度的 k 倍，
对人类中位强度的 7 席对手（修正口径，每个点 1,280 局、同 seed 配对），名次是 ×1 6.11、×1.25 5.21、×1.5 4.60、
×1.75 4.14、×2 3.90、×2.5 3.55、×3 3.28、×4 3.00；对手是半强度时 ×1 是 4.32、×1.5 是 3.31、×3 是 2.47。
名次 4.5 是打平：**战团强度比现在高约 55%（k ≈ 1.55）就能打平**；回报集中在 ×1–×2 这一段（每翻倍换 2.2 名），
×2 到 ×4 再翻倍只换 0.9 名。比值不是精确关系：同样是「对手 : 自己 = 2 : 1」，半强度大厅里用自然战团是 4.32，
人类强度大厅里用两倍战团是 3.90。逐回合的强度比值因此是主尺子里最直接的一项。

已知限制：回合一开始席位有待定的选择时注入被拒（`pending_choice`），t6 与 t9 是 100%；席位出局后也被拒。
7 席 ℓ=2 的面板里全部尝试的 36% 被拒。对手带着上一回合的战团打 t6、t9 的战斗，阶梯在这两场系统性偏松。
**所有现行参照阶梯都是这个口径。** 修法已实现、默认关（D-20261124-13）：命令里加 `--human-board-resolve-pending 3`，
注入被待定选择挡住时先让引擎 bot 替该席位走一个动作再注入（全 bot 对局里 t6 从 0/140 到 140/140、t9 从 1/140 到 138/140）。
开了的面板与没开的面板不可比（口径里带这一项，`--compare` 会写「不可比」），要用 `*_rp3/` 目录里的参照。
**新口径明显更难**：SOTA 的 L50 0.629 → 0.536 [0.527, 0.546]，ℓ=1 的名次 5.34 → 6.15、ℓ=2 7.03 → 7.71。
新口径的参照：SOTA `runs/eval_v2/d0_human7_rp3/`、棘轮 stage 的终点 `runs/eval_v2/fr_75m_human7_rp3/`（L50 0.550 [0.541, 0.560]）。
从 D-20261124-13 起**主尺子用新口径**；上面 `d0_human7/` 那组参照只留给 D-20261124-11/12 的读法。

**人类节奏第一阶段的尺子：late 阶梯**（D-20261124-20）。带人类节奏曲线强制的策略在 L1 阶梯的 t8–t9 就被筛掉
（起点权重活到 t10 的局只有 24%），那把尺子量不到晚期的进步。late 阶梯的参照是 `data/human_late_from10.json`
（`scripts/build_pace_table.py`）：t9 及以前取第一阶段的对手表 `data/pace_stage1_base.json`、t10 起取人类中位数。

```bash
python scripts/eval_ladder.py --checkpoint runs/pace1_30m/model.pt --games 2560 --seed-base 520000 \
  --shards 64 --devices cuda:0,cuda:1,cuda:2,cuda:3 --manifest data/baseline_ratchet_pace1_lr30.json \
  --reference-table data/human_late_from10.json --reference-factor 1.0 \
  --levels 0.125,0.25,0.5,1,2 --human-board-seats 7 --human-board-resolve-pending 3 \
  --out-dir runs/eval_v2/pace1_final_latehuman_rp3 --compare runs/eval_v2/pace1_start_latehuman_rp3/ladder.json
```

**人类节奏第二阶段**（D-20261124-23）把训练世界的早期也换成人类中位数，late 表与 L1 表逐项重合，尺子回到修正口径的 7 席人类阶梯；候选带曲线强制与换位守卫：命令里多一组透传参数`--move-guard 1 --move-cap 3 --move-repeat-limit 2`（`eval_ladder.py` 原样透传给分片评测；面板记 `move_guard`，「行为改写」一行里写着「换位守卫 cap=3」）。两个长块（D-20261124-21 / -22）在 late 阶梯上的读数见 DECISIONS。

**不许换位的阶梯**（D-20261124-26）：透传 `--move-guard 1 --move-cap 0`（面板记 `move_cap=0`，「行为改写」一行里写「换位守卫 cap=0」）。
守卫在面板口径（`panel_signature` 的 `move_guard`）里：带守卫的候选对不带守卫的参照是「不可比」，所以这一臂的参照都要带守卫重评一遍——
起点 `runs/eval_v2/pace1_start_latehuman_rp3_mg0/` 与 `pace1_start_human7_rp3_mg0/`，D-20261124-24 的 30M 与块末
（`pace1e0_30m_latehuman_rp3_mg0/`、`pace1e0_final_latehuman_rp3_mg0/`），D-20261124-22 的 30M（`pace1e4_30m_latehuman_rp3_mg0/`）。
「不可比」的时候两边的平均名次仍然可以读（同一个 seed-base），但不作判定（D-20261124-24 的换位 what-if 就是这么读的）。

late 阶梯量的是「活到晚期的 learner 在人类强度的对手面前能撑多久、强度差多少」；在它上面的进步不等于在 L1 阶梯上的进步
（早期的买法没有被这个世界逼出来），修正口径的 L1 阶梯仍然要跑，作回归核对。参照是这一臂自己的起点
`runs/eval_v2/pace1_start_latehuman_rp3/`。late 表与 L1 表从 t10 起逐项相同，所以两把尺子的 `level_1/` 都可以用
`human_gap.py` 读 t10–t14 的强度比值。

---

以下是与旧协议同时期的说明，保留作背景：`human_panel_eval.py`（512 局、board-only 库）的协议。

> 一句话：**bot 面板已饱和，不能再当主指标**；新的主指标是「人类战团对手面板」
> （`scripts/human_panel_eval.py`），对手 = 真实 10k+ MMR 玩家在对应 turn 的战团分位。
> bot 面板继续保留，用于和历史 checkpoint 可比；human 面板用于暴露真实强度缺陷。

相关实现：`scripts/human_panel_eval.py`、`hsbg/az/train/evaluate.py`（注入驱动）、
`hsbg/az/train/human_board_pool.py`（分位池）、`scripts/async_eval.py`（训练侧双面板排队）、
`scripts/plot_quality_curves.py`（曲线）、`tests/test_human_panel_eval.py`。
人类战团数据本身的细节见 `docs/HUMAN_BOARD_OPPONENT.md`。

## 1. 为什么 bot 面板饱和

C0 gate（`scripts/c0_gate.py`）的口径是 **512 局 = 8 seat × 64 局，learner 轮换 seat 0..7，
7 个对手全部是引擎内置 bot**。该口径在早期有效，但现在已经失效：

- **分数被压缩**：历史最好 checkpoint 在 bot 面板上 mean rank 1.768、top4 97.1%、
  win 48.8%（`docs/_history/STAGE6_REPORT.md`），64 局实测 mean rank 1.69 / top4 100%；
  再提升 1% 都要多打几百万 decisions，指标却几乎不动；
- **bot 的强度天花板太低**：从 t9 起 bot 的战团强度基本锁死在 **tier 4** 左右的水平，
  真实 10k+ 玩家 t9+ 的战团强度是它的 **3–13 倍**（见 `docs/STRENGTH_CALIBRATION.md`、
  `docs/HUMAN_BOARD_OPPONENT.md`）；
- **饱和掩盖缺陷**：模型只要「比 bot 强」就能在 bot 面板接近满分，无法回答
  「离真实 10k+ 玩家还差多少」，也无法指导 t9+ 的课程/强度训练。

所以 bot 面板从「主指标」降级为「**回归基线**」：新 checkpoint 不应比历史差，但**不应**
再用它判断是否变强。主指标换成 human 面板。

## 2. human 面板口径

### 2.1 对手强度 = 真实 10k+ 战团分位

- 数据：`data/real_library/library_real_degraded.jsonl`（4,284 行真实 10k+ 观测帧）；
- 每条观测按 `turn` 分桶，桶内按 `strength = Σ(atk+hp)` 取**最近秩分位**；
- `--quantile`：
  - `p50` / `p75` / `p90`：固定分位；
  - `auto`（默认）：按回合走难度曲线 **t≤8 → p50，9–12 → p75，t≥13 → p90**
    （理由：早期快照库并不弱，t10 之后真实值远高于 p50）；
- 每个对手座位每回合独立抽一条（同强度多条随机抽，避免总取上限）。

### 2.2 与 c0_gate 相同的协议

| 项 | bot 面板 | human 面板 |
|---|---|---|
| 局数 / seat | 512 = 8 × 64 | 512 = 8 × 64（smoke 可 64） |
| learner | seat 0..7 轮换 | seat 0..7 轮换 |
| seed | `--seed-base`（默认 100000 / 训练 420000） | 同左，参数化 |
| 封存面板 | 至少 2 个不重叠 seed 面板 | 同左 |
| 配对 | 同 seed/seat 再跑 bot 基线，Δ=rank_model−rank_bot | 同左（`--baseline-bot 1`，训练默认 0） |
| 主统计 | Δ 的 95% bootstrap CI | 同左（有 bot 基线时） |
| 硬约束 | 0 illegal / 0 truncated / 0 truncated_combats | 同左 |

human 面板的 `passed` 语义：

- 有 bot 基线（`--baseline-bot 1`）：沿用 `hsbg.eval.c0.evaluate_gate`，即
  「95% CI 上界 < 0（在该人类战团强度下仍显著优于 bot）」且硬约束全 0；
- 无 bot 基线（训练默认 `--baseline-bot 0`）：只表示**协议干净**（0 illegal/0 truncation），
  这也是训练里用它做监控的语义；
- 无论哪种，human 面板都是**测量工具**，不是晋级 gate；不要拿 bot 面板的 3.0 目标套用。

### 2.3 注入时机与 board-only 近似边界

**时机**：每回合开始、**任何座位行动前**，给除 learner 外的全部存活座位各注入一条
该 turn 的人类战团。注入不是「替换 bot 策略」，而是「把对手战团换成人类该回合的强度模板」；
被注入的座位**本回合照常行动**（买牌/上怪/技能都保留），所以只会比模板更强，不会更弱。

实现上按 `(seed, game, turn, seat)` 独立派生注入 RNG（`hsbg/az/train/evaluate.py`
的 `_mix_seed`），因此同一 seed 的 model 与 bot 基线面对**同一批战团**；某个座位是否死亡、
注入成功与否都不会改变其它座位的抽样 —— 配对差分才可靠。

**近似边界（必须如实标注）**：人类数据只有 `board`（recruit 末、combat 前），没有：

- hand / shop / 金币 / 酒馆等级（tier 按 turn 派生，`t≤10` 用常规升级节奏，上限 6）；
- 共享池差量（注入随从 `pool_copies=0`，旧 board 的持有量归还池，注入前后 `pool_balance` 守恒）；
- 隐藏计数（英雄技能次数、任务/饰品进度、pending choice、侦察/配对状态）。

因此它是 **`source=human_board_approx` 的 board-only 近似**，只能读作「该回合强度分位的
战团模板」，不能声称是忠实对手状态。已知窗口限制：

- 引擎 `turn=0` 是开局准备帧（人类数据从 turn=1 起），面板**从 turn=1 开始注入**；
- 饰品选择回合（如 t6/t9）开局时座位带着 `pending choice`，引擎会拒绝注入
  （`pending_choice`），该回合沿用上一回合注入的战团继续成长 —— 计数如实写进
  `injection.rejected_by_reason`；
- 没有镜像快照参与，`skipped_by_mirror` 恒为 0。

### 2.4 注入计数（证明真的生效）

结果里 `injection` / 每 seat 的 `human_board` 字段：

| 字段 | 含义 |
|---|---|
| `human_board_attempt` | 尝试注入的座位·回合数 |
| `human_board_applied` | 引擎成功替换 board 的次数 |
| `human_board_rejected` | 引擎拒绝次数（`not_recruit` / `already_ended` / `pending_choice` / `not_alive`） |
| `human_board_missing` | 该回合池里没有可用战团 |
| `human_board_errors` | Python 侧异常（应为 0） |
| `human_board_pool_unbalanced` | 注入后共享池不守恒（应为 0） |
| `human_board_nearest_bucket` | 该 turn 无数据、退化到最近回合的次数 |
| `human_board_tier_set` | 同时写入派生 tier 的次数 |
| `human_board_rejected_by_reason` | 拒绝原因分类计数 |
| `human_board_source` | 固定 `human_board_approx` |

## 3. 如何对比历史

- **bot 面板仍可比**：协议没变（512 局 / 8 seat / 同 seed），历史数字可直接对；
  但请把它当「回归检查」，不要再当主指标。
- **human 面板是新主指标**：2026-10 之前的历史 run 没有 human 面板数据，不能反推；
  从本版本起 `--eval-panel both`（默认）会同时记录。
- **human 面板内部只在同分位下可比**：`p50 / p75 / p90 / auto` 的难度完全不同，
  不要把 p50 的 4.0 和 p90 的 6.5 放在同一张表里比；跨 checkpoint 对比请固定
  `--eval-human-quantile` 与数据版本（`data/real_library/*.jsonl`）。
- **不要跨面板比较绝对值**：bot 面板 1.7 与 human 面板 6.8 不是同一把尺子；
  有意义的对比是「同一面板内的趋势」和「human 面板相对 bot 基线的 Δ」。

用 64 局 champion（`runs/champion_c0_1746.pt`，seed_base=100000）实测：

| 面板 | mean rank | top4 | win | 注入 applied/attempt |
|---|---|---|---|---|
| bot 面板（c0_gate，64 局） | **1.69** | 100% | 45.3% | — |
| human `auto`（64 局） | **6.81** | 4.7% | 0% | 9,049 / 11,272 |
| human `p90`（64 局） | **7.64** | 0% | 0% | 9,899 / 12,141 |

同一模型从 bot 面板的「接近满分」掉到 human 面板的「后 1–2 名」，正好量化了
bot 面板掩盖的真实强度缺口（t9+ 只到真实 10k+ 的 3–13%）。

## 4. 用法

### 4.1 单模型评测

```bash
# 正式 512 局 × 2 封存面板（auto 难度曲线）
python scripts/human_panel_eval.py --checkpoint runs/champion_c0_1746.pt \
    --games 512 --device cuda:7 --quantile auto \
    --out runs/eval/human_panel_champion.json

# 开发 smoke：64 局、单面板、同时跑 bot 基线做配对 CI
python scripts/human_panel_eval.py --checkpoint runs/champion_c0_1746.pt \
    --games 64 --smoke --device cuda:7 --quantile p90 --baseline-bot 1 \
    --out runs/eval/human_p90_smoke.json
```

### 4.2 训练脚本集成

```bash
python scripts/train_entity_sync.py ... \
    --eval-every-decisions 1000000 \
    --eval-panel both                    # bot + human（默认）
    --eval-human-quantile auto           # p50|p75|p90|auto（默认 auto）
    --eval-async 1 --eval-device cuda:7
```

- `--eval-async 1` 时**每个 panel 各起一个子进程**，但**并发上限仍为 1**：bot 跑完才跑
  human（顺序固定 bot → human）；到点但队列/子进程还在跑 -> 记一条 `eval_skipped`；
- `--eval-human-baseline-bot 1` 可让 human 面板同 seed 再跑 bot 基线（配对 CI），
  默认 0 省一半 wall；TRIGGER 库 / `--eval-stop-mean-rank` 仍只看 bot 面板；
- 结果都写进同一个 `runs/<run>/eval/history.json`，用 `panel` 字段区分：
  - bot 记录：`mean_rank / bot_mean_rank / top4 / win / mean_diff / ci_low / ci_high`；
  - human 记录：`human_mean_rank / human_top4 / human_win / human_bot_mean_rank /
    human_mean_diff / human_ci_low / human_ci_high / quantile / injection`，
    且 `mean_rank = null`（避免绘图脚本误当 bot 面板）；
- `history.jsonl` 每个 iteration 记录的 `eval` 段（从评测返回后的下一个 iteration 开始，
  最多滞后一次评测）同时保留：
  `mean_rank`（bot 面板）+ `human_mean_rank`（human 面板）+ `top4/win/human_top4/human_win`；
  训练结束的 `summary.json` 里 `evals` 是完整逐面板记录。

### 4.3 曲线

```bash
python scripts/plot_quality_curves.py --run runs/az_entity_s3 \
    --out quality_curves.png        # -> runs/plots/quality_curves.png
```

一张图三联：

1. mean rank：bot 面板（蓝实线）vs human 面板（红虚线）；
2. top4 / win：两个面板各自两条线；
3. 训练吞吐：`history.jsonl` 每 iteration 的 `collect_s` / `ppo_s`（对数轴），
   横轴=累计 decisions。

## 5. 结果字段（`scripts/human_panel_eval.py` 输出）

顶层：`protocol`（`human_panel_v1` / `human_panel_smoke`）、`panel="human_board"`、
`quantile`、`passed`、`smoke_result`、`checkpoint`、`checkpoint_sha256`、`engine`、
`config`、`panels`、`human_board_pool_stats`、`generated_at`。

`panels[i]`（与 c0_gate 相同的 panels 结构，另加 human 字段）：

| 字段 | 含义 |
|---|---|
| `passed` / `n` | 判定 / 有效配对局数 |
| `model_mean_rank` | learner 平均名次（主指标） |
| `bot_mean_rank` | 同 seed/seat bot 基线平均名次（无基线为 `null`） |
| `model_top4` / `model_win` | 前四率 / 冠军率 |
| `model_decisions` / `model_decisions_per_game` | learner 总决策数 / 每局决策数 |
| `mean_diff` / `ci_low` / `ci_high` | 配对 Δ 与 95% bootstrap CI |
| `illegal` / `truncated` / `truncated_combats` | 协议硬约束计数 |
| `reasons` | 未通过原因 |
| `panel` / `quantile` / `opponent` | `human_board` / 分位 / `human_board_approx` |
| `human_board_pool_stats` | 池摘要（rows/kept/filtered/每 turn 的 p50/p75/p90/max） |
| `injection` | §2.4 的注入计数 |
| `details.per_seat.seat_k` | 每 seat 的 `model` / `bot` 指标、`decisions_per_game`、注入计数 |

## 6. 已知限制与后续

- board-only 近似：没有 hand/shop/资源/池差量，t6/t9 饰品回合注入会被 pending 拒绝；
- tier 是派生值（t≤10 常规节奏，上限 6），不是真实玩家 tier；
- 对手每回合被「重置」为分位模板，无法反映真人同一局的资源滚动；
- 下一个增强方向：把 human hand/shop 也入库（当前数据没有），或把注入改成
  「只覆盖更强战团」的保守模式，减少低分位回退。

在增强之前，human 面板的数字应理解为**相对强度**（同分位、同数据版本的趋势），
而不是对真实 10k+ 玩家胜率的无偏估计。
