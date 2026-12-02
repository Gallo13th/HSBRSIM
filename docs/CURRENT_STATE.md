# CURRENT_STATE — 2026-11-28（项目暂停）

> **2026-12-02 更新**：项目所有者已批准「37.2.0.258741 全量引擎补全」（计划/进度见
> [`UPGRADE_37_2_0.md`](UPGRADE_37_2_0.md)）。引擎数据与 Python 基线已切到 37.2（layout v2
> 3317+124、4293 卡），**本文的 37.0.2/37.0.0 数字与门禁状态是 2026-11-28 的暂停快照**；
> 升级收尾前的现状以代码、`docs/DATA.md` 与 `docs/UPGRADE_37_2_0.md` 为准。

> 压缩版：只留仍然成立的事实。带过程与中间读数的全文在 [`_history/CURRENT_STATE_full_2026-11-28.md`](_history/CURRENT_STATE_full_2026-11-28.md)。
> 决定与结论见 [DECISIONS.md](DECISIONS.md)（同样有精简版与全文）。

## 0. 一句话

- **引擎**：`rust/` 的 `hsbg_engine`（AutoTavern TavernGym fork），数据 **37.0.2.256589**（3983 卡）。
  动作 0..244 与 AutoTavern 逐位一致；245..273 只在 Python 侧声明，引擎未实现。观测 3227 floats + 124 cards。
  `Game.reseed(seed)` 与 `Game.observe_privileged(seat)`（特权观测 4,440 floats + 231 cards，只给 critic 用）都不改变任何现有对局。
- **训练方法**：纯 PPO，单 learner。对手是 2 席网络席位加 5 席人类盘面注入（full、p75、p0.9、cap1.15），奖励只有终局名次；
  `--sims 0`；没有塑形、强制升本、买卡或阵容偏置、BC、DPO、KL anchor、搜索。
- **SOTA 没有变**：`runs/b15_16m_dynamic_frozen_block2/model.pt`（2026-11-22）。留出集 4.523 ± 0.023；
  **主尺子（修正口径的 7 席人类阶梯）上 L50 0.536**——人类强度的一半左右。
- **项目在 2026-11-28 14:45 暂停**：停掉了所有训练与评测进程，删除了 20 份试跑臂的派生清单与试跑块的权重（§6）。
  暂停时最好的研究线是 D-20261124-26（把 trunk 让给策略）：它在自己的尺子上还在涨，但没有超过 SOTA，主尺子上的读数没算完。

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

固定阶梯（对手目标强度 = level × 旧封顶表）：level 0.5 / 1 / 2 / 4 的 rank 是 2.753 / 4.589 / 6.772 / 7.504，`L50 = 0.97` [0.94, 1.00]。
**主尺子**（修正口径的 7 席人类阶梯，`runs/eval_v2/d0_human7_rp3/`）：**L50 0.536**；对照臂（学习率 3e-5 那一块的终点，
`runs/eval_v2/lr30_final_human7_rp3/`）0.542。不加 `--human-board-resolve-pending 3` 的旧口径是 0.629，偏松，不再用。
产物都在 `runs/eval_v2/`，哈希记在 `data/baseline_sota.json` 的 `inputs` 里。
旧协议的 320 局面板（4.4875 / 46.875%）仍然逐局复现，只用于核对基线清单。

### 1.2 各种面板不可混用

| 面板 | 命令 | 对手 | 用途 |
|---|---|---|---|
| **修正口径的 7 席人类阶梯**（主尺子） | `scripts/eval_ladder.py` + `scripts/human_gap.py`，带 `--human-board-resolve-pending 3` | 7 席全部注入，目标强度 = level × 人类中位数（`data/human_reference_p50.json`） | L50、逐回合强度比值、酒馆等级 |
| **留出集判定面板** | `scripts/eval_panel_sharded.py` | 5 席人类盘面 full p75 p0.9，cap1.15，ban 饰品，留出集 | 候选与现任的同 seed 配对判定；回归核对 |
| 固定阶梯 | `scripts/eval_ladder.py` | level × 旧封顶表 | 回归核对 |
| 库内趋势面板 / 训练内 dev 面板 | `scripts/eval_panel.sh`、`train_entity_sync.py --eval-*` | 96 局 | 只看趋势 |

