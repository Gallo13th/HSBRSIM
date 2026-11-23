# B15 升本 bias / replay 课程终审

**结论：FAIL。禁止据此启动正式课程训练。**

审阅日期：2026-11-16。基线 HEAD `95cc111`，审阅的是远端工作树的未提交实现；未修改实现、未启动训练、未运行评测对局。依据：[设计](<B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM.md>)、[用户 Brief](<B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM_BRIEF.md>)。本结论不是“数据不足所以失败”，而是可执行路径存在崩溃、数据泄漏、假通过和协议缺口。

## 1. 五项终审摘要

|检查项|结论|
|---|---|
|升本是真 soft、free 自然升本、健康/经济 guard|公式是有限加性 bias，未重写 mask；但历史 guard 有实质 bug，正常早期经济路径可能导致全局永远 missing_history；大伤害只挡住一次调用。没有 free 学会升本的证据。|
|历史实际 shop/选择与 comp 可行性|库存没有直接把卡池当购买证据，空 shop 保留 unknown 是对的；但 builder 将未经引擎验证的自报数据升级成 replayable，以盘面结构冒充成功，没有购买/选择合法路径与 payoff 完成证明。|
|逐 comp、gate、防遗忘、现有入口|入口 flags 已接，但 BC 会 ImportError；target-comp/state 只记录不执行约束；训练加载全部 split、全部 comp；gate 可用小样本假通过，第一套无旧 comp 又无法正常通过防遗忘门。|
|训练/评测 ban、Orb 修复|Rust trinket_eligible ban 修复保留且当前二进制与源码匹配；Greater Orb 调用该过滤器。新入口设置 ban 不等于全路径强校验，空 ban、恢复状态污染、free 继承硬购买规则仍有漏洞。|
|测试/dry-run|定向测试实际 49 passed / 1 failed；测试未覆盖主要集成条件。dry-run 只是打印命令，不是课程配置或端到端安全验收。|

## 2. 必须修复的 blocking 问题

### B1 — replay BC 第一笔有效更新即崩溃

