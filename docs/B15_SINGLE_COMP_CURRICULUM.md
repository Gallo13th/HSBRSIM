# B15 单套阵容课程与复盘/回放设计

> 状态：设计稿；只描述下一步实现，不改变正在运行的 `runs/b15_300m_override`，不写入 `runs/`。

## 1. 目标与非目标

### 目标

把 31 套 `data/comp_bias_current.json`（实现中默认由 `CompPlanSpec` 读取的 current spec）变成**一次只训练一套、局后复盘再决定下一套**的课程。每批对局结束，依据 learner 的完整轨迹而不是单一强度或 amp 标签，找出实际最接近的阵容；若形成，则晋级该阵容，若失败则降低难度/回放而不是同时把 31 套 soft weight 加大。最终每套通过 `N=20` 局 W-off 验证，并保留全局策略能力。

具体成功定义：在 learner 不启用 comp bias（W-off）的独立评估中，一套阵容至少 20 局中 12 局达到“真成型”门槛（keep≥3、benefit 达标、amp/loop 兑现且 payoff 非零），并且 rank 不差于基线 gate。

### 非目标

* 不改卡池、引擎机制、current spec 的 31 套语义；不把“高强度”当成阵容证明。
* 不再把 `comp_plan_w`、`roll_w`、`must` 作为主要学习信号；它们只作课程的受控脚手架，且目标套外不启用。
* 不做全模型 teacher BC。已知 527 synthetic teacher 局会导致灾难性遗忘；只允许 PPO、冻结/小 comp head aux、低权重 replay。
* 不在 `runs/` 写设计产物；课程状态、回放索引应落在新的实验输出目录（例如 `artifacts/b15_curriculum/`，实现时由 CLI 指定）。

## 2. 复盘信号：从轨迹判断“实际出现最多”

### 2.1 每局必须保存的最小记录

在 `parallel_collect` 的 game meta 中增加纯 JSON `comp_review`（或单独 review 文件），不改变 PPO record 的动作契约：终局 board、t=5/8/12/15 的 board 快照，shop/hand 中目标卡的出现/购买/出售/refresh 统计，每个 learner action 的 action type、card code、turn、gold/health/tier，以及模型 comp-head 预测。只允许完整非截断局进入复盘；非法动作局丢弃。

每个 comp `c`、每个时间点 `t` 计算：

* `keep_t`：终局/中局 board+hand 中命中 `keep - econ` 的**去重卡数**；不把同卡复制误算多个槽位。另记 copies，观察是否达到 spec 的 `keep_max_slots`。
* `benefit_t`：按 spec beneficiary 的 `race|mechanic|card` 口径计数，且记录 `benefit_min`；不得用泛种族近似替代 card beneficiary。
* `amp_t`：真实放大器 code/机制在 board 上，及其发生过有效协同动作（触发 loop 或 play_then_sell）；仅 amp 不得算成型。
* `loop_t`：当前 phase 的 `loops[].buy` 在 board/hand 的命中，另记买入数、最终保留数、play-then-sell 完成数。
* `payoff_t`：`keep>=3 && benefit_ok && (amp有效 || loop有效)`；`payoff` 是组合兑现，不是三个二值的平均。
* `strength_t`：`log1p(sum(atk+hp))`，同时记录绝对 strength 与相对本局对手 p50；仅作结果质量项。
* `alive_t/survive_t`：在 t=12、15 是否仍存活/非截断；`tier_t`：强制升本打开时记录真实 tier，不能把 tier 2 的旧 eval 当训练事实。

中局采用“持续性”：同一 comp 在 t=8、12、15 的 `keep_t` 不应只在终局瞬间出现；至少两个相邻快照满足 `keep_t>=2` 才计入中局真信号。动作轨迹用于区分“看见”与“选择”：目标卡 shop 出现率、购买率、保留到终局率、刷新后命中率分别记录；只出现 amp 或只买一张通用高强卡均不能晋级。

### 2.2 真成型、近似标签与逐局分数

对每局每套 c，先做硬分类：

* **真成型（true）**：`keep_final>=3`；`benefit_final>=benefit_min`；至少一个 `amp_valid`（目标 amp 在 board 且有同机制卡/触发）或 `loop_valid>=1`；`payoff=1`；且 `survive12=1`。如果 spec 的 beneficiary `min_count>=4`，不得将 3 个宽泛种族卡升级为 true。
* **近似（near）**：满足 `keep_final>=3` 且 strength 位于本批 learner 强度 p50 以上，或 keep/benefit/amp 中两个分量达标，但缺 payoff/benefit/存活任一项。近似只用于选下一课程和 replay 优先级，永不记为合格。
* **通用/噪声（generic）**：仅 amp、仅高 strength、仅单一 race 或 `keep<2`；标签为 `generic`，分数上限 0.35。