判定规则（预注册，D-20261124-02）：候选与现任同 seed 配对，每臂不少于 2,560 局；配对 Δrank 的 95% 单侧上界小于 0
且点估计不高于 −0.10 才算通过；通过后在两个未见过的 seed 面板上复核，回吐不超过 +0.10 才刷新。
细节见 [EVAL_PANELS.md](EVAL_PANELS.md)。

### 1.3 冻结对手池（`data/sota_pool.json`）

| 成员 | checkpoint | 320 局 rank / top4 |
|---|---|---|
| block2（SOTA） | `runs/b15_16m_dynamic_frozen_block2/model.pt` | 4.4875 / 46.9% |
| 20M | `runs/b15_16m_frozen_league_110_anchor0/eval/ckpt_020020446.pt` | 4.666 / 45.6% |
| 50M | `runs/b15_16m_frozen_league_110_anchor0/eval/ckpt_050014872.pt` | 4.716 / 45.9% |
| old80M | `runs/b15_16m_frozen_league_300m_v3/eval/ckpt_080009795.pt` | 4.803 / 40.6% |
| old110M | `runs/b15_16m_frozen_league_300m_v3/eval/ckpt_110023474.pt` | 4.788 / 38.4% |
| block5 | `runs/b15_16m_dynamic_frozen_block5/model.pt` | 4.522 / 48.1% |

## 2. 基线配方

完整内容在 `data/baseline_sota.json`（仓库里唯一的清单）。命令逐字取自 SOTA run 的 `BLOCK_INFO.txt`（342 项参数）。

| 项 | 取值 |
|---|---|
| 采集 | lockstep，192 局/iteration（约 3.8 万个 learner 决策），16 个 actor 进程，`--sims 0` |
| 更新 | 每个 iteration 17–19 次 Adam 步，每次 2,048 个决策；lr 3e-6（`lr_min_ratio` 0.5），clip 0.2，λ 0.995，γ 1.0，entropy 0.001 |
| 对手 | `--frozen-seats 2`（实际是空壳，见 §8 第 8 条）；`--human-board-seats 5`、p0.9、`full`、`p75`、fast inject |
| 关闭 | `move_guard 0`、`anchor_beta 0`、`forced_upgrade 0`、`comp_buy_bias 0`、`comp_plan_w 0`、`bc_coef 0`、`dpo_coef 0`、`pi_coef 0` |
| 环境变量 | `HSBRSIM_BAN_TRINKETS=BG36_MagicItem_414`；`HSBRSIM_HUMAN_BOARD_CAP_JSON=data/b13_model_p90.json`；`HSBRSIM_HUMAN_BOARD_CAP_FACTOR=1.15` |

一块只允许改：输出目录、seed、decisions 上限、时长、起点权重、trainer 状态、冻结对手、GPU 布局。
`python scripts/baseline.py check` 校验权重与输入的 sha256，并确认渲染出的命令与清单只差这些参数。

### 2.1 训练一块

```bash
bash scripts/train_baseline.sh --check
OUT=runs/b15_block11 SEED=100011 bash scripts/train_baseline.sh --dry-run
OUT=runs/b15_block11 SEED=100011 bash scripts/train_baseline.sh          # 10M decisions，fresh optimizer

# 判定：留出集、同 seed 配对、每臂 2,560 局
python scripts/eval_panel_sharded.py --checkpoint runs/b15_block11/model.pt \
  --games 2560 --seed-base 520000 --shards 64 --devices cuda:0,cuda:1,cuda:2,cuda:3 \
  --human-board-split evaluation --out-dir runs/eval_v2/b15_block11_520000 \
  --compare runs/eval_v2/d0_520000/panel.json

# 主尺子：修正口径的 7 席人类阶梯
python scripts/eval_ladder.py --checkpoint runs/b15_block11/model.pt --games 2560 --seed-base 520000 \
  --shards 64 --devices cuda:0,cuda:1,cuda:2,cuda:3 \
  --reference-table data/human_reference_p50.json --reference-factor 1.0 \
  --levels 0.125,0.25,0.5,1,2 --human-board-seats 7 --human-board-resolve-pending 3 \
  --out-dir runs/eval_v2/b15_block11_human7_rp3 --compare runs/eval_v2/d0_human7_rp3/ladder.json
python scripts/human_gap.py runs/eval_v2/d0_human7_rp3/level_1 runs/eval_v2/b15_block11_human7_rp3/level_1 --label SOTA --label X
```

