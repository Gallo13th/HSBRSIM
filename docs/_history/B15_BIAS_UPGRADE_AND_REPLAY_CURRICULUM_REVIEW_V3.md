# B15 第三轮终审（B2–B8）

**结论：FAIL。禁止启动训练。**

审阅日期：2026-11-16。已读取 V2、[设计](B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM.md)、[Brief](B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM_BRIEF.md)、本轮代码/测试及 `artifacts/b15_capture_pilot*`、`artifacts/b15_replay_v3`。本轮只做只读核验和定向测试，**未启动训练**。

## 1. 总结与数据结论

- **真实 capture 不是约 320 局，而是 16 episodes / 16 groups**：`b15_capture_pilot`、`v2`、`v3` 的 `captures.jsonl` 各为 16 行（v3 文件约 1.23GB），不是 320。v3 重放产物 `replays.jsonl` 也只有 16 episodes、16 groups、3629 steps，且全部 split=train。
- v3 的 `validate.json` 报告 `engine.verified_episodes=16`、`stats.episodes=16`、`valid_episodes=16`、`skipped_no_state=0`、`ban_hits=0`。这证明的是这 16 条派生 replay 的逐条引擎 state/obs/cards/mask/action 校验，不是 320 局证据。
- capture 原始记录的 `clean_verified` 全部为 **False**；这是正确的 capture fail-closed 行为（`hsbg/az/train/replay_capture.py:11-14,225-243`）。builder/validator 派生的 16 条才标 `clean_verified=true`，来源为引擎报告；因此“clean 有证据”只对 16 条成立，不能扩大成 320 局。
- manifest 的 25 套 comp 全部 `needs_capture`，`replay_ready=0`；`curriculum.state=data_repair`、`active_comp` 为空。**真实 replay_ready 数：0 套；可训练 replay episode：0。**
- 当前 `validate.json` 确认运行时为 `37.0.2.256589`，但同时明确 `agents_baseline=37.0.0.255790`、`conflict=true`。虽然产物含 Lead 授权说明及 catalog/rules/layout hash，本报告不替 Lead 重新授权；版本锁只有在该授权记录被纳入正式基线文档后才可视为闭环。

定向回归：

```text
112 passed
python -m pytest tests/test_upgrade_action_bias.py tests/test_upgrade_bias.py \
 tests/test_b15_replay.py tests/test_comp_replay.py tests/test_b15_curriculum.py \
 tests/test_b15_free_eval.py tests/test_b15_comp_review.py \
 tests/test_b15_blocking_fixes.py -q
```

全绿不能抵销以下数据量、gate 和真实生命周期 blocker。

## 2. 逐条核验

### B2 split / target / curriculum：仍 blocking

已修复的部分：训练入口现在要求 target 与 `curriculum.active_comp` 一致，状态必须为 `active_*`，并拒绝 mastered/无 active（`scripts/train_entity_sync.py:3485-3505`）；loader 也拒绝原始 evaluation/test 伪装成 train/val（`hsbg/az/train/comp_replay.py:714-736`），target comp 必须为 replay_ready（`hsbg/az/train/comp_replay.py:663-668`）。plan/activate 不再重复清同一套预算（`hsbg/az/train/comp_curriculum.py:837-865,882-900`）。

仍 blocking：

- 当前 manifest 只有 16 个 train group，**没有 train/val/test 分组证据**（v3 validate：train=16,val=0,test=0），不能满足设计要求的 80/10/10 group split、独立 validation/test 和 gate 数据要求。
- 训练 loader 的正向 BC 仍以 episode 自报 outcome 为入口（`_episode_outcome`：`hsbg/az/train/comp_replay.py:209-219`）；后续要求严格成功、完整链和 target/source 绑定，当前仅 16 条且没有任何 comp 成功证据。
- `CurriculumState.plan()` 在 active 为空时仍可从 ready 列表选择第一套（`hsbg/az/train/comp_curriculum.py:826-866`）；本 manifest 无 ready，因此落到 `data_repair` 是正确结果，但不能把这段状态机本身当作已通过课程 gate 的证据。
- capture 是单座 learner steps，`hall_actions_recorded=false`、`hall_chain_complete=false`（`hsbg/az/train/replay_capture.py:353-355`）；不能证明全大厅连续 replay，也不能用于 trajectory_replayable 级训练。

**B2 结论：FAIL/blocking。**

### B3 guard 生命周期：代码单测修复有效，但真实生命周期证据不足

`observe_health()` 已把生命观察置于 guard 之前，并在同回合重复观测时不伪造 damage=0（`hsbg/az/train/upgrade_action_bias.py:567-617`）；本轮定向测试通过。V2 的 `unknown_second -> applied` 反例已关闭。

