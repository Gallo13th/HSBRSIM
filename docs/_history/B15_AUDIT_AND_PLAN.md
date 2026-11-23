# B15 训练审计与可执行计划：为什么 B14 学不会 31 套阵容

**审计性质：只读；未停止、重启或修改 B14 run。** 远端审计时间：2026-11-11 07:50（Asia/Shanghai）。结论基于 B14 设计、开发状态、决策记录、运行日志、point reports、沙盒报告、规格索引和采集/训练实现。

## 1. 结论先行

### 1.1 根因排序

|优先级|结论|状态与证据|含义|
|---|---|---|---|
|P0（新增）|**B14 是单 learner PPO，不是 8 座自对弈；缺失多 learner 样本与共适应。**|已证实。[B14 header](../../runs/az_stage300m_b14/history.jsonl#L1) 为 `opponent=bot,human_board_seats=5,human_board_p=.9`；最终命令 [train_block_clean.sh:199–213](../../scripts/train_block_clean.sh#L199-L213) 一致。[ppo.py:4717–4798](../../hsbg/az/train/ppo.py#L4717-L4798) 仅 `cfg.learner_seat` 调用策略并回填 learner rank，其他座 `bot_play`；实际 lockstep 路径同样单座（见 §3.3）。|每局只有 1/8 座产生 learner 轨迹；人类盘面库是固定对手分布，不是会共同学习的智能体。engine bot 不是31套体系规划教师，不能指望通过 co-play 自动学齐31套。此限制**放大而非替代 keep/credit 缺口**；可能共同解释 human/bot 分化与体系结构不出现，因果强度待对照。|
|1|**soft comp_plan 只改变采集时的买/打出 logits，不保护已承诺核心，也不改卖牌/终局动作。**|已证实。`hsbg/az/train/comp_plan_bias.py:402-509` 的 soft 路径只给 `A_BUY`、`A_PLAY` 加正 logit；keep 保护只在 `rewrite()` 的 must 路径（`:511-579`），B14 header 明确 `comp_plan_mode=soft`。|买到放大器或核心后，模型仍可卖掉核心、换成即时高数值卡；“有 amp”不会变成“keep+beneficiary+payoff”。|
|2|**训练目标是 rank utility，而不是复利终局/体系完成度；延迟 payoff 没有专门 credit。**|已证实。B14 `history.jsonl` header：`rank_utility_coef=1.0`、`terminal_strength_coef=0`、`strength_reward_coef=0`、`comp_fit_coef=0`、`amp_board_reward=0`、`engine_board_reward=0`；`gamma=1.0, GAE, credit_timebase=decision`。PPO 价值模式为 rank。|即时买卡、升本、单卡成长能提高中间战斗/存活，长期受益者与 payoff 只有在终局才显现，优势被 rank 噪声稀释。|
|3|**comp_plan 触发统计不是动作完成统计。**|已证实。history 迭代记录约 `comp_plan_calls=23k/49k decisions`、`loop≈700`、`ben≈1.1k`，但真实 240M 前二盘面 keep 0–3/48、平均 keep 0.8–1.24；代码 stats 只累加命中 logits（`:477-508`），没有记录买成、保留、受益者达标或 payoff。|“偏置命中过”不能推出“网络学会”。高频 `comp_plan_c25` 等只说明承诺检测/购物窗口偏斜，不能说明终局结构。|
|4|**31 套沙盒是机制 oracle，不是可学习性/真实经济 oracle。**|已证实。`runs/comp_sim_report.md:3-9`：6 本、999 金、999 血、卡直接注入、每回合大量操作；31/31 OK 只证明引擎链路。真实对比 `runs/comp_eval_vs_sandbox.md:8-18,52-58`：keep≥3 几乎为 0，benefit 2–7/41–46。|沙盒排除了卡池竞争、金币、血量、对手压力和探索失败，因此不能以其强度或成功率直接要求 PPO 复现。可比的是结构目标，不是绝对 strength。|
|5|**B14 的 `comp_buy_partner=0` 不是静默 bug，而是明确关闭；既有 comp_buy 只保护 MULT。**|已核验。`scripts/run_stage300m_b14.sh:65-77` 显式 `COMP_BUY_PARTNER=0`、`COMP_BUY_PROTECT=MULT`；B14 header 同值。设计文档 `B14_DESIGN.md:13-19` 也说明 B13 route1 实际未开。|协同购买没有硬配对；必须由 comp_plan 或新辅助目标承担，当前 soft 方案不够。|
|6|**人类/ bot 面板分化是训练分布与评估分布共同造成的，不是 comp_plan 已学会的证据。**|已证实/高置信。B14 header：训练 `opponent=bot`，但每局 5/7 席以 p=.9 注入人类盘面；point 240M human rank 5.927、bot rank 1.469；230M human 6.031、bot 1.458。`DECISIONS.md` D-20261028-01 明确对手分布改变且未做单变量因果。|bot 面板被强模型/引擎策略和 rank 饱和，human 面板是真实压力；二者不能混合成单一指标，也不能用 bot 的高 rank 证明体系成型。|
|7|**route2 曾是硬 plumbing bug，但 B14 已修；仍须把它当独立信号而非 comp 完成保证。**|已证实历史 bug：`B14_DESIGN.md:245-254`/`DEV_STATUS:151-165` 指出 `pack_records_arrays` 丢 `final_tier/final_has_amp/final_growth`，lockstep 缺 `s_at_t15`；修复后 1.2M smoke 行 1/2 非零，row3需更多数据。|B14 后段仍需检查行范数和 AUC；ceiling 只预测终局属性，不会自动教“买—留—补—兑现”。|

### 1.2 已核验的 B14 事实

- 正式命令实际为：从 B13 `model.pt+trainer.pt` 续训，`COMP_PLAN_W=2.0`、`soft`、`COMP_BUY_BIAS=1`、`COMP_BUY_PARTNER=0`、强制升本≤5、ceiling 4 维；`run_stage300m_b14.sh:28-33,58-102,116-129`，B14 history header 逐项一致。
- B14 10M–240M human 点表没有结构改善：10M rank 5.75/keep 近零，130M rank 5.594、top4 25%、strength 504.5、tier5 78.6%，230M rank 6.031/top4 13.5%，240M rank 5.927；bot 同期 rank 1.458–1.77、top4≈1.0。`runs/az_stage300m_b14/points.jsonl:1-24`。
- `comp_eval_vs_sandbox.md:11-18` 的真实前二盘面：amp 9–19/41–46（后续可到约30–45%点位），但 keep≥3 为 0/46，benefit 2–7/46，平均 keep 0.8–1.24。放大器与协同断裂是真实缺口。
- 沙盒报告 31/31、平均 keep 5.39、每套 benefit 达标（`runs/comp_sim_report.md:3-9,13-45`）；这排除了“引擎机制绝对不可行”，但没有排除卡池/经济/探索困难。

## 2. 证据链：从触发到终局断裂

|层|观测|判断|
|---|---|---|
|规格|`data/comp_bias.json` 有 31 comps、61 loops、138 卡；amp_mech 仅布莱恩=战吼、提图斯=亡语、达卡莱=回合结束（文件前 25 行及全文件索引）|规格覆盖了目标卡和机制，但没有统一的 payoff 字段；部分 keep 并集>7、unavailable/受益者不足问题在 `B14_DESIGN.md:150-159` 已记录。|
|沙盒|31/31 OK；买、施法、战吼、亡语、磁力等机制计数正常|机制 oracle 成功，绝对强度不可比较。|
|采集|B14 history 的单 iter 示例：49,681 decisions，`comp_plan_calls=23,652`，loop=700、ben=1,029、syn=54、amp=161、cycle=33、must=0、protect=0、release=6,513|soft 确实执行；但 `protect=0` 是必然的，因为保护只在 must。统计是“logit 命中”，非“动作执行”。|
|真实终局|70M 示例有 amp 11/46，但 best-match keep 多为1、beneficiary 1–2；240M 盘面仍是数值牌堆，常见单卡大身材|买到 amp 不等于围绕 amp 补同机制；终局选择受即时 rank/存活驱动。|
|学习|header：rank-only value、无 strength/amp/comp_fit reward，GAE 按 decision；ceiling aux 仅0.02|没有足够的密集/终局体系信号，critic 也不能区分“同样 rank但体系已完成”。|

## 3. 代码审计

### 3.1 `comp_plan_bias.py`

1. `_committed()`（约 `:298-316`）以 board+hand 中非 econ keep 数量承诺阵容；这是合理的 econ 排除，不是 bug，但 `commit_min=1` 很宽，单张共享核心可能同时命中多套。
2. `_pick_comp()`（`:318-320`）按 keep 数和 beneficiary 数择一，未做概率/不确定性建模；共享卡会把错误阵容锁成当前 winner。
3. `_loop_buy_targets()`（`:328-334`）确实实施 phase、`max_copies`；`_beneficiary_targets()`（`:367-391`）只按 race/mechanic/card 补位，容易买到“同种族低质量卡”。
4. soft `bias()`（`:402-509`）只对合法 BUY/PLAY logits 加 `w×分项权重`；权重实际 B14 为 loop=2.0、syn=1.2、ben=1.0、amp=1.0、cycle=1.6。没有卖牌负偏置、没有 payoff 目标、没有“完成后保持7格”的状态机。
5. `_cap_ok()`（`:272-280`）和 `_cap_note()`（`:489-508`）按 `(game_id,seat,turn)` 限制每回合最多4次，但只有本次有 hit 才 note；它限制偏置应用次数，不限制模型购买/卖牌次数，也不保证目标动作被采样。
6. must `rewrite()`（`:511-579`）才保护 amp 和 `keep-econ`，并可将 mask 收窄到 loop buy；B14 未使用（history `comp_plan_must=0`），所以“keep 保护已实现”不能被误读为“B14 生效”。
7. stats/aggregate（`:581-635`）只聚合调用/命中计数；无 action outcome、keep retention、benefit/payoff、comp id 的终局回溯。建议新增 episode-level immutable `comp_plan_meta` 与终局 join。

### 3.2 PPO/采集/聚合与 route2

- `ppo.py` 的契约是 masked PPO：行为策略是网络 masked softmax；旧 logprob 记录实际行为分布。因而采集期 bias 改变 on-policy 分布，但 PPO 并不把 bias 当监督标签；模型只会在 reward 支持的方向学习。
- `parallel_collect.py`/`process_pool.py` 的历史已证明 route2 字段传递曾漏：局末 `final_strength/final_tier` 挂载但 `s_at_t15` 缺失，数组打包还丢 `final_has_amp/final_growth`；修复 commit `5c12d90` 已补。B15 必须用测试检查每条 record 的四个 final 字段、seat/game_id 对齐、mask/action 对齐，不能只看行范数。
- `comp_plan_meta` 在 actor worker 中聚合后进入 history，说明 actor→parent 计数链通；但计数链通不代表 learner 的 loss 使用这些 meta。当前 header 没有 comp auxiliary loss，证明它只是监控元数据/采集偏置输入。
- eval 默认由独立 eval 子进程执行；B14 512 面板曾因未显式继承 `HSBRSIM_FORCE_UPGRADE/BAN_TRINKETS/COMP_BUY` 导致 tier5=0（`B14_DESIGN.md:201-206`）。因此 B15 所有 eval 必须从同一 frozen env manifest 启动，且训练采样与 eval 分别记录 comp bias on/off；部署默认应关偏置。

### 3.3 训练奖励和对手

B14 header（`runs/az_stage300m_b14/history.jsonl:1`）核验：`rank_utility_coef=1.0`、`terminal_strength_coef=0`、`strength_reward_coef=0`、`amp_board_reward=0`、`engine_board_reward=0`、`comp_fit_coef=0`、`gamma=1.0`、`lam=.995`、`adv_estimator=gae`、`credit_timebase=decision`、`opponent=bot`、`human_board_seats=5,p=.9`。所以“延迟体系收益”既没有 reward 也没有 aux label；只有 rank terminal utility。`ceiling_aux_coef=.02` 是预测任务，不是策略 reward。

高置信后果：在 human board 高压力下，保留一个未立即变强的 payoff/受益者卡会损害中间战斗；PPO 会学会卖掉它，即使12回合后的强度更高。rank 面板还存在 survivorship/对手分布方差，造成信用噪声。B14 230M human 变差而 bot 仍约1.46正是这种分化的观测信号。

### 3.4 单 learner 训练形态与历史核对（本次针对性补审）

- **分支与实际运行一致**：[ppo.py:4628–4659](../../hsbg/az/train/ppo.py#L4628-L4659) 明确区分 `self` 的8座与 `bot` 的单 learner；[4717–4798行](../../hsbg/az/train/ppo.py#L4717-L4798) 只有 learner 调用 `policy.decide`、记录轨迹并回填该座 rank。B14 header 的 `processes=32,lockstep=1` 实际走并行采集： [parallel_collect.py:480](../../hsbg/az/train/parallel_collect.py#L480) 固定 `seat=cfg.learner_seat`，[650–666行](../../hsbg/az/train/parallel_collect.py#L650-L666) 注入非 learner 人类盘面，[696–766行](../../hsbg/az/train/parallel_collect.py#L696-L766) 由 bot/冻结策略推进其他座；多进程并不是多 learner。
- **准确口径**：B14 可简称“1 learner vs 5 human + 2 bot”，但5是候选注入席数、p=.9且存在注入拒绝，并非每回合保证5个完整人类对手；底层仍是7个非学习对手座。固定盘面库可以提供体系压力，却不会学习、不会提供 learner 自己的购买/保留动作监督。每局仅1个学习座，按大厅学习座覆盖为1/8；这不等于 learner decisions/s 恰好降低8倍，也不能把同一大厅8条相关轨迹当8个独立样本。
- **历史不是猜测**：[B07 header](../../runs/az_stage300m_b07/history.jsonl#L1)、[B13 header](../../runs/az_stage300m_b13/history.jsonl#L1)、[B14 header](../../runs/az_stage300m_b14/history.jsonl#L1) 在本项均为 `opponent=bot, human_board_seats=5, human_board_p=.9, human_board_fidelity=full, lockstep=1`，且 `frozen_seats=script_seats=mirror_seats=0`。因此已核验的 B07/B13 正式 run **也不是8座 self-play**，没有证据称 B14 才失去共适应；不外推未审计的其他 run/所有历史阶段。
- **启动链证据**：[B07:51–59,91–101](../../scripts/run_stage300m_b07.sh#L51-L101)、[B13:89–99,121–141](../../scripts/run_stage300m_b13.sh#L89-L141)、[B14:116–125,150–178](../../scripts/run_stage300m_b14.sh#L116-L178) 都设5席并调用通用 launcher；[run_stage300m.sh:111](../../scripts/run_stage300m.sh#L111) 调用 [train_block_clean.sh:199–213](../../scripts/train_block_clean.sh#L199-L213)，后者硬编码 `--opponent bot --human-board-p 0.9`。不能仅设置 `OPPONENT=self` 环境变量就宣称已改为自对弈。
- **因果边界**：bot 不具备本次31套目标的自适应体系教学，固定人盘只改变压力；这削弱体系探索、保留与反馈循环，放大 soft 无 keep 和 rank-only credit 的问题。既不能断言单 learner 理论上绝不可能学会体系，也不能断言 self-play 本身就能确保31套。原根因表第6项仅归为“训练/评估分布”、原阶段3固定5 human+2 bot，均低估了这个结构限制，现以 P0 和阶段0路线门禁补正。

## 4. B15 新训练计划（可执行，不修改当前 B14）

### 阶段0：短跑诊断与训练形态对照（B15 必做；预算按实测重估）

**目的**：同时核验 keep/credit、传递链和单 learner 限制；不能预设继续5 human+2 bot。以下先做吞吐/稳定性 smoke，再做等 learner decisions 与等 GPU-hours 两种对照；原四臂各1M已合计4M，新增形态对照另计，不再承诺总1–3M/1–2小时。

**新增0-A：self-play / 多 learner 小规模对照，决定主训练形态。** 同一 B13 起点、配对seed、相同优化与偏置，先32–64大厅/臂：基线为原单 learner；候选A为 `opponent=self`、8 learner、关闭人盘/镜像/冻结/脚本注入。显式使用已支持 self 的逐局/非 lockstep 路径（[parallel_collect.py:67–77](../../hsbg/az/train/parallel_collect.py#L67-L77)），不能沿用单座 lockstep 并只改名义参数；记录每局实际 learner seat 集合和 PPO records 来源。2–4 learner + 4–6 bot/human 可作后续折中，但目前未核验为开箱配置，必须先实现/测试 learner 集合、排除对这些座的注入、每座 rank/GAE/aux 对齐；冻结/mirror 席不算 learner。

smoke 通过后各跑0.25–1M learner decisions，至少3个seed；报告大厅/s、learner终局/s、learner decisions/s、GPU-hours/M decisions、显存、KL/entropy、截断/illegal和31套结构覆盖。门禁：8座来源真实可追踪、无跨座credit污染、illegal=0、无OOM/NaN，KL/entropy满足后续护栏；同预算结构不退化且成本可接受，**A可作为B15主训练形态，优先验证而非默认沿用B14**。不通过则查明采集兼容问题或选B；不能把无多座records的运行当A通过。self路径当前禁止旧shaper/tier tracker（[ppo.py:4651–4659](../../hsbg/az/train/ppo.py#L4651-L4659)），阶段1/2新增aux/reward必须逐座迁移验证后才能接入。

|路线|收益|成本/风险与决定|
|---|---|---|
|A：8座 self-play（可再扩历史checkpoint league）|每大厅最多8条 learner 轨迹，增强样本覆盖与共适应，真实卡池竞争；不再依赖固定人盘作为唯一压力。|策略推理席数增加，大厅吞吐预计下降；非平稳、相关样本、同质塌缩风险仍在，不保证31套探索。训练成本记为 **x = A的GPU-hours/M learner decisions ÷ 单learner基线同指标**，x由阶段0实测，不能武断写8×；同大厅预算另报耗时倍数。|
|B：单learner + comp-scripted opponents/league + 辅助目标/可选合法BC|复用现有单座采集，通常成本较低；引入会构筑体系的脚本或历史策略轮换，配合阶段1/2 keep、credit及受控BC提供学习信号。|仍仅1条learner轨迹/大厅，固定脚本也不会共适应；可能仍学不会体系。不得仅增加人盘或mirror注入冒充多learner，BC沿用阶段2的小权重/防退化限制。|

**原keep/credit对照保留**（在选定形态中复验，原B14形态仅作基线）：

1. 固定 B13 起点、seed、384 games；四臂各1M：`W=0/2 soft/2 must/2 soft+eval-bias-off`。使用 `scripts/run_stage300m_b14.sh` 的环境，但写到新 OUT（例如 `runs/b15_diag_*`），不触碰 B14。
2. 每局记录：第一次承诺的 comp、每次 bias 命中动作及实际 action、核心买成、卖出、t9/t12/t15 board keep、beneficiary、amp、payoff、最终 strength/rank。新增只读分析脚本建议 `scripts/b15_comp_trace.py`，输入 `history.jsonl` + point `lineups.json`。
3. 检查 `pack_records_arrays`/lockstep 的 final 四字段和 seat mapping：随机抽样100局逐条对比 actor episode JSON；验证 `comp_plan_cXX` 与实际 action 的 precision/recall。

**通过标准**：must 相对 soft 的 keep≥3 提升≥10pp且 illegal=0；soft hit→实际买 precision≥0.25；四个 final 字段非零率符合终局可达率；eval on/off 环境 hash 一致。否则先修 plumbing，不进入规模训练。

### 阶段1：采集/保留修复（B15 必做，4–8小时，约5–10M）

**代码/配置改变（在新 B15 分支/OUT，不动 B14）**：

1. `comp_plan_bias.py` 增加 **soft keep protection**：对已承诺非 econ keep、真 amp、已触发 payoff 的 `A_SELL` 加负 bias（建议 `-0.8×W`，不是 mask）；设置 health≤12 或 turn>17 时释放保护，避免保守送死。对 board full 时允许按 spec 的 `keep_max_slots` 排除低置信/低匹配卡。
2. 为每套 comp 从 `comp_exec/comp_plans` 生成明确 `payoff` 集合（例如卡雷/活化艾泽里特/野火/小瞎眼/巢母等），不要用泛种族补位代替；每张 payoff 标注 `requires`（amp/mechanic/beneficiary）和 phase。soft 买权重建议 payoff=1.5×W，beneficiary=0.5×W，syn=0.8×W。
3. 将 `commit_min` 从1改为2，或使用“1核心+1独立受益者/amp”双证据；共享 econ 排除保留。加入 commitment confidence，防止 c25 等单卡过度吞噬样本。
4. `max_copies=2` 只限制同一 exact code；同时增加 `per_comp_budget` 和 `per_turn` action outcome 统计，避免循环件/受益者抢占全部行动。
5. B15 训练先用 `COMP_PLAN_MODE=must` 做 2–3M 结构 bootstrap，再切 `soft`；must 只允许目标买/EndTurn，保护 keep。不要把 must 直接部署。

**通过标准**：soft 采集 actual target-buy rate≥20%，keep≥3≥10%（前二盘面至少5%），benefit_ok≥20%，amp 后 syn action≥30%；rank 相对 control 允许下降≤0.3，entropy≥0.30、KL≤0.02、illegal=0。失败则退回 must 诊断并修规格/卡池，不提高 W。

### 阶段2：学习信号和信用分配（B15 必做，8–16小时，10–30M）

1. 在 `train_entity_sync.py`/PPO records 增加 episode/turn auxiliary target：`keep3@t12/t15`、`benefit_ok@t15`、`amp@t12`、`payoff_present@t15`、`growth=log1p(S_final)-log1p(S_t15)`。用 BCE/Huber aux，coef 从0.02 warm-up到0.05；不把它伪装成 rank reward。
2. 增加延迟、可解释的稠密 reward（仅训练）：首次达到 keep≥3 +0.10，benefit 达标 +0.10，payoff+required amp +0.15，t15 growth 的 clipped `0.05*log ratio`；重复事件不奖励，health≤12/late release 后不惩罚。reward 以每局归一化，保留 rank 主目标 0.7、体系目标0.3，避免纯规则策略。
3. 把终局 strength 小权重打开：`terminal_strength_coef=0.1`、`strength_reward_coef=0.05`，先不使用旧高幅 shaping（`DECISIONS.md` 已否决1e-3 shaping）。用 advantage normalization、per-game clipping，监控 value loss。
4. credit：按 turn/episode timebase 聚合 payoff bonus，而非 decision 数；或者把 bonus 反向分摊到“买核心/保留/补受益者”的最近3个动作。GAE仍可用，但记录 component advantage。
5. 可选 BC/search（B15 可选）：从31套沙盒提取**合法动作序列而非无限金币动作**，只做 on-policy 状态小权重 `bc_coef≤0.004`，禁止 warm-start；历史决策 D-20261030-05 已证明离线 BC 会压垮强度。

**通过标准**：10M frozen panel：keep≥3≥20%、benefit_ok≥30%、payoff+amp≥10%，t15 strength 不低于 control 90%，human rank Δ≤+0.3；aux AUC≥0.65；human/bot rank 差异不再随训练扩大。失败回退 aux/reward 权重各减半，不回到只加 W。

### 阶段3：规模化与防退化（B15 必做，300M learner decisions；按阶段0选定路线实测吞吐重估工期，不沿用单learner约7.5k dec/s的12–16小时预估）

1. 从通过阶段2的 checkpoint + trainer state 续训，固定 `COMP_PLAN_W=1.0–2.0`（不盲目3.0），训练时 soft keep保护；eval/deployment 默认 `W=0`，另跑 W-on diagnostic。
2. 每10M保存并选择 checkpoint：主排序 `keep3、benefit_ok、payoff、amp、t15 growth` 的几何均值，rank 作为硬护栏，而不是只选 rank 最优。每个点 human 512 + bot512，另做至少256全盘面 comp_match，不只 top2。
3. **训练形态由阶段0门禁决定，不固定5 human p=.9 + 2 bot。** A通过则以8座self-play为主，历史策略league/混合席位另做受控验证；B保留单learner时，必须在训练中持续加入 comp-scripted opponents/league（覆盖31套并记录各套曝光与对手版本），而非只每50M做一次评估/小课程，同时实施阶段1/2辅助信号。5 human+2 bot仅为对照或经验证的可选课程剂量；若仍是单learner且没有comp-scripted opponents/league，不得声称“确保31套学会”。对手曝光本身也不等于learner掌握。所有 eval 使用同一个 frozen env manifest，显式传 forced-upgrade、ban、comp-buy、comp-plan，human/bot固定面板保留，不与self-play内部rank混算。
4. 预注册止损：entropy<.30、KL>.02连续10 iter、value_loss>1.75、keep3连续30M无升且 rank下降>.3则冻结/回退到上一 checkpoint；不停止现有 B14。

**300M 通过标准（经验验收，不是先验“确保学会”）**：31套 pooled coverage 中，**每套至少 N=20 个由 learner 自己合法打出的合格终局**（预注册最低数，非统计充分性保证），该套 median keep≥3，并逐套报告 benefit_ok、payoff及required amp达标率。验收用 frozen checkpoint、W-off、独立于训练的seed；按 `(checkpoint,seed,game_id,seat)` 去重，每套至少来自20个不同大厅，不能将同大厅8座当8个独立成功。合格样本要求该套 keep≥3、benefit_ok、payoff及其requires成立；不计人类注入盘面、脚本/冻结对手盘面、沙盒直接发卡或W-on强制构筑，也不能只靠best-match标签凑数。逐套保留成功数/尝试数、learner seat与合法动作到终局的来源链；稀有套定向课程训练后必须在独立W-off评估复验。

原总体护栏保留且只统计learner终局：全体前二盘面 keep≥3≥30%、benefit_ok≥50%、真amp≥25%、payoff+required amp≥20%；t15 growth 相对 control≥1.2×；human rank≤6.0且 top4不低于control−5pp；bot rank≤1.8、top4≥95%。另报所有learner终局的同口径指标，不只top2。若任一套不足N或结构条件失败，按该套定向scripted/搜索课程补采后重评，不宣称31/31已学会；A/B两路线遵守相同门槛。

## 5. 风险与取舍

- **牺牲即时 rank换体系**：明确允许阶段1/2 human rank 暂时最多+0.3；以 keep/benefit/payoff 的 pooled 指标约束，避免“强但非体系”。
- **规则过拟合/关闭即回退**：所有 bias 只用于采集塑形；训练完必须 W-off 评估。如果 W-off 结构掉回0，说明是规则依赖，应提高 aux/合法 on-policy 数据，而不是增大 W。
- **payoff 误标**：payoff 必须来自实际 engine state 触发条件，逐套写 `requires`，并跑单套/全套机制回归；低质量同种族卡只能低权重。
- **human/bot 分化**：双面板独立报告；固定席位和 p；不能用 bot rank 代替 human。按 D-20261028-01 的教训，任何对手剂量改动都要新 decision 记录和独立 A/B。
- **eval 不一致**：建立 env manifest hash，eval 命令显式 export 所有 HSBRSIM_*；发现 tier5=0 或 payload missing 立即标记无效，不纳入曲线。

## 6. 附录：关键命令和复现建议

```bash
# 只读规格/沙盒回归（不触碰 B14）
PYTHONPATH=rust/python:. python scripts/check_comp_exec.py
PYTHONPATH=rust/python:. python scripts/comp_run2.py --all --turns 12
python tools/gen_comp_bias.py --check

# B15 阶段0的单learner基线示例（不是self-play；必须新 OUT，禁止复用 B14）
# self-play需独立B15入口显式 --opponent self --lockstep 0 并关闭对手注入，
# 先核验每局8个learner seat records；原launcher硬编码bot，OPPONENT=self无效。
OUT=runs/b15_diag_soft COMP_PLAN_W=2 COMP_PLAN_MODE=soft STOP=1000000 \
  TAG=b15_diag_soft bash scripts/run_stage300m_b14.sh
OUT=runs/b15_diag_must COMP_PLAN_W=2 COMP_PLAN_MODE=must STOP=1000000 \
  TAG=b15_diag_must bash scripts/run_stage300m_b14.sh

# 只读检查运行参数与结构
head -1 runs/az_stage300m_b14/history.jsonl
sed -n '1,24p' runs/az_stage300m_b14/points.jsonl
python scripts/point_report.py --help
```

**证据文件索引**：`docs/_history/B14_DESIGN.md`（设计、A/B、route2、监控）；`docs/_history/DEV_STATUS_2026-11-10.md` §7.4–7.5（route2/A-B）；`docs/DECISIONS.md` D-20261028-01、D-20261030-05（对手与 BC 经验）；`runs/comp_eval_vs_sandbox.md`（真实/沙盒差异）；`runs/comp_sim_report.md`（31/31机制 oracle）；`runs/az_stage300m_b14/points.jsonl`、`history.jsonl`、`runs/point_reports/az_stage300m_b14/*/lineups.json`（正式曲线与盘面）。

## 最终判定

31套“能成型”与“会被 PPO 学会”是两个问题：沙盒证明的是引擎链路，B14 只把采样概率推向买卡/打出，且 B14 的 rank-only 延迟信用没有把核心保留、受益者补足、payoff兑现绑定起来。B14 200M+仍是数值牌堆并非静默传递 bug 的主要表现，而是**soft 采集偏置缺少保留与终局体系学习目标**。此外，B14 与已核验的 B07/B13 均是**单learner vs固定人盘/bot分布**，不是8座自对弈；缺失多座学习与共适应放大上述 keep/credit 缺口。B15 应按阶段0→1→2→3执行：先用小规模self-play/多learner对照决定主训练形态与成本，保留单learner则必须引入comp-scripted opponents/league；再实测 action outcome、加入 soft keep/payoff 与延迟辅助目标，最终以每套至少N=20个learner自己打出的独立合法终局及keep/benefit/payoff验收，而非把人类盘面库覆盖当成策略学会。

---

## 7. 执行进展（2026-11-11 09:25，B14 已停止，B15 stage0 已跑）

- **B14**：于 263.65M 停止；选中 **130M** checkpoint（human rank 5.594 / top4 25.0% / strength 504.5 / tier5 78.6% / bot win 57.3%），归档到 `runs/b14_best/model.pt` + `selection.json`（sha256 见目录）。
- **B15 stage0-self**：`runs/b15_stage0_self_w0`，B13 起点、8 learner、`--opponent self --lockstep 0`、无人类盘面注入；306,507 decisions / 249s ≈ **1.23k dec/s**，illegal=0，records=decisions（8 座均产生轨迹）。
- **B15 stage0-single**：`runs/b15_stage0_single_w0`，B14 形态 1 learner vs 5 human + 2 bot、W=0；1,022,567 decisions / 230s ≈ 4.45k dec/s，illegal=0。
- **B15 stage0-soft-keep**：`runs/b15_stage0_soft_keep`，W=2.0 soft + `keep_w=0.8`；1,021,446 decisions / 228s ≈ 4.48k dec/s，`comp_plan_soft_keep` 最后一次 14,910 次卖出负 bias，illegal=0；final human 96 rank 5.667 / top4 21.9% / strength 508 / tier5 70.0% / survive12 29.2%。48 局前二结构仍为 keep≥3 0/44、benefit_ok 2/44、真 amp 2/44，说明 1M 级别 keep 保护尚不足以改终局。
- **B15 stage0-must**：`runs/b15_stage0_must`，W=2.0 must；1M decisions，protect≈22.7k，illegal=0；final human 96 rank 5.833 / top4 24.0% / strength 463.5 / tier5 60.0%。
- **B15 stage1-scripted**：`runs/b15_stage1_script_keep`，5 human + 2 comp-scripted，W=2.0 soft + keep_w=0.8；2M decisions / 504s ≈ 4.0k dec/s，final human 96 rank **6.240** / top4 9.4% / strength 395.5 —— **scripted 对手单独接入会压垮短期 rank，不能直接扩到 300M**。
- **当前 B15 stage1 keep**：`runs/b15_stage1_soft_keep_10m`，从 soft-keep 1M 续训，5 human + 2 bot、W=2.0 soft + keep_w=0.8、无 scripted；目标 9M learner decisions（累计 10M），约 5.8k dec/s，运行中。它是 keep 保护的 10M 级 arm，尚未达到阶段2 aux/reward。
- **代码**：`--comp-plan-keep-w` 已实现为 soft 卖出负 logit（默认0，向后兼容），must 不受影响；tests 23 passed；commit `dace005`。B15 还没有接 aux target/dense reward；按门禁，阶段1 未通过前不应直接启动 300M。
- **B15 stage1 keep 10M**：`runs/b15_stage1_soft_keep_10m` 完成（9.006M 新增，累计约 10M）；final human 96 rank **6.083** / top4 **13.5%** / strength **370.5** / tier5 62.1% / survive12 22.9%，illegal=0。**阶段1 keep-only gate 未通过**；不能据此扩 300M，下一关是阶段2 aux/reward（keep/benefit/payoff/growth）。`scripts/b15_status_report.py` 已用于短跑报告；30 分钟定时任务改为 B15 阶段进展。
- **B15 stage2 delayed reward（已实现）**：`--comp-final-coef` 在 lockstep/串行/并行三路径把终局
  `0.4*keep≥3 + 0.4*benefit_ok + 0.2*amp` 作为最后一步 reward 回填；`comp_plan_final_bonus` 统计已进入
  history（1M pilot 最后 iter=166），commit `2480a8a`。1M pilot（`runs/b15_stage2_final_1m`，B13 起点）
  final human 96 rank 5.896 / top4 16.7% / strength 431.0 / tier5 64.8%；随后从该点续训
  `runs/b15_stage2_final_10m`（9M 新增，W=2 soft + keep_w=0.8 + final_coef=0.3，单 learner 5 human+2 bot），
  目标累计 10M 后做 gate；仍**未启动 300M**。
- **B15 stage2 comp aux（已实现）**：新增独立 4 维 `comp_head`（keep3/benefit_ok/amp/growth），
  与 B14 ceiling head 解耦；`--comp-aux-coef` 在 lockstep/并行采集回填终局目标，BCE/BCE/BCE/smoothL1
  加入 PPO total；checkpoint 缺少 comp_head 时 attach 零初始化头。commit `4e1d5d4`。
  当前 `runs/b15_stage2_final_10m` 仍是 **delayed-only** 臂；aux 臂待其结束后从该 checkpoint 续训。
- **B15 aux 链路修复**：`process_pool._batch_arrays`/父进程合并、`pack_records_arrays`/`build_batch_from_arrays`
  已补齐 `final_keep3/final_benefit_ok`；aux target 现在穿过 shm/worker 合并。smoke 中 comp_head 权重非零，
  证明 aux loss 真训练；`comp_aux_loss/coef/rows` 已提升到 history（commit `f7ca15e`）。
  当前 `runs/b15_stage2_aux_10m` 运行中（从 delayed-only 1.45M 续训 8.5M，aux=0.05、final=0.3、keep=0.8），
  已完成 ≥0.29M，illegal=0；10M gate 后再做 31 套 W-off 验收。
- **aux 已验证生效**：重启后 `runs/b15_stage2_aux_10m_v2` 的 history 首次出现
  `comp_aux_loss=1.92`、`comp_aux_coef=0.05`、`comp_aux_rows=256`，证明 aux 目标/头/loss
  真正进入训练；此前缺失是旧 run 早于 target 传递修复。当前 v2 从 0.24M 继续，目标累计 10M。
- **W-off 验收工具**：`scripts/b15_comp_eval.py` 可对 checkpoint 跑 W=0/W>0 的 N 局 learner
  终局，按 31 套统计 keep≥3+benefit 合格数/payoff proxy/amp；48/96 局 smoke 已跑通。当前模型
  2.6M W-off 96 局仍 **0 套合格**（amp 极少），说明 0.05 aux/0.3 final 强度不足，已切换强 reward 臂：
  `runs/b15_stage2_aux_strong`（从 2.6M 续训，W=2/keep=1.0/final=0.8/aux=0.1，含 payoff 组合项）。
  最终验收需 `--games 1024+` 以满足每套 N=20。
- **strong 软臂结果**：`runs/b15_stage2_aux_strong` 在 2.25M 停止；其 1.6M W-off 96 局仍 0 合格，
  说明更强 soft reward 在短程仍不足以形成体系。已切换 **must bootstrap**：
  `runs/b15_stage2_must_boot`（从 strong checkpoint 续训 3M，W=2 must，keep=1，final=0.8，aux=0.1），
  实测 `comp_plan_must=219`、`protect=23531`、`illegal=0`、`comp_aux_loss≈1.0`；用来强制产生目标买卡/
  keep 轨迹，之后再切回 soft 10M，而不是直接扩 300M。
- **must v2 结果**：`runs/b15_stage2_must_boot_v2`（新增 must bootstrap：无承诺时强制买
  放大器/loop/core）3M 完成；`must≈1,955/iter`，aux≈0.6，illegal=0，但 final human 96
  rank **6.260** / top4 14.6% / strength 287.5；**W-off 96 局 31 套合格数仍 0**。
  结论：must 约束能在对局内强制买卡，但移除 mask 后不能迁移到 W-off 策略；继续同方向
  加约束/加 coef 无效。下一步应做 action-level trace 或 self-play/BC，而不是扩 300M。
- **self-play 试探**：`runs/b15_selfplay_aux_1m` 从 B14 best 起步、8 座 self-play、16 processes；
  125k 时 history 无 `comp_aux_loss`/`comp_plan_*`，说明 comp_plan/aux 没有作用到 self-play 各 seat
  （只对单 learner 路径接通），已停止；继续跑无法验证假设。下一步先修 self-play 多 seat 注入，
  或直接做 action-level trace/BC。
- **self-play v2 结果**：`runs/b15_selfplay_aux_1m_v2` 1M 完成；comp_plan 统计已回传
  （`soft_keep≈13k`），但 `comp_plan_aux_targets=0`、`comp_aux_loss=None`；W-off 96 局
  31 套合格数仍 **0**。A 路线小规模 self-play 也未能产生可验收阵容，说明当前动作/奖励/
  观测组合不足以自发形成 31 套体系。下一步必须转向 BC/沙盒轨迹或直接动作标签课程，
  否则继续加训练量/系数没有依据。
- **self-play v2 1M 结果**：`runs/b15_selfplay_aux_1m_v2` 完成 1.016M；comp_plan 统计已确认
  （soft_keep≈13k），但 `comp_plan_aux_targets=0`、`comp_aux_loss=None`，W-off 96 局 31 套
  合格数仍 **0**。A 路线 1M self-play 也未能产生可验收阵容；下一步转 BC/沙盒教师轨迹，
  不再重复无依据的 RL 扩量。
- **BC 教师数据尝试**：新增 `scripts/gen_comp_bc.py`，用 `comp_scripts.CompPolicy` 作教师，
  在完整 8 座对局中记录 obs/mask/action 与终局 keep/benefit/amp/payoff 标签。
  smoke（A/B 各 1–2 局，hybrid=1/0）教师自身终局合格数仍为 **0**，说明 comp_scripts
  教师也达不到 keep≥3+benefit；不能直接拿它做 BC。下一步改用 `comp_lab`/沙盒的
  31/31 理想盘面 + 手工注入动作轨迹作为教师，或先修 comp_scripts 的终局目标。
- **P0 根因（2026-11-11）**：旧 `data/comp_bias.json` 的 31 套 keep 在**当前 engine 卡池**
  中全部不足 3 张（31/31 keep<3；多套为 0），因此 B14/B15 的 keep/benefit 在物理上不可达，
  这解释了 soft/must/self-play/teacher 全部 0 合格。已新增
  `tools/gen_comp_bias_current.py`，从当前 `data/comp_plans.json` + engine pool 重建
  `data/comp_bias_current.json`：31/31 套 keep≥3（unresolved=0）。
  后续 B15 训练/评测必须用 `HSBRSIM_COMP_PLAN_SPEC=data/comp_bias_current.json`；
  旧 `comp_bias.json` 只保留历史对照，不再用于 B15 验收。
- **当前 spec 教师 smoke**：`scripts/gen_comp_bias_bc.py` 用 current spec 跑 comp_lab 教师，
  已出现 plan 30 keep=3；说明新 spec 的 keep/benefit 口径可达。下一步在以 current spec
  重训/重评前，不再用旧 spec 的 0 合格结论。
- **current spec 教师首次合格**：2026-11-11 12:59，`gen_comp_bias_bc.py` 用
  `data/comp_bias_current.json` 跑 comp_lab 教师（01/25/30，各 2 seeds，15 turns）：
  25 亡灵-永恒骑士 2 局 **keep=3 + benefit_ok + payoff**；01 keep=1、30 keep=3 benefit=false。
  这是旧 spec 下从未出现过的正结果，证明“旧卡池不可达”是主因；后续 W-off/BC 均用 current spec。
- **current spec 首个 5M 结果**：`runs/b15_current_spec_5m`（B14 best 起步，current spec，
  W=2/keep=1/final=0.8/aux=0.1）5M 完成。human 96：rank **5.958** / top4 17.7% /
  strength 413.0 / tier5 59.2% / survive12 29.2%。W-off 96 局 31 套合格数仍 **0**，
  但教师用同一 current spec 已出现 keep3+benefit+payoff；说明 5M learner 仍不足。
  已从该 checkpoint+trainer 续训到累计 10M：`runs/b15_current_spec_10m`。
- **current spec 教师数据集（初版）**：`gen_comp_bias_bc.py` 31 套 ×2 seeds ×15 turns，
  808 条决策 / 62 局，其中 **9 局 qualified（keep3+benefit）且 payoff=9**；
  但多数套仍 keep=0/1（comp_plans 教师构造不完整），不能直接作为 31 套全量 BC。
  需要先修 plan 构造/补种子，再生成每套足够的教师局；当前仅作为“正样本存在”的证据。
- **current spec 10M 续训**：`runs/b15_current_spec_10m` 进行中（累计约 0.48M 时 aux≈0.67）。
- **current spec 10M 结果**：`runs/b15_current_spec_10m` 累计 10.04M；human 96 rank **5.917**
  / top4 15.6% / strength 434.0 / tier5 67.2% / survive12 18.8%；W-off 96 局 31 套合格仍 **0**。
  soft 10M 仍不足以形成体系；已从该 checkpoint+trainer 切到 **current spec must bootstrap 3M**
  （`runs/b15_current_spec_must_3m`，W=2 must/keep=1/final=0.8/aux=0.1），这是旧 must 之后第一次
  在物理可达 spec 下做强制启动。
- **current spec must 3M 结果**：`runs/b15_current_spec_must_3m`（10M checkpoint 续训）3.0M；
  final human 96 rank **6.260** / top4 11.5% / strength 342.0；W-off 96 局 31 套合格仍 **0**。
  current spec 可达，但 must mask 仍不能迁移到 W-off。
- **小规模 comp BC**：`scripts/comp_bc_pretrain.py` 用教师 147 条合格决策做 masked CE，
  200 步 train acc=1.0；W-off 96 局仍 0 合格（过拟合小样本、无泛化）。
  需要更大/更均衡的教师数据（每套 N=20）和更强正则，当前 9/62 教师正样本不够。
- **W-off human-board 暴露先决条件**：`b15_comp_eval_human.py` 在训练同分布（5 human boards）
  下评估 B14 best 与 current spec 10M：两者都 **0 套合格**，learner 中位死亡回合≈11、
  tier 中位≈2，几乎没有 t5+；说明“过早死亡/低本”是比奖励更强的先决瓶颈，不是单纯 keep 偏置。
- **survival curriculum 5M**：`runs/b15_survival_5m`（B14 best 起步，current spec，W=2/keep=1/
  final=0.8/aux=0.1，但 `HB_SEATS=3 HB_P=0.5 HB_SAMPLE=p50`）已启动；先让 learner 活到 t5+，
  再检验阵容，而不是在 5 human p75 下继续硬训。
- **survival 早期结果**：`runs/b15_survival_5m` 在 0.31M 时用同课程（3 human/p0.5/p50）W-off：
  rank **3.31** / top4 **79.2%** / 死亡回合 13 / strength 744；但 tier_p50_t12=3、tier_p50_t15=2、
  t5@t15=0，W-off 31 套合格仍 0。说明降人类压力成功解决“过早死亡”，下一瓶颈是**升本/t5 速度**，
  不是 keep 偏置本身。继续 5M 观察 tier 是否上升。
- **修正（重要）**：`runs/b15_survival_5m/model.pt` 是启动时的 `snapshots/step_000001`（14:26），
  训练中不会原地更新；此前对 0.31M/1.46M “survival 早期 rank3.31/tier3” 的评估实际上
  评估的是 **step_000001**，不是当前权重，不能作为 5M 结论。训练中的最新权重在
  `latest.json -> snapshots/step_*`；最终只以训练结束后的 `model.pt`/final eval 为准。
- **survival 5M 最终结果**：`runs/b15_survival_5m` 5M；canonical human 96（5 human p75）
  rank **5.875** / top4 13.5% / strength 484 / t5@t15 61.2% / survive12 26.0%。
  同课程（3 human/p0.5/p50）96 局：rank **3.510** / top4 **77.1%** / death turn13 /
  strength707；但 tier_p50_t12=2、t5@t15=0、W-off 31 套合格仍 0。
  说明降压力能存活，但不能自动升本；已从该 checkpoint 续训 **tier 3M**
  （`runs/b15_tier_3m`，TIER_COEF=0.8，3 human/p0.5/p50，current spec）。
- **tier 3M 结果**：`runs/b15_tier_3m`（survival checkpoint 续训，TIER_COEF=0.8，3 human/p0.5/p50）
  3.06M；canonical human 96 rank **5.771** / top4 **25.0%** / strength430 / t5@t15 67.2% /
  survive12 29.2%。同课程 easy 96：rank **3.302** / top4 **86.5%**，但 tier_p50_t12/t15 仍 **2**、
  t5@t15=0、W-off 31 套合格仍 **0**。TIER_COEF 未把本数抬起来；下一瓶颈仍是升本执行，需要
  更强的强制升本/升本课程或从更高本 checkpoint 起步，而不是继续同配方加训练量。
- **按用户要求：强制升本 + 成长曲线奖励**：已把 `FORCED_UPGRADE_MARGIN` 设为 **-3**（更早允许强制
  upgrade），`LATE_GROWTH_COEF=0.5`（终局成长曲线 log(s15)-log(s8) 奖励），从 `b15_tier_3m`
  checkpoint+trainer 续训 `runs/b15_tier_growth_5m`（current spec，3 human/p0.5/p50，
  W=2/keep=1/final=0.8/aux=0.1/TIER_COEF=0.8），5M。启动 0.29M 时 `tier_hits≈687`、aux≈0.82。
- **成长奖励存活门（修正用户指出的问题）**：旧 `late-growth` 用首帧→末帧 strength，死亡早也拿 growth；
  已加 `--late-growth-min-turn`（默认 15）：只有末帧 turn>=15 才给 growth/shadow/log-ratio；
  并启用 `LATE_ALIVE_BONUS=0.2`、`LATE_DEATH_PENALTY=0.3`。这样“活到 t15”是拿成长奖的前提，
  早死不但没有成长奖还扣分。旧无门 run `runs/b15_tier_growth_5m` 已停止；新 run
  `runs/b15_tier_growth_gated_5m` 从 tier_3m 续训 5M（forced margin=-3 + growth gate）。
- **人类轨迹对 growth gate 的校准**：`data/real_library/library_real_quasi_full.jsonl` 188 局，
  最大 turn 分布：>=12 **62.8%**、>=13 **43.6%**、>=14 21.8%、**>=15 仅 9.6%**；
  t8→t12 有 110 局（中位增长 15.2×），t8→t15 只有 17 局（99.2×）。因此 **min_turn=15 太稀疏**：
  90% 局拿不到 growth 梯度。改为：
  `LATE_GROWTH_MIN_TURN=12`（growth 主门，覆盖 63% 人类局），`LATE_ALIVE_MIN_TURN=15`
  （额外 alive bonus 只给活到 t15 的 10%），`death_penalty` 只罚 <12；并修正 s8 为
  **首个 turn>=8 的帧**，不再用首帧。新 run `runs/b15_growth12_5m`（从 tier_3m 续训 5M）。
- **growth12 5M 结果**：`runs/b15_growth12_5m`（growth min12、alive min15、death<12、forced margin -3）
  5M；canonical human 96 rank **5.833** / top4 21.9% / strength391.5 / t5@t15 61.9% / survive12 27.1%。
  easy 同课程 96：rank **3.448** / top4 **84.4%** / death turn12 / tier_p50_t12/t15 **2** / t5=0；
  W-off 31 套合格仍 **0**。min12 让成长奖覆盖变密，但**没有把 tier 从 2 抬起来**；下一杠杆是
  让升本真正可支付（升级折扣/金币课程/更高本教师 BC），而不是继续加 growth 系数。
- **强制升本 eval 修正（用户指出）**：此前 W-off/human eval 没有设 `HSBRSIM_FORCE_UPGRADE=1`，
  所以 tier_p50 显示 2；实际训练/部署是开强制升本的。对 `b15_growth12_5m` 96 局同课程加
  `HSBRSIM_FORCE_UPGRADE=1` 后：**tier_p50_t12/t15=5、t5@t15=100%、rank3.51/top4 78.1%**。
  即“tier 上不去”是 eval 漏开规则，不是策略/课程问题。`b15_comp_eval*.py` 已默认补该 env。
  因此下一阶段不再做 tier 课程；焦点变为 **t5 上为什么仍 0 套 keep/benefit**。
- **Stage C0 已启动**：`runs/b15_t5_comp_must_2m`，从 `b15_growth12_5m` checkpoint+trainer，
  current spec，`COMP_PLAN_MODE=must/W=2/keep=1/final=0.8/aux=0.1`，
  `FORCED_UPGRADE=1 margin=-3 max_tier=5`，`TIER_COEF=0`（到 5 本后策略接管），
  3 human/p0.5/p50，2M。启动 0.087M 时 must≈802/iter、protect≈39k、aux≈1.08。
- **t5 must 2M 结果**：`runs/b15_t5_comp_must_2m` 完成；canonical human 96 rank **6.469** /
  top4 **8.3%** / strength309；W-off+easy（强制升本）rank3.54/top4 79.2%、t5@t15 100%，
  但 31 套合格仍 **0**；W-on must 48 也 0（amp 有出现，keep3+benefit 无）。
  结论：t5 到达已不是问题；must 强制买卡既压 rank，又不能形成合格 keep/benefit。
  下一臂不应再用 must，转 **t5 teacher BC/soft 精调**，并先补教师数据。
- **教师数据 off-by-one 修复**：`gen_comp_bias_bc.py`/`gen_comp_lab_bc.py` 对 `state.player_json`
  的 board card 又 +1，导致 teacher keep_hits 恒 0/1；改为直接使用 board card（已含 code）。
  comp02 复测 keep_hits 0→**5**。正在重新生成 31 套×5 seeds 的 teacher 数据
  （`data/comp_bias_bc20`），再扩到每套 N=20。
- **教师数据 v2（off-by-one 修复后）**：`data/comp_bias_bc20` 31 套×5 seeds×15 turns，
  155 局 / 3689 决策；**32 局 qualified（keep3+benefit+payoff）**，但只覆盖 8 套
  （05/07/15/20/26/28/08/14），其余 23 套 0 合格；离开“每套 N=20”还很远。
  下一步：对教师 plan 直接注入 current spec 的 keep/amp 卡（绕过 name 解析），目标每套 N=20；
  在此之前不做 BC/300M。
- **direct ideal teacher 打通**：新增 `scripts/gen_ideal_comp_bc.py`，直接按 current spec 的
  keep/amp code 注入手牌并打出，绕过 name 解析。smoke 4 局：1 局 comp01
  keep3+benefit+payoff（keep_hits5）；comp02 keep7/benefit_n3 但 min_count 更高。
  正在生成 31 套×20 局（`data/ideal_comp_bc`），目标每套 N=20 合格教师终局。
- **direct ideal teacher 完整 31×20 结果**：`data/ideal_comp_bc` 620 局 / 4458 决策；
  **395 局 qualified（keep3+benefit+payoff）**，覆盖 23/31 套；8 套为 0：
  02/04/11/16/21/23/29/30（beneficiary race min_count 4–5，7 张终局盘面常只有 3 个该种族）。
  尝试补 beneficiary 种族卡仍只得到 benefit_n=3；需要直接修 current spec 的 beneficiary
  口径或改成“beneficiary 卡集合”教师，而不是继续加种子。每套 N=20 仍未达到，BC/300M 暂缓。
- **ideal teacher 合并**：`data/ideal_comp_bc_all` 800 局 / 5682 决策，**527 qualified**，
  31/31 套都有合格局（每套 13–20，尚未全部 N=20）。
- **全量 comp BC 失败**：`comp_bc_pretrain` 用 527 合格局训练 500 步，train acc=1.0；
  easy W-off 96 局 rank **7.625** / top4 **0%** / death turn8 / strength42 —— 严重灾难性遗忘。
  原因：无 holdout、纯 CE 过拟合、未锚定原策略；不能用于 gate/300M。
  下一步 BC 必须加 holdout/early-stop/KL anchor，或回到 soft PPO；不能直接用当前 BC。
- **holdout+KL BC 结果**：`comp_bc_pretrain` 新实现（10% episode holdout、KL anchor、early stop）
  用 527 合格 teacher 局训练 300 步；val CE 3.67→0.90，但 W-off 96 局 rank **7.833** /
  top4 **0%** / death turn6 / survive12 **0%** —— 仍灾难性遗忘。synthetic teacher 动作分布
  与真实对局差异太大，不能直接做全模型 BC；下一步只能做小 head/aux 或极低 lr + 更强 KL，
  否则放弃 action BC，回到 soft PPO/课程。
- **comp head BC（冻结主干）成功**：`scripts/comp_head_bc.py` 用 527 合格 teacher 局只训练
  4 维 comp_head，val BCE 1.03→**0.2475**、三分类 acc **0.901**；主干动作策略不变，
  因此不会重演全模型 BC 的灾难性遗忘。产物 `runs/b15_comp_head_bc/model.pt`。
  下一步：把该 head 作为 PPO aux/引导（而非替换动作），或用其预测做 comp-aware 采样，
  再 soft PPO；仍不得直接 300M。
- **head-guided PPO 3M 已启动**：`runs/b15_head_guided_3m` 从 comp-head-BC checkpoint
  （`runs/b15_comp_head_bc/model.pt`，val acc0.901）+ growth12 trainer 续训；current spec，
  soft W=2/keep=1/final=.8/**aux=0.3**，forced margin=-3 max5，3 human/p0.5/p50，3M。
  启动 46k 时 aux≈0.90、6.5k dec/s。目的：用已学会的 comp head 作强 aux/表征引导，
  先保住 rank，再看 W-off 是否出现 keep/benefit；仍不启动 300M。
- **head-guided 3M 结果**：`runs/b15_head_guided_3m`（comp head BC val0.901，aux=0.3）
  3.03M；canonical human 96 rank **5.896** / top4 18.75% / strength415；easy 96 rank
  **3.469** / top4 **78.1%** / death turn13 / t5@t15 78.3%；W-off 31 套合格仍 **0**，
  但 amp 出现明显增多（龙 8 局、机械4局等）。head aux 保住了 rank，但仍不产生 keep/benefit；
  下一步只能做 action-level 引导或改 acceptance/教师动作，不能直接 300M。
- **action-level 强 comp 引导**：`runs/b15_head_comp_strong_3m` 从 head-guided checkpoint 续训，
  current spec，`COMP_PLAN_W=4/keep=2/final=1.5/aux=0.3`，forced margin=-3 max5，
  3 human/p0.5/p50，3M；启动 0.186M 时 soft_keep≈18.8k、aux≈0.95。
  目的：在前一臂 rank 保住的基础上把 keep/benefit 动作真正压出来；若仍 0，则说明
  action bias 不足以形成阵容，需要改 acceptance/教师动作或回到 BC head 引导。
- **strong comp action 3M 结果**：`runs/b15_head_comp_strong_3m`（W4/keep2/final1.5/aux0.3）
  canonical rank5.875/top4 18.75%；easy rank3.646/top4 77.1%/t5@t15 87.9%；W-off 31 套合格仍
  **0**，但 amp 明显增加（机械7局、龙5局、抉择3局等）。强 action bias 仍只增加放大器，
  没有形成 keep≥3+benefit 的完整阵容；下一步需 action 级 candidate rerank 或改 acceptance。
- **roll-for-keep 引导**：`comp_plan_bias` 新增环境 `HSBRSIM_COMP_PLAN_ROLL_W`（默认 0，旧行为
  逐位不变；测试全绿）。当已承诺且目标 keep<3 时，对 A_REFRESH 加 `w*roll_w`，让策略刷新找
  核心/载体，而不是只等商店。新 run `runs/b15_comp_roll_3m`：从 strong comp 3M checkpoint
  + trainer，current spec，W=4/keep=2/final=1.5/aux=.3，**roll_w=2.0**，forced margin=-3，
  3 human/p0.5/p50，3M。目的：验证“买不到目标牌”是否是 W-off 0 的最后瓶颈。
- **roll-for-keep 3M 结果（失败）**：`runs/b15_comp_roll_3m` 3.015M；canonical human 96
  rank **7.021** / top4 **6.25%** / strength152 / t5@t15 27.6% / survive12 8.3%。
  强刷新（cycle≈6.9–7.9k、soft_keep 降到 9.8k）把经济和存活打崩；不可继续。
  结论：W-off 0 不是“不会刷新”，而是目标牌经济/动作序列问题；继续加 roll/W 反向。
  下一步必须改 action candidate rerank 或 acceptance，不再用更强 bias。
- **用户授权覆盖 gate，B15 300M 已启动**：`runs/b15_300m_override`，从 `b15_head_guided_3m`
  checkpoint+trainer；current spec，soft W=2/keep=1/final=.8/**aux=.3**；forced upgrade
  margin=-3 max5；easy human 3/p0.5/p50；growth min12/alive15；`STOP=300,000,000`，
  `MAX_UPDATES=10000`，`MINUTES=1500`，snapshot-every=500。启动 0.23M 时 aux≈0.93、
  illegal=0、约 3.9k dec/s；按此速 300M 约 20–22 小时。训练中每 30 分钟汇报；最终仍按
  31 套 N=20 W-off 如实验收，不把未达标说成完成。
- **300M override 首个 10M eval**：`ckpt_010007469` human panel 96 局（degraded human boards）：
  model_mean_rank **5.635**、top4 **25.0%**、illegal=0；与 B14 best（5.594/25.0%）接近。
  训练继续；首个 10M 未出现大幅退化。完整 JSON 在 `runs/b15_300m_override/eval/human_010007469.json`。
- **300M override 100M eval**：`ckpt_100042800` human panel 96 局：rank **5.833**、top4 **16.7%**、
  illegal=0；较 90M（5.969/12.5%）回升，但仍低于 10M（5.635/25%）。训练继续。
- **160M 中途 W-off 分析（回答“是否有平均强度>1000 的套路”）**：160M checkpoint 96 局 easy W-off：
  rank3.438/top4 80.2%、t5@t15 100%；**keep≥3+benefit 合格仍 0**。
  若按“最像哪套”的粗标签统计：中位强度 686.5、25/96 局强度≥1000；
  龙-希望信使 17 局 mean1265（max6621）、机械-磁力/法术 15 局 mean1356（max7816）、
  亡灵-永恒骑士 6 局 mean1729，但这些局的 keep/benefit 不合格，只是“牌面接近”。
  结论：**没有经过 keep/benefit 验证的“套路阵容”**；高强局是通用高强/近似标签，不是完整体系。
- **Phase A 已实现**：`scripts/b15_comp_review.py`（只读）把 quality/lineups 盘面按 current spec
  评成 true/near/generic，计算 K/B/A/L/P/S/V/T、逐局 score、per-comp aggregate，并按
  `0.55 near + 0.25 mean_score + 0.20 coverage_gap` 选下一 target。`tests/test_b15_comp_review.py` 4 项全绿。
  在 `runs/b15_human_eval/override160.json` 96 局上跑通：无 true；初步 target=20（但 n=1，Phase A
  小样本 selector 仅供参考）；输出 `artifacts/b15_curriculum/phase_a_override160.{json,md}`。
  下一步 Phase B：采集 t5/8/12/15 快照与 action ledger，并给 selector 加小样本收缩。
- **B15 300M override 完成**：`runs/b15_300m_override` 于 2026-11-12 21:17:58 到
  **300,004,194 decisions**，illegal=0；final eval panel human 96：rank **6.073**、top4
  **19.79%**、strength398.5、t5@t15 62.3%、survive12 22.9%；最后一个 10M eval 5.875/14.58%。
  300M 是按用户明确授权覆盖 gate 启动；正式 W-off 31 套 N=20 正在跑（1200 局）。
  最终文档在 W-off 完成后补全。
- **B15 300M final W-off（1200 局，强制升本）**：rank **3.567**、top4 **77.75%**、
  strength p50 630.5、t5@t15 95.2%、survive12 74.3%；keep 分布：0=201、1=850、2=144、3=5；
  **keep≥3+benefit 合格 = 0**；31 套中 15 套对局数 <20（N=20 未满足），30 套有样本。
  高强局仍多（303/1200 强度≥1000），但没有验证通过的完整阵容。
  产品/训练结论：300M 训练完成，**31 套 N=20 验收未通过**；下一步按单套课程 Phase B-D 修正。
- **Phase B 进行中**：
  - `parallel_collect` 新增 `HSBRSIM_COMP_REVIEW=1` 采集：t5/8/12/15 player_json 快照
    （board/hand/shop/tier/health/gold/strength）+ 每步 action ledger + 终局快照；默认关闭，
    不改变旧训练路径。
  - `b15_comp_review` 支持 comp_review：真成型要求 t8/t12 或 t12/t15 至少两个相邻快照
    keep>=2；否则 true 降 near；记录 snapshot_keep/shop_seen；selector 加 n/(n+20) 小样本收缩。
  - 新增 `--replay-out` 按 comp 写 replay 索引（kind/score/keep/strength/sustained）。
  - 7 项 review 测试 + `test_az_train.py` 全绿；1 局真实采集验证 t5/8/12 快照与 action ledger。
  - 160M 收缩后 target=26（n=1、near0，coverage gap 探索），不再选 n=1 的假 near。
- **Phase B 300M final replay dry-run**：对 300M final W-off 1200 盘面跑复盘/replay 索引：
  true=0、仅 near/generic；selector 收缩后 target=**24 龙-希望信使**
  （near 0.187、mean 0.247、coverage_gap 0.5）。产物
  `artifacts/b15_curriculum/phase_b_final300.{json,md}` 与 `replay_index_final300.json`。
  注：这是终局盘面 dry-run；真正的 t5/8/12/15+ledger 数据需 Phase C 采集。
- **Phase C dry-run 开始**：`comp_plan_bias` 新增 `HSBRSIM_COMP_PLAN_ONLY=<id>`，只保留目标套
  （默认不设置=31 套旧行为；测试 target-only 通过）。两套 1M：
  - comp24 龙-希望信使：从 300M + trainer，target_w=.25/keep=.1/final=.05/aux=.1，
    forced upgrade，3 human/p0.5/p50；1,011,210 decisions；final human panel rank6.135/top4 13.5%；
    W-off 320 局：comp24 n=48、keep3=1、benefit=0、qualified=0；整体 rank3.6/top4 75.3%、t5 86.3%。
  - comp20 野猪人-抉择：同配置 1,043,525 decisions；final human rank6.156/top4 16.7%；
    W-off 256 局待完成。
  结论：低权重 target-only 1M 没有把 near 变成 true，且全局 rank 下降；需考虑更像 action-level
  rerank/更强 target 课程，不能把 1M 当作学会。
- **Phase C dry-run 第二套 comp20**：`runs/b15_phasec_20_1m` 1,043,525 decisions；final human
  rank6.156/top4 16.7%；W-off 256 局：comp20 **n=15（<20）**、keep3=1、benefit=0、qualified=0；
  整体 rank3.43/top4 82.0%、t5 92.9%、survive12 79.3%。两套 dry-run 均未把 near 变 true：
  低权重 target-only 1M 不足以学会；全局 rank 也下降。下一步需 action-level 或更强 target 课程，
  并补足每套 N=20 采样（comp20 只有 15）。
- **Phase C comp24 强 target-only 1M**：`runs/b15_phasec_24_strong_1m`（W=1.0/keep=.5/final=.2/
  aux=.2）1,005,798 decisions；final human rank **5.760**/top4 **22.9%**（比 300M 的 6.073/19.8
  好），W-off 320 局整体 rank3.472/top4 80.3%；但 comp24 n=53、keep3=0、benefit=0、
  comp24 qualified=0，全局仅 1 套偶然合格。结论：更强 target 改善了通用 rank，但仍不能把
  comp24 变成 keep3+benefit；单套弱/强 target-only 1M 都不够，需 action-level rerank 或改 acceptance。
- **Phase C comp24 + step reward 1M**：`runs/b15_phasec_24_step_1m`，目标 comp24，
  W=.5/keep=.1/final=.05/aux=.1 + `HSBRSIM_COMP_STEP_REWARD=.05`（每次 keep 增加/benefit/amp
  增量给 dense bonus）；1,0xx,xxx decisions；final human rank **5.917**/top4 **15.6%**、
  strength501.5；W-off 320 局整体 rank3.469/top4 80.6%；comp24 **n=52、keep3=1、benefit=0、
  qualified=0**。dense step reward 仍未把 benefit 拉起来；不再继续同方向盲试。
- **Phase C action-level candidate rerank（eval 试点）**：`PPOSelfPlayPolicy` 新增
  `HSBRSIM_COMP_RERANK_K`（默认 0）：对 top-k 合法动作 clone state 后 step，用 comp head
  预测 keep3+benefit+0.5*amp 重排；仅 eval，默认训练路径不变。300M checkpoint W-off：
  12 局 comp24 n=4、keep3=0；96 局 comp24 **n=20**、keep3=1、benefit=0、qualified=0，
  整体 rank3.740/top4 71.9%。候选 rerank 仍未把 benefit 拉起来；说明即使动作级搜索，
  comp head 的终局预测也不足以形成真阵容（或预测/动作空间不匹配）。下一步转 acceptance/
  卡池可达性审计，不再继续同方向盲训。
- **Phase B 持久化修复**：发现 comp_review 只存在 `meta`，而训练 JSONL 会 strip `games_meta`；
  新增 `HSBRSIM_COMP_REVIEW_DUMP=<dir>`，每个 collect batch 把 games_meta 落盘为
  `games_meta_<ms>.jsonl`；`b15_comp_review` 支持 JSONL 输入。2 局 smoke：370 decisions、
  games_meta 2 局可复盘、replay 索引正常。默认关闭，不影响训练。
- Phase B 复盘 smoke 发现：`player_json`/`game.view` 在动作决策点 shop 仍为空（不在招募可见窗口），
  因此当前快照能记录 board/hand/tier/action，但 **shop_seen 仍不可用**；需要后续在
  recruit/shop 阶段单独采样，不能把空 shop 解释为“目标卡 0 出现”。代码已支持可选 shop 覆盖，
  默认不改变训练。
- Phase B shop 采样二次尝试：新增 `comp_review.shops`（每次决策前若 `game.view` 有 shop 就记录
  turn/shop/gold），`b15_comp_review` 优先用它算 shop_seen。2 局 smoke 中 learned policy 在该
  决策点仍未出现非空 shop（shops=0），因此仍无法证明目标卡出现率；这是采集窗口问题，
  不是“目标卡不存在”。下一步需要专门的 recruit/shop 采样钩子或引擎侧 shop offer 日志。
- **B 方向：tier5 可达性审计（重大发现）**：固定 `FORCED_UPGRADE_MAX_TIER=5` 时，comp03 喝茶流、
  comp15 野猪人手牌宝石、comp29 鱼人招潮者 的目标 keep 卡中 **tier<=5 仅 2 张**，物理上不可能凑
  keep>=3；另有 23 套只有 3–4 张 <=t5，容错极低。报告
  `artifacts/b15_curriculum/tier5_reachability.md`。这解释了部分 W-off 0；先在 300M 上做
  `HSBRSIM_FORCED_UPGRADE_MAX_TIER=6` 的只读对照 eval（256 局）验证，不改 300M。
- **tier6 对照 eval（300M，256 局）**：`HSBRSIM_FORCE_UPGRADE_MAX_TIER=6`，整体 rank3.723/
  top4 73.0%、t5 97.1%；comp03 n=4、keep3=0；comp15 n=1、keep3=0；comp29 无样本；
  qualified 仍 0。说明把上限从 5 放到 6 本身不够（策略仍不买/凑不齐），但 tier5 审计确认
  03/15/29 在 t5 物理不可达，B 方向仍需改 keep 集合或提高上限+更强目标动作。
- **B 可达性校验工具**：`tools/check_comp_t5_reachability.py`；`--max-tier 5` 结果 **25/31 可达**：
  03、11、15、16、23、29 不可达（03/15/29 keep<=t5 不足 3；11/16/23 beneficiary card 在 tier6）；
  `--max-tier 6` 结果 **31/31 可达**。因此 B 的最小修法是：**要么允许 tier6，要么排除/替换这 6 套**；
  仅改 keep 集合不足，因为 11/16/23 的 beneficiary 卡本身在 tier6。当前 tier6 对照 eval 仍 0 合格，
  说明可达性修完后还需要动作/课程信号，但先固定 spec 可达性是必要的。
- **B1 tier6 单套验证 comp11**：`runs/b15_phasec_11_t6_1m`，MAX_TIER=6，target comp11
  1,040,236 decisions；final human rank6.010/top4 17.7%；W-off 320 局（MAX_TIER=6）整体
  rank3.594/top4 80.0%、t5 97.8%；comp11 仍无样本，comp03/15/29 keep3=0；
  qualified=1（非目标套）。结论：tier6 让 spec 静态可达，但 1M 单套 target 仍不足以让
  comp11 成型；B 的“可达性”修完还需要动作/课程信号。
- **B2 执行**：`tools/derive_comp_spec_subset.py` 从 current spec 剔除 03/11/15/16/23/29，
  生成 `data/comp_bias_current_25.json`（25 套）；`check_comp_t5_reachability` 校验
  **25/25 可达**（tier5）。已启动 300M 只读 W-off 640 局（B2 spec、tier5）作对照，
  不改 300M。后续验收口径改为 B2 的 25 套，每套 N=20；仍不把未达标说成完成。
- **B2 300M 只读 W-off（25 套 spec，tier5，640 局）**：rank3.545/top4 77.3%、t5 95.0%、
  survive12 74.8%；**qualified=0**；16/25 套样本 <20（N=20 未满足）。B2 spec 静态 25/25 可达，
  但只读 W-off 仍 0 合格；确认“可达性修好”不等于“策略学会”。下一步仍按 25 套补足 N=20
  并做单套课程，不能把 B2 spec 当作完成。
- **B2 复盘/selector**：640 局 W-off 用 25 套 spec 复盘：true=0，仅 near/generic；
  selector 目标 **24 龙-希望信使**（n=194、near .227、mean .267、coverage_gap .5）。
  产物 `artifacts/b15_curriculum/b2_25_review.{json,md}`、`b2_25_replay.json`。
  后续 B2 单套课程从 comp24 开始，仍按 N=20 验收。
- **B2-课程 comp24 3M**：`runs/b15_b2course_24_3m`，从 comp24 strong 1M checkpoint 继续，
  spec25/target-only W1.0/keep.5/final.2/aux.2/step.05，forced tier5，3 human/p0.5/p50；
  3,042,378 decisions；final human panel rank **6.073**/top4 **13.5%**、strength402.5；
  W-off 320 局（B2 spec）进行中。更长课程没有改善 final human，待 W-off 结果。
- **B2-课程 comp24 3M W-off（B2 spec，tier5，320 局）**：整体 rank3.400/top4 80.6%、
  t5 89.2%、survive12 79.7%；comp24 **n=49、keep3=1、benefit=0、qualified=0**；
  18/25 套样本<20。3M 更长 target 课程仍未产生合格 comp24；继续同方向无依据。
- **acceptance 放宽（用户选择改 acceptance）**：新增 `scripts/b15_relaxed_accept.py`，可按
  keep 阈值 + benefit/amp + N=20 + qual 阈值统计。对 B2 640 局：
  - `keep>=2 & (benefit|amp)`，N>=20、qual>=12：**2/25 PASS**（comp24 n112 qual20；comp25 n49 qual16）；
  - `keep>=1 & benefit`：1/25 PASS（comp25）；
  - `keep>=1 & any`：9/25 PASS（含 comp24/25/17/20/01/08/07/28/05）。
  严格 keep3+benefit 仍 0。当前建议 interim acceptance：**keep>=2 + (benefit|amp) + N>=20 + qual>=12**，
  它在 B2 25 套上可执行但不等于全部学会；后续仍需单套课程。
- **放宽 acceptance 对照**：keep>=2 + (benefit|amp)、N>=20、qual>=12：
  - 300M final（31 套）：2/31
  - B2 640 局（25 套）：2/25（comp24/25）
  - comp24 3M 课程（25 套）：0/25
  - comp24 strong 1M（31 套）：0/31
  说明：3M 课程反而损失了 B2 下 comp24 的部分成型；放宽口径后仍不是“全学会”，但可用于
  识别 partial 套（comp24/25）。
- **acceptance 统一进 eval**：`b15_comp_eval_human.py` 新增 `--spec/--accept-min-keep/
  --accept-mode/--accept-min-qual/--judge`；不再硬编码 current spec；输出新增
  `keep>=2&(benefit|amp)` 列和 relaxed 判定。12 局 smoke（B2 spec）正确显示 25 套/relaxed 0/25；
  后续 B2 课程评估统一用该口径。默认 strict 行为保留，避免误改旧报告。
- **低压力 bot-only + continue-until-t15 训练模式**：
  - 引擎新增 `continue_until_turn`：只剩 1 名玩家且 turn < N 时，不立刻 GameOver，用最近淘汰者
    （即第二名）的 last_board 作为 ghost 继续；`max_turns` 仍可设 15 收尾。Rust 22 lib tests 全绿。
  - Python `game_rules` 支持 `HSBRSIM_CONTINUE_UNTIL_TURN` / `HSBRSIM_MAX_TURNS`；launcher
    支持 `TERMINAL_STRENGTH_COEF` / `RANK_UTILITY_COEF`。
  - 首个 1M：`runs/b15_lowpressure_1m`，bot-only（HB seats=0）、soft comp W1.0、B2 spec25、
    continue/max turn15、rank_util=0、terminal_strength=.5、late_growth=.5；final human panel
    rank **5.948**/top4 **19.8%**（比 300M 6.073/19.8 rank 略好）；bot-only t15 W-off 进行中。
- **低压力 1M bot-only t15 W-off（320 局）**：`continue_until_turn=15/max_turns=15`、HB seats=0、
  B2 spec25、soft W1.0；rank **1.584**、top4 **99.1%**、t5 99.7%、survive12 99.7%、
  death_turn_p50 15；但 relaxed keep2+(benefit|amp) **0/25**，keep2 仅 42/320，
  k2ba 24；说明 low-pressure 目标成功（几乎都活到 15/第一），但阵容仍未学出；
  需要在这种低压力下加入目标 comp 的逐决策/动作信号，或重新设计 reward 权重。
- **低压力 300M 启动（reward 偏强度）**：从 `b15_lowpressure_1m` 续训 `runs/b15_lowpressure_300m`：
  bot-only（HB seats=0）、soft comp W1.0/B2 spec25、continue/max turn15、forced tier5；
  `RANK_UTILITY_COEF=0`（rank 不作为 reward，仅保留 critic 辅助头）、
  `TERMINAL_STRENGTH_COEF=2.0`、`LATE_GROWTH_COEF=1.0`、late alive bonus、step reward .05；
  `STOP=300M`、max updates=10000、minutes=1500。启动 0.25M 时 5.5k dec/s、aux .515。
  30 分钟汇报已恢复（schedule-eef0...）。
- **低压力 300M 10M t15 W-off（320 局）**：rank1.625/top4 99.1%、survive12 99.4%、
  death_turn_p50 15、strength p50 604.5；relaxed keep≥2+(benefit|amp) **0/25**。
  低压力/15 回合目标稳定达成，但 comp 结构仍未出现；继续 300M 预算观察。
- **低压力 300M 20M t15 W-off（319 局）**：rank1.643/top4 99.06%、t5 99.3%、
  survive12 99.7%、strength p50 604.0；relaxed keep≥2+(benefit|amp) **0/25**。
  20M 仍只有低压力/强度，没有 comp 结构；继续预算观察。
- **低压力 300M 30M t15 W-off（320 局）**：rank1.494/top4 100%、t5 99.6%、
  survive12 99.7%、strength p50 **671.0**（20M 604→30M 671，强度在增长）；
  relaxed keep≥2+(benefit|amp) 仍 **0/25**。低压力下强度奖励有效，但 comp 结构仍未出现；
  继续预算观察强度是否转化为目标卡组合。
- **低压力 300M 50M t15 W-off（320 局）**：rank1.613/top4 99.7%、t5 99.3%、
  survive12 99.4%、strength p50 **621.0**（30M 671→50M 621，回落）；relaxed **0/25**。
  50M human eval 5.917/11.5%。强度奖励没有持续转化为更高 t15 强度/comp；继续预算但记录。
- **低压力 300M 60M t15 W-off（320 局）**：rank1.534/top4 99.4%、t5/survive 100%、
  strength p50 **663.0**（50M 621→60M 663）；relaxed keep≥2+(benefit|amp) **1/25 PASS**：
  **comp24 龙-希望信使 n=57、qual=17、mean_keep1.42、max keep4**。这是低压力课程第一次
  出现可验收的 partial comp；其余 24 套仍未过。继续 300M 预算观察是否扩散。
- **低压力 300M 完成（final）**：`runs/b15_lowpressure_300m` 300,059,105 decisions，
  elapsed 79428s，illegal=0；final human 96 rank **5.781**/top4 **17.7%**（panel 6.032/16.8）。
  final t15 bot-only W-off 320 局：rank1.541/top4 98.4%、t5 99.3%、survive12 99.1%、
  strength p50 **630.0**；relaxed keep≥2+(benefit|amp) **0/25**（comp24 n58 qual9，
  差 3 个 qual）。历程峰值：250M 2/25（comp17+comp24），60–240M 多次 1/25（comp24）；
  说明强度/课程能产生间歇 partial comp，但不能在 300M 内稳定扩散。300M 后无训练，定时任务暂停。
- **终局阵容可视化**：`scripts/b15_lineup_viz.py` 生成低压力 300M final W-off 的
  `lineups_lp300m_strength.png`（按强度 top10）与 `lineups_lp300m_comp.png`（按 comp 接近度 top10），
  含 strength 分布、keep 分布、strength-vs-keep；高强局 keep0/1，comp-near 局 keep2/3 但
  benefit/payoff 不成立。
- **重大 eval bug：加重护手未在 W-off eval 中 ban**。训练 launcher 默认 ban `BG36_MagicItem_414`
  （Weighted Gauntlet），但 `b15_comp_eval_human` 未传 `HSBRSIM_BAN_TRINKETS`，导致 eval 允许该
  trinket；25,242 的 top 盘面 7 个随从全 ~3,585/3,591，正好是 +7/+7 每回合翻倍（7*2^9=3584）
  的指纹，不是 comp。修正 eval 默认 ban 后，final 320 局 max 从 25,242 降到 **13,329**，
  median 828.5、p90 1,674；comp24 反而 **1/25 PASS**（不再 0/25）。此前 high-strength 图表和
  final 0/25 结论受此污染，已生成 ban 后的正确图表/HTML/CSV。
- **13k 高强的真正来源：Orb of the Unknown 绕过 offer-only ban**。即使设置
  `HSBRSIM_BAN_TRINKETS=BG36_MagicItem_414`，`lp300m_ban_trinket320` 的 top 盘面仍带
  trinket 3037（加重护手），因为旧 ban 只过滤 `offer_trinkets`，而 `Orb of the Unknown`
  的 `grant_trinket` 路径未检查。已把 ban 移入 `trinket_eligible`，重编译引擎；32 局 smoke
  3037=0；clean 320 局 max **4,407**、median 824.5、p90 1,689、≥10k 0，comp **0/25**。
  此前 13k 仍是加重护手（Orb 获取），不是 comp；25k 与 13k 只是获取回合/叠层不同。
- **B15 v2 启动（2026-11-15 19:24）**：`runs/b15_lowpressure_300m_v2`，从 final 300M
  checkpoint 续训（fresh optimizer），固定 ban `BG36_MagicItem_414`；LR **6e-6**（min ratio 0.8），
  KL anchor β **0.3 → 0.3**（iterations 100000，不衰减）；其余同低压力配方（W1/keep0.2/t15/
  bot-only/rank0/strength2/growth1）。首 5 iter ~6.0k dec/s，illegal=0，anchor_coef=0.3。
- **2026-11-16 14:32 用户决策**：版本基线锁定实际 `37.0.2.256589`；下一步先补采 clean replay。AGENTS 已更新授权。
- **v2 暂停**：244,343,077 decisions（约 244M），最新 model/trainer 12:16；用户要求暂停，未完成 300M。
- **Astra/DeepSeek 两轮终审**：设计/实现已完成，但 Astra 两轮均 **FAIL**（BC、split 泄漏、guard、strict payoff、gate、free/ban、BC 回滚、版本冲突等），未启动课程训练。
- **capture pilot**：320 游戏采集到 8 条 capture，`clean_verified=False`、`replay_ready=0`；真实 mask/state replay 仍不足，不能训练。
- **2026-11-16 继续修复结果**：capture 数量问题已修到 320（`artifacts/b15_replay_v4/validate.json`：
  320/320 episodes/groups 通过引擎校验，ban_hits=0）；但 **strict_success=0 / replay_ready=0**。
  目标 comp24 capture（soft W2/keep0.5）64 局仅 19 条通过引擎校验、0 strict success；
  `COMP_PLAN_MODE=must` capture 启动即 actor exit=1（未产生数据）。
  Astra V3 仍 FAIL；未启动课程训练。
- **一周前 best ckpt 搜索（2026-11-09/10）**：最好 human rank 为 `runs/az_stage300m_b13/eval/ckpt_080005726.pt`
  （80M，5.5104 / top4 0.2083）；次优 `az_stage300m_b12/eval/ckpt_040016216.pt`（5.5729）。
- **B13-80M A bias 复测**：free_base 96 局 rank2.0208/top4.9688，free_upbias w0.5
  rank1.8854/top4 1.0；但两者 `upgrades_total=162` 完全相同、`upgrade_bias_meta=None`，
  A3 upgrade_gain=0.0000、A4 tier3@t12=-0.0312 → **bias 在 eval 中实际未生效**，不是
  checkpoint 差异；rollback 无法证明 A 失败/success。需先修 eval 的 upgrade bias 激活。
- **2026-11-17 训练启动（无 A，B13-80M，早期升本奖励 + comp20 目标奖励）**：
  `runs/b15_replay_comp20_300m_v7`，CK=B13-80M（5.5104），fresh optimizer，LR=3e-6，
  forced_upgrade=0，UPGRADE_BIAS_W=0，EARLY_UPGRADE_REWARD=0.3，
  TARGET_REWARD_COEF=0.4/COMP=20，REPLAY_MANIFEST=v5/COMP=20/BC=0.001，
  LATE_GROWTH_COEF=0（避免与 target G 双计），ban BG36，bot-only t15，300M 目标。
  首 3 iter ~5.6k dec/s，illegal=0。
- **2026-11-17 17:00 强化升本奖励训练**：`runs/b15_replay_comp20_upreward_300m`，从 B13-80M
  重启；无 A（UPGRADE_BIAS_W=0）、FORCED_UPGRADE=0；`UPGRADE_REWARD=0.3` +
  `EARLY_UPGRADE_REWARD=0.7`（turn2–8）；target comp20 0.4，replay BC 0.001；300M 预算。
  首 4 iter ~6.3k dec/s，upgrade_hits≈687，illegal=0。
- **2026-11-18 09:01 B15 comp20 强化升本奖励 300M 完成**：300,008,574 decisions，iters=4008；
  final human 96 rank 5.677/ top4 22.9%、strength464.5、tier4+ 74%、survive12 26%；
  final t15 W-off 320 局 rank1.709/top4 99.1%、strength698、comp **1/25（comp24 n63 qual16）**；
  目标 comp20 **0/25**。upgrade_hits~1549、early_upg=0；说明强化升本能拉 strength/human，
  但没有转成目标 comp20；comp24 反而通过。
- **2026-11-18 09:32 B15 1M 小模型干净训练启动**：由 16.4M B15 checkpoint 结构化截断初始化
  （d_model128/n_layers4/heads4/ff512，1.064M params）；1 learner+7 bot PPO；rank 主奖励
  （RANK_UTILITY_COEF=1.0，terminal/late=0）；tier 目标 7:4,8:4,9:5,10:5,11:5,12:6,13:6,
  14:6,15:6，TIER_COEF=1.0 / penalty=.15 / spread=1；无 forced/A/comp/replay；ban BG36；
  LR=1e-4，PROCESSES=32；首 3 iter ~12.4k dec/s，illegal=0。
- **2026-11-18 13:48 全套路 comp-match 奖励接入**：新增 `hsbg/az/train/comp_match_reward.py` 与
  `docs/_history/B15_COMP_MATCH_REWARD.md`；按 25 套终局 keep 阵容计算 cover/precision/F1 + beneficiary/amp，
  公用卡 `w=1/(1+0.7*log1p(freq))` 降权；终局 `r=clip(0.3*S*(M-0.35),-0.4,0.4)`；
  从 16M tier run 34M checkpoint/trainer 续训 `runs/b15_16m_tier_compmatch_300m`，默认关闭时逐位等价。
- **2026-11-19 00:01 A-lite 50M 完成**：B13-80M 起点 + 人类盘面 + tier + comp20 稠密进度
  （coef0.2，每回合 delta），50,038,269 decisions；final human 96 **5.542 / 18.75%**、
  strength517、tier5@t15=0；与 B13 5.510/20.8 基本持平。tier hit 仍≈0（1/1554），
  comp_progress 统计未回传；不能证明 comp 学习有效。结论：A-lite 未超过基础模型，失败。
- **2026-11-19 19:22 人类盘面身材封顶 + 搜索叶值修正**：
  `human_board_pool` 支持 `HSBRSIM_HUMAN_BOARD_CAP_JSON` / `_FACTOR` / `_FLOOR`，
  按 B13 `by_turn.ours_p90 * 1.15` 缩放人类随从 atk/hp（不换卡/不改关键词）。
  B13 96 局：uncapped 5.688/22.9%；cap1.15 无搜索 5.302/21.9%；
  **cap1.15 + search tier/health 4.8125/39.6%、win6.25%**。
  搜索配对 Δ vs uncapped -0.875（95% CI -1.30..-0.46），首次显著正向。
- **2026-11-19 19:49 320 局确认**：cap1.15 无搜索 **5.091/30.9%**；cap1.15+search
  tier/health **4.791/40.3%**；配对 Δrank=-0.300，95% CI [-0.588,-0.013]，
  首个 320 局显著正向。搜索配置 turns1/topk8/pi_argmax/tier+.10/health+.05。
  下一步见 `docs/_history/B15_SEARCH_DISTILL_PLAN.md`：先做搜索蒸馏，不要直接 300M。
- **2026-11-19 20:30 Phase A 启动**：新增 `scripts/b15_collect_search_labels.py`（搜索教师
  π 采集）与 `scripts/b15_train_search_distill.py`（CE 蒸馏）；采集 1000 局 cap1.15
  human 面板，目标约 2.5万触发标签；随后 3 epoch CE，产出 model.pt 做 320 评估。
- **2026-11-19 22:08 Phase A 搜索蒸馏失败**：采集 1000 局 / 24,062 条搜索触发标签，
  3 epoch CE train1.405/val1.358；student（无搜索）human320 cap1.15 仅
  **7.975 / 0% top4 / 0 win / survive12=0**，完全崩溃。原因：只在触发状态上全模型
  fine-tune，缺少基础状态 replay/正则，发生灾难性遗忘；Phase A 失败，不进入 Phase B。
- **2026-11-19 22:24 搜索泄漏结论 + 干净 PPO 启动**：搜索 rollouts 在 discover/随机目标等
  hidden 节点暴露了未来结果，教师标签不可部署；CE 蒸馏因此崩坏（320 局 7.975/0%）。
  不再做 search CE。改为 B13-80M + 人类盘面 cap1.15（p75/full/5席）+ rank-only
  持续 PPO，无 tier/comp/A/search/replay/forced；`runs/b15_16m_cap_ppo_100m`，100M 诊断。
- **2026-11-20 04:01 干净 PPO 100M 完成**：100,012,409 decisions，iters1572，5.45k dec/s；
  final human96 4.896/37.5%；320 cap1.15 **5.031/36.6% / win7.81% / survive12 46.6%**；
  B13 基线 5.091/30.9%。20M 峰值 4.913/39.1% 仍最好。持续 PPO 平台确认，
  未超过 20M；建议保留 20M checkpoint。
- **2026-11-20 11:29 Firestone 1000 局 BC 数据集构建**：抓取 1000/1000（0 fail），
  解析 998 局，298,866 actions，21,365 board rows；动作+index 拼成
  `data/firestone_bc/bc_samples_firestone1000.jsonl.gz`（289,075 行）；经 MMR>=6000/
  动作白名单过滤后 **195,077 samples**，9 类分布 sell 18.6%、reroll 14.4%、buy_minion
  8.4%、play_spell 19.7%、play_minion 26.5%、upgrade 1.6%；card_valid 59.3%。
- **2026-11-20 12:40 Firestone BC 辅助 10M 完成**：从 20M checkpoint 起，BC_COEF=0.02，
  195k Firestone 样本；BC loss 9.94→4.57，moves/turn≈1.94（无 Move 爆炸）；
  human96 4.510/42.7%，human320 cap1.15 **4.869/38.1% / win8.1% / survive45%**；
  对比 20M 峰值 4.913/39.1% 基本持平（Δ-0.044，CI 跨0），BC 未带来提升。
- **2026-11-20 20:20 有效搜索单座位闭环成功**：`scripts/b15_collect_search_single_seat.py`，
  seat0=AZ PIMC（2 sims/1 det/rust），其余=引擎 bot；1000 局、1,005,345 decisions、
  **23,416 条搜索样本**、22.34 ms/search、illegal=0、523s；数据
  `runs/b15_search_single_seat_1000.npz`。证明 PIMC 数据路径可用；但 8 座全搜索
  约 8x 每局决策，当前串行实现太慢，需非对称/批量自博弈。
- **2026-11-20 20:40 非对称搜索轮换测试**：`b15_collect_search_single_seat.py` 支持每局
  轮换搜索座位，对手=引擎 bot；64 局、1,498 搜索样本、23.37 ms/决策、illegal=0，
  但搜索座位 **mean rank=7.98**（几乎全第8）；8 局也是 8.0。说明当前 net 叶评估器
  对引擎 bot 极弱，或搜索质量不足；搜索数据暂时不能当教师。冻结 net 对手 1 局 >5min，
  不可批量。下一步需在 human-board cap 面板上评估搜索，而不是 bot 面板。
- **2026-11-20 21:39 纯自博弈 PPO 尝试**：关闭搜索（SIMS=0），`--opponent self` + lockstep0；
  32 actor OOM，16 actor 启动成功但 5+ 分钟无第一个 iteration/history，采集路径卡住；
  已终止。说明当前 `train_entity_sync` 的自博弈采集在本配置下不可用，需换 BatchEnv
  或 frozen-opponent league；不能作为“继续自博弈”的直接路径。
- **2026-11-20 23:02 frozen-opponent league 300M 启动**：B15 20M 起点，16.4M，1 learner
  + **2 席冻结 20M** + 5 人类盘面 cap1.15，rank-only，无 tier/comp/A/search/BC/forced；
  `runs/b15_16m_frozen_league_300m_v3`；16 actors GPU5,6，learner7；首个 iter 99k，
  2.27k dec/s，illegal0，frozen_decisions=4147。历史 B04 同思路在 157M 判无效，需 320 复核。
- **2026-11-21 15:18 阶梯刷新 + 取消 KL anchor**：停止旧 300M run（~136M），从
  step_004101 续训；FROZEN_OPPONENT 换成 `ckpt_110023474.pt`，`ANCHOR_BETA=0`，
  其余不变；`runs/b15_16m_frozen_league_110_anchor0`，STOP=163M（补足总300M）。
  首个 iter 228k，2.2k dec/s，illegal0，frozen_decisions≈4.1k/iter。
- **2026-11-21 22:50 动态冻结 SOTA 联赛启动**：停止固定 110M 冻结 run（~77M 新段），
  从 step_006101 续训，改为每 10M 一个 block，FROZEN_OPPONENT 动态更新为当前 SOTA；
  block1 冻结 `ckpt_020020446.pt`（20M，4.666/45.6%），ANCHOR_BETA=0，
  `runs/b15_16m_dynamic_frozen_block1`。每 block 结束用 320 决定是否更新 SOTA。
- **2026-11-22 00:15 动态冻结 block1 失败**：block1 10M（从 step6101 续训、冻结 20M）
  human96 5.396/33.3%，human320 **5.119/34.1%**，低于 SOTA 20M 4.666/45.6%；
  判定失败，SOTA 不变。block2 从 SOTA20M checkpoint 重启（fresh optimizer），仍冻结
  20M、anchor0，`runs/b15_16m_dynamic_frozen_block2`，继续 10M/block。
- **2026-11-22 01:45 动态 block2 成功，刷新 SOTA**：block2（从 SOTA20M 重启，冻结20M，
  anchor0）10M 后 human320 **4.4875/46.875% / win14.7% / survive53.4%**，显著超过
  20M 4.666/45.6% 与 50M 4.716/45.9%；SOTA 更新为 block2。block3 从 block2 续训、
  FROZEN_OPPONENT=block2/model.pt，anchor0，`runs/b15_16m_dynamic_frozen_block3`。
- **2026-11-22 03:15 动态 block3 失败**：block3（从 block2 续训、冻结 block2、anchor0）10M
  human96 5.021/35.4%，human320 **4.766/42.2%**，低于 SOTA block2 4.4875/46.875%；
  判定失败，SOTA 保持 block2。动态联赛出现“冻结自身”退化，需要混合对手或不同冻结代。
- **2026-11-22 08:10 SOTA 池 + 报告**：新增 `data/sota_pool.json`（block2/20M/50M/old80M/old110M）；
  `frozen_opponent` 支持逗号分隔多模型、按冻结席轮换；block4 从 block2 起、冻结
  block2+50M、anchor0。SOTA 报告：`runs/b15_sota_report/SOTA_REPORT.md` + `strength_curve.png`。
- **2026-11-22 08:12 SOTA 报告**：SOTA block2 320 = 4.4875 / 46.875% / win14.7% / survive53.4%；
  96 局终局 comp_match：机械-手速磁力25、亡灵-永恒骑士19、龙-希望信使12、机械-磁力/法术8、
  野猪人-抉择7；keep≥3 占比0%，终局多为成长核心集合而非完整成型阵容。
- **2026-11-22 09:14 SOTA 池 block4 失败**：从 block2 起、冻结 block2+50M，10M 后 human320
  **4.675/43.75%**，低于 SOTA block2 4.4875/46.875%；SOTA 不变。block5 按池随机抽
  50M + old80M，从 block2 重启，继续 10M/block。
- **2026-11-22 11:20 SOTA 池 block5**：block5（block2 起点，冻结 50M+old80M）human320
  **4.522/48.1% / win10.9% / survive55.3%**；rank 未超 block2 4.4875，但 top4/survive 更好；
  加入 SOTA 池，SOTA 仍按 rank 保留 block2。block6 从 block2 起、随机冻结 old110+block5。
- **2026-11-22 12:44 SOTA 池 block6 失败**：冻结 old110+block5，10M 后 320 **4.7125/43.4%**，
  低于 SOTA block2；SOTA 不变。block7 从 block2 起、随机冻结 block5+old110，继续 10M/block。
- **2026-11-22 14:15 SOTA 池 block7 失败**：冻结 block5+old110，10M 后 320 **4.556/45.3%**，
  rank/top4 均未超 block2（4.4875/46.875%）；SOTA 不变。block8 从 block2 起、
  池随机冻结 50M+20M，继续 10M/block。
- **2026-11-22 15:44 SOTA 池 block8 失败**：冻结 50M+20M，10M 后 320 **4.7875/42.5%**，
  低于 SOTA block2 4.4875/46.875%；SOTA 不变。block6/7/8 连续失败，随机池抽样的
  期望提升尚未出现。