刷新后要同时更新 `data/baseline_sota.json`、`data/sota_pool.json`，并在 `DECISIONS.md` 登记。操作细节见 [TRAINING.md](TRAINING.md)。

### 2.2 已验证

- 冒烟（2026-11-23）：`OUT=runs/_smoke_baseline SEED=99993 STOP_DECISIONS=1000000`，rc=0，1,014,726 decisions，
  `illegal_actions=0`、`truncated_games=0`；收尾的 96 局面板 rank 4.49 / top4 50%。
- 引擎加了 `reseed` / `observe_privileged`、收窄 `A_CANCEL` 之后（`f141946`），旧协议的 320 局逐局相同（320/320）。

## 3. 血统

```text
runs/az_stage300m_b13_base.pt                      （来源无记录）
  → runs/az_stage300m_b13          eval/ckpt_080005726.pt    B13 的 80M 点
  → runs/b15_16m_cap_ppo_100m      eval/ckpt_020043328.pt    干净 PPO 100M 的 20M 峰值
  → runs/b15_16m_frozen_league_300m_v3   80M / 110M          冻结联赛（旧池成员）
  → runs/b15_16m_frozen_league_110_anchor0   20M / 50M       取消 KL anchor
  → runs/b15_16m_dynamic_frozen_block2   SOTA
```

每一步的 sha256 都记在 `data/baseline_sota.json` 的 `files` 里。SOTA 依赖的 10 个权重文件都在 `runs/` 下；
另有研究线的接续点 `runs/pace1vtg_60m/{model.pt,trainer.pt}`（§6）。其它旧实验的目录里可能还有零星的权重，基线不依赖它们。

## 4. 动态冻结联赛的实际情况

2026-11-21 至 11-22：每块 10M decisions，从 SOTA 以 fresh optimizer 起训，块末跑 320 局决定是否刷新。

| 块 | 320 局 rank / top4 | 配方 | 判定 |
|---|---|---|---|
| block1 | 5.119 / 34.1% | 同 SOTA | 失败 |
| **block2** | **4.4875 / 46.9%** | — | **SOTA** |
| block3 | 4.766 / 42.2% | 同 SOTA | 失败 |
| block4_v2 | 4.675 / 43.75% | 不同 | 失败 |
| block5 | 4.522 / 48.1% | 不同 | 入池 |
| block6–block8 | 4.556–4.7875 | 不同 | 失败 |

「不同」指 `faae6f7` 之后的 launcher 把 `--move-guard 1`、`--human-board-sample auto`、`--anchor-beta 0.1` 写死，
与 SOTA 相反（D-20261123-02）；而且「换冻结对手」这一步从没有真的生效（§8 第 8 条）。联赛有没有收益，没有干净的证据。

## 5. 已退役与暂停中的线路

结论都登记在 [DECISIONS.md](DECISIONS.md)；细节在 `docs/_history/` 下各线路的设计文档。代码大多还在（主脚本顶层 import），
基线里全部关闭。