建议归一化分项（均截断至 0..1）：

```
K = min(keep_final / 3, 1)
B = min(benefit_final / max(benefit_min,1), 1)
A = 1{amp_valid}
L = min(loop_valid / 2, 1)                 # loop/兑现动作
P = 1{payoff}
S = clip(log1p(strength_final)/log1p(1000), 0, 1)
V = 0.5*1{survive12}+0.5*1{survive15}
T = clip(tier15/5, 0, 1)                    # 只作质量，不替代成型
```

逐局 `score_c = 0.30K + 0.20B + 0.15A + 0.10L + 0.15P + 0.05S + 0.03V + 0.02T`。若 `generic`，乘 0.5；若 `true`，加 0.10（上限 1）。`true` 另有硬 gate，不可由高分替代。批次统计 `mean(score_c)`、`true_rate`、`near_rate`、`max_keep`、`payoff_rate`。

选择下一目标：先过滤 `true_rate>=0.10` 的已掌握套；在未掌握集合中最大化 `0.55*near_rate + 0.25*mean(score) + 0.20*coverage_gap`，其中 `coverage_gap` 优先 beneficiary/keep 缺口最大的套。若所有套 `near_rate<0.10`，选分数最高但仅进入 bootstrap 难度，不宣称学会。平分时按最久未训练、再按 comp id 稳定打破，避免 31 套被单一高强标签垄断。

## 3. 单套课程状态机

每个 comp 的持久状态（版本化 JSON）为：`UNSEEN -> BOOTSTRAP -> COMMITTED -> FORMING -> MASTERED`，失败边转 `RETRY`，连续失败后 `QUARANTINED`（只在回放中出现，等待 spec/可达性审计）。全局同时只有一个 `target_comp`；其它 30 套只作为 replay/负例，不加目标 bias。

### 3.1 难度与默认超参

* `human_seats`: 默认 3（learner 对 easy human seats），`p=0.50`；若三批连续存活率 `<0.60`，降为 2 seats/p=0.35；若 `true_rate>=0.35` 两批，升为 4 seats/p=0.65，再升 p=0.80。评估固定 W-off、96 局历史 panel；课程内每批 32 局。
* `quantile`: 选择目标前按上一批 `near/true` 的 score 分位数，bootstrap 用 p50 opponent strength，forming 用 p65，mastery 用 p75；不得直接按 strength 选择。
* `fixed_target_shop`: 默认 false。前两批只允许**观测/轻微候选 rerank**，不注入卡。若目标在两批均 `shop_seen<0.15` 且其 keep 缺口明确，开启 `target_shop_guidance=0.15`（只提高目标卡候选概率，不 mask、不保证购买）；绝不使用 global must。`roll` 引导上限等效 logit +0.25，且每回合最多 1 次，避免已知 roll_w=2.0 崩经济。
* 每阶段训练步数：`BOOTSTRAP=100k`、`COMMITTED=250k`、`FORMING=500k`；每 50k 做 32 局 review。单套最多 3 次 retry；每次失败把 bias/guide 减半并回放比例提高。
* `target_w=0.25`（只作用 target comp 的候选动作），`target_keep_w=0.10`，`comp_final_coef=0.05`，`comp_aux_coef=0.10` 起步；不得超过 `target_w=0.75/final=0.15/aux=0.30`。这些只是课程脚手架，不是最终 W-off 判据。

### 3.2 转移条件

* `UNSEEN -> BOOTSTRAP`：首次被 selector 选中。
* `BOOTSTRAP -> COMMITTED`：32 局中 `near_rate>=0.25` 或 `true_rate>=0.10`，且 survive12≥0.60、全局 rank gate 不退化。
* `COMMITTED -> FORMING`：连续两批 `true_rate>=0.20`、`payoff_rate>=0.15`、`max_keep>=3`；否则留在 committed。
* `FORMING -> MASTERED`：课程内一批 true≥0.35，且独立 W-off N=20 中 true≥12/20（benefit/keep/payoff 全硬通过）。
* 回退：任一批相对该 comp 最佳 true_rate 下降 >0.15，或全局 panel mean rank 变差 >0.5 / top4 下降 >10pp / survive12 下降 >10pp，则恢复上一个 checkpoint，阶段降一级，target guidance 减半。连续两次回退进入 `RETRY`，三次进入 `QUARANTINED` 并报告“不可证伪前需修 spec/可达性”，不继续加权。
* `MASTERED` 仍每 4 个其它 comp 课程抽 8 局 replay probe；若 W-off true_rate<0.40，标记 stale，回放但不覆盖 mastered checkpoint。

