# B15 第六轮复审：V5 修复核验与启动 gate

**结论：PASS_WITH_FIXES；当前 NO-GO（不允许启动训练）。**

审阅日期：2026-11-17。对象：[V5 复审](B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM_REVIEW_V5.md)、[V2 设计](B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM_V2.md)、[Brief §5](B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM_BRIEF.md#L95-L124)，以及本轮修复涉及的 `hsbg/az/train/`、`scripts/` 与 `artifacts/b15_replay_v5`、`artifacts/b15_coverage_v1`。

本次**只读**：没有启动训练，没有改源码，没有改原始 replay；独立复算只写 `/tmp/b15_review_v6_*`，没有写入 `artifacts/`。所有“实测”都注明是否落在临时目录。

---

## 0. 三行结论

1. **真实 train feasible 是 2 套：`20`、`19`**。`25` 已从 feasible 移除，标 `needs_offer_capture`；train 缺 `456 永恒召唤者 T5`，`coverage_lineup=0.833333`。缺失 distinct 卡 **21**、comp 实例 **48**，与 V5 复算一致。
2. **v5 的 engine_verified = 320**：`validate.json` 中 `verified_episodes=320`，其中 308 条是“v4 报告 + v5/v4 完整 canonical 内容 hash 相等”的复用，12 条是在 v5 replay 上本引擎抽样重放；manifest 的 report sha/replay sha 绑定一致。这符合 V5 所说的“或对 resplit 做完整内容 hash 绑定”。
3. **现在仍不能训练**：`manifest.samples.comp=25`，而 active 是 `20`；`comp 20` 的 `samples_n_total=null`，`TargetSampleDataset` 对 25/20 都拒绝，`run_comp_curriculum --dry-run` 返回 `status=insufficient`。此外 launcher 没有把 `replay_ready` 激活成 `active_bootstrap`，即使补上样本，`train_entity_sync` 仍会在状态检查处拒绝。

---

## 1. 逐项核验

### 1.1 真实 train feasible 与 comp25 移除：**通过**

独立复算（只读，输出 `/tmp/b15_review_v6_cov`）：

```bash
HSBRSIM_BAN_TRINKETS=BG36_MagicItem_414 \
python scripts/b15_offer_coverage.py \
  --replay artifacts/b15_replay_v5/replays.jsonl \
  --spec data/comp_bias_current_25.json \
  --out /tmp/b15_review_v6_cov --split train \
  --require-ban BG36_MagicItem_414
```

```text
episodes=253/320 train=253 steps=64884
feasible=2 needs=23 blockers=0 missing_distinct=21
feasible ['20', '19']
```

与 `artifacts/b15_coverage_v1/coverage.json` 的 summary 逐字一致（`drift` 为空）：

| comp | 名称 | coverage_lineup | n_episodes_with_target_offer | n_offer_take | 状态 |
|---|---|---:|---:|---:|---|
| 20 | 野猪人-抉择 | 1.000000 | 86 | 45 | feasible_seed |
| 19 | 鱼人-烈毒搅局 | 1.000000 | 43 | 19 | feasible_seed |
| 25 | 亡灵-永恒骑士 | 0.833333 | 107 | 359 | needs_offer_capture（缺 456 T5） |

修复点确认：

- `scripts/b15_offer_coverage.py:338-L343` 已改为 **一律 `split_of_group(group_id)`**，不再优先信任 episode 自报的 `split`；v4 的 320 条声明 train 不再泄漏 val/test。
- `artifacts/b15_coverage_v1/coverage.json` 的 `stats.episodes_admitted=253`、`stats.n_train_episodes=253`；manifest 中 25 个 comp 的 `coverage_n_train_episodes` 均为 253，不再是 320。
- manifest `stats.comps_feasible_seed=2`、`coverage_feasible=2`、`coverage_needs_offer_capture=23`；`comp 25` 的 `missing_required` 只有 `456 永恒召唤者 T5`。

**判定：PASS。** `25` 已降级并从 active 移除；不能拿 320 条含 val/test 的旧 coverage 当准入。

### 1.2 loader 接受 feasible_seed、流式、不泄漏：**通过（有残余成本）**

`ReplayDataset.from_manifest`：

- `allow_feasible_seed=True` 已是默认，`feasible_seed` 与 `replay_ready` 都可载入（[comp_replay.py:726-L751](../../hsbg/az/train/comp_replay.py#L726-L751)）；
- `require_success=False` 默认不再用 `_episode_outcome is True` 过滤整局；只按 step 级 `executed/accepted` 过滤（[comp_replay.py:812-L817](../../hsbg/az/train/comp_replay.py#L812-L817)）；
- 文件读取改为 `iter_replay_jsonl` 流式逐行（[comp_replay.py:804](../../hsbg/az/train/comp_replay.py#L804)、[:615-L632](../../hsbg/az/train/comp_replay.py#L615-L632)），默认只收 `split=train`，并显式拒绝 `original_split ∈ {evaluation,test}` 进入 train/val（[comp_replay.py:830-L835](../../hsbg/az/train/comp_replay.py#L830-L835)）；
- `validate_manifest` 也只保留每局最小报告，不再把 29 GB episode 全留在内存（[comp_replay.py:491-L530](../../hsbg/az/train/comp_replay.py#L491-L530)）。

`TargetSampleDataset.from_manifest` 同样接受 `feasible_seed/replay_ready`，并强制 `coverage_lineup==1`（[target_samples.py:839-L847](../../hsbg/az/train/target_samples.py#L839-L847)）。

**残余成本（非 blocking）**：raw 模式虽然流式解析，仍会扫两遍 29 GB（`validate_manifest` 一次 + 载入一次），并把 train step 特征堆到内存（约 0.9 GB 量级）。目标条件路径（`samples.jsonl + shard`）不读 29 GB，是实际应走的路径；raw 只应作为显式回退。

**判定：PASS。** 但“目标条件路径”当前没有可用数据，见 1.3。

### 1.3 target samples / preference 接入训练：**代码接线 PASS，实际数据 FAIL**

**接线是真的：**

- `scripts/train_entity_sync.py` 已导入 `TargetSampleDataset` / `TargetSampleSampler` / `target_replay_bc_step`（[train_entity_sync.py:104-L108](../../scripts/train_entity_sync.py#L104-L108)）；
- `auto` 模式优先走 target 样本；manifest.samples.comp 与 active 不一致时**拒绝静默回退 raw**（[train_entity_sync.py:3574-L3610](../../scripts/train_entity_sync.py#L3574-L3610)）；
- 训练循环实际调用 `target_replay_bc_step(... preference_coef=--replay-preference-coef ...)`（[train_entity_sync.py:4586-L4599](../../scripts/train_entity_sync.py#L4586-L4599)）；
- `target_replay_bc_step` 分离 `executed` 硬 CE 与 `preference` 成对损失，preference 系数上限 0.001（[comp_replay.py:1337-L1508](../../hsbg/az/train/comp_replay.py#L1337-L1508)）；
- `replay_bc_loss` 入口调用 `assert_no_preference`，preference 不能混进硬 CE（[comp_replay.py:1097-L1136](../../hsbg/az/train/comp_replay.py#L1097-L1136)）。

**但实际 artifact 不可用：**

```text
manifest.samples.comp = 25
manifest.comps["20"].samples_n_total = null
manifest.comps["19"].samples_n_total = null
comp 25 = needs_offer_capture (coverage_lineup=0.833333)
```

实测：

```text
TargetSampleDataset.from_manifest(..., comp="25", require_admissible=True)
  -> ValueError: comp 25 status='needs_offer_capture' 不可训练
TargetSampleDataset.from_manifest(..., comp="20", require_admissible=True)
  -> ValueError: 没有满足 comp='20' split='train' 的样本（fail-closed）
```

也就是说：**当前唯一落盘的 samples 属于不可训练的 comp25；唯一 active 的 comp20 没有 samples。** 这不是“代码没接”，而是“数据没重建”，但结果是目标 replay 实际仍不能训练。

我在**不写盘**的前提下，用 `build_comp_samples` 对 comp20 做了一次只读复算（202.7 s）：

```text
n_samples_total = 8259
n_executed      = 7569
n_offer_take    = 45
n_preference    = 690
n_lineup_frame  = 21
```

对照 `data_gate_v2`：`n_samples_total>=2000`、`n_offer_take>=20`、`n_episodes_with_target_offer=86` 都会通过，且 comp20 的五类样本齐全（comp25 的 `lineup_frame` 为 0，comp20 复算为 21）。**因此只需为 comp20 重建 samples/manifest 绑定的样本块，数据门就能过；当前是 artifact 缺失，不是数据不足。**

**判定：接线 PASS，实际可用性 FAIL。** 必须先把 active comp20 的 samples 写进 manifest（见 F1）。

### 1.4 provenance fail-closed：**部分通过；仍有可复现的“合法错标”漏洞**

已修复的部分：

- `from_files` 对 executed 检查 `mask[label_action]`，对 preference 检查两侧都在 mask 内且不同（[target_samples.py:763-L781](../../hsbg/az/train/target_samples.py#L763-L781)）；
- `step_sha256` 默认通过 `samples_steps.jsonl` 侧车逐条比对；侧车缺失时 `require_source=True` 直接拒绝（[target_samples.py:782-L799](../../hsbg/az/train/target_samples.py#L782-L799)、[:954-L982](../../hsbg/az/train/target_samples.py#L954-L982)）；
- 给了 `source_replay` 时流式重算 step sha，并校验 features/cards/mask 与源 step 一致（[target_samples.py:985-L1049](../../hsbg/az/train/target_samples.py#L985-L1049)）；
- `tests/test_b15_target_samples.py` 覆盖了“把 executed 改成 mask 外动作 -> 拒绝”“preference 动作在 mask 外 -> 拒绝”“篡改源 step -> 拒绝”。

但实际训练入口 `from_manifest` **没有**传 `source_replay` / `expected_source_sha`，只走 digest 侧车（[target_samples.py:866-L872](../../hsbg/az/train/target_samples.py#L866-L872)）。digest 只含 `episode_id/step_id/step_sha256/pre_state_hash`，**不含该 step 的 action**。因此 loader 只能保证“标签动作在 mask 内”，不能保证“executed 标签就是源 step 实际执行的动作”。

我做了两个临时反例（只写 `/tmp`，未改 artifacts）：

```text
# 1) executed 标签改成同 mask 内的另一个合法动作（原 30 -> 31）
LOADED changed executed label 31 legal=True n=13235

# 2) 只改 source_sha256（保留 step_sha256/pre_state_hash）
LOADED tampered source_sha256; provenance_verified=True n=13235
```

即：**伪造一个“合法但错误”的 executed 标签仍能装载；伪造 capture 的 source_sha256 也仍能装载。** 当前落盘 artifact 本身没有被伪造（builder 是从 `view.action` 写入的），但训练入口不是全链路 fail-closed。V5 的反例（改成 mask 外动作）确实修了；更严格的“必须等于源 action / 必须绑定 source sha”还没修。

**判定：部分 PASS。** 核心非法标签已拒绝；合法错标和 source 绑定仍是 P1 provenance 缺口（F3）。修法：把源 `action`（以及 preference 的 target code/slot/channel）写进 digest 侧车，装载时逐条比对；或 `from_manifest` 显式用源 replay 做一次 action/array 校验。另把 sample 的 `source_sha256` 与 manifest/replay 的 episode source sha 绑定。

### 1.5 gate v2：**通过**

- `data_gate_v2` 已按新口径：coverage_lineup/min episodes/beneficiary/channels/gold/encoding/ban + `n_episodes_with_target_offer>=20` + `n_samples>=2000`；`n_offer_take<20` 只标 `preference_only`（[comp_curriculum.py:595-L649](../../hsbg/az/train/comp_curriculum.py#L595-L649)）。
- `behavior_gate_v2` 已用 clean/free/bot-only/t15 + target match/mean_M/early_death，不再要求 strict payoff（[comp_curriculum.py:682-L747](../../hsbg/az/train/comp_curriculum.py#L682-L747)）。
- 实际 gate runner 已传 `gates_version="v2"`（[b15_replay_curriculum.py:262-L273](../../scripts/b15_replay_curriculum.py#L262-L273)）；`run_comp_curriculum` 的 preview 也是 v2（[run_comp_curriculum.py:152-L183](../../scripts/run_comp_curriculum.py#L152-L183)）。
- `plan/ready` 已接受 `feasible_seed`；`b15_replay_curriculum --plan-only` 输出 `ready=["19","20"]`、`replay_ready=[]`。

但 gate 现在对 comp20 报 `insufficient`，不是 v1 的假 fail：

```text
data_gate_v2=insufficient
checks: coverage_lineup==1 true, n_episodes>=20 true,
        n_samples_total>=2000 = null
```

这正是 1.3 的 samples 缺失；gate 行为诚实。

**判定：PASS（v2 真实生效）。** 但 `activate` 还没有入口，见 F2。

### 1.6 final-lineup reward 的 code 集合：**通过**

- `lineup_match` 已把 `board` 去重成 `board_set`，`h/a/l` 都按集合计数；同卡 5 份只算 1（[target_reward.py:216-L223](../../hsbg/az/train/target_reward.py#L216-L223)）；
- `pool=len(board_set)` 已真正参与结果；
- `tests/test_target_reward.py:216-L227` 有重复 code 反例：5 张同核心 `h=1/c_core=0.2`，重复放大器 `a` 按去重计；
- 默认 `target_reward_coef=0.0`，`apply_target_reward` 在 coef<=0 时立即返回 `None`，不构造对象、不耗 RNG；λ/cap/NaN 校验仍在。

**残余（非 blocking）**：

- `target_reward_comp` 仍未与 `curriculum.active_comp` 做入口一致性校验；`run_comp_curriculum` 会传同一个 active，但直接 CLI 仍可错配。
- λ>0 时 `baseline_q10` 默认 `None`，`F` 恒 1.0；若要承诺“防只堆 5 张 1 星核心”，启用 λ 时应提供冻结基线。
- `_beneficiary_count` 对 race/mechanic 仍按张数统计（这是“同种族/机制数量”的语义，不是 core 集合），不应与 h/a/l 的集合语义混淆。

**判定：PASS（V5 的重复 code blocking 已修）。**

### 1.7 free + upgrade bias 验收：**代码链可执行；证据仍缺，且设计命令仍少一个参数**

已修复：

- `b15_comp_eval_human.py` 不再拒绝 `--free --upgrade-bias-w 0.5`；顺序是 `apply_free_profile(env)` 之后显式回填 `HSBRSIM_UPGRADE_BIAS_W`（[b15_comp_eval_human.py:134-L154](../../scripts/b15_comp_eval_human.py#L134-L154)）。
- `quality_monitor.py` 输出 `panel_free/bot_only/clean`，且 `panel_free` 只检查**硬行为改写**，允许 soft upgrade bias >0（[quality_monitor.py:1095-L1149](../../scripts/quality_monitor.py#L1095-L1149)）；同时输出 `upgrades_per_game_mean`、`games_zero_upgrade_ratio`、`tier_ge3_t12_ratio` 等 A3–A6 标量。
- `b15_upgrade_accept.py` 的 `panel_evidence` 会检查 `panel_free/bot_only/clean` 和 N>=320（[b15_upgrade_accept.py:253-L264](../../scripts/b15_upgrade_accept.py#L253-L264)）。

但仍有两个问题：

1. **设计里的 A arm 命令仍会退出 2**：`scripts/b15_comp_eval_human.py:150-L154` 要求 `w>0` 必须给 `--upgrade-bias-tempo-curve` 或 `--manifest`；设计 §10 #6 的命令两者都没给。实测：
   ```text
   [b15-human][error] upgrade bias w>0 需要 --upgrade-bias-tempo-curve
   或 --manifest（含 tempo_curve）；否则 bias 会被保守关闭
   EXIT:2
   ```
   加上 `--manifest artifacts/b15_replay_v5/manifest.json` 后能过这个 guard（随后因本机 torch 不可用停在 quality_monitor，属环境问题）。所以**要么改设计命令加 `--manifest`，要么改代码默认从活动 manifest 取 tempo 曲线**。
2. **没有真实面板**：`runs/b15_accept/` 下没有 `free_base.json` / `free_upbias.json`，所以 A3–A6 仍是 `insufficient`；A1/A2 仅有单测。A 项不能签“通过”。

**判定：代码链 PASS；A3–A6 证据 FAIL/PENDING。** 这不阻止“数据修复后启动训练”，但阻止在 behavior gate 中把 `upgrade_bias_w=0.5` 当作已验证。

### 1.8 v5 engine 320：**通过（等价绑定 + 抽检）**

`artifacts/b15_replay_v5/validate.json`：

```text
ok = true
engine.episodes = 320
engine.verified_episodes = 320
engine.skipped_no_state_episodes = 0
engine.binding.reuse.n_reports = 320
engine.binding.reuse.n_reused_ok = 320
engine.binding.reuse.content_binding.equal = true
engine.binding.reuse.content_binding.n_episodes = 320
engine.binding.sampled_replay = {indices: 12 个分位点, n_requested: 12, n_replayed: 12}
```

- 308 条是 v4 报告的复用：`_replay_content_binding` 去掉 `split` 与 `source.original_split` 后逐局 canonical 比对，v4/v5 hash 相等（[b15_replay_validate.py:449-L507](../../scripts/b15_replay_validate.py#L449-L507)）；每个复用报告的 `verified_steps` 都与 v5 的 `n_steps_by_episode` 对齐。
- 12 条是在 v5 replay 上由当前引擎真实抽样重放（[b15_replay_validate.py:657-L684](../../scripts/b15_replay_validate.py#L657-L684)）。
- manifest 的 `engine_report_binding.report_sha256` 与 `validate.json` 实际 sha 一致；`replay_sha256` 与 29 GB replay 实际 sha 一致；binding 指向 v5 report，不再只指 v4。
- `validate.json` 的 `stats.splits = {train:253, val:37, test:30}`、`invalid_episodes=0`、`ban_hits=0`。

**判定：PASS。** 这是 V5 允许的“完整内容 hash 绑定”路径；不是 320 条都直接在 v5 上重放，但 320 条都有内容等价的引擎证据 + 12 条 v5 抽检，足以作为放行证据。

---

## 2. Blocking / 待修清单

### F1（P1，数据）：active comp20 没有目标样本

**证据**

- `artifacts/b15_replay_v5/manifest.json`：`samples.comp="25"`，`comps["20"].samples_n_total=null`，`comps["19"].samples_n_total=null`。
- `comp25` 是 `needs_offer_capture`，`coverage_lineup=0.833333`，缺 `456 永恒召唤者 T5`；它的 13,235 条 samples 对训练不可用。
- `TargetSampleDataset.from_manifest(comp=25)` 被 `candidate_status` 拒绝；`comp=20` 因无行被“没有满足样本”拒绝。
- `python scripts/run_comp_curriculum.py ... --dry-run` 返回 `status=insufficient`，warnings 明确写 `manifest.samples.comp='25' != active='20'` 和 `data_gate_v2=insufficient`。

**修复**

为 active comp20 重建 samples（最好提供 `--samples-only`，直接读现有 v5 replay，避免重写/重验 29 GB）：

- 写 `samples.jsonl` / `samples_shard.npz` / `samples_steps.jsonl`；
- 更新 `manifest.samples.comp="20"`、file/shard/steps sha；
- 写 `comps["20"].samples_n_total/samples_n_offer_take/samples_n_preference/samples_n_lineup_frame`；
- 保留 comp25 的 samples 仅作历史，不要把它当 active 的样本。

只读复算给出的 comp20 预期：`8259 / 45 / 690 / 21`，`data_gate_v2` 可通过。**在写盘前，不要用“325/455”之类的旧口径替代。**

### F2（P1，启动）：launcher 没有 activate

**证据**

- `CurriculumState.plan` 只把状态设为 `replay_ready`，不会进入 `active_bootstrap`（[comp_curriculum.py:1114-L1172](../../hsbg/az/train/comp_curriculum.py#L1114-L1172)）。
- `CurriculumState.activate` 支持 `allow_feasible_seed=True`（[comp_curriculum.py:1174-L1218](../../hsbg/az/train/comp_curriculum.py#L1174-L1218)），但**全仓库没有生产代码调用它**；`run_comp_curriculum.py` 只 `st.save(...)`，没有 `st.activate(...)`。
- `train_entity_sync.py:3526-L3530` 明确要求 `curriculum.state ∈ {active_bootstrap, active_mixed, active_free_consolidate}`；`replay_ready` 会被拒绝。

我把 comp20 的 sample 统计临时注入内存 manifest（不写盘）后，`run_comp_curriculum.resolve` 返回 `status=ready`，但 `state` 仍是 `replay_ready`，`train_entity_sync` 允许状态为 `False`：

```text
status ready
state_returned replay_ready
state_after replay_ready
train allows state? False
```

**修复**

- 在 `run_comp_curriculum` 的 `--execute` 路径（或显式 `--activate` 子命令）调用 `st.activate(active, comps=..., allow_feasible_seed=True)`，再保存 state；
- 或让 train 入口接受 `replay_ready` + 一个显式 `activated_by=lead` 证据，但不能静默放宽；
- 加一个端到端测试：`build -> plan -> resolve -> train_entity_sync 状态检查` 必须能走到训练前缀，而不是在 3526 行才崩。

### F3（P1，provenance）：digest 路径不能证明 executed 标签等于源 action

**证据**

- `from_manifest` 不传 `source_replay` / `expected_source_sha`（[target_samples.py:866-L872](../../hsbg/az/train/target_samples.py#L866-L872)）。
- `samples_steps.jsonl` 只有 episode/step/sha/pre_state，没有源 `action`。
- 临时反例：把 executed 的 `label_action` 从 30 改成同 mask 合法的 31，保留 sha，更新 samples sha 后仍成功装载（`n=13235`）；把 `source_sha256` 改成全 `f` 也仍装载且 `provenance_verified=True`。
- 说明：**当前 artifact 是诚实的**；这是训练入口的 fail-closed 缺口，不是已发现伪造。

**修复**

- digest 侧车增加源 `action`（以及 preference 的 `target_code/target_slot/channel`），loader 逐条比对；
- 或 `from_manifest` 显式传 `source_replay`，在装载时校验 `view.action == label_action`、preference 两侧动作与目标卡一致；
- 将 `source_sha256` 与 manifest/episode source sha 绑定；`provenance` 的 build/rules/catalog/layout hash 至少与 manifest.version 比对；
- 加“合法但错误动作”反例测试。

### F4（P2，A 项证据）：free + upgrade bias 的正式命令仍未跑通

- 设计 §10 #6 的 `free_upbias` 命令缺 `--manifest`（或 tempo curve），实测直接 exit 2。
- `runs/b15_accept` 没有两块面板，A3–A6 = insufficient。
- 修复：更新设计/转发命令加 `--manifest artifacts/b15_replay_v5/manifest.json`，再在 Lead 授权下跑 320 局两块 clean/free/bot-only 面板；否则 A 项不能签。

### F5（P3，非 blocking）

- `version_lock.AGENTS_BASELINE` 仍是历史 `37.0.0.255790`，`README.md` 仍写 255790；`matches_agents_doc=false`，但 `actual_game_version=37.0.2.256589`、`conflict=false`，运行时正确。修文档/常量即可。
- `target_reward_comp` 与 active 没有入口强绑定；直接 CLI 仍可错配。
- λ>0 时基线 q10 仍为空；若要用 `F` 防堆 1 星卡，需提供冻结基线。
- `sample_stats.n_episodes_with_target_offer` 实际统计的是“有样本的 episode 数”（comp20 复算为 253，而 coverage 的真实目标可选局是 86）；字段名有歧义，gate 读的是 comp 的 coverage 字段，不受影响，但日志容易误读。

---

## 3. 实际 feasible 与 engine_verified

### 3.1 实际 feasible

```text
feasible = 2
  - 20 野猪人-抉择：coverage_lineup=1.0，n_episodes_with_target_offer=86，n_offer_take=45
  - 19 鱼人-烈毒搅局：coverage_lineup=1.0，n_episodes_with_target_offer=43，n_offer_take=19
needs_offer_capture = 23
spec_blocker = 0
missing_distinct = 21
missing_instances = 48
```

`comp25` 不再是 feasible/active：`coverage_lineup=0.833333`，train 缺 `456 永恒召唤者 T5`。它仍出现在课程 `order` 中（作为后续 needs_capture 候选），但 `plan/ready` 不会把它当 eligible；这不等于“仍可训练”。

### 3.2 engine_verified

```text
engine_verified = 320 / 320
  - 308：v4 引擎报告 + v5/v4 canonical 内容 hash 相等后复用
  - 12：v5 replay 上当前引擎分位抽样重放
  - validate.json ok=true；invalid=0；ban_hits=0；splits=253/37/30
  - manifest.engine_report_binding.report_sha256 / replay_sha256 均与文件一致
```

**不是**“v5 replay 逐条 320 条全部重新跑引擎”，但按 V5 允许的“完整内容 hash 绑定”路径，320 条都有可审计的引擎证据；抽检 12 条进一步覆盖 v5 实际文件。

---

## 4. 是否允许启动训练

**当前不允许（NO-GO）。**

原因不是“算法方向”而是三个硬条件未满足：

1. **数据门**：active comp20 没有 samples，`samples_n_total=null`，`data_gate_v2=insufficient`；manifest 仍把 comp25 的 samples 当全局 `samples` 块。
2. **状态机**：`run_comp_curriculum` 即使算出 `status=ready`，state 仍是 `replay_ready`；`train_entity_sync.py:3526` 会拒绝。没有生产代码调用 `activate`。
3. **provenance**：训练入口的 digest 路径不能拒绝“合法但错误”的 executed 标签，也不能绑定 source sha；虽然当前 artifact 未伪造，但 fail-closed 要求未满足。

A3–A6 面板缺失是第四个问题，但它主要影响 behavior gate / `upgrade_bias_w=0.5` 的签收，不是“能否起第一段 BC”的唯一前置；不过按设计 §10，Lead 应把它作为并行验收项。

### 4.1 修复顺序（最小）

```text
1) F1：为 comp20 重建 samples（推荐 --samples-only）+ 更新 manifest samples 块/comp20 统计
2) F2：run_comp_curriculum 在 execute 路径调用 activate（或加 --activate），并加端到端测试
3) F3：digest 增加源 action / 绑定 source sha；加“合法错标”反例测试
4) 重新跑 run_comp_curriculum --dry-run，确认：
   status=ready, state=active_bootstrap, active_comp=20,
   replay_data.samples.comp=20, gate_preview.data.status=pass
5) 再由 Lead 授权 --execute
```

### 4.2 修复后的最小命令（当前不要执行）

```bash
# 先确认 comp20 samples 已写入 manifest，且 state=active_bootstrap
python scripts/run_comp_curriculum.py \
  --manifest artifacts/b15_replay_v5/manifest.json \
  --state artifacts/b15_replay_v5/curriculum_state.json \
  --checkpoint "$CK" \
  --minutes 30 --seed-base 730000 --dry-run

# 审阅 resolved.json：status=ready、active_comp=20、samples.comp=20、target 模式
# Lead 明确批准后：
python scripts/run_comp_curriculum.py \
  --manifest artifacts/b15_replay_v5/manifest.json \
  --state artifacts/b15_replay_v5/curriculum_state.json \
  --checkpoint "$CK" \
  --minutes 30 --seed-base 730000 \
  --execute --i-have-lead-approval
```

`$CK` 必须是 clean、free、与 manifest/spec/seed 绑定的起点；没有 checkpoint 时 `run_comp_curriculum` 会警告，不能当作正式训练。

---

## 5. 测试与限制

通过的定向测试（10 个文件）：

```text
129 passed, 5 skipped
```

包括：

```text
tests/test_b15_target_samples.py
tests/test_target_reward.py
tests/test_b15_curriculum_v2.py
tests/test_b15_free_eval.py
tests/test_b15_build_v5.py
tests/test_observed_offers.py
tests/test_b15_coverage_binding.py
tests/test_b15_replay.py
tests/test_b15_blocking_fixes.py
tests/test_upgrade_bias_accept.py
```

5 个 skip 均因本机 `torch` 不可用（`libcublasLt.so.*[0-9]` 缺失）；这同时意味着：

- `target_replay_bc_step` 的真实 torch 前向/偏好损失没有在本机跑过端到端；
- `tests/test_b15_final_fixes.py` 中两个 torch 用例在本机报 `libcublasLt` 环境错误，不是代码判定依据；
- A3–A6 的 320 局面板未运行（环境 + 无 checkpoint/Lead 授权）。

只读复算产物只在 `/tmp/b15_review_v6_cov`、`/tmp/b15_review_v6_bad*`，没有写入 `artifacts/` 或训练目录。

---

## 6. 最终判定

**PASS_WITH_FIXES（当前 NO-GO，不训练）。**

- requirement 1（真实 feasible / comp25 移除）：**PASS**。feasible=2（20、19），missing distinct=21、instances=48，comp25 缺 456。
- requirement 2（loader feasible_seed/流式/不泄漏）：**PASS**（raw 仍有 29 GB 双扫成本）。
- requirement 3（target samples/preference 接入）：**代码 PASS；实际数据 FAIL**。active 20 没有 samples，comp25 的 samples 不可训练。
- requirement 4（provenance fail-closed）：**部分 PASS**。非法标签已拒绝；合法错标/source sha 未绑定，仍是 P1 缺口。
- requirement 5（gate v2）：**PASS**。真实 runner 传 v2；comp20 当前因 samples 缺失正确报 insufficient。
- requirement 6（reward code 集合）：**PASS**。duplicate code 不再抬高 h/a/l。
- requirement 7（free + upgrade bias）：**代码链 PASS；A3–A6 证据 FAIL/PENDING**；设计命令仍缺 `--manifest`。
- requirement 8（v5 engine 320）：**PASS**（308 内容绑定复用 + 12 v5 抽检）。

**给 Lead 的一句话：** 方向已对，V5 的大部分 blocker 已修；先把 comp20 的 samples 写进 manifest、把 `activate` 接进 launcher、把 digest 的源 action 绑定补上，再 dry-run 到 `status=ready/state=active_bootstrap`，才允许 `--execute`。当前 320 engine 证据和 feasible=2 已够硬，但训练入口仍差最后三块。