位置：[comp_replay.py:646–653](<../../hsbg/az/train/comp_replay.py#L646-L653>)。

`replay_bc_loss` 无条件从 entity_model 导入不存在的 `forward_model`，即使传入 `forward=` 也先失败。定向单测已复现 `ImportError`。修复为正确现有 forward 接口/按需导入，并做真实模型、真实 trainer 的小型 loss/update 测试（不是长训练）。

### B2 — 训练直接泄漏 val/test，且不是逐 comp replay

位置：[train_entity_sync.py:3443–3465](<../../scripts/train_entity_sync.py#L3443-L3465>)、[comp_replay.py:454–535](<../../hsbg/az/train/comp_replay.py#L454-L535>)、[train_entity_sync.py:4357–4375](<../../scripts/train_entity_sync.py#L4357-L4375>)。

调用 `ReplayDataset.from_manifest(_rep_manifest)` 没传 `split="train"`，默认接收 train/val/test/evaluation；`replay_target_comp` 仅打印和写 stats，不过滤数据。`replay_min_quality` 被放入 config，却没传给 loader。`curriculum_state` 也只写路径，不读取/执行 gate、预算、回退。没有当前50%/已掌握30%/通用20%的 sampler。

必须：加载前统一严格验证；训练只收 train；同原局/分叉/座位严格分组；按 active comp 和 mastered 状态构造采样；失败轨迹不能一概正向 BC。回退必须真的恢复 model、optimizer、RNG 和课程状态，不能仅保存路径。

### B3 — guard 历史采集时机错误：既可能完全无效，又会放过大伤害后的第二次决策

位置：[upgrade_action_bias.py:558–630](<../../hsbg/az/train/upgrade_action_bias.py#L558-L630>)。

历史写入位于合法升级、回合、预留金、盘面等 guard **之后**。t1 被 turn_window 拒绝，t2 常因升级后不足3金拒绝；到 t3+ 没有历史时直接返回 missing_history，返回前仍不写历史，之后永远不能自愈。另一个方向：跨回合检测到10伤时先把 `_last` 更新到本回合生命，再返回 damage_stop；同回合下一次调用 `dm=0`，恢复鼓励升级。

实际无训练探针输出：

```text
natural_history: t1 turn_window; t2 reserve_gold; t3 reserve_gold; t6 missing_history
damage: t2 hp40 zero_factor; t6 hp30 damage_stop; t6 hp30 applied(b=0.125)
```

必须独立观察每座每回合生命（无论升级合法与否），缓存整回合的上次战斗失血；未知不能假定0；补真实 serial/lockstep 生命周期测试。另 `_turn/_tier` 在 finite 检查前 `int(round(...))`，NaN 会抛异常；应先验证再转换。`note_action` 在决定动作而不是引擎 accepted 后计数，也要改成真实执行 hook。

### B4 — replayable / clean / executed 证明不足，校验器 fail-open

位置：[b15_build_comp_replay.py:186–233](<../../scripts/b15_build_comp_replay.py#L186-L233>)、[comp_replay.py:146–247](<../../hsbg/az/train/comp_replay.py#L146-L247>)、[b15_replay_validate.py:45–102](<../../scripts/b15_replay_validate.py#L45-L102>)、[b15_replay_validate.py:193–205](<../../scripts/b15_replay_validate.py#L193-L205>)。

- 缺 executed/accepted 被补 True；仅有 pre_state_hash 或 state_json 字段就推断 trajectory_replayable；不验证其内容、完整链、引擎 mask/obs 一致性。
- build 只在双方提供时比对；catalog/layout/rules hash、终局完整性、原始 split 没有强校验。
- validator 没有要求 accepted=True、cards 完整/有限值；资源字段缺失仅跳过。训练 loader 更不调用完整 validator，不验证 clean/ban。
- 引擎验证参数 `ban_ids` 未用于检查实际 restored rules 或中间状态；缺 state 的全部步骤可返回 `ok=True, verified_steps=0, skipped_no_state=1`（实际复现）。主程序也允许这些 skipped 不构成失败。

必须对所有训练来源 fail-closed；unknown 保留 unknown；强质量标签由引擎验证报告生成而非输入自报；缺完整链只能降级，不能通过 replay-ready/晋级。检查 action 范围再索引 mask，拒绝负 action 和越界。提供当前引擎 pre/apply/post 捕获 hook；本次 collector diff 只有 meta 更新，尚未交付可补采的逐步 replay 捕获链。

### B5 — comp 可行性把盘面当轨迹，结构当 payoff，sustained 判定不成立

位置：[b15_build_comp_replay.py:353–428](<../../scripts/b15_build_comp_replay.py#L353-L428>)、[b15_build_comp_replay.py:496–578](<../../scripts/b15_build_comp_replay.py#L496-L578>)。

`success=structural`；只要某时刻 keep>=3、曾出现 amp、最后 beneficiary 达标，加一个弱 sustained 条件即可成功。未要求实际购买/选择机会、accepted 完整路径、payoff/requires 事件；可无一次 buy 就计成功。eligible 只看 shop 集合且包括 amps/loop，不检查对应 mask、费用、选择类型。sustained 实际只要求某个 t>=12 keep>=2 + 曾到t15，不要求两帧保持；早死只在 `turn>=15 && hp<=0` 才记录，缺 health 也默认 alive。golden/base 未 canonical 去重；不同时间的结构条件可拼成虚假成功。随后据这些成功数写 replay_ready，并自报 illegal=0/ban_hits=0/complete_rate=1。

必须让 structural_pass 与 strict_success 分离，严格成功需要同局完整合法事件链、真实生存到15、至少两帧保持、payoff；机会与成功计数按独立大厅，而非拼接/重复 episode。unknown 编码不应只加 uncertainty 后照常 ready。

### B6 — gate 和状态机不具备晋级安全性

位置：[comp_curriculum.py:162–235](<../../hsbg/az/train/comp_curriculum.py#L162-L235>)、[comp_curriculum.py:349–405](<../../hsbg/az/train/comp_curriculum.py#L349-L405>)、[b15_replay_curriculum.py:181–195](<../../scripts/b15_replay_curriculum.py#L181-L195>)。

- behavior_gate 不检查320大厅、bot-only、t15、clean、严格事件证据；20局/20成功就 pass（实测）。
- stability_gate 不核对两份独立 seed 面板及 checkpoint/hash，只看四个传入标量。
- forgetting_gate `n=0` 也可 pass（实测）；无 probes 一律 insufficient，首套没有 mastered comp 时反而永远卡住；也不核对所有 mastered 都有 probe。
- plan 可改写 active；activate 不要求上一套过 gate；allow_next 可从含 feasible_seed/needs_capture 的 order 激活未 ready 项。
- gate-input 的 comp 可与 active_comp 不同，却把结果记到 active 上。

必须绑定 active/spec/checkpoint/seed/数据验证报告；缺证据不得晋级；首套明确“无旧 comp”例外；所有旧 comp probe 覆盖、N和区间检查；禁止越过失败套切下一套。专项 gate 还缺 baseline tier5>=90% 时不降>2pp分支。

### B7 — free 与 ban 并非不可绕过的协议

位置：[b15_comp_eval_human.py:85–133](<../../scripts/b15_comp_eval_human.py#L85-L133>)、[ppo.py:3987–4001](<../../hsbg/az/train/ppo.py#L3987-L4001>)、[comp_buy.py:129–133](<../../hsbg/az/train/comp_buy.py#L129-L133>)、[train_block_clean.sh:227](<../../scripts/train_block_clean.sh#L227>)、[run_comp_curriculum.py:81–83](<../../scripts/run_comp_curriculum.py#L81-L83>)。

free 只清 force、comp W/keep、upgrade W，没清 `HSBRSIM_COMP_BUY_BIAS`。CompBuyBias 的 config=0 会回退 env，因此带该环境时 free 仍可能硬改 mask；升级 w=0 又不会触发新冲突检查。`--ban-trinkets ''` 或继承空 ban 可绕过脚本的非空条件检查；require-clean 校验的是用户输入 ban 而非固定必禁 ID。课程 launcher 则静默把 ban 添加到 manifest 派生配置，不能证明旧数据 clean。clean block 没有 ban fail-fast，且硬编码 move_guard=1，不是设计的 free 尾段。

必须新 profile 统一 resolved config：显式0优先于 env，free 清除全部行为改写；必禁 ID 使用常量且空/缺失报错；逐局核验 actual rules、offer/grant、restore/注入和中间持有。旧 profile 兼容与新 profile 安全要分开，不能为兼容让新入口 fail-open。

**已确认的正面证据**：[flow.rs:760–778](<../../rust/crates/hsbg-engine/src/flow.rs#L760-L778>) 保留 trinket_eligible ban；[trinkets.rs:251–270](<../../rust/crates/hsbg-engine/src/content/trinkets.rs#L251-L270>) Greater Orb 使用此过滤器。运行 `build_is_current()` 为 True。未发现该既有 Orb 修复被撤销；但本次没有新的 offer+Orb+restore 动态回归证据，不能据此保证所有 ban 路径安全。

### B8 — free consolidation 和防遗忘优化约束未接通

位置：[run_comp_curriculum.py:84–186](<../../scripts/run_comp_curriculum.py#L84-L186>)、[train_entity_sync.py:4360–4375](<../../scripts/train_entity_sync.py#L4360-L4375>)、[comp_replay.py:711–730](<../../hsbg/az/train/comp_replay.py#L711-L730>)。

progress 只由 launcher 一次性给定；w降为0时 comp W/keep 默认仍是0.5/0.2，不是全free。训练中没有按每套新增 decisions 自动推进阶段；BC progress 取全局 cum_decisions/stop，恢复大历史 checkpoint 会错过本套 warmup。独立 BC optimizer.step 没有 anchor/KL 停更保护；按 episode 均衡抽样后再次乘每step权重，长局被二次降权。独立 Adam 更新的梯度 clip 不能证明参数更新量只有 PPO 的10%。aux 仅警告不产生梯度。

必须至少实现分阶段预算/全free尾段、正确本套进度、旧comp采样、BC后的 anchor/KL约束和真实回退；不支持的非零 aux 应 fail-fast。不能把这些标成已经实现的防遗忘。

### B9 — 版本基线实际与设计/仓库指南不一致，跨版本过滤尚未可靠

位置：[common.py:26](<../../hsbg/az/train/common.py#L26>)、[b15_build_comp_replay.py:186–188](<../../scripts/b15_build_comp_replay.py#L186-L188>)、[b15_build_comp_replay.py:595–600](<../../scripts/b15_build_comp_replay.py#L595-L600>)。

实际 `hsbg_engine.data_info()` 返回 **37.0.2.256589 / rules 37.0.2 / 3983 cards**，不是设计及 AGENTS 指定的37.0.0.255790；不是本次新代码造成，但必须由 Lead 明确授权实际基线并统一 catalog/build/layout/rules 锁。不能继续按255790验收。tempo 构建只排除字符串 test，val/evaluation 仍被拟合并写 split=train；也必须修复为仅 clean train。

## 3. 测试与 dry-run 实证

运行环境：远端仓库，Python `/home/data/users/gaoletian/.conda/envs/hiermolgen/bin/python`。

```bash
python -m pytest tests/test_upgrade_action_bias.py tests/test_b15_replay.py \
  tests/test_b15_curriculum.py tests/test_b15_free_eval.py \
  tests/test_b15_comp_review.py -q
# 50 collected：49 passed，1 failed
# test_replay_bc_loss_and_step -> comp_replay.py:651 ImportError
```

[升本测试](<../../tests/test_upgrade_bias.py>) 主要是纯组件公式/guard与字段往返，多个用例直接传 damage=0，掩盖了正常采集不传 damage 时的历史 bug；所谓 NaN 测试实际上只测 shape。w0测试没有对比旧策略采样/RNG序列；缺 serial/lockstep 一致、真实 PPO ratio=1、温度/标准化、SHM完整往返测试。

[free 测试](<../../tests/test_b15_free_eval.py>) 测的是另一 launcher 的辅助函数，不是实际 free eval 子进程环境和 actor mask。未覆盖空 ban、env hard buy、Orb授予与 restore。gate 测试未覆盖小样本和错误 active 绑定；必须补反例而非仅“预制合法 dict 返回 pass”。

已执行 clean block dry-run：第一次因默认 OUT 非空拒绝（预期保护，不是训练失败）；改用全新 `/tmp/b15_astra_review_dryrun_20261116` 后 exit0、未训练。输出确有 `--upgrade-bias-w 0.5`，同时仍有 `--move-guard 1`、HB_SEATS=3、默认20M预算，无 tempo curve、无 replay manifest。这只证明 flag 透传，不证明新课程 resolved 安全。

现有 [manifest](<../../artifacts/b15_replay_v1/manifest.json>) 实际统计：captured=0、ready=0、feasible_seed=0、25套 observed_only、1396 evidence episodes、25套 encoding_uncertain，state=data_repair。**此处诚实停在数据修复是正确的，不能生成“现在可训练25套”命令。**

本审阅没有运行全量 pytest、verify_all 或 cargo release 全套；不将未运行的测试写成通过。

## 4. 非 blocking 建议（blocking 修完之后）

1. 默认关闭路径从代码看 `_ubias=None` 且不新增采样 RNG，方向正确；用固定模型/seed做新旧输出、record/meta、RNG完整对比再签字，不能只测纯组件返回 None。
2. 将 b_max<=1.5、总cap<=2.0 固化为安全上限；目前可同时调大两者，失去有限赔率护栏的产品含义。
3. serial/fast/lockstep 统一记录 raw/biased upgrade probability；现在 note_probabilities 只在非fast串行路径，free时不构造组件导致专项数据也缺。用独立无行为副作用的 observer。
4. 升级 bias+search mix/temperature 非1 的 PPO 口径应明确限制或补 ratio=1测试；字段形状错不能静默回退 None。搜索开启时不能把偏置采样当裸 PPO。
5. 库存 numeric+1 adapter 仍过于粗；review、obs、player_json 应各自版本化转换并保留原始 entity/slot，不按过滤后的列表索引猜购买卡。
6. 课程 launcher 默认 dry-run 仍会写 resolved 文件，且同时给 --dry-run 与 --execute 时应拒绝或优先 dry-run；实际 manifest 文件名应保留输入路径，不能重建为固定 manifest.json。

## 5. Lead 可执行命令及启动门槛

**当前只准执行以下测试/校验/dry-run；没有批准现在启动训练。**

```bash
cd /home/data/users/gaoletian/projects/HSBRSIM
PY=/home/data/users/gaoletian/.conda/envs/hiermolgen/bin/python

"$PY" -m pytest tests/test_upgrade_action_bias.py tests/test_b15_replay.py \
  tests/test_b15_curriculum.py tests/test_b15_free_eval.py tests/test_b15_comp_review.py -q

# 允许真实的空数据结论，不代表可训练。
"$PY" scripts/b15_replay_validate.py \
  --manifest artifacts/b15_replay_v1/manifest.json \
  --require-ban BG36_MagicItem_414 --require-clean --replay-engine --allow-empty
"$PY" scripts/b15_replay_curriculum.py \
  --manifest artifacts/b15_replay_v1/manifest.json --plan-only --require-ready
# 当前应非零：没有 replay_ready；不得把 --require-ready 删除来规避启动门。
```

**以下是全部 blocking 修复、版本锁确认、重新终审通过、获得真实 clean replay_ready 之后的训练命令模板，不是当前可用性承诺。** 使用现有入口 flags，先 dry-run。CK必须是独立clean free面板选出的模型；不凭旧最大strength挑选。首次明确 fresh optimizer（不传trainer-state）；续训由Lead给配对状态并确认 stop-at-decisions 是累计上限。

```bash
: "${CK:?Lead 必须指定已验证的 clean checkpoint}"
: "${REPLAY_MANIFEST:?指定修复后并通过引擎校验的 manifest}"
: "${CUR_STATE:?指定经 gate 管理的 active 课程状态}"
: "${NEW_OUT:?必须使用全新输出目录}"

HSBRSIM_BAN_TRINKETS=BG36_MagicItem_414 \
HSBRSIM_FORCE_UPGRADE=0 HSBRSIM_COMP_BUY_BIAS=0 \
HSBRSIM_COMP_PLAN_MODE=soft HSBRSIM_COMP_PLAN_W=0.5 \
"$PY" scripts/run_comp_curriculum.py \
  --manifest "$REPLAY_MANIFEST" --state "$CUR_STATE" \
  --checkpoint "$CK" --out "$NEW_OUT" --progress 0 \
  --stop-decisions 250000 --minutes 30 --games 384 --dry-run

# 仅在上述门全部满足且 Lead 再次批准后，将 --dry-run 替换为：
# --execute --i-have-lead-approval
# 每0.25M停评；本套最大2M；不能凭 --progress 手动跳过失败gate。
# free尾段必须同时 --progress 0.75 --comp-plan-w 0 --comp-plan-keep-w 0，
# 且修复后的入口应自动保证所有其它 bias/guard/override=0。
```

修复后需再跑真实模型 loss/梯度集成测试、serial/lockstep+SHM、配置负向测试、两组独立 free 面板和 ban 回归；训练是否自然升本及健康/rank非劣必须由这些结果回答，不能由 soft 公式或单测推断。
