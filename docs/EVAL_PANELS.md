# 评测面板

> 压缩版（2026-11-28）。带旧协议时期背景说明（`human_panel_eval.py` 的协议、c0_gate 等）的全文在
> [`_history/EVAL_PANELS_full_2026-11-28.md`](_history/EVAL_PANELS_full_2026-11-28.md)。
> **2026-11-24 起的口径（协议 v2）**。依据 `RL_FORMALIZATION.md` §9：旧协议 320 局面板的标准误是 0.12，
> 只能检出 0.44 以上的差异；训练和评测用同一份盘面库；策略采样随机数不按局重置，无法并行。

## 1. 面板一览

| 面板 | 命令 | 规模 | 对手 | 用途 |
|---|---|---|---|---|
| **修正口径的 7 席人类阶梯**（主尺子，§4） | `scripts/eval_ladder.py` + `scripts/human_gap.py` | level 0.125 / 0.25 / 0.5 / 1 / 2，各 2,560 局 | 7 席全部注入，目标强度 = level × 人类中位数，`--human-board-resolve-pending 3` | `L50`、逐回合强度比值、酒馆等级 |
| **留出集判定面板** | `scripts/eval_panel_sharded.py` | 默认 2,560 局，seed 520000 | 5 席人类盘面 full、p75、p0.9，cap1.15，ban 饰品，留出集，无搜索 | 候选与现任的同 seed 配对判定；回归核对 |
| 固定阶梯 | `scripts/eval_ladder.py` | level 0.5 / 1 / 2 / 4，各 2,560 局 | 目标强度 = level × 旧封顶表，双向缩放 | 回归核对 |
| 旧协议 320 局 / 库内趋势面板 | `scripts/eval_sota_panel.sh`、`scripts/eval_panel.sh` | 320 / 96 局，`legacy` 随机数 | 5 席人类盘面（后者不带 cap） | 只核对基线清单 / 只看趋势 |

**各种面板不可混用。**

## 2. 协议 v2 的要点

1. **每局重播种策略随机数**（`quality_monitor.py --policy-rng per_game`，默认）。单局结果只由它的 seed 决定，所以可以按 seed
   分片并行：64 分片约 3.7 分钟跑完 2,560 局。旧协议保留为 `--policy-rng legacy`，只用于核对基线清单。
2. **留出集**：`--human-board-split evaluation`，只用库里 `split=evaluation` 的 316 行（29 局）。
   注意：现行 SOTA 与它之前的块是用全库训练的，留出集对 SOTA 不是真正的留出（对候选不利）。
3. **判定规则**（预注册，D-20261124-02）：候选与现任同 seed 配对，每臂不少于 2,560 局；配对 Δrank 的 95% 单侧上界小于 0
   且点估计不高于 −0.10 才算通过；通过后再在两个未见过的 seed 面板上复核，回吐不超过 +0.10 才刷新。
4. **`L50`**：平均名次 4.5 对应的 level（按 log2 插值）。`eval_ladder.py --compare` 给逐 level 的配对 Δrank 与两条阶梯整体的
   配对 ΔL50（log2 单位，正值 = 变强；`ladder.json` 的 `compare_L50`）。
5. **标准对手参数是预设的，口径守卫在配对比较里**（D-20261124-06）。`eval_panel_sharded.py` 默认 `--preset holdout`：命令里
   没有 `--human-boards` 时补上标准对手参数；`--compare` 先比两个面板的口径（`panel_signature`），不同就写「不可比」且不给判定；
   口径相同但不是留出集判定面板的写「非判定口径」。**写「不可比」或「非判定口径」时数字不能当判定用。**
   起因：短命令漏了对手参数，评出来对手全是引擎 bot，与 SOTA 配对还给出「通过」。要完全自己给对手参数用 `--preset none`。

```bash
# 留出集判定面板（64 分片、4 张卡约 3.7 分钟）
python scripts/eval_panel_sharded.py --checkpoint runs/x/model.pt --games 2560 --seed-base 520000 \
  --shards 64 --devices cuda:0,cuda:1,cuda:2,cuda:3 \
  --out-dir runs/eval_v2/x_520000 --compare runs/eval_v2/d0_520000/panel.json

# 固定阶梯（4 个 level 各 2,560 局，约 15 分钟）
python scripts/eval_ladder.py --checkpoint runs/x/model.pt --games 2560 --seed-base 520000 \
  --shards 64 --devices cuda:0,cuda:1,cuda:2,cuda:3 --out-dir runs/eval_v2/x_ladder \
  --compare runs/eval_v2/d0_ladder/ladder.json
```

## 3. SOTA 在协议 v2 下的参照值（D0，2026-11-23）

留出集、旧封顶语义、每局重播种：

| seed_base | mean_rank ± SE | top4 | win | survive12 | tier≥4 |
|---|---:|---:|---:|---:|---:|
| 520000 | 4.505 ± 0.040 | 49.5% | 9.6% | 64.3% | 36.6% |
| 522560 | 4.511 ± 0.040 | 49.7% | 9.1% | 64.0% | 37.0% |
| 525120 | 4.554 ± 0.040 | 49.3% | 9.0% | 63.4% | 37.4% |
| 合并 7,680 局 | **4.523 ± 0.023** | | | | |