## 4. 复盘/回放主循环伪代码

```python
memory = ReplayBuffer(capacity=200_000, per_comp=4_000, seed=0)
state = load_curriculum_state()  # 31 states, target, checkpoint pointers
while not all(c.status == "MASTERED" for c in state.comps):
    target = select_target(state, memory)          # 只返回一套
    cfg = curriculum_config(target, state[target]) # seats/p/quantile/小引导
    games, meta = collect_batch(games=32, cfg=cfg, save_review=True)
    reviews = [review_game(g, current_spec) for g in games if g.complete]
    scores = aggregate_per_comp(reviews)            # true/near/generic + K/B/A/L/P/S/V/T
    state.observe(target, scores)
    memory.add(reviews, priority=priority(scores, target))

    # 训练：目标小批 + 旧阵容/普通局，禁止全量 teacher BC
    replay = memory.sample(batch=32, min_previous=8, target=target,
                           near_weight=2.0, true_weight=1.0, generic_weight=.25)
    train_steps(model, on_policy=games, replay=replay,
                kl_anchor=old_checkpoint, kl_coef=.02,
                comp_aux=.10, final_coef=.05)
    eval_result = eval_w_off(model, comp=target, games=20,
                             force_upgrade=True, human_seats=3, p=.5)
    global_result = eval_global_panel(model, games=96, force_upgrade=True)

    decision = gate(target, scores, eval_result, global_result)
    if decision.rollback:
        restore(state[target].last_good_checkpoint)
        state[target].retry += 1
    elif decision.mastered:
        state[target].status = "MASTERED"
        state[target].master_checkpoint = save_checkpoint_gated(model)
    else:
        state[target].stage = decision.next_stage
    save_curriculum_state(state)  # 不写 runs；输出目录由 --state-dir 指定
```

### 4.1 Replay 与避免遗忘

Replay item 至少含 `features/cards/mask/action/old_logprob/reward/game_id/comp_review_label/spec_hash/checkpoint_id`。优先级：目标 true 1.0、目标 near 2.0（最有学习价值）、其它 comp true 1.0、generic 0.25；每次 PPO update 至少 25% previous comps、10% ordinary W-off。每 100k 训练步做一次 anchor batch，对上一个 gated checkpoint 的 logits 做 masked KL，默认 `kl_coef=.02`，若 global gate 变差则升至 .05 而非提高 comp bias。

comp head 只预测 `[keep3, benefit_ok, amp_valid, payoff/strength]`，用轨迹真实标签和 10% holdout；`aux<=.10` 起步，验证集 CE/三分类 acc 连续两次变差即冻结 head。checkpoint gating 必须同时满足目标局部 gate 和全局 gate，保存 `model + optimizer + curriculum_state + spec_hash + replay_manifest`；任何未 gate checkpoint 不得成为下一阶段 anchor。

## 5. 与现有接口的衔接

* **current spec**：`CompPlanSpec` 继续读取 `data/comp_bias_current.json`（实现应显式传路径并记录 `spec_hash`）；复盘复用 `CompPlanSpec.final_metrics` 的 keep/benefit/amp 口径，但补上 loop/payoff/存活，修正 beneficiary min_count 不足时禁止“近似=真”。`scripts/comp_match.py` 的 `score_board` 可抽成纯函数，保留现有基础权重作诊断，不直接作为 gate。
* **forced upgrade**：课程和 W-off eval 都固定 `HSBRSIM_FORCE_UPGRADE=1`、margin=-3、max_tier=5；tier 只进 T 质量项，不能因 tier 高判定阵容成立。
* **comp_plan**：`comp_plan_bias.py` 的 soft bias 仅接受 `target_comp`/target spec 子集；默认 `mode=soft`、`w<=.25`、`max_per_turn=2`、health floor=12、late turn=17。`must` 和全局 bootstrap rewrite 禁用。现有 loop/synergy/beneficiary/keep protection 作为候选动作特征，新增 target-only 开关，不改变 W-off。
* **parallel_collect**：在现有 `_attach_comp_final_bonus` 后调用 review extractor；复用终局 `final_strength/final_tier/final_has_amp` 和 t15 采样，增加 t5/t8/t12 snapshots 与 action ledger。meta 通过 `aggregate_comp_plan` 汇总，review 另存避免膨胀 PPO record。
* **ppo.py/entity_model**：复用现有 `comp_final_coef`、`comp_aux_coef` 与 `forward_comp_model`；不新增全模型 CE。replay batch 走已有 `build_batch_from_records`，KL anchor 用同一 masked logits 工具；新增 config 只在课程 CLI 注入。
* **keep reward**：保留现有终局 `keep3/benefit/amp/payoff` bonus，但只作低权重 shaping；复盘的 `P` 必须要求组合兑现，不能让单项 bonus 替代 true gate。