| 线路 | 结论 |
|---|---|
| 势函数奖励塑形、tier-target 奖励、Σ(攻+血) 的强度信用（四种记法） | 通路有效、无可测收益，或把行为改坏（D-20261030-01、-03，D-20261124-15 到 -18） |
| BC 预训练、全模型 BC / 蒸馏 | 强度或名次崩溃；BC 辅助正则中性 |
| upgrade DPO、流派软偏置、move guard | s 系列曾采纳；SOTA 配方里全为 0（D-20261123-04） |
| 镜像快照、镜像对手库、轨迹库 | 终审不通过，未启用 |
| 强制升本规则、买卡规则、阵容脚本席、`comp_plan_bias` | 升本问题解决但其余中性或无效（B08–B14） |
| 冻结克隆对手（B04）、长强局 advantage 加权（B06）、阵容课程（B15） | 更差 / 目标指标变差 / 评审无一放行 |
| 搜索蒸馏、搜索标签训练、ExIt、小专家课程 | 未迁移；搜索教师因 RNG 泄漏不可用 |
| 复利 / 经济 / 战斗沙盒、Firestone 系、90M 外部模型、GRPO pilot | 完全不迁移 / 无提升 / 无稳定信号 |
| 相对对手世界（跑步机）、人类形状的世界、特权 critic、跟随 learner 的棘轮 | 11-24 之后试过，不采纳（DECISIONS §2.3、§4） |

暂停中：B15 回放课程（模块与测试保留，capture 数据已删）；GRPO pilot；实时代打（`hsbg/live/`，与训练栈没有代码连接，
其中 3 个文件 import 会失败）。

反复出现的工程问题比算法问题更值得防：以为开了其实没开、评测与训练的环境变量不同源、评到错误的权重、
续训时 `--lr` 被静默忽略。launcher 把环境变量写进 `BLOCK_INFO.txt`、`baseline.py check` 校验哈希、`--resume-lr`，
都是为了堵这类问题。

## 6. 本地文件与 2026-11-28 的清理

不入库、但基线依赖的文件：

| 文件 | 用途 | 备份 |
|---|---|---|
| `data/real_library/library_real_quasi_full.jsonl`、`library_real_degraded.jsonl` | 训练用的人类盘面库 | `checkpoints/baseline_sota_block2/inputs/` |
| `runs/` 下 10 个权重（§3 与 §1.3） | SOTA、池成员、血统锚点 | SOTA 的两个在 `checkpoints/baseline_sota_block2/` |
| `runs/b15_search_eval/`、`runs/sota_eval/`、`runs/eval_panel/` | 评测证据 | 无 |
| `runs/eval_v2/` | 所有评测面板与阶梯（约 29 GB）；`d0_*` 四个目录的哈希记在 SOTA 清单里 | 无 |
| `runs/pace1vtg_60m/{model.pt,trainer.pt}` | D-20261124-26 跑满 60M 的权重与 trainer 状态（研究线的接续点，0.25 GB） | **无** |

`checkpoints/` 被 `.gitignore` 排除，备份只在本机。换机器时拷过去，再跑 `python scripts/baseline.py check`。

**2026-11-28 的清理**（项目所有者决定；都还能从提交 `0da86ec` 取回）：

- 删了 `data/` 下 20 份试跑臂的派生清单、`scripts/build_relative_manifest.py`（派生清单的生成器）、只服务这些臂的四张对手表
  （`pace_stage1_base`、`pace_stage2_base`、`human_late_from10`、`human_shape_base_l60`）与它们的生成脚本、对应的测试；
  下限表的实例 `relative_world_floor_cap115` 也删了（`scripts/build_strength_floor.py` 能重新生成）。
  留下 `scripts/build_strength_floor.py`、`scripts/build_strength_init.py`、`scripts/build_human_reference.py`（有单元测试的工具）。
- 删了 18 个试跑块的权重（`snapshots/`、`model.pt`、`trainer.pt`、`_weights/`、`_pool_weights.pt`、`eval/*.pt`）与全部
  `_smoke_*`、`_probe_*`、`_priv_log*`、`_d1_audit` 目录，共约 81 GB（`runs/` 118 GB → 37 GB）；日志、`history.jsonl`、
  `BLOCK_INFO.txt` 保留。
- D-20261124-26 的 60M 权重与 trainer 状态留了一份（上表最后一行）；续跑（D-20261128-01）与学习率 ×3（D-20261128-02）
  两臂的快照没有留，要重启就从这一份起。
