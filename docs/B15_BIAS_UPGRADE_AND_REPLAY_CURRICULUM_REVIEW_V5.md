# B15 第五轮复审：observed-offer 可行性、目标 replay、final-lineup reward

**结论：FAIL。禁止启动课程与训练。**

审阅日期：2026-11-17。对象：[V2 设计](B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM_V2.md)、[Brief §5 新口径](B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM_BRIEF.md#L95-L124)、本轮实现（`hsbg/az/train/observed_offers.py`、`target_samples.py`、`target_reward.py`、`comp_curriculum.py`、`scripts/b15_offer_coverage.py`、`b15_build_comp_replay.py`、`b15_replay_curriculum.py`、`run_comp_curriculum.py`）及 `artifacts/b15_replay_v1..v5`、`artifacts/b15_coverage_v1`。

本次只做**只读核验和临时复算**：没有启动训练，没有改源码，没有改原始 replay；复算产物临时放在 `/tmp/b15_review_v5/`，未写入 `artifacts/`。

---

## 0. 三行结论

1. **observed_offer_coverage 的算法符合用户口径**：只认“观察到的可选”（present + mask 合法），不要求同局完成、keep、payoff 或 strict_success；board/hand 只作 `owned` 次级证据。**但实际 coverage artifact 的统计口径错了**：它把 v4 的 320 条“声明 train”全部当 train，而 v5 已重分为 **train 253 / val 37 / test 30**。
2. **25 套的真实可行数不是 11，而是 2**。按 v5 的真实 train split 重算：`feasible = ['20', '19']`；`needs_offer_capture = 23`；缺失 distinct 卡 **21** 张（artifact 写 16），缺失 comp 实例 **48**（artifact 写 22）。被 artifact 判 feasible 的 **25、17、01、06、13、18、21、27、28** 在 train 上缺卡；其中首推 comp25 缺 `456 永恒召唤者 T5`。
3. **训练入口当前跑不起来**：`scripts/run_comp_curriculum.py` 的 dry-run 仍输出 `status=ready`，但 `train_entity_sync.py` 仍走旧的 `ReplayDataset`，入口要求 `candidate_status == replay_ready`，而 v5 是 `feasible_seed`；即便改状态，旧 loader 还会用 `_episode_outcome is True` 过滤掉全部 strict_success=0 的 episode，并尝试全量读 29 GB replay。目标样本 `samples.jsonl`/`TargetSampleDataset`/`preference_loss` **没有接进训练**。

---

## 1. observed_offer_coverage：算法对，artifact 口径错

### 1.1 算法层：符合新口径

`hsbg/az/train/observed_offers.py` 的证据等级和准入只依赖：

- `present`（`features` 的 `ITEM_PRESENT`）；
- `mask` 内对应 Buy/Choose 合法；
- shop 的 cost/gold 作 `affordable`（只加严，不替代可选中）；
- `board/hand` 只进 `owned_codes`，不进 coverage 分子（`observed_offers.py:467-520,668-702`）。

代码中没有以 `payoff`、`keep>=3`、同局完成或 `strict_success` 作为 coverage 条件；`comp_coverage()` 只看 `coverage_lineup==1.0`、`min_episodes_required_card>=1`、`beneficiary`、channels/encoding/ban（`observed_offers.py:748-835`）。**这一层 PASS。**

### 1.2 artifact 层：把 val/test 当成 train，导致“11 套可行”失真

`artifacts/b15_coverage_v1/coverage.json` 的统计是：

```text
split = train
episodes_admitted = 320
n_feasible = 11
missing_distinct = 16
```

但同一份 v5 manifest 已明确 resplit：

- `artifacts/b15_replay_v5/manifest.json:5897-5906`：`changed=67, train=253, val=37, test=30`；
- `artifacts/b15_replay_v5/validate.json:4991`：同样给出 253/37/30。

原因在实现：

- `scripts/b15_offer_coverage.py:313-315` 优先信任 episode 自报的 `split`；v4 capture 全部写 `train`，于是 320 条全被计入；
- `scripts/b15_build_comp_replay.py:1110` 直接把这份 coverage 合并进 v5 manifest，**没有校验 coverage 的 replay sha 与 v5 replay 是否一致**；
- v5 manifest 中 `coverage_n_train_episodes` 仍写 320（例如 `artifacts/b15_replay_v5/manifest.json:43,251,484,718,962`），而真实 train 只有 253。

我在不改源 replay 的前提下，按 v5 的真实 split 重新跑了一次 coverage：

```bash
HSBRSIM_BAN_TRINKETS=BG36_MagicItem_414 \
python scripts/b15_offer_coverage.py \
  --replay artifacts/b15_replay_v5/replays.jsonl \
  --spec data/comp_bias_current_25.json \
  --out /tmp/b15_review_v5/b15_coverage_v5train \
  --split train --require-ban BG36_MagicItem_414
```

输出：

```text
episodes=253/320 train=253 steps=64884
feasible=2 needs=23 blockers=0 missing_distinct=21
feasible ['20', '19']
```

| 指标 | artifact `b15_coverage_v1`（320 条声明 train） | 按 v5 真实 train（253 条）复算 |
|---|---:|---:|
| feasible | 11 | **2** |
| needs_offer_capture | 14 | **23** |
| spec_blocker | 0 | 0 |
| 缺失 distinct 卡 | 16 | **21** |
| 缺失 comp 实例 | 22 | **48** |
| comp25 | `coverage_lineup=1.0`，无缺失 | `coverage_lineup=0.833`，缺 `456 永恒召唤者 T5` |
| comp25 目标可选局 / take | 136 / 455 | 107 / 359 |

**真实 feasible：`20`（野猪人-抉择）、`19`（鱼人-烈毒搅局）**；两套都是 `coverage_lineup=1.0`、无缺失、channels/encoding/ban 干净。

### 1.3 这不是“补采”问题，是口径/证据链问题

artifact 的 11 套中有 9 套在 train 上缺卡，原因不是 parser 把未知当出现，而是 val/test 里的观测被错误计入 train。典型：

- comp25：`456 永恒召唤者`（T5）只在 val/test 出现，train 没有；
- comp17：`693`（T5）；
- comp01：`2928`、`3427`；
- comp06：`2928`、`3427`；
- comp13/18：`513`；
- comp21：`2928`、`3427`；
- comp27/28：`3427`。

因此“25 套 feasible/缺失卡如实”这一项 **FAIL**。`missing_report.csv` 里的卡名、tier 本身是对的（tier 全部 T4/T5）；错的是分母和 split。

### 1.4 未知没有被当成出现

这一项是正面的：

- `stats.unknown_code_hits=0`；
- `stats.unknown_codes_not_in_engine=0`；
- `encoding_verified=true`；
- `missing_required` 的 reason 全是 `never_observed_selectable`，没有拿“池里存在”补分子。

所以问题不是“未知当出现”，而是 **train/val/test 泄漏**。

---

## 2. 目标 replay：artifact 诚实，但训练链路没有接上，loader 也不 fail-closed

### 2.1 artifact 本身没有伪造 action/mask/state

对 `artifacts/b15_replay_v5/samples.jsonl` + `samples_shard.npz` 抽查：

- 13,235 条样本，253 个 train group；kind 分布：
  - `owned_hold` 9,448
  - `econ_general` 2,024
  - `offer_prefer` 1,404
  - `offer_take` 359
  - `lineup_frame` **0**
- 首条 sample 的 `cards`/`mask` 与 v5 replay step 逐位相同；`features` 只有 float16 量化误差（max 9.76e-5），不是改写；
- `step_sha256` 与原始 step JSON 的 canonical sha 一致；`pre_state_hash` 一致；
- 全部 11,831 条 `executed` 标签的 `label_action` 在 shard mask 内合法；
- 全部 1,404 条 preference 的 `preferred_action`/`dispreferred_action` 都在同一真实 mask 内、互不相同；`target_slot`/`channel` 与目标卡一致；
- 目标卡可选、可负担、未被记录动作选中时才生成 preference；不可负担/board full/卖目标/漏 EndTurn 都有诊断分支（`target_samples.py:165-330`）。

**结论：已经落盘的样本本身是诚实的，没有把“应该买”替换成 `executed`，也没有改 mask/state。**

### 2.2 但 `TargetSampleDataset` 没有进入训练

`hsbg/az/train/target_samples.py` 提供了 `TargetSampleDataset`、`executed_batch()`、`preference_batch()`、`preference_loss()`；**除了 tests，没有任何生产代码引用它们**：

- `scripts/train_entity_sync.py:3566` 仍构造旧的 `ReplayDataset.from_manifest(...)`；
- `scripts/train_entity_sync.py` 中没有 `samples.jsonl`/`TargetSampleDataset` 参数；
- `--replay-preference-coef` 只在 `scripts/train_entity_sync.py:2103` 定义，**全仓库没有任何读取/使用**；
- `preference_loss` 只出现在 tests（以及 target_samples 自身）；
- `lineup_frame` 类型在 artifact 中为 0，设计要求的“中权重 BC + 匹配度回归 aux”没有样本可用；
- 设计 §5.5 的 active/mastered/general 桶、preference ≤15%、general ≤30% 的 batch 混合**没有实现**；`TargetSampleDataset` 只提供 `episode_balanced_weights`，没有 sampler。

用旧 loader 直接验证：

```text
ValueError: target_comp='25' 不是 replay_ready，拒绝把未就绪 comp 的 replay 载入训练
```

对应 `hsbg/az/train/comp_replay.py:726-730`。即便把 `feasible_seed` 临时改成 `replay_ready`，`comp_replay.py:776-780` 仍用 `_episode_outcome(ep) is True` 过滤；v5 的 strict_success=0，所有 episode 都会被跳过。再往前，`comp_replay.py:770` 调 `load_replay_jsonl` 全量读 29 GB，先有 OOM 风险。

因此“目标 replay 可训练” **FAIL**：数据文件存在，但训练入口没有接它。

### 2.3 loader 的 provenance/fail-closed 不够

`TargetSampleDataset.from_files()`（`target_samples.py:509-545`）只做：

- `_accept_row` 检查 `step_sha256`/`pre_state_hash` 字段**非空**（`target_samples.py:633-636`）；
- 检查 shard 行数够用；
- 检查 preference 两侧动作不同、margin>0。

它**没有**：

- 把 `step_sha256` 与源 replay 的 step 重新计算比对（设计 §7.1 要求“装载时逐条校验”）；
- 检查 executed `label_action` 是否在 shard `mask` 内；
- 检查 `shard_row` 对应的 features/cards/mask 确实来自该 `episode_id/step_id`。

实测反例：把一条 executed 样本的 `label_action` 改成 `0`（EndTurn，真实 mask 不允许），保留原 `step_sha256`/`pre_state_hash`，`TargetSampleDataset.from_files()` 仍然成功装载，`masks[0][label_action]=False`。这意味着 consumer 端不能阻止“伪造 executed 标签”；只能靠 builder 自觉。

这是 requirement 3 的 blocking 项（不是 artifact 已伪造，而是训练入口没有 fail-closed）。

### 2.4 样本类型与权重

- 设计 §5.2 的五类样本中，`lineup_frame` 实际为 0；`offer_take` 只占 2.7%，preference 10.6%，own 71.4%。
- `sample_weight()` 的 kind/rarity/turn 因子本身与设计一致（`target_samples.py:122-130`），但 `episode_balanced_weights()` 之后**实际权重份额**为：
  - `econ_general` 63.6%
  - `owned_hold` 20.4%
  - `offer_prefer` 12.5%
  - `offer_take` 3.5%
- 这超过设计要求的 `general ≤30%`，且 `take` 远低于 active 桶的 20%；原因是没有 batch sampler 做 50/30/20 和桶内配额。
- `n_offer_take=359` 与 coverage artifact 的 455 不一致，是因为 coverage 用了 320 条（含 val/test），samples 只用 253 train。这不是伪造，但说明 gate 和样本的分母没有统一。

**结论：样本构造质量尚可，类型/权重“设计”未实现完整；不能按当前权重直接训练。**

---

## 3. final-lineup match reward：默认关闭、可注入，但“堆同卡”可刷分

### 3.1 正面

- CLI 默认 `--target-reward-coef 0.0`；`TargetRewardConfig.coef=0.0`；`apply_target_reward()` 在 `coef<=0` 时立即返回 `None`，不构造对象、不耗 RNG（`target_reward.py:117-125,382-430`）。
- `match_reward()` 的 `S/G/F` 和 cap/λ 校验完整：`λ<=0.8`、`cap<=0.6`、NaN/Inf/负值抛错。
- PPO 采集只在单 learner 的终局帧注入一次（`hsbg/az/train/ppo.py:5255-5290`），`parallel_collect.py` 的 serial/lockstep 两条路径也有注入；truncated 局不进入给分分支。
- `S` 对 t<15 早死按 `(t/15)^1.5` 衰减，`truncated -> 0`；`M` 只接受 board，API 没有 hand 参数；这些测试通过（`tests/test_target_reward.py`）。

### 3.2 blocking：h/a/l 用“张数”而非“code 集合”

设计 §6.1 明确写 “`B` 为终局盘面 **code 集合**”，但实现：

```python
# hsbg/az/train/target_reward.py:217-220
h = sum(1 for c in board if c in keep_core)
a = sum(1 for c in board if c in amps)
l = sum(1 for c in board if c in loop_buy)
```

`board` 是带重复的列表；同一张核心卡买 5 份就得到 `h=5`。实测语义上：

- comp25 的核心 `454 永恒骑士` 买 5 份、其它目标都没有：`h=5`、`c_core=1.0`、`engage=1`，`M` 仍可达约 0.85；
- 设计意图的集合语义应是 `h=1`、`c_core=0.2`。

这直接削弱“只堆卡”防线；`pool = len(set(board))` 计算了却没有用于 h/a/l，说明是实现遗漏。`tests/test_target_reward.py` 没有重复 code 的反例。**blocking。**

### 3.3 其他缺口

- `F` 的 baseline 默认 `None`，resolved `target_reward.baseline_q10=None`；缺基线时 `F=1.0`，所以“5 张 1 星核心”在 t15 存活时不会被强度下限惩罚（设计允许缺基线不惩罚，但如果要承诺“防只堆卡”，必须在启用 λ 时提供基线）。
- `target_reward_comp` 没有与 `curriculum.active_comp` 做入口一致性校验；目前只靠 launcher 自觉传 active。
- 没有 PPO 端到端测试；只有纯函数单测。

**结论：默认关闭 PASS；“可训练”只有代码路径，实际训练被 replay loader 阻断；“不会只堆卡”在重复 code 上 FAIL。**

---

## 4. soft upgrade bias：实现与 w=0 契约基本正确，free 验收链路不可用

### 4.1 正面

- `UpgradeActionBias` 有 `w=0` 恒等、`bias_cap`、guard 原因枚举、per-seat/per-turn 执行限流、`note_probabilities(pi0, mu)`；`w=0` 时不构造对象、不加 logits、不改 mask（`upgrade_action_bias.py:501-798`；`ppo.py:4029-4049,4260-4278`）。
- `tests/test_upgrade_bias_accept.py` 覆盖 `w=0` 等价、mask 不变、guard 归零等纯函数部分，本轮通过。
- `ppo.py` 明确禁止 soft bias 与 `forced_upgrade`/`comp_buy_bias`/`comp_plan must` 同时开启。

### 4.2 blocking：设计给出的 free 验收命令自相矛盾

设计 §10 #6（`B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM_V2.md:557-566`）要求：

```bash
... --free --upgrade-bias-w 0.5 ...
```

但实现：

```python
# scripts/b15_comp_eval_human.py:134-137
if args.free:
    if args.upgrade_bias_w not in (None, 0.0):
        print("--free 要求 upgrade bias w=0；soft 诊断请去掉 --free")
        return 2
```

即 **`--free` 与 `--upgrade-bias-w 0.5` 不能同时用**，设计的 A arm 命令会直接退出 2。

同时 `scripts/b15_upgrade_accept.py:251-258` 要求面板 JSON 有 `panel_free`、`bot_only`、`clean`；但 `quality_monitor.py` 的输出没有这三个字段，`b15_comp_eval_human.py` 也没有补写；`--out` 写出的 `.json` 只有 comp 行，不含 `upgrades_per_game_mean`/`tier_ge3_t12_ratio`。所以即使绕过 `--free`，A3–A6 仍会是 `insufficient`。

目前 `runs/b15_accept/` 没有 V2 的 `free_base.json`/`free_upbias.json`；A3–A6 无真实证据，A1/A2/A7/A8 只有单测。

**结论：soft bias 代码可用；free 模式指标没有可执行验收链路，A 项不能签“通过”。**

---

## 5. ban BG36 / clean / 版本

### 5.1 ban：通过

- `free_protocol.BAN_TRINKET_REQUIRED = BG36_MagicItem_414`；
- v5 manifest `ban_ids=[BG36_MagicItem_414]`；
- coverage `ban_clean=true`、`ban_offer_hits=0`；
- v5 validate `ban_hits=0`；
- Rust `flow.rs:760-775` 的 `trinket_eligible` 将 ban 覆盖 grant/Orb 路径，不只是 offer 过滤；
- `scripts/b15_comp_eval_human.py` 对显式空 ban fail-fast，不再回退 env。

### 5.2 clean：条件通过

v5 `validate.json` 的 320 条 episode 全部 `clean_verified=true`、`quality_level=executed_verified`、`ban_hits=0`。但这是 **state 级 validate**；v5 的 `engine` 块是 `null`（`artifacts/b15_replay_v5/validate.json:179`）。

v4 `validate.json` 有 320/320 的 engine 验证（`engine.episodes=320`），但 v5 的 `validate_engine1.json` 只验证了 **1/320** 且 `ok=false`（`artifacts/b15_replay_v5/validate_engine1.json:193,4998`）。manifest 的 `engine_report_binding` 指向 v4 manifest/v4 replay sha，而不是 v5 replay sha。v5 与 v4 首行除 `split` 外一致，文件大小差 104B 也符合 67 条 split 字符串变化，但这只是推断，**不是 v5 的逐条引擎验证**。因此“v5 是 320 条 engine-verified”目前只有 v4 的旁证，不能作为 v5 的训练放行证据。

### 5.3 版本：运行时正确，文档有旧值

- `version_lock.actual_game_version=37.0.2.256589`，`conflict=false`，`ok=true`；
- manifest `build_number=37.0.2.256589`；
- 但 `matches_agents_doc=false`，因为 `version_lock.AGENTS_BASELINE` 仍固定为历史 `37.0.0.255790`；`README.md` 也仍写 255790，`AGENTS.md:5` 已写 37.0.2.256589。运行时没有冲突，但文档/常量没有同步。这是 non-blocking 的版本说明问题。

---

## 6. 课程 gate：v2 函数存在，实际 runner 仍走 v1

### 6.1 正面

`comp_curriculum.py` 已实现：

- `data_gate_v2`：coverage_lineup/min_episodes/beneficiary/channels/encoding/ban + `n_episodes_with_target_offer>=20` + `n_samples>=2000`；`n_offer_take<20` 只标 `preference_only`，不 fail（`comp_curriculum.py:595-650`）；
- `behavior_gate_v2`：games>=320、eligible>=20、free/bot-only/clean、t15、target match 增益/绝对值、mean_M、early_death 不劣化（`comp_curriculum.py:682-747`）；
- `learning_gate_v2`、`stability`、`forgetting`、`upgrade` 门（`comp_curriculum.py:652-680,763-820`）；
- `tests/test_b15_curriculum_v2.py` 覆盖 v2 的 pass/fail/insufficient 和 feasible_seed plan。

### 6.2 blocking：真实 gate runner 没有切到 v2

实际 gate 入口 `scripts/b15_replay_curriculum.py:212-224` 调用：

```python
gate = evaluate_gates(
    comp=comp, binding=binding, active_comp=st.active_comp,
    ...
)
```

没有传 `gates_version="v2"`；`evaluate_gates` 默认 `gates_version="v1"`（`comp_curriculum.py:763`）。因此实际 gate 仍是：

- `data_gate`：需要 `strict_success_lobbies>=20`；
- `behavior_gate`：需要 320 lobby + `strict_success>=20`。

v5 strict_success=0，任何 comp 的 gate 都会被旧门判 fail，即使 target match 达标。**requirement 7 FAIL。**

同一脚本还有两层旧口径：

- `scripts/b15_replay_curriculum.py:170` 的 `st.plan(comps)` 没有 `allow_feasible_seed=True`，v5 的 11 个 `feasible_seed` 会被当成 data_repair；
- `scripts/b15_replay_curriculum.py:171-173` 的 `ready` 只收 `replay_ready`，`--plan-only` 输出 `replay_ready=[]`；
- `scripts/run_comp_curriculum.py:149-170` 只是 `data_gate_v2` 预览，不是完整 gate；它从 manifest 读取 coverage 字段，而 manifest 的 coverage 正是第 1 节的错误口径，所以 comp25 仍显示 `pass` 并输出 `status=ready`（`artifacts/b15_replay_v5/resolved.json:216`）。

---

## 7. Blocking 清单（文件:行号）

1. **coverage split 泄漏，11 套 feasible 不成立**
   - `scripts/b15_offer_coverage.py:313-315` 优先信任 episode 自报 `split`；
   - `scripts/b15_build_comp_replay.py:1110` 合并 coverage 时不校验 replay sha/split；
   - `artifacts/b15_coverage_v1/coverage.json:3206,3240`（320 admitted / n_feasible=11）；
   - `artifacts/b15_replay_v5/manifest.json:43,251,484,718,962` 仍写 `coverage_n_train_episodes=320`。
   - 正确 train 复算：feasible=2（20、19），needs=23，missing distinct=21，comp25 缺 `456`。

2. **训练入口拒绝新状态，且旧 loader 会过滤掉全部 replay**
   - `hsbg/az/train/comp_replay.py:726-730` 要求 `candidate_status == replay_ready`，v5 是 `feasible_seed`；
   - `hsbg/az/train/comp_replay.py:776-780` 要求 `_episode_outcome is True`，v5 strict_success=0；
   - `hsbg/az/train/comp_replay.py:611-630,770` 全量读 29 GB replay；
   - `scripts/train_entity_sync.py:3566` 仍用旧 `ReplayDataset`。

3. **目标样本/偏好损失未接进训练**
   - `scripts/train_entity_sync.py:2103` 的 `--replay-preference-coef` 无任何使用点；
   - `hsbg/az/train/target_samples.py:469-586` 的 `preference_loss`/`TargetSampleDataset` 只被 tests 引用；
   - `lineup_frame=0`（`artifacts/b15_replay_v5/manifest.json` samples.stats），设计 §5.2 五类样本缺一类；
   - 无 target batch sampler，设计 §5.5 的 50/30/20 与 ≤15%/≤30% 未实现。

4. **loader 不是 fail-closed**
   - `hsbg/az/train/target_samples.py:509-545` 只检查字段存在；
   - `hsbg/az/train/target_samples.py:633-636` 不重算/比对 `step_sha256`，也不检查 `mask[label_action]`；
   - 实测可把 executed 的 `label_action` 改成非法值后仍成功装载。

5. **实际 gate runner 仍是 v1**
   - `scripts/b15_replay_curriculum.py:212-224` 未传 `gates_version="v2"`；
   - `hsbg/az/train/comp_curriculum.py:763` 默认 v1；
   - `scripts/b15_replay_curriculum.py:170-173` 的 plan/ready 只认 `replay_ready`。

6. **final-lineup reward 重复 code 计分**
   - `hsbg/az/train/target_reward.py:217-220` 的 `h/a/l` 用列表计数，不是 code 集合；
   - 现有 `tests/test_target_reward.py` 没有 duplicate 反例；
   - 同卡 5 份可把 `c_core` 拉满。

7. **A 项 free 验收命令不可执行**
   - `scripts/b15_comp_eval_human.py:134-137` 拒绝 `--free --upgrade-bias-w 0.5`；
   - `scripts/b15_upgrade_accept.py:251-258` 要求 `panel_free/bot_only/clean`，`quality_monitor.py` 不产出这三项；
   - 设计 §10 #6 的命令与实现对不上，`runs/b15_accept` 无 V2 free 面板。

8. **v5 没有 320 条引擎验证**
   - `artifacts/b15_replay_v5/validate.json:179` `engine=null`；
   - `artifacts/b15_replay_v5/validate_engine1.json:193,4998` 只有 1/320 且 overall 非 ok；
   - v4 有 320 engine 报告，但 v5 的 binding 仍指向 v4 manifest/replay sha（`artifacts/b15_replay_v5/manifest.json` 的 `engine_report_binding`）。

---

## 8. 实际 feasible 数与是否允许启动

### 8.1 实际 feasible 数

按 v5 真实 `train` split（253 条）和训练口径：

```text
feasible = 2
  - 20 野猪人-抉择：coverage_lineup=1.0，n_episodes_with_target_offer=86，n_offer_take=45
  - 19 鱼人-烈毒搅局：coverage_lineup=1.0，n_episodes_with_target_offer=43，n_offer_take=19
needs_offer_capture = 23
spec_blocker = 0
missing distinct = 21
missing instances = 48
```

artifact 的 **11 / 14 / 16** 是 320 条“声明 train”（含 67 条 val/test）的结果，**不能作为课程准入**。

特别地，设计首推的 comp25 不在真实 feasible 集合：train 缺 `456 永恒召唤者 T5`，`coverage_lineup=0.833`。必须先补采 `456`（或 Lead 书面 override，且 override 不得把分母改成 80%）才能训练 25；当前 `run_comp_curriculum.py` 因 stale coverage 把它显示为 `status=ready`，这是错误的绿灯。

### 8.2 是否允许启动课程

**不允许。** 至少要同时满足：

1. 用 v5 真实 train split 重算 coverage，接受 `feasible=2`（20/19），把 25/17/01/06/13/18/21/27/28 标回 `needs_offer_capture`；
2. 训练入口切到 `TargetSampleDataset`，或在 `ReplayDataset` 明确支持 `feasible_seed` + target samples，且不要求 strict_success；
3. 移除 29 GB 全量载入，改为 `samples.jsonl` + shard；
4. loader 校验 `step_sha256` 对应源 step、executed action 在 mask 内；
5. 实际 gate runner 传 `gates_version="v2"`，且 `plan/ready/activate` 接受 `feasible_seed` 的 evidence；
6. final reward 的 h/a/l 改为 code 集合；启用 λ 时提供 baseline q10；
7. A 项 free 验收改成能同时开 soft bias 的协议，并产出 `panel_free/bot_only/clean` 字段；
8. v5 补一次 320/320 engine validate（或对 resplit 做完整内容 hash 绑定）。

### 8.3 最小只读/dry-run 命令（不是训练）

在修复 1–8 之前，只允许以下只读复核：

```bash
# 1) 真实 train split coverage（只读 replay，输出到临时目录）
HSBRSIM_BAN_TRINKETS=BG36_MagicItem_414 \
python scripts/b15_offer_coverage.py \
  --replay artifacts/b15_replay_v5/replays.jsonl \
  --spec data/comp_bias_current_25.json \
  --out /tmp/b15_review_v5/b15_coverage_v5train \
  --split train --require-ban BG36_MagicItem_414

# 2) 课程 dry-run（当前会错误显示 ready；修复后应显示 comp25 insufficient）
python scripts/run_comp_curriculum.py \
  --manifest artifacts/b15_replay_v5/manifest.json \
  --state artifacts/b15_replay_v5/curriculum_state.json --dry-run
```

**不提供训练命令**：当前没有 replay_ready/严格 train feasible 的 active comp，且 `--execute` 会立即在 `ReplayDataset` 状态检查处失败（即使绕过也会 OOM/0 episode）。在 1–8 完成并由 Lead 重新复审前，不应 `--execute`。

---

## 9. 定向测试与说明

通过的纯函数测试：

```text
python -m pytest -q \
  tests/test_observed_offers.py tests/test_b15_target_samples.py \
  tests/test_target_reward.py tests/test_b15_curriculum_v2.py \
  tests/test_upgrade_bias_accept.py
```

结果：全部通过（含 1 个 skip）。

未能执行的部分：`tests/test_b15_final_fixes.py` 等需要 torch 的用例在当前 shell 因 `libcublasLt.so` 缺失无法 import torch；这是本机运行环境问题，不是本轮判定的依据。核心结论来自 artifact/代码/独立 coverage 复算，不依赖 torch 测试。

---

## 10. 最终判定

**FAIL（不训练）。**

- requirement 1（observed_offer 只看可选出现）：**算法 PASS，artifact 口径 FAIL**（split 泄漏）。
- requirement 2（25 套 feasible/缺失如实）：**FAIL**；真实 train feasible=2，不是 11；缺失 21 distinct，不是 16。
- requirement 3（目标 replay 不伪造、样本合理）：**artifact 诚实；训练接线与 loader provenance FAIL**；五类样本缺 `lineup_frame`，batch 权重未实现。
- requirement 4（final-lineup reward 可训练/默认关闭/防堆卡）：**默认关闭 PASS；可训练被 replay 阻断；重复 code 计分 FAIL**。
- requirement 5（soft bias free 指标）：**实现可用；free 验收链路 FAIL**。
- requirement 6（ban/clean/版本）：**ban PASS；clean 条件通过；版本运行时 PASS，文档/常量旧值 non-blocking**。
- requirement 7（课程 gate 新口径）：**v2 函数单测 PASS；实际 runner FAIL（仍 v1）**。

只有在“用真实 train split 重算 coverage、修好 replay 接线、fail-closed provenance、gate v2、reward 集合语义、A 项 free 验收”之后，才可重新提交第六轮复审。