仍 blocking：未见真实 serial/lockstep、多座、招募回血/扣血、中途首见回合和恢复路径的 capture 证据；当前 pilot 只有 learner replay，不能证明 guard 的跨回合生命周期在实际采集管线中正确。B3 可视为实现层部分修复，不能作为训练放行依据。

### B4 fail-closed validator / capture：部分修复，仍 blocking

正面：capture 明确 pre/apply/post；pre shop/features/cards/mask来自同一观测，`accepted` 为严格 bool，capture 自报 clean=False（`hsbg/az/train/replay_capture.py:5-14,198-320`）。引擎 verifier 对带 state 的 v3 逐步比较 features/cards/mask、action、pre/post hash、rules ban、资源和视图（`scripts/b15_replay_validate.py:101-137,181-265`），v3 16/16 报告通过。

仍 blocking：

- 数量只有 16，不是要求的 320；缺少独立真实 capture→build→validate→loader 的 320 局集成回归。
- 验证是每个 learner step 的独立 state restore；capture 明确没有全大厅动作链（`replay_capture.py:344-355`），不能证明跨 bot/战斗/seat 的全局连续性。
- `validate_episode()` 对 mask 先允许字符串值，再用 `np.asarray(..., dtype=bool)` 判断（`hsbg/az/train/comp_replay.py:321-337`）；字符串 `"0"` 会转成 truthy，违反“mask fail-closed”的严格 0/1 语义。当前 v3 数据为 bool，不能掩盖 validator 的输入漏洞。
- 引擎验证器 `game.view()` 异常仍被吞掉（`scripts/b15_replay_validate.py:217-229`），视图无法读取时不是 fail-closed；这与设计要求“缺证据拒绝”不符。
- v3 通过只证明 engine state/obs/mask/action 一致，不证明 target comp 的 payoff、全局终局动作链或 320 局可训练成功。

**B4 结论：FAIL/blocking。**

### B5 strict_success：payoff 已非拼接，但当前没有任何 strict success

本轮正确删除了“买过目标且 beneficiary 达标即可替代 payoff”的 fallback；只认显式 `kind=payoff` 并绑定 comp/entity（`scripts/b15_build_comp_replay.py:599-619,663-690`），要求同局完成帧、t15 正生命、t12–15 两帧 keep、真实机会/购买、engine_verified。零 payoff 不再成功。

但是 v3 全部 16 条 `events=0`（replays 无 payoff events），且 manifest 25 套全部 needs_capture，故 **strict_success=0**。现有代码仍只按事件字段认 payoff，尚未证明事件由当前引擎机制生成并绑定 requires/目标机制；没有真实 strict_success 证据，不能晋级。

**B5 结论：FAIL/blocking；无 payoff 的 16 条不能进入 BC。**

### B6 gate / forgetting：逻辑护栏加强，但无 gate 证据且仍有可假通过面

正面：behavior gate 已要求 games≥320、success≤eligible≤games、free/bot-only/clean/t15/checkpoint/seed（`hsbg/az/train/comp_curriculum.py:240-295`）；stability 要求两个独立 seed panel、每个 panel 自己有 eligible/strict success 条件且 seed 不重叠（`298-357`）；forgetting 的 n=0、缺 CI、缺 probe、缺 mastered coverage 会 fail/insufficient（`360-426`）；跨报告 checkpoint/spec/seed 绑定也已加（`470-544`）。

仍 blocking：

- 没有两个 320-panel 的实际报告，当前真实行为面板为 0；不能声称 gate 通过。
- `forgetting_gate()` 在提供任意数值 CI 时只检查区间端点差，不验证 CI 是否来自真实冻结 seed/checkpoint/probe 报告内容；例如伪造的合法区间仍可使点估计 gate pass。跨报告字段绑定不是报告内容/文件 hash 绑定。
- 本轮 probe 真实 N=0；“无 mastered 首套例外”不能替代后续已 mastered comp 的真实 probe。
- 当前 curriculum state 为 data_repair，无 active，无 gate/last_gate 证据。

**B6 结论：FAIL/blocking。**

### B7 free / ban：配置清理与固定 ban 基本改善，但不能签全协议

`b15_comp_eval_human.py` 对显式空 ban 不再回退 env，`resolve_required_bans()` 强制固定 `BG36_MagicItem_414`（`scripts/b15_comp_eval_human.py:92-104`）；free profile 清 `COMP_BUY_BIAS`、force、rerank/ONLY 等（`scripts/b15_comp_eval_human.py:134-161`）；launcher resolved profile 明确 forced=0、comp_buy=0、move_guard=0、ban，并在 free tail 清 soft bias（`scripts/run_comp_curriculum.py:131-193,257-271`）。