- 五份长文档的全文移到了 `docs/_history/*_full_2026-11-28.md`，现行文档是压缩版。
- 没有动的：`runs/` 下其它旧实验的目录（都很小）、`checkpoints/candidate_fw_w2_20m`。一次性探针脚本与它们的输出在
  `runs/_d25_probes/`（`/tmp/hsbrsim_lead/` 里是原件，重启后会没）。

## 7. 门禁现状

> **37.2 更新（2026-12-02）**：cargo 全绿（60 targets / 1269 passed / 0 failed / 2 ignored），
> TavernBench 26/26，池覆盖守卫通过（3 张 design gap 白名单：Treasure 902/966 跨局快照、
> Holmes 910 猜测 UI）。pytest 在 37.2 数据迁移后收敛到「暂停前已知失败 ∪ OOM ∪ 新登记项」，
> 详见下表；`verify_all` 的 python_tests 仍因这些已知项返回非零（与 2026-11-28 相同口径）。

| 37.2 后的 pytest 已知失败 | 项数 | 原因 |
|---|---:|---|
| test_sandbox_* | 9 | 暂停前已知（沙盒模块行为断言，非引擎主路径） |
| test_human_arena_ui/undo/v2 | 6 | 暂停前已知（断言旧 HTML 文本） |
| test_az_ppo（roundtrip） | 1 | 暂停前已知（PPOConfig 重建） |
| test_ceiling_aux | 1 | 暂停前已知（1 维 vs 4 维头） |
| test_eval_aggregate / test_panel_sharded | 5 | 共享卡 OOM（换空闲卡可过） |
| **合计** | **22–23（一次全量实测 23）** | 37.2 迁移完成后**无新增失败**（37.0.2 人类库/下标/comp 数据已迁移） |


| 项 | 现状 |
|---|---|
| `cargo test --release --no-fail-fast -p hsbg-engine` | 0 项失败（`f141946` 之后引擎没有改动） |
| `pytest tests -q` | 17 项已知失败（下表），都是早于 2026-11-23 的问题。2026-11-28 清理后实测：1451 passed、21 failed、3 errors——多出来的 7 项（`test_eval_aggregate` 的 4 项真跑评测、`test_panel_sharded` 的 1 项、`test_az_ppo` 的 2 项 bf16）是共享的 0 号卡被别人占满导致的 CUDA out of memory，换到空闲卡上（`HSBRSIM_TEST_DEVICE=cuda:4`，bf16 的两项用 `CUDA_VISIBLE_DEVICES=<空闲卡>`）复跑全部通过 |
| `run_tavernbench.py --check` | 26/26 |
| `train_baseline.sh --check` / `baseline.py check` | 通过 |

已知的 17 项 pytest 失败（交付时逐项对照，不得把改前就失败的项算作通过，也不得引入新的失败）：

| 数量 | 测试 | 原因 |
|---:|---|---|
| 9 | `test_sandbox_gate_action_buff`、`test_sandbox_hand_slot`、`test_sandbox_trinkets` | 沙盒模块（只作为 `infer_search.py` 的依赖保留）的行为断言 |
| 6 | `test_human_arena_ui`、`test_human_arena_undo`、`test_human_arena_v2` | 断言的是旧的 HTML 文本 |
| 1 | `test_az_ppo::test_ppo_trainer_state_roundtrip` | 仅凭 trainer 状态重建 `PPOConfig` 失败（`comp_match_schema` 是构造后加的属性） |
| 1 | `test_ceiling_aux::test_attach_ceiling_head_zero_init` | 测试还按 1 维头写，实现已是 4 维 |

## 8. 未决风险

1. **搜索的 RNG 泄漏**。推理期搜索（`train/infer_search.py`）已给每个 rollout 副本重播种；`hsbg/az/search.py`、`belief.py`
   与 Rust 侧 `search.rs` 的副本还没有改——搜索会偏向「已实现的未来」。在全部改完之前搜索不能用作教师。
