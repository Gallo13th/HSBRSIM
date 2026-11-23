# B15：可关闭升本 bias 与历史可行 replay 逐套课程

> 2026-11-16；设计交付，未启动训练，未修改训练代码。本文参数是待验证的初始规格，不是实验结果。实现者：DeepSeek Flash；训练启动、预算与恢复由 Lead 另行批准。

## 1. 证据与边界

输入：[Brief](B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM_BRIEF.md)、[审计近况](B15_AUDIT_AND_PLAN.md#L417-L591)。优先解决“辅助规则有效而裸策略不学习”与“历史盘面不等于合法购买轨迹”；不再靠扩大 W、无限金币教师或 300M 无门禁续跑。

已实际检查：

|来源|实有内容及可用性|
|---|---|
|[v2 latest](../../runs/b15_lowpressure_300m_v2/latest.json) 所在目录|有 snapshots/eval/reports、model/trainer、history，无顶层 review_dump；Brief 记载约244.34M暂停，但目录查看时 history/train.log 的修改时间晚于该快照，本文不宣称已核实进程停止，不做任何进程操作。|
|[旧 run latest](../../runs/b15_lowpressure_300m/latest.json) 所在目录|有 eval/reports/snapshots、clean320 日志，无顶层 review_dump；大 history 不能因体积大就假定含 obs/action/mask。|
|[review 样例](../../artifacts/b15_curriculum/review_shop/games_meta_1794536992665.jsonl)|两行 episode；首行含 game_id/seed/rank/illegal_actions、comp_review.snapshots/actions/final；snapshots 有 turn/tier/health/gold/board/hand/shop/strength；actions 有 turn/a/tier/health/gold/board。首行 shop 全空且没有可用 shops、mask、逐步 obs、完整 state。动作记录数不是可训练 replay 数。|
|[当前25套规格](../../data/comp_bias_current_25.json)|cards 用 cid+1，带 id/name/tier/races/mech/roles；comps 编译为 keep/econ/amplifiers/beneficiary/loops。静态可达不证明同一局经济可达。|
|[人类准完整库](../../data/real_library/library_real_quasi_full.jsonl)|1961行；抽查首行 schema=hsbg.human_state_quasi_full，build_number=250339，split=evaluation；availability.shop/gold/pool_delta=unavailable。含 card_id/board_detail/hand/tier/file；只能给出现/持有证据，不能直接做购买 BC。|
|[原始 observation 样例](../../data/real_library/obs/observations/0af46df7b68d36ecad90c1f74552e415.jsonl)|抽查 recruitment_end_at_phase_switch 与 first_attack_after_start_effects：board、known_hand、entity_id、tags、controller、turn；没有动作前合法 mask/shop。跨 build 不允许复用数字 cid。|
|[历史 replay 索引](../../artifacts/b15_curriculum/b2_25_replay.json)|已有索引产物；[review 实现](../../scripts/b15_comp_review.py) 的 replay 索引用于盘面归类，不应冒充完整动作示范。|

根因证据：[旧强制升本](../../hsbg/az/train/forced_upgrade.py#L107-L139) 把 mask 压成一个动作，采样概率恒为1，无法提供“在多个合法动作间选择升级”的直接监督。[eval](../../scripts/b15_comp_eval_human.py#L76-L78) 当前 W-off 默认仍强制升本；因此历史 W-off 不等于 free。[comp_plan](../../hsbg/az/train/comp_plan_bias.py#L459-L581) 已有 soft keep/roll 与 ONLY，不需要再发明 must bootstrap。

## 2. 运行不变量与 free 定义

- 唯一机制权威为当前 Rust 引擎与37.0.0.255790数据；训练保持 hsbg/az 栈。本设计不另引擎、不改变卡池/金币/血量。
- 训练、补采、回放验证、评测均强制 `HSBRSIM_BAN_TRINKETS=BG36_MagicItem_414`，实际 rules 中必须含该 ban。ban 非可选实验因素，显式空字符串也报错。
- 新课程禁用 `FORCED_UPGRADE=0`、`HSBRSIM_FORCE_UPGRADE=0`、`COMP_BUY_BIAS=0`，comp_plan 只许 soft；配置冲突 fail-fast，不能依赖 env 的 OR/fallback 把硬规则重新开启。
- **free**：upgrade bias=0、comp W/keep/roll=0、comp_buy=0、forced=0、rerank/search-teacher/action overrides=0、archetype/replication bias=0；只使用引擎合法 mask。MoveGuard 等策略约束也关闭；动作/步数硬上限仅为防挂死，触发的局标记截断失败，不用隐性 EndTurn 美化结果。
- `max_tier=5` 仅停止额外升本 bias，不禁止模型自然升6本；274维适配中引擎245位之外恒非法，不能扩展引擎动作。

## 3. 升本 soft bias：实现契约

新组件 `UpgradeActionBias`：输入原始未标准化 obs/features、cards、engine mask、可见历史 context；输出与 mask 等长的加性向量及 reason，不修改 mask/状态/金币，不选择动作。`A_UPGRADE=3` 从常量导入，不写魔数。

设裸策略 logits 为 z，mask 为 m：

`pi0 = masked_softmax(z,m)`；`b_up(a)=1[a=UPGRADE] * min(b_max, w_u * G * H * E * T * D)`；

`mu = masked_softmax(z + b_comp + b_up,m)`。

其余合法动作始终有非零支持；guard失败只清零额外 bias，不禁升本。硬 force 是 mask 投影为 singleton，soft 是有限赔率乘数；`b_max=1.5` 时升级相对其他动作赔率至多乘 exp(1.5)，禁止无限权重模拟 hard force。

初始参数（统一 CLI `--upgrade-bias-*` / env `HSBRSIM_UPGRADE_BIAS_*`，CLI显式值优先，0不是缺省）：

|项|默认/作用|
|---|---|
|w|max配置默认0；课程首段0.5，扫描0/0.25/0.5/1.0；不自动增至更高|
|b_max|max1.5，所有 bias 合成后同动作绝对偏置封顶2.0|
|health_floor / full|18 / 30；H=clip((health-18)/12,0,1)，不用护甲伪装生命安全|
|reserve_gold|3；E=clip((gold-upgrade_cost-3+1)/3,0,1)，G要求剩余金币≥3|
|turn_min / late_turn|2 / 12；超窗不鼓励|
|max_tier|5，仅 bias 上限|
|target_turns|到 tier2/3/4/5 的软参考为2/5/7/9；D=clip(0.5+0.25*(turn-target_turn[next_tier]),0,1)|
|min_board|turn≤4 至少2个实体；turn≥5 至少4个实体|
|damage_stop / tempo_low / tempo_full|上次可见受伤≥8关闭；tempo ratio≤0.85关闭，≥1.10满额，中间线性 T|
|max_success_per_turn|1；按真实执行升级限流，不按 bias 调用次数；不使用跨 seat 共享可变计数|

G 还要求：升级合法、费用/金币有限且非负、招募决策点、tier在范围内、手牌空间与待解决选择状态无冲突、可见历史与tempo输入齐全；未知输入 reason=missing，保守返回零。0费用合法升级允许（旧 force 忽略它，不继承该错误）。经济预留不靠出售核心/预支收入，不触发强制卖牌。

tempo MVP：从当前可见己方 board 计算 `S=sum(atk+max(0,hp))`，用**训练split、clean合法轨迹**按 turn/tier 拟合 q50参考曲线（至少30独立局，否则未知）；ratio=S/q50。当前最近战斗失血来自本座前后可见生命差，不能看对手私有手牌/未来商店。该代理不能保证战斗安全，单独记录失血、亡语/圣盾偏差；后续用可见上次对手盘面与既有不完全信息搜索替换，不读取精确隐藏状态给 actor。首局历史缺失仅允许 t2 基于已观测 t1 招募/战斗建立输入，否则关闭。

插入点：[PPOSelfPlayPolicy 初始化](../../hsbg/az/train/ppo.py#L3929-L3975) 添加组件；`decide` 与 lockstep 批推理在网络 logits、已有 soft comp/replication bias 合成后、masked softmax与采样前调用同一纯函数。所有分支记录同样的 bias/logprob；搜索后续开启时只改合法先验，不修改搜索动作mask。单座/多座 context键为 `(run,worker,episode,seat,turn)`；每局 reset。

### 3.1 如何真正进入裸网络，而非仅采集有用

- bias 本身不保证 free 会升级：必须以无bias logits 做小权重 BC/蒸馏，再做最终 w=0 的新鲜 PPO consolidation；正式门禁只看 free。
- 新鲜带偏采样 PPO 使用 `log_mu_old` 与**相同记录的冻结 b_total**计算 `log_mu_theta`，ratio=exp(log_mu_theta-log_mu_old)。同权重更新前 ratio=1；禁止分母带bias而分子裸网络，或把历史logprob当本轮on-policy。
- 每条新鲜样本存 `log_pi_raw_old`、`log_mu_old`、`bias_total`；缺任何实际执行override来源则不进PPO。历史数据只能BC/aux，不进PPO/GAE。
- 蒸馏目标为合格轨迹实际动作或冻结 old-policy 的 masked teacher 分布（temperature=1），学生为裸 pi0；升级动作只选 guard通过且后续无明显生存退化的完整轨迹，坏升级保留作诊断，不全部复制。
- 全局关闭 w=0 必须不构造组件、不新增 RNG 消耗、不改变 logits/mask/meta；日志启用独立观测开关时可报告诊断，但不能影响动作。

## 4. 历史数据抽取：证据分层而非补造

新提取器产出 evidence manifest，按来源路径+文件sha+行号/step保留溯源，逐字段 availability，统计未知率与拒绝原因。只读历史 runs，不覆写原文件。

1. 先枚举两run的 eval/reports/history schema 和 artifacts 的 review_dump/review_300m/review_300m2/review_300m3/review_shop；流式读取，按 episode/seat 有无逐步 obs/mask/action分类。顶层未见 review_dump不代表全树永远没有，inventory必须给扫描路径和覆盖率。
2. `comp_review.snapshots[turn].board/hand/shop`、`shops[].turn/shop/gold` 提取持有或offer；`actions[].a/turn/tier/health/gold/board`提取动作类型与相邻变化。现有 action ledger 的状态时序须用采集代码和重放确认，不能默认是pre-state（样例升级后tier已变化）。没有slot映射不得从buy索引猜所买卡。
3. raw obs 用 game_id/controller/entity_id/card_id/turn/stage/known_hand，准完整库用 board_detail.card_id/hand/availability/file；追踪同实体 keep/消失，但不能从消失断定卖出（可能三连、战斗、变形）。新出现不等于购买（可能发现、召唤、奖励）。未知 action 保留null。
4. 所有ID先落到官方字符串 card_id，再用manifest固定的当前catalog映射code；review/quality/player_json来源必须独立encoding adapter。现有[review转换](../../scripts/b15_comp_review.py#L34-L60)与历史off-by-one修复存在口径风险，不可全局无脑+1；用已知字符串、obs code和engine fixture三方核验；golden保留实体形态，核心种类数用canonical base去重。
5. 每条机会分五级：`owned_only`、`offered_unknown_legal`、`buyable/selectable_verified`、`executed_verified`、`trajectory_replayable`。第三层要求同一步当前可见offer、slot、原始引擎mask、实际费用/资源；选择需choice类型和选项slot映射，不能将饰品/英雄选择算随从。第四层还要engine accept和next_state一致；第五层要完整可还原的状态与合法动作链。
6. 空shop只有经确认在招募且观测完整才是“0offer”；否则unknown。不给unknown补全零mask/最低tier/默认金币/伪动作；不能从终局反向编造购买顺序。
7. 历史build=250339不是当前255790：只可用于候选先验；卡名一致也不能继承机制合法性。历史split=evaluation不流入训练；split以原始game_id整组保持，相关快照/重放衍生品同组。
8. 污染处理：含加重护手或ban/provenance未知的旧轨迹，不用于动作BC、return或成功率；只可作为非行动候选线索，必须在当前clean引擎重新验证。不能以终局未持有推断整局无污染。

### 4.1 缺数据的可执行回退

现有抽查不支持声称已有足够可购买/可选择replay。先用持有历史生成**待验证候选**，不能直接开BC。

后续获准实施时，在真实合法采集的obs/mask取得之后、apply动作之前落盘pre-state；apply后落post hash、资源变化、接受结果。用obs的 `SLICE_CARD_SHOP` 与 `SLICE_SHOP/ITEM_COST/ITEM_PRESENT`，而非已证明为空的错误时机player_json shop；choice从实际choice观测/API获取，缺则单列unsupported。每个step可存引擎state_json作验证专用，actor只读自身合法obs。保存seed、全大厅动作/随机源或逐step精确state，隐藏状态禁止进入训练特征。

可补采 frozen checkpoint 的free/soft rollout，不更新权重；只有同版本state/全动作/规则/RNG完整时能重建旧局。重建失败逐局reject；在替代动作处分叉后必须继续由当前引擎生成真实未来，不能继续沿用原历史后续商店作为“必得卡”。补采是将来动作，不在本设计阶段运行。

## 5. 可行 comp 生成与排序

输入：25套规格的结构模板 + evidence机会表 + 当前机制/rules + clean完整轨迹；输出每套 `candidate_status/evidence_episodes/required_roles/feasible_paths/cost/uncertainty/score`，不是固定宣称25/25合法。

算法：

1. 对每模板拆分非econ核心、受益者、真正机制放大器、loop、payoff/requires；`roles=amp`宽泛，不等于布莱恩/提图斯/达卡莱真放大器。每种替代卡必须同机制、当前版本可用且有真实机会证据；版本化derived variant，不悄悄降低keep/beneficiary门槛。
2. 每个episode单独构建时间有向图：节点=已验证pre-state；边=真实合法购买/选择/打出/出售/刷新/升本，带金币、slot、血量、tier及事件；资源逐步守恒，保留7 board/10 hand等引擎约束。历史不同局见过三张核心，不可拼成一条可行路径。
3. MVP只认**已执行且可重放**的路径；合法offer未购买仅为机会统计，不能证明完成。后续beam宽32、每状态top8合法候选、深度≤本回合剩余动作预算，用现有AZ搜索/引擎验证资源和后续收益；不注入卡、不999金、不预测未来固定shop。
4. 每路径完成条件：独立非econ核心≥3、beneficiary达标、payoff和requires有实际触发证据、t12→t15至少两快照keep≥2、本座存活到t15；早死作为失败。至少5个不同训练大厅有完成路径才为`feasible_seed`，≥20个完整clean成功训练episode才为`replay_ready`；不足标`needs_capture`，不能晋级。
5. 看过卡但无合法机会=observed_only；合法机会无完整路径=opportunity_only。静态pool/tier检查仅做必要过滤，绝非充分条件。
6. 排序只在replay_ready集合：`score=.30*LCB(success|eligible)+.25*min(n_success/50,1)+.20*shrunk_near+.15*(1-normalized_gold_cost)+.10*retention-.20*uncertainty`。LCB为95% Wilson下界；eligible用行动前可见机会定义，不用终局best-match定义；near按n/(n+20)收缩；成本clip到[0,1]。同分按较低tier/较少缺失/comp id排序。未知值不给乐观分，候选统计只用train split。

初始调查优先24（龙-希望信使），其次历史近成型25、17；这只是数据采集优先级，**不是已核实课程顺序**。真正训练顺序在manifest中冻结为排名第一→gate通过→重算其余；如果24不ready而25 ready，可在开始任何comp前重新选25并记录原因。活动comp失败后不能绕过gate偷偷切下一套；停在数据修复/补采，或Lead明确终止该课程。

## 6. Replay schema v1（新增持久化规范）

建议JSONL索引+压缩数组shards；以下为字段契约，不是实现代码：

|对象|必填字段与语义|
|---|---|
|episode|schema_version, episode_id, run_id, original_game_id, worker, seat, seed, start/end turn, terminated/truncated, split, clean_verified, learner_owned；同大厅各seat共享group_id|
|state|step_id, turn, phase, obs.features[3227], obs.cards[124], obs_layout_hash, card_encoding/catalog_hash；visible board/hand/shop/choices及slot/entity/card_id/cost、health/gold/tier/upgrade_cost；availability；pre_state_hash/state_json_ref（验证专用）；post_state_hash|
|action|index、decoded_type、slot/target/entity_id、executed/accepted、origin(raw/soft/search/historical/forced)、policy_sha；unknown不可进BC|
|mask|engine_mask[245]、policy_mask[274]（若使用扩展）；mask来源与hash、action合法验证结果；新课程两mask前245必须一致；扩展29恒0|
|behavior|log_mu_old, log_pi_raw_old, bias_total, upgrade_guard_reason, policy_version；仅完整新鲜本轮数据才可PPO；旧数据这些字段可null|
|comp|target_id/spec_sha、所有候选scores、core_entities/beneficiary/payoff、event_trace、sustained、quality_level；标签不作为actor未来信息输入|
|return|step_env_reward、reward_components、terminal_rank、strength_raw/log_strength及单位、survival、return_to_go、discount/timebase、bootstrap/terminal标记；缺终局为null而非0；不以历史return生成PPO advantage|
|source|path, sha256, row/offset, extractor_version, engine_commit, build_number, rules_hash, ban_ids, original_split, observation_stage, reconstruction_status, rejection_reason|

BC最低要求：当前catalog、可信pre obs/mask/action、accepted且合法、clean及分组split确定；无需全局隐藏state，但课程成功证据需要完整链。aux缺标签按维度mask损失，不用0填充。按episode而非动作量归一，长roll/买卖局不能垄断梯度。dedup键=(source_sha,original_game_id,seat,step)，衍生分叉按原局分组；train/val/test=80/10/10按group hash划分，原evaluation只留test。最终门禁seed另独立。

## 7. 逐套课程、gate、回放防遗忘

状态机：`inventory→candidate→replay_ready→active(bootstrap→mixed→free_consolidate)→gate→mastered`；失败回到本套mixed或data_repair，不自动进入next。

- C0先在相同起点做free baseline与升本bias单因素，核验旧硬规则完全关闭、PPO ratio一致。起点选clean free面板非劣的冻结checkpoint（不能按旧污染strength最大值选）；明确model/trainer配对或fresh optimizer并记录。
- 每套窗口建议0.25M learner decisions一次评测，最多2M预算；只有Lead批准才执行。训练采集soft w=0.5→0.25→0，最后≥25% decisions必须全部free。comp_plan ONLY=当前id，仅训练环境；W≤0.5，roll_w=0，keep_w≤0.2，真实欠经济时释放；不再must。
- replay minibatch分配：当前comp 50%、已mastered均衡30%、通用经济/安全升级/存活20%；第一套无旧comp时该30%给通用。每套保留至多200成功+200困难/失败episode及实体事件，不只存高强top榜；失败不做正向动作BC，仅aux或错误诊断。
- 新鲜PPO数据全部当轮clean真实对局，不按历史成功选择性丢弃失败。历史BC独立采样，来源日志与梯度预算独立。

### 7.1 Gate（全部满足才晋级）

数据门：当前comp ≥20独立成功训练大厅，val≥20独立完整episode（不足补采，不复制）；mask/action/encoding/source完整率100%，illegal=0，ban污染=0。

学习门：heldout masked BC NLL较起点下降≥10%，同时通用anchor KL≤0.02、无NaN；NLL下降只是plumbing证据，不能替代行为gate。

行为门：同checkpoint、bot-only、continue_until_turn=max_turns=15、全free W-off；独立seed面板至少320大厅/次，每套eligible N≥20且**严格成功≥20个不同大厅**。严格成功使用§5完整标准；同时报告所有大厅成功率与eligible条件成功率及Wilson区间。eligible预注册：t≤12存在一张目标非econ核心合法购买/选择机会（或者此前已合法获得），不能终局挑样本。未提供真实payoff事件则仅`structural_pass`，不算mastered；relaxed keep2+(benefit|amp)只是partial旁栏。最多扩至预注册2048大厅，仍不足即insufficient不是pass。

稳定门：两个互不重叠seed面板重复上述门；配对free基线mean-rank差的95%bootstrap上界≤+0.30、top4差下界≥−5pp、t15存活率差下界≥−3pp、t15 strength中位数≥基线90%。样本不足导致区间不确定则补样，不假通过。人盘固定压力面板独立报告，不与bot合并；MVP可做安全诊断，正式外推人类压力仍需单独非劣。

防遗忘门：所有已mastered comp用各自冻结probe seeds（每套≥20 eligible，独立于训练）复测，成功率不下降>5pp；N小区间宽则扩样。每晋级都跑，通用rank护栏持续跑。固定test仅在最终晋级使用，调参用独立validation seeds，避免反复挑checkpoint污染test。

升本专项门：全free的每局升级次数、tier@turn2..15、首达tier3/4/5回合、合法升级机会上的pi0(upgrade)；对安全可升级机会的均值概率相对baseline至少+0.02、tier5@t12全体局比例至少+10pp（基线≥90%改为不降>2pp），且上述健康/rank护栏成立。不是鼓励每局升级越多越好；死亡纳入分母，另报存活条件曲线。

失败处理：任何非法、ban、mask/logprob不一致立即停更；rank退化/遗忘则恢复**上一个通过gate的model+optimizer+RNG+curriculum manifest**，BC/aux减半、增加旧comp回放，不自动提高W。预算耗尽未过则冻结active，输出失败因子/缺数据，不能宣称学习完成。checkpoint按clean free gate→安全非劣→目标成功率LCB排序，不能按train CE或最大strength选。

## 8. 训练目标与权重

MVP沿用masked PPO主干，不做纯离线全模型BC预训练；历史[审计](B15_AUDIT_AND_PLAN.md#L341-L349)已记录CE/holdout+KL仍灾难性遗忘。

`L = 1.0*L_PPO + lambda_BC*L_maskedCE(raw logits) + .05*L_comp_aux + .30*KL(pi_anchor || pi0)`。

- PPO内部保留现有value/entropy配置；主策略占主导，adv规范化。BC从0.001起，上限0.004，首10%窗口线性升温；free consolidation减至0.0005或0。不是“50% replay=50% loss”。额外BC对共享主干梯度范数上限为PPO梯度范数10%；小PPO梯度时用滑动参考并设绝对上限，零梯度不无限放大。
- aux先0.02 warmup到0.05；复用已有4维 comp_head 的keep3/benefit/amp/growth，但真机制payoff另外留事件标签，不能冒称已有头已预测它。冻结无关head；标签缺失mask，二值BCE、growth Huber，按episode均衡。后续有可靠数据再扩目标头，不替换actor。
- anchor=.30固定，取课程起点和上一mastered checkpoint的裸策略，在通用真实状态上混合；统计KL方向与mask一致。达到KL>.02停止该更新/降低学习率，不靠把锚定系数无限增大救离线域偏移。
- reward初版回归安全：rank utility=1，额外 `0.05*clip(log1p(S15)-log1p(S8),0,3)` 只在两帧真实可用且存活t15给一次；MVP comp_step_reward=0、comp_final_coef=0、升级动作reward=0、旧terminal_strength=2关闭。结构主要由BC/aux承担，避免累计buy/keep套利。相对旧rank0/strength2配方是显式新实验，不将因果全归于升本bias；先跑旧reward+新bias诊断，再决定新目标臂，预算均由Lead批准。
- 不从历史replay重用PPO ratio/GAE；off-policy PPO/重要性修正不在MVP。合格历史动作与新鲜soft teacher蒸馏共同教裸策略拒绝或选择升级，最后必须free rollout巩固。

## 9. 接口与实现清单（Flash）

以下表格“新增”均为待创建路径，不代表已实现；现有文件提供链接。一次只安排一个writer。

|文件|实现任务|
|---|---|
|新增 `hsbg/az/train/upgrade_action_bias.py`|纯bias公式/配置/guard/context/统计；默认0恒等；无mask重写|
|[ppo](../../hsbg/az/train/ppo.py)、[parallel_collect](../../hsbg/az/train/parallel_collect.py)|统一serial/lockstep soft插入点、raw/behavior logprob、pre/post replay hook、逐seat生命周期；关闭硬force/comp_buy；PPO冻结bias重算|
|[process_pool](../../hsbg/az/train/process_pool.py)|shm/数组打包/合并所有新增字段及availability，防丢target/logprob|
|[comp_plan_bias](../../hsbg/az/train/comp_plan_bias.py)|复用soft/ONLY，隔离行为对象与纯全量评分器；不让ONLY影响评测25套评分；不静默吞错；显式0覆盖env|
|新增 `hsbg/az/train/comp_replay.py`、`comp_curriculum.py`|schema验证/抽样/BC loss与episode权重/分组split/课程状态机/回退状态|
|[train入口](../../scripts/train_entity_sync.py)|CLI解析及训练loss plumbing；REPLAY_*独立于旧firestone BC选项；loss/gradient/source指标|
|[B14 wrapper](../../scripts/run_stage300m_b14.sh)、[通用阶段](../../scripts/run_stage300m.sh)、[clean block](../../scripts/train_block_clean.sh)|新增UPGRADE_BIAS_*、REPLAY_MANIFEST/COMP/BC_COEF、CURRICULUM_STATE传递；不得只export而未进config；新profile固定forced0/ban；保留旧profile默认兼容；打印resolved JSON+hash，dry-run无副作用|
|新增 `scripts/b15_replay_inventory.py`、`b15_build_comp_replay.py`、`b15_replay_validate.py`|只读库存/encoding/clean分级、候选排名与索引、重放合法性/资源检查；不自动训练|
|新增 `scripts/b15_replay_curriculum.py`|plan/dry-run/validate/gate；真正run必须Lead显式启动；输出唯一active comp和预算|
|[review](../../scripts/b15_comp_review.py)|统一encoding adapter；unknown shop非0；all-comp评分、payoff事件、sustained，升级旧索引而非伪造动作|
|[eval](../../scripts/b15_comp_eval_human.py)、[quality monitor](../../scripts/quality_monitor.py)|新增 `--free --seed-base --manifest --target-comp --require-clean`；移除新free模式setdefault(force1)，清洗继承env/ONLY；落盘完整行为/饰品/ban/截断；gate可返回非零状态；评分器与actor解耦|
|新增 `tests/test_upgrade_action_bias.py`、`test_b15_replay.py`、`test_b15_curriculum.py`、`test_b15_free_eval.py`|下列用例；现有[review测试](../../tests/test_b15_comp_review.py)与AZ训练回归保留|

新launcher配置例（规格，不在本阶段运行）：`FORCED_UPGRADE=0 COMP_BUY_BIAS=0 COMP_PLAN_MODE=soft COMP_PLAN_SPEC=data/comp_bias_current_25.json UPGRADE_BIAS_W=0.5 REPLAY_BC_COEF=0.001`；ban由启动前manifest强校验。不能直接续用旧FORCE=1覆盖原run；新OUT、model/trainer hash、STOP累计/增量语义明确。`train_block_clean`当前固定bot、sims0、lockstep1，MVP如实标为单learner，不冒称8座self-play；多learner后续按座验证。

## 10. 评测与反hack

必须保存模式矩阵：A旧checkpoint/free、B新checkpoint/free（主验收）、C新checkpoint/soft（诊断）；硬force仅可离线历史参照，不作为课程对照主臂。强制模式、comp W-off、全free三个标签不可混用。

- 指标：upgrade合法机会数、raw/biased概率、实际升级成功次数、guard各原因、升级前金币/剩余金币/下两战失血、tier曲线；rank/top4/win/health/survive/t15 strength分位与条件/全体分母；comp机会→买入→打出→跨回合保留→payoff漏斗；每套N/成功数/CI、缺失率。
- 每步预mask/action/资源一致；对keep计数用非econ canonical核心种类，beneficiary用实际实体数，并同时输出旧set口径避免历史不可比。真amp按mechanism和requires；不能拿任意amp或盘面loop卡当已触发payoff。
- 禁买→卖→再买同核心累计奖励；MVP无step奖励。若后续引入potential，只按回合末净变化且一局封顶，重复事件不给分；追踪entity及triple/变形谱系。刷新耗金上限、无效动作/空转/截断率全报，禁止通过动作数拉高数据权重。
- 饰品ban检查覆盖offer、discover/grant、Orb间接授予、state restore/历史注入、全局中间状态而非仅终局。以字符串ID核验，3037只作该catalog诊断，不跨版本硬编码；发现一个污染episode整个面板无效并重测。
- continue_until15的ghost延长不能复活死亡learner；分别报告真实比赛结束回合和ghost段、rank锁定时点；以t15注入的强度冒充自然存活无效。质量评测禁止人盘/脚本注入到learner，主面板HB seats=0。
- 支持每局重放抽验和hash链；完整引擎state仅验证端可见，不能泄漏隐藏商店池/对手信息给actor；test数据与candidate排序隔离。

## 11. 单测与未来验收命令

本节命令是Flash实现后的契约，不表示现有脚本已支持新flags；本次只做文档/链接检查，不执行训练或长测试。

```bash
# 新单测及原有回归（实现后）
python -m pytest tests/test_upgrade_action_bias.py tests/test_b15_replay.py tests/test_b15_curriculum.py tests/test_b15_free_eval.py tests/test_b15_comp_review.py -q
python -m pytest tests/test_az_train.py -q
# 只读历史盘点与replay合法性（新增接口）
python scripts/b15_replay_inventory.py --roots runs/b15_lowpressure_300m_v2 runs/b15_lowpressure_300m artifacts/b15_curriculum data/real_library --out artifacts/b15_replay_v1/inventory.json
python scripts/b15_build_comp_replay.py --inventory artifacts/b15_replay_v1/inventory.json --spec data/comp_bias_current_25.json --out artifacts/b15_replay_v1 --strict-clean --no-synthetic
python scripts/b15_replay_validate.py --manifest artifacts/b15_replay_v1/manifest.json --replay-engine --require-ban BG36_MagicItem_414
python scripts/b15_replay_curriculum.py --manifest artifacts/b15_replay_v1/manifest.json --plan-only
# resolved配置dry-run，不调用外层可能有副作用的300M launcher
FORCED_UPGRADE=0 COMP_BUY_BIAS=0 UPGRADE_BIAS_W=0.5 HSBRSIM_BAN_TRINKETS=BG36_MagicItem_414 bash scripts/train_block_clean.sh --dry-run
# 实现新增参数后，由Lead选择CK并另行授权运行独立面板
HSBRSIM_BAN_TRINKETS=BG36_MagicItem_414 HSBRSIM_FORCE_UPGRADE=0 HSBRSIM_CONTINUE_UNTIL_TURN=15 HSBRSIM_MAX_TURNS=15 python scripts/b15_comp_eval_human.py --ckpt "$CK" --tag replay_c24_free --games 320 --human-seats 0 --human-p 0 --spec data/comp_bias_current_25.json --w 0 --keep-w 0 --free --seed-base 730000 --target-comp 24 --require-clean --manifest artifacts/b15_replay_v1/eval_manifest.json
```

单测必须包括：w0逐位/RNG等价；概率赔率公式、mask原样、非法升本/0费用、NaN/missing/低血/低金/低tempo释放、max_tier不屏蔽自然升6；显式0压过env、硬force冲突；serial/lockstep一致、seat隔离；相同参数ratio=1和偏置衰减版本冻结；shm字段往返；cid/code+1与golden/实体数；空shop unknown；伪purchase/跨局拼接/跨build/旧ban缺失拒绝；同原局不能跨split；off-policy记录不能入PPO；step buy-sell-rebuy不加分；t15前死亡不成功；N不足不晋级、gate失败不切comp、恢复包括optimizer/RNG；ONLY不污染全量评测。

ban已有引擎修复仍需offer+Orb grant回归用例；仅当Flash改Rust时登记[引擎变更记录](../../rust/FORK.md)，跑 `cargo test --release --manifest-path rust/Cargo.toml -p hsbg-engine`。最终实现验收再跑 `python scripts/verify_all.py`；不能将纯文档自检说成这些测试已通过。

## 12. MVP、后续与风险

MVP：准确free协议及manifest → 纯升本bias与PPO概率一致性 → 历史inventory/缺失分级 → 当前clean逐步补采能力 → 1套replay_ready → 小权重BC+aux/PPO → 两面板gate → 防遗忘后下一套。**数据不足是允许的真实结论：当前没有证据支持立即启动25套课程。**

后续：搜索分叉教师、mechanism payoff头、可见信息战斗tempo模型、多learner/league、完整25套扩大覆盖、按机会的动态comp选择。不得先做无限资源教师、纯BC warm-start、off-policy PPO或强刷新来绕过MVP。

主要风险及处置：历史可购买信息缺失→补采而非猜；build/encoding漂移→字符串映射与版本锁；强度代理误判tempo→保守guard和失血非劣；先验未迁移→free consolidation及专项gate；收益稀疏→合法真实小权重BC而非更强force；catastrophic forgetting→episode均衡/anchor/梯度上限/逐套回退；单comp稀有→标needs_capture和预算止损；ghost/bot分布过易→主面板与人类压力分开、不宣称泛化；25套静态可达≠25套有replay→逐套报告待验证/ready/mastered，绝不补造课程成功。
