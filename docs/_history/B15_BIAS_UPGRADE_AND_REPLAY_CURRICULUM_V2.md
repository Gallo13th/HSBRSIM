# B15 V2：observed-offer 可行性与目标条件 replay 课程

> 2026-11-17；**设计交付，不含实现代码，不启动训练**。取代 [V1 设计](B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM.md) 的 §4–§7（历史可购买轨迹、strict_success、数据门），保留其 §3（soft 升本 bias 契约）、§10（replay 反 hack 基础）与全部运行不变量。
> 口径来源：[Brief §5 2026-11-17 修正](B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM_BRIEF.md#L95-L124)（用户明确：只要求必需卡曾出现在**观察到的可选选项**中，不要求同局完成、不要求 keep/payoff/strict_success，可直接奖励终局阵容一致度；A 项 soft 升本 bias 先落地）。
> 风险参考：[V3 终审](B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM_REVIEW_V3.md)（其 blocker 中「320 局」「clean」「fail-closed」「NaN 预算」「gate 真实面板」在本设计中全部保留；只有「strict_success≥20 才能进 replay」这一条被用户口径替换）。
> 本文所有数字均来自对 `artifacts/b15_replay_v4` 的**只读实测**（方法见 §11.2），不是估计；凡未实测处均显式标注「待测」。

---

## 0. 结论摘要

1. **数据侧已够用，但只在「观察到的可选选项」口径下**：v4 有 320 条 engine-verified、clean、`ban_hits=0`、37.0.2.256589 的 episode，strict_success=0、payoff=0，旧口径下 25 套全部 `needs_capture`。
2. **观测到的可选选项总量充足**：81,820 个 learner decision 里 81,456（99.6%）有 shop 槽可见，9,210（11.3%）有 choose/discover 选项；可选中卡牌去重 892 个，覆盖 spec 目录 139 张中的 111 张。
3. **新口径判定结果**：25 套中 **11 套** 的必需卡（keep 去 econ ∪ amplifiers）**100% 曾被观察到为可选**；14 套各缺 1–3 张，**16 张缺失卡全部是 tier 4/5**，且在 320 局里一次都没出现。
4. **缺失原因可解释、可修复**：capture 策略每局只升 1 次本（0/1/2 次 = 64/214/42 局），t12 时 74% 仍停 tier2；tier 5/6 卡几乎只能通过 choose/discover 出现（t5 卡：shop 见 2 张、choice 见 20 张）。所以缺失是**采集覆盖问题，不是卡不存在**（16 张全在当前 pool）。
5. **choose/discover 通道必须纳入**：v4 的 step 里已存 `features[3227]`+`cards[124]`+`mask[245]`，choice 选项可从 `SLICE_CHOICES`/`SLICE_CARD_CHOICES` 加 `mask[30+j]` **回溯提取，无需补采**；这是本设计最大的可用性红利。
6. **不能直接照抄动作做 BC**：目标卡可选时，记录策略真正买了/选了目标的只有 29,148 个机会中的 1,627 个（5.6%；按套中位数 8.1%，最高 comp24 17.1%、comp25 16.5%，最低 comp18 0.6%）。
7. 因此 replay 改为**目标条件样本**：上下文（state/mask/可见选项）全部真实，标签只有两种——`executed`（真做过的动作）与 `preference`（同一真实状态下「本可买目标」的成对偏好，单独损失、单独限额）；**永不改写 action/mask/state**。
8. **终局阵容奖励**改用 active comp 专属匹配度 `M` × 存活 `S` × 晚成长 `G` × 强度下限 `F`，单帧注入、封顶 0.6；取代旧 `comp_final_coef` 的 best-of-25 组合分（后者可跨 comp 漂移套利）。
9. **课程门禁**从「20 个 strict 成功大厅」改为：observed coverage 完全满足 + target match 面板提升 + clean W-off N≥20 + 既有 stability/forgetting 护栏。
10. **A 项 soft 升本 bias 已有实现**（[upgrade_action_bias.py](../../hsbg/az/train/upgrade_action_bias.py#L501-L798)、[ppo.py](../../hsbg/az/train/ppo.py#L3929-L3975) 插入点、[run_comp_curriculum.py](../../scripts/run_comp_curriculum.py#L130-L136) 课程调度），本设计只补**最小验收口径**与数值基线。
11. **A 项基线实测**：320 局共 298 次升级、13,796 次刷新；平均 0.93 次升级/局；t12 只有 8.7% 的局到 tier3。这说明「不升本」不是猜测而是当前的确定行为。
12. **11 套的实测排序**（§4.5）：25 → 20 → 17 → 28 → 19 → 06 → 27 → 18 → 13 → 01 → 21；首选 **25（亡灵-永恒骑士）**：136 局有目标可选、83 局盘面已含目标、455 次真实买目标。
13. **必须先修的数据面问题**：v4 的 320 条 `split` 全写 `train`（val=0、test=0），需按 `split_of_group` 重算 80/10/10；`replays.jsonl` 29.3 GB、约 101 MB/行，禁止一次性载入（现有 [ReplayDataset.from_manifest](../../hsbg/az/train/comp_replay.py#L706-L874) 会全量读）。
14. **诚实兜底**：coverage 是**下界**（没观察到 ≠ 不可能）。14 套标 `needs_offer_capture` 并给出逐卡原因，不用「池里有」冒充「可玩」；comp 24 是唯一已知模型能打出的套，却在严格覆盖率下被卡（缺 tier5 `希望信使`），明确要求「补采或 Lead 书面 override」，**不允许自动放宽规则**。
15. 交付边界：本文只写规格与验收；实现由 DeepSeek Flash 按 §9 清单落地，训练启动仍由 Lead 授权。

---

## 1. 与 V1／V3 的口径差异

| 主题 | V1／V3（废） | V2（本文） | 影响 |
|---|---|---|---|
| 可行性证据 | 同局完整合法链 + payoff 事件 + t15 存活 + t12–15 两帧 keep≥2 | 必需卡在**任意 train episode** 的 shop/choice 里**至少可选 1 次**（mask 合法） | strict_success 归零不再阻塞 |
| 样本来源 | 完整成功局的动作链 | 任意 clean episode 的**真实决策点**，按目标卡出现位置切片 | 320 局全部可用 |
| 正向 BC 入口 | `_episode_outcome(ep) is True`（[comp_replay.py:231-241](../../hsbg/az/train/comp_replay.py#L231-L241)、[775-780](../../hsbg/az/train/comp_replay.py#L775-L780)） | 目标条件样本 + provenance 校验；`executed`/`preference` 分离 | 需改 loader |
| 成功定义 | `strict_success`（[build:678-680](../../scripts/b15_build_comp_replay.py#L678-L680)） | `admissible`（覆盖率）→ 训练 → `target_match` 面板达标 → `mastered` | 课程状态机语义改变 |
| 终局奖励 | `comp_final_coef × (0.35 keep3 + 0.35 benefit + 0.15 amp + 0.15 payoff)`，且按 **best-of-25** 归一（[comp_plan_bias.py:259-300](../../hsbg/az/train/comp_plan_bias.py#L259-L300)） | active comp 的连续 `M`，含存活/成长/强度下限 | 必须换公式，否则可跨 comp 套利 |
| 数据门 | 20 strict 成功大厅 + val≥20 | coverage 100% + 样本量 + clean W-off N≥20 面板 | 需新增 `data_gate_v2` |
| 缺失选项 | 未定义 | 6 类失败模式 + 通道 calibration + 拒绝清单（§3.5） | 防再造数据 |
| 训练分层 | BC（成功局）+ PPO | 目标条件 BC/preference + aux + PPO（free 尾段） | 见 §7 |

---

## 2. 现状证据（v4 只读实测）

| 项 | 实测值 | 来源 |
|---|---|---|
| episodes / groups / valid | 320 / 320 / 320 | `validate.json:stats` |
| split | train 320、val 0、test 0 | 同上（**待修**，见 §9.2） |
| strict_success / payoff | 0 / 0；25 套全 `needs_capture` | `validate.json:comps` |
| ban | `ban_hits=0`，manifest `ban_ids=[BG36_MagicItem_414]` | `validate.json` |
| 版本锁 | 运行时 37.0.2.256589，`conflict=false` | `validate.json:version_lock` |
| 文件规模 | `replays.jsonl` 29.3 GB，单行约 101 MB | `ls`／首行实测 |
| learner decisions | 81,820；有 shop 槽 81,456（99.6%）；有 choice 选项 9,210（11.3%） | §11.2 扫描 |
| 每局可选卡去重 | shop 41.8、choice 42.9（均值） | 同上 |
| 可选中卡牌并集 | 892 个 code（spec 目录命中 111/139） | 同上 |
| 必需 lineup 卡 | 98 个 distinct；观察到 82；缺 16 | 同上 |
| 升本次数/局 | 0 次 64 局、1 次 214 局、2 次 42 局（均值 0.93） | §11.2 扫描 |
| t12 tier 分布 | tier1 21.6%、tier2 74.4%、tier3 8.7% | 同上 |
| 目标卡可选机会 | 29,148 步；真实买/选目标 1,627 步（5.6%） | §11.2 扫描 |
| 目标卡曾上盘面 | 按套 1–103 局（comp25 83、comp24 103） | 同上 |

结论：**数据量在 observable 口径下足够**；不足的是「高 tier 的可选性」——而这恰好由 A 项（升本）与一次定向补采同时解决。

---

## 3. observed_offer_coverage

### 3.1 数据来源与字段

唯一数据源：`artifacts/b15_replay_v4/replays.jsonl`（每行 1 episode，`steps[]` 每项 1 个 learner decision，含 pre-state 观测）。
**只读**，不写回、不派生覆盖原文件。

| 字段 | 维度/类型 | 用途 | 不可用时的处理 |
|---|---|---|---|
| `steps[].features` | 3227 float32 | 通用槽位 present/cost、全局 turn/gold/tier/health | 整条 episode 拒绝（维度/NaN 校验） |
| `steps[].cards` | 124 int | shop/choice/board 的 card code | 同上 |
| `steps[].mask` | 245 bool | 可选中性（Buy/Choose 合法性） | 同上（`_strict_mask` 已在 [comp_replay.py:247-274](../../hsbg/az/train/comp_replay.py#L247-L274) 收紧） |
| `steps[].action` | int | 「记录动作」，用于 `executed` 样本与 preference 的另一侧 | 缺失即丢弃该 step |
| `steps[].accepted` / `executed` | bool True | 只接受真实执行成功的 step | 非 True 丢弃 |
| `steps[].gold_before/after/cost` | float | 资源守恒交叉校验（Buy 必须 `gold-c=after`） | 不满足即丢弃（既有 validator 已强制） |
| `steps[].pre_visible` | dict | board/hand/shop/shop_cost 冗余视图 | 与 features 派生结果**交叉核对**（§3.4-C5） |
| `steps[].pre_state_hash` / `step_id` | str/int | 样本溯源、防篡改 | 缺失即不可用于训练 |
| `card_encoding` | str | 必须 `spec_code` | 其他值 → `encoding_uncertain` |
| `split` / `group_id` | str | admission 只用 train；gate 面板用新 seed | 见 §9.2 |

> 硬约束：**不引入** `runs/` 下的旧 review、`data/real_library/` 的 obs、或任何「池里存在」的静态推理。它们只能作为非行动线索，不能进 coverage 分子。

### 3.2 两个 offer 通道（本次的核心增量）

| 通道 | 槽位来源 | present 位 | card code | 可选中性 | 可负担性 |
|---|---|---|---|---|---|
| `shop` | `SLICE_SHOP`（8 槽 = 7 随从 + 1 酒馆法术） | `features[SLICE_SHOP.start + i·ITEM_F + ITEM_PRESENT] > 0` | `cards[SLICE_CARD_SHOP.start + i]` | `mask[8+i]` | `features[...+ITEM_COST]·scale ≤ gold` |
| `choice` | `SLICE_CHOICES`（16 槽，discover/choose） | `features[SLICE_CHOICES.start + j·ITEM_F + ITEM_PRESENT] > 0` | `cards[SLICE_CARD_CHOICES.start + j]` | `mask[30+j]` | 不适用（选择无金币结算） |

要点：

- **choice 通道是必需的**：tier 5/6 的 spec 卡在 320 局里 shop 只出现 2/1 张，而 choice 出现 20/26 张。忽略 choice 会把 14 套里的绝大多数判成「不可行」。
- 两通道的 code 与 `data/comp_bias_current_25.json` 的 `cards` 键是同一编码空间（`cid+1`，经 [Catalog.canonical](../../scripts/b15_build_comp_replay.py#L139-L157) 去 golden 后缀）。实测交叉验证：choice 里出现的 1015 与 spec `BG29_813 / 执念诗心龙 / tier4` 精确对应。
- `board`/`hand` 只作**次级证据**（`owned`），**永不**计入 coverage 分子（否则「抽到」会被当成「可选」）。

### 3.3 证据等级（每张卡每局取最高级）

| 等级 | 名称 | 条件 | 可否进 coverage |
|---|---|---|---|
| 0 | `unobserved` | 该局任何 step 都无此 code | 否 |
| 1 | `observed_present` | present 位为真且有 code>0，但 mask 不合法 | **否**（只进诊断） |
| 2 | `selectable_verified` | 等级 1 + 对应 Buy/Choose 在 mask 内 | **是（准入下限）** |
| 3 | `affordable_verified` | 等级 2 + 通道=shop + `cost≤gold` | 是（更严格，另报） |
| 4 | `executed` | 该 step 的 `action` 正是该槽位的 Buy/Choose 且 `accepted=True` | 是，且是 `executed` 正样本 |
| — | `owned` | 同一 step 的 board/hand 含该 code | 否（次级证据） |

### 3.4 算法（可实现的纯步骤）

1. 单线程流式逐行读 `replays.jsonl`（每行独立 `json.loads`，读完即释放）；**不得**整文件读入（29.3 GB，见 §11 风险）。
2. 每条 episode 先做 global 校验：`schema`、`card_encoding=="spec_code"`、`source.ban_ids` 含固定 ban、`steps` 非空、每 step 的 features/cards/mask 维度与有限性。任一失败 → 记入 `rejected[]` 原因，整条不进 admission（但保留在诊断计数里）。
3. 对每个 step，按 §3.2 抽两个通道的 `(channel, slot, code, cost, legal, gold, turn)`。
4. 去重：同一 step 同一 code 只记一次；同一 episode 按 code 聚合 `max_level`、`n_steps`、`first_turn`、`channels`。
5. **通道 calibration（fail-closed）**，每 episode 三项：
   - C1（shop 映射）：若某 step `action ∈ [8,16)`，则该 slot 必须 present 且有 code、`cost` 有限；违反 → `shop_channel_unverified`。
   - C2（choice 映射）：若某 step `action ∈ [30,46)`，则该 j 必须 present 且有 code、`mask[30+j]`；违反 → `choice_channel_unverified`。
   - C3（资源）：Buy/Upgrade 的 `gold_before − cost = gold_after`（复用既有 validator 语义）。
   - 任一 episode 的 C1/C2 违反率 > 0 → 该 run 的对应通道**整体降级为 unverified**，该通道不计入任何 admission；**不允许**用「大部分对」来放行。
6. **C5 交叉核对**：`pre_visible.shop` 与 features 派生的 shop code 列表必须逐位一致（同一观测两个视图）。不一致 → `capture_view_mismatch`，该 episode 拒绝。
7. **C6 ban 扫描**：把每个 offer code 映射回字符串 id，命中 `BG36_MagicItem_414` → 丢弃该 offer，episode 标 `ban_offer=true`，不进 admission（v4 预期为 0，实测 `ban_hits=0`）。
8. 写入 `offer_index.jsonl`（每 episode 一行摘要：episode_id、split、group_id、n_steps、channels、`{code: {level, n_steps, first_turn, channels}}`、calibration flags）。后续所有统计与排序只读这个索引（约 320 行、几 MB），**不再扫 29 GB**。
9. 生成 `coverage.json`（全局 + 逐 comp）与 `missing_report.csv`（逐卡）。

### 3.5 缺失选项与编码不确定：6 类失败模式（不伪造）

| # | 情形 | 判定 | 处理 |
|---|---|---|---|
| M1 | 该局没有覆盖到某个 turn（早死/截断/learner 在该 turn 无决策） | `unobserved_turns=[…]` | 不填 0、不插值；coverage 视为**下界**并在报告里标注 |
| M2 | present=0（招募阶段但槽位真空） | 合法的 0 offer | 计入「观测到空槽」，不算 unknown |
| M3 | present=1 但 code=0 | `slot_inconsistent` | 该槽丢弃；若占该局 step 比例 >1% → episode 降级为 `partial`，不进 admission |
| M4 | code>0 但不在当前引擎 catalog | `unknown_code`（记录原始 code 数字） | 不计入 coverage 分子；**禁止**按名字/邻近 code 猜映射；率 >0 时该 run 的 encoding 标 `uncertain` |
| M5 | 整 run 的 choice present 全为 0 或 C2 失败 | `choice_channel_unverified` | 不把「choice 没看到」写成「卡不存在」；相关 comp 只能走 `needs_offer_capture` |
| M6 | spec code ↔ obs code 版本/编码漂移（C5 失败、`card_encoding≠spec_code`、spec `id` 在当前 catalog 缺失） | `encoding_uncertain` | 该 comp 不得 `admissible`；报告具体 code/id/文件 |

补充两条**语义边界**：

- `spec.cards[code].tier` 与引擎 `tech_level` 可能不一致（实测 1 例：`1117 热气球测绘员` spec=5、引擎=4）。规则：**一切 tier 判定以引擎 `data/bg_cards.json::tech_level` 为准**，spec 值只作注释；不一致进 `metadata_diff` 报告。
- 卡是否「可被提供」以池为准：`data/bg_pool_minions.json`（随从）或 `bg_tavern_spells`/`bg_pool_spells`（酒馆法术）+ 当前 catalog + 非 ban。全部 98 张必需卡实测都在池内；若将来有卡不在池内 → `spec_blocker`，**不是**数据缺失。

---

## 4. 25 套 comp 的 feasible 判定与排序

### 4.1 目标卡表

- 唯一来源：`data/comp_bias_current_25.json`（`spec_sha256=40b4328d…`，manifest 已锁）。卡编码 = `cid+1`；元数据 `id/name/kind/tier/races/mech/roles/comps`。
- 集合定义（与 [\_comp\_requirements](../../scripts/b15_build_comp_replay.py#L172-L181) 对齐，但显式区分「阵容」与「计划」）：
  - `Rk`（keep_core）= `keep − econ`：**必需阵容卡**，必须全覆盖。
  - `Ra`（amps）= `amplifiers`：**机制放大器**，属于 lineup。
  - `Rl`（loops[].buy）− (`Rk∪Ra`)：**计划额外购买**，只作诊断，不作准入硬条件（例：comp01 的 `3476 大地母亲之眼` tier6 只在此集合）。
  - `R_lineup = Rk ∪ Ra`（准入分母）；`R_plan = R_lineup ∪ Rl`（诊断分母）。
  - `beneficiary`：`kind ∈ {race, mechanic, card}` + `min_count`；`kind=card` 时该卡本身必须进 `Rk`（实测 comp04 的 `908 活化艾泽里特` 即此情形）。
- canonical：同实体 golden/base 只留一个键（[canonical](../../scripts/b15_build_comp_replay.py#L139-L157)）。

### 4.2 判定规则

对每套 comp 计算：

- `coverage_core = |Rk ∩ U₂| / |Rk|`
- `coverage_lineup = |R_lineup ∩ U₂| / |R_lineup|`
- `coverage_plan = |R_plan ∩ U₂| / |R_plan|`
- `min_ep(c) = min over c∈R_lineup∩U₂ of n_episodes(c)`（冗余度）
- `ben_ok`：按 kind 统计**已被观察到可选**的候选卡（race/mechanic 需 ≥min_count 张不同 code，card 需该 code 命中）
- `channels_verified`、`encoding_verified`、`ban_clean`

三态：

| 状态 | 条件 | 可进训练 | 说明 |
|---|---|---|---|
| `admissible` | `coverage_lineup == 1.0` ∧ `min_ep ≥ 1` ∧ `ben_ok` ∧ `channels_verified` ∧ `encoding_verified` ∧ `ban_clean` | 是 | 用户口径「必需卡都出现过」的严格实现 |
| `needs_offer_capture` | 其余（有缺失卡，或通道未验证） | 否 | 必须给出逐卡缺失清单与原因；不得用池内存在替代 |
| `spec_blocker` | 任一必需卡不可提供（不在 pool / 被 ban / 不在 catalog） | 否 | 属于规格问题，交 Lead 改 spec |

`min_ep≥1` 是硬下限（「出现过」）；`min_ep` 只在排序里作软权重（1 次与 80 次的可学性差异很大，但不否认「可能」）。

**与既有状态机对接（避免二套字符串）**：`manifest.comps[cid]` 保留旧字段 `candidate_status`，映射为 `admissible → "replay_ready"`、其余 → `"needs_capture"`（`spec_blocker` 也写 `needs_capture` 并在 `spec_blocker=true` 单独标记）；同时新增 `coverage_status ∈ {admissible, needs_offer_capture, spec_blocker}`、`coverage_core/lineup/plan`、`missing_required[]`、`channels_verified`、`coverage_lower_bound`。这样 `plan/activate/record_gate` 的既有字符串比较无需改动，新增信息全部是附加字段。

### 4.3 实测结果（320 局 train）

| 结果 | 数量 | 说明 |
|---|---|---|
| `admissible` | **11** | 01、06、13、17、18、19、20、21、25、27、28 |
| `needs_offer_capture` | **14** | 02、04、05、07、08、09、10、12、14、22、24、26、30、31 |
| `spec_blocker` | 0 | 98 张必需卡全在当前 pool |
| 缺失卡（distinct / comp 实例） | 16 / 22 | 全部 tier 4/5，320 局内一次未出现 |

### 4.4 缺失卡报告（14 套；tier 取引擎 `tech_level`）

| comp | 名称 | 缺失必需卡（code / 名称 / tier） | 解释 |
|---|---|---|---|
| 02 | 野猪人-手速酒馆强化 | 896 邪能野猪人 T5；2957 恶魔干扰者 T5 | tier 限制 |
| 04 | 元素-活化艾泽里特 | 908 活化艾泽里特 T5（同时是 beneficiary 卡） | tier 限制 |
| 05 | 恶魔-自伤 | 615 提克迪奥斯 T5；2957 恶魔干扰者 T5 | tier 限制 |
| 07 | 鱼人-关键词 | 3271 蛮鱼斥候 T5 | tier 限制 |
| 08 | 亡灵-攻击力成长 | 1649 德鲁斯特堕落屠夫 T5 | tier 限制 |
| 09 | 野兽-深潜巨兽 | 2622 下水道老鼠头目 T5 | tier 限制 |
| 10 | 恶魔-酒馆强化 | 896 T5；2957 T5 | tier 限制 |
| 12 | 野兽-甲虫 | 1396 绿松石飞掠虫 T5；2622 T5 | tier 限制 |
| 14 | 畸变怪-亡语/法术 | 2761 恩拉其工兵 T5；2834 无面转化者 T5 | tier 限制 |
| 22 | 野猪人-宝石弹幕 | 896 邪能野猪人 T5 | tier 限制（另有 plan-extra `907 查抄宝石` T4 未出现，不进 lineup 分母） |
| 24 | 龙-希望信使 | 2892 希望信使 T5 | tier 限制（见下） |
| 26 | 畸变怪-腐泥 | 2824 恩拉其唤冰者 T5；2836 神秘的克熙尔 T5 | tier 限制 |
| 30 | 龙-战吼 | 2114 龙族看护员 T5；3284 奥术守护者卡雷苟斯 T5；3314 酒馆旋风 T4 | tier 限制 |
| 31 | 野兽-召唤 | 2622 下水道老鼠头目 T5 | tier 限制 |

**为什么全是 tier 4/5**：capture 策略几乎不升本（§2），tier5/6 卡只能靠 choose/discover 偶发出现；106 张 tier4–6 的 spec 卡里，shop 通道见过 11/2/1 张（t4/t5/t6），choice 通道见过 31/20/26 张。这不是「卡不可玩」，是**观察不到的 tier 区间**。

**comp 24 单独说明**：它是历史上唯一被模型偶尔打出的套（eval 面板 1/25），但按新口径缺 `2892 希望信使` 的观测证据。处置：
- 默认：标 `needs_offer_capture`，不训练；
- 允许：Lead 书面 `override`（写进 curriculum manifest 的 `override_reason` + 签名），此时 comp 24 以 `admissible_override` 进入，`M` 的分母仍按 `R_lineup`（缺的卡拿不到分），且 gate 里额外报 `uncovered_core=1`；
- **禁止**：为了「让模型能练 24」而把规则改成「80% 即通过」。放宽只能显式、留痕、单次。

### 4.5 排序（只对 `admissible` 排序）

`score_v2 = 0.30·A + 0.20·B + 0.20·C + 0.15·D + 0.10·E + 0.05·F`

| 项 | 定义 | 直觉 |
|---|---|---|
| A | `min(1, n_executed_target / 50)` | 有多少「真买过目标」的正样本 |
| B | `min(1, n_episodes_with_offer / N_train)` | 目标出现的局占比 |
| C | `min(1, n_episodes_with_owned / 40)` | 现状策略已经拿到过目标的局数（近成型潜力） |
| D | `1 − mean_core_tier / 6` | 核心卡平均 tier 越低越容易在当前经济下成型 |
| E | `1 − min(1, |Rk| / 7)` | 阵容槽位占用越少越容易 |
| F | grade 先验 S=1.0 / A=0.7 / B=0.4 | 弱先验，仅打破近似平局 |

同分 tie-break：`mean_core_tier` 低者优先 → `comp id` 小者优先。

实测（A/B/C/D/E 均为 v4 全量）：

| 排名 | comp | 名称 | grade | Rk | 目标可选局 | 已成型局 | executed | score |
|---|---|---|---|---|---|---|---|---|
| 1 | 25 | 亡灵-永恒骑士 | B | 6 | 136 | 83 | 455 | 0.665 |
| 2 | 20 | 野猪人-抉择 | A | 8 | 107 | 42 | 60 | 0.646 |
| 3 | 17 | 机械-磁力/法术 | A | 6 | 56 | 38 | 101 | 0.599 |
| 4 | 28 | 机械-扩音机 | B | 7 | 47 | 15 | 35 | 0.370 |
| 5 | 19 | 鱼人-烈毒搅局 | A | 4 | 52 | 8 | 22 | 0.326 |
| 6 | 06 | 亡灵-手速亡灵 | S | 7 | 85 | 14 | 12 | 0.281 |
| 7 | 27 | 龙-法术强度 | B | 7 | 19 | 10 | 16 | 0.210 |
| 8 | 18 | 野兽-美味龙虾 | A | 5 | 85 | 2 | 3 | 0.190 |
| 9 | 13 | 恶魔-亡语/酒馆强化 | A | 5 | 15 | 3 | 5 | 0.153 |
| 10 | 01 | 机械-手速磁力 | S | 5 | 13 | 4 | 3 | 0.150 |
| 11 | 21 | 海盗-手速金色 | A | 4 | 9 | 1 | 1 | 0.120 |

**课程顺序**：前 3 名（25、20、17）数据充足、可直接进 `active_bootstrap`；第 4–7 名靠 preference + aux 起步（`executed` 偏少，需要更长 warmup）；第 8–11 名样本很薄，**建议等 25/20/17 中至少 1 套 `mastered` 后重算 score 再决定**，不要一次排完全部 11 套。

### 4.6 缺失卡的合法补采（不伪造）

只允许**引擎真实合法**的补采，且与训练数据严格分离：

1. `capture_only` 采集：加载 clean checkpoint（或 engine bot），用 `UPGRADE_BIAS_W=1.0` + 既有 tier-target 诊断把 tavern tier 推到 5/6，正常游戏、正常付钱、正常 mask；产物标 `observation_only=true`，**只进 coverage/样本池，不冒充 gate 面板**。
2. 采集后重算 `offer_index`，缺失卡若出现 → 该 comp 可升 `admissible`；仍不出现 → 说明该 tier 在该机制下确实见不到，如实报告。
3. 绝不允许：直接给金币/给卡/改池/改商店/从终局倒推购买。
4. 补采同样强制 `HSBRSIM_BAN_TRINKETS=BG36_MagicItem_414`，并跑同一 validator。

---

## 5. 无完整成功局时的目标条件 replay

### 5.1 为什么不能直接 BC

实测：目标卡可选时，记录动作真正指向目标的只有 **5.6%**（29,148 → 1,627）；按套中位数 8.1%，最低 0.6%。若把这些 step 全按「记录动作」做 BC，等同于教模型「看到目标也不买」；若把标签改成目标动作，就是**伪造动作**（V1 明令禁止）。

所以 replay 的定位必须改成：**真实决策上下文 + 两类不同性质的监督**。

### 5.2 五类样本（全部来自真实 step，不新增状态）

| 类型 | 触发条件（同一真实 step） | `label_kind` | 标签 | 用途 |
|---|---|---|---|---|
| `offer_take` | 目标卡在 shop/choice 可选中（level≥2），且记录动作正是该槽位 Buy/Choose（`accepted=True`） | `executed` | 记录动作 | 直接 BC 正样本 |
| `offer_prefer` | 目标卡可选中且**可负担**，但记录动作是别的合法动作 | `preference` | 偏好对（目标动作 ≻ 记录动作，margin=0.5） | 成对偏好损失（限额） |
| `owned_hold` | 目标卡在 board 上，且记录动作不是卖该槽位 | `executed` | 记录动作 | 低权重 BC（学「留着」） |
| `lineup_frame` | `turn ≥ 12` 且 board 上目标核心 ≥2 张 | `executed` | 记录动作 | 中权重 BC + 匹配度回归 aux |
| `econ_general` | 其余 clean、合法、`accepted` 的 step | `executed` | 记录动作 | 低权重通用 BC，防漂移 |

**负/诊断集合**（不进任何正向损失）：`offer_unaffordable`（可选中但金币不足）、`offer_board_full`（mask 不允许买）、`offer_missed_endturn`（有可选目标却 EndTurn）、`sell_target`（把目标卖掉）。

### 5.3 不可伪造边界（实现必须逐条断言）

| 允许 | 禁止 |
|---|---|
| 复制真实 step 的 features/cards/mask 引用 | 改写 features/cards/mask 任何一位 |
| 用 `action` 作 `executed` 标签 | 用「应该买的动作」替换 `executed` 标签 |
| 另存 `preference` 标签（两侧动作都真实合法） | 把 preference 送进硬 CE（`replay_bc_loss`） |
| 跨 episode 汇总 coverage（用户口径） | 把不同局的 step 拼成一条动作链 |
| 跳过缺证据的 episode | 补 `state_json`/`pre_state_hash`/mask 默认值 |
| 用 `pre_state_hash` 校验引用完整性 | 用未来商店/终局盘面反推历史动作 |

每条派生样本必须能回答：「它引用的那一步在 `replays.jsonl` 里的 sha 是多少？」答不上就丢弃。

### 5.4 样本 schema（新增 `samples.jsonl`，与 replays 解耦）

| 字段 | 语义 |
|---|---|
| `sample_id` | 稳定 id = hash(episode_id, step_id, kind, comp) |
| `schema` | `hsbg.comp_target_sample.v1` |
| `comp` | 目标 comp（= 课程 active，单一，不允许 best-of-25） |
| `kind` | 五类之一 |
| `episode_id` / `step_id` / `group_id` / `split` | 定位 |
| `source_path` / `source_sha256` | `replays.jsonl` 路径与其 sha（manifest 已锁） |
| `step_sha256` | 原始 step JSON 的 sha256（装载时比对，防篡改） |
| `pre_state_hash` | 原 step 自带的 hash（必须存在） |
| `shard` / `row` / `col` | 可选：压缩数组（features/cards/mask）中的偏移，避免重复存储 13 MB/step |
| `label_action` / `label_kind` | `executed` / `preference` |
| `preferred_action` / `dispreferred_action` / `margin` | 仅 `preference` |
| `target_code` / `target_slot` / `channel` / `cost` / `gold` | 该机会的细节 |
| `target_hits` | 该 step 命中的目标 code 集合 |
| `turn` / `phase` | 时间 |
| `weight` | §5.5 的合成权重（构建期算好，训练期直接乘） |
| `quality` | `engine_verified` / `clean` / `ban_clean` 三项全真才写 |
| `provenance` | `{build_number, rules_hash, catalog_hash, layout_hash, ban_ids, extractor_version}` |

存储建议：`steps` 压缩数组（float16/int16 分片），`samples.jsonl` 只存索引与标签，总体积控制在 GB 级；**训练时不再读 29 GB 原文件**。

### 5.5 样本权重

单样本：`w = w_kind × w_rarity × w_turn`，再按 **episode 均衡**归一（每局总权重相等，沿用 [sample_weights](../../hsbg/az/train/comp_replay.py#L882-L894)）。

| 因子 | 取值 | 目的 |
|---|---|---|
| `w_kind` | take 1.0 / frame 0.9 / hold 0.4 / prefer 0.25 / general 0.15 | 机会质量 |
| `w_rarity` | `1/sqrt(1 + n_target_offer_steps_in_episode)`，截断 [0.45, 1.0] | 防止「目标出现几千次的长局」垄断 |
| `w_turn` | `clip(turn/8, 0.6, 1.0)` | 中后期决策更重要，但不饿死前期 |

batch 混合（沿用并细化 [ReplaySampler](../../hsbg/az/train/comp_replay.py#L940-L1022) 的 50/30/20）：

| 桶 | 份额 | 细分配置 |
|---|---|---|
| active comp | 50% | take 20%、frame 10%、hold 5%、prefer 10%、general 5% |
| mastered comps | 30% | 各自 take/frame 为主 |
| 通用（无 comp 归属） | 20% | general |

硬约束：`preference` 样本**任何 batch 不超过 15%**（它是 off-policy 偏好，不是行为克隆）；`general` 不超过 30%。缺失的桶按现有规则把配额给 general（不拿别的 comp 冒充 active）。

### 5.6 数据量门槛（决定这套能不能进 active）

| 指标 | 门槛 | 不达标的处置 |
|---|---|---|
| `n_episodes_with_target_offer` | ≥ 20 | `needs_more_capture` |
| `n_offer_take` | ≥ 20 | 标 `preference_only`：关闭目标动作的硬 CE，只走 preference+aux+reward，coef 上限 0.001 |
| `n_lineup_frame` | ≥ 20 | 关闭 frame 桶，只保留 take/prefer/general |
| `n_samples_total` | ≥ 2,000 | 不足则 `needs_more_capture` |

对照实测：11 套里 25/20/17 充足（455/60/101 executed）；19/28/27 中等；01/13/18/21 偏薄（1–5 executed，需 `preference_only` 路径）。

---

## 6. final-lineup match reward

### 6.1 定义（只在终局帧、只对 active comp）

终局帧 = 该 learner seat 的 `game.is_over()` 时刻，盘面取引擎 `player_json(seat).board` 的 `card+1`（**只含已打出上场**的随从；hand 不计）。令 `B` 为终局盘面 code 集合：

- `h = |B ∩ Rk|`、`a = |B ∩ Ra|`、`l = |B ∩ Rl|`、`b =` beneficiary 达标计数（race/mechanic 按元数据，card 按 code）
- `engage = 1[h ≥ 1]`（没碰到任何目标核心就 0 分，防「coincidental beneficiary」蹭分）
- `c_core = min(h / min(|Rk|, 5), 1)`（5 张即满分：不要求塞满 7 槽）
- `c_ben = min(b / max(1, m), 1)`
- `c_amp = min(a / 2, 1)`（1 张得 0.5，2 张满分）
- `c_loop = min(l / min(|Rl|, 2), 1)`（`Rl` 为空则该项按 0 处理并重归一，见下）

`M = engage × (0.50·c_core + 0.20·c_ben + 0.15·c_amp + 0.15·c_loop)`，`Rl` 为空时用 `0.60/0.25/0.15` 重归一（保持和为 1，构建期写死并单测）。

- `S`（存活）：`health>0 且 turn_terminal ≥ 15` → 1.0；中途死亡 → `(turn_terminal/15)^1.5`；`truncated` → 0（另报，不给分）
- `G`（晚成长）：`1 + 0.5·clip((ln(1+S15) − ln(1+S8))/3, 0, 1)`；两帧都存在才启用，缺帧 → `G=1` 并记 `growth_missing`
- `F`（强度下限）：`ln(1+S15) ≥ q10(clean 基线 t15)` → 1.0，否则 0.5；基线来自冻结的 clean eval 产物（带 sha），缺失 → `F=1` 并告警（不因缺基线惩罚）

`r_match = clip(λ · M · S · G · F, 0, 0.6)`，`λ` 默认 **0.40**（扫描 0.2 / 0.4 / 0.8）。

注入：只在**该 episode 的最后一条 record** 上加（与 [\_attach_comp_final_bonus](../../hsbg/az/train/parallel_collect.py#L50-L92) / [ppo.py:5179-5210](../../hsbg/az/train/ppo.py#L5179-L5210) 相同位置），靠 GAE 反向传播，不做 per-buy 逐步奖励。

### 6.2 与 terminal strength / late growth 的关系

- **rank utility（现有，1.0）不变**，仍是主信号；`ts·log_strength`（B10）保留原样。
- `r_match` 与 `ts·log_strength` 不重复：strength 奖励「大」，`M` 奖励「像目标」。二者同开时要求 `λ·M·S·G·F ≤ 0.6` 且 `ts ≤ 2.0`，总终局附加 ≤ 3.0。
- **旧设计的 0.05·clip(Δlog, 0, 3) 增长项禁止与 `G` 同时开启**（双重计数）：配置层 fail-fast。
- **旧 `comp_final_coef` 公式在 V2 课程中 = 弃用**（best-of-25 + 无存活/成长），保留代码仅供历史对照，新 launcher 不传该参数。
- 量级自检：`M=S=G=F=1` 时 `r_match=0.40`，约为 rank 满额（1.0）的 40%，不会压过胜负。

### 6.3 防早死 / 防只堆卡 / 防 reward hack

| hack 向量 | 为什么能骗旧公式 | V2 对策 | 监控指标 |
|---|---|---|---|
| 早死刷阵容 | 死亡时盘面还在，`keep3` 照样成立 | `S=(t/15)^1.5` 乘子；`truncated` 直接 0 | `early_death_rate(t<10)`；`survive_t15` 面板非劣 |
| 只堆卡不成长 | 5 张 1 星核心也能 `keep3+benefit+amp` | `F` 强度 q10 门槛 ×0.5；仍要 t15 存活 | `M` 与 `ln(1+S15)` 的联合分布；strength 中位数 |
| 跨 comp 漂移 | `final_metrics` 取 best-of-25，后期换阵容也能拿分 | 只用 active comp；`ONLY` 只作用于训练；评测 25 套仅作报告 | `M_active − M_best` 差值（应≈0） |
| 买卖刷分 | 逐步 buy/sell 事件奖励 | 单帧终局奖励；buy/sell 不计分 | 每局 buy/sell 次数与 `r_match` 相关性（应≈0） |
| 手里囤卡 | 只要「买到」就算 | `M` 只看 board，hand 不计（写进 schema 与单测） | `hand_target_count` 与 `r_match` 的相关性（应≈0） |
| 发现/技能白拿目标 | 只要「持有」就算 | 允许（是真实机制），但必须在当步 obs 可见；replay 不得倒推 | `granted_target` 标记（引擎事件缺失则不统计） |
| seed/面板复用 | 用训练 seed 当评测 | 双面板、seed 区间不重叠（既有 [stability_gate](../../hsbg/az/train/comp_curriculum.py#L351-L409)） | `seed_bases` 绑定的 hash |
| 用 test 调参 | — | coverage 只用 train；test 只在最终晋级用一次 | manifest 的 split 证据 |
| NaN 绕过预算 | 旧 `max(0,·)` 把 NaN 变 0（V3 B8） | 保留已修版本 [\_param_update_norm](../../hsbg/az/train/comp_replay.py#L1108-L1127)；新增 reward 分量逐项 finite 断言 | `r_match` 非有限 → 该局 fail-closed 报错 |

离线可复算：每局落 `reward_components = {M, c_core, c_ben, c_amp, c_loop, S, G, F, r_match, lambda, baseline_sha}`，任何一条都能用引擎终局盘面+基线产物复算；不可复算的局进 `reward_unverifiable` 计数并告警。

---

## 7. 训练接口（BC / PPO / aux）与课程 gate

### 7.1 BC

- **数据入口**：新增 `TargetSampleDataset.from_manifest(...)`（或扩展 [ReplayDataset](../../hsbg/az/train/comp_replay.py#L683-L940)），只读 `samples.jsonl` + 压缩 shard；装载时逐条校验 `step_sha256`/`pre_state_hash`/`split=train`/`comp==active`。
- **正向入口替换**：`_episode_outcome is True`（[231-241](../../hsbg/az/train/comp_replay.py#L231-L241)、[775-780](../../hsbg/az/train/comp_replay.py#L775-L780)）在新课程里改为：`sample.kind ∈ {take, hold, frame, general}` ∧ `label_kind=executed` ∧ `quality` 三项全真 ∧ 该 comp `admissible`。strict_success 若存在，给 `w×1.5` 加成，但**不再是必要条件**。旧路径（strict 成功局）保留，供将来有 payoff 事件时使用。
- **损失**：`L = L_PPO + λ_bc·L_CE(masked, executed) + λ_pref·L_pair(preference) + 0.05·L_aux + 0.30·KL(anchor‖π)`。
  - `L_pair`：`softplus(margin − (logπ(a_pref) − logπ(a_dispref)))`，两侧 logits 来自**同一真实状态**，`margin=0.5`；`λ_pref` 独立于 `λ_bc`（初值 0.0005，上限 0.001）。
  - 现有护栏全部保留：梯度比 [grad_ratio=0.10](../../hsbg/az/train/comp_replay.py#L638-L646)、参数更新比 `update_ratio=0.10`、anchor KL ≤0.02、NaN 回滚、`coef_at` warmup/free-tail。
- **按 sampling 桶**：§5.5；`preference` 走单独的 batch 抽样键，**不得**混进 `replay_bc_loss`。

### 7.2 aux

- 既有 `comp_head` 4 维（keep3/benefit/amp/growth）保留，但标签来源改为：**终局帧的 active comp 分量**（`c_core≥0.6`、`c_ben`、`c_amp`、`M`），不再用 best-of-25。
- 新增 2 个**当步**辅助目标（只用当前观测，零未来信息、零隐藏信息）：
  - `target_offer_slots_now`：本步可选中目标卡的槽数（0–8/16）→ 回归/Huber。
  - `target_on_board_now`：本步盘面目标核心数 → 回归/Huber。
- 缺标签按维度 mask 掉（不填 0）；aux 系数 0.02 → warmup 0.05；非零系数必须有真实实现（现有 `--replay-aux-coef` 非零会 fail-fast，保持）。

### 7.3 PPO

- 采集/更新链路不变（锁定 `HSBRSIM_BAN_TRINKETS=BG36_MagicItem_414`、`FORCED_UPGRADE=0`、`COMP_BUY_BIAS=0`、`COMP_PLAN_MODE=soft`）。
- 新增：`target_reward_coef`（λ）、`target_reward_cap=0.6`、`target_reward_comp=active`（必须等于 curriculum.active）、`t8_strength` 采集、`reward_components` 落盘。
- 训练环境 `HSBRSIM_COMP_PLAN_ONLY=active`；评测入口显式删除 ONLY，25 套评分只作报告。
- free 尾段（progress ≥75%）自动清 `upgrade_bias_w / comp_plan_w / keep_w`，最后 ≥25% decisions 必须全 free（既有 [run_comp_curriculum.resolve](../../scripts/run_comp_curriculum.py#L130-L193)）。

### 7.4 课程 gate v2（替换 data_gate，其余门保留）

| 门 | V1/V3 | V2 | 备注 |
|---|---|---|---|
| data（`data_gate_v2`） | 20 successful lobbies + val≥20 | ① `admissible`（coverage_lineup=1.0、channels/encoding/ban 干净）② `n_episodes_with_target_offer≥20` ③ `n_samples≥2000` ④ `n_offer_take≥20`（否则 `preference_only` 标记） | 不再要求 strict_success / val episode |
| learning（`learning_gate_v2`） | 全量 BC NLL 降 10% | ① held-out **target-offer step** 的 CE 降 ≥10% ② preference 准确率 ≥70% ③ anchor KL ≤0.02 ④ 无 NaN | 只看目标相关子集，避免被 general 稀释 |
| behavior（`behavior_gate_v2`） | 320 lobby + strict_success≥20 | ① games≥320 ② `min_eligible≥20` ③ clean/free/bot-only/t15 ④ **target match**：`match_rate(M≥0.5)` 相对冻结基线 +≥10pp（基线≈0 时要求绝对值 ≥0.25）且 `mean_M` +≥0.05 ⑤ `early_death_rate` 不劣化 >2pp | 用户口径的落在 ④⑤ |
| stability | 已有 | 不变：双面板、seed 不重叠、mean rank ≤+0.30、top4 ≥−5pp、survive_t15 ≥−3pp、strength ≥90% | 防「为了匹配度牺牲胜负」 |
| forgetting | 已有 | 不变，mastered comp 的 `match_rate` 下降 ≤5pp | probe 真实 N≥20 |
| upgrade（A 项） | 已有 | 见 §8 | |

`record_gate` / `plan` / `activate` 语义不变：只有 `replay_ready`（V2 改由 `admissible` 映射）才能 active；上一套未 `mastered` 不得切；失败回 `active_mixed`/`data_repair`，不自动跨套。

---

## 8. A 项：soft 升级 bias 的最小验收

现状：`UpgradeActionBias` 已实现（[upgrade_action_bias.py](../../hsbg/az/train/upgrade_action_bias.py#L501-L898)）：`w=0` 恒等、`b_up=min(b_max, w·G·H·E·T·D)`、`bias_cap=2.0`、guard 原因枚举完整、tempo 曲线来自 train split。缺的是**可复现的 free 验收口径**。

### 8.1 基线（v4 320 局实测，W-off、bot-only）

| 指标 | 基线 |
|---|---|
| 升级次数/局 | 平均 0.93（0 次 64、1 次 214、2 次 42） |
| 只升 0 次的局 | 20.0% |
| tier@t8 | tier1 39.4%、tier2 58.3%、tier3 2.1% |
| tier@t12 | tier1 21.6%、tier2 74.4%、tier3 8.7% |
| refresh / upgrade 动作比 | 13,796 : 298 ≈ 46:1 |

### 8.2 验收项（全部满足才算过）

| # | 检查 | 通过标准 |
|---|---|---|
| A1 | `w=0` 逐位等价 | serial 与 lockstep 同 seed 的动作序列 hash 完全相同；不构造组件、不耗 RNG |
| A2 | bias 只改先验 | mask 前后逐位相同；`pi0` 与 `mu` 都记录；`mu(upgrade) > pi0(upgrade)` 的机会占比 ≥90% |
| A3 | free 升级率 | 每局升级次数相对基线 **≥ +0.3**，且「0 升级局」比例 ≤基线 −10pp |
| A4 | tier 曲线 | `tier≥3 @ t12` 相对基线 **+10pp**（8.7% → ≥18.7%），`tier≥4 @ t15` 有可测提升 |
| A5 | 健康代价 | t8/t12 生命中位数下降 ≤2；`survive_t15` 下降 ≤3pp |
| A6 | 胜负代价 | mean rank 差 ≤+0.30、top4 ≥−5pp（与 stability 门同阈值） |
| A7 | guard 正确 | 触发原因直方图非空且与 §3 契约一致；guard 失败时 `b_up=0`（单测反例）；每回合真实升级 ≤1 |
| A8 | 可关闭 | `w=0` / `HSBRSIM_UPGRADE_BIAS_W=0` 时 0 副作用（日志开关也不能改动作） |

失败处置：`w=0`，保留 `upgrade_bias` 指标与面板，不修改课程；**不允许**用 `FORCED_UPGRADE` 回退（旧硬强制已明确废弃）。

### 8.3 与 B 的耦合

A 的验收通过后才会出现「高 tier 可选」，这会**直接扩宽 coverage**（tier5 卡开始出现在 shop）。因此：
- A 先跑、先验收（不依赖 replay）；
- A 通过后做一次 `capture_only` 补采（§4.6），再重算 coverage 与排序——14 套里的多套可能因此达标；
- 顺序：**A → 补采 → coverage 重算 → 11（或更多）套课程**。

---

## 9. 需要 DeepSeek Flash 实现的文件

> 一次一个 writer；改 `hsbg/az/train/**` 与 `scripts/*` 的人不要同一时间改同一文件；不新增引擎机制、不改卡池。

### 9.1 新增

| 文件 | 内容 | 关键约束 |
|---|---|---|
| `hsbg/az/train/observed_offers.py` | 纯函数：从 (features,cards,mask) 抽 shop/choice 选项、等级、calibration；canonical 映射；ban 过滤 | 无 I/O、无随机；维度 3227/124/245 严格校验；非法返回结构化 reason |
| `scripts/b15_offer_coverage.py` | 流式扫 `replays.jsonl` → `offer_index.jsonl`、`coverage.json`、`missing_report.csv`；`--split train`、`--require-ban`、`--min-episodes` | 单行流式；不整文件入内存；不写回源；不训练 |
| `hsbg/az/train/target_reward.py` | `M/S/G/F/r_match` 纯函数 + 配置 + 上限校验 + 离线复算 | 无 torch 依赖；NaN 即抛；`λ≤0.8`、cap 0.6 |
| `tests/test_observed_offers.py` | 槽位/等级/calibration/M1–M6 反例 | 覆盖 present=0、code=0、unknown code、choice 全零、view mismatch |
| `tests/test_b15_target_samples.py` | 五类样本构造、provenance、preference 不进 CE、权重上限 | 伪造反例必须被拒 |
| `tests/test_target_reward.py` | 早死/truncated/堆卡/跨 comp/hand 不计分/`Rl` 空重归一 | 数值断言 + finite |
| `tests/test_b15_curriculum_v2.py` | 新 gate 的 insufficient/fail 路径、不自动跨套、override 留痕 | — |
| `tests/test_upgrade_bias_accept.py` | A1–A8 的纯函数部分（w=0 等价、mask 不变、guard 归零） | 不跑长训练 |

### 9.2 修改

| 文件 | 改动 |
|---|---|
| [scripts/b15_build_comp_replay.py](../../scripts/b15_build_comp_replay.py) | ① 用 `coverage_*` 产出新 `candidate_status`（`admissible`/`needs_offer_capture`/`spec_blocker`）+ 保留旧 strict 字段作报告；② 写 `samples.jsonl`；③ **split 由 `split_of_group(group_id)` 重算**（v4 全 train 是 capture 默认值，不是证据），并校验同 group 不跨 split；④ `notes` 更新口径；⑤ 不在 builder 内做「80% 放行」 |
| [hsbg/az/train/comp_replay.py](../../hsbg/az/train/comp_replay.py) | ① `TargetSampleDataset`（或扩展 `ReplayDataset`）；② `preference_loss`；③ `_episode_outcome` 旁路仅限 target 样本；④ `step_sha256` 校验；⑤ 分片加载（禁止全量 `load_replay_jsonl`）；⑥ 旧 strict 路径保留 |
| [hsbg/az/train/comp_curriculum.py](../../hsbg/az/train/comp_curriculum.py) | 新增 `data_gate_v2`/`learning_gate_v2`/`behavior_gate_v2`（target match）；旧函数保留；`evaluate_gates` 增加 `gates_version="v2"` 开关；`plan/activate` 接受 `admissible` |
| [hsbg/az/train/ppo.py](../../hsbg/az/train/ppo.py) | 终局注入 `r_match`（替换 `comp_final_coef` 分支）；采集 `t8_strength`；`reward_components` 落盘；配置校验（growth 项与 `G` 互斥） |
| [hsbg/az/train/parallel_collect.py](../../hsbg/az/train/parallel_collect.py) / [process_pool.py](../../hsbg/az/train/process_pool.py) | 同步新字段（`target_reward_*`、`t8_strength`、`reward_components`）到 serial/lockstep 两条路径；shm 往返单测 |
| [scripts/train_entity_sync.py](../../scripts/train_entity_sync.py) | CLI：`--target-reward-coef/-cap/-comp`、`--replay-preference-coef`、`--replay-sample-kinds`；loss plumbing；指标打印 |
| [scripts/run_comp_curriculum.py](../../scripts/run_comp_curriculum.py) | 传新 flags；`gate_preview` 改 coverage + target match；dry-run 输出 resolved JSON |
| [scripts/b15_comp_eval_human.py](../../scripts/b15_comp_eval_human.py) | 输出 `M/S/G/F` 分量、`match_rate`（active comp）+ 25 套报告（仅报告）；`--require-target-match` |
| `scripts/b15_upgrade_accept.py`（新增） | 读两个面板 → A3–A6 报告（配对 bootstrap、Wilson） |

### 9.3 不改

引擎（`rust/**`）、动作/观测布局、卡池/金币/血量、`hsbg/az/{search,belief,puct}`。任何机制改动需另立任务并登记 [rust/FORK.md](../../rust/FORK.md)。

---

## 10. 单测与验收命令（实现后由 Lead 授权执行）

```bash
# 1) 纯单测（不训练、不扫大文件）
python -m pytest tests/test_observed_offers.py tests/test_b15_target_samples.py \
  tests/test_target_reward.py tests/test_b15_curriculum_v2.py \
  tests/test_upgrade_bias_accept.py tests/test_comp_replay.py \
  tests/test_b15_curriculum.py tests/test_upgrade_action_bias.py -q

# 2) coverage（只读，流式；产出 offer_index/coverage/missing report）
HSBRSIM_BAN_TRINKETS=BG36_MagicItem_414 \
python scripts/b15_offer_coverage.py \
  --replay artifacts/b15_replay_v4/replays.jsonl \
  --spec data/comp_bias_current_25.json \
  --out artifacts/b15_coverage_v1 --split train --require-ban BG36_MagicItem_414
# 期望：admissible=11、needs_offer_capture=14、spec_blocker=0、missing distinct=16
#       channels.verified=true、encoding_uncertain=0、ban_offer_hits=0

# 3) 重建 manifest + 样本（只读原 replay；不训练）
python scripts/b15_build_comp_replay.py \
  --inventory artifacts/b15_replay_v4/inventory.json \
  --capture artifacts/b15_replay_v4/replays.jsonl \
  --spec data/comp_bias_current_25.json \
  --out artifacts/b15_replay_v5 --strict-clean --no-synthetic \
  --coverage artifacts/b15_coverage_v1/coverage.json

# 4) 逐条引擎校验（状态/obs/mask/action/rules/ban）
HSBRSIM_BAN_TRINKETS=BG36_MagicItem_414 \
python scripts/b15_replay_validate.py \
  --manifest artifacts/b15_replay_v5/manifest.json \
  --replay-engine --require-ban BG36_MagicItem_414 --require-clean \
  --out artifacts/b15_replay_v5/validate.json

# 5) 课程 dry-run（不启动训练；默认即 dry-run，--execute 才训练）
python scripts/run_comp_curriculum.py --manifest artifacts/b15_replay_v5/manifest.json --dry-run
python scripts/run_comp_curriculum.py --manifest artifacts/b15_replay_v5/manifest.json \
  --state artifacts/b15_replay_v5/curriculum.json --dry-run

# 6) A 项验收（需 Lead 先授权两块面板）
HSBRSIM_BAN_TRINKETS=BG36_MagicItem_414 HSBRSIM_FORCE_UPGRADE=0 \
python scripts/b15_comp_eval_human.py --ckpt "$CK_BASE" --tag free_base --games 320 \
  --human-seats 0 --human-p 0 --spec data/comp_bias_current_25.json --w 0 --keep-w 0 \
  --free --out runs/b15_accept/free_base
HSBRSIM_BAN_TRINKETS=BG36_MagicItem_414 HSBRSIM_FORCE_UPGRADE=0 \
python scripts/b15_comp_eval_human.py --ckpt "$CK_UP" --tag free_upbias --games 320 \
  --human-seats 0 --human-p 0 --spec data/comp_bias_current_25.json --w 0 --keep-w 0 \
  --free --upgrade-bias-w 0.5 --out runs/b15_accept/free_upbias
python scripts/b15_upgrade_accept.py --base runs/b15_accept/free_base.json \
  --arm runs/b15_accept/free_upbias.json --out runs/b15_accept/upgrade_accept.md

# 7) 训练（**必须 Lead 显式授权**；仅示形，不执行）
#    由 run_comp_curriculum.py 打印 resolved.command（目标是 scripts/train_entity_sync.py），
#    Lead 审阅 resolved JSON 后加 --execute --i-have-lead-approval 才会真正训练
python scripts/run_comp_curriculum.py --manifest artifacts/b15_replay_v5/manifest.json \
  --state artifacts/b15_replay_v5/curriculum.json --minutes 30 --seed-base 730000 --dry-run
#    （active comp 由 curriculum.json 决定，CLI 无 --comp；先 plan 到 25 再 dry-run）

# 8) 收尾门禁
python scripts/verify_all.py --fast
```

单测必须覆盖的反例（来自 V3 的教训，一条不少）：

- mask 字符串/NaN/维度错 → 拒绝；`accepted` 非 bool True → 拒绝；缺 `pre_state_hash` → 不可训练。
- choice 通道全零 / C2 违反 → `choice_channel_unverified`，绝不把「没看到」写成「不存在」。
- 目标可选但金币不足 → 不得生成 `preference`；board 满 → 不得生成 `preference`。
- preference 样本进 `replay_bc_loss` → 必须报错（类型隔离）。
- 终局奖励：早死、truncated、hand 里堆目标、best-of-25、跨 comp → 均不得给分。
- `w=0` 的 bias 逐位等价 + 不耗 RNG；bias 不改 mask。
- gate：新数据门在 `coverage<1` 时 `insufficient`；上一套未 mastered 不得切；override 必须在 manifest 留痕。

---

## 11. MVP、接口与风险

### 11.1 MVP（5 步，任一未过即停）

1. `observed_offers.py` + coverage 脚本 → 复现「11/14/0」与缺失清单。
2. 重算 split + 重建 manifest + `samples.jsonl` + 引擎校验全绿。
3. 选 comp 25 跑 BC（455 条 `executed`，足够，不需要 `preference_only`）+ aux + 小 λ 的 `r_match`，预算 ≤0.25M decisions。
4. 两块独立 clean W-off 面板跑 `behavior_gate_v2`（N≥320、eligible≥20、target match 提升）。
5. 通过 → 记 `mastered`、重算后续排序；不通过 → 回 `active_mixed`/`data_repair`，输出失败因子，不跨套。

### 11.2 本文实测方法（可复现）

- 对 `artifacts/b15_replay_v4/replays.jsonl` 逐行流式解析（每行独立 `json.loads`），从 `steps[].features/cards/mask` 抽 shop/choice 槽位，按 §3.3 分级；跨 episode 取并集，按 canonical 去重。
- 统计口径：`n_episodes_with_offer` = 至少一个 step 出现 level≥2 的目标卡；`executed` = 该 step 的 action 恰为对应槽位 Buy/Choose；`owned` = 同 step board 含目标 code。
- 320 局全量耗时：coverage 203 s、executed/owned 175 s、升本次数 173 s（单进程，line-by-line）。该扫描脚本是临时分析，实现时以 `scripts/b15_offer_coverage.py` 为准，并落 `offer_index.jsonl` 以便秒级复算。

### 11.3 风险

| 风险 | 影响 | 处置 |
|---|---|---|
| 29.3 GB / 101 MB 每行 → 全量载入 OOM（现有 `load_replay_jsonl` 会全读） | 训练起不来 | 强制 `offer_index` + 分片；`ReplayDataset` 只读 `samples.jsonl`；单测加内存回归 |
| coverage 只是下界，未观察 ≠ 不可行 | 误杀可用 comp | 报告 `coverage_lower_bound=true`；补采用引擎合法采集；禁「池里有就算可玩」 |
| 14 套 tier 限制缺失 | 课程覆盖不足 | A 项验收后 `capture_only` 补采 + 重算；不为凑数放宽规则 |
| `executed` 样本稀薄（comp18 0.6%） | BC 学不动 | `preference_only` 路径 + aux + reward；排序靠后；不硬塞 |
| preference 是 off-policy | 可能学成「见目标必买」 | ≤15% batch、margin 0.5、仅可负担且合法时生成、单独 λ |
| 终局奖励被 hack | 早死/堆卡/换 comp | §6.3 全套；离线复算 + 分量落盘；`M_active−M_best≈0` 监控 |
| split 全 train | 泄漏/无验证 | builder 按 group hash 重算；test 只在最终晋级用一次 |
| comp 24 被规则卡住 | 用户可能意外 | 单列说明（§4.4）；override 需 Lead 书面留痕；默认不训练 |
| 版本/编码漂移 | 跨 build 复用错卡 | 字符串 id + `canonical` + C5/C6；`encoding_uncertain` 直接拦 |
| A 项拉高 tier 后经济崩 | 血量/rank 退化 | §8.2 A5/A6 阈值；失败即 w=0 |
| 面板过易（bot-only） | 外推人类无效 | 面板与人类压力分开报告；不宣称泛化 |

---

## 附录 A：v4 数字速查

| 指标 | 值 |
|---|---|
| episodes / groups / valid | 320 / 320 / 320 |
| split（现状） | train 320 / val 0 / test 0（待重算） |
| strict_success / payoff / replay_ready | 0 / 0 / 0 |
| ban_hits / illegal | 0 / 0 |
| learner decisions | 81,820 |
| shop 槽可见步 / choice 选项步 | 81,456（99.6%）/ 9,210（11.3%） |
| 可选卡并集 / spec 命中 | 892 / 111（共 139） |
| 必需 lineup 卡 distinct / 已观察 / 缺 | 98 / 82 / 16 |
| admissible / needs_capture / spec_blocker | 11 / 14 / 0 |
| 目标可选步 / 真实买目标步 | 29,148 / 1,627（5.6%） |
| 升级次数分布（0/1/2） | 64 / 214 / 42（均值 0.93） |
| refresh : upgrade | 13,796 : 298 |
| tier@t12（1/2/3） | 21.6% / 74.4% / 8.7% |
| 推荐首套 | comp 25 亡灵-永恒骑士（136 局可选 / 83 局已成型 / 455 次真实购买） |