## 6. 评估与 gate

1. **每套局部 gate**：课程结束独立跑 `N=20` W-off、强制升本、固定 seed 集；`true>=12`、`near+true>=16`、`payoff>=10`、`survive12>=12`，并输出逐局 keep/benefit/amp/loop/payoff。
2. **全局 gate**：96 局 canonical human panel，`mean_rank <= baseline_rank+0.50`、`top4 >= baseline_top4-0.10`、illegal=0、survive12 不降 >10pp；两次 eval 取均值，避免单 seed 晋级。
3. **反近似 gate**：任何 comp 若 strength≥1000 但 true=0，只记录 generic/near，明确报告“高强但不可复现”；不能靠重命名 comp 或提高 score 通过。
4. **失败回退**：先恢复最后 gated checkpoint，再减少 target guidance；不得恢复到未 gate checkpoint。每个 comp 最多 3 retry，之后做可达性/beneficiary 审计。

## 7. 分阶段实现计划（只设计，不执行）

### Phase A：纯复盘（无训练改动）

* 新建 `scripts/b15_comp_review.py`：`ReviewExtractor`、`score_game`、`aggregate_batch`、`select_target`；输入现有 board/trajectory JSON，输出每局每 comp 的 K/B/A/L/P/S/V/T 与 true/near/generic。
* 从 `scripts/comp_match.py` 抽纯函数并写 `tests/test_b15_comp_review.py`：cid+1、duplicate、beneficiary race/mechanic/card、近似不能 true、截断/空盘面。
* CLI：`--spec --input --out --target --force-upgrade`；不默认写 runs。

### Phase B：采集 ledger 与状态文件

* `hsbg/az/train/parallel_collect.py`：增加快照/动作 ledger hook 和 `comp_review` meta；`scripts/b15_curriculum.py` 实现 `ReplayBuffer`、`CurriculumState`、状态迁移与原子 JSON 保存。
* config/CLI：`--state-dir`、`--target-comp`、`--curriculum-stage`、`--target-guide-w`、`--replay-ratio`、`--kl-anchor`。
* 测试：多线程 meta 可 JSON 化、截断局不入 buffer、seed 重放一致、状态回滚原子性。

### Phase C：目标单套训练与 gates

* `comp_plan_bias.py` 增加 target-only view/每回合 cap；`ppo.py` 接受 replay 与 masked KL；复用现有 aux/head。新增 `scripts/b15_curriculum_train.py`，只在用户明确启动新实验时使用。
* 测试：target 不会给其它 30 套 bias、W-off bitwise 等价、KL mask 合法、previous mix 比例、checkpoint gating/rollback。

### Phase D：31 套闭环

先用 2 套（一个低 beneficiary min、一个高 min）跑 dry-run 3 批，确认 selector 不被高 strength 垄断；再跑 31 套。每套写独立 manifest 和 gate JSON，最终汇总只接受 31 个 MASTERED checkpoint，不覆盖现有 300M。

## 8. 风险与可证伪点

* **经济不可达**：连续 3 retry 的 `shop_seen<0.10` 或 `buy_rate<0.05`，即证伪“只靠课程可学会”；应改 acceptance/卡池或标记 spec 不可达，而非加 roll。
* **标签仍近似**：near 高、true 长期 0，或 strength 与 true 相关系数 <0.2，说明强度/amp 不是有效代理；停止 strength 加权。
* **课程灾难性遗忘**：global rank/top4 gate 连续两批退化，即证伪当前 replay/KL 比例；提高 previous mix/anchor 或放弃该 target checkpoint。
* **selector 偏置**：超过 5 批同一 comp 被选中且 coverage gap 未改善，说明探索项失效；强制最久未训练优先并审计 review。
* **comp head 伪标签**：head val acc 下降或 aux 开启后 W-off 变差，立即冻结 head；head 只能诊断，不能替代 action。
* **并行复盘不一致**：相同 seed/轨迹 score 不一致、cid 编码错一位或 spec hash 改变，停止课程并修复数据契约。

## 9. 默认停止条件

任何 comp 达到局部 gate 即停止该 comp 的目标 bias，转 W-off replay probe；全局 gate 失败则停止晋级。全部 31 套 MASTERED 或出现 3 套 QUARANTINED、连续 3 个阶段全局 gate 失败、或复盘数据完整率 <95% 时停止整个循环并输出审计报告。
