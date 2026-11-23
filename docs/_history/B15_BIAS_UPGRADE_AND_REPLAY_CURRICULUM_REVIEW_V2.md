# B15 第二轮终审（B1–B9）

**结论：FAIL。禁止 Lead 启动课程训练。真实 replay_ready = 0 套；可训练 capture = 0 episode。**

2026-11-16；审阅远端工作树，HEAD `95cc111`。已读[第一轮报告](<B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM_REVIEW.md>)、[设计](<B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM.md>)、[Brief](<B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM_BRIEF.md>)及本轮实现/测试。本轮只运行定向测试、内存模型更新单测、反例探针和只读校验；**未启动训练、未采集或运行评测对局、未修改实现**。

## 1. 逐条结论

|项|结论|本轮实际改善与仍存问题|
|---|---|---|
|B1 BC 实际 update|原 blocker 已修复|forward 改从 ppo 惰性解析；真实 tiny 模型 + PPOTrainer optimizer 测试确实有非零参数更新。不是仅 mock loss。BC 的安全回退与 anchor 仍有 B8 blocker。|
|B2 split/target/curriculum|部分修复，仍 blocking|入口传 train、min_quality、target/mastered，并实例化 sampler；但原 evaluation 可以绕过默认质量校验进 train；active 不一致未拒绝；plan 仍能改 active/清预算；回退仅组件可用，生命周期不闭合。|
|B3 guard 生命周期|部分修复，仍 blocking|早期 guard 前观察生命、同回合大伤害缓存、NaN 转整数前检查、collector accepted 后 note 已修；但首见未知历史的第二次调用就变成 damage=0 并 applied。|
|B4 fail-closed validator/capture|未修完整，blocking|缺 state 零验证不再直接 pass，builder 默认调用引擎验证；但 loader 仍信自报，accepted=null 被接收，obs/mask 不与引擎逐项比较，实际 rules 未校验；capture pre/post 时序与 shop 来源仍错。|
|B5 strict_success|未修完整，blocking|字段已拆 structural/strict，增加 t15 正生命、两回合 keep、大厅计数；但 payoff 可以无事件通过，结构仍跨时点拼接，购买映射使用 post shop。|
|B6 gate/forgetting|部分修复，仍 blocking|20 games、n=0、缺旧 comp coverage、首套例外、不同 active、非 ready next 等增加保护；仍无真正跨报告绑定、两面板各自严格成功核验、probe CI/冻结 seeds，plan 可跳课。|
|B7 free/ban|部分修复，仍 blocking|free 清 COMP_BUY_BIAS，显式0压过env，入口固定必禁检查有效；但空CLI仍可回退env、loader可采用非固定ban、真实 restored rules/中间状态并未正确验证。|
|B8 预算/BC anchor|未修完整，blocking|记录本套 decisions、launcher free 尾段清 W/keep、参数更新量预算、非零aux fail-fast已加；训练中阶段不自动推进，BC anchor forward 可忽略 anchor，拒绝BC只回参数不回optimizer。|
|B9 版本冲突|未解决，blocking|有冲突说明/版本块，不再隐藏差异；但代码自行认可256589，无 Lead 基线授权和统一文档，hash不是实际 rules/build/layout 锁。现有manifest仍无version块。|

## 2. 未关闭的 blocking（可定位证据）

### B2 — 默认加载仍可泄漏原 evaluation；课程约束可绕过