固定阶梯（seed 520000）：level 0.5 / 1 / 2 / 4 的 mean_rank 2.753 / 4.589 / 6.772 / 7.504，`L50 = 0.97` [0.94, 1.00]。
产物在 `runs/eval_v2/`（`d0_<seed_base>/`、`d0_ladder/`），哈希记在 `data/baseline_sota.json` 的 `inputs` 里。
旧协议：320 局 4.4875 / top4 46.875%（`runs/b15_search_eval/dynamic_block2_320.json`），是 8 个块里挑出的最小值。

## 4. 主尺子：修正口径的 7 席人类阶梯（D-20261124-11、-13）

目标是让强度逼近人类高手，所以**主尺子是这一条阶梯**；留出集面板与旧固定阶梯只作回归核对。

- **参考表**：`data/human_reference_p50.json`——人类玩家回合末战团 Σ(攻击 + 生命) 的中位数。
  t8 266、t9 546.5、t10 1,128.5、t12 4,458、t14 21,136；从 t8 到 t14 每回合翻一倍。
- **对手**：7 席**全部**注入，目标强度 = level × 人类表（`--reference-factor 1.0`）。留 2 席弱 bot 的 5 席版不要用
  （弱 bot 席把名次托在 6 以内）。
- **`--human-board-resolve-pending 3`**（修正口径，D-20261124-13）：回合一开始席位有待定的选择（t6、t9 的饰品 4 选 1）时
  注入会被拒，旧口径在这两场系统性偏松。开了之后先让引擎 bot 替该席位走一个动作再注入。
  **开了的与没开的面板不可比**；SOTA 的 L50 从 0.629 变成 **0.536 [0.527, 0.546]**（ℓ=1 的名次 5.34 → 6.15）。
  现行参照都在 `runs/eval_v2/*_rp3/` 里：SOTA `d0_human7_rp3/`、对照臂（学习率 3e-5 那一块的终点）`lr30_final_human7_rp3/`（0.542）。
- **`L50` 的含义**：learner 平均排第 4.5 时，对手是人类中位数的多少倍。

```bash
# 修正口径的 7 席人类阶梯（5 个 level 各 2,560 局，4 张卡约 22 分钟），与 SOTA 同 seed 配对
python scripts/eval_ladder.py --checkpoint runs/x/model.pt --games 2560 --seed-base 520000 \
  --shards 64 --devices cuda:0,cuda:1,cuda:2,cuda:3 \
  --reference-table data/human_reference_p50.json --reference-factor 1.0 \
  --levels 0.125,0.25,0.5,1,2 --human-board-seats 7 --human-board-resolve-pending 3 \
  --out-dir runs/eval_v2/x_human7_rp3 --compare runs/eval_v2/d0_human7_rp3/ladder.json

# 离人类还有多远：逐回合强度比值、回合差、存活 / 掉血、酒馆等级
python scripts/human_gap.py runs/eval_v2/d0_human7_rp3/level_1 runs/eval_v2/x_human7_rp3/level_1 --label SOTA --label X
```

`human_gap.py` 的读法：

| 量 | 含义 | 怎么读 |
|---|---|---|
| 强度比值 `ratio` | learner 回合末战团强度中位数 ÷ 人类中位数 | 主指标；表底给 t9–t15 的几何平均 |
| 回合差 `behind` | learner 在回合 t 的强度相当于人类曲线上的第几回合 | 正数 = 落后几个回合 |
| `alive` | 回合 t 开始时 learner 还活着的局的比例 | 晚回合的 `ours`、`ratio` 都是幸存者的数字 |
| `loss` | 相邻两回合开始时血量下降的比例（≈ 这场战斗输了） | 样本不够时只给局数 |
| `tier` | 回合 t 的酒馆等级中位数 | 整局停在 3 = 强度曲线在 t10 以后是平的 |

SOTA 的现状（L1 面板，旧口径）：强度比值 t9 / t10 / t12 / t15 = 0.48 / 0.39 / 0.17 / 0.03，几何平均 0.135；活过 t12 63%、t15 1%。

**这把尺子成不成立**（D-20261124-15，`scripts/board_mult_probe.py`）：把 learner 的战团设成自然强度的 k 倍，对人类中位强度的
7 席对手，名次是 ×1 6.11、×1.5 4.60、×2 3.90、×3 3.28、×4 3.00。名次 4.5 是打平：**战团强度比现在高约 55% 就能打平**。
逐回合的强度比值因此是主尺子里最直接的一项。

## 5. 评带规则的候选时要注意的

- 换位守卫是命令行参数（`--move-guard 1 --move-cap N`），不在清单的环境变量白名单里，`eval_ladder.py` 原样透传给分片评测。
  守卫在面板口径里（`panel_signature` 的 `move_guard`）：带守卫的候选对不带守卫的参照是「不可比」，参照要带同样的守卫重评。
- 分片评测会清掉继承的 `HSBRSIM_*` 再套清单的白名单：评带强制升本曲线的权重时要带 `--manifest <那份清单>`，
  只在 shell 里 export 没有用。这类清单现在只在提交 `0da86ec` 里。
- 试跑臂用过的「late 阶梯」（参照 `human_late_from10.json`，早期不筛人、t10 起是人类强度）量的是「活到晚期的 learner
  在人类强度的对手面前能撑多久」；在它上面的进步不等于在主尺子上的进步。