仍 blocking：当前不是 320 局 clean free 面板；只有 16 条 learner capture，不能证明 offer/discover/grant/Orb/restore 全路径无污染。v3 的 16 条 `ban_hits=0` 是引擎 verifier 证据，但不等于完整 free eval gate。评测入口非 `--free` 分支仍保留旧 force 默认（`b15_comp_eval_human.py:142-145`），标签必须严格区分，不能把 W-off/旧模式结果混作 free。

**B7 结论：FAIL/blocking（实现改善，证据不足）。**

### B8 预算 / BC anchor / 回退：主要 plumbing 已修复，仍 blocking

正面：BC rejected step 会同时恢复 model 参数和 optimizer state（`hsbg/az/train/comp_replay.py:1141-1185`）；anchor forward 接收独立 model/anchor，不再把当前模型比较自身（`1047-1082`，调用 `scripts/train_entity_sync.py:4492-4510`）；NaN update 显式 fail-closed；课程预算按本套 `comp_decisions` 累计，free tail 自动清 bias（`scripts/run_comp_curriculum.py:120-155`）。rollback snapshot 保存 model/optimizer/Python/NumPy/torch/CUDA/RNG 并 hash 校验（`hsbg/az/train/comp_curriculum.py:570-731`）。aux 非零会 fail-fast，而不是假装有 aux（`scripts/train_entity_sync.py:3565-3570`）。

仍 blocking：

- `replay_bc_step()` 的 `_param_update_norm()` 对 NaN 参数差值使用平方和后 `max(0,total)`，实测可将 NaN 更新归零（本轮探针：`NaN norm 0.0`），因此 NaN 参数更新可能绕过预算检查；需先逐参数 finite 检查。
- gate 失败快照生命周期仍未有真实“gate fail→snapshot→restore→继续”的集成证据；仅有组件代码。
- 当前无可训练 replay、无 BC 更新、无真实 anchor KL/预算累计数据；不能以 plumbing 单测代替训练安全验收。
- 课程入口中的实际训练命令仅在 manifest active comp 为 replay_ready 时才返回 ready；本 manifest 状态为 data_repair，故当前不应启动。

**B8 结论：FAIL/blocking。**

## 3. Blocking 汇总

1. **320 局硬性数量未满足**：`artifacts/b15_replay_v3/validate.json:179-329,576-586` 只有 16 verified episodes/groups；pilot capture 只有 16 JSONL episode 行。
2. **0 replay_ready / 0 可训练 episode**：`artifacts/b15_replay_v3/validate.json:1-178` 的 25 comps 全为 needs_capture；`manifest.curriculum.state=data_repair`。
3. **strict_success=0 / payoff=0**：v3 replay 16 条无 events/payoff；不能晋级 BC。
4. **B4 fail-closed 漏洞**：`hsbg/az/train/comp_replay.py:321-337` mask 字符串转换不严格；`scripts/b15_replay_validate.py:217-229` view 异常吞掉。
5. **B6 真实 gate/probe 缺失**：没有两组 320 panel；forgetting 真实 N=0，CI/报告内容尚未绑定。
6. **B8 NaN 预算漏洞**：`hsbg/az/train/comp_replay.py:1047-1053,1161-1171`；探针证明 NaN norm 可为 0。
7. **B9 版本冲突仍需正式闭环**：`artifacts/b15_replay_v3/validate.json:588-603` 仍标 conflict=true；当前实现声称授权，但设计/AGENTS 历史基线仍不一致。

## 4. 是否允许训练

**不允许启动训练。** 当前不存在 replay_ready comp，也不存在可训练 capture；不能以 16 条 clean_verified 派生 replay、0 payoff 或 112 项单测全绿作为训练放行。

最小下一步（仅补采/校验，不启动训练）：先修正 mask 严格类型和 view 异常 fail-closed、修正 NaN update norm，然后用当前已授权运行时重新做 320 局真实 capture（不是复制/拼接），并在 manifest 中产生 train/val 分组；命令示例：

```bash
HSBRSIM_BAN_TRINKETS=BG36_MagicItem_414 \
python scripts/b15_replay_validate.py \
  --manifest artifacts/b15_replay_v3/manifest.json \
  --replay-engine --require-ban BG36_MagicItem_414 \
  --require-clean --out artifacts/b15_replay_v3/validate_after_fix.json
```

该命令**只读校验现有 16 条，不能制造 320 局，也不启动训练**；在补采完成前运行结果应保持非 ready。完成真实 320 局 capture→build→validate、至少 20 个独立 strict payoff 成功大厅、独立 val≥20，并通过新一轮终审后，才可讨论训练命令。