- [comp_replay.py:243–252](<../../hsbg/az/train/comp_replay.py#L243-L252>) 仅 `require_trajectory=True` 才检查 original_split；[默认 loader:635–643](<../../hsbg/az/train/comp_replay.py#L635-L643>) 的 executed_verified 不启用这一检查。实际构造 original_split=evaluation、split=train、假的 state、accepted=null 的 episode，默认 `from_manifest` **载入1条**。train/val/test过滤修复不等于原始分组/来源隔离修复。
- [训练入口:3479–3505](<../../scripts/train_entity_sync.py#L3479-L3505>) CLI target 非空时不核对 `curriculum.active_comp`，只拒绝三种状态；gate/mastered等状态和错 target 不被统一拒绝。
- [plan:671–686](<../../hsbg/az/train/comp_curriculum.py#L671-L686>) 仍无条件选 ready[0]、清 comp_decisions。实测 active=01、已用1.9M、未过gate，重新plan后 active=02、decisions=0。同套重复 activate 也清预算（[718–721](<../../hsbg/az/train/comp_curriculum.py#L718-L721>)）。
- [sampler:869–876](<../../hsbg/az/train/comp_replay.py#L869-L876>) 首套无mastered时是把50:20重归一为约71:29，不是设计50:50；mastered桶也未按comp均衡。未知 outcome 仍进正向BC（[678–688](<../../hsbg/az/train/comp_replay.py#L678-L688>)），未知comp直接当general。
- [RollbackSnapshot:498–575](<../../hsbg/az/train/comp_curriculum.py#L498-L575>) 组件恢复测试通过，但只恢复一个numpy RNG，非torch/CUDA/Python/replay/worker RNG全状态；写完hash再改curriculum文件，load/restore也不核hash。入口见snapshot即无条件restore，没有“仅gate失败触发”的生命周期；本轮未见自动创建上一个gate通过快照的闭环。

**修复门槛**：所有质量级别先验证原始split和稳定原局分组；target/state/manifest强绑定；plan不得重置活动课程；预算不可通过activate重置；快照、失败触发、恢复和全部RNG需集成测试。

### B3 — unknown history 第二次调用伪造为零伤害

[upgrade_action_bias.py:584–598](<../../hsbg/az/train/upgrade_action_bias.py#L584-L598>) 首次观察只记_last，第二次同回合却写 `max(ph-h,0)`。没有上回合信息也不再unknown。

实际探针同一新game首次直接见t6、hp30、其余guard满足：

```text
unknown_first  missing_history
unknown_second applied
```

同回合不应凭重复观测建立“上次战斗无伤”。另外_last保留本回合首次生命，与注释“上一回合最后可见生命”不一致；招募期间回血/扣血可能扭曲跨回合伤害。需覆盖中途恢复/首见t6、同回合多次、招募血量变化、serial/lockstep实际生命周期，而非仅纯组件显式damage=0。

### B4/B7 — schema gate仍信自报；引擎验证不是完整证据链

- [comp_replay.py:287–292](<../../hsbg/az/train/comp_replay.py#L287-L292>) 缺executed默认true；accepted只拒绝字符串false/0，null、任意字符串可过。[loader:702–708](<../../hsbg/az/train/comp_replay.py#L702-L708>) 同样问题。必须严格 `is True`。
- [loader:635–647](<../../hsbg/az/train/comp_replay.py#L635-L647>) 调用的是schema validator，不是逐步引擎replay；`source.verified_by=engine` 是自报字符串。默认executed级无需实际state/报告签名或内容hash绑定。传engine主要用于version hash，不能把它解释为已逐步验证。
- [loader:638](<../../hsbg/az/train/comp_replay.py#L638>) 把manifest自身ban当要求，非空OTHER_ID可替代固定必禁；不允许用待审输入定义安全要求。
- [engine validator:124–162](<../../scripts/b15_replay_validate.py#L124-L162>) 仅状态子串搜ID、检查选中动作合法；**没有比较记录全部mask、features、cards与恢复引擎观测，也没有检查actual rules.banned_trinkets**。字符串ban扫描还会把rules中的合法禁用列表当污染；数字catalog持有/offer也不等于字符串命中。view异常被吞。
- [engine validator:163–182](<../../scripts/b15_replay_validate.py#L163-L182>) post只比可选hash，没有对最后post做ban检查；pre/post hash缺失不必拒绝，独立state restore也不证明全大厅链连续。声明terminated/truncated存在并不验证真实终局。
- [capture:71–110](<../../hsbg/az/train/replay_capture.py#L71-L110>) 仍读player_json/view的shop，而非要求的原始obs shop/slot/cost；过滤空槽后索引不再可靠。[capture:205–234](<../../hsbg/az/train/replay_capture.py#L205-L234>) features/mask是pre，visible.shop/board/gold却是post；builder随后用该shop解释buy action，买走的卡已不在原slot。来源/动作origin也统一raw，不反映soft/override。
- 单座episode只采learner决策，而全局state在其间会被bot/战斗改变；[hash连续性:268–271](<../../hsbg/az/train/comp_replay.py#L268-L271>) 要求相邻learner pre等于上次post，缺全大厅中间动作。fake Engine没有bot/战斗，不能证明真实capture可用。

**修复门槛**：引擎生成/绑定验证报告，完整比较pre obs/cards/mask并验证真实accepted、终局、当前rules、pre/post全部饰品offer/持有/授予；pre和post可见信息独立保存，slots不压缩。至少一个真实当前引擎无训练capture→build→validate→loader集成回归，不以fake verifier代替。

### B5 — 无任何payoff事件仍 strict_success=True

[builder:553–554](<../../scripts/b15_build_comp_replay.py#L553-L554>) 将买过目标后beneficiary达标记为achieved；[615–619](<../../scripts/b15_build_comp_replay.py#L615-L619>) 允许它替代实际payoff事件。实测三帧结构盘面、一次目标buy、零events：

```text
structural_pass=True strict_success=True payoff_events=0 payoff_ok=True
```

此外任意kind为trigger/benefit/requires也被认作payoff，不绑定目标comp机制、entity和requires；max_keep、amp_seen、最终benefit仍可分时拼接；beneficiary用canonical去重列表统计实体，混淆核心种类与受益者实体数。两回合keep条件改善了旧sustained漏洞，但不足以证明完整成功。

必须删除结构替代payoff的fallback；严格事件由引擎生成并绑定comp机制，核心/amp/benefit需同局同有效完成帧成立；真实购买使用pre slot。缺事件只能structural，不得晋级。

### B6 — 两面板/遗忘/绑定仍可假通过

- [stability_gate:291–338](<../../hsbg/az/train/comp_curriculum.py#L291-L338>) 两个panel只核元信息，不要求各自eligible/strict成功；传两份无任何目标成功计数的320局panel和四个良好汇总标量即可pass（实测）。
- [evaluate_gates:448–460](<../../hsbg/az/train/comp_curriculum.py#L448-L460>) 各门独立，binding checkpoint/spec/seed未与behavior/stability/probe报告交叉核对，也不读取验证报告内容；非空evidence_source/manifest_sha不是证据绑定。
- [forgetting_gate:367–385](<../../hsbg/az/train/comp_curriculum.py#L367-L385>) 只比较点估计，未核CI、冻结seed、训练隔离、checkpoint或合法率范围。实测n20 before=.5 after=.5，无CI即pass；before=2 after=3也pass。小样本“不知道是否掉5pp”必须insufficient。
- [behavior_gate:261–272](<../../hsbg/az/train/comp_curriculum.py#L261-L272>) 没有success<=eligible<=games约束；continue/max_turns择一读取，不要求同时15。
- plan跳课反例见B2；修正activate/allow_next不能掩盖plan入口漏洞。

### B7 — free局部修复有效，不能签全协议

[free入口:160–167](<../../scripts/b15_comp_eval_human.py#L160-L167>) 与显式comp_buy=0回归通过，应保留。仍有：

- [125–126](<../../scripts/b15_comp_eval_human.py#L125-L126>) `args.ban_trinkets or env`，显式空CLI在env有ban时不报错，违背显式空即拒绝契约。
- actual rules/restore/grant污染验证问题见B4。既有Rust Orb过滤修复不是本轮撤销项；本轮也没有新跑offer+Orb+restore真实动态回归，不能称全路径已覆盖。
- [launcher env:241–250](<../../scripts/run_comp_curriculum.py#L241-L250>) 仅清部分变量，不使用eval的完整free profile，尾段仍保留ONLY，继承rerank等环境未统一消毒。应统一resolved free配置并在actor/mask端回归，而不是只测试helper字典。

### B8 — 参数回退不含optimizer；anchor callback可能比较模型自身

- [BC:1088–1105](<../../hsbg/az/train/comp_replay.py#L1088-L1105>) 先Adam.step，超预算只恢复params、不恢复Adam moments/step。实测强制超预算：`update_ratio_exceeded, params_equal=True, optimizer_states_after=8`（初始为空）。拒绝更新仍污染后续PPO optimizer，不能称事务回退。NaN更新量/KL的 `>` 比较也不fail-closed。
- [trainer callback:4440–4443](<../../scripts/train_entity_sync.py#L4440-L4443>) lambda忽略传入 `_m`，一律 `_tf.main`。而[anchor检查:1007–1013](<../../hsbg/az/train/comp_replay.py#L1007-L1013>) 用同一个forward分别传model/anchor，因此该分支实际上两次当前模型，无法证明anchor KL；需要独立anchor forward。当前KL又在BC目标batch、方向theta||anchor，不是设计通用anchor状态和anchor||theta，上一mastered锚点未混合。
- [训练进度:4444–4468](<../../scripts/train_entity_sync.py#L4444-L4468>) 只更新BC系数及计数，不调整collector upgrade/comp参数，不执行本套上限/0.25M gate停更。全free只在[launcher resolve:104–140](<../../scripts/run_comp_curriculum.py#L104-L140>) 启动时计算；跨75%阈值的一个训练块可以继续带bias，`--progress`还能人为提前跳阶段。
- launcher把“本块剩余预算”传给累计`--stop-at-decisions`（[130–140](<../../scripts/run_comp_curriculum.py#L130-L140>)、[200–205](<../../scripts/run_comp_curriculum.py#L200-L205>)），恢复trainer历史累计时语义不匹配。没有正确累计基准不能保证真正新增预算。
- sampler分支已取消二次episode权重；无sampler分支仍二次加权（[1063–1069](<../../hsbg/az/train/comp_replay.py#L1063-L1069>)）。非零aux fail-fast是正确MVP收缩，不应再声称aux已实现。

必须验证“拒绝BC后model+optimizer+RNG不变”、不同anchor必有非零KL、NaN拒绝、跨阶段collector配置变化和恢复累计预算；不能只用给定ppo_update_norm=1的tiny正例签防遗忘安全。

### B9 — 明示冲突 ≠ 获得授权解决冲突

实测 `data_info()` 为 `37.0.2.256589 / rules 37.0.2 / cards3983 / n_cards3984`。

[version_lock.py:39–46](<../../hsbg/az/train/version_lock.py#L39-L46>) 自行以实际运行时为认可基线；[115–127](<../../hsbg/az/train/version_lock.py#L115-L127>) `conflict=True` 仍 `ok=True`。用户/AGENTS/设计指定255790，没有看到Lead批准迁移的证据，不能把报告冲突当成关闭B9。

[rules_hash:89–94](<../../hsbg/az/train/version_lock.py#L89-L94>) 只hash版本字符串，不是实际rules（含ban）或Rust机制/build；无obs layout锁。manifest检查也没有全面逐episode build/layout/catalog绑定。需Lead明确选择唯一基线、统一文档及spec/数据、锁真实引擎构建与观测布局、重建manifest；本轮审阅不代Lead授权。

## 3. 实测测试与数据

### 定向回归：112 passed

使用 `/home/data/users/gaoletian/.conda/envs/hiermolgen/bin/python`：

```bash
python -m pytest tests/test_upgrade_action_bias.py tests/test_upgrade_bias.py \
  tests/test_b15_replay.py tests/test_comp_replay.py \
  tests/test_b15_curriculum.py tests/test_b15_free_eval.py \
  tests/test_b15_comp_review.py tests/test_b15_blocking_fixes.py -q
```

exit0，112项全通过。包含真实tiny模型/PPOTrainer BC update。**全绿不能覆盖上述实测反例**：[新增capture测试:435–532](<../../tests/test_b15_blocking_fixes.py#L435-L532>) 使用fake Engine及注入schema verifier，不是当前Rust引擎完整验证；新gate测试主要检查已列出的旧反例，未覆盖跨报告绑定/CI等。

未运行全仓pytest、verify_all、cargo release全套；没有两组独立free评测或自然升本/非劣证据，不能声称算法验收通过。

### 数据：仍为0 ready，不足

读取[现有manifest](<../../artifacts/b15_replay_v1/manifest.json>)并实际schema/engine入口校验：

- captured=0；replay文件校验读到 **0 episode / 0 group**。
- replay_ready=**0套**，feasible_seed=0；25套全部observed_only。
- 1396条历史evidence不是1396条可BC轨迹；25套encoding_uncertain。
- manifest仍标 `build_number="255790"`、缺version；新增validator实际exit1，错误为manifest.version缺失。不是“空数据校验通过”。
- `--plan-only --require-ready` 实际exit3，无ready；这是正确拒绝。

执行过的两条校验（未传输出文件，未重建数据）：

```bash
python scripts/b15_replay_validate.py \
  --manifest artifacts/b15_replay_v1/manifest.json \
  --require-ban BG36_MagicItem_414 --require-clean --replay-engine --allow-empty
# exit 1: manifest.version 缺失；episodes=0
python scripts/b15_replay_curriculum.py \
  --manifest artifacts/b15_replay_v1/manifest.json --plan-only --require-ready
# exit 3: 没有 replay_ready
```

## 4. Lead 下一步（禁止启动训练）

1. 先决定并书面授权唯一数据/引擎基线；当前不能按255790验收256589，也不能由实现自行批准迁移。
2. 优先修B4/B5：真实capture pre/post、完整动作/状态连续性、ban规则与持有分离、引擎obs/mask一致、严格payoff；给一条真实当前引擎的无训练roundtrip回归。
3. 修B2/B3/B6/B8并补本报告反例：原evaluation默认加载拒绝、null accepted拒绝、未知历史重复调用仍unknown、plan/activate不清预算、冻结probe CI与跨报告绑定、BC事务回退/真实anchor、阶段预算闭环。
4. B7统一所有新入口resolved free/ban，补offer+Orb+restore回归。
5. 修完后重建manifest；不足时诚实保留needs_capture。由Lead另行批准**冻结checkpoint、无权重更新**补采，收集当前comp至少20独立clean严格成功训练大厅及至少20独立完整validation episode；不得复制/拼接充数。
6. 完成新终审与clean free基线选择后，才讨论0.25M小块训练命令。

**本轮不提供可执行训练启动命令。结论是实现安全门仍未闭合且数据为零，既不是PASS，也不是“边训练边修”的PASS_WITH_FIXES。**