2. **SOTA 的统计基础**。协议 v2 下留出集 4.523 ± 0.023；但它是 8 个块里按 320 局面板挑出的最小值，
   `RL_FORMALIZATION.md` §9.4 估计真实水平在 4.56–4.69。
3. **强度差距**。SOTA 在主尺子上的 L50 是 0.536；留出集面板上 t9 / t12 / t15 的强度比值是 0.48 / 0.16 / 0.03。
   SOTA 整局停在酒馆 3 级，战团上 4 本以上随从的占比 t12 是 23%（人类 64%）。差的是随从本身的质量：同一个策略、
   战团 ×1.55，对人类中位的对手就打平（D-20261124-15）。
4. **两个数据版本并存**。引擎是 37.0.2.256589，模型的卡牌文本表来自 37.0.0（`data/p2/cards_37.json`），2832 张卡的条目不同。
   改动这张表等于换基线；37.0.2 的引擎数据也无法在仓库内重新生成。
5. **训练入口的参数面**。342 个 argparse 参数里约 260 个属于默认关闭的退役线路，在基线里全是 0，任何一次误开都会让块偏离配方。
   SOTA 配方里训练侧的 cap 只有文档依据（评测侧有实测）。
6. **纯自博弈采集不可用**（32 个 actor OOM，16 个起来后没有第一个 iteration）。要走自对弈需要换采集路径。
7. **「冻结对手」两席是空壳**（D-20261124-01）。参数上写着冻结 checkpoint，实际由 learner 的当前权重驱动；而且策略对象从不
   reset、回合动作计数跨局累加，从第 2 个 iteration 起每回合只按一次 EndTurn。`--frozen-seats-use-checkpoint 1` 只修了权重来源
   （默认 0 = 保持 as-trained 行为），计数不按局隔离还没有修。评测面板不含网络席位，不受影响。
8. **优化器的结构性问题**（D-20261124-07、-25）：步批量远小于临界批量；价值项在 trunk 上的梯度是策略项的 2.4e4–4.6e4 倍，
   策略从来没有训练过 trunk。`--value-trunk-grad`、`--accum-iters` 是修这两件事的入口（默认关）；只有试跑臂用过。
9. **跟随 learner 的目标不产生变强的压力**；训练世界里的名次对对手强度不敏感（对手抬到人类中位数，平均名次只差 0.18），
   它只是判据，不是进度。进度看 7 席人类阶梯与 `scripts/human_gap.py`。
10. **留出集对现行 SOTA 不是真正的留出**。判定面板只用 `split=evaluation` 的 316 行，而 SOTA 与它之前的块是用全库训练的。
    这个偏差对 SOTA 有利、对今后的候选不利，量级没有测过。
11. **注入被拒集中在固定的回合**（t6、t9 席位有待定的饰品选择时注入被拒）。修正口径（`--human-board-resolve-pending 3`，
    默认 0）解决评测侧；训练侧没有开过。
12. **现役 critic 头略有落后**：离线重拟合一个头，验证 CE 低 0.078 [−0.126, −0.034]；没有在线检验。
13. **合规与来源**：人类数据的授权（`data/real_library/obs/` 是 Firestone 脱敏副本）在仓库里查不到；
    `rust/FORK.md` 写的上游 commit `1c2086a` 与本地快照的版本号对不上，没有上游 checkout 可以核对。

## 9. 仓库卫生

- 入库文件约 770 个、约 40 MB；`docs/_history/` 存历史文档与五份长文档的全文。
- `runs/` 在 2026-11-28 的清理后约 37 GB（`eval_v2/` 约 29 GB 是大头）；`data/` 约 1.2 GB。
- 已知遗留：`hsbg/live/` 的 3 个 import 断链文件；保留代码的 docstring 与几份旧文档（AGENT_TEAM、INFERENCE_SEARCH、
  INTERFACE_AUDIT、AUTOTAVERN_REFERENCE、TRAINING_DESIGN）里还有若干处提到已删除的脚本；`.git` 里的松散对象未 gc。
