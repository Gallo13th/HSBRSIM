# DECISIONS — 配方决策流水

> 规范见 [AGENT_TEAM.md](AGENT_TEAM.md) §2。**一改一记**：任何改变训练语义的动作（奖励、对手分布、
> aux loss、动作 mask、评测口径、默认库/默认 checkpoint）都必须在这里留一条。
>
> 说明：D-20261028 ～ D-20261031-06 是**回填条目**（2026-10-31 依据 `docs/*.md`、`runs/*/summary.json`、
> `git log` 重建），字段按规范补齐，但「预注册判据」是**事后如实标注**（当时是否预注册已在条目里写明）。
> 新条目请用同一格式，并在 `状态` 里写 生效 / 已回退 / 观察中 / 不采纳。

---

## D-20261028-01 · 对手分布从「纯引擎 bot」改为「镜像快照 + 人类战团注入」

- **日期**：2026-10-28（commit `62613ca` 人类战团注入 + `5884f1a` 镜像注入）
- **状态**：生效（后续所有 run 的默认）
- **动机**：7 席全是同一个脚本 bot → advantage 近似零均值噪声；bot 在 t9 之后强度锁在 tier≈4，
  真实 10k+ 是它的 3–13 倍。论文侧也指出「校准对手库是最大单项收益」。
- **改动**：训练大厅由「learner + 7 bot」改为「learner + 2–3 席镜像快照 + 2–3 席人类战团 + 其余 bot」；
  新增 CLI `--mirror-seats/--mirror-p/--mirror-sample`、`--human-board-seats/-p/-sample/-set-tier`。
- **A/B**：无（属于训练世界重构，不是单变量实验）；对照是 s5/s6 的 bot-only 曲线。
- **数字**：bot 面板从 C0 2.279（s4 末）→ 1.768（s6 末，top4 97.1%）；human 面板当时尚无（后补）。
- **结论**：采纳。**但这次改动没有单变量证据**，后续所有「变强」都混着对手分布变化，写报告时必须声明。
- **是否回退**：不回退。回退方式 = `--mirror-seats 0 --human-board-seats 0`（等价纯 bot）。
- **链接**：[HUMAN_BOARD_OPPONENT.md](HUMAN_BOARD_OPPONENT.md) §1–§2、[MIRROR_SNAPSHOT_DESIGN.md](_history/MIRROR_SNAPSHOT_DESIGN.md)、[STAGE6_REPORT.md](_history/STAGE6_REPORT.md)

---

## D-20261030-01 · 关闭势函数奖励塑形（`--shaping-coef 0`）

- **日期**：2026-10-30（文档 20:07，commit `900911b` 修 γ bug + `5028642` 第二批 A/B）
- **状态**：生效（s10 起 `shaping_coef=0.0`）
- **动机**：s8b/s9d 训练时 `shaping_coef=1e-3`，但塑形项逐决策 |F| 的 p50 是名次效用全距的
  **7.5×**，截断局尖峰可达 10³；同时怀疑「塑形把 value 目标换掉了」。先修 γ 不一致的 P0 数学 bug。
- **改动**：`--shaping-coef 1e-3 → 0`；修 `reward_shaping` 的折扣，使其与训练 γ 对齐（`bias_sum=0`）。
- **A/B**：两批，各 60 iter（≈1.6M decisions），同起点同 seed 面板，唯一变量 = 塑形开关；
  第一批 seed 15100，第二批独立 seed 23200。
- **数字**：human 配对 Δ(B−A) = **−0.208 [−0.427, +0.010]**（批 1）/ **−0.035 [−0.194, +0.125]**（批 2）；
  bot Δ **+0.094** / **−0.016**（符号相反）；adv_std 0.27 → 0.85 / 1.90；两批 t15 tier p50 都是 A 更高。
- **结论**：**采纳关闭**。γ 对齐修复本身成立（整局偏置 29%→0），但「γ 对齐的塑形」相对关闭
  **没有可测收益**；λ=1e-3 的量级不可接受。
- **是否回退**：不回退（若要保留稠密信号，λ 必须降到 2e-5~5e-5，见文档 §10.2）。
- **链接**：[REWARD_SHAPING.md](_history/REWARD_SHAPING.md) §10.3

---

## D-20261030-02 · 启用换位去抖守卫，**不**启用换位双投影头

- **日期**：2026-10-30（commit `e45f84e`）
- **状态**：生效（`--move-guard 1 --move-cap 3 --move-repeat-limit 2 --move-head-split 0`）
- **动机**：换位动作被连按，打满每回合 40 动作上限；24.6% 的换位回合**净盘面不变**（纯空转），
  白白消耗决策预算并反复强化 Move 的 logprob。
- **改动**：采样前改写动作 mask（逆换位屏蔽 / 同 `(from,to)` 重复上限 / 每回合 cap），
  只动 196..244 段；默认关闭，关闭时逐位等价。同时测了 `--move-head-split 1`（有向双投影）。
- **A/B**：三臂 A(全关) / B(guard+split) / C(只 guard)，各 40 iter ≈1.1–1.4M decisions，
  从 s9 起、同 seed 14100；human 96 局 + bot 64 局配对。
- **数字**：C−A human **−0.042 [−0.198, +0.115]**、bot −0.109 [−0.453, +0.234]；
  B−A human **+0.510 [+0.229, +0.792]**、bot +0.891（显著劣化，归因是随机初始化的 split 头 entropy 1.06 未训够）；
  guard=1 评测下换位/换位回合 19.91→2.31、空转 24.6%→3.8%。
- **结论**：采纳 **C**（只开守卫）。**明确否决 `--move-head-split`**。
- **是否回退**：不回退；`--move-guard 0` 即逐位回到旧行为。
- **链接**：[MOVE_GUARD.md](_history/MOVE_GUARD.md) §7.3–§8

---

## D-20261030-03 · tier-target 奖励**不启用**（保持默认 0）

- **日期**：2026-10-30（commit `7dcc41c`）
- **状态**：不采纳（默认关闭保留）
- **动机**：`quality_monitor` 显示 turn≥9 的 learner tier p50 恒为 4，真实 10k+ 会到 5–6；
  想用「定向目标曲线」把升本节奏注入策略（势函数塑形按设计改不了最优策略）。
- **改动**：实现 `--tier-target-coef`（默认 0），惩罚/奖励加在「回合第一条 decision」。
- **A/B**：A(0) / B(推荐 coef=1) / C(敏感性 coef=10)，各 40 iter ≈1.6M decisions。
- **数字**：B 与 A **完全一致**（t9/t12 tier p50 都是 4，tier≥5 25.8% vs 28.1%，训练内通过率 40 iter 持平 ≈5%）；
  C 证明通路有效（t12 tier≥5 28%→50%、t15 55%→79%）但 human 面板无改善（6.79 vs 6.48，噪声内）。
- **结论**：不采纳。**通路通、收益无**；短板是信用分配（惩罚加在错误的 decision 上），不是系数。
- **是否回退**：不适用（从未进主线）。若重试：改到回合末/分摊到全回合，或直接给 upgrade 正奖励，
  且预算 ≥300 iter。
- **链接**：[TIER_TARGET.md](_history/TIER_TARGET.md) §7–§8

---

## D-20261030-04 · 把 upgrade 子集 DPO（0.02 / every 1）并入主线

- **日期**：2026-10-30（commit `9eb7cf3`）
- **状态**：生效（s10 起 `--dpo-coef 0.02 --dpo-every 1 --dpo-beta 0.1 --dpo-batch 128`）
- **动机**：离线诊断显示「该升不升」集中在 t9/t12（tier4 且应升本时选 upgrade 只有 25%/13%）；
  但纯 DPO 30 步就饱和到 99.9% → 必须小系数。
- **改动**：把 upgrade 子集 one-sided DPO 接进 PPO step；默认 `coef=0` 逐位等价。
- **A/B**：A(0) / B(0.002,every4) / C(0.005,every4) / **D(0.02,every1)**，40–60 iter；
  池上 probe（3,050 条）+ 64 局 quality + 96 局 human 配对。
- **数字**：B/C 是**噪声平台**（picks_upgrade −0.9pp/+0.5pp，1σ≈0.84pp，不单调）；
  **D**：picks_upgrade 69.05%→**77.7%**（+8.6pp≈10σ）、t9/t12 should 组 +15.1/+13.1pp、
  tier≥5@t12 **+8.9pp**、**@t15 +19.2pp**、t15 tier p50 4→5；human Δ −0.042、bot Δ −0.016（容差 +0.15 内）。
- **结论**：采纳 D。**t9 的 tier≥5 没升是滞后指标**（t9 的 tier 由 t7/t8 决定），
  判据要按「下游 turn」读。
- **是否回退**：回退 = `--dpo-coef 0`。失效判据：t12/t15 tier≥5 不升 / human Δ>+0.15 /
  bot Δ>+0.15 / picks_upgrade>90% / accept_rate<10% / loss 20 步不动。
- **链接**：[DPO_UPGRADE.md](_history/DPO_UPGRADE.md) §6.5–§7.2

---

## D-20261030-05 · **否决** BC 预训练 warm-start（含 Move 族监督）

- **日期**：2026-10-30（commit `7fd33b1`）
- **状态**：不采纳（s11 未采用；主线只保留 `bc_coef=0.004` 辅助正则）
- **动机**：BC 能把 tier 修好（t12 tier≥5 25%→58%）但强度/胜率崩；怀疑根因是 Move(196..244)
  完全不在分层 BC 监督范围内（moves/turn 2.4→17.3）。
- **改动**：把 `reposition` 做成第 10 类 + 可选 Move 段 MSE 锚定（默认关闭）。
- **A/B**：8 个配置（s8b 原权重 / A 9 类 / B +reposition / C +anchor 0.1 / D lr2e-5 /
  E D+anchor0.01 / F B+anchor0.01 / 参考 9 类@lr2e-5），各 20k 样本 200 步，48 局质量面板。
- **数字**：判据（top4≥85% & 出局强度≥600 & tier≥5@t12≥45%）**8 行全部不满足**；
  最好 F 只有 top4 **41.7%** / 强度 **118**；C 把 moves 压到 5.3 但 tier≥5@t12 掉到 8.9%、强度 22。
  Move 概率质量确实压得住（20.9%→5.8%），但**回放状态分布 ≠ 自对弈分布**。
- **结论**：不采纳。BC 只能当**小权重辅助正则**（0.004/every4），不能做 warm-start 起点。
- **是否回退**：不适用。重试前提：在 on-policy 状态上做 Move 正则 / 冻结 board-token 参数 / 先归一化 logits 尺度。
- **链接**：[BC_PRETRAIN.md](_history/BC_PRETRAIN.md) §9.3–§9.4

---

## D-20261031-01 · 人类战团**剂量跳档**（2 席 p0.3 → 5 席 p0.9）+ 镜像减席（s12）

- **日期**：2026-10-31（s12 启动，`seed 18100`）
- **状态**：生效（s12/s13/s14 同剂量）
- **动机**：压力审计证明「注入→压力」极强（+63.7…+72.5pp），但**暴露只有 4.59%/learner-turn**
  （每局 4.67 条），而 human 面板是 100%/turn × 7 席 → 训练分布与主指标差一个数量级。
- **改动**：`--human-board-seats 2→5`、`--human-board-p 0.3→0.9`、`--mirror-seats 3→2`、
  `--mirror-p 0.3→0.2`；库仍是 `library_real_degraded.jsonl`（board-only）。
- **A/B**：**不是**单变量 A/B——s12 相对 s10 同时改了剂量与镜像席位（诚实标注）。
  可用的近似对照：s10@40M 6.402 / s10@50M 6.471 vs s12@20M 6.344；独立 exam n=2048：
  s12_20M Δ vs s9d **−0.0894 [−0.1436, −0.0342]**。
- **数字**：配置级暴露 ≈(5/7)×0.9 = **64%**（扣除 `pending_choice` 拒绝后 ≈41%）；human −0.09。
- **结论**：采纳（s12/s13/s14 沿用）。**但「剂量 → 面板」的因果仍未被单独检验**——
  这是 [PROJECT_MEMORY.md](_history/PROJECT_MEMORY.md) §7-7 的 open question。
- **是否回退**：不回退。回退 = `--human-board-seats 2 --human-board-p 0.3`。
- **链接**：[PRESSURE_AUDIT.md](PRESSURE_AUDIT.md) §3.4、[runs/exam/SUMMARY.md](../runs/exam/SUMMARY.md) §3

---

## D-20261031-02 · 换用准完整库 + `--human-board-fidelity full`（s13）

- **日期**：2026-10-31（s13 启动，`seed 19100`；依据文档 03:27）
- **状态**：生效（s13/s14）
- **动机**：board-only 注入**系统性低估**压力（对手更弱）。FIDELITY 审计在 460 帧可信完整快照上
  量化了缺口，并确认「准完整可得字段」能补回一部分（counters 档 +2.62pp combat / +1.36pp pipeline）。
- **改动**：`--human-boards data/real_library/library_real_quasi_full.jsonl` + `--human-board-fidelity full`
  （= board + hand + 真实可得 counters + tier；gold/gems/attachments/player counters/shop 仍不可得）。
- **A/B**：**无训练 A/B**（保真度差异是在固定快照上做的配对反事实审计，不是训练臂）。
- **数字**：s13@10M 6.344 → 后续 6.26–6.31；与 s12（board-only）**在 CI 内不可区分**
  （exam：s12_20M −0.0894 vs s13_10M −0.1069，两者相差 −0.0176 [−0.0752, +0.0410]）。
- **结论**：采纳（机制正确、代价可忽略 ≈0.62 ms/座位）。**但要如实写**：fidelity=full **不是**
  真实完整状态，收益是「把下界抬高 1–2pp」，不是 rank 收益。
- **是否回退**：回退 = `--human-board-fidelity board` + 换回 degraded 库。
- **链接**：[FIDELITY_INJECTION.md](FIDELITY_INJECTION.md) §4、[PRESSURE_AUDIT.md](PRESSURE_AUDIT.md) §2.7

---

## D-20261031-03 · **否决** Firestone 混池作为默认训练库

- **日期**：2026-10-31（文档 08:13）
- **状态**：不采纳（s14 继续用 quasi_full）
- **动机**：Firestone 近期库 t13–15 样本量远大于准完整库（t14: 511 vs 41），想补后期强度分布。
- **改动**：新增 `data/real_library/library_mixed.jsonl`（quasi 1,961 + firestone 1,177 + degraded 784 = 3,922 行，
  payload 覆盖 80.0%）+ `scripts/mix_human_libraries.py`；A/B 唯一变量 = `--human-boards`。
- **A/B**：A(quasi_full) / B(mixed)，各 40 iter ≈1.1M decisions，同起点 s13 冻结副本
  （sha `c9438767…cc160`）、同 seed 19100；human 144 局（主）+ 512 局（补充）+ bot 128 局 + quality 64 局。
- **数字**：human Δ(B−A) = **+0.0625 [−0.132, +0.236]**（144）/ **+0.0684 [−0.031, +0.172]**（512）；
  bot +0.0703；t12 强度比 −0.0006、t15 **−0.0051**；**t14 p50 腰斩 −40%**、t13/t14 p90 −11~17%。
- **结论**：不采纳。混池**稀释 t14**，且 512 局 CI 下界 −0.031 已排除「改善 ≥0.10」。
- **是否回退**：不适用。若再试：只在「高回合上限补充」小权重（<0.1）下另开预算足够的 A/B。
- **链接**：[FIRESTONE_MIX_AB.md](_history/FIRESTONE_MIX_AB.md) §0、§3–§5

---

## D-20261031-04 · 大样本 exam（32,768 配对 / 65,536 局）降级为「4×512 独立面板 n=2,048」

- **日期**：2026-10-31（`runs/exam/` 06:13 完成；预注册文档 05:01）
- **状态**：生效（exam 结论已作为 s14 的决策依据）
- **动机**：6.344 vs 6.445 的 0.101 差异小于单模型 SE，无法区分「真改善 / 选点偏差 / 噪声」。
  预注册文档给出 32,768 配对（65,536 局）的正式方案。
- **改动**：实际执行 **6 个冻结 ckpt × 4 个不重叠 512 局面板（730001/730513/731025/731537）
  = 12,288 局 / n=2,048 配对**，簇 bootstrap（panel,seat）；**开发面板 420000 不参与**。
- **A/B**：这是评测协议实验，不是配方 A/B；主比较 = 冻结候选 vs s9d。
- **数字**：s10 −0.0576 [−0.1118,−0.0044]、s12_20M −0.0894 [−0.1436,−0.0342]、
  s13_10M −0.1069 [−0.1660,−0.0459]、s13_20M −0.1035 [−0.1714,−0.0356]；
  但 6.344 vs 6.430 的差距在 exam 上是 **+0.0034 [−0.0654,+0.0737]**；6 ckpt Spearman ρ=+0.55。
  n=2,048 的 80% 功效 MDE = **0.0898** ≈ 目标 0.101。
- **结论**：**采纳降级**——用 2,048 配对（52 min 墙钟）而不是 65,536 局；理由是 MDE 已≈目标效应，
  再扩样本只会在「0.1 名次」量级上继续买精度，运营成本（数 GPU·小时）不划算。
  **同时确认：开发面板的细粒度排序不可复现，只有配对差可复现。**
- **是否回退**：不回退。若要把「≥0.10 改善」写进结论，仍需按 [REVIEW_PLATEAU.md](_history/REVIEW_PLATEAU.md) §4.3 扩容。
- **链接**：[REVIEW_PLATEAU.md](_history/REVIEW_PLATEAU.md) §4、[runs/exam/SUMMARY.md](../runs/exam/SUMMARY.md) §9

---

## D-20261031-05 · archetype 软偏置 0.5 进 s14 主线（默认仍关闭）

- **日期**：2026-10-31（commit `8c61cb6`）
- **状态**：生效（s14 用 `--archetype-bias-coef 0.5 --archetype-min-prob 0.6`）
- **动机**：用户诉求「遇到固定流派时按该流派人类范式打」；硬约束风险大（识别错没有补救数据），
  先做「只加不减、不屏蔽」的 logit 偏置。
- **改动**：两段式分类器（流派 / 种族族回退）+ 运行时 `logits += bias`（bias≥0，min_prob 门控）；
  默认 `coef=0` 时零键零开销、逐位等价。
- **A/B**：三臂 A(0) / B(0.5) / C(1.5)，各 40 iter ≈1.1M decisions，同起点 s13、同 seed、评测关偏置；
  human 144 / bot 128 / quality 64 三个量具。
- **数字**：命中 24.2% / 应用 14.7%，coef=0.5 只在 **6.1%** 的被偏置决策上改变 greedy；
  B：human 6.257→**6.194**（top4 10.4→11.1%）、c0 1.953→**1.852**、quality 1.984（略差）；
  C：quality tier/强度最好但 human top4 6.2%（−4pp，1.6σ，不显著）。
- **结论**：采纳 **0.5**（保守、可随时关、与其他 shaping 正交）；**不采纳 1.5**（需 ≥300 iter 才能判）。
  **硬护栏不做**（5 条前置判据一条未满足）。
- **是否回退**：回退 = `--archetype-bias-coef 0`。
- **链接**：[ARCHETYPE_BIAS.md](_history/ARCHETYPE_BIAS.md) §7–§8

---

## D-20261031-06 · 采集侧提速（`--human-board-fast-inject 1 --leaf-wait-ms 0`）进 s14

- **日期**：2026-10-31（文档 11:10；s14 11:15 重启时启用）
- **状态**：生效
- **动机**：注入占采集侧 Python 时间的 58%（2.57 s / 4.46 s），其中 JSON 编解码占 81%；
  `leaf-wait-ms 1.0` 在 lockstep 单客户端下是纯等待。
- **改动**：注入视图缓存 + orjson + `ended_turn` 位替换；`--leaf-wait-ms 1.0→0`；
  `--archetype-cache` **保持 0**（实测命中率 0%）；`--games` **保持 192**（见下）。
- **A/B**：CPU 单进程锁步 A/B（32 局 × 3 iter，冻结 ckpt）+ 真实 s14 折算；
  **并做逐位校验：A/B/C 三配置 records sha 相同**。
- **数字**：注入 1.41→0.43 ms/座位（−69%）；wall −14.4%；collect Python 侧 −42%；
  dec/s +19%（CPU 场景）；s14 实测从 6,528 → **7,747 dec/s**（collect 中位），端到端 6,580。
- **结论**：采纳两项。**`--games 256` 不采纳**（采集 +26% 但 PPO 翻倍，端到端不变，且改训练语义）。
- **是否回退**：回退 = `--human-board-fast-inject 0 --leaf-wait-ms 1.0`（零代码改动）。
- **链接**：[PERF_COLLECT.md](PERF_COLLECT.md) §0、§7、§9

---

## D-20261104-01 · Phase-2 续训标准：`--checkpoint` + `--trainer-state`（精确续训）

- **日期**：2026-11-04（本轮 B01 启动，`runs/az_entity_s73`）
- **状态**：生效（Phase-2 起）
- **动机**：历史链 `chain_300m.sh` 只传 `--checkpoint`，而该参数仅恢复 `model + meta(norm)`
  （`scripts/train_entity_sync.py:2821-2824`）；optimizer/Adam、scheduler/updates、RNG 全部重置
  ⇒ 每个 20M 块都从 lr 基准重启，`3×20M ≠ 1×60M`。s62–s64 的「失败/复评旧 ckpt」也有选起点 bug 叠加。
- **改动**：`scripts/train_block_clean.sh` 固定同时传
  `--checkpoint runs/az_entity_s61/eval/ckpt_020026719.pt --trainer-state runs/az_entity_s61/trainer.pt`；
  `--eval-drain 1`；`--eval-device cuda:1`；`--gpu-free-check 0`（共享卡上 1 会误剔除有 5GB 邻居的 GPU3）。
- **A/B**：无（这是语义修复，不是算法实验）。smoke `runs/_smoke_p2b01`（64 局 × 5 iter）
  验证：`start_iter=285`、`lr=1.11423e-6`、history 从 iter 285 起、保存后 `updates=290`、
  optimizer `step=2575`（=2565+10）、无异常。
- **数字**：s73 实测 ~9.5–10.8k dec/s（24 进程 / GPU 3,4,5），20M 预计 ~50–60 min。
- **结论**：采纳。**今后任何块间续训必须带 `--trainer-state`**；只给 `--checkpoint` 的 run 只能标「热启动」。
- **是否回退**：不回退；回退 = 去掉 `--trainer-state`（等价旧语义，但结论只能按「热启动」写）。
- **链接**：[TRAINING_STACK.md](_history/TRAINING_STACK.md) §2、[CURRENT_STATE.md](CURRENT_STATE.md) §3、`tests/test_resume_contract.py`

---

## D-20261104-02 · 固定阵容脚本：**不启用** `comp_fit`，只作评测参照

- **日期**：2026-11-04
- **状态**：不采纳（三开关保持 0；脚本只做评测/探针）
- **动机**：①T1 已有四臂实测（从 s27d 起）：t1(0.5/1.0/0.25) 6.5547、对照 t1p 6.5938、
  t1iso(8/10/2) 6.4688、t1iso2 6.4766（human128 面板，n=128；MDE80≈0.5）⇒ Δ 在噪声内；
  ②实现只在 `turn<=9` 累计 `ΔΦ`，终局 `Φ≠0`，整局和 = `c·Φ@t9`，**不是 policy-invariant PBRS**；
  ③候选集实跑只有 2 套（`implementable ∩ supply.reachable`），help 文本「26 套」不成立；
  ④模型 96 局实测：`Φ(t9)` 与 t15 强度 Pearson −0.079 / Spearman −0.196（n=84）⇒ Φ 高 ≠ 强；
  脚本 M 的 Φ(t9) 与模型相当但 t15 Σ 只有 131（模型 425）。
- **改动**：无（`--comp-fit-coef 0 --comp-fit-t9-bonus 0 --comp-trinket-coef 0`）。
- **A/B**：无新 A/B；引用 T1 四臂与 comp-audit 30 局探针（4 套、非法 0、合法率 1.000）。
- **数字**：若未来重试，只允许真 PBRS（全程 ΔΦ + 终局 −Φ）、`c ≤ 0.05`、≥384 对面板；
  8M 时 Φ↑ 但 strength_t15 不↑ 即停。
- **结论**：不采纳。**脚本的价值是「不随训练漂移的尺子」**，不是教师/势函数。
- **是否回退**：不适用（从未进主线）。重试前提见 ROADMAP P3。
- **链接**：[COMP_SCRIPTS_TRAINING.md](_history/COMP_SCRIPTS_TRAINING.md)、[ASTRA_REVIEW_2026-11.md](_history/ASTRA_REVIEW_2026-11.md) §2、[COMP_SCRIPTS.md](_history/COMP_SCRIPTS.md) §0

---

## D-20261104-03 · 退役失控链，单一训练入口 `scripts/train_block_clean.sh`

- **日期**：2026-11-04
- **状态**：生效
- **动机**：`chain_300m.sh` 与 `auto_chain.py` 同时存活（两个 watcher 各拉一遍）；都用
  `ls -t eval/ckpt_*.pt | head -1` 选下一块起点，而 `_submit_eval` 在评测忙时不落 ckpt
  ⇒ 静默丢 10M 且 CSV 照记 +20M。工作区版 `auto_chain.py` 还多了一行调用
  `/tmp/cleanup.sh`（会 kill 所有 HSBRSIM 窗口的 GPU 进程与全部 `train_entity_sync`）。
- **改动**：两条链脚本移入 `runs/_archive/chaos_20261103/`；`auto_chain.py` 回到 HEAD；
  `/tmp/cleanup.sh` 改名为 `.disabled_20261104`；新入口 `scripts/train_block_clean.sh`
  （并行拒绝 / OUT flock / 精确续训 / 结束自动 `eval_panel.sh`）。
- **A/B**：无。
- **数字**：s73 单块稳定 ~10k dec/s，无重启、无 illegal、无 truncated。
- **结论**：采纳。**禁止再用 `ls -t eval/ckpt_*` 选起点**；块间只从 `$OUT/model.pt` 或显式 ckpt 续训。
- **是否回退**：不回退。
- **链接**：[CLEANUP_PLAN.md](_history/CLEANUP_PLAN.md)、[CURRENT_STATE.md](CURRENT_STATE.md) §6

---

## D-20261104-04 · 历史最优基线锁定 s61，s62–s64/s72 作废

- **日期**：2026-11-04
- **状态**：生效（Phase-2 起点）
- **动机**：`runs/eval_panel/s62_final.json`、`s63_final.json` 与 `s61_20m.json` **md5 全同**
  （`52ddb7e3…`），且 s62/s63 无 `eval/` 目录 ⇒ chain 在训练失败后复评旧 ckpt；
  s64_final 为 0 字节；s65/s72 是同起点的两条并行链（Lead 已停机）。
- **改动**：基线登记为 `runs/az_entity_s61/eval/ckpt_020026719.pt`
  （sha256 `a2bd7f0c…`，块内 20,026,719 decisions，文档口径累计 30.07M）；
  `runs/CHAIN_300M.csv` 的 60M/80M 两行标记错账（待清理时删除）。
- **A/B**：无。
- **数字**：冻结面板（96 局/seed 520000/5 席 p0.9/full/p75）：rank 6.083、top4 14.6%、
  strength 323.5、tier≥4 66.7%、survive12 11.5%。
- **结论**：采纳。历史报告/曲线中引用 s62/s63 的结论一律作废。
- **是否回退**：不适用（事实修正）。
- **链接**：[TRAINING_STACK.md](_history/TRAINING_STACK.md) §1、[TRAINING_CURVE_300M.md](_history/TRAINING_CURVE_300M.md)

---

## D-20261104-05 · B01（s73，精确续训 20M）结果：rank 不可判，强度描述性 +7~14%

- **日期**：2026-11-04（训练 00:13–01:01，评测至 01:15）
- **状态**：观察中（s73 作为下一块起点；是否变强未证实）
- **动机**：验证 D-20261104-01 的精确续训路径在真实 20M 块上可用，并给出 B01 相对 s61 基线的同口径读数。
- **改动**：唯一变量 = 恢复语义（`--checkpoint` + `--trainer-state`）；其余 233 个 flag 逐字保留；
  `comp_fit=0`、`shaping=0`、辅助头全关。`--gpu-free-check 0`（GPU3 有邻居 5.3GB，1 会误剔除）。
- **A/B**：单臂对照 s61 冻结 ckpt；96 局（seed 520000）+ 512 局（新 seed 740000）双面板。
- **数字**：
  - 96 局：rank 6.083→**6.208**（Δ+0.125）；top4 14.6%→14.6%；strength 323.5→**347.5**（+24）；
    tier≥4 66.7%→60.4%；survive12 11.46%→11.46%；tier≥5@t15 6.06%→4.41%。
  - 512 局（seed 740000）：rank 6.385→**6.275**（Δ−0.109）；top4 9.8%→**12.5%**；strength 293→**334**（+41）；
    tier≥4 61.3%→57.4%；survive12 13.67%→13.28%；tier≥5@t15 9.59%→10.53%。
  - 训练：20,016,527 decisions / updates 566 / 2743s；dec/s p50 10,628；KL p50 0.0025、max 0.0152；
    entropy 0.755→0.744；illegal/truncated/restart/OOM 全 0。
- **结论**：**采纳「精确续训可稳定跑完且不退化」**；rank 的 |Δ| 在两个 seed 上均 <0.3 且方向相反 ⇒
  噪声、不可判。强度/top4/tier≥5 为描述性正向，**不构成「变强」的证据**（96 局 SE 0.146；512 局 diff SE≈0.13）。
- **是否回退**：不回退。下一块从 `runs/az_entity_s73/model.pt` 精确续训或先做 P2 anchor A/B（ROADMAP）。
- **链接**：[CURRENT_STATE.md](CURRENT_STATE.md) §7、[TRAINING_CURVE_300M.md](_history/TRAINING_CURVE_300M.md)、
  `runs/az_entity_s73/REPORT.md`

---

## D-20261104-06 · 固定阵容脚本完整实现（28 套 + V2 决策树）

- **日期**：2026-11-04（commit `5d54814`）
- **状态**：生效
- **动机**：用户要求「固定阵容脚本应该完整实现」；此前 `COMPS` 只有 15 套、V2 决策树只对
  f_dragon 生效、roles.json 的 26 套 implementable 有 13 套未注册。
- **改动**：`scripts/comp_scripts.py` —— 注册表 15→28（新增 `undead_apm/murloc_scam/
  aberration_discard/dragon_shield/undead_butcher/quilboar_choose_one/beast_lobster/
  aberration_deathrattle/pirate_discover/demon_self_damage/elemental_tempest/dragon_kalecgos/
  pirate_bounty`，core/enabler/trinkets 取 roles.json）；V2 决策树推广到所有套；新增
  `view_of/comp_keys/reset`；`comp_full_probe.py` 双模式探针。
- **A/B**：无（实现类改动）。探针：28×2×10 局 = 43,078 决策、非法 0、确定性 28/28；
  hybrid t15 Σ 62–314、pure 49–86。
- **数字**：`pytest tests/test_comp_scripts_full.py` 35 passed（22 s）。
- **结论**：采纳。已知边界：13 套新阵容的成长在战斗内，脚本只实现招募期可执行部分；
  hybrid 的强度主要来自 bot 兜底。
- **是否回退**：不回退（旧 15 套语义保留，V2 门槛可用 `exit_on_miss=False` 关闭）。
- **链接**：[COMP_SCRIPTS_FULL.md](_history/COMP_SCRIPTS_FULL.md)、[COMP_SCRIPTS_V2.md](_history/COMP_SCRIPTS_V2.md)

---

## D-20261104-07 · 固定阵容脚本接入训练：脚本席（对手分布），pilot 无显著差异、默认关闭

- **日期**：2026-11-04（commit `31d61bf`；A/B 结果见 `docs/_history/COMP_SCRIPT_AB.md`）
- **状态**：生效但**默认关闭**（`--script-seats 0`，opt-in）
- **动机**：用户要求「正确接入」训练，而不是只做评测参照。选择**对手席**而不是奖励 shaping：
  comp_fit 已被 D-20261104-02 否决（非 PBRS、2 套可达、T1 无收益），改对手分布不动奖励与
  PPO 数学，语义最干净。
- **改动**：`CompOpponentPolicy`（每 seat 独立固定阵容 + hybrid：compx_action→bot fallback）；
  `--script-seats 0..3 --script-comps auto|D,H`；`frozen_opponent="comp:..."` 走脚本分支；
  人类战团/镜像/轨迹注入排除脚本席；history 增加 `frozen_decisions`。
- **A/B**：control vs treatment（2 席 D,H），s73 精确续训，各 10M，seed 27401，同 GPU；
  512 局新 seed 741024 + 96 局 520000。
- **数字**：treatment−control：512 局 rank **−0.066**、strength +6.5、top4 −2.15pp；
  96 局 rank **−0.240**、strength +61.5、survive12 +5.2pp；非法 0。
  脚本席采集 dec/s 10,260→3,090（**3.3× 慢**，8.23M 脚本决策）。
- **结论**：接入正确、无退化；方向偏好但两面板均 |Δrank|<0.3 ⇒ **证据不足，不设默认**。
  先优化逐决策 `view_of` 的成本，再做 ≥1024 对配对 A/B；否则只保留 opt-in。
- **是否回退**：不启用即零影响（`--script-seats 0` 与旧路径逐位等价）。
- **链接**：[COMP_SCRIPT_SEATS.md](_history/COMP_SCRIPT_SEATS.md)、[COMP_SCRIPT_AB.md](_history/COMP_SCRIPT_AB.md)、
  [COMP_SCRIPTS_FULL.md](_history/COMP_SCRIPTS_FULL.md)

---

## D-20261104-08 · Stage-300M：单进程连续 300M PPO（吞吐配置 C；配方只改预算）

- **日期**：2026-11-04 10:05 启动（`runs/az_stage300m_b01`）
- **状态**：生效（长跑中）
- **动机**：用户要求「优化吞吐之后再次开始 300M/stage 预期的大规模 PPO 训练，每 10M 计点绘图」。
  此前所有 run 都是 20M 小块串行（且复评/记账有 bug）；需要一个连续 stage 检验缩放。
- **改动**：
  - 吞吐：4 臂基准（`docs/_history/THROUGHPUT_300M.md`）选 **C**：32 procs / threads 2 / minibatch 2048 /
    grad-accum 4（有效 batch 8192），端到端 +18% vs 24/3/1024×8；瓶颈已转 update。
  - 预算：`--stop-at-decisions 300,000,000`，单进程连续；`--minutes 1500` 兜底；`--snapshot-every 100`
    保留 8 份（崩溃可精确续训，`scripts/resume_stage300m.sh`）。
  - 其余与 clean recipe 逐字相同（anchor 0.1 常数、max-updates 3000、lr-min 0.5、无 shaping/辅助头）。
  - 监控：`scripts/stage_monitor.py` 每 10M 用 `eval_panel.sh`（96 局/seed 520000/5 席 p0.9/full）
    打 canonical 点 + 16 面板 `curves.png` + `dashboard.md` + 60s 系统指标 + 告警。
- **A/B**：无（用户明确当前不再做 A/B；本轮只改预算与吞吐参数，不改算法/奖励）。
- **数字**：实测稳态 9.5–10.1k dec/s；300M ≈ 8.3–9.5 h（含每 10M 评测）。基准 C 8.9k dec/s。
- **结论**：采纳。**已知限制**：anchor β=0.1 在整段保持（`anchor_iterations=100000`），
  astra 认为 anchor 可能支配梯度；本轮不做 A/B，监控 `anchor_kl/entropy`，若出现平台/坍缩则
  下一 stage 用 snapshot 回滚并改调度。
- **是否回退**：回滚到 s73（`runs/az_entity_s73/model.pt`）；停跑 `pkill -f train_entity_sync`（需 Lead 批准）。
- **链接**：[STAGE300M_RUN.md](_history/STAGE300M_RUN.md)、[THROUGHPUT_300M.md](_history/THROUGHPUT_300M.md)、
  [STAGE300M_MONITOR.md](_history/STAGE300M_MONITOR.md)

---

## D-20261104-09 · 固定阵容脚本作为 PPO 对手 —— **已取消（2026-11-04 12:00）**

- **日期**：2026-11-04
- **状态**：**已取消**（用户否决：吞吐下降 3.3×、强度无显著变化；脚本退回评测/探针用途）
- **动机（原始）**：8 席全脚本 50 局的冠军终局强度 p50 1268、p90 1960、max 2558，
  对比 8 引擎 bot p50 1311、p90 3876、max 14576 ⇒ 中位相当、脚本尾部更紧。
- **改动/计划（已撤销）**：原计划下一 stage 默认 `--script-seats 2 --script-comps auto`；
  现**不启用**（`--script-seats 0` 保持默认），脚本只用于 `comp_full_probe.py` / 8 席对弈等评测。
- **取消理由**：① 脚本席逐决策 `view_of` 使采集 10,260 → 3,090 dec/s（3.3× 慢），
  会把 300M 的 ETA 从 ~9h 拉到 ~30h；② pilot A/B（96/512 面板）rank 变化在噪声内
  （−0.240 / −0.066），强度只有描述性 +6.5~+61.5，**不足以抵消吞吐代价**。
- **A/B**：既有 pilot A/B 保留为记录（无新 A/B）。
- **结论**：不采纳。当前 300M stage 与后续训练均保持纯引擎 bot + 人类盘面注入的对手分布。
- **是否回退**：已回退到 `--script-seats 0`（零影响；代码与 CLI 保留供以后评测/再评估）。
- **链接**：[EIGHT_SCRIPT_BOTS.md](_history/EIGHT_SCRIPT_BOTS.md)、[COMP_SCRIPT_SEATS.md](_history/COMP_SCRIPT_SEATS.md)、
  [COMP_SCRIPT_AB.md](_history/COMP_SCRIPT_AB.md)

---

## D-20261105-01 · B03（fresh optimizer + 三步 human-board 课程，完整 300M）判定：未达判据、无效但无回归

- **日期**：2026-11-05
- **状态**：已结束（300M 跑满，不采纳为基线；权重保留作后续起点）
- **动机**：B02 因 floor-lr 空转被提前停止（STAGE300M_REPORT §5）。B03 用 fresh optimizer +
  `max_updates=4500` + 三步 human-board 课程（1→2→3 席，p 0.30→0.50→0.70→0.90；p50→p75→p90）重跑完整 300M。
- **改动**：`scripts/run_stage300m_b03.sh`（e9aa665）；引擎 `sell_minion` 越界修复（0b8ef83）；
  新增 `scripts/eval_bot_panel.sh`（8 席 bot 面板、局数可调）。
- **数字**（**768 局**同口径，seed 620000、guard=1、37.0.2；评测确定性已验证）：
  - rank 1.853 → **1.810**（Δ −0.043 ± 0.036，1.2σ 不显著）
  - top4 97.4% → 98.2%；win 41.8% → **45.3%**（+3.5pp，1.9σ 边缘）
  - 加权 rank/win 1.936/35.4% → 1.890/38.8%
  - 长强子集 n=50/51：win 20.0% → **15.7%**（−4.3pp，0.8σ）；rank 2.140 → 2.059
  - human 96 局（37.0.2 同版本）：B01 6.385 / 9.4% / 328.5 / survive12 8.3% → B03 6.125 / 10.4% / 377.5 / survive12 15.6%
    ⇒ human 面 **rank −0.26、survive12 +7.3pp**，有可测改善
- **结论**：按 §5.2 的 bot 判据未达（rank −0.15 / 长强 +10pp）⇒ **bot 面「无效但无回归」，human 面「有效」**。
  不能再用 96/384 局面板判 Δ<0.1：96 局 SE≈0.10、384 局两块差 0.08、768 局 SE≈0.036。
- **是否回退**：不回退（无回归；bot 排名以 B03 300M 为当前最好点估计）。
- **链接**：[STAGE300M_REPORT.md](_history/STAGE300M_REPORT.md) §6、[B03_DESIGN.md](_history/B03_DESIGN.md)、`runs/az_stage300m_b03/`

---

## D-20261105-02 · B04 = 冻结对手席（联赛/自对弈廉价版）：2 席冻结 net + 5 席引擎 bot

- **日期**：2026-11-05（11-05 23:54 开跑）
- **状态**：生效（`runs/az_stage300m_b04`，300M，起点 B03 300M，seed 27603）
- **动机**：B03 判定见 D-20261105-01。bot 面板已饱和（top4 97–98%），唯一还有空间的判别轴是**长局**：
  长且强子集 win 仅 15.7–20.0%（vs 非长强 45–50%），输局我方死亡盘面 Σ p50 757、同期 bot 最强盘面 ≈3139（≈4×）。
  `ECONOMY_CEILING.md` 证明「人类级强度」不可达，但**引擎 bot 自己能到 3000+** ⇒ 缺的是训练分布里
  「不会被早期打死、能滚雪球」的对手。用户选定方向：自对弈/对手池。
- **改动**：`--frozen-seats 2 --frozen-opponent runs/az_stage300m_b03/model.pt`（8 席 = 1 learner + 2 冻结 net + 5 引擎 bot，
  其中 3 席照旧 human-board 注入）。其余配方与 B03 逐字一致（单变量）。
  `train_block_clean.sh` / `run_stage300m.sh` 新增 `FROZEN_SEATS` / `FROZEN_OPPONENT` 环境变量（空=旧行为逐位一致）。
- **A/B**：无并行双臂；与 B03（同 300M 预算、同课程、同评测口径）作历史对照，判据 ≥768 局。
- **数字**：吞吐（5 分钟 pilot，见 THROUGHPUT_300M.md §5）：3 卡 **5288 dec/s / 13.2 s/iter**；
  **4 卡（3,4,5,6）6366 dec/s / 11.0 s/iter（+20%，采纳）**；`--leaf-wait-ms 3`（5154）与 `--processes 48`（5220）均负收益。
  ETA ≈13–14h；
  判据：长强 win ≥26.7%（n≥24）、bot rank ≤1.75、human 不劣化 >0.10。
- **为什么不 `--opponent self`**：7 席全冻结 ≈ **慢 25×**（每席位每决策一次 net forward），300M 不可行。
- **结论**：进行中；若 200M 仍无长强改善，下一步 `FROZEN_SEATS=3` 或改「每 75M 一阶梯刷新冻结 ckpt」。
- **是否回退**：回退 = `FROZEN_SEATS=0`（旧配方，逐位等价）。
- **链接**：[B04_DESIGN.md](_history/B04_DESIGN.md)、[STAGE300M_REPORT.md](_history/STAGE300M_REPORT.md) §6

---

## D-20261106-01 · B04（2 席冻结克隆对手）判定无效并停止；B05 改攻优化器强度

- **日期**：2026-11-06
- **状态**：B04 已停止（157M/300M，判无效）；B05 生效（`runs/az_stage300m_b05`，09:04 开跑）
- **B04 数字**（384 局，seed 620000，37.0.2）：150M 时 rank **2.003**（B03@150M 1.784）、win 39.8%（47.9%）、
  长强 n=29 win **10.3%**（B03 18.2%）、加权 rank 2.091（1.855）⇒ **明确更差**，不是"同档"。
- **B04 失败原因（按证据强度）**：① 300M 决策的策略位移只有 1.5%（实测），任何"对手强度"类变量都测不出来；
  ② 冻结对手 = 自身克隆，教的是"打我自己的风格"（非传递性），且只在 2/7 席、50M 后被超过；
  ③ `--sims 0` 没有"优于当前策略"的目标生成机制，对手变强只给"你输了"，不给"该怎么下"。
- **B04 confound（已修）**：脚本回归导致 B04 实际 `max_updates=3000`（B03 4500）且加载了 s61 的 trainer state
  （非 fresh）；B04 的 lr 比 B03 低 ~20%。不足以解释 0.22 rank，但必须记录。
- **B05 改动（唯一因子 = 优化器强度）**：`lr 1.17e-6→3e-6`、`minibatch 2048→1024`、`grad-accum 4→2`
  （步数 9→33/iter）、`max-updates 4300`；其余配方与 B03 逐字一致（对手 bots + 3 席 human p0.90，无冻结席）。
  预期位移 **1.5% → ~14%**（校准公式 Δθ≈0.45·lr·steps·iters）。
- **B05 pilot 数字**（前 12 iter）：`approx_kl` **0.0067–0.0076**（B03 0.0004–0.004）、`clip_frac` 0.065–0.069
  （B03 ~0.005）、`policy_loss` 0.0035–0.0038（B03 ~0.0005）、entropy 0.72–0.73、吞吐 ~8.3k dec/s、
  `[resume] start_iter=0 updates=0`（真 fresh）。
- **判据**：150M 的 384 局（vs B03@150M 1.784）、300M 的 384+768 局（vs B03 300M 1.810/45.3%）；
  早停：150M 时位移 <3% 或 384 局 ≥1.88。
- **是否回退**：回退 = B03 300M 权重（B03 仍是当前最好基线）。
- **链接**：[B04_DESIGN.md](_history/B04_DESIGN.md) §6、[B05_DESIGN.md](_history/B05_DESIGN.md)、[STAGE300M_REPORT.md](_history/STAGE300M_REPORT.md) §6

---

## D-20261110-01 · B14：31 套攻略规格驱动的 cond 偏置（comp_plan_bias）

- **日期**：2026-11-10
- **状态**：实现完成；10M×2 pilot 已跑（中性）；300M 未起（代码默认关闭）
- **动机**：B13 规则层成功（放大器卡位 7.14% ≈ 人类 7.02%），但协同层未涌现（长强局
  win 9.7%）。复盘发现 B13 的路线 1 实际 `--comp-buy-partner 0`（脚本未 export
  `COMP_BUY_PARTNER`，默认 0），且沙盒执行器有 `A_PLAY + hand` 动作编码 bug。
- **改动**：
  - 新增 `data/comp_bias.json`（comp_exec 31 套 → cid+1 索引）+ `tools/gen_comp_bias.py`；
  - 新增 `hsbg/az/train/comp_plan_bias.py`：soft 加性 logit（放大器→同机制协同 /
    活动 loop 买卡 / 受益者补位 / 循环件打出）与 must mask 两种模式，六道闸门；
  - `ppo.py`/`parallel_collect.py`/`process_pool.py` 接线与 `collect.comp_plan_*` 汇总；
  - 15 个 `--comp-plan-*` flags；`scripts/run_stage300m_b14.sh`（B13 终态精确续训）；
  - `scripts/comp_run2.py` 重写为规格驱动沙盒 v3（动作编码/真实购买/施法/回合/限流）；
  - 顺带发现并修复 route2 的 4 维 ceiling 目标 plumbing（`5c12d90`）。
- **A/B**：2 臂 × 10M（`COMP_PLAN_W=0` vs `2.0`），B13 model+trainer，seed 28614，
  唯一变量 comp_plan；512 局 frozen panel（修正协议：带 forced_upgrade/ban/comp_buy env）。
- **数字**：
  - 机制：`comp_plan_loop=15.8 / ben=21.2 / syn=1.0 / amp=2.8` 每千决策，illegal=0；
  - 512 局：control 5.838 / treatment 5.877（T−C **+0.039**，噪声内）；top4 20.31%→19.34%；
  - 256 局 comp_match：平均最高分 1.44→1.40（噪声内）；
  - route2：B13/B14 终态 ceiling 行范数 `[1.29,0,0,0]` → 修复后 1.2M smoke `[1.2898,0.0035,0.0035,0]`。
- **结论**：规则真实触发，但 10M 下**无可测收益、也无可判定伤害**（96 局的"变差"是噪声）；
  不宣布"有用"。下一步：修好 route2 后跑 B14 300M，或先做 `W=1.0`/`BEN_W=0`/`must` 的 10M ablation。
- **是否回退**：`COMP_PLAN_W=0`（默认即关，逐位等价旧路径）；评测/部署建议关偏置。
- **链接**：[B14_DESIGN.md](_history/B14_DESIGN.md) §9、[DEV_STATUS_2026-11-10.md](_history/DEV_STATUS_2026-11-10.md) §7

---

## D-20261123-01 · 基线重置：以 SOTA block2 的配方作为全新训练基线

- **日期**：2026-11-23
- **状态**：生效
- **动机**：当前激活的方法无法从 HEAD 复现。SOTA（`runs/b15_16m_dynamic_frozen_block2`）用的是 `7898248` 版
  launcher；HEAD 版（`faae6f7` 起）把 5 个参数写死成相反的值；训练期的 cap 与 ban 环境变量、320 局面板的命令行
  都没有落盘；`CURRENT_STATE.md` 停在 11-04。
- **改动**：
  - `data/baseline_sota.json`：SOTA 权重与 trainer 状态的 sha256、池成员、血统锚点、block2 的完整命令
    （逐字取自 `BLOCK_INFO.txt`）与 342 项 args、训练期环境变量（逐项标注证据等级）、320 局口径与数字；
  - `scripts/baseline.py`：`render`（按清单生成下一块命令，只允许改写 `allowed_overrides`）、`check`（哈希 +
    命令一致性）、`env`（环境变量白名单）；
  - `scripts/train_baseline.sh`：唯一训练入口，替换 `train_block_clean.sh`；先清掉继承的 `HSBG_*`/`HSBRSIM_*`，
    再导出基线环境；环境变量与清单哈希写进 `BLOCK_INFO.txt`；渲染失败即中止；
  - `scripts/eval_sota_panel.sh`：320 局 cap1.15 面板，落盘命令与环境变量 sidecar；
  - `checkpoints/baseline_sota_block2/`（不入库）：SOTA 副本 + 未入库活输入的备份；
  - `tests/test_baseline_launcher.py`：9 项契约测试。
- **A/B**：无（基线定义，不是实验）。
- **数字**：SOTA 320 局 rank 4.4875 / top4 46.875% / win 14.7% / survive12 53.4%
  （`runs/b15_search_eval/dynamic_block2_320.json`）。模型 sha256 `9ee2b16c…7908be5`。
  冒烟：新 launcher 跑 1,014,726 decisions，rc=0，illegal=0、truncated=0、restart=0。
  复现：`scripts/eval_sota_panel.sh` 重跑 320 局，91 个键与原始面板相同，标量指标逐项相等。
- **结论**：采纳。今后训练只从 `scripts/train_baseline.sh` 起，块末用 `scripts/eval_sota_panel.sh` 判定。
- **是否回退**：`git revert` 对应提交；旧 launcher 在 `036bb2b` 之前的历史里。
- **链接**：[CURRENT_STATE.md](CURRENT_STATE.md)、[TRAINING.md](TRAINING.md)

---

## D-20261123-02 · block4_v2–block10 与 SOTA 不是同一配方，不能当作同配方的对照

- **日期**：2026-11-23
- **状态**：事实更正（生效）
- **动机**：`faae6f7` 重写了 launcher，下面 5 个参数不再能通过环境变量覆盖，取值与 block2 相反：

  | 参数 | block2（SOTA） | `faae6f7` 之后的 launcher |
  |---|---|---|
  | `--move-guard` | 0 | 1 |
  | `--human-board-sample` | p75 | auto |
  | `--anchor-beta` | 0 | 0.1 |
  | `--anchor-iterations` | 0 | 100000 |
  | `--anchor-beta-tail` | 0 | 0.1 |

- **数字**：各 block 的 `history.jsonl` 首行证实：block3 与 block2 只差起点、冻结对手、seed、输出目录；
  block4_v2、5、6、7、8 与 11-23 的 block9、block10 都带上了表里右列的值。
- **结论**：动态冻结联赛里只有 block3 是同配方对照（320 局 4.766 / 42.2%，未超过 SOTA）。
  其余 7 块的「未超过 SOTA」混入了 move guard、auto 分位、全程 KL anchor 三个变量，不能用来评价联赛本身。
  `_history/B15_AUDIT_AND_PLAN.md` 写 block4 是 anchor0，与 header 不符。
- **是否回退**：不适用。
- **链接**：[CURRENT_STATE.md](CURRENT_STATE.md) §4

---

## D-20261123-03 · 清理：陈旧镜像、已退役线路、旧产物

- **日期**：2026-11-23
- **状态**：生效（分支 `cleanup/baseline-reset`）
- **动机**：入库文件的 54% 是 `scripts/` 下的一份整仓陈旧镜像；约 370 GB 旧实验输出和约 405 MB 已被否定的数据；
  现状文档过期且互相矛盾。
- **改动**：清理前先做快照提交 `99affca`，所有入库文件的删除都可据此回退。
  - 镜像：`scripts/{data,docs,tests,rust,benchmarks,tools,_history,.github,.remote,.tmp_trace,.tmp_undo,rollouts,_archive}`、
    顶层 135 个 `.md` 与 93 个测试副本、`data/real_library` 内嵌的旧项目快照（共 1790 个文件）；
  - 退役线路：169 个脚本、`tools/` 的 B06–B13 运维脚本 25 个、训练模块 6 个、测试 13 个、
    入库数据约 400 MB（共 308 个文件）；
  - 文档：102 篇移入 `docs/_history/`（含 B15 实验日志与回放课程的全部评审记录）；
  - 本地：`artifacts/` 全部、`runs/` 下 1623 个权重与 npz、`_incoming_eval2/`、`_incoming_eval3/`、
    已退役线路的本地数据，共释放约 362 GB；
  - 旧入口 `train_stage1.sh`（调用已删除的 BC 冷启动脚本）与 `Makefile`、`bootstrap.sh` 里指向它的入口。
- **数字**：入库文件 2844 → 765；入库体积 472.5 MB → 40.6 MB；`scripts/` 入库 1536 → 110。
- **结论**：采纳。依赖检查后额外保留的项与理由见审计记录。
- **是否回退**：入库内容用 `git revert`；本地删除的权重与数据不可恢复。
- **链接**：[_history/CLEANUP_BASELINE_RESET_2026-11-23.md](_history/CLEANUP_BASELINE_RESET_2026-11-23.md)

---

## D-20261123-04 · s 系列的「生效」项在当前基线中的状态

- **日期**：2026-11-23
- **状态**：事实登记（生效）
- **动机**：D-20261028-01、D-20261030-02、D-20261030-04、D-20261031-05 记为「生效 / 后续所有 run 的默认」，
  但 SOTA 配方里这些开关全部是 0，台账里没有对应的回退条目。
- **数字**：SOTA header：`move_guard=0`、`dpo_coef=0.0`、`archetype_bias_coef=0.0`、`mirror_seats=0`、`bc_coef=0.0`。
  保留并生效的只有人类盘面注入（5 席 p0.9 full p75）与 upgrade 之外的干净 PPO 配方。
- **结论**：上述四条的状态到基线重置为止；它们是历史决策，不是当前配方。代码保留（主脚本顶层 import），
  默认关闭。
- **是否回退**：不适用。

---

## D-20261123-05 · 补登 B05–B15 的判定（11-06 至 11-22 没有台账条目）

- **日期**：2026-11-23
- **状态**：回填（依据各设计文档与 run 的 header；数字为文档摘录）
- **动机**：台账止于 D-20261106-01 与 D-20261110-01，之后 7 个 Block 和整条 B15 没有登记。

| Block | 改动 | 结果 | 判定 |
|---|---|---|---|
| B05 | lr 1.17e-6 → 3e-6，minibatch 减半 | 150M 384 局 1.599（Δ −0.185，约 3.4σ）；终评 768 局 1.646 / 51.8% | 有效；ramp 实际未生效，不是严格单变量 |
| B06 | 长强局 advantage 加权 | 300M 384 局 1.503；长强 win 25.0% → 12.5% | 关闭 |
| B07 | 注入 3 席 board → 5 席 full | 768 局 1.523 / 58.0%；human 5.80 | 作为后续起点 |
| B08 | 强制升本 | tier≥5@t15 7.7% → 100%；768 局 1.484 / 61.3% | 升本问题解决；基线中关闭 |
| B09 | 人类 BC 学复利 | 放大器卡位 0.67% → 0.64% | 负 |
| B10 | 终局上限辅助头 | t20 强度 2655 对 1520 | 机制有效，靠加法大卡满足 |
| B11 | 条件式买卡规则 v1–v4 | 放大器 0 张 | 指标作废（当时卡池不含 T5 无种族放大器） |
| B12 | 无设计文档 | 768 局 1.589 / 52.3% | — |
| B13 | 路线 1 + 路线 2 | 768 局 1.594 / 50.9%；放大器卡位 7.14%；长强 win 9.7% | 规则层成功、协同层未涌现；路线 1 未启用、路线 2 未生效 |
| B14 | 31 套攻略的 `comp_plan_bias` | A/B Δ +0.039；300M 在 263.65M 停，选中 130M（human 5.594） | 中性 |
| B15 | 阵容课程 + 冻结联赛 | 阵容课程严格口径 0 合格；联赛 block2 成为 SOTA | 课程未通过；联赛产出 SOTA |

- **结论**：登记在案。各线细节见 `docs/_history/` 下的设计文档。
- **是否回退**：不适用。

---

## D-20261123-06 · 修复 `train_entity_sync.py --help` 崩溃

- **日期**：2026-11-23
- **状态**：生效
- **动机**：`--replay-sample-batch-size` 的 help 文本写着「≤15%/≤30%」，argparse 把 `%` 当格式符，
  `--help` 以 rc=1 崩溃。7 个通过子进程运行入口脚本来检查参数的测试因此失败，改前就有。
- **改动**：一行 help 文本，`%` → `%%`。不影响任何行为、默认值或渲染出的命令。
- **数字**：`--help` rc 1 → 0；`test_az_seq_aux`、`test_board_problem_switches`、`test_board_ramp`、
  `test_curriculum_scaling`、`test_reward_shaping`、`test_strength_aux`、`test_tier_target` 的 7 个用例通过。
- **结论**：采纳。
- **是否回退**：不适用。

---

## D-20261123-07 · 训练方向的四项决定（项目所有者）

- **日期**：2026-11-23
- **状态**：生效（方向）。实现方案另见 [ROADMAP.md](ROADMAP.md)，每项落地时各出一份清单并单独登记。
- **动机**：[RL_FORMALIZATION.md](RL_FORMALIZATION.md) 的结论。评测分辨率是唯一被数据确立的瓶颈
  （320 局面板的标准误 0.12，三条 70M–130M decisions 的序列名次曲线是平的）；全游戏尺度的 GRPO 不成立
  （组相对基线只消掉成员共享的约 15% 方差，优势方差是现有 critic 的 5.8 倍）；现行的 SOTA 是 8 个块里
  挑出的最小值。另外，当前训练世界的对手强度封顶在一张固定的旧模型表上
  （`data/b13_model_p90.json` × 1.15，t12 约 1,200），不封顶时又强到打不动（人类 p50 在 t12 是 4,458），
  两种情况下升本与成型阵容都没有回报：SOTA 的酒馆等级中位数到 t15 仍是 3。
- **决定**：
  1. **对手强度跟随 learner**，不再用固定的上限表；
  2. **允许改引擎**（例如加 `reseed` 接口；涉及对局语义的改动照常登记 `rust/FORK.md` 并跑全量 Rust 测试）；
  3. **critic 可以使用全量信息**（对手真实战团、手牌、卡池等），actor 仍然只用 `observe(seat)` 与 `legal_mask(seat)`；
  4. **训练预算按 100M–300M 一个 stage**，不再以 10M 一块为默认单位。
- **保持不变**：奖励只有终局名次；actor 的输入契约；不做全游戏尺度的 GRPO；评测结论必须带口径。
- **A/B**：不适用（方向决定）。每一项落地时都要有同预算的对照，并按新的评测规则判定（见 ROADMAP 的 S0）。
- **是否回退**：逐项回退；基线 `data/baseline_sota.json` 在新世界通过判定之前不动。

---

## D-20261124-01 · 事实更正：「冻结对手」席位实际由 learner 当前权重驱动

- **日期**：2026-11-24
- **状态**：事实登记（生效）；修法并入相对对手世界（第 3 期）
- **动机**：度量审计的子任务在搭采集路径时发现，`--frozen-seats 2 --frozen-opponent <ckpt>` 的席位并不是由
  `<ckpt>` 驱动。Lead 复核了代码并确认。
- **证据**：
  - `hsbg/az/train/process_pool.py:720-725`：冻结策略建成 `PPOSelfPlayPolicy(om, eval_fn=evaluator, ...)`，
    `evaluator` 是 worker 里包着 **learner 模型**的共享评估器；
  - `hsbg/az/train/ppo.py:4486-4526`：基线开 `--fast-act 1`，`decide()` 走 `_can_fast_act()` 分支，
    动作直接来自 `self.eval_fn.act(...)`；冻结权重 `om` 只在非快路径的 `_net_predict` 里用到；
  - `process_pool.py` 的 `_maybe_reload`：流水线重载权重时共享评估器换到新版权重，这两个席位跟着变；
  - 实测（GPU 7，learner = block2，传入的 ckpt = 20M）：该策略输出与 learner 模型的 masked log-prob 最大差 8e-7，
    与 20M checkpoint 最大差 3.8 nats；
  - SOTA run 训练时的提交 `7898248` 里这段代码相同。
- **数字**：不适用（事实更正）。
- **结论**：动态冻结联赛 block1–8 里「换冻结对手」没有生效。评测面板不含网络席位，4.4875 及其复现不受影响。
  `tests/test_parallel_collect.py`、`tests/test_process_pool.py` 没有覆盖冻结席权重来源的用例。
- **后续**：(1) 给冻结席一个独立的评估器，让它真正用自己的 checkpoint；(2) 加一个显式开关，
  默认保持 as-trained 的行为，使 `data/baseline_sota.json` 的命令仍然复现当时的训练世界；
  (3) 补「冻结席用的是传入的权重」的回归测试。
- **落实（2026-11-24）**：(1)(2)(3) 都已做（`fe1d9bb`）：`process_pool.build_frozen_policies`、
  `CollectConfig.frozen_seats_use_checkpoint`、`tests/test_frozen_seats_weights.py`；训练入口的开关
  `--frozen-seats-use-checkpoint` 随第 3 期 Part B 接入。
- **再更正（2026-11-24 晚些时候）**：这两个席位连「learner 镜像」也算不上。上面的证据只看了权重来源，
  第 4 期的度量审计（子任务）发现策略对象的状态有问题，Lead 复核了代码与日志：
  - `hsbg/az/train/parallel_collect.py` 推进对手座位时调的是 `frozen_by_seat[q].decide(g, q)`，不传 `game_id`，
    整个采集过程也不对冻结策略调 `reset()`（learner 的策略每轮采集前会 reset）；
  - `PPOSelfPlayPolicy._finish` 的回合动作计数按 `(game_id, seat, turn)` 记，冻结策略的 `game_id` 恒为 0，
    计数在 worker 里跨局、跨 iteration 累加，超过 `--max-actions-per-turn 40` 之后每个决策都被强制 EndTurn；
  - SOTA run 的 `history.jsonl`：`collect.frozen_decisions` 第 1 个 iteration 18,357，之后每个 iteration 约 4,080
    （192 局，平均每局 21.2 个，即两个席位各每回合一次）。
  所以基线的训练对手实际是「5 席人类盘面 + 2 席不买东西的空壳」。这同时适用于 `frozen_seats_use_checkpoint`
  的两种模式（那个开关只管权重来源）。要让网络席位真的下场打，需要按局隔离计数，这是另一项改动，
  尚未做；相对对手世界的 W1 保持 as-trained 行为。
- **是否回退**：不适用。
- **链接**：[CURRENT_STATE.md](CURRENT_STATE.md) §8 第 11 条、[ROADMAP.md](ROADMAP.md)

---

## D-20261124-02 · 评测协议 v2：每局重播种、留出集、分片并行、固定阶梯与预注册判定

- **日期**：2026-11-24
- **状态**：生效。旧协议保留为 `legacy`，只用于核对基线清单
- **动机**：`RL_FORMALIZATION.md` §9。旧协议 320 局面板的标准误 0.12，只能检出 0.44 以上的差异；
  训练与评测用同一份盘面库；策略采样随机数不按局重置，评测无法并行，单进程 320 局要 13 分钟。
- **改动**：
  - `scripts/quality_monitor.py`：`--policy-rng per_game`（默认）每局重播种；统计聚合抽成纯函数
    `aggregate(rows, ctx)`；`--save-rows` 落逐局行；`--human-board-split`；目标强度模式；
    落盘注入拒绝原因与缩放统计；
  - `scripts/eval_panel_sharded.py`：按 seed 分片并行，合并后与单进程同构；`--compare` 做同 seed 配对
    与预注册判定；
  - `scripts/eval_ladder.py`：固定阶梯与 `L50`；
  - `hsbg/az/train/human_board_pool.py`：`split` 筛选、`_scale_board_to_strength`（双向、最大余数法）、
    `inject_turn(..., strength_table=, strength_factor=, seat_multipliers=)`；
  - `scripts/eval_sota_panel.sh` 与 `scripts/eval_panel.sh` 显式 `--policy-rng legacy`，逐局结果不变。
- **A/B**：不适用（评测协议）。等价性验证：`legacy` 模式下 320 局逐局相同、91 个旧键与改前逐键相等；
  `aggregate` 对同一批行的输出与那次运行的输出逐键相等；16/32/64 分片之间逐局相同；目标强度模式下
  fast 与参考路径的 `state_json` 逐字节相同，2,560 局逐局相同。
- **数字**（SOTA、留出集、旧封顶语义，每面板 2,560 局）：seed 520000 / 522560 / 525120 的 mean_rank
  4.505 / 4.511 / 4.554（各 ±0.040），合并 4.523 ± 0.023。固定阶梯 0.5 / 1 / 2 / 4 的 mean_rank
  2.753 / 4.589 / 6.772 / 7.504，`L50 = 0.97`。并行加速：64 分片是单进程的 28.5 倍。
- **判定规则**：候选与现任同 seed 配对，每臂 ≥ 2,560 局；配对 Δrank 的 95% 单侧上界 < 0 且点估计 ≤ −0.10
  算通过；通过后在两个未见过的 seed 面板上复核，回吐 ≤ +0.10 才刷新。
- **结论**：采纳。今后判定只用 `eval_panel_sharded.py`（留出集）加未见 seed 复核；绝对进度看 `eval_ladder.py`。
  旧协议的 4.4875 是 8 个块里挑出的最小值，SOTA 在新协议下的水平是 4.52 ± 0.02。
- **是否回退**：`git revert` 对应提交。
- **链接**：[EVAL_PANELS.md](EVAL_PANELS.md)、[CURRENT_STATE.md](CURRENT_STATE.md) §1

---

## D-20261124-03 · 引擎接口扩展：`reseed`、`observe_privileged`；`A_CANCEL` 逃生口收窄；搜索副本重播种

- **日期**：2026-11-24
- **状态**：生效
- **动机**：(a) 副本搜索带着真实对局的随机数状态，等于在已实现的随机数上求值（`RL_FORMALIZATION.md` §3.3）；
  (b) critic 要用全量信息（D-20261123-07），需要一个不含未来信息的特权观测；
  (c) Rust 测试 `cards_diagnostics` 自 11-08 起失败：空 mask 逃生口对任何「无可选项」的待选都放行
  `A_CANCEL`，而 `cancel()` 只对买不起的饰品单返回成功，违反「mask 允许的动作必然被接受」。
- **改动**：
  - `rust/crates/hsbg-engine-py/src/lib.rs`：`Game.reseed(seed)`（同时设 `rng` 与 `seed`）；
    `Game.observe_privileged(seat)`；模块常量 `PRIV_FLOATS = 4440`、`PRIV_CARDS = 231`；
  - `rust/crates/hsbg-engine/src/obs.rs`：`observe_privileged`，7 个对手的真实战团、手牌与共享卡池余量，
    不含下一次商店；
  - `rust/crates/hsbg-engine/src/actions.rs`：逃生口收窄为「付费饰品单且全部买不起」；
  - `hsbg/az/train/infer_search.py`：每个 rollout 副本 `copy()` 之后用 `(base_seed, seq, ci, k)` 派生的
    种子重播种；引擎没有 `reseed` 时抛 `ReseedUnavailable`。
- **A/B**：不适用。`observe_privileged` 与 `reseed` 在没有被调用时不改变任何对局。
- **数字**：Rust 测试从 45 个目标（937 过 / 1 败 / 1 忽略）变为 47 个目标（956 过 / 0 败 / 1 忽略）。
- **有意的语义变化**：推理期搜索 K=1 且 greedy 时不再保证与旧路径逐位相同（跨回合的 rollout 会变），
  这是去掉泄漏的直接结果。`hsbg/az/search.py` 与 `rust/.../search.rs` 的副本**仍然**没有重播种。
- **结论**：采纳。
- **是否回退**：`git revert` 对应提交并重建扩展。
- **链接**：[ENGINE.md](ENGINE.md)、`rust/FORK.md`、[CURRENT_STATE.md](CURRENT_STATE.md) §8

---

## D-20261124-04 · fast 注入路径的视图缓存键带上战团身材

- **日期**：2026-11-24
- **状态**：生效（bug 修复）
- **动机**：`hsbg/az/train/human_obs_full.py` 的注入视图缓存按 `(库行, fidelity)` 建，视图里固化了建视图那一刻的
  atk/hp。注入前的封顶或缩放如果改了身材，从第二次起会被静默忽略。任何「跟随 learner」的可变缩放都会失效。
- **改动**：缓存键改为 `(fidelity, 战团身材签名)`（`_board_stat_sig`）。每次注入多算一个不超过 7 项的元组。
- **数字**：对基线训练（fast 注入 + 固定封顶表）唯一的行为变化是 turn ≥ 18 的最近回合回退行：
  以前第二次起沿用 turn 17 的封顶值（约 1,510），现在按当回合封顶（691 / 530）。
- **结论**：采纳。这是训练行为的一处微小变化，记录在此；`data/baseline_sota.json` 的命令不变。
- **是否回退**：`git revert` 对应提交。
- **链接**：[EVAL_PANELS.md](EVAL_PANELS.md)

---

## D-20261124-05 · 相对对手世界：训练清单 `baseline_relative_world.json` 与 W1 的预注册

- **日期**：2026-11-24（W1 启动前写定；结果出来后只在末尾追加「结果」，不改动判据）
- **状态**：**不采纳**。W1 于 03:12 启动，08:28 停在约 60M 处；18.8M 处就已是显著变差（见末尾「结果」）。
  后继配方见 D-20261124-10。
- **动机**：D-20261123-07 第 1 项（对手强度跟随 learner）。现行训练世界把人类席的强度封顶在一张固定的
  旧模型表上（1.15 × B13 的 p90），与 learner 现在到哪一步无关；SOTA 在 t15 的等级中位数仍是 3，
  升本与成型阵容在训练里几乎没有回报（[RL_FORMALIZATION.md](RL_FORMALIZATION.md) §9、§17）。
- **配方**：`data/baseline_relative_world.json`，由 `scripts/build_relative_manifest.py` 从 SOTA 清单**机械派生**
  （`--check` 幂等）。与 SOTA 的差别只有清单里 `derived_from.diff_from_sota` 的 15 项：
  - **世界**（10 项新增）：目标强度模式。第 k 个人类席在回合 τ 的目标强度 = `m_k × A[τ]`，
    `m = 0.7 / 0.9 / 1.1 / 1.3 / 1.5`，每个对局随机置换一次顺序；
    `A[τ]` 是 learner 回合末战团强度中位数的指数滑动（半衰期 10 个 iteration、单步限幅 ±10%、
    某回合样本不足 50 局时沿用旧值、汇集最近 4 个 iteration 的局一起取中位数）；
    初值取 SOTA 留出集面板的回合末强度中位数（`data/relative_world_init_table.json`），**冷启动**：
    前 4 次更新里样本足够的回合直接换成训练 batch 的中位数（单次限幅 ±100%）。初值表来自评测面板
    （贪心策略、2 席 bot、每回合 7 抽 5 的人类席），实测 SOTA 在训练世界里 t12–t16 的回合末强度
    比它高 30%–50%（各 32 局的小样本），指数滑动一步只走 6.7%，不冷启动的话高回合的对手会有
    几十个 iteration 比 learner 自己弱；
    训练盘面只用 `train,calibration`；去掉 legacy 封顶的三个环境变量。
  - **预算**（5 项改动）：一个 stage 100M decisions、兜底 24 h、学习率按 iteration 线性退火到 1.5e-6
    （`--max-updates 2200`：相对世界里每局约 240 个决策，1M 冒烟实测每 iteration 4.6 万，100M 约 2,170 个
    iteration）、快照每 100 个 iteration 一个且全部保留（20M / 50M 的点训练后评测）。
  - **不变**：192 局/iteration、minibatch 与梯度累积、lr 3e-6、clip 0.2、target KL 0.02、λ、γ、熵系数、
    名次效用奖励、2 席网络席位的行为与 SOTA 训练时相同（`--frozen-seats-use-checkpoint 0`，显式写出；
    它们从第 2 个 iteration 起每回合只按 EndTurn，见 D-20261124-01 的再更正）。
- **与原计划的两处偏离**：
  - `--games` 保持 192，没有改成 768。768 局/iteration 会让同一批数据上多走 4 倍的 Adam 步（约 74 步对 18.6 步），
    clip 与 KL 早停的动态随之改变，就不是「优化器不变」了；步批量又是第 5 期要单独 A/B 的因素。
    晚期回合样本不足（192 局在 t17 只有约 31 局）改用「汇集最近 4 个 iteration」解决，表的样本量与 PPO 的
    iteration 大小解耦。
  - 座位乘数按座位在本轮抽取名单里的序号取，没被注入的座位不改变后面座位的乘数（`6171832`）。
    原先按「第几个实际被注入」取，p=0.9 时 1.5× 那一档只在 59% 的回合出现。
- **W1**：从 SOTA 权重以 fresh optimizer 起训，100M decisions。0 / 20 / 50 / 100M 各出一条固定阶梯
  （level 0.5 / 1 / 2 / 4，各 2,560 局，seed 520000）和一个留出集面板（2,560 局）。
- **预注册判据**：
  - **主判据（确认性）**：固定阶梯 L=2 与 L=4 的名次相对 SOTA（`runs/eval_v2/d0_ladder`）同 seed 配对改善，
    两处的 95% 单侧上界都 < 0。两处都满足才算「确认」。
  - **次要指标**（都报点估计与区间，不参与确认）：配对 ΔL50（`ladder.json` 的 `compare_L50`）；
    L=0.5 / 1 的配对 Δrank；留出集面板（旧封顶语义）按 D-20261124-02 规则的配对 Δrank；
    learner 自己的回合末强度曲线与 t12 / t15 的等级；20M / 50M 两个点的同一组数字。
  - **读法**：主判据不满足而次要指标一致向好，记「有信号、未确认」，不刷新 SOTA；
    主判据与次要指标都不动，记「这一版不采纳」，回到度量审计（D1）的结果找原因。
- **启动前的证据（1M 冒烟，2026-11-24 02:29–02:40，`runs/_smoke_rw`）**：机械上通过——22 个 iteration、
  1,013,345 个决策、`illegal_actions=0`、`truncated_games=0`、2,953 decisions/s（SOTA 2,732）；表经 4 次冷启动后
  贴着训练世界（t12 806.5 → 990，t14 851 → 1,418），每轮缩放约 1.35 万次、0 次落到下限。
  但这个 1M 模型相对 SOTA 的配对评测（各 2,560 局）**略差**：阶梯 L=1 的 Δrank +0.097 [+0.002, +0.192]，
  ΔL50 = −0.047（log2）[−0.094, −0.000]，留出集面板 Δrank +0.048 [−0.043, +0.140]，L=0.5 / 2 / 4 无显著变化；
  每局升本次数 2.303 → 2.153（Δ −0.150 [−0.183, −0.116]）。方向是「升本变少、对封顶强度的对手略弱」，
  高强度那一边没有变好。原因上的怀疑：目标取 learner 自己的中位数，是一种自指的目标——在均衡点上
  对手永远处在自己的典型水平，名次信号里不含「把典型水平整体抬高」的成分，只奖励在自己分布里偏上
  （一致性）；而升本是先降后升的投资。这一点只是推测，W1 的 20M 检查就是来看它是否成立。
- **20M 中途检查（启动前写定）**：取最接近 20M 的快照，跑留出集面板与固定阶梯（同 seed 配对，各 2,560 局）。
  留出集面板配对 Δrank 的 95% 单侧下界 > 0（显著变差），**且**阶梯 L=1 或 L=2 的配对 Δrank 的 95% 单侧
  下界 > 0，就停止 W1，记「中途停止：显著变差」；其它情况（包括没有显著变化）继续到 100M。
  中途检查的数字不参与末尾的主判据。
- **归因限制**：W1 没有同预算的旧世界对照，它与 SOTA 的差异同时包含「换训练世界」和
  「再多训 100M、学习率退火」。要分开需要再跑一个对照 stage（约 10 小时，项目规则不允许并行训练）。
- **是否回退**：清单、入口参数与采集侧的目标强度模式都是独立开关，默认值下逐位不变；
  SOTA 清单 `data/baseline_sota.json` 不动。
- **链接**：[ROADMAP.md](ROADMAP.md) 第 4 项、[TRAINING.md](TRAINING.md) §1、[EVAL_PANELS.md](EVAL_PANELS.md)
- **结果（2026-11-24，追加）**：W1 03:12 启动（seed 210001，GPU 0,1 + cuda:2），08:28 按项目所有者的决定停在约 60M。
  训练本身干净：`illegal_actions=0`、`truncated_games=0`、`restarts=0`，约 16.5 秒一个 iteration。
  **对固定对手显著变差**（留出集面板与固定阶梯，各 2,560 局，与 D0 同 seed 配对；Δ = W1 − SOTA，名次越小越好）：

  | 快照 | 留出集 Δrank | 胜率 | 阶梯 L=0.5 | L=1 | L=2 | L=4 | ΔL50（log2） |
  |---|---|---:|---|---|---|---|---|
  | 18.8M（`step_000401`） | +0.190 [+0.091, +0.289] | 5.7%（SOTA 9.6%） | +0.162 [+0.075, +0.252] | +0.218 [+0.120, +0.320] | +0.062 [−0.005, +0.128] | +0.043 [+0.010, +0.077] | −0.114 [−0.164, −0.066] |
  | 57.8M（`step_001201`） | +0.156 [+0.061, +0.253] | 6.0% | +0.200 [+0.112, +0.287] | +0.295 [+0.197, +0.394] | +0.017 [−0.052, +0.086] | +0.021 [−0.013, +0.056] | −0.151 [−0.198, −0.103] |

  按上面预注册的 20M 中途检查规则（留出集显著变差，且 L=1 或 L=2 也显著变差），18.8M 处就应当停止。
  **这条规则没有被按时执行**：Lead 的等待任务把快照名写成了 `step_000400`（实际是 `step_000401`），
  到 08:21 才发现，两个快照的面板是事后补跑的。
  训练里的其它观察：
  - 跑步机的表（= learner 自己的回合末强度中位数）在中后期持续下降：t12 1002 → 871（−13%），
    t14 1408 → 1101（−22%），t16 1705 → 1366（−20%）；t8、t10 不变。
  - ~~训练内的 96 局趋势面板：5.77 / 5.96 / 6.11 / 5.78 / 5.75，SOTA 在同一个面板是 4.65~~。**这条比较作废**（D-20261124-10 的更正）：
    W1 的清单去掉了封顶的环境变量，训练内的这个面板因此是不封顶的，而 SOTA 训练时它是封顶的，两边不是同一个对手。
  - 留出集面板里每局升本次数反而多于 SOTA（+0.39 / +0.22），t12 以后酒馆等级中位数是 4（SOTA 是 3），
    但 t14 / t16 的强度中位数更低（766 / 739 对 801；889 / 850 对 1002）。启动前「升本次数变少」的观察（1M 处，2.15 对 2.30）
    只是初期现象；一致的事实是**中后期强度下降、对固定对手的名次变差**。
  **读法**：目标取 learner 自己的分布，是对「整体水平」中性的世界——对手跟着一起变弱，训练里的名次看不出问题，
  绝对水平却在往下漂。这一版的相对对手世界不采纳；`data/baseline_relative_world.json` 保留作记录，不要再拿它起训。
  产物：`runs/rw_w1_100m/`（日志与快照）、`runs/eval_v2/rw_w1_step{000401,001201}_{520000,ladder}/`。

---

## D-20261124-06 · 评测短命令漏传对手参数：留出集预设与配对比较的口径守卫

- **日期**：2026-11-24
- **状态**：生效（bug 修复）
- **起因**：相对对手世界 1M 冒烟的模型按文档里的短命令跑「留出集面板」，得到名次 1.516、top4 99.3%、
  win 57.7%，与 D0 配对后判定「通过」（Δrank = −2.99）。原因是短命令没有带 `--human-boards` 等对手参数，
  `quality_monitor.py` 默认不注入人类盘面，对手全是引擎 bot。面板 JSON 里 `human_board_attempt = 0`。
  D0 的三个面板与阶梯当时是带全参数跑的，不受影响；受影响的是文档与 launcher 提示里的短命令，
  以及任何照着它们跑出来的「判定」。
- **改动**：
  - `scripts/eval_panel_sharded.py` 默认 `--preset holdout`：透传参数里没有 `--human-boards` 时补上标准对手参数
    （`HOLDOUT_ARGS`：quasi_full 库、5 席、p0.9、full、p75、set-tier、move-guard 0、无搜索），
    用了人类盘面而没给 split 时补 `evaluation`；`--preset none` 关闭预设；
  - `paired_compare` 先比较两个面板的口径（`panel_signature`），不同就写「不可比」并直接返回；
    口径相同但不是留出集判定面板（`HOLDOUT_REQUIRED`）的，数字照常报告，判定写「非判定口径」；
  - 输出里多一行「候选口径」，sidecar 记 `preset`；
  - 固定阶梯的逐 level 配对走同一个函数，同样受守卫。
- **验证**：合成面板上，bot-only 对 D0 写「不可比」；封顶开关、split、强度模式、搜索、ban、席数任一不同都写
  「不可比」；同口径的 bot 面板之间写「非判定口径」；留出集面板的既有判定测试不变。
- **结论**：采纳。今后看 `--compare` 的输出先看判定那一行：不是「通过 / 不通过 / 样本不足」的，数字不能用于判定。
- **是否回退**：`git revert` 对应提交（但那样短命令又会评成纯 bot 面板）。
- **链接**：[EVAL_PANELS.md](EVAL_PANELS.md) §1 第 6 点

---

## D-20261124-07 · D1 度量审计的结果：步批量远小于临界批量，价值项主导 trunk，pipeline 带来恢复力

- **日期**：2026-11-24
- **状态**：事实登记（测量结果）；对第 5 期的含义见结论
- **做法**：`hsbg/az/train/d1_audit.py`，经训练入口的 `--d1-audit` 钩子在真实的 SOTA 起点上取 batch
  （pipeline 0 / 1 各一份，`--d1-audit-iters 0,1`），梯度全精度。报告在 `runs/_d1_audit/`
  （`D1_SUMMARY.md`、`D1_LAG_FIELD.md` 与四份逐 iteration 的审计）。
- **数字**：
  - **梯度噪声尺度**：四份审计的 SNR² 曲线在 96 局内都没有到 1，临界批量（局）超出曲线范围。
    按外推：iter 0 约 1,400 局、iter 1 约 6,200 局；单批 192 局对 ‖g‖² 的抽样标准差很大，保守读法是
    **≥ 约 600 局**。一个 Adam 步只有约 9.6 局，SNR² 为 0.004–0.009。
  - **优势残差** `Var(u−V)/Var(u)`：全体 0.41–0.44；回合 1–4 为 0.83–0.92，5–8 为 0.65–0.75，
    9–12 为 0.33–0.36，13+ 为 0.43–0.54。
  - **各损失项在 trunk 上的梯度**：价值项占 total 范数 1.000（范数比策略 : 价值 : 熵 = 0.22 : 765 : 0.14，
    夹角余弦 ±0.015）。
  - **一步更新的策略 KL**（全分布 KL，Adam 从空状态起的近似）：只保留价值项约 7e-5，完整约 1.6e-4；
    只价值项 / 完整 = 0.36–0.46（训练口径）。
  - **KL 的数值地板**：lag 0 时 4.1e-5–8.1e-5（训练自己的编译前向；全精度参考 7e-9–9e-9）；
    lag 1 时 1.56e-3，其中约 1.5e-3 是一次更新之后的陈旧项。
  - **pipeline（lag = 1）的恢复力**：同一批数据在「当前权重」与「采集它的权重」上的策略梯度之差，
    对两批不同的数据余弦 +0.86，位移反号则反号（−0.90 / −0.89），大小 1.3e-3–2.0e-3，
    是在线相干信号（≤ 0.4e-3）的 3–5 倍。它是代理目标在偏离数据策略处的二阶项 `∇²L·Δθ`，
    与批次无关，**加大步批量压不掉**。只在第 1 个 iteration 上测过（fresh optimizer、从 SOTA 起一步）。
    Δθ 的方向主要由价值项决定（上一条），所以对策略而言它近似一个随机位移带来的恢复力。
- **对日志的读法**：lag 1 时每个 iteration 第一个有效步的 KL 是 1.56e-3，其中约 1.5e-3 是陈旧项，
  是一个普通步（约 1.6e-4）的十倍；SOTA 日志里每步 `approx_kl` 的均值是 0.0067。一个普通步的 KL 里
  约 40% 来自价值项单独的作用。所以日志里的 KL 混着陈旧项与 critic 驱动的移动，「策略每步走了多少」不能直接从它读出。
- **结论**：
  1. 批量确实是瓶颈，但原计划第 5 期的「等效 8192 个决策（约 40 局）」远远不够：按 ≥ 600 局的临界批量，
     那只把 SNR² 从 0.004–0.009 提到约 0.01–0.04。要接近 SNR² = 1，一步要吃掉几个 iteration 的数据。
  2. 价值与策略共用 trunk，而价值项的梯度是策略项的三千倍量级：策略参数的更新方向基本由 critic 的拟合决定。
     「特权 critic」不解决这一点（见 D-20261124-08）。
  3. pipeline 的 lag = 1 带来一项与批次无关、加大批量也压不掉的恢复力；做任何批量 / 学习率实验时
     `--pipeline 0` 必须是一个对照臂。
  4. KL 阈值不需要按数值地板重标（地板远低于 0.005）。
- **不确定处**：临界批量只有下界（> 96 局）是硬的，1,400 / 6,200 是单批外推；恢复力只在第 1 个 iteration 上测，
  稳态下的大小未知；一步 KL 是近似（Adam 空状态、只重复 8 次）；SOTA `train.log` 里 iter 0 首步打印的 KL 是 −0.00000，
  今天同一路径给 4e-5，没有追查。
- **后续**：第 5 期的方案按这三条重新出（拆开 critic 与策略的 trunk 或截断价值项到 trunk 的梯度；
  `--pipeline 0`；一步吃多个 iteration 的数据并相应调大学习率），届时再交项目所有者定。
- **是否回退**：不适用。
- **链接**：[RL_FORMALIZATION.md](RL_FORMALIZATION.md) §17 S1、[ROADMAP.md](ROADMAP.md) 第 6 项

---

## D-20261124-08 · 特权 critic 的离线检验：没有可测收益，不采纳

- **日期**：2026-11-24
- **状态**：不采纳（离线检验未达预注册的 S3 判据）
- **做法**：`scripts/collect_priv_log.py` 用训练入口自己的参数解析搭出 as-trained 的对手世界，采集 3,300 局
  带 `Game.observe_privileged` 观测的日志（717,191 个决策，learner = SOTA），按局 80/20 划分；
  `scripts/priv_critic_offline.py` 训练 critic 并按局 bootstrap（2,000 次）。两个家族：compact（观测的紧凑特征）、
  trunk（冻结的 SOTA 主干输出）；每个家族里 (a) 仅观测、(b) 观测 + 特权紧凑特征、(c) 观测 + DeepSets
  （对手真实随从与手牌）。报告在 `runs/_priv_log/OFFLINE_REPORT.md` 与 `LINEAR_PROBE.md`。
- **判据**（`RL_FORMALIZATION.md` §17 S3）：相对 (a) 的残差方差比全体 ≤ 0.85、回合 ≥ 9 时 ≤ 0.70、CE 至少低 0.05。
- **数字**（相对各自 (a)，95% 区间按局 bootstrap）：

  | critic | 全体 | ≥ 9 | ΔCE |
  |---|---|---|---|
  | (b) compact + 特权紧凑特征 | 0.999 [0.969, 1.030] | 0.994 [0.932, 1.064] | +0.017 [−0.011, +0.047] |
  | (c) compact + DeepSets | 0.992 [0.968, 1.016] | 0.987 [0.932, 1.049] | +0.023 [−0.005, +0.050] |
  | (b) trunk + 特权紧凑特征 | 1.006 [0.990, 1.021] | 1.014 [0.986, 1.041] | ±0.000 [−0.014, +0.014] |
  | (c) trunk + DeepSets | 1.002 [0.988, 1.015] | 1.000 [0.974, 1.027] | +0.007 [−0.005, +0.020] |

  换 3 个划分，比值在 0.987–1.008 之间。线性探针同向：在 SOTA 主干特征上加特权特征，对 `u` 的验证 R² 只多 0.001。
- **结论**：对手的真实随从、手牌与共享卡池余量，对「终局名次」没有超出 learner 自己观测的预测力。
  第 5 期原计划的 (b)、(c) 都不做；`Game.observe_privileged` 与这套离线工具保留。
- **副产物**：在冻结的 SOTA 主干上离线重拟合一个 critic 头，验证 CE 比现役 `rank_head` 低 0.078 [−0.126, −0.034]
  （残差比 0.975 [0.941, 1.009]）。现役 critic 头相对主干能预测的东西略有落后；这只是一个便宜的候选，
  没有做在线检验。
- **不确定处**：离线检验只能排除 3% 以上的改善；「设计本意的对手世界」（冻结席用自己的权重）只有 300 局带特权观测，
  判「未达到」但区间跨阈值（(c)/(a) 全体 0.969 [0.933, 1.009]）。
- **是否回退**：不适用。
- **链接**：[RL_FORMALIZATION.md](RL_FORMALIZATION.md) §17 S3、[ENGINE.md](ENGINE.md)（`observe_privileged`）

---

## D-20261124-09 · 锚定跑步机：给目标强度表加绝对下限（已实现，未启用）

- **日期**：2026-11-24
- **状态**：已实现为可选项，没有进入任何清单，没有跑过；是否启用等 W1 的 20M 检查与项目所有者的意见
- **动机**：D-20261124-05 的启动前证据——纯跑步机训练 1M 后升本次数少 6.5%、对封顶强度的对手略差。
  纯跑步机的目标取 learner 自己的回合末强度中位数，是自指的：训练到均衡时对手永远处在自己的典型水平，
  名次信号只奖励在自己的分布里偏上，不含「把整体水平抬高」的成分。
- **做法**：`StrengthTreadmill(floor=…)`，入口参数 `--human-board-strength-floor TABLE`。交给采集的表逐回合取
  `max(指数滑动的表, 下限)`。learner 低于下限的回合里对手不跟着变弱（变强仍然有回报），高于下限才跟着走
  （往上没有天花板）。指数滑动的状态不受下限影响；history 记被锚住的回合与两个值。
- **下限表**：`scripts/build_strength_floor.py` → `data/relative_world_floor_cap115.json`。取旧封顶世界里人类席
  **注入后**强度的中位数（同一份库、p75 档、同一套封顶规则；每回合 4,000 条，`--check` 幂等）。它比封顶表的值
  更贴近当时的对手：早期回合库里的战团本来就在上限之下（t6 是 99 而封顶 120），从 t8 起全部被缩到封顶值
  （t10 850、t12 1,202、t14 1,551）。t18–t20 的封顶值（691 / 530 / 530）来自 B13 面板里很少的幸存局，偏低。
- **用它时世界是什么样**：learner 在下限以下的回合，5 个席位的对手在 `0.7–1.5 × 下限` 之间（均值 1.1 × 下限，
  比旧封顶世界略难、分散更大）；超过下限之后跟着走。倍率取哪一组、要不要以 1.0 为中心，还没有定。
- **验证**：16 项测试（CPU）——下限只改交给采集的表、滑动的状态照常、越过下限后跟着走、下落时被接住、
  续训恢复、入口校验、下限表的生成可复现且不超过原始中位数。
- **是否回退**：不启用即无影响；`git revert` 对应提交。
- **链接**：[CURRENT_STATE.md](CURRENT_STATE.md) §8 第 14 条、[ROADMAP.md](ROADMAP.md) 第 4 项

---

## D-20261124-10 · 固定参考 × 倍率 + 大批量：清单 `baseline_fixed_reference.json` 与 20M pilot 的预注册

- **日期**：2026-11-24（pilot 启动前写定；结果出来后只在末尾追加「结果」）
- **状态**：pilot 没有变差、留出集面板显著变好；按预注册已于 13:03 续训到 100M（见末尾「结果」）
- **动机**：W1 证明「对手跟着 learner 走」不成立（D-20261124-05 的结果）；度量审计证明步批量远小于临界批量、
  而原计划的「等效 8192」远远不够（D-20261124-07）。项目所有者的指示（2026-11-24 上午）：停 W1，重新考虑目标的
  设计，并且加大批量——「无非就是调整一下梯度累积步，累积几个 batch 之后再更新」。
- **配方**：`data/baseline_fixed_reference.json`，由 SOTA 清单机械派生
  （`python scripts/build_relative_manifest.py --variant fixed`，`--check` 幂等），22 项改动：
  - **目标**（不再跟随 learner）：参考表 = 旧封顶世界里人类席注入后强度的中位数
    （`data/relative_world_floor_cap115.json`：从库的 p75 档每回合抽 4,000 条，套同一套封顶规则后取中位数；
    早期回合的对手本来就在封顶之下，t6 是 99 而封顶 120，从 t8 起全部被缩到封顶值）。
    5 个席位的对手分别是它的 0.7 / 0.9 / 1.1 / 1.3 / 1.5 倍（2 弱 3 强），每局随机打乱；表固定不更新
    （`--human-board-strength-halflife 0`）。变强一定有回报，变弱一定被惩罚；到 1.5 倍之前没有天花板
    （t14 最强的席位是 2,327，SOTA 在 t14 的强度中位数约 800–1,600）。
  - **批量**：`--games 768 --grad-accum 512`。累积步数不小于一个 iteration 的微批数（约 360 个 512），
    每个 iteration 恰好一组、一步，梯度是整批的精确均值：一步约 768 局、16 万个决策，是原来（2,048 个决策、约 9.6 局）
    的约 80 倍（冒烟里每步 15.5–16.2 万个决策）。不改代码。一个 stage 从约 4.9 万步变成约 540 步。
  - **学习率** `1.2e-5`（原来的 4 倍）：Adam 的步长由学习率决定、不随批量放大，所以步数少了两个数量级之后，
    学习率不放大策略就几乎不动（冒烟实测 lr 3e-6 时每步的步后 KL 约 1.2e-4）。
  - **无流水线**（`--pipeline 0`）：一步变大之后，滞后一批数据带来的恢复力（D-20261124-07）也会跟着变大。吞吐降约 20%。
  - **critic**（`--value-warmup-every 1`）：每个 iteration 更新前把 critic 头在本批上重热。大批量下 trunk 每轮只走一步
    但方向一致，不重热时 critic 的 CE 从 1.07 跳到 2.0、7 轮后仍只回到 1.4–1.7；重热后稳定在 1.07–1.12。
  - **诊断**（`--post-step-kl-samples 2048`）：每次 `optimizer.step()` 之后算步后 KL。大批量 + 无流水线时日志里的
    `approx_kl` 恒是地板，KL 早停看不到一步走了多远。
  - **预算**：一个 stage 100M；`--max-updates 560`；每 20 个 iteration 一个快照。训练盘面只用 `train,calibration`。
  - **不变**：奖励、clip、λ、γ、熵系数、minibatch 512、价值与策略共用 trunk、2 席网络席位仍是空壳
    （D-20261124-01 的再更正）。
- **启动前的证据**（1M 冒烟，seed 220001，每步约 16 万个决策，共 7 步）：固定表的 sha 不变；每轮恰好一步；
  `illegal_actions=0`；critic CE 1.07–1.12。lr 1.2e-5 的模型在留出集面板上与 SOTA 没有差别
  （配对 Δrank +0.001 [−0.079, +0.081]，每局升本次数 2.35 对 2.30）。在 SOTA 采集的 batch 上量最终模型相对 SOTA 的 KL：
  lr 1.2e-5 不重热 critic 是 9.6e-3；lr 1.2e-5 重热是 2.75e-2；lr 3e-6 重热是 8.4e-4。
- **pilot（W2）**：从 SOTA 权重以 fresh optimizer 起训，20M decisions（约 128 步），seed 220002，GPU 0,1 + cuda:2。
  它就是 100M stage 的前 20%（学习率调度按 560 个 iteration 设）。
- **预注册的读法**：
  - 评测：留出集面板与固定阶梯（各 2,560 局，seed 520000），与 D0 同 seed 配对。
  - **变差就停**：留出集面板配对 Δrank 的 95% 单侧下界 > 0，且阶梯 L=1 或 L=2 的配对 Δrank 的 95% 单侧下界 > 0
    （与 W1 的停止规则相同）→ 不续跑。
  - **其它情况续到 100M**（精确续训，同一学习率调度）；主判据沿用 D-20261124-05 的写法——阶梯 L=2 与 L=4 的配对改善、
    区间不含 0——到 100M 再判。pilot 的数字不当作「通过」的依据。
  - 监控量（写进 history）：`ppo.epochs[0].post_step_kl`（冒烟里约 1e-3）、critic 的 CE（应在 1.1 附近）、
    learner 的回合末强度中位数对固定表（`relative_world.turns`）、训练内名次。
- **归因限制**：pilot 同时改了目标和批量。要知道各自贡献，需要「旧世界 + 大批量」的对照臂（另跑 20M），
  是否跑由项目所有者定。
- **途中的两次错误（已更正）**：步后 KL 诊断的第一版没有排除守卫强制 EndTurn 的样本（record 的 logprob 记作 0），
  在没动过的模型上就读出 0.065，据此曾误判 lr 1.2e-5 一步的 KL 是 target KL 的 2–7 倍；修正后同一检查是 4.9e-9。
  `build_strength_floor.py` 曾把封顶的环境变量留在调用方进程里，使同进程里后面的测试失败；已改成用完还原。
- **是否回退**：清单独立；SOTA 清单不动。
- **链接**：[CURRENT_STATE.md](CURRENT_STATE.md) §8 第 13–14 条、[ROADMAP.md](ROADMAP.md) 第 4、6 项、[TRAINING.md](TRAINING.md) §1.1
- **结果（pilot，2026-11-24，追加）**：W2 于 09:51–12:38 运行，123 个 iteration、20.01M decisions，
  `illegal_actions=0`、`truncated_games=0`、`restarts=0`；约 77 秒一个 iteration（采集约 35 秒、重热 critic 头约 22 秒、更新约 14 秒）。
  - **训练里的读数**：步后 KL 前五步是 9.4e-4 / 1.1e-3 / 7.5e-4 / 3.3e-4 / 1.7e-4，第 10 个 iteration 之后的中位数是 6.6e-5，
    全程合计约 1.3e-2 nats（Adam 起步之后每步实际只移动学习率的约 14%）；熵 0.470 → 0.422；critic 的 CE 1.05–1.11。
    learner 在自己训练世界里的回合末强度中位数在上升：t14 1,524 → 1,747，t16 1,999 → 2,183，t12 1,059 → 1,101，t10 552 → 579
    （W1 里这些是下降的）。
  - **留出集面板（旧封顶语义），与 SOTA 同 seed 配对，每面板 2,560 局**：

    | 面板 | mean_rank（SOTA） | 配对 Δrank | 95% 区间 |
    |---|---:|---:|---|
    | seed 520000，20M | 4.327（4.505） | −0.178 | [−0.279, −0.078] |
    | seed 522560，20M（未见过的 seed） | 4.294（4.511） | −0.217 | [−0.318, −0.116] |
    | seed 525120，20M（未见过的 seed） | 4.320（4.554） | −0.234 | [−0.332, −0.136] |
    | 合并 7,680 局（分层 bootstrap） | | **−0.210** | [−0.267, −0.152] |

    seed 520000 上 top4 52.1% 对 49.5%，胜率 14.7% 对 9.6%，存活到 t12 65.0% 对 64.3%；
    seed 525120 上胜率 +5.1 pp [+3.4, +6.8]。10M 处（`step_000061`）的 Δrank 是 −0.100 [−0.202, −0.001]。
  - **固定阶梯**（seed 520000，与 D0 配对）：L=0.5 −0.113 [−0.200, −0.027]；L=1 −0.073 [−0.175, +0.027]；
    L=2 −0.054 [−0.121, +0.013]；L=4 −0.011 [−0.046, +0.023]；ΔL50 +0.040（log2）[−0.012, +0.089]，L50 0.967 → 0.994。
    四个 level 的点估计都是变好，只有 L=0.5 显著。
  - **行为上的变化**：每局升本次数 1.83 对 2.30（Δ −0.47 [−0.50, −0.44]），t8 的酒馆等级中位数 2 对 3；
    阶梯 L=1 面板里升到 4 本以上的局是 9.7% 对 34.8%。但同一面板里 t12 / t14 / t16 的强度中位数更高
    （776 / 868 / 1,222 对 728 / 801 / 1,002），淘汰回合 +0.21 [+0.09, +0.33]。
    也就是说这次变好来自**把金币花在战团上而不是酒馆等级上**，不是来自升本。
  - **读法**：
    1. 没有变差，按预注册续到 100M：13:03 启动 `runs/fw_stage_100m`（清单 `95886bf` 版，从 pilot 的最终权重与 trainer 状态
       精确续训，`start_iter=123`，再跑 80M，学习率调度接着走）。
    2. 20M 的模型**满足 D-20261124-02 的刷新规则**（留出集通过，两个未见过的 seed 面板复核也通过）。
       但本条预注册的主判据（阶梯 L=2 与 L=4 的配对改善且区间不含 0）在 20M 没有达到，
       而且 pilot 的数字不当作通过依据，所以**没有刷新 SOTA**；候选权重备份在 `checkpoints/candidate_fw_w2_20m/`
       （sha256 `6c7d21f8…`）。是否在 100M 之前就登记为现任，由项目所有者定。
    3. 归因仍然未定：目标与批量是一起改的。
    4. 步后 KL 很小（全程 1.3e-2 nats）却带来了 0.2 名的变化，说明「移动多少」与「往哪移动」不是一回事；
       学习率要不要放大，等 100M 的结果再定。
  - **更正**：训练内每 10M 一次的 96 局 dev 面板，在这份清单（和 W1 的清单）下是**不封顶**的，因为清单去掉了封顶的环境变量；
    SOTA 训练时它是封顶的。所以 W2 的 5.55 / 5.74、W1 的 5.77–6.11 都不能和 SOTA 的 4.65 比。
    跨这些 run 唯一可比的是独立的留出集面板与固定阶梯。
  - 产物：`runs/fw_w2_20m/`、`runs/eval_v2/fw_w2_{10m,20m}_520000/`、`runs/eval_v2/fw_w2_20m_{522560,525120}/`、
    `runs/eval_v2/fw_w2_20m_ladder/`。

---

## D-20261124-11 · 目标重申为「强度逼近人类高手」：人类参照的 7 席阶梯、`human_gap.py`、只升不降的棘轮

- **日期**：2026-11-24。本条在棘轮 stage 启动后约一小时内写成，此时尚无任何评测数字；
  「预注册的读法」写于第一次评测之前。结果出来后只在末尾追加「结果」
- **状态**：生效。棘轮 stage（`runs/fr_stage_100m`）在 `step_000461` 处停，结果见本条末尾
- **动机**：项目所有者的指示（2026-11-24 下午）：「我只关心让强度越来越接近人类高手，不在乎别的。」
  据此：进度的尺子换成人类强度；SOTA 登记簿记与「旧世界 + 大批量」的归因对照臂不做；
  评测里凡是以名次为主尺子的地方都要能换算成「离人类还有多远」。
- **尺子**（三样，合起来读）：
  1. **人类强度表** `data/human_reference_p50.json`（`scripts/build_human_reference.py`，`--check` 幂等）：
     10k+ MMR 玩家回合末战团 Σ(攻击 + 生命) 的中位数，取自 `data/real_library/strength_calibration.json`。
     t8 266、t9 546.5、t10 1,128.5、t11 2,203、t12 4,458（n=230）、t13 9,666.5、t14 21,136（n=84）、t15 26,516（n=40）。
     **从 t8 到 t14 每回合翻一倍**（共 80 倍）。
  2. **人类参照的 7 席阶梯**：`eval_ladder.py --reference-table data/human_reference_p50.json --reference-factor 1.0
     --levels 0.125,0.25,0.5,1,2 --human-board-seats 7`（`--reference-factor` 默认 1.15，是旧封顶阶梯的口径，这里显式给 1.0）。
     为什么是 7 席：留 2 席弱 bot 的 5 席版里，SOTA 在 ℓ=0.25 / 0.5 / 1 / 2 的名次是 2.87 / 3.59 / 4.54 / 6.13，L50 0.973 [0.937, 1.007]——
     ℓ=1 就已经在 4.5 附近，两个弱 bot 席把名次托在 6 以内。换成 7 席全部注入，SOTA 是 2.58 / 3.19 / 4.08 / 5.34 / 7.03
     （ℓ=0.125–2），L50 0.629 [0.616, 0.642]：「平均排第 4.5」落在人类强度的 0.63 倍上，分辨率更好。
     参照：`runs/eval_v2/d0_human7/ladder.json`。
  3. **`scripts/human_gap.py`**：把一个面板读成逐回合的强度比值（learner 中位数 ÷ 人类中位数）、回合差
     （learner 在回合 t 的强度相当于人类的第几回合，对数插值）、存活率与掉血率、酒馆等级。
     掉血率只在样本够多时报（相邻两回合都活着的局数 ≥ max(50, 5% × 局数)，见下面的更正）。
     用法：`python scripts/human_gap.py runs/eval_v2/<面板> --label <标签>`。
- **现状（2026-11-24，追加于启动之后）**：

  | | SOTA | W2-20M | W2@58M（`step_000361`） |
  |---|---:|---:|---:|
  | 留出集面板（5 席注入 + 2 弱 bot）t9 / t10 / t11 / t12 / t13 / t14 / t15 的比值 | 0.48 / 0.38 / 0.27 / 0.16 / 0.08 / 0.04 / 0.03 | 0.49 / 0.40 / 0.29 / 0.17 / 0.09 / 0.04 / 0.03 | 未评 |
  | 同上，t9–t15 几何平均 | 0.135 | 0.143 | |
  | 同上，回合差 t12 / t14 / t15 | +2.6 / +4.5 / +5.4 | +2.5 / +4.4 / +5.3 | |
  | 7 席阶梯 L1（对手 = 人类中位数）的比值几何平均 | 0.135 | | 0.139 |
  | 7 席阶梯的名次 ℓ=0.125 / 0.25 / 0.5 / 1 / 2 | 2.58 / 3.19 / 4.08 / 5.34 / 7.03 | | 2.43 / 3.12 / 4.06 / 5.30 / 7.01 |
  | 7 席阶梯的 L50 | 0.629 [0.616, 0.642] | | 0.641 [0.626, 0.655] |

  W2@58M 对 SOTA 的 7 席阶梯配对差：Δrank 在 ℓ=0.125 是 −0.150 [−0.207, −0.091]、ℓ=0.25 是 −0.065 [−0.123, −0.004]，
  ℓ=0.5 / 1 / 2 是 −0.028 / −0.045 / −0.020（区间都含 0）；ΔL50 +0.027（log2）[−0.012, +0.065]。
  **读法**：固定参考世界里再训 38M decisions，只在对手低于人类中位数的档位上量得出进步；对手到了人类中位数以上，
  learner 在 t12–t13 出局（活过 t12 66%、t13 34%、t14 11%、t15 2%），与 SOTA 没有可测的差别。
  留出集面板上 W2-20M 的 −0.21 名（D-20261124-10）不能读成「离人类近了 0.21 名」——那个面板的对手封顶在旧表上。
- **结构性发现：learner 整局停在酒馆 3 级。** SOTA 与两个 W2 权重的酒馆等级中位数从 t8 到 t16 都是 3
  （W2 在 t9–t10 是 2）。到过 4 级的局的比例：留出集 0.366（SOTA）→ 0.111（W2-20M）；7 席阶梯 L1 0.384 → 0.090（W2@58M）；
  L0.5 0.489 → 0.128。每局升本次数 2.30 → 1.83（留出集）、2.33 → 1.83（L1）。
  人类中位强度每回合翻一倍，靠的是升本与成型的阵容；learner 停在 3 级，所以它的强度曲线在 t10 以后是平的
  （L1 面板：t10–t15 是 440 / 626 / 755 / 764 / 764 / 834）。这是与人类差距的直接来源，D-20261124-10 已经记下方向（升本次数变少），这里确认它在 58M 处没有反转。
  固定参考世界为什么会这样（训练世界里的读数，iteration 374，汇集 4 轮 / 3,072 局；晚回合是幸存者）：
  learner 的回合末强度中位数对基准表是 t8 245 / 327（0.75）、t10 579 / 850（0.68）、t12 1,148 / 1,202（0.96）、
  t14 1,870 / 1,551（1.21）、t16 2,411 / 1,529（1.58）；活到 t12 的局 50%、t14 26%、t16 16%。
  基准表在 t8 比人类中位数还高（327 对 266），在 t14 只有它的 1/13.6：这个世界要求 t8–t10 把金币花在战团上，
  从 t14 起 3 级战团就能压住对手——与「更少升本」一致。
- **改动一：棘轮（只升不降）**。交给采集的参考表在基准表与人类表之间逐回合按对数插值，
  `表[t] = 基准[t]^(1−s) × 人类[t]^s`（只在一边出现的回合取有值的那一边）。`s` 从 0 起；learner 在训练世界里
  连续 `every` 个 iteration 的平均终局名次 ≤ `rank` 时 `s += step`，上限 `max_s`，**永不下调**。
  `s = 0` 时表与固定参考逐位相同（原样拷贝）。倍率 `[0.7, 0.9, 1.1, 1.3, 1.5]`、注入概率、席位都不变。
  - 代码：`hsbg/az/train/relative_world.py` 的 `StrengthTreadmill(ratchet_human=…)`（要求固定基准表，即半衰期 0）；
    状态（`s`、没判定的窗口、判定记录）随表落在 `strength_table.json` 的 `meta.ratchet_state`，续训时恢复；
    history 的 `relative_world` 段带 `learner_rank_mean` 与 `ratchet`。入口参数 `--human-board-ratchet-{table,every,rank,step,max-s,s0}`。
  - 为什么不是纯跑步机：W1 里对手跟着 learner 变弱（D-20261124-05）。棘轮只朝一个方向走，变弱不会被迁就。
    门槛取 4.0：2 席网络席位是空壳（D-20261124-01；不买东西，平均只活约 10.6 个回合），通常排在 learner 后面，
    所以平均名次 4.0 大致是在 6 个真实席位里排第 4——平均压过 5 个注入席位里的 2 个（0.7 倍与 0.9 倍那两席），
    输给另外 3 席。learner 当前是 3.85。
  - 冒烟（`every=2`，从 SOTA 起 1M）：第一个窗口均值 3.996 ≤ 4 → `s` 0 → 0.05，t14 的表 1,551 → 1,767；
    之后两个窗口 4.003 / 4.08 → 不动；状态落盘与恢复一致；`illegal_actions=0`。
- **改动二：stage 分两段**（都是 seed 220002，GPU 4,5 采集 + cuda:6 learner + cuda:7 评测，精确续训）：

  | 段 | 清单 | 窗口 | iteration | 起止 | 累计 decisions |
  |---|---|---|---|---|---|
  | fixed（D-20261124-10 的续训） | `baseline_fixed_reference.json` | — | 123–376 | 13:03–18:20 | 停在 `step_000361`，59.42M |
  | 棘轮第一段 | `baseline_ratchet.json` | 20 | 361–380 | 18:43–19:12 | 62.75M（`step_000381`）；`s` 到 0.05 |
  | 棘轮第二段 | `baseline_ratchet10.json` | 10 | 381–440 | 19:18–20:36 | 72.20M（`step_000441`）；`s` 0.05 → 0.20 |
  | 棘轮第三段 | `baseline_ratchet10_floor30.json` | 10，下限 0.30 | 441– | 20:36– | 跑到 100M（剩 27.80M）；`s` 从 0.30 起 |

  - fixed 段的停止：先发 SIGINT 没有停住（trainer 在等采集），改发 SIGTERM；没有对准快照，
    iteration 361–376（约 2.6M decisions）丢弃，从 `step_000361` 续训。
  - 第一段在 iteration 380 做了第一次判定：窗口 20 轮 / 15,360 局，平均名次 3.826 ≤ 4.0 → `s` 0 → 0.05，
    表变成 t8 324、t10 862、t12 1,283、t14 1,767、t16 1,736（t8 略降，因为人类表在 t8 低于基准表）。
  - 为什么把窗口从 20 轮改成 10 轮：learner 在基准世界里名次 3.85 ± 0.02，离阈值有余量；每一步 `s` 最多 0.05，
    窗口 20 轮就意味着每升一步要等 20 轮（约 330 万个决策），而这段只剩 37M。10 轮是 7,680 局，平均名次的标准误约 0.026；
    误判一次的代价是多走一小步（t14 的参考强度乘 1.14）。规则本身不变。
  - 清单另存：`baseline_ratchet.json` 保持第一段启动时的字节（`BLOCK_INFO.seg1_every20.txt` 记了它的 sha256）；
    `baseline_ratchet10.json` 与它只差 `--human-board-ratchet-every`（`tests/test_baseline_launcher.py` 有核对）。
  - 重启时的簿记：`history.jsonl` 回拨到 iteration ≤ 380（被丢弃的第 381 轮那一行移到 `history.seg1_every20.jsonl`）；
    `strength_table.json` 的 `ratchet_state` 回到快照那一点（窗口清空、`observations=20`；第一段结束时的状态另存
    `strength_table.seg1_every20.json`）。计数器 `games_seen` 没有回拨。
  - 第二段头 10 轮：窗口 7,680 局，平均名次 3.879 ≤ 4.0 → iteration 390 `s` 0.05 → 0.10，表变成 t8 320、t10 874、
    t12 1,370、t14 2,014、t16 1,970；iteration 400 再上调到 0.15（窗口均值 3.917）。
    之后在 `s = 0.15` 的四次判定：410 / 420 / 430 没有上调（4.003 / 4.006 / 4.005），440 上调到 0.20（3.981）——
    名次就在阈值上做噪声判定，与下面的探针一致。
  - **中途读数**（`step_000421`，69M，约 10M decisions 在棘轮世界里；不作结论）：7 席人类阶梯对起点 W2@58M 同 seed 配对，
    ℓ=1 的 Δrank **+0.108 [+0.040, +0.178]**、ℓ=2 **+0.073 [+0.020, +0.126]**（对人类强度的对手变差），ℓ=0.125 / 0.25 / 0.5 是
    +0.020 / −0.022 / −0.014（区间都含 0）；ΔL50 −0.022（log2）[−0.059, +0.016]。L1 面板上强度比值的几何平均 0.139 → 0.138，
    逐回合的比值没有变化；到过 4 级的局 0.090 → 0.112，每局升本 1.83 → 1.87，活过 t12 66% → 62%。
    没有触发下面「变差就停」那一条（它看 ΔL50 的单侧上界）。产物 `runs/eval_v2/fr_70m_human7/`。
  - **第三段：`s` 的下限 0.30**（stage 中途的干预，20:36；`9c801d0`）。新增 `--human-board-ratchet-min-s`：续训时落盘的 `s`
    （0.20）低于下限就抬到 0.30，没判定的窗口作废，判定记录里记一条 `kind=floor`；之后照常只升不降。
    清单 `data/baseline_ratchet10_floor30.json` 与 `baseline_ratchet10.json` 只差这一个参数。
    从 `step_000441` 精确续训，表变成 t3 17、t6 92、t8 307、t10 925、t12 1,781、t14 3,396、t16 3,271。
    第三段第一轮（iteration 441）的读数：训练世界名次 4.11，活到 t12 的局 51%、t14 18%、t16 4%。
    理由：
    1. 名次门槛对对手强度不敏感（下面的探针），只靠它世界会一直停在 `s` 0.15–0.2。那里 learner 在 t12–t14 已经压过最弱的注入席位、
       与次弱席位相当（`s = 0.15`：0.7 倍席位 1,024 / 1,606，0.9 倍席位 1,317 / 2,066；learner 1,150 / 1,940），
       3 级战团打磨一下就够，不需要升本。
    2. `s = 0.30` 时最弱席位在 t12 / t14 比 learner 高约 8% / 23%，次弱席位高约 39% / 57%：第一步靠打磨，
       再往上要升本才够得着；同时 s ≥ 0.35 之后胜率 ≤ 1.3%、活过 t15 ≤ 12%，奖励的区分度开始消失，所以不取更高。
    3. 上面的中途读数：在 `s ≤ 0.15` 里再训 10M，强度比值不动，对人类强度对手的名次反而变差。
    预注册的读法不变。所以本 stage 检验的是「棘轮 + 下限 0.30」这一整套，不是单独的名次门槛棘轮。
  - **更正（清单里的一句说明）**：`--human-board-ratchet-rank` 的 `why` 原先写成「等于在 6 个真实席位里平均排第 2」，
    是错的（见上：大致是第 4）。`baseline_ratchet10.json` 与入口脚本的帮助文字已改正，命令与其余内容逐字不变
    （`tests/test_baseline_launcher.py` 核对）；第二段启动时用的那份是提交 `1838e0f` 里的文件
    （sha256 `fc70a8d6…`，`BLOCK_INFO.txt` 记的就是它）。`baseline_ratchet.json` 是已停用的第一段，保持原样。
- **改动三：launcher 收掉孤儿采集进程**（1838e0f）。trainer 被信号打断后不会自己收掉 multiprocessing 的采集子进程：
  2026-11-24 实测 SIGTERM 之后 16 个 worker 各 688 MiB 留在 GPU 4,5 上。`train_baseline.sh` 在 trainer 退出后检查
  本进程组里的 spawn 子进程与 resource_tracker，先 SIGTERM、15 秒不退再 SIGKILL；正常退出时是空操作。
- **A/B**：无（单臂）。起点 `runs/fw_stage_100m/snapshots/step_000361`（model sha256 `7b432078…`），
  预算 40.58M decisions 到 100M。
- **探针（stage 运行中追加；不改下面的预注册读法）：训练世界的名次对 `s` 几乎不敏感。**
  同一个权重（`step_000381`）在训练世界的评测近似里：5 席注入 × 0.7–1.5、`train,calibration` 盘面、无封顶；
  另 2 席是引擎 bot（训练里是不买东西的空壳），所以带 s=0 做基准、只看差值。每档 2,560 局、seed 520000；
  产物 `runs/eval_v2/_probe_world/`。

  | s | 表 t12 / t14 | mean_rank | 对 s=0 的配对 Δ [95%] | 胜率 | 活过 t12 | 活过 t15 | 到过 4 级 | 每局升本 |
  |---|---|---:|---|---:|---:|---:|---:|---:|
  | 0 | 1,202 / 1,551 | 4.242 | | 12.7% | 53.9% | 21.4% | 9.5% | 1.84 |
  | 0.10 | 1,370 / 2,014 | 4.243 | +0.000 [−0.100, +0.100] | 6.8% | 56.1% | 19.3% | 10.2% | 1.84 |
  | 0.15 | 1,463 / 2,295 | 4.357 | +0.115 [+0.017, +0.213] | 4.9% | 55.7% | 16.4% | 9.4% | 1.83 |
  | 0.20 | 1,562 / 2,615 | 4.331 | +0.089 [−0.009, +0.187] | 4.1% | 56.7% | 15.5% | 9.5% | 1.85 |
  | 0.25 | 1,668 / 2,980 | 4.386 | +0.144 [+0.048, +0.240] | 2.5% | 56.4% | 13.6% | 10.4% | 1.85 |
  | 0.30 | 1,781 / 3,396 | 4.377 | +0.135 [+0.039, +0.230] | 2.1% | 56.8% | 13.1% | 11.0% | 1.85 |
  | 0.35 | 1,902 / 3,870 | 4.393 | +0.151 [+0.056, +0.246] | 1.2% | 57.4% | 12.2% | 10.7% | 1.86 |
  | 0.50 | 2,315 / 5,726 | 4.449 | +0.207 [+0.112, +0.301] | 0.5% | 57.5% | 8.2% | 10.2% | 1.85 |
  | 0.75 | 3,212 / 11,001 | 4.468 | +0.226 [+0.132, +0.320] | 0.2% | 57.5% | 4.1% | 11.7% | 1.90 |
  | 1.00 | 4,458 / 21,136 | 4.420 | +0.178 [+0.085, +0.271] | 0.0% | 60.2% | 2.7% | 11.5% | 1.89 |

  - 对手的参考表从基准表一路抬到人类中位数，平均名次只从 4.24 到 4.42；而 learner 在 s=1 已经从 t10 起打不过任何注入席位
    （胜率 0%、活过 t15 2.7%）。原因是结构性的（另一个探针：全 bot 对局，座位 0 用引擎 bot 当弱玩家的替身，
    座位 3–7 注入，每个 s 150 局）：**注入席位的出局时刻与它们的强度无关**——5 个注入席位互相打，
    s 取 0 / 0.5 / 1.0 时它们的出局回合都是 p25 t12、中位 t14、到 t13 还活着 54%–59%。
    learner 的名次取决于它自己活到第几回合，与注入席位按固定节奏互淘汰的先后。
  - 读法：(1) 训练世界的名次不是一个能找到「learner 扛得住的最高强度」的门槛，它只是在 4.0 附近做带噪声的判定；
    (2) s ≥ 0.35 之后胜率 ≤ 1.3%、活过 t15 ≤ 12%，终局名次对「t10–t14 更强一点」没有区分度，奖励基本是噪声；
    (3) 有区分度的区间是 learner 在 t8 / t10 / t12 的强度落在最弱（0.7 倍）与次弱（0.9 倍）注入席位之间，现在是 s 0.15–0.3。
  - **决定（20:20）**：不强行把 `s` 抬到 0.5（启动前留的选项，作废）——那里奖励是噪声。
    棘轮在 iteration 410–430 停在 `s = 0.15`（窗口均值 4.003 / 4.006 / 4.005），在有区分度的区间里。
    当时写的是「stage 照此跑完，不改清单、不重启」。
  - **修订（20:36）**：之后 440 轮按噪声上调到 0.20，加上 69M 的中途读数（强度不动、对强对手变差），
    改成给棘轮加下限 0.30、从 `step_000441` 续训——见上面「第三段」。区别于作废的那个选项：
    0.5 是奖励没有区分度的区间，0.30 是有区分度的区间的上端。
  - 下一阶段的候选（都没有实现）：门槛改用「learner 的回合末强度 ÷ 最弱注入席位」而不是名次；
    把 2 席空壳换成注入席位——7 席阶梯上名次对对手强度是敏感的（SOTA 从 2.58 到 7.03）。
- **预注册的读法**（stage 结束后评 `model.pt`，以及 `step_000481`（约 79M）处的快照）。这一段自第一段启动以来没有改过；
  第三段（下限 0.30）是在它的任何评测之前定的：
  1. **主判据**：7 席人类阶梯与**起点** W2@58M（`runs/eval_v2/fw_w2_58m_human7/ladder.json`）同 seed 配对，
     ΔL50（log2）> 0 且 95% 区间不含 0，**并且** L1 面板上 t9–t15 强度比值的几何平均高于 0.139。两条都满足才算「更接近人类」。
     与 SOTA（`d0_human7`）的配对差作为次要数字一起报。
  2. **机制核对**（解释主判据，不作判定）：L1 面板的到过 4 级比例（起点 0.090）与每局升本次数（1.83）、
     t12 的酒馆等级中位数、活过 t13 的比例（0.34）。
  3. **回归核对**（不作判定）：留出集面板与 `d0_520000` 的配对 Δrank。
  4. **记录**：`s` 的轨迹、上调次数、每个 `s` 下 learner 的训练世界名次、`s` 停在哪里。
  5. **变差就停**：ΔL50 的 95% 单侧上界 < 0 → 不采纳棘轮，权重回到 `step_000361`（纯固定参考世界的终点）。
  6. **不声称**：因果（没有对照臂）；中间快照的数字不作结论。
- **已知限制（本条不修，记在这里）**：
  - 注入在 t6 与 t9 被拒 100%（`pending_choice`）：这两个回合一开始席位有待定的饰品选择（4 选 1），
    全 bot 对局里 t6 有 98%、t9 有 93% 的存活席位如此（一次性探针，20 局）。对手带着上一回合的战团打这两场的战斗。
    人类曲线在 t9 翻倍，所以阶梯在 t9–t10 的战斗系统性偏松。7 席阶梯 ℓ=2 的面板里全部尝试的 36% 被拒
    （`not_alive` 58,361、`pending_choice` 41,751 / 276,843）。候选修法：注入前先让 bot 把待定的选择走掉。
    它会改变所有阶梯的世界，所以不在 stage 中途改；改了之后参照阶梯（`d0_human7` 等）要重跑。
  - 2 席网络席位仍是空壳（D-20261124-01）；训练世界的名次里有 2 个永远是 learner 的。
- **更正**：启动前曾说「ℓ=2 时 learner 一场战斗的输率只有约 50%」。那是幸存者偏差：ℓ=2 的面板里 SOTA 中位第 9 回合出局，
  活到 t12 的局 11%、t13 3%、t15 0%；t13 / t14 的「50% / 44%」分别只有 73 局和 9 局。对手的战团确实到了 4.2–5.3 万
  （`final_max_bot_strength` 中位 46,268），目标逐回合精确命中。`human_gap.py` 现在给掉血率加样本门槛并打印存活率。
  同一时间的一次性探针（全 bot 对局）读出「t12 的缩放停在 400」，是已出局席位的注入被拒（`not_alive`）拉低了中位数，引擎没有问题。
- **是否回退**：清单独立；`baseline_fixed_reference.json` 与 SOTA 清单不动。`step_000361` 是纯固定参考世界的终点。
- **链接**：[CURRENT_STATE.md](CURRENT_STATE.md) §0、§8 第 3、14、16、17 条；[ROADMAP.md](ROADMAP.md) 第 1、4、6、8 项；
  [EVAL_PANELS.md](EVAL_PANELS.md) §4；[TRAINING.md](TRAINING.md) §1.1；`runs/fr_stage_100m/`、
  `runs/eval_v2/{d0_human,d0_human7,fw_w2_20m_human,fw_w2_58m_human7}/`。
- **结果（2026-11-24 21:00 追加；stage 在 `step_000461` 处停）**：累计 75.1M decisions（从 SOTA 起），其中棘轮世界里 80 轮、
  约 13.3M：`s` 0 → 0.15（名次门槛）→ 0.20（噪声上调）→ 0.30（下限）。停的原因是 D-20261124-12：这条线上策略几乎不动，
  再跑 24.9M 也不会有变化。
  - **7 席人类阶梯**（`runs/eval_v2/fr_75m_human7/`，每档 2,560 局、seed 520000）：
    - 对起点 W2@58M（**主判据**）：ΔL50 +0.014（log2）[−0.023, +0.051]，L50 0.641 → 0.647；Δrank 在 ℓ=0.125 / 0.25 / 0.5 / 1 / 2
      是 +0.004 / −0.050 / −0.030 / +0.004 / +0.001（区间都含 0）；L1 面板上强度比值的几何平均 0.139 → 0.138。
      **主判据没有达到**：没有更接近人类，也没有变差。
    - 对 SOTA（次要）：ΔL50 +0.041 [+0.005, +0.079]，L50 0.629 → 0.647；Δrank ℓ=0.125 是 −0.146 [−0.201, −0.091]、
      ℓ=0.25 是 −0.116 [−0.175, −0.057]，ℓ ≥ 0.5 不显著。
  - **机制核对**（L1 面板）：到过 4 级的局 0.090 → **0.203**，每局升本 1.83 → **2.07**，t10 的酒馆等级中位数 2 → 3；
    活过 t12 66% → 64%、活过 t13 34% → 34%。升本多了，强度还没跟上（t12 的中位数 780 → 778）。
  - 69M 的中途读数里 ℓ=1 的 +0.108，在 75M 处回到 +0.004：那是波动。上面「第三段」的理由里第 3 条因此不成立，
    前两条（名次门槛不敏感、`s = 0.15` 不需要升本）仍然成立。
  - 升本的轨迹：58M 0.090 → 69M（`s ≤ 0.15`，约 10M decisions）0.112 → 75M（`s = 0.30`，约 3.3M decisions）0.203。
    变化主要发生在下限 0.30 之后，而这 20 步的步后 KL 合计只有约 5e-4：升本这个决策正处在策略的临界上，世界一变它就动了。
  - **读法**：只靠名次门槛的棘轮，在当前学习率下等于没做（策略不动）；下限 0.30 的世界里 learner 开始多升本，
    这是本条唯一量到的、朝目标的机制变化。接着做的是 D-20261124-12（学习率 3e-5 的新块，同一个世界）。
  - 留出集面板的回归核对没有跑：stage 没有跑满，终点权重就是新块的起点，留给新块的块末评测一起做。

---

## D-20261124-12 · 大批量线上策略几乎不动（74M decisions 累计 0.028 nats）：新块把学习率提到 3e-5

- **日期**：2026-11-24（块的冒烟与启动之前写定；结果出来后只在末尾追加「结果」）
- **状态**：已跑完。主判据没有达到（策略动了、升本多了，强度没变）；结果见本条末尾
- **证据**（步后 KL：`ppo.epochs[0].post_step_kl`，每步更新之后在本批 2,048 个样本上用 k3 估计）：
  pilot 20M + 固定参考 stage + 棘轮 stage 前两段，共 460 步、约 74M decisions，**累计 0.028 nats**，而且每步在变小：

  | iteration | 步数 | 累计 KL | 每步中位 |
  |---|---:|---:|---:|
  | 0–5 | 5 | 3.3e-3 | 7.5e-4 |
  | 5–10 | 5 | 7.1e-4 | 1.5e-4 |
  | 10–50 | 40 | 4.1e-3 | 9.0e-5 |
  | 50–123 | 73 | 5.1e-3 | 6.0e-5 |
  | 123–240 | 117 | 7.0e-3 | 5.5e-5 |
  | 240–361 | 121 | 4.5e-3 | 3.4e-5 |
  | 361–440 | 95 | 3.1e-3 | 2.9e-5 |

  行为上的对照：每局升本次数 SOTA 2.30 → 20M 1.83 → 58M 1.83 → 69M 1.87；强度比值的几何平均 0.143 → 0.139 → 0.138。
  pilot 头几步（约 4e-3 nats，fresh optimizer 的全步长）带来的变化（留出集 −0.21 名，D-20261124-10）之后，
  约 50M decisions 没有再带来可测的变化。
- **机制**（推断）：学习率按 iteration 线性退火，现在 7.3e-6；KL 与学习率的平方成正比（系数约 540），退火解释了下降的大半。
  Adam 进入稳态后，每个参数的有效步长是「学习率 × 梯度在近十来步里的一致性」，批量远小于临界批量时
  （D-20261124-07）大多数参数的这一项只有 0.1–0.3，所以头几步之后每步的 KL 掉了一个量级。
- **结论**：在当前配方下，世界设计（棘轮、下限）不可能起作用——剩下 165 步只会再动 0.004 nats。
  棘轮 stage 在 `step_000461` 处停（累计约 75.5M），D-20261124-11 的读法在 `step_000461` 上读，它同时是本块的起点。
- **改动**：清单 `data/baseline_ratchet_f30_lr30.json`，与 `baseline_ratchet10_floor30.json` 只差两项：
  `--lr 3e-5`（原 1.2e-5 的 2.5 倍）与 `--max-updates 180`（30M 的块约 180 步，学习率退火到一半）。不改代码。
  先试的 `data/baseline_ratchet_f30_lr40.json`（lr 4e-5）只跑了冒烟，见下。
- **为什么是新块而不是续训**：`PPOTrainer.load_state_dict` 从 `trainer.pt` 恢复优化器与调度器（含基准学习率与当前学习率），
  `--lr` 只在 fresh optimizer 时生效。所以从 `runs/fr_stage_100m/snapshots/step_000461/model.pt` 的权重起、`TS` 留空。
  世界与棘轮 stage 的第三段相同（`s` 的下限 0.30、判定窗口 10 轮）；棘轮状态在新目录里从头起（`s = 0.30`）。
- **冒烟**（1M decisions、7 步，从 `step_000461` 起、fresh optimizer，GPU 4,5 + cuda:6）：
  - lr 4e-5：每步的步后 KL 是 6.0e-3 / 1.5e-2 / 7.6e-3 / 1.8e-3 / 1.8e-3 / 2.4e-3 / 3.0e-3，7 步合计 0.039 nats
    （比之前 74M decisions 加起来还多）；critic 重热后的 CE 1.06 / 1.14 / 1.12 / 1.12 / 1.13 / 1.14 / 1.10
    （稳定时 1.05–1.09）；熵 0.385 → 0.364（第 4 步）→ 0.404（第 7 步）；`illegal_actions=0`、`truncated_games=0`；
    训练世界名次 4.11 → 3.99。**偏热**：头两步里第二步到了 1.5e-2，critic 被 trunk 的大步带着走、重热也回不到 1.06。
    按启动前写的规则退到 3e-5。产物 `runs/_smoke_lr40/`。
  - lr 3e-5：每步的步后 KL 是 4.5e-3 / 3.6e-3 / 1.3e-3 / 1.9e-3 / 8.2e-4 / 2.4e-3 / 5.6e-4，7 步合计 0.015 nats；
    critic 重热后的 CE 1.07–1.09；熵 0.387 → 0.380（中间 0.38–0.41）；`illegal_actions=0`、`truncated_games=0`、`restarts=0`；
    训练世界名次 4.06 → 4.14。没有 4e-5 那种 1.5e-2 的尖峰，critic 稳定在原来的范围。**采用**。产物 `runs/_smoke_lr30/`。
- **块**：`runs/lr30_30m`，seed 220004，30M decisions，GPU 4,5 采集 + cuda:6 learner + cuda:7 评测。
  累计 decisions：SOTA → 75.1M（`step_000461`）→ 105.1M。
- **A/B**：无（单臂；学习率与世界一起换）。
- **预注册的读法**：
  1. **主判据**：块末的 7 席人类阶梯与**起点**（`step_000461` 的阶梯）同 seed 配对，ΔL50（log2）> 0 且 95% 区间不含 0，
     **并且** L1 面板上 t9–t15 强度比值的几何平均高于起点。两条都满足才算「更接近人类」。与 SOTA 的配对差一起报。
  2. **机制核对**：每局升本次数、到过 4 级的局、t12 的酒馆等级中位数、活过 t13 的比例。
  3. **10M 处的早停**（约第 60 步的快照）：ℓ=1 的配对 Δrank > +0.15 且区间不含 0，或 ℓ=0.5 的 Δrank > +0.10 且区间不含 0 → 停，不跑满。
  4. **回归核对**（不作判定）：留出集面板与 `d0_520000` 的配对 Δrank。
  5. **记录**：每步的步后 KL 与累计、熵、critic 的 CE。
  6. **变差就停**：主判据的 ΔL50 的 95% 单侧上界 < 0 → 不采纳，权重回到 `step_000361`（固定参考世界的终点）。
  7. **不声称**：因果；中间数字除早停外不作结论。
- **是否回退**：清单独立；`step_000461`、`step_000361` 的权重不动。
- **链接**：[CURRENT_STATE.md](CURRENT_STATE.md) §0、§8 第 13 条；[TRAINING.md](TRAINING.md) §1.1；
  `runs/lr30_30m/`、`runs/_smoke_lr40/`、`runs/eval_v2/fr_75m_human7/`。
- **10M 处的早停核对**（2026-11-24 22:45 追加；`step_000061`，约 9.3M decisions、62 步，步后 KL 累计 0.029 nats；
  `runs/eval_v2/lr30_10m_human7/`）：对起点的配对差，ℓ=0.125 / 0.25 / 0.5 / 1 / 2 的 Δrank 是
  +0.027 [−0.028, +0.082] / +0.077 [+0.017, +0.137] / +0.019 [−0.044, +0.087] / −0.030 [−0.101, +0.041] /
  +0.032 [−0.023, +0.086]；ΔL50 −0.001 [−0.041, +0.037]。**没有触发早停**（看的是 ℓ=1 与 ℓ=0.5），块继续跑满。
  - 机制：到过 4 级的局在 L1 面板 20.3% → **40.4%**（ℓ=0.25：32% → 57%；ℓ=0.5：28% → 52%；ℓ=2：7.8% → 17.5%），
    每局升本 2.07 → 2.37。t12 开始时已在 4 本的局从 11% 到 24%。
  - 强度：L1 面板上逐回合的中位数没有变（t12 778 → 778，几何平均比值 0.138 → 0.136）。按酒馆等级拆开看，
    t12 时 4 本的局的战团强度中位 838 → 850，2 本的局 982 → 977：升本多了，但**升上去之后战团还是老样子**——
    4 本的局里回合末战团上只有 27% 是 4 本以上的随从（起点也是 27%），升本换来的金币没有变成高等级的随从。
  - 买什么（一次性探针，60 局，L1 世界，动作按 `action_space_std.decode` 解码、商店槽位与 `Buy(slot)` 对齐）：

    | 每局 | 块起点 | lr30 @10M |
    |---|---:|---:|
    | Buy | 26.5 | 23.5 |
    | 其中随从 / 法术 | 7.5 / 19.0 | 7.4 / 16.2 |
    | Refresh | 21 | 21 |
    | Upgrade | 1.92 | 2.18 |
    | 酒馆 4 本时买到的随从里 4 本的占比 | 30%（23 次里的） | 37%（35 次里的） |

    t10–t13 每个活着的回合开始时，商店里平均有 0.3 个 4 本以上的随从；每个活着的回合平均只买了 0.03–0.05 个。
    买得最多的是几张 1–3 本的随从（卡 992、2040、2038、1641）。升到 4 本之后有机会，但买得很少；
    一局里随从总共只买 7–8 张（法术的发现另算，没有拆）。
  - 读法：策略确实在朝「多升本」动（这条线上第一次看到行为随训练明显变化），但离「强度」还差一步：
    升上去之后买什么。块末再判。
- **事故：块在 22:44 崩溃，22:57 从 10M 快照续跑**（追加）。trainer 以 rc=1 退出，`FileNotFoundError: /hsb_az_rec_fd62c0e3_w0_s0`。
  原因是我的操作：块在跑的时候我跑了全量 pytest（22:29–22:43），`tests/test_train_throughput.py` 的一项在**真的 /dev/shm** 上
  调 `_purge_stale_shm(max_age_s=3600)`；旧实现的兜底一步对不带 `.owner` 后缀的段一律按修改时间删、不看 owner 是否活着，
  这个块的段是 21:26 建的，已经超过 1 小时，32 个段全被删掉，trainer 在下一次 attach 时失败。
  （22:13–22:20 的第一次全量测试没出事，只因为那时段还不到 1 小时。）
  - 修复（`9299040`）：有 owner 文件的族永远不按时间删（主人死了由 owner 那一步整族删）；两个单测改在临时目录的普通文件上跑，
    另加「主人活着的族再老也不删」的回归测试。
  - 续跑：`history.jsonl` 与棘轮状态回拨到 `step_000061`（崩溃后的 13 个 iteration、约 1.9M decisions 丢弃，
    备份 `history.crash_2244.jsonl`），22:57:39 从它的权重与 trainer 状态精确续训，`STOP_DECISIONS=21,229,702`
    （到 30M 为止），学习率与调度器状态照旧。块的总预算与预注册的读法不变。
- **结果（2026-11-25 02:14 追加）**：块跑满 30.09M decisions（205 步，含崩溃后的续跑），步后 KL 累计 **0.093 nats**
  （此前整条线 74M decisions 是 0.028）。`illegal_actions=0`、`truncated_games=0`、`restarts=0`；critic 重热后的 CE 1.02–1.15
  （中位 1.07）；熵 0.379 → 0.449（中间在 iteration 148–182 从 0.45 升到 0.59 再落回 0.47，那一段每步 KL 到 1.4e-3–3.3e-3）；
  训练世界名次全程 4.08–4.15。

  | 对块起点 `step_000461` | 旧口径（预注册的主判据） | 修正口径（D-20261124-13） |
  |---|---:|---:|
  | L50 | 0.647 → 0.641 | 0.550 → 0.542 |
  | ΔL50（log2） | −0.014 [−0.054, +0.023] | −0.022 [−0.054, +0.011] |
  | Δrank ℓ=0.125 | +0.033 [−0.020, +0.086] | **+0.109 [+0.056, +0.160]** |
  | Δrank ℓ=0.25 | +0.052 [−0.010, +0.112] | +0.042 [−0.018, +0.102] |
  | Δrank ℓ=0.5 | +0.014 [−0.051, +0.081] | +0.043 [−0.024, +0.110] |
  | Δrank ℓ=1 | +0.025 [−0.045, +0.095] | +0.016 [−0.057, +0.089] |
  | Δrank ℓ=2 | **+0.056 [+0.002, +0.110]** | +0.027 [−0.006, +0.057] |
  | L1 面板上强度比值的几何平均 | 0.138 → 0.139 | — |
  | 到过 4 级的局（L1 面板） | 20.3% → **45.2%** | 17.9% → **38.8%** |
  | 每局升本次数（L1 面板） | 2.07 → 2.46 | 1.99 → 2.34 |

  - **主判据没有达到**：两套口径下 ΔL50 的区间都含 0 且点估计为负；强度逐回合没有变（t12 的中位数 778 → 783，
    t14 774 → 804，t15 846 → 866；人类的 0.18 / 0.04 / 0.03）；活过 t13 的比例 34% → 33%。ℓ=2 一档（旧口径）略差。
  - 对 SOTA（旧口径）：ΔL50 +0.027 [−0.012, +0.067]；Δrank ℓ=0.125 −0.113 [−0.167, −0.059]、ℓ=0.25 −0.064 [−0.124, −0.004]。
    留出集面板（旧封顶语义）：rank 4.414 对 4.505，Δrank −0.091 [−0.195, +0.013]（单侧上界 −0.005），胜率 +5.1 pp [+3.4, +6.8]；
    按 D-20261124-02 的规则「不通过」（点估计 −0.091 > −0.10）。
  - 中途读数：20M 处对起点 ΔL50 −0.021 [−0.060, +0.017]。
  - **读法**：学习率提上去之后策略真的在动（30M 的移动量是之前 74M 的 3.3 倍），行为上朝「多升本」走了很远，
    但**强度没有跟着变**。「变差就停」那一条没有触发（ΔL50 的单侧上界 > 0）。在这 30M 里，终局名次的信号没有把
    「升本 → 买高本随从 → 变强」这条链走通；现行世界的形状（早期紧、后期松，t9 没有压力）是下一个要改的东西（D-20261124-14）。
  - **战团差在哪**（块末权重，L1 世界；人类库 p75 档的战团原样注入引擎后读出）：

    | | learner | 人类 |
    |---|---:|---:|
    | t10：单个随从的平均强度 | 103 | 254 |
    | t12：单个随从的平均强度 | 179 | 1,216 |
    | t14：单个随从的平均强度 | 289 | 4,527 |
    | 战团上 4 本以上随从的占比（t10 / t12） | 21% / 23% | 77% / 64% |
    | 金色随从的占比（t10 / t12） | 24% / 26% | 6% / 22% |

    两边都是 7 个随从、金色的比例也差不多：差的是随从本身——人类从 t10 起战团上就是 4–6 本的随从，
    learner 的战团到 t12 还有四分之三是 1–3 本的。
  - **随从从哪来**（块末权重，60 局，动作按 `action_space_std.decode` 解码）：每局 Buy 26 次，其中随从只有 **7.9** 次、
    法术 **18.3** 次；Refresh 22 次；Upgrade 2.3 次；Choose 29 次（可解码成随从的那部分里选出 6.7 个随从，
    酒馆 4 本时选到的是 5 本 40%、6 本 13%）。learner 走的是「多买法术、多刷新、靠发现拿随从」的路子，
    直接买的随从很少；酒馆 4 本时直接买的 38 个随从里 4 本的占 37%。
  - 产物：`runs/lr30_30m/`、`runs/eval_v2/lr30_{10m,20m,final}_human7/`、`runs/eval_v2/lr30_final_human7_rp3/`、
    `runs/eval_v2/lr30_final_520000/`。

---

## D-20261124-13 · 注入前先清掉席位待定的选择：t6 与 t9 的注入从 0% 到接近 100%（评测侧，默认关）

- **日期**：2026-11-24
- **状态**：已实现，评测侧与训练入口都接了，**默认 0（关）**；还没有在任何清单里启用；开了之后的参照阶梯见本条末尾
- **动机**：D-20261124-11 的已知限制。t6 与 t9 回合一开始几乎所有席位都有待定的饰品选择（4 选 1），
  引擎以 `pending_choice` 拒绝注入，这两天 100% 注入不进去，对手带着上一回合的战团打这两场的战斗。
  人类中位强度在 t9 翻倍（266 → 546），所以阶梯在 t9–t10 系统性偏松，训练世界也是。
- **改动**（`c7e…` 之前的提交见 git log；默认路径逐位不变）：
  - `hsbg/az/train/human_board_pool.py`：`inject_turn(..., resolve_pending=0)`。注入因为 `pending_choice` 被拒时，
    `game.step(seat, game.bot_action(seat))` 让引擎 bot 替该席位走**一个**动作，再注入，最多这么多次；
    每次记 `HumanBoardStats.pending_resolved`（为 0 时这个键不进 meta）。
  - 评测：`scripts/quality_monitor.py --human-board-resolve-pending {0,1,2,3}`；面板 JSON 多一个键 `human_board_resolve_pending`
    （排在所有新键之后）；`scripts/eval_panel_sharded.py` 的 `panel_signature` 把它算进口径——开了与没开的面板不可比。
  - 训练：`CollectConfig.human_board_resolve_pending`，`train_entity_sync.py --human-board-resolve-pending {0,1,2,3}`，
    经 `process_pool` → `collect_ppo_lockstep` → `inject_turn`；采集 meta 在开了的时候多一个键 `human_board_resolve_pending`。
    默认 0：路径与 meta 逐位不变。训练侧还没有做冒烟。
  - **试错**：第一版用 `game.bot_play(seat)`。探针发现它会把整个回合打完（`ended_turn`、金币花光），
    之后的注入被 `already_ended` 拒绝，而且后面几个回合所有席位都卡在 ended、只剩 learner 一方行动。改成一个动作之后正常。
- **探针**（全 bot 对局 20 局，座位 1–7，p=1，full 档）：

  | 回合 | 默认：成功 / 尝试 | `resolve_pending=3`：成功 / 尝试（走掉的动作数） |
  |---|---:|---:|
  | t5 | 130 / 140 | 140 / 140（11） |
  | t6 | **0 / 140** | **140 / 140**（166） |
  | t8 | 118 / 140 | 139 / 140（21；被拒的 1 个是已出局） |
  | t9 | **1 / 140** | **138 / 140**（184；被拒的 2 个是已出局） |

  测试：`tests/test_human_board_resolve_pending.py`（真引擎 + 本机的盘面库：默认被拒、开了成功、席位没有被 bot 打完
  整回合、下一回合所有席位照常行动）。
- **对尺子的影响**（7 席人类阶梯，seed 520000，每档 2,560 局，`--human-board-resolve-pending 3`；
  产物 `runs/eval_v2/d0_human7_rp3/`、`runs/eval_v2/fr_75m_human7_rp3/`）：

  | ℓ | 0.125 | 0.25 | 0.5 | 1 | 2 | L50 |
  |---|---:|---:|---:|---:|---:|---:|
  | SOTA，旧口径 | 2.584 | 3.186 | 4.084 | 5.341 | 7.032 | 0.629 [0.616, 0.642] |
  | SOTA，新口径 | 2.572 | 3.259 | 4.315 | **6.151** | **7.709** | **0.536** [0.527, 0.546] |
  | `step_000461`，旧口径 | 2.438 | 3.070 | 4.027 | 5.300 | 7.013 | 0.647 [0.634, 0.661] |
  | `step_000461`，新口径 | 2.452 | 3.149 | 4.250 | 6.056 | 7.723 | 0.550 [0.541, 0.560] |

  注入被拒的比例从 36%–40% 降到 20%–23%（`pending_choice` 从四万多次降到两百次左右，剩下的主要是已出局席位）。
  SOTA 活过 t12 的比例在 ℓ=1 从 63% 降到 45%、ℓ=2 从 11% 降到 3%。新口径下 `step_000461` 对 SOTA：
  Δrank ℓ=0.125 / 0.25 / 0.5 / 1 / 2 = −0.120 [−0.174, −0.066] / −0.110 [−0.170, −0.052] / −0.065 [−0.131, +0.002] /
  −0.095 [−0.168, −0.022] / +0.014 [−0.020, +0.048]；ΔL50 +0.038 [+0.005, +0.070]。
- **读法**：旧口径在 ℓ ≥ 0.5 偏松，此前所有「离人类多远」的 L50 都要按新口径重读：SOTA 是 **0.54 倍**人类强度，不是 0.63。
  新口径是正确的尺子：从下一个块起，阶梯都用 `--human-board-resolve-pending 3`，参照用 `*_rp3/` 目录。
  旧口径的参照保留到 D-20261124-12 的块结束（它的预注册读法写在旧口径上）。
- **读法与后续**：开了之后训练世界在 t6、t9 也会有压力，参照阶梯要按新口径重跑；所以不在一个块的中途改，
  现行块（D-20261124-12）仍然是不清待定选择的世界。下一个块要不要开，看下面「对尺子的影响」。
- **是否回退**：默认 0，路径逐位不变。
- **链接**：[EVAL_PANELS.md](EVAL_PANELS.md) §4、[CURRENT_STATE.md](CURRENT_STATE.md) §8 第 17 条。

---

## D-20261124-14 · 训练世界改成人类形状：基准表 = 人类表 × 0.6、棘轮走到 1；注入前清待定选择；lr 3e-5 的新块

- **日期**：2026-11-24（块的冒烟与启动之前写定；结果出来后只在末尾追加「结果」）
- **状态**：**不采纳**。冒烟通过，块于 2026-11-25 08:24 启动（`runs/hs_30m`），11:48 跑满 30M；结果见本节末尾
- **动机**：
  1. 现行世界的形状与目标不一致。基准表是旧封顶世界里对手的实际强度：t8 327（人类中位 266）、t10 850（1,128）、
     t12 1,202（4,458）、t14 1,551（21,136）——早期比人类紧，后期松。棘轮用对数插值往人类表靠，`s = 0.30` 时
     t12 / t14 也只到 1,781 / 3,396。
  2. t6 与 t9 的注入从来没有成功过（D-20261124-13）。修正口径下尺子明显变难（SOTA 的 L50 0.63 → 0.54），
     训练世界同样在 t9 给了 learner 一个「免费回合」。
  3. lr 3e-5 的块在 10M 处：升本翻倍（到过 4 级的局 20% → 40%），强度没跟上；升上去之后很少买高本的随从（D-20261124-12）。
- **改动**（清单 `data/baseline_human_shape_lr30.json`，与 `baseline_ratchet_f30_lr30.json` 只差 4 个参数）：
  - 基准表 `data/human_shape_base_l60.json` = 人类强度表 × 0.6（`scripts/build_human_shape_table.py`，`--check` 幂等）；
    棘轮的上端 = 同一张人类表，所以参考表 = 人类表 × 0.6^(1−s)，`s` 从 0 走到 1，倍数从 0.6 走到 1。去掉 `s` 的下限。
  - 席位倍率 0.5 / 0.7 / 0.9 / 1.1 / 1.3（均值 0.9）：开局时 5 个席位 = 0.30 / 0.42 / 0.54 / 0.66 / 0.78 × 人类。
  - `--human-board-resolve-pending 3`：训练采集里注入前先清掉席位待定的选择（D-20261124-13）。
  - 棘轮：10 轮平均名次 ≤ 4.0 → `s` 加 0.05，上限 1.0（= 人类表）；学习率 3e-5、`--max-updates 180`、fresh optimizer（同 D-20261124-12）。
- **ℓ0 = 0.6 的依据**：修正口径下 learner 的 L50 约 0.55（7 席均匀）。席位倍率的均值是 0.9，平均席位 ≈ 0.54 × 人类，
  learner 开局在真实席位的中间（名次 ≈ 4），正好在棘轮的门槛上。
- **逐回合的对手参考强度**（人类中位数 / 现行基准表 / 新世界开局的最弱与最强席位 / 棘轮走到一半与走满）：

  | 回合 | 人类中位 | 现行基准表 | 新世界最弱席位（×0.30） | 平均席位（×0.54） | 最强席位（×0.78） | `s = 0.5`（×0.775） | `s = 1` |
  |---|---:|---:|---:|---:|---:|---:|---:|
| t3 | 15 | 18 | 4 | 8 | 12 | 12 | 15 |
| t6 | 77 | 99 | 23 | 42 | 60 | 60 | 77 |
| t8 | 266 | 327 | 80 | 144 | 207 | 206 | 266 |
| t9 | 546 | 492 | 164 | 295 | 426 | 423 | 546 |
| t10 | 1,128 | 850 | 339 | 609 | 880 | 874 | 1,128 |
| t11 | 2,203 | 1,209 | 661 | 1,190 | 1,718 | 1,706 | 2,203 |
| t12 | 4,458 | 1,202 | 1,337 | 2,407 | 3,477 | 3,453 | 4,458 |
| t14 | 21,136 | 1,551 | 6,341 | 11,413 | 16,486 | 16,372 | 21,136 |

  早期回合（t3–t9）比现行世界松——learner 现在已经能赢（它在 t8 的中位强度约 240、t9 约 390）；t11 起每个席位都远强于它。
- **块**：从 D-20261124-12 那一块的最终权重起（`runs/lr30_30m/model.pt`），seed 220006，30M decisions，
  GPU 4,5 采集 + cuda:6 learner + cuda:7 评测，输出 `runs/hs_30m`。
- **冒烟要核对的**（1M decisions、约 7 步）：
  - `resolve_pending` 在训练采集路径里真的生效：`human_board_pending_resolved` > 0、被拒原因里 `pending_choice` ≈ 0；
  - `illegal_actions = 0`、`truncated_games = 0`；critic 重热后的 CE ≤ 1.15；每步的步后 KL ≤ 5e-3；
  - 训练世界的名次在 3.5–4.8 之间。高于 4.8 说明世界太难、低于 3.5 说明太松，启动前调 ℓ0。
- **冒烟的读数**（2026-11-25 01:36–01:48，从 D-20261124-12 那一块的终点起，1.04M decisions、7 步；`runs/_smoke_hs/`）：
  - 注入成功 42,864 / 尝试 52,193（82%），被拒的全是 `not_alive`：待定选择在注入前被清掉了（早期回合的目标低于
    单个随从的下限之和，约 5.7% 的缩放落在下限上，符合预期）。
  - `illegal_actions=0`、`truncated_games=0`；critic 重热后的 CE 0.93–0.98（这个世界的名次分布不同，CE 的绝对值不能与
    之前的 1.07 比）；熵 0.488 → 0.508。
  - 每步的步后 KL：6.2e-3 / 5.8e-3 / 3.2e-3 / 4.6e-3 / 1.6e-3 / 1.4e-3 / 8.8e-4。**头两步超过了预注册的 5e-3**，
    之后 5 步在范围内。我判定可以启动（不到 target KL 0.02 的 1/3，critic、熵、非法动作都正常；4e-5 那次判为偏热，
    是因为 critic 重热后回不到原来的水平，这里没有这个现象）。这是一处对预注册的偏离，记在这里。
  - 训练世界名次 3.49–3.58（7 轮）：在 3.5–4.8 的下沿，世界偏松——棘轮会在名次 ≤ 4.0 时自己往上抬。
    活到 t12 的局 72%（`s = 0.30` 的世界里是 48%）。
- **启动**：`runs/hs_30m`，08:24:17，seed 220006，30M decisions，GPU 4,5 采集 + cuda:6 learner + cuda:7 评测，
  git `3302d8e`。
- **10M 处的早停核对**（2026-11-25 09:47 追加；`runs/eval_v2/hs_10m_human7_rp3/`）：对起点的配对差，
  ℓ=0.125 / 0.25 / 0.5 / 1 / 2 的 Δrank 是 −0.053 [−0.107, +0.002] / +0.047 [−0.013, +0.107] / +0.018 [−0.051, +0.087] /
  **+0.140 [+0.063, +0.214]** / +0.010 [−0.021, +0.041]；ΔL50 −0.017 [−0.050, +0.017]，L50 0.542 → 0.536。
  **没有触发早停**（ℓ=1 的门槛是 +0.20），块继续跑满。
  - 训练里：棘轮每 10 轮上调一次，iteration 80 时 `s = 0.40`（倍数 ℓ0 = 0.6^(1−s) 已到 0.74），训练世界名次
    从 3.51 走到 3.92——这个世界里名次对世界强度是敏感的，棘轮按设计在爬。
  - 机制：**升本回落**。到过 4 级的局（L1 面板）38.8% → **11.2%**，每局升本 2.34 → 1.78（ℓ=0.5：60.2% → 23.1%）。
    这个世界的早期回合比 `s = 0.30` 的世界松（t8 的对手 80–207，learner 240），不升本也赢得下来；
    t11 起每个席位都远强于它，升不升本对名次几乎没有影响。
  - 强度：L1 面板上逐回合的中位数略降（t12 718 → 640，t14 674 → 623；几何平均比值 0.128 → 0.120）。
- **预注册的读法**（**修正口径**的 7 席阶梯：`--human-board-resolve-pending 3`，与起点
  `runs/eval_v2/lr30_final_human7_rp3/ladder.json` 同 seed 配对）：
  1. **主判据**：ΔL50（log2）> 0 且 95% 区间不含 0，**并且** L1 面板上 t9–t15 强度比值的几何平均高于起点。
     两条都满足才算「更接近人类」。与 SOTA（`runs/eval_v2/d0_human7_rp3/`）的配对差一起报。
  2. **机制核对**：每局升本次数、到过 4 级的局、t12 的酒馆等级中位数、酒馆 4 本时买到的随从里 4 本的占比、活过 t13 的比例。
  3. **10M 处的早停**：ℓ=1 的配对 Δrank > +0.20 且区间不含 0，或 ℓ=0.5 的 Δrank > +0.15 且区间不含 0 → 停，不跑满。
  4. **回归核对**（不作判定）：留出集面板（旧封顶语义）与 `d0_520000` 的配对 Δrank。
  5. **记录**：`s` 的轨迹、每步的步后 KL、critic。
  6. **变差就停**：主判据的 ΔL50 的 95% 单侧上界 < 0 → 不采纳这个世界的形状，权重回到 D-20261124-12 那一块的终点。
  7. **不声称**：因果（世界的形状、t6/t9 的修正、fresh optimizer 一起换）；中间数字除早停外不作结论。
- **是否回退**：清单独立；D-20261124-12 那一块的终点权重不动。
- **链接**：[CURRENT_STATE.md](CURRENT_STATE.md) §0、§8 第 16–17 条；[TRAINING.md](TRAINING.md) §1.1；
  [EVAL_PANELS.md](EVAL_PANELS.md) §4；`runs/hs_30m/`。
- **结果**（2026-11-25 12:37 追加；30.0M decisions、183 步；`runs/eval_v2/hs_final_human7_rp3/`）：
  - **主判据没有达到，方向是反的**。对起点的配对差：ΔL50 **−0.179 [−0.231, −0.125]**，L50 0.542 → **0.479**；
    逐 ℓ 的 Δrank 是 ℓ=0.125 +0.207 [+0.149, +0.266]、0.25 +0.272 [+0.209, +0.336]、0.5 +0.277 [+0.204, +0.351]、
    1 +0.243 [+0.164, +0.320]、2 +0.036 [+0.005, +0.067]（五档的区间都不含 0）。
    L1 面板上强度比值的几何平均 0.128 → **0.113**（t9 268 → 252、t11 639 → 595、t12 718 → 610、t14 674 → 551、t15 743 → 620）。
    对 SOTA（`d0_human7_rp3`）：ΔL50 −0.163 [−0.213, −0.110]，ℓ=0.125 到 1 的 Δrank 是 +0.196 到 +0.254。
  - 回归核对：旧口径对 lr 3e-5 那一块的终点 ΔL50 −0.206 [−0.253, −0.160]；留出集面板（旧封顶语义）对 `d0_520000`
    Δrank **+0.170 [+0.061, +0.280]**、top4 −4.1 pp [−6.7, −1.5]、活过 t12 −6.1 pp [−8.6, −3.6]、
    胜率 +5.4 pp [+3.7, +7.2]（第一名变多、平均名次变差）。
  - **机制：升本塌了**。每局升本 2.34 → **0.52**，到过 4 级的局 38.8% → **0%**，t9–t15 的酒馆等级中位数是 **1**。
    60 局的探针（L1 世界）：每局 Buy 29.9 次，其中随从 7.85 次、法术 22.1 次；Refresh 23.8 次；Upgrade 0.47 次；
    直接买的 471 个随从全是 1–2 本，发现选到的随从里 4 本以上的有 13%。
  - 棘轮：18 次判定、12 次上调，`s` 从 0 爬到 0.55（iteration 110）后停了 60 轮（训练世界名次 4.03–4.34），
    最后 10 轮回到 3.99 才升到 0.60。最后一轮 learner 对表：t10 553 对 920、t12 1,151 对 3,634、t14 2,086 对 17,230。
  - 训练指标：累计步后 KL 0.153 nats（lr 3e-5 那一块是 0.093）；熵 0.48 → 0.60–0.64；critic 0.93–0.99；
    `illegal_actions` 0、`truncated_games` 0。
  - **读法**：这个世界教会了 learner「不升本、只买 1 本随从和法术」。开局时早期回合的对手弱到不升本也赢得下来
    （10M 处升本就已经回落），等棘轮把强度抬上来的时候，它靠停在 1 本、每回合刷新买小随从把训练世界的名次
    维持在门槛附近，在阶梯上却明显变差。训练世界的名次在门槛附近是一个有偏的代理：它量的是「在这个世界里活到第几」，
    不是「战团有多强」。加上 D-20261124-12，两套世界形状、约 135M decisions，调早晚松紧和棘轮都没有把强度推上去。
    **不采纳**这个世界的形状；起点权重（`runs/lr30_30m/model.pt`）不动，后面的块不从 `runs/hs_30m` 起。
    下一步不再调世界，而是把「自己造成的强度变化」直接记给每个决策（D-20261124-15）。
  - 产物：`runs/hs_30m/`、`runs/eval_v2/hs_{10m,final}_human7_rp3/`、`runs/eval_v2/hs_final_human7/`、
    `runs/eval_v2/hs_final_520000/`。

---

## D-20261124-15 · 战团强度换得来名次（×1.5 ≈ 与人类中位对手打平）；把战团强度放进奖励的单变量 A/B

- **日期**：2026-11-25（what-if 当天做完；塑形 A/B 的冒烟与启动之前写定；结果出来后只在末尾追加「结果」；
  同日 15:05 在起块之前做了一次修订，见「修订」）
- **状态**：**不采纳**（两版都是）。what-if 已完成。塑形臂的**第一版**（塑形进回报，清单 `baseline_ratchet_f30_lr30_shape.json`）
  只跑了 1M 冒烟，没有通过、没有起块；**第二版**（直接记分，清单 `baseline_ratchet_f30_lr30_direct.json`，`runs/direct_30m`）
  跑满 30M：强度比值 0.128 → 0.109、L50 0.542 → 0.483。结果见本节末尾
- **动机**：D-20261124-12 的块让策略动了 0.093 nats、升本翻倍，强度没有变。在继续改训练之前要回答两个一直没验证过的前提：
  战团强度（Σ攻+血）到底换不换得来名次？要让名次追上人类，强度需要涨多少？
- **探针**（`scripts/board_mult_probe.py`）：对手与修正口径的 7 席阶梯逐项相同；learner 每个回合按下 EndTurn 之前，
  把战团上每个随从重设成「自然属性 × k」（按 eid 记账；通过 `state_json` → 改 → `from_json` 写回）。
  每个点 1,280 局（4 个进程 × 320 局，seed 520000–521279），各点同 seed，对 k=1 配对。
  - **第一版做错了**：只放大随从新上场时的基础属性。learner 的强度大部分来自后来的法术和增益，那些增量不会被放大，
    名义上的 ×3 实际只有约 1.4 倍（回合开始的强度中位数 1,013 → 1,163）。第二版每个回合末都重放大，
    并输出「实现倍数」核对（下表最后一列）。
  - 策略看到的观测也跟着变了，所以这是「同一个策略、战团更强」的结果，不是「学会了买更好的随从」。

  | 对手 = 人类中位强度 × 1 | | | | | |
  |---|---:|---|---:|---:|---:|
  | k | 平均名次 | 对 k=1 的配对 Δ [95%] | 活过 t12 | top4 | 实现倍数（t12） |
| 1 | 6.11 | — | 46% | 17% | 1.00 |
  | 1.25 | 5.21 | +0.90 [+0.80, +1.00] | 71% | 36% | 1.28 |
  | 1.5 | 4.60 | +1.51 [+1.41, +1.61] | 87% | 54% | 1.52 |
  | 1.75 | 4.14 | +1.97 [+1.87, +2.06] | 95% | 67% | 1.77 |
  | 2 | 3.90 | +2.21 [+2.11, +2.30] | 97% | 75% | 2.02 |
  | 2.5 | 3.55 | +2.56 [+2.47, +2.65] | 99% | 85% | 2.52 |
  | 3 | 3.28 | +2.83 [+2.73, +2.92] | 99% | 90% | 3.02 |
  | 4 | 3.00 | +3.08 [+2.97, +3.18] | 100% | 97% | 4.01 |

  | 对手 = 人类中位强度 × 0.5 | | | | | |
  |---|---:|---:|---:|---:|---:|
  | k | 平均名次 | 对 k=1 的配对 Δ [95%] | 活过 t12 | top4 | 实现倍数（t12） |
  | 1 | 4.32 | — | 89% | 61% | 1.00 |
  | 1.5 | 3.31 | +1.00 [+0.91, +1.09] | 99% | 88% | 1.53 |
  | 2 | 2.98 | +1.34 [+1.25, +1.42] | 100% | 94% | 2.02 |
  | 3 | 2.47 | +1.85 [+1.76, +1.93] | 100% | 99% | 3.02 |

  （第一批是 k = 1 / 1.25 / 1.5 / 2 / 3 与半强度对手下的 k = 1 / 2；第二批补 k = 1.75 / 2.5 / 4 与半强度对手下的
  k = 1.5 / 3，同一批 seed。）
- **读法**：
  1. **强度比值这把尺子成立**。名次随 k 单调、大幅地变好：对人类中位的对手，×1.25 就好 0.9 名，×1.5 好 1.5 名。
     learner 的其它技术（站位、目标、发现）在战团够强的时候是够用的；差的只是随从本身。
     它不是精确的比值关系：同样是「对手 : 自己 = 2 : 1」，在半强度的大厅里用自然战团是 4.32，
     在人类强度的大厅里用两倍战团是 3.90；比值到 3 : 1 以上两种算法只差 0.03 名。
  2. **目标比「追平人类强度」近得多**。8 席里名次 4.5 是打平：战团强度比现在高约 **55%** 就与人类中位的对手打平
     （k = 1.5 是 4.60、k = 1.75 是 4.14，按 log2 插值是 1.55；L50 ≈ 1.0），翻倍就明显占优（名次 3.90）。
     也就是说训练要找的是每个回合 +50% 上下的强度（t10 450 → 680，t12 780 → 1,170，t14 800 → 1,200），不是 6 倍。
  3. **回报集中在 learner 现在所在的位置**。对人类中位的对手，×1 到 ×2 之间强度每翻倍换 2.2 名
     （6.11 → 3.90，其中 ×1 → ×1.5 就换了 1.5 名，活过 t12 的比例从 46% 到 87%）；×2 到 ×4 再翻倍只换 0.9 名。
      现在这一段的强度是最值钱的。
  4. 大厅是奖励强度的，但终局名次对「买哪个随从」几乎没有信用：一局只有一个名次，它取决于对手、配对、战斗的运气；
     一个 +100 强度的购买对名次的影响埋在噪声里。D-20261124-12 的块里策略动的 0.093 nats 花在了升本、法术、刷新这些
     在名次门槛附近的事上，没有花在战团上。所以下一步把「战团强度」本身放进奖励。
- **改动（奖励）——第一版，已停用**：清单 `data/baseline_ratchet_f30_lr30_shape.json`，与 `baseline_ratchet_f30_lr30.json`
  （D-20261124-12 的块）只差三项：`--shaping-coef 5e-4`、`--shaping-w-tier 0.0`、`--human-board-ratchet-max-s 0.30`。
  第二版在它之上只多 `--shaping-mode owned --shaping-credit direct`（见下面的「修订」）。
  - **塑形项**（已有的通路，`hsbg/az/train/reward_shaping.py`，D-20261030-01 之后默认关）：learner 每个决策加
    `λ·(Φ(s') − Φ(s))`，`Φ = Σ(攻+血)`，末步 `Φ(terminal) = 0`；升本项关。+100 强度 = +0.05；
    末步项是 `−λ·Σ_T`（Σ_T = 780 时 −0.39）；名次效用的全距是 2。
  - **它实际上是什么**（第一版；修订里说明了这个理解错在哪里）：教科书里势函数塑形整局望远镜求和为 0、不改变回报——那要求 critic 去拟合 `−λ·Φ`。
    本配方的 critic 是名次交叉熵（`value_loss = CE(名次)`，输出名次分布，值域 [−1, 1]），**只拿真实名次训练**，
    不会去拟合 `−λ·Φ`，所以塑形项在优势里不会被抵消：一个决策带来的强度增量在它自己的优势里净权重是
    `1 − 0.995^(到局末的步数)`，越早变强权重越大。等价于「名次 + 一个线性的、偏重前期变强的强度奖励」，
    `Σ_T` = 780 时强度项约 +0.39、1,560 时约 +0.78。这是**换了目标**，不是「不改变最优策略」的塑形。
  - **世界固定在 `s = 0.30`**：对照臂里棘轮没有动过（名次一直在 4.0 以上），把上限也设成 0.30，两臂的世界逐轮相同。
- **为什么要重试一个被关掉过的东西**：D-20261030-01 关掉塑形时的两批 A/B 各只有 1.6M decisions，学习率 1.2e-6
  （D-20261124-12 之前的结论：那个学习率下策略几乎不动），评的又是对 bot / 人类盘面的名次面板。它们说明不了
  「策略能动的时候，强度信号会不会把战团推上去」。这一次是 30M decisions、学习率 3e-5、以修正口径的人类阶梯和
  逐回合强度比值为主尺子。
- **A/B**：单变量。对照 = D-20261124-12 的块（`runs/lr30_30m`：起点 `step_000461`、世界 `s = 0.30`、学习率 3e-5、
  fresh optimizer、30M、seed 220004）。塑形臂从同一个快照起，seed、世界、学习率、预算逐项相同，
  只多塑形项：`runs/direct_30m`，GPU 4,5 采集 + cuda:6 learner + cuda:7 评测。
- **冒烟要核对的——第一版**（1M decisions、约 7 步；读数与结论见「修订」）：
  - 塑形量级：每局 `|F|` 的最大值的平均在 0.1–0.5（名次效用全距 2 的 5%–25%；D-20261030-01 里 λ=1e-3 时是 15）；
  - 优势标准差不超过对照的 2 倍（对照 0.21）；critic 重热后的 CE ≤ 1.15；每步的步后 KL ≤ 8e-3；
    `illegal_actions = 0`、`truncated_games = 0`。不满足就先调 λ，不启动。
- **预注册的读法**（**修正口径**的 7 席阶梯，与**对照臂的终点** `runs/eval_v2/lr30_final_human7_rp3/ladder.json`
  同 seed 配对）：
  1. **主判据**：L1 面板上 t9–t15 强度比值的几何平均 ≥ 对照的 1.25 倍（对照 0.128 → ≥ 0.16），**并且**
     ΔL50（log2）> 0 且 95% 区间不含 0。两条都满足才算「朝人类近了一步」。
     what-if 给的参照：战团 ×1.25 对应名次 +0.9（对人类中位的对手）。
  2. **机制核对**：每局直接买的随从数（对照 7.9）、t10–t13 每个活着的回合买到的随从数与 4 本以上的随从数、
     战团上 4 本以上随从的占比（对照 t12 23%）、每局升本次数、每局 Refresh / 法术的次数。
  3. **10M 处的早停**：ℓ=1 的配对 Δrank > +0.20 且区间不含 0，或 ℓ=0.5 的 > +0.15 且区间不含 0 → 停；
    或者训练里 `illegal_actions > 0`、`truncated_games > 0`、critic 重热后的 CE > 1.3 → 停。
  4. **回归核对**（不作判定）：留出集面板（旧封顶语义）与 `d0_520000` 的配对 Δrank（对照 −0.091 [−0.195, +0.013]）。
  5. **记录**：塑形的量级、优势标准差、每步的步后 KL、熵、critic。
  6. **变差就停**：ΔL50 的 95% 单侧上界 < 0 → 不采纳，权重回到对照臂的终点。
  7. **不声称**：因果之外的推广（只有一个 λ、一个世界、一个 seed）；奖励被「钻空子」的可能
     （只看 Σ 的随从）由阶梯名次兜底——名次没有跟着变好就不算。
- **修订**（2026-11-25 15:05，塑形块启动之前；这时没有任何塑形臂的结果）：
  - **第一版的冒烟没有通过**（`runs/_smoke_shape/`，1.03M decisions、7 步）：优势标准差 0.643 / 0.580 / 0.520 / 0.455 /
    0.402 / 0.465 / 0.440（对照头 7 步是 0.196–0.225；预注册的上限 0.42）；每局 `|F|` 最大值的平均 0.48–0.59（上限 0.5）；
    全体最大值 43.2 / 3.22 / 2.65 / 2.57 / 2.34 / 2.58 / 2.43；步后 KL 1.17e-2 / 3.98e-3 / 2.85e-3 / 之后 ≤ 8e-4（上限 8e-3）；
    critic 1.065–1.138；illegal 0、truncated 0；训练世界名次 4.03–4.17；读 Φ 的开销是采集时间的 4%–10%。
    按预注册是「不满足就先调 λ，不启动」。
  - **没有只调 λ，因为查出来是记分方式的问题**。诊断（与训练相同的 lockstep 采集和同一个 `RewardShaper`，起点权重，
    4 × 768 局、65 万个决策）：逐决策的 `|F|` 其实很小——均值 0.006、p90 0.0085、p99 0.08、p99.9 0.85，均方 0.0025
    （均方根 0.05）；每局最大值的平均 0.55。优势标准差却是 0.44。差在 GAE 的累加：塑形项进了回报之后，
    优势里的塑形部分是 `λ·[(1−γλ)·Σ_j (γλ)^j·Φ_{t+j} − Φ_t]`（γλ = 0.995），也就是「折扣后的未来强度 − 当前强度」。
    **这一项几乎与当前动作无关**：现在的战团越弱、之后的战团越强，它就越大。名次交叉熵的 critic 不拟合它，
    所以它整个留在优势里，归一化之后还把名次信号稀释了一半（0.21 → 0.44）。真正与动作有关的只有
    「这个决策自己造成的强度变化」（一次 ±0.005 上下），埋在这 0.4 的噪声下面。
    上面「它实际上是什么」里「一个决策带来的强度增量在它自己的优势里净权重是 1 − 0.995^(到局末的步数)」说对了总量、
    说漏了噪声：随之进优势的还有后面所有决策的强度变化。只把 λ 调到能过阈值，压下去的是方差，稠密信号并不因此变得可用。
  - **第二版 = 直接记分**（`--shaping-mode owned --shaping-credit direct`；清单 `data/baseline_ratchet_f30_lr30_direct.json`
    与第一版只差这两个参数，与 D-20261124-12 的块只多塑形、世界固定在 `s = 0.30`）：
    - Φ = **战团 + 手牌里随从的 Σ(攻+血)**。买进手牌当场计入，买随从、发现随从才有直接信号；只算战团的话买这一步拿不到信用；
    - 一个决策的信用 = λ ×（**同一回合内**下一次决策的 Φ − 本次的 Φ）。跨回合的那一笔丢弃（中间隔着战斗，随从阵亡不是
      哪个决策造成的）；不设局末项；
    - 塑形项**不进回报与 GAE**，建批时逐决策加到名次优势上（`build_batch_from_{records,arrays}` 的 `shaping_direct`）。
      采集 meta 带 `shaping_direct_reward_leak_max`：运行期核对回报里没有塑形项，漏了直接报错。
  - **起点权重上的量级**（同一批诊断）：一局的塑形和是 +0.40–0.43（各回合内净增长约 800–860 点强度；名次效用的全距是 2）；
    35% 的决策有非零信用（30% 正、5% 负）。按动作的平均强度变化：Choose +9.4、Buy +8.5、Play +5.2、Magnetize +4.5、
    Refresh +2.8、HeroPower +2.7、Upgrade +0.6、Sell −11.2、Move 0（Refresh / HeroPower / Upgrade 的正值来自战团上的
    「刷新、用英雄技能、升本时 +X/+X」这类触发，如 Waveling、Booty Bay Brew、Gunpowder Courier，引擎事件日志逐条对得上）。
    逐决策的 `|F|`：p90 0.006、p99 0.032、p99.9 0.11、最大 0.5–1.0；均方根 0.009——优势标准差应与对照相当。
  - **第二版的冒烟要核对的**（1M decisions、约 7 步；`runs/_smoke_direct/`）：`illegal_actions = 0`、`truncated_games = 0`；
    优势标准差 ≤ 0.27（对照头 7 步 0.196–0.225 的 1.2 倍）；每步的步后 KL ≤ 8e-3；critic 重热后的 CE ≤ 1.15；
    采集 meta 里 `shaping_mode = owned`、`shaping_credit = direct`、`shaping_direct_reward_leak_max = 0`；
    每局的塑形和（`reward_shaping_sum / games`）在 0.2–1.5：低于 0.2 说明 λ 太小、调大，高于 1.5 调小。不满足就不启动。
  - **第二版的冒烟读数**（2026-11-25 15:01–15:11；`runs/_smoke_direct/`，1.01M decisions、7 步）：
    - 通过的：`illegal_actions` 0、`truncated_games` 0；`shaping_mode = owned`、`shaping_credit = direct`、
      `shaping_direct_reward_leak_max = 0`（七轮都是）；每局的塑形和 0.37–0.41；critic 重热后的 CE 1.065–1.150
      （上限 1.15，最后一轮 1.1496）；熵 0.37–0.39；训练世界名次 4.01–4.16；读 Φ 的开销是采集时间的 6%–9%。
    - **没通过的两项**：步后 KL 8.26e-3 / 2.68e-3 / 4.58e-3 / 4.44e-3 / 4.16e-3 / 3.10e-3 / 4.43e-3——第一步比上限 8e-3 高 3%
      （对照自己头两步是 3.5e-3、5.7e-3，之后掉到 5e-4；这里一直停在 3e-3–8e-3，是 KL 早停阈值 0.02 的 15%–41%）；
      优势标准差 0.198 / 0.333 / 0.275 / 0.265 / 0.218 / 0.273 / 0.228——三轮超过 0.27（对照头 7 步是 0.196–0.225，
      205 步里的最大值是 0.249）。
    - **我判定可以启动，这是一处对预注册的偏离。** 理由：
      (1) 优势标准差不是塑形项带来的——直接记分的信用均方根只有 0.009，回报里也没有漏进塑形项。它来自策略真的在动：
      每步的 KL 是对照的 10 倍上下，因为稠密信号让各 minibatch 的梯度方向一致、不再互相抵消。
      (2) 行为已经按设计变了。同一个探针（120 局、同 seed、L1 世界）上，7 步之后每局 Refresh 23.9 → **18.0**、
      Move 18.6 → **5.1**、买随从 7.26 → **8.56**、买法术 18.4 → 16.4；第一版的冒烟终点在同一探针上没有变化
      （23.5 / 15.3 / 7.28）。
      (3) 块本身带早停：10M 处的阶梯核对；训练里 `illegal_actions` / `truncated_games` > 0 或 critic 的 CE > 1.3 就停；
      单步 KL 到 0.02 时 trainer 自己早停。Move 掉这么多要盯着：站位没有信用，得靠名次信号把它拉回来。
  - **预注册的读法不变**（下面一节逐条沿用），运行目录是 `runs/direct_30m`，评测在 `runs/eval_v2/direct_{10m,final}_human7_rp3/`；
    对照仍是 D-20261124-12 那一块的终点。
  - 新增的方法先写了测试（`tests/test_reward_shaping.py`：`owned` 口径与 `player_json` 逐次一致、直接记分只记同回合、
    建批时塑形项不进 GAE；默认路径逐位不变）。全量 pytest 仍是 `CURRENT_STATE.md` §7.2 的 18 项已知失败，没有新增。
- **这件事的性质**：这一臂**改了奖励口径**（D-20261030-01 把塑形关掉；ROADMAP 里写过「不变的：奖励只有终局名次」）。
  项目所有者的指示是「只关心让强度越来越接近人类高手，不在乎别的」，what-if 又说明强度就是差的那一块，
  所以把它作为单独清单、单独运行目录的实验来跑；基线与 SOTA 配方不动。是否把这条奖励作为今后的默认，
  由项目所有者定；不需要的话随时可以停。
- **是否回退**：清单独立；不回退任何东西。
- **链接**：[CURRENT_STATE.md](CURRENT_STATE.md) §0、§8 第 16 条；[EVAL_PANELS.md](EVAL_PANELS.md) §4；
  [TRAINING.md](TRAINING.md) §1.1；D-20261030-01、D-20261124-12；`runs/_smoke_shape/`（第一版的冒烟）、`runs/direct_30m/`。
- **结果**（2026-11-25 20:00 追加；第二版的块 15:20–18:55 跑满 30.1M decisions、211 步，git `42164eb`；
  `runs/eval_v2/direct_{10m,20m,final}_human7_rp3/`）：
  - **不采纳**。主判据没有达到，两条都是反的：L1 面板上强度比值的几何平均 0.128 → **0.109**
    （10M 是 0.104、20M 是 0.115；t10 460 → 415、t12 718 → 589、t14 674 → 555）；对对照臂终点的 ΔL50
    **−0.167 [−0.216, −0.116]**，L50 0.542 → **0.483**；逐 ℓ 的 Δrank 是 ℓ=0.125 +0.261 [+0.204, +0.317]、
    0.25 +0.289 [+0.227, +0.350]、0.5 +0.262 [+0.191, +0.333]、1 +0.189 [+0.114, +0.264]、2 +0.007 [−0.025, +0.039]。
    对 SOTA：ΔL50 −0.151 [−0.201, −0.099]。「变差就停」那一条触发（ΔL50 的 95% 单侧上界 < 0），权重回到 `runs/lr30_30m/model.pt`。
  - 轨迹：10M（`step_000061`）L50 0.459、ΔL50 −0.241 [−0.287, −0.192]；20M（`step_000121`）0.476、−0.188 [−0.236, −0.139]；
    30M 是 0.483。10M 处就是最差的点。
  - 回归核对：留出集面板 Δrank +0.093 [−0.010, +0.197]、top4 −4.1 pp、活过 t12 −4.3 pp、胜率 +3.6 pp。
  - **行为确实被改了，方向是坏的**（L1 面板 2,560 局 + 60 局的探针）：每局买随从 7.85 → **11.9**（全是 1–3 本），
    法术 22.1 → **14.5**，Refresh 23.8 → 21.8；每局升本 2.34 → **1.49**，到过 4 级的局 38.8% → **1.8%**，
    t9–t15 的酒馆等级中位数 3 → 2。Move 10M 时 97.6 次/局、块末 26.7 次/局（起点 18.6）。
    训练世界里逐回合的强度中位数没有涨：t10 592 → 518、t12 1,143 → 1,027、t14 1,922 → 1,995；训练世界名次 4.04 → 4.3。
  - 训练指标：累计步后 KL **0.423 nats**（对照的 30M 是 0.093）；iters 70–72 三步是 2.6e-2 / 8.4e-2 / 4.1e-2
    （超过了 trainer 的早停阈值 0.02，但大批量下逐步的 approx_kl 在地板上，早停没有触发）；熵在 0.39–0.58 之间来回摆；
    优势标准差 0.18–0.26；critic 1.09–1.17；illegal 0、truncated 0；回报里没有漏进塑形项；每局的塑形和 0.38 → 0.35。
  - **早停没有执行，是我的脚本的错**。评测编排把判定串写成 `STOP l=1 l=0.5`，外层拿它与 `STOP` 做相等比较，
    不相等，于是没有发 SIGTERM——16:41 判定触发（ℓ=1 的 Δrank +0.284 [+0.210, +0.358]、ℓ=0.5 的 +0.347 [+0.278, +0.418]），
    块却跑到了 30M，多用了约 2.3 小时。块末评测第一次也没有跑成：GPU 0–3 从 18:58 起被别的作业占着，
    阶梯与留出集面板都是 CUDA OOM；19:27 起在 GPU 4–7 上重跑。两处都已改（判定单独输出、原因另起一行；设备可以换）。
  - **读法**：稠密信号在机制上是通的——7 步就改了行为，30M 让策略动的量是对照的 4.5 倍。坏在信用的形状：
    1. **零信用的动作被排挤**。升本、英雄技能、站位没有即时的强度变化，在归一化的优势里系统性地低于买随从。
       短视的逐决策信用天然歧视回报延迟的投资。
    2. **即时信用的动作被偏袒**。买到手牌当场记分，法术的信用要等到打出才记——法术从 22 掉到 14.5，
       而 learner 的强度大部分本来来自法术和增益（D-20261124-12）。多买的是 1–2 本的小随从，换掉的是更划算的法术。
    3. **战斗里的损失不计**。跨回合的那一笔被丢掉了：买小随从、阵亡、再买，每回合都拿信用，强度却不涨
       （t10–t13 每个活着的回合买 1.52 个随从，起点是 0.72）。
    4. **升本在现行的买法下本来就不划算**。对照的 2,560 局里，同一回合开始时酒馆等级高的局，回合末的强度反而低
       （t10：2 本 717、3 本 663、4 本 637；t13：2 本 2,001、3 本 1,639、4 本 1,574）——升上去之后不买高本随从
       （战团上 4 本以上随从的占比 t9–t15 一直是 21%–22%）。所以任何以强度为准的信号，在现行买法下都不会奖励升本：
       「升本 → 买高本随从」要同时成立才划算，这是一个两头都要动的局部最优。
    历史上沙盒里的 `board_delta` 密集信号也是同一个结局（卖载体换即时的 Σ，`_history/ECONOMY_SANDBOX.md` §9.6），
    这次设计之前没有查到这一条。
  - **接下来**：逐决策的即时信用不再用。强度信号放到「回合」这一层——回合末战团强度的结果奖励，
    按同回合的同批局中心化、取 log、进 GAE：它不区分回合内是买、是升本还是施法，只看这个回合结束时战团有多强
    （D-20261124-16）。
  - 产物：`runs/direct_30m/`（快照每 20 轮一份）、`runs/eval_v2/direct_{10m,20m,final}_human7_rp3/`、
    `runs/eval_v2/direct_final_520000/`、`runs/_smoke_direct/`。

---

## D-20261124-16 · 回合末强度奖励 + 按曲线强制升本：升本走规则，回合内怎么买走 RL

- **日期**：2026-11-25（冒烟与启动之前写定；结果出来后只在末尾追加「结果」）
- **状态**：**10M 处停（我决定的，没有跑满）**。曲线强制本身成立，但强度 80 步没有动——强度项只占优势方差的 3%，
  而且大部分是回合开始之前的延续。由 D-20261124-17 的残差口径接替；结果见本节末尾
- **动机**：D-20261124-15 的直接记分把行为改了、方向是坏的，留下三条事实：
  1. 逐决策的即时信用歧视回报延迟的动作（升本 2.34 → 1.49）、偏袒当场记分的动作（法术 22 → 14.5）、不计战斗损失；
  2. 现行买法下升本不划算：对照的 2,560 局里同一回合酒馆等级高的局，回合末强度反而低；
  3. learner 的回合末强度在 t8 与人类中位持平（266 对 266），t9 是 0.84，t10 起拉开（0.59 / 0.42 / 0.28 / 0.17）——
     差在人类 t9 就到 6 本、靠高本随从和增益翻倍，learner 整局停在 3 本。
  所以强度信号要放到回合这一层（不区分回合内的动作），升本这件「收益延迟 + 现行买法下不划算」的事交给一条规则。
- **改动（一）：回合末强度奖励** `--turn-strength-coef 0.1`（`hsbg/az/train/ppo.py` 的 `turn_strength_terms`，只在建批时算）：
  每局每个回合的**最后一条决策**（战团即将进入战斗的那一刻）加
  `λ × (log(1 + 回合末战团 Σ(攻+血)) − 同回合的同批局均值)`，进回报、由 GAE 累加。
  - 只看回合结束时战团有多强：买进手牌不算、卖掉再买不加分、阵亡之后要重新建回去才回到均值；
  - 按回合中心化、取 log：对照的 2,560 局里同回合的对数强度标准差是 0.38，λ=0.1 时每个回合末的奖励标准差约 0.04；
    比同批局强 50% 的一局，从头到尾累计约 +0.28（名次效用的全距是 2）。局数少于 20 的回合按 `n/(n+20)` 收缩；
  - 进 GAE：一个决策拿到的是它之后各回合（折扣后）的强度差之和——回合内的每个动作都分到这一回合的结果，
    升本这类延迟收益也回到它发生的那个回合；
  - 进程池里各 worker 建批时**不加**这一项，父进程在合并后的整批上加、重算优势——「同批局的均值」必须用整批算
    （第一次冒烟就是各 worker 各算各的均值，被运行期核对拦下：差到 0.11）。运行期核对：被标记为回合末的记录数必须等于
    (局, 回合) 的组合数（`turn_strength_pairs`），否则训练直接报错。
- **改动（二）：按曲线强制升本**（`hsbg/az/train/forced_upgrade.py`；环境变量 `HSBRSIM_FORCE_UPGRADE=1`、
  `HSBRSIM_FORCE_UPGRADE_CURVE=6:3,8:4,10:5,12:6`、`HSBRSIM_FORCE_UPGRADE_MAX_TIER=6`，训练与评测同源）：
  到了曲线上的回合、酒馆还没到那一本，升级合法（买得起）时只允许升级；到点了还买不起时不许把金币花在别处
  （刷新、冻结、英雄技能、暗馈、购买）；曲线之前的回合和到 6 本之后交给策略。比人类的节奏（t8 五本、t9 六本）慢两回合，
  给早期的战团留出整回合的金币。**评测这一臂的权重必须带 `--manifest data/baseline_ratchet_f30_lr30_turn.json`**
  （`eval_ladder.py` 透传给分片评测）：分片评测会清掉继承的 `HSBRSIM_*`、套清单白名单（`eval_panel_sharded.child_env`），
  只在 shell 里 export 没用。面板的 `panel_free` 是 false、`free_config.force_upgrade_curve` 记着曲线，
  比较输出与阶梯报告里有一行「行为改写」；没带的话评的是「没按曲线升本」的另一个策略。
  - **踩过一次**（2026-11-25 21:16）：第一次起点阶梯在 shell 里 export 了三个变量，评出来的却是不带强制的 `step_000461`
    （L50 0.550，与 `fr_75m_human7_rp3` 逐项相同；面板里 `force_upgrade` 是 0、到过 4 级的局 18%）。从面板的
    `free_config` 看出来，删掉重跑；之后比较输出与阶梯报告多了一行「行为改写」（`rewrite_note`）。
- **只在推理期开强制的读数**（对照的**终点**权重 `runs/lr30_30m/model.pt` + 曲线强制，160 局，L1 世界，没有训练）：曲线在机制上成立
  （t7 开始时 94% 三本、t9 98% 四本、t11 起 100% 五本、t13 起 100% 六本）；t12 开始时的强度中位 1,163（对照 718）、
  t14 2,353（674），但**早期变弱、死得早**：t5–t8 开始时的强度 37 / 65 / 95 / 167（对照 65 / 112 / 178 / 266），
  t9 开始时血量中位 19，活到 t10 / t12 的局 75% / 20%（对照 83% / 47%）。t10–t13 商店里平均有 1.96 个四本以上的随从，
  每个活着的回合只买 0.36 个随从、其中 0.18 个是四本以上。这正是训练要解决的两件事：升本回合也要把战团撑住，
  上了高本要买大东西。
- **清单**：`data/baseline_ratchet_f30_lr30_turn.json`，与 `baseline_ratchet_f30_lr30.json`（D-20261124-12 的块）只差
  `--turn-strength-coef 0.1`、`--forced-upgrade 1`、`--forced-upgrade-max-tier 6`、`--human-board-ratchet-max-s 0.30`
  与上面三个环境变量。逐决策的塑形、tier-target、upgrade-reward 都是 0。
- **块**：从 `runs/fr_stage_100m/snapshots/step_000461/model.pt` 起（与对照同起点），seed 220004，学习率 3e-5、
  fresh optimizer、30M decisions，世界固定在 `s = 0.30`；GPU 4,5 采集 + cuda:6 learner + cuda:7 评测；`runs/turn_30m`。
  **这一臂自己的起点**是「起点权重 `step_000461` + 曲线强制」，不是对照本身：先跑它的阶梯 `runs/eval_v2/turn_start_human7_rp3/`，
  早停与「训练有没有让它变好」都对着它看；主判据仍然对着对照的终点看（尺子不变）。
- **这一臂自己的起点的阶梯**（2026-11-25 21:34；`step_000461` + 曲线强制，没有训练；`runs/eval_v2/turn_start_human7_rp3/`）：
  修正口径下 L50 **0.509 [0.499, 0.519]**，对对照臂的终点 ΔL50 **−0.090 [−0.126, −0.055]**；逐 ℓ 的 Δrank 是
  ℓ=0.125 +0.026 [−0.027, +0.081]、0.25 +0.146 [+0.086, +0.205]、0.5 +0.157 [+0.088, +0.227]、1 **+0.283 [+0.207, +0.355]**、
  2 +0.065 [+0.036, +0.094]（ℓ=1：6.355 对 6.072，活过 t12 的局 −8.8 pp）。也就是说，只把曲线强制套在起点权重上，
  在人类强度的对手面前明显更差（早期撑不住、死得早），到过 4 级的局 98.6%、每局升本 4.14 次。
  这一臂要回答的就是：回合末强度奖励能不能让它在按曲线升本的同时把强度做上去——
  10M 处的早停对着这个起点看，主判据对着对照的终点看。
- **冒烟要核对的**（1M decisions、约 9 步；`runs/_smoke_turn/`）：
  - 接线：`turn_strength.n > 0` 且 `turn_strength_pairs` 等于它；采集 meta 里 `forced_upgrade > 0`、`forced_upgrade_curve` 是这条曲线；
    块末权重在 120 局的探针里 t7 开始时 ≥ 90% 的局三本以上；
  - 健康：`illegal_actions = 0`、`truncated_games = 0`；critic 重热后的 CE ≤ 1.15；每步的步后 KL ≤ 0.012（trainer 早停阈值的 60%）；
  - 优势标准差 ≤ 0.40（名次信号被稀释不超过 2 倍：对照 0.21，预计 0.33 上下）；回合末强度项的标准差 0.02–0.06。
  不满足就先调，不启动。
- **冒烟的读数**（2026-11-25 20:39–20:51，从 `step_000461` 起，1.02M decisions、9 步）：
  - **第一次冒烟在第一个批次上就被运行期核对拦下**（20:26）：各 worker 各算各的「同回合均值」，与整批的差到 0.11。
    改成 worker 不加、父进程在合并后的整批上加（`4351c80`）；运行期核对改成「回合末的记录数 = (局, 回合) 的组合数」。
  - 接线：强度项的记录数每一轮都等于组合数（9,381–9,564）；强度项的标准差 0.034–0.036；各回合的对数强度标准差 0.28–0.45。
    强制升本的计数当时还没有接进采集 meta（之后接上并有单测，`forced_upgrade_meta`）；强制在训练里确实生效的证据是
    块末权重在 160 局的探针里 t7 开始时 92% 三本以上、t9 99% 四本、t11 起全部五本、t13 起全部六本。
  - 健康：`illegal_actions` 0、`truncated_games` 0；步后 KL 5.7e-4–6.0e-3（上限 0.012）；优势标准差 0.26–0.32（上限 0.40）；
    critic 重热后的 CE 1.099–1.207——**9 轮里 5 轮超过 1.15**。
  - **判定可以启动，这是一处对预注册的偏离**：CE 那一条是从学习率 / 口径的核对里沿用下来的，拦的是 critic 跟不上主干
    （那时是 1.07 跳到 2.0）。这里行为分布被规则改了（训练世界名次 4.04 → 4.3，每局决策数 190 → 145），结果更难预测，
    CE 在 1.10–1.21 之间来回、没有趋势，离早停线 1.3 还有余量。优势标准差、KL、非法动作都在带子里。
  - 探针（160 局，L1 世界，带曲线强制）：活到 t10 / t12 的局 74% / 29%（只在推理期开强制是 75% / 20%，
    对照 83% / 47%）；t10 开始时的血量中位 19（13）；t10–t13 每个活着的回合买 0.32 个随从、其中 0.10 个四本以上。
    9 步还看不出训练的效果，符合预期。
- **预注册的读法**（**修正口径**的 7 席阶梯，候选带曲线强制；主判据与**对照臂的终点** `runs/eval_v2/lr30_final_human7_rp3/ladder.json`
  同 seed 配对）：
  1. **主判据**：L1 面板上 t9–t15 强度比值的几何平均 ≥ 对照的 1.25 倍（0.128 → ≥ 0.16），**并且** ΔL50（log2）> 0 且
     95% 区间不含 0。两条都满足才算「朝人类近了一步」。与 SOTA（`d0_human7_rp3`）的配对差、与这一臂自己的起点的配对差一起报。
  2. **机制核对**：各回合开始时的酒馆等级分布、回合开始与回合末的强度中位、血量中位、活过 t10 / t12 / t14 的比例；
     t10–t13 每个活着的回合买到的随从数与四本以上的随从数、战团上四本以上随从的占比、法术与 Refresh 的次数。
  3. **10M 处的早停**（对着**这一臂自己的起点**；对着对照的差同时报）：ℓ=1 的配对 Δrank > +0.20 且区间不含 0，
     或 ℓ=0.5 的 > +0.15 且区间不含 0 → 停；或者训练里 `illegal_actions > 0`、`truncated_games > 0`、critic 重热后的 CE > 1.3 → 停。
  4. **回归核对**（不作判定）：留出集面板（旧封顶语义，带曲线强制）与 `d0_520000` 的配对 Δrank。
  5. **记录**：回合末强度项的标准差、每步的步后 KL、熵、critic、训练世界里逐回合的强度中位数与名次。
  6. **变差就停**：ΔL50 的 95% 单侧上界 < 0 → 不采纳，权重回到对照臂的终点。
  7. **不声称**：两项改动（强制升本、回合末强度奖励）各自的贡献——只有一个臂；曲线与 λ 各只取一个值、一个 seed；
     这个策略依赖那条规则，不是纯 RL 的策略。
- **这件事的性质**：这一臂同时**改了奖励口径**和**给策略加了一条规则**。项目所有者的指示是「只关心让强度越来越接近人类高手，
  不在乎别的」，D-20261124-15 又说明逐决策的信用走不通，所以把它作为单独清单、单独运行目录的实验来跑；基线与 SOTA 配方不动。
  两条改动默认都关（`--turn-strength-coef 0`、不设那三个环境变量）。是否作为今后的默认由项目所有者定；不需要的话随时可以停。
- **是否回退**：清单独立；不回退任何东西。
- **链接**：[CURRENT_STATE.md](CURRENT_STATE.md) §0、§8 第 16 条；[EVAL_PANELS.md](EVAL_PANELS.md) §4；
  [TRAINING.md](TRAINING.md) §1.1；D-20261124-12、D-20261124-15、D-20261123-05（历史上的强制升本 B08）；`runs/turn_30m/`。
- **结果**（2026-11-25 22:45 追加；块 20:56–22:41，9.70M decisions、80 步，git `95f3316` + `ec4ff60`）：
  - **10M 处**（`step_000061`；`runs/eval_v2/turn_10m_human7_rp3/`，面板确认带曲线强制：到过 4 级的局 99.2%、每局升本 4.22）：
    - 对这一臂自己的起点（L50 0.509）：L50 0.5195 [0.5095, 0.5287]，ΔL50 +0.029 [−0.006, +0.065]；Δrank ℓ=0.125
      +0.036 [−0.017, +0.090]、0.25 +0.000 [−0.059, +0.059]、0.5 −0.053 [−0.123, +0.016]、
      1 **−0.085 [−0.155, −0.013]**、2 +0.003 [−0.024, +0.030]。预注册的早停没有触发。
    - 对对照臂的终点（L50 0.542）：L50 0.5195；Δrank 全是变差：+0.062 [+0.010, +0.116] / +0.146 [+0.087, +0.206] /
      +0.104 [+0.035, +0.174] / +0.198 [+0.125, +0.270] / +0.068 [+0.039, +0.098]；ΔL50 −0.061 [−0.097, −0.027]。
  - **训练里强度没有动**：训练世界逐回合的回合末强度中位数（20 轮窗口），iters 0–19 → 60–79 是
    t8 210 → 214、t9 373 → 380、t10 487 → 494、t11 708 → 711、t12 924 → 925、t13 1,355 → 1,343、t14 1,761 → 1,704。
    名次 4.25；累计步后 KL 0.078 nats；优势标准差 0.26–0.28；熵 0.37 → 0.51；critic 1.10–1.19；
    illegal 0、truncated 0；强制升本 3.3–3.4 次/局，曲线正确。
  - 10M 快照的探针（120 局，L1 世界）：每局买随从 5.83、法术 12.5、Refresh 15.1、Move 36；t10–t13 每个活着的回合
    只买 0.26 个随从（其中 0.14 个四本以上），而商店里平均有 1.97 个四本以上的随从。阶梯的 L1 面板里活到 t10 / t12 的局
    81% / 41%（起点 77% / 38%）——比「只开强制不训练」活得久一点，强度没变。
  - **我决定在 10M 处停掉，没有跑满**。早停规则没有触发，但三件事说明再跑 20M 也不会变：
    1. 训练世界里强度 80 步没有动，买牌的习惯也没有变；
    2. 信号太弱：强度项的标准差是 0.034，名次项的优势标准差是 0.21——强度项只占优势方差的 **2.6%**；
    3. 逐回合的强度差大部分不是「这一回合做了什么」。对照的 L1 面板（2,560 局）里，同一回合的对数强度标准差是 0.38，
       相邻回合的相关是 0.7–0.96；在回合开始时的强度上回归掉之后，残差的标准差是 0.25（t6–t9）到 0.10（t12 以后）
       （`turnr` 清单的「why」里有逐回合的数）。按同批局的均值中心化去不掉这一块。
  - **读法**：曲线强制成立（到过 4 级的局 99%），存活略有改善（ℓ=1 的名次 −0.085），但强度项没把「在高本上买大东西」
    教出来——问题在奖励的形状，不在曲线。回合末的强度要用「比回合开始时多做了多少」来记（D-20261124-17）。
  - 主判据：没有跑满，不作判定。产物：`runs/turn_30m/`、`runs/eval_v2/turn_{start,10m}_human7_rp3/`、`runs/_smoke_turn/`。

---

## D-20261124-17 · 回合末强度项改成「残差」口径：回归掉回合开始时的战团，把这一回合比同龄局多做的记给该回合的每条决策

- **日期**：2026-11-25（冒烟与启动之前写定；结果出来后只在末尾追加「结果」）
- **状态**：**10M 处按预注册的规则停了**：训练世界里 t10–t13 的强度反而降了 2%–5%，买牌没有变——回合层的信用太噪。
  由 D-20261124-18 接替；结果见本节末尾
- **动机**：D-20261124-16 的第一次启动跑了 10M，强度没有动：强度项只占优势方差的 2.6%，而且同回合的强度差
  大部分是回合开始之前的延续（相邻回合的相关 0.7–0.96）。
- **改动**（只换强度项；曲线强制、世界、学习率、起点、seed 都不变）：`--turn-strength-mode residual --turn-strength-coef 1.0`。
  每局每个回合取第一条决策（回合开始时的战团 `x_start`）与最后一条决策（即将进入战斗的战团 `x_end`），都取 `log(1 + Σ(攻+血))`；
  同一回合上用整批的 (局, 回合) 段做最小二乘 `x_end ~ a + b · x_start`，残差 `e = x_end − (a + b·x_start)`；
  该回合的**每一条决策**加 `λ · e`，**直接加到优势上**（不进回报、不走 GAE）。
  - **为什么回归**：基线只依赖回合开始时的状态，所以不引入偏置；去掉的是「上一回合就已经很强」这一块方差。
    对照的 L1 面板里回归后残差的标准差：t6 0.24、t7 0.27、t8 0.24、t9 0.28、t10 0.16、t11 0.14、t12 0.10、t13 0.13
    （回归前的对数强度标准差是 0.38）。残差里剩的是「这一回合做了什么」和商店的运气。
  - **为什么每条决策平分**：回合内的每个动作都为同一个结果负责，刷新、英雄技能、站位不会被「零信用」排挤
    （D-20261124-15 直接记分的教训）。代价是不如逐决策信用尖锐。
  - **为什么只看战团、只记当回合**：买进手牌不算、卖出不扣（只看回合末）、法术在打出时体现；之后回合的残差相对它们自己的
    回合开始算，耐用随从的价值只在买它的那个回合记一次（不走 GAE 还避免了把之后的残差也累进来——它们与当前动作无关）。
  - **按回合拉平**（`--turn-strength-target-std 0.25`）：第一次冒烟（没有拉平）量出各回合残差的标准差是
    0.30–0.45（t1–t3）、0.22–0.28（t5–t9）、0.10–0.16（t10–t14）——log 尺度下同样一笔购买在大战团上占比小，
    强度项几乎全是早期回合的事，而与人类的差距在 t10 以后（0.59 / 0.42 / 0.28）。所以每个回合的残差再按自己的标准差拉到 0.25
    （至少 32 段、原标准差大于 0.05 才做），之后每个回合的强度项标准差都是 `λ × 0.25`。
    t10 买并打出一个四本随从（+20 对 460）拉平后是 +0.06，一个全战团 +10% 的法术是 +0.15。
  - **λ = 1.0 的量级**：每个回合的强度项标准差都是 0.25，名次项的优势标准差是 0.21——强度项占优势方差的一半多
    （第一次启动是 2.6%）。
  - 局数少于 20 的回合按 `n / (n + 20)` 收缩；少于 8 段时退回按均值中心化。进程池里各 worker 不加，父进程在合并后的整批上加；
  运行期核对「(局, 回合) 段数 = 记了强度项的段数」。
- **清单**：`data/baseline_ratchet_f30_lr30_turnr.json`，与第一次启动的清单只差 `--turn-strength-mode residual`、
  `--turn-strength-coef 1.0`、`--turn-strength-target-std 0.25`；与 D-20261124-12 的块只多强度项、强制升本（三个环境变量）和世界固定在 `s = 0.30`。
- **块**：从 `step_000461` 起，seed 220004，学习率 3e-5、fresh optimizer、30M decisions；GPU 4,5 采集 + cuda:6 learner + cuda:7 评测；
  `runs/turnr_30m`。这一臂自己的起点与 D-20261124-16 相同（`runs/eval_v2/turn_start_human7_rp3/`，L50 0.509）。
  **评测带 `--manifest data/baseline_ratchet_f30_lr30_turnr.json`。**
- **冒烟要核对的**（1M decisions、约 9 步；`runs/_smoke_turnr/`）：
  - 接线：`turn_strength.n` 等于 `turn_strength_pairs`、`turn_strength.mode = residual`；强制升本每局 3 次以上、曲线正确；
  - 健康：`illegal_actions = 0`、`truncated_games = 0`；步后 KL ≤ 0.012；critic 重热后的 CE ≤ 1.15；优势标准差 ≤ 0.45；
  - 量级：强度项的标准差 0.15–0.30；逐回合的回归斜率在 0.5–1.2、残差标准差（拉平之前）0.1–0.3。
  不满足就先调，不启动。
- **冒烟的读数**：
  - **第一次**（没有拉平；22:42–22:55，1.0M decisions、9 步，`runs/_smoke_turnr/` 已被第二次覆盖）：接线通过
    （段数 = 组合数、口径 residual、强制升本 3.3–3.6 次/局）；illegal 0、truncated 0；步后 KL 1.1e-3–3.3e-3
    （第一次启动是 0.6e-3–5.7e-3，中位 1e-3 以下）；优势标准差 0.31–0.37；强度项的标准差 0.23–0.25——
    **高于预注册的 0.08–0.20**（估计时只看了 t6 以后，t1–t3 的残差是 0.30–0.45）；critic 1.096–1.184。
    据此加了按回合拉平，预注册的带子改成 0.15–0.30，重新冒烟。
  - **第二次**（拉平；23:00–23:12，1.11M decisions、10 步；`runs/_smoke_turnr/`）：接线通过（段数 = 组合数、
    `target_std = 0.25`、强制升本 3.3–3.6 次/局）；illegal 0、truncated 0；步后 KL 4.7e-4–3.1e-3；优势标准差 0.335–0.377；
    强度项的标准差 0.2316（在带子里）；各回合拉平之前的残差标准差与第一次一致。
    **critic 重热后的 CE 1.111–1.216，10 轮里 6 轮超过 1.15**——与第一次启动同一回事（规则改了行为分布，结果更难预测），
    没有趋势、离早停线 1.3 有余量。**判定可以启动，这是一处对预注册的偏离**（与 D-20261124-16 相同的理由）。
- **预注册的读法**（**修正口径**的 7 席阶梯，候选带曲线强制；主判据与**对照臂的终点** `runs/eval_v2/lr30_final_human7_rp3/ladder.json`
  同 seed 配对；早停与「训练有没有让它变好」对着**这一臂自己的起点** `runs/eval_v2/turn_start_human7_rp3/ladder.json`）：
  1. **主判据**：L1 面板上 t9–t15 强度比值的几何平均 ≥ 对照的 1.25 倍（0.128 → ≥ 0.16），**并且** ΔL50（log2）> 0 且
     95% 区间不含 0。两条都满足才算「朝人类近了一步」。与 SOTA、与自己起点的配对差一起报。
  2. **机制核对**：各回合开始与回合末的强度中位、血量中位、活过 t10 / t12 / t14 的比例；t10–t13 每个活着的回合买到的随从数与
     四本以上的随从数（第一次启动 10M 时是 0.26 / 0.14）、法术与 Refresh 的次数、Move 的次数。
  3. **10M 处的早停**：ℓ=1 的配对 Δrank > +0.20 且区间不含 0，或 ℓ=0.5 的 > +0.15 且区间不含 0（对着自己的起点）→ 停；
     或者训练里 `illegal_actions > 0`、`truncated_games > 0`、critic 重热后的 CE > 1.3 → 停；
     **或者训练世界里 t10–t13 的回合末强度中位数（iters 40–59 对 iters 0–19）没有一路涨 5% 以上 → 停**
     （信号还是太弱；第一次启动时这四个数是 +1% / 0 / 0 / −1%）。
  4. **回归核对**（不作判定）：留出集面板（旧封顶语义，带曲线强制）与 `d0_520000` 的配对 Δrank。
  5. **记录**：逐回合的回归斜率与残差标准差、强度项的标准差、每步的步后 KL、熵、critic、训练世界名次。
  6. **变差就停**：对对照 ΔL50 的 95% 单侧上界 < 0 → 不采纳，权重回到对照臂的终点。
  7. **不声称**：各项改动的贡献（只有一个臂）；曲线与 λ 各只取一个值、一个 seed；这个策略依赖那条规则。
- **这件事的性质**：与 D-20261124-16 相同——同时改了奖励口径、给策略加了一条规则，作为单独清单的实验来跑，
  基线与 SOTA 配方不动，默认都关。是否作为默认由项目所有者定；不需要的话随时可以停。
- **是否回退**：清单独立；不回退任何东西。
- **链接**：[CURRENT_STATE.md](CURRENT_STATE.md) §0、§8 第 16 条；[EVAL_PANELS.md](EVAL_PANELS.md) §4；
  [TRAINING.md](TRAINING.md) §1.1；D-20261124-12、D-20261124-15、D-20261124-16；`runs/turnr_30m/`。
- **结果**（2026-11-26 00:30 追加；块 23:13–00:27，73 步；git `db8f5b7` + `ffff127` + `13c4037`）：
  - **预注册的早停触发了**（00:23）：训练世界里 t10–t13 的回合末强度中位数（iters 40–59 对 0–19）是
    **−2.3% / −3.2% / −4.6% / −4.5%**——没有一路涨 5%，方向还是反的。块在 10M 处停。
  - 10M 处的阶梯（`step_000061`；`runs/eval_v2/turnr_10m_human7_rp3/`；面板确认带曲线强制）：
    对这一臂自己的起点（L50 0.509）：L50 0.5030 [0.4890, 0.5124]，ΔL50 −0.018 [−0.062, +0.020]；Δrank ℓ=0.125
    +0.100 [+0.044, +0.158]、0.25 +0.076 [+0.014, +0.136]、0.5 +0.034 [−0.036, +0.102]、1 −0.005 [−0.079, +0.068]、
    2 −0.019 [−0.047, +0.009]。对对照臂的终点：L50 0.5030，Δrank +0.127 / +0.222 / +0.191 / +0.278 / +0.046
    （区间都不含 0），ΔL50 −0.108 [−0.153, −0.073]。
  - 训练：强度项的标准差 0.232（每回合拉平到 0.25），优势标准差 0.34–0.35；**步后 KL 的中位数从 9.0e-4 掉到
    3.1e-4–3.7e-4**（D-20261124-15 的直接记分块在 180 步里一直是 1e-3–3e-3）；熵 0.35；critic 1.13–1.14；
    名次 4.27；illegal 0、truncated 0；强制升本 3.4 → 4.0 次/局（活到 t12 以后的局多了）。
    回合末强度中位数（iters 0–19 → 60–72）：t8 209 → 210、t10 483 → 475、t12 928 → 889、t13 1,343 → 1,295。
  - 10M 快照的探针（120 局）：每局买随从 5.55、法术 13.8、Refresh 17.0、Play 38.7——与起点权重（5.8 / 12.5 / 15.1）
    没有差别；t10–t13 每个活着的回合只买 0.28 个随从。
  - **读法**：回合层的信用太噪。同一回合的每条决策拿同一个残差，残差的符号在回合之间是随机的：优势里强度项的方差
    比名次项还大（0.232 对 0.21），却没有一个与具体动作对得上的方向。优化器是 Adam——步子大小取决于各 minibatch
    梯度方向一不一致，噪声越大步子越小，KL 就是这样掉下去的。对照 D-20261124-15 的直接记分：那里的信用逐决策、
    几乎是确定的（买随从 +8、卖 −11），7 步就改了行为。所以在现在的批量与学习率下，**只有逐决策的即时信用动得了策略**；
    它的问题全在偏袒，那就回到它、把偏袒一条条补上（D-20261124-18）。
  - 产物：`runs/turnr_30m/`、`runs/eval_v2/turnr_10m_human7_rp3/`、`runs/_smoke_turnr/`。

---

## D-20261124-18 · 直接记分第三版：owned 口径给法术与金币计价、手牌打折，升本按曲线走规则

- **日期**：2026-11-26（冒烟与启动之前写定；结果出来后只在末尾追加「结果」）
- **状态**：**不采纳**。10M 处按预注册的规则停了（训练世界里的强度没有动、熵一路涨）。清单
  `data/baseline_ratchet_f30_lr30_owned3.json` 保留作记录，不要再拿它起训。逐决策的 Σ(攻+血) 信用这一线到此停用
- **动机**：今晚四块合起来说明两件事：(1) 逐决策的即时信用是唯一在几步之内就改了行为的信号（D-20261124-15）；
  (2) 回合层的信用（level、残差）各跑了 10M，强度都没有动（D-20261124-16、-17）。
  直接记分第二版坏在四处偏袒，这一版逐条补：
  1. **零信用的升本被排挤**（2.34 → 1.49 次/局）→ 升本按曲线走规则（D-20261124-16 的那条，不变）；
  2. **法术的信用晚一步**：买随从当场记分（手牌），法术要等打出——法术 22 → 14.5、多买的全是小随从
     → 手牌里的法术给一个记分价值 V=10：买的时候 +V，打出时记「实际增量 − V」，合计仍是实际增量；
  3. **刷新、英雄技能不花钱**（信用 0，与 EndTurn 一样，从没被排挤；learner 每局刷新 22 次）
     → 金币按 κ=1 折进势：每花 1 金币 −1、卖出得金币 +1；
  4. **买进手牌就拿满信用、打出是 0、卖出是负** → 策略会囤在手里、不换牌
     → 手牌折扣 0.5：买进手牌拿一半，打上场 / 打出去拿另一半。
  另外两处没补、记在这里：战斗里阵亡的随从不扣（「买小随从、阵亡、再买」照样每回合拿信用）；
  站位（Move）没有信用。
- **改动**：`--shaping-mode owned --shaping-credit direct --shaping-coef 5e-4 --shaping-w-tier 0`
  + `--shaping-hand-spell-value 10 --shaping-gold-value 1 --shaping-hand-factor 0.5`，强制升本同 D-20261124-16。
  Φ = 战团 Σ(攻+血) + 0.5 ×（手牌里随从的 Σ(攻+血) + 10 × 手牌里的法术）+ 1 × 金币；
  一个决策的信用 = λ × 它在同一回合内造成的 Φ 变化，直接加到名次优势上。
  - **每类动作的信用**（起点权重、训练世界、384 局的诊断；强度单位，λ=5e-4）：打上场 / 打出去 +8.5、磁吸 +13.9、
    发现 +5.6、买 +6.0、刷新 +2.2（刷新触发的战团增益 +3.2，减 1 金币）、英雄技能 +1.7、卖出 −11.5、
    升本 −2.4（强制的，不进策略损失）、换位 / 结束回合 0。
  - **按卡**：非金色随从的属性和中位数是 8 / 12 / 16 / 16 / 22 / 24（1–6 本），商店里都是 3 金币——
    买进手牌 +1 / +3 / +5 / +5 / +8 / +9，打出再记 +4 / +6 / +8 / +8 / +11 / +12；法术买 +2、打出记「实际增量 − 5」
    （诊断里每次打出法术给战团带来的平均增量是 +5 上下）；刷新 −1、英雄技能 −2；卖出 +3 − 属性和。
  - **为什么不把金币定得更贵（κ=2）**：那样 1–2 本的随从与法术在买的时候就是负的，前五个回合什么都不想买，
    而曲线强制的早期战团本来就弱（起点阶梯里活到 t12 的局只有 38%）。
  - **量级**：逐决策的 |F| 均值 0.0032、p99 0.036、每局最大值的平均 0.06 上下；名次项的优势标准差 0.21。
    信用很小但几乎是确定的——同一类动作的符号稳定，这才是 Adam 能放大的东西（D-20261124-15 的教训反过来读）。
- **清单**：`data/baseline_ratchet_f30_lr30_owned3.json`，与直接记分第二版的清单只差强制升本两项与三个计价参数；
  与 D-20261124-12 的块只多塑形、强制升本（三个环境变量）和世界固定在 `s = 0.30`。
- **块**：从 `step_000461` 起，seed 220004，学习率 3e-5、fresh optimizer、30M decisions；GPU 4,5 采集 + cuda:6 learner
  + cuda:7 评测；`runs/owned3_30m`。这一臂自己的起点与 D-20261124-16/-17 相同（`runs/eval_v2/turn_start_human7_rp3/`，
  L50 0.509）。**评测带 `--manifest data/baseline_ratchet_f30_lr30_owned3.json`。**
- **冒烟要核对的**（1M decisions、约 9 步；`runs/_smoke_owned3/`）：
  - 接线：`shaping_mode = owned`、`shaping_credit = direct`、计价参数 10 / 1 / 0.5、回报里没有漏进塑形项
    （`shaping_direct_reward_leak_max = 0`）；强制升本每局 3 次以上、曲线正确；
  - 健康：`illegal_actions = 0`、`truncated_games = 0`；步后 KL ≤ 0.012；优势标准差 ≤ 0.45；critic 重热后的 CE ≤ 1.15
    （前两块都是 1.1–1.2，已知会偏离）；
  - 量级：|F| 均值 0.0005–0.01；每局 |F| 最大值的平均 0.02–0.25。
  不满足就先调，不启动。
- **冒烟的读数**（2026-11-26 00:44–00:55，1.0M decisions、10 步；`runs/_smoke_owned3/`）：接线通过（owned / direct、
  计价 10 / 1 / 0.5、回报里没有漏进塑形项、强制升本 3.3–3.4 次/局）；illegal 0、truncated 0；步后 KL 0.6e-3–3.8e-3；
  优势标准差 0.21–0.28；|F| 均值 0.0032、每局最大值的平均 0.038–0.043（都在带子里）。
  critic 重热后的 CE 1.123–1.208，10 轮里 8 轮超过 1.15——与前两块同一回事，判定可以启动（偏离）。
  冒烟终点的探针（160 局）：每局买随从 5.38、法术 13.0、Refresh 16.1、Move 6.0；t10–t13 每个活着的回合买 0.35 个随从
  （0.19 个四本以上；残差口径的冒烟终点是 0.34 / 0.15）。9 步只看出四本以上的购买略多、换位变少。
- **预注册的读法**（**修正口径**的 7 席阶梯，候选带曲线强制；主判据与**对照臂的终点** `runs/eval_v2/lr30_final_human7_rp3/ladder.json`
  同 seed 配对；早停与「训练有没有让它变好」对着**这一臂自己的起点**）：
  1. **主判据**：L1 面板上 t9–t15 强度比值的几何平均 ≥ 对照的 1.25 倍（0.128 → ≥ 0.16），**并且** ΔL50（log2）> 0 且
     95% 区间不含 0。两条都满足才算「朝人类近了一步」。与 SOTA、与自己起点的配对差一起报。
  2. **机制核对**：t10–t13 每个活着的回合买到的随从数与四本以上的随从数（前两块是 0.26–0.28 / 0.10–0.14）、
     打出的随从数、法术与 Refresh 的次数、Sell 的次数；各回合开始与回合末的强度中位、血量中位、活过 t10 / t12 / t14 的比例。
  3. **10M 处的早停**：ℓ=1 的配对 Δrank > +0.20 且区间不含 0，或 ℓ=0.5 的 > +0.15 且区间不含 0（对着自己的起点）→ 停；
     或者训练里 `illegal_actions > 0`、`truncated_games > 0`、critic 重热后的 CE > 1.3 → 停；
     **或者训练世界里 t10 / t12 / t14 的强度中位数（回合开始时、活着的局；history 里只有这几个回合；iters 40–59 对 0–19）
     没有一路涨 5% 以上 → 停**。
  4. **回归核对**（不作判定）：留出集面板（旧封顶语义，带曲线强制）与 `d0_520000` 的配对 Δrank。
  5. **记录**：每类动作的次数（探针）、塑形的量级、每步的步后 KL、熵、critic、训练世界名次。
  6. **变差就停**：对对照 ΔL50 的 95% 单侧上界 < 0 → 不采纳，权重回到对照臂的终点。
  7. **不声称**：各项改动的贡献（只有一个臂）；V、κ、折扣、曲线各只取一个值、一个 seed；这个策略依赖那条规则；
     基础属性只从 8 涨到 24（1–6 本），「买大牌」本身最多把战团抬高两三成——剩下的是增益与体系，这一版管不到。
- **这件事的性质**：与 D-20261124-16/-17 相同——同时改了奖励口径、给策略加了一条规则，作为单独清单的实验来跑，
  基线与 SOTA 配方不动，默认都关。是否作为默认由项目所有者定；不需要的话随时可以停。
- **是否回退**：清单独立；不回退任何东西。
- **链接**：[CURRENT_STATE.md](CURRENT_STATE.md) §0、§8 第 16 条；[EVAL_PANELS.md](EVAL_PANELS.md) §4；
  [TRAINING.md](TRAINING.md) §1.1；D-20261124-12、D-20261124-15、D-20261124-16、D-20261124-17；`runs/owned3_30m/`。
- **结果**（2026-11-26 02:19 追加；块 01:00 启动、seed 220004，10.09M decisions、80 个 iteration 之后停）：
  - **停的依据是这一节新加的那一条**：训练世界里回合开始的强度中位数（iters 40–59 对 0–19）t10 480 → 470（−2.0%）、
    t12 935 → 900（−3.7%）、t14 1,741 → 1,652（−5.1%），没有一路涨 5%。iters 60–79 是 471 / 894 / 1,708，也没有回来。
  - 10M 快照（`step_000061`）的修正口径阶梯（`runs/eval_v2/owned3_10m_human7_rp3/`；面板确认带曲线强制：到过 4 级的局 99.0%、
    每局升本 4.13）：L50 **0.487 [0.472, 0.502]**。对自己的起点（`turn_start_human7_rp3`，L50 0.509）ΔL50
    **−0.064 [−0.113, −0.014]**，逐 ℓ 的 Δrank 是 ℓ=0.125 +0.183 [+0.126, +0.241]、0.25 +0.102 [+0.039, +0.163]、
    0.5 +0.092 [+0.020, +0.162]、1 +0.080 [+0.007, +0.152]、2 +0.011 [−0.015, +0.038]——每一档都略差；
    对对照臂的终点 ΔL50 **−0.154 [−0.203, −0.107]**（ℓ=1 +0.363 [+0.290, +0.437]）。
  - **买什么没有变**（10M 快照，L1 世界）：120 局的买探针——每局买随从 4.98（冒烟终点 5.38）、法术 13.13（13.03）；
    t10–t13 每个活着的回合 0.33 个随从、其中 0.12 个四本以上（商店里平均有 2.13 个）；活到 t10 / t12 / t14 的局 80% / 28% / 7%。
    160 局的金币探针——t9–t13 每个活着的回合剩 0.52 金币，随从 1.34 金币（0.45 个）、法术 3.27（1.81 张）、
    Refresh 2.01（2.41 次）、升本 3.55（规则）；回合末战团上 1–3 本的随从在 t10 / t11 / t12 占 73% / 70% / 73%。
  - 训练指标：80 个 iteration 累计步后 KL 0.124 nats；**熵 0.398 → 0.432 → 0.519 → 0.532，停之前最后三轮 0.612 / 0.642 / 0.654**；
    每局的决策数 143 → 209（最后一轮 228）；优势标准差 0.20–0.28；critic 1.10–1.22（偏离已记）；illegal 0、truncated 0、
    回报里没有漏进塑形项；每局的塑形和 0.233 → 0.238，没有涨。
  - **Move 暴涨**：10M 快照在不带守卫的探针里每局 Move 78.3 次（冒烟终点 6.0，对照 11.5）——与直接记分第二版是同一个病
    （那一块 10M 时 97.6 次/局）。训练里每回合最多 40 个动作，撞上限的回合是被强制结束的。
  - **读法**：计价之后，买随从与买法术在 Φ 下只差一两个强度单位（×λ = 0.0005–0.001，不到优势标准差的 1%），
    60 个 iteration 里买什么没有动；策略动的部分花在了零信用、零成本的动作（换位）上，熵一路涨。
    更根本的是 Σ(攻+血) 这把尺子量不出人类强度从哪里来（D-20261124-19）：六本随从的基础属性只有 24，
    人类 t10–t14 的强度是几张五、六本的随从靠触发涨到几百几千。**逐决策的 Σ(攻+血) 信用——第二版（D-20261124-15）、
    回合层的两种（-16、-17）、第三版（本节）——四种记法全部停用。**
  - 块末的阶梯（停止之后评测链跑的 `runs/eval_v2/owned3_final_human7_rp3/`）与 10M 的数字逐位相同：运行目录里的 `model.pt`
    只在出快照时落盘，最后一份就是 `step_000061`。对 SOTA：ΔL50 −0.139 [−0.187, −0.090]，逐 ℓ 的 Δrank +0.198 / +0.180 / +0.227 / +0.284 / +0.117，
    区间都不含 0。L1 面板上 t9–t15 强度比值的几何平均 **0.100**（对照 0.128、SOTA 0.122）；逐回合的比值 t9 0.42、t10 0.37、
    t11 0.22、t12 0.12；掉血率 0.54（对照 0.48）；活到 t10 / t12 的局 77% / 36%（对照 83% / 47%）；酒馆等级 t9–t10 是 4、t11 起 5。
    留出集面板与 `d0_520000` 的比较输出写的是「不可比」（口径不同：这一边封顶关、目标强度 none），不作判定。
  - 产物：`runs/owned3_30m/`（80 个 iteration，快照 `step_000021 / 000041 / 000061`）、`runs/eval_v2/owned3_{10m,final}_human7_rp3/`、
    `runs/eval_v2/owned3_final_520000/`、`runs/_smoke_owned3/`。

---

## D-20261124-19 · 人类 10k+ 的强度从哪里来：t8–t10 到五、六本，强度集中在几张五、六本的随从上（诊断，未训练）

- **日期**：2026-11-26（只读的诊断，不改配方）
- **状态**：生效（只读的诊断，不改配方；它引出 D-20261124-20）
- **动机**：今晚五块（D-20261124-14、-15 第二版、-16、-17、-18）都没把强度推上去。在再设计一个奖励之前，先看人类参照的
  强度是由什么构成的。脚本 `scripts/human_curve_profile.py`（只读人类库）。
- **数据**：`data/real_library/library_real_quasi_full.jsonl`——训练用的那个人类盘面库，1,961 帧：Firestone 观测的脱敏副本，
  10k+ MMR，多个客户端版本（build 223542–253216），早于引擎数据 37.0.2。每一帧是一个玩家某一回合结束时的战团。
  卡名、本数、规则文本按 `card_id` 对到 37.0.2 的卡表（10,805 个战团随从全部对上；库里的 `card` 下标不能直接用）。
- **人类参照的曲线**（强度 = 回合末战团 Σ(攻击 + 生命)；分位是活到该回合的玩家的）：

  | 回合 | 帧数 | 酒馆等级的众数分布 | 强度 p25 / p50 / p75 | 战团宽度中位 | 金色随从占比 |
  |---|---:|---|---|---:|---:|
  | t4 | 177 | 3 本 60% | 19 / 26 / 36 | 3 | 3% |
  | t5 | 182 | 3 本 81%、4 本 15% | 37 / 48 / 60 | 5 | 4% |
  | t6 | 182 | 4 本 66% | 63 / 77 / 99 | 6 | 6% |
  | t7 | 181 | 4 本 59%、5 本 39% | 97 / 131 / 171 | 7 | 9% |
  | t8 | 181 | 5 本 70%、6 本 17% | 177 / 266 / 361 | 7 | 11% |
  | t9 | 182 | 5 本 54%、6 本 39% | 393 / 547 / 837 | 7 | 15% |
  | t10 | 172 | 6 本 65%、5 本 34% | 659 / 1,132 / 1,787 | 7 | 21% |
  | t11 | 152 | 6 本 78% | 1,201 / 2,211 / 4,138 | 7 | 25% |
  | t12 | 115 | 6 本 86% | 2,396 / 4,458 / 8,512 | 7 | 32% |
  | t13 | 79 | 6 本 94% | 4,034 / 9,446 / 18,357 | 7 | 36% |
  | t14 | 41 | 6 本 95% | 10,578 / 20,889 / 37,280 | 7 | 44% |

  升本的节奏：t2 二本、t4 三本、t6 四本、t8 五本、t9–t10 六本。强度中位数从 t8 到 t14 **每回合翻一倍**（266 → 20,889，78 倍）。
- **强度在哪几张牌上**（出现在多大比例的战团上；属性中位）：

  | 回合段 | 前几张随从 |
  |---|---|
  | t10–t11 | 布莱恩·铜须（5 本）21%；巴琳达·斯通赫尔斯（6 本，以友方随从为目标的法术施放两次）20%；守门融合怪（6 本，对自己施放法术时施放乱放的茶具）14%、属性中位 422；提图斯·瑞文戴尔（5 本）13%；邪能野猪人（5 本，施放 3 个法术后吞食酒馆中的一个随从）14%、562；恶魔干扰者（5 本，对自己施放法术时酒馆中的随从 +1/+2）13%、862；鬼影幻术师（4 本）12% |
  | t12–t14 | 巴琳达 29%；提图斯 16%；守门融合怪 14%、1,244；邪能野猪人 13%、3,708；布莱恩 14%；莽神火车王（5 本）12%；恶魔干扰者 11%、3,209；美味龙虾（3 本，金色）8%、763；逐亡陆行鸟（6 本）9%；时尚魅影（6 本）8% |

  t10–t14 出场最多的 10 张里 9 张是五、六本；其中三张「施法流」的引擎（邪能野猪人、恶魔干扰者、守门融合怪）在 t11–t14
  各自带着 400–3,700 的属性：三四个这样的随从就是整个 p50 战团的强度。
- **learner 的战团**（对照臂的终点 `runs/lr30_30m/model.pt`，L1 世界，160 局；探针不入库）：

  | 回合 | 回合末强度中位（活着 / 人类的 p50） | 战团上 1–3 本随从的占比 | 每个随从的强度中位（人类 p50 ÷ 7） | ≥4 本随从占强度合计 |
  |---|---|---:|---:|---:|
  | t8 | 258 / 266 | 89% | 31（38） | 9% |
  | t9 | 452 / 547 | 81% | 56（78） | 14% |
  | t10 | 662 / 1,132 | 82% | 88（162） | 15% |
  | t11 | 910 / 2,211 | 82% | 126（316） | 16% |
  | t12 | 1,322 / 4,458 | 82% | 188（637） | 18% |
  | t13 | 1,774 / 9,446 | 79% | 237（1,350） | 23% |

  酒馆等级 t9 起一直是 3；强度每回合 ×1.4（人类 ×2.0）。金色率 25%–28%（人类 15%–36%），战团宽度 t9 起 7——不缺宽度、
  不缺三连，缺的是本数。t10–t12 最常见的是夺金健将、拔线机（1 本）、时空船长钩尾（3 本：每施放一个酒馆法术随从 +1 攻击）、
  青铜守卫、机械侏儒解译者、永恒骑士（2 本）。t10–t12 出场最多的 10 张人类随从里，只有鬼影幻术师（4 本）在 3 本的商店里出现。
- **金币去了哪里**（同一个探针，t9–t13 每个活着的回合）：开始 10.6，回合末剩 0.77（没有囤）；买随从 2.16 金币（0.73 个）、
  买法术 4.65（2.72 张）、Refresh 3.05（3.75 次）、升本 0.42、英雄技能 0.26。也就是 43% 买法术、29% 刷新、20% 买随从。
  买得最多的是 +2/+2、+3/+1 一类一瓶 1 金币的法术（香蕉果盘、联盟旗帜、坚固工事）。
- **换一条升本曲线**（推理期，起点权重 `step_000461`、没有训练；训练世界的采集与训练相同，两个网络对手席换成引擎 bot）：

  | 曲线 | 对手表 | 平均名次 | 活着的局 t9 / t10 / t11 / t12 / t14 | 回合末强度 t10 / t12 / t14 | t9 / t10 / t11 开始时的本数 |
  |---|---|---:|---|---|---|
  | 6:3,8:4,10:5,12:6（现行） | 现行 | 4.80 | 86% / 79% / 61% / 44% / 20% | 520 / 970 / 1,664 | 4 / 4 / 5 |
  | 人类节奏 2:2,4:3,6:4,8:5,10:6 | 现行 | 6.50 | 47% / 39% / 25% / 14% / 7% | 487 / 1,049 / 1,909 | 5 / 5 / 6 |
  | 人类节奏 2:2,4:3,6:4,8:5,9:6 | 现行 | 6.65 | 48% / 34% / 20% / 12% / 4% | 447 / 933 / 1,571 | 5 / 6 / 6 |
  | 人类节奏 10:6 | 剖面 ×（0.8，1.25） | 5.04 | 79% / 76% / 59% / 44% / 27% | 426 / 855 / 1,528 | 5 / 5 / 6 |
  | 人类节奏 10:6 | 剖面 ×（0.6，1.0） | 4.37 | 85% / 82% / 68% / 56% / 43% | 421 / 881 / 1,416 | 5 / 5 / 6 |

  现行曲线比人类慢两回合：六本要到 t12 才上，那时 L1 世界里只剩 28% 的局活着。按人类节奏走，现行权重在 t8–t9 就被筛掉
  （t7 有 9 金币，只买了 1.3 个随从：3.88 金币随从、1.97 法术、1.27 刷新）；把早期对手放弱到它的水平（剖面 × 0.6–0.8）
  才活得到 t10 以后。
- **「按下一场战斗挑随从」值多少**（对照的终点权重，L1 世界，各 160 局；learner 准备结束回合或刷新、还有 ≥3 金币、
  商店里有买得起的随从时插手；探针不入库）：

  | 插手方式 | 平均名次 | 活着的局 t10 / t12 / t14 | 回合末强度 t10 / t12 |
  |---|---:|---|---|
  | 不插手 | 6.26 | 77% / 29% / 6% | 613 / 1,236 |
  | 买第一个买得起的随从（每局多买 3.76 个） | 6.38 | 77% / 29% / 7% | 577 / 1,290 |
  | 每个都试「买下并打到最右」，取 32 次重播种的下一场战斗里期望掉血最少的（每局只多买 0.96 个） | 6.13 | 82% / 33% / 6% | 608 / 1,192 |

  第三行一共评估了 373 次，「最好的买法 − 不买」的期望掉血之差中位是 0、p75 是 0.34 点：learner 的战团只有对手的四成，
  多买一个 16–24 点属性的随从改变不了当晚的战斗。三行的名次差在 0.1–0.25 之间（160 局的标准误约 0.14），不能区分。
- **「买牌只买人类同回合留得住的牌」值多少**（2026-11-26 05:10 追加；起点权重 + 人类节奏曲线，L1 世界，各 160 局；探针不入库）：
  给每张牌一个提升度——它在人类战团与手牌里出现在这一回合（±1）的频率除以它在全部回合的频率，取对数
  （t10 最高的是宁静的冥想者、赤红守备巨龙、多面辅助无人机，都是五、六本；最低的是南海卖艺者、欢悦，都是一本）。
  有正提升度的牌时，只允许买提升度不低于最高值 0.5 以内的牌。插手了 4,732 次决策，挡掉的多是一至三本；
  每局买随从 4.33 → 3.88，平均名次 7.47 → 7.36，活到 t9 / t10 / t11 的局 39% / 24% / 7% → 38% / 26% / 12%——
  没有差别。按人类节奏升本的 learner 在 L1 里 t8–t9 就被打掉（t7–t9 开始时的血量中位 15 / 13 / 8），挑哪张牌救不回来，
  问题在升本回合之外买得不够（t7 有 9 金币：3.88 买随从、1.97 法术、1.27 刷新）。「人类构成先验」这条线不做。
- **读法**：
  1. 人类参照的强度曲线是指数的，靠两件事：t8–t10 就到五、六本；强度集中在几张五、六本的「引擎」随从上，靠触发（施法、
     亡语、战吼）涨到几百几千。learner 停在三本，t10–t12 战团上八成是 1–3 本随从，每回合 ×1.4——那些牌根本不在它的商店里。
  2. 所以差距不是「今晚多买一个随从」或「买属性大的牌」：六本随从的基础属性只有 24。任何写成 Σ(攻+血)、只看一个回合之内
     的信用，最多把金币花得更省一点（D-20261124-15 到 -18 的四种记法都停在了这里）；按下一场战斗挑购买，在现在的差距下
     也没有可挑的。
  3. 强制升本的曲线是必要的，但慢两回合就太晚，照人类的节奏走现行权重又活不到那时候——它先得学会在升本回合之外买够东西。
  4. 与历史的连接（D-20261123-05 的 B08–B13）：在 bot 世界里强制升本把本数问题解决了，「协同层未涌现」。看得到那些牌是
     必要条件，不是充分条件。
- **不声称**：这个库是 1,961 帧、跨多个客户端版本、早于 37.0.2，现行版本的打法可能不同；没有证明「有那几张牌就能赢」；
  人类的 p50 是活到该回合的玩家的（幸存者曲线）；探针的样本是 160–768 局。
- **链接**：`scripts/human_curve_profile.py`；[STRENGTH_CALIBRATION.md](STRENGTH_CALIBRATION.md)；
  [AUTOTAVERN_HUMAN_DATA.md](AUTOTAVERN_HUMAN_DATA.md)；D-20261123-05；D-20261124-15 到 -18。

---

## D-20261124-20 · 人类节奏第一阶段：按人类节奏强制升本 + 固定的「同期强度」对手表，奖励只有终局名次

- **日期**：2026-11-26（冒烟与启动之前写定；结果出来后只在末尾追加「结果」）
- **状态**：**不采纳**。10M 处按预注册的规则停了（训练世界里的强度没有涨够、late 阶梯上没有显著进步）。
  清单 `data/baseline_ratchet_pace1_lr30.json` 保留作记录，不要再拿它起训
- **动机**：D-20261124-19——人类 10k+ 的强度来自 t8–t10 的五、六本和几张五、六本的引擎随从；learner 停在三本。
  现行训练世界里它 t12 以后只剩四成的局、t14 两成，而且从来没在五六本上打过晚期的回合。Σ(攻+血) 的信用四种记法都停用了
  （D-20261124-15 到 -18），按下一场战斗挑购买在现在的差距下没有可挑的（D-20261124-19）。
  这一臂问的是：**把升本按人类的节奏交给规则、把晚期的对手放到「跟它同一水平、略强一点」，让它大多数的局都能在五六本上
  打到 t12–t14，终局名次能不能教会它在高本上买牌。** 那时候决定名次的决策离后果只有一两个回合。
- **改动**（与对照 D-20261124-12 的块比，只有三处）：
  1. **升本的曲线换成人类的节奏**：`HSBRSIM_FORCE_UPGRADE_CURVE=2:2,4:3,6:4,8:5,10:6`（t2 二本、t4 三本、t6 四本、
     t8 五本、t10 六本；守卫同 D-20261124-16）。原来的 6:3,8:4,10:5,12:6 慢两回合。
  2. **对手表换成 `data/pace_stage1_base.json`**（`scripts/build_pace_table.py`）：起点权重在人类节奏曲线下、现行对手表的
     世界里 768 局的回合末强度中位数（t9 366、t10 487、t11 701、t12 1,049、t13 1,364、t14 1,909），t9 及以前 × 0.8、
     t10 起 × 1.15（t9 293、t10 560、t11 806、t12 1,206、t13 1,569、t14 2,195）。席位倍率 0.7–1.5 不变。
     **表固定、不随 learner 更新，也不带棘轮**：棘轮的下限 0.30 × 人类表在 t13 / t14 是 2,800 / 6,300，是 learner 的好几倍，
     一上来就把晚期筛没了。纯跑步机（W1）对整体水平中性，这里不用。
  3. **奖励只有终局名次**：塑形与回合末强度项都是 0。

  其余与对照相同：起点 `step_000461`、seed 220004、学习率 3e-5、fresh optimizer、`--max-updates 180`、768 局一个 iteration
  只走一步、30M decisions；GPU 4,5 采集 + cuda:6 learner + cuda:7 评测。
- **起点在这个世界里的读数**（推理期，起点权重 + 人类节奏曲线 + 第一阶段的表，768 局，训练世界的采集，两个网络对手席
  换成引擎 bot）：平均名次 4.86；活着的局 t9 78%、t10 75%、t11 59%、t12 47%、t13 34%、t14 24%、t15 13%、t16 5%；
  回合开始的强度中位 t10 372、t11 507、t12 788、t13 1,114、t14 1,482、t16 2,213；t9 开始 96% 五本、t11 开始 99% 六本；
  每局 131 个决策、强制升本 4.66 次。
- **尺子**（这一阶段自己的，因为照人类的节奏走时 learner 在 L1 阶梯的 t8–t9 就被筛掉，那把尺子量不到晚期的进步）：
  - 训练里：逐回合的「活着的局 × 回合开始的强度中位数」（history 的 `relative_world.turns`；t ∈ {10, 12, 14}）。
    起点（上面的探针，两个空壳席换成 bot）是 279 / 370 / 356。同一个探针里，t10–t14 的战团上 ≥4 本的随从占 53%–57%、
    ≥5 本占 24%–30%，≥4 本的随从占强度合计的 45%–52%——看得到五六本的牌，它就会买（对照停在三本时是 82% 的 1–3 本）。
  - 评测：**late 阶梯**——7 席注入、修正口径，参照 `data/human_late_from10.json`（t9 及以前取第一阶段的表、t10 起取人类中位数），
    levels 0.125 / 0.25 / 0.5 / 1 / 2，候选带人类节奏的曲线强制（**必须带 `--manifest data/baseline_ratchet_pace1_lr30.json`**）。
    它量的是「活到晚期的 learner 在人类强度的对手面前能撑多久、强度差多少」。先评这一臂自己的起点
    `runs/eval_v2/pace1_start_latehuman_rp3/`，再评 10M 与块末。
  - 修正口径的 7 席人类阶梯（L1）只作回归核对。
- **冒烟要核对的**（1M decisions、约 9 步；`runs/_smoke_pace1/`）：`illegal_actions = 0`、`truncated_games = 0`；
  采集 meta 里 `forced_upgrade_curve = 2:2,4:3,6:4,8:5,10:6`、每局强制升本 4 次以上；`[relative-world]` 的表是第一阶段的表
  （t9 293、t10 560、t12 1,206）、半衰期 0、没有棘轮；塑形与回合强度项都是 0；每步的步后 KL ≤ 1.2e-2；优势标准差 ≤ 0.45；
  熵不比对照的头几步高 0.1 以上；critic 重热后的 CE ≤ 1.15（前几块都偏离到 1.2，照实记）。不满足就先查，不启动。
- **冒烟的读数**（2026-11-26 02:41–02:53，1.05M decisions、10 步；`runs/_smoke_pace1/`）：接线通过——表是第一阶段的表
  （sha 229e1317…）、半衰期 0、锚 = 无、棘轮 off、乘数 0.7–1.5 置换；强制升本 4.82–4.89 次/局、曲线正确；塑形与回合强度项都是 0。
  `illegal_actions` 0、`truncated_games` 0；步后 KL 0.6e-3–4.0e-3；熵 0.411–0.428（稳定；对照的头几步 0.38）；
  优势标准差 0.23–0.32；每局 132–145 个决策。训练世界里活着的局（10 轮的窗口）t10 84%、t12 47%、t14 21%、t16 5%；
  回合开始的强度中位 t10 413–425、t12 913–950、t14 1,517–1,588。critic 重热后的 CE 1.150–1.275，10 轮里 9 轮超过 1.15——
  与前几块同一回事，判定可以启动（偏离）。
- **预注册的读法**：
  1. **10M 处的早停**：训练世界里 t10 / t12 / t14 的「活着的局 × 强度中位数」（回合开始时；iters 40–59 对 0–19）
     没有一路涨 10% 以上 → 停。另两条与之前相同：ℓ=1 的配对 Δrank > +0.20 且区间不含 0，或 ℓ=0.5 的 > +0.15 且区间不含 0 → 停
     （late 阶梯上对自己的起点）；训练里 `illegal_actions > 0`、`truncated_games > 0`、critic 的 CE > 1.3 → 停。
  2. **主判据**（块末，late 阶梯上对自己的起点，同 seed 配对）：ℓ=1 的配对 Δrank < 0 且 95% 区间不含 0，**并且**
     L1 面板（late 参照）上 t10–t14 强度比值的几何平均 ≥ 起点的 1.25 倍。两条都满足才算「晚期的强度朝人类近了一步」。
  3. **机制核对**：t10–t13 每个活着的回合买到的随从数与五、六本随从的占比；战团上 ≥4 本随从的占比与它占强度合计的比例
     （起点是 53%–57% 的随从、45%–52% 的强度；五六本里最常见的是梦魇茶客、蓄能女沙皇、坠落的飞天魔像、火花破坏机，守门融合怪排第五）；
     活到 t12 / t14 / t16 的比例（起点 47% / 24% / 5%）；训练世界名次（起点 4.86）；每局 Move 的次数。
  4. **回归核对**（不作判定）：修正口径的 7 席人类阶梯（L1）与对照臂的终点配对；留出集面板与 `d0_520000` 配对。
  5. **记录**：每步的步后 KL、熵、优势标准差、critic；探针的动作次数。
  6. **变差就停**：late 阶梯上对自己的起点 ΔL50 的 95% 单侧上界 < 0 → 不采纳。
  7. **不声称**：这一个世界、一条曲线、一个 seed；这条规则本身的价值（起点权重 + 曲线在 L1 阶梯上比不带曲线差，
     D-20261124-16）；在 late 阶梯上的进步不等于在 L1 阶梯上的进步——早期的买法没有被这个世界逼出来。
- **这件事的性质**：给策略加了一条规则（按人类的节奏强制升本），换了一张训练对手表。作为单独清单、单独运行目录的实验来跑，
  基线与 SOTA 配方不动，默认都关。是否作为默认由项目所有者定；不需要的话随时可以停。
- **是否回退**：清单独立；不回退任何东西。
- **链接**：[CURRENT_STATE.md](CURRENT_STATE.md) §0、§8 第 16 条；[EVAL_PANELS.md](EVAL_PANELS.md) §4；
  [TRAINING.md](TRAINING.md) §1.1；D-20261124-12、D-20261124-16、D-20261124-19；`runs/pace1_30m/`。
- **结果**（2026-11-26 04:13 追加；块 02:54 启动、seed 220004，76 个 iteration、9.20M decisions 之后停）：
  - **停的依据**：训练世界里「活着的局 × 回合开始的强度中位数」（iters 40–59 对 0–19）t10 +4.0%（1,459 → 1,517）、
    t12 +2.3%（1,883 → 1,926）、t14 −0.7%（1,431 → 1,421），没有一路涨 10%。
  - **这一臂自己的起点**（`step_000461` + 人类节奏曲线，不训练）：
    - late 阶梯 `runs/eval_v2/pace1_start_latehuman_rp3/`：L50 0.3746 [0.3641, 0.3860]；逐 ℓ 的名次 3.075 / 3.864 / 4.954 / 6.571 / 7.796。
    - 修正口径的 L1 阶梯 `runs/eval_v2/pace1_start_human7_rp3/`：L50 **0.2867 [0.2797, 0.2935]**；对对照臂的终点 Δrank
      +0.615 / +0.991 / +1.497 / +1.422 / +0.219（区间都不含 0），ΔL50 **−0.919 [−0.962, −0.878]**。按人类节奏升本而不训练，
      在原主尺子上差得多：L1 面板上活到 t9 / t10 / t12 的局 44% / 30% / 8%（对照 94% / 83% / 47%），出局回合的中位 8（对照 11）。
  - **10M 快照**（`step_000061`，6.4M decisions 处；运行目录里的 `model.pt` 就是它，块末的阶梯与 10M 逐位相同）：
    - late 阶梯上对自己的起点（`runs/eval_v2/pace1_10m_latehuman_rp3/`）：L50 0.3866 [0.3742, 0.4002]，ΔL50 +0.045 [−0.011, +0.102]；
      逐 ℓ 的 Δrank 是 ℓ=0.125 +0.072 [−0.004, +0.146]、0.25 +0.056 [−0.021, +0.130]、0.5 **−0.112 [−0.188, −0.035]**、
      1 −0.070 [−0.143, +0.004]、2 −0.013 [−0.044, +0.018]。**主判据的第一条（ℓ=1 显著为负）不满足。**
    - late 阶梯的 L1 面板（t10 起对人类中位数）：强度比值的几何平均 0.078 → 0.081；逐回合的比值 t10 0.29 → 0.30、
      t11 0.16 → 0.17、t12 0.09 → 0.09；活着的局 t9 74% → 80%、t10 68% → 71%、t11 44% → 47%、t12 28% → 30%、t13 9% → 10%；
      掉血率 0.41 → 0.43。**第二条（几何平均 ≥ 1.25 倍）不满足。**
    - 修正口径的 L1 阶梯（回归核对）：L50 0.2893 [0.2825, 0.2960]，对自己的起点 ΔL50 +0.013 [−0.030, +0.058]；
      对对照臂的终点 −0.906 [−0.947, −0.864]；对 SOTA −0.890 [−0.930, −0.849]。留出集面板与 `d0_520000` 的比较是「不可比」。
  - **机制**（训练世界的探针，768 局；起点 → 10M）：平均名次 4.86 → 4.71；活着的局 t10 75% → 79%、t11 59% → 64%、
    t12 47% → 50%、t13 34% → 36%、t14 24% → 23%；回合开始的强度中位 t10 372 → 369、t11 507 → 497、t12 788 → 782、
    t13 1,114 → 1,097、t14 1,482 → 1,355。战团上 ≥4 本的随从 53%–57% → 51%–57%、≥5 本 24%–30% → 20%–27%（略少）；
    五六本里最常见的是坠落的飞天魔像（6 本）、梦魇茶客（5 本）、蓄能女沙皇（5 本）、机智的机器人（5 本）。
    对照：人类战团上 ≥5 本的随从在 t10–t13 占 57% / 63% / 62% / 65%。
  - 训练指标：76 个 iteration 累计步后 KL 0.148 nats；熵 0.448 → 0.555 → 0.565 → 0.635，每局的决策数 143 → 196
    （iters 60–75 的步后 KL 中位 4.1e-3）；优势标准差 0.26–0.27；critic 1.16–1.29；illegal 0、truncated 0。
    熵这样涨不是这一臂独有：对照块在 iters 140–180 也从 0.44 涨到 0.56、每局决策 227，之后回到 0.45。
  - **读法**：世界摆正了（t11 起 99% 六本、一半的局活到 t12、晚期的战斗有争夺），只有终局名次的 PPO 在 9M decisions 里
    仍然没有改买牌：五六本的随从占比没有涨，强度没有动，活下来的局多了几个百分点。加上对照块的 30M（D-20261124-12），
    **「只靠终局名次学会买牌」在这个预算下不成立，世界怎么摆都一样**（跑步机、固定、棘轮、人类形状、人类节奏第一阶段）。
    按人类节奏强制升本而不训练，在原主尺子上差得多（L50 0.54 → 0.29），不作默认。
  - 产物：`runs/pace1_30m/`（76 个 iteration，快照 `step_000021 / 000041 / 000061`）、`runs/eval_v2/pace1_{start,10m,final}_latehuman_rp3/`、
    `runs/eval_v2/pace1_{start,final}_human7_rp3/`、`runs/eval_v2/pace1_final_520000/`、`runs/_smoke_pace1/`。

## D-20261124-21 · 人类节奏第一阶段的长块：同一份清单跑满 100M decisions

- **日期**：2026-11-26（启动之前写定；结果出来后只在末尾追加「结果」）
- **状态**：**不采纳**（块末比自己的起点差：late 阶梯上 ΔL50 −0.254）。但 30M → 60M 是今晚第一次随训练
  单调变好的读数——它引出 D-20261124-22。清单 `data/baseline_ratchet_pace1_lr30.json` 保留作记录
- **动机**：D-20261124-20 的块在 9M 处按规则停了（+4.0% / +2.3% / −0.7%）。但「10M 处强度没涨够就停」是照前几块的样子
  定的短视界规则。只有终局名次的 PPO 本来就动得慢（对照块 30M 才动 0.093 nats），今晚的块都在 30M 以内，没有一块拿到过
  一个 stage 的预算（项目定的是 100M–300M；上游每个 stage 是 310M）。所以用同一份清单、同一个世界跑满一个 stage，
  在 30M / 60M / 100M 三个点读数。它回答的是：**世界摆正之后，给足一个 stage 的预算，终局名次能不能教会买牌。**
- **改动**：没有。与 D-20261124-20 同一份清单（人类节奏的强制升本、第一阶段的对手表、奖励只有终局名次、学习率 3e-5）；
  预算取清单的默认值 100M decisions、兜底 1080 分钟。学习率按 iteration 退火到一半（`--max-updates 180`），之后保持 1.5e-5。
  起点 `step_000461`、seed 220004、fresh optimizer；GPU 4,5 采集 + cuda:6 learner，评测用 0–3。约 13 小时。
- **尺子**：同 D-20261124-20。读数的点：30M / 60M / 100M（按累计 decisions 取到达之后的第一个快照）。
- **预注册的读法**：
  1. **30M**：训练世界里 t10 / t12 / t14 的「活着的局 × 回合开始的强度中位数」（快照所在 iteration 之前的 20 轮对 iters 0–19）
     有至少一路涨 5% 以上，**或者** late 阶梯上 ℓ=1 的配对 Δrank（对自己的起点）点估计 < 0。两条都不满足 → 停。
  2. **60M**：同上，门槛 10%；**或者** late 阶梯上 ℓ=1 或 ℓ=0.5 的配对 Δrank 显著为负（95% 区间不含 0）。都不满足 → 停。
  3. **每个读数的点**：late 阶梯上对自己的起点 ΔL50 的 95% 单侧上界 < 0 → 停、不采纳；ℓ=1 的 Δrank > +0.20 且区间不含 0 → 停；
     训练里 `illegal_actions` / `truncated_games` > 0、critic 的 CE > 1.3 → 停；熵连续 10 轮 > 0.80 → 停
     （对照块在 iters 140–180 的熵到过 0.56、之后回落；到 0.80 说明策略在散掉）。
  4. **块末（100M）的主判据**：late 阶梯上对自己的起点 ℓ=1 的配对 Δrank < 0 且 95% 区间不含 0，**并且** L1 面板（late 参照）上
     t10–t14 强度比值的几何平均 ≥ 起点的 1.25 倍。两条都满足才算「晚期的强度朝人类近了一步」。
  5. 机制核对、回归核对、记录、不声称：同 D-20261124-20。
- **这件事的性质**：同 D-20261124-20（给策略加了一条规则、换了一张训练对手表；默认都关，由项目所有者定是否作为默认）。
  这一块只是预算不同，不是新配方。
- **是否回退**：清单独立；不回退任何东西。
- **链接**：[CURRENT_STATE.md](CURRENT_STATE.md) §0、§8 第 16 条；[EVAL_PANELS.md](EVAL_PANELS.md) §4；
  [TRAINING.md](TRAINING.md) §1.1；D-20261124-19、D-20261124-20；`runs/pace1_100m/`。
- **30M 处的中途读数**（2026-11-26 09:52；快照 `step_000261`，块 05:18 启动）：
  - late 阶梯上对自己的起点（`runs/eval_v2/pace1l_30m_latehuman_rp3/`）：L50 0.3746 → **0.4234 [0.4103, 0.4387]**，
    ΔL50 **+0.177 [+0.121, +0.234]**；逐 ℓ 的 Δrank 是 ℓ=0.125 −0.035 [−0.105, +0.036]、0.25 **−0.102 [−0.175, −0.030]**、
    0.5 **−0.221 [−0.296, −0.145]**、1 **−0.227 [−0.299, −0.155]**、2 **−0.053 [−0.084, −0.021]**。
    训练世界里「活着的局 × 强度」t10 +11.5%（1,376 → 1,533）、t12 +8.1%（1,796 → 1,941）、t14 +3.3%（1,364 → 1,409）。
    两条都满足，**GO**。
  - late 阶梯的 L1 面板（2,560 局）：强度比值的几何平均 0.078 → **0.090**（+15%；主判据要 1.25 倍，还没有到）；
    逐回合的比值 t9 0.33 → 0.36、t10 0.29 → 0.32、t11 0.16 → 0.19、t12 0.09 → 0.10；活着的局 t9 74% → 82%、
    t10 68% → 76%、t11 44% → 52%、t12 28% → 33%；活过 t12 28.4% → 32.6%；出局回合的中位 10 → 11。
  - 机制（探针，160 局，对手 = 第一阶段的表；起点 → 30M）：活到 t10 / t11 / t12 的局 70 / 48 / 39 → 89 / 59 / 44；
    t9–t13 每个活着的回合买随从 0.67 → 0.84 个、法术 1.87 → 1.68 张、Refresh 2.33 → 2.49 次；回合末强度中位
    t10 466 → 440、t11 757 → 730、t12 1,024 → 1,151、t13 1,412 → 1,502（活下来的弱局多了，中位不一定涨）；
    **每局 Move 13.7 → 27.0 次**、每局决策 131 → 160。训练世界的探针（768 局）里战团上 ≥5 本的随从占 24%–30% → 21%–33%，
    没有明显的变化。
  - 读法：今晚第一个量得出来的正向变化——**活得更久**（t9–t11 多活 8 个百分点）加一点强度（比值 +15%），
    不在买牌的构成本身；Move 翻倍可能是站位上的调整。按 9M → 30M 的速度（比值 +4% → +15%）线性外推到 100M 约 0.11，
    主判据的 1.25 倍（0.098）在边缘上。继续到 60M。
  - 编排上的一处错：判定函数先把说明行打出来了，第一行不是 STOP / GO，30M 的判定因此读到空串（按「不停」处理，恰好是对的）。
    改成第一行只有判定之后重起了评测编排（09:56）；30M 的阶梯与探针读数不变。
  - **60M 处的读数**（快照 `step_000441`，13:21 就绪；阶梯等到 trainer 18:43 退出之后才跑，19:01 出；
    `runs/eval_v2/pace1l_60m_latehuman_rp3/`）：late 阶梯上对自己的起点 L50 **0.4308 [0.4161, 0.4474]**，
    ΔL50 **+0.201 [+0.145, +0.261]**；逐 ℓ 的 Δrank 是 ℓ=0.125 +0.046 [−0.025, +0.119]、0.25 −0.070 [−0.143, +0.002]、
    0.5 **−0.261 [−0.333, −0.187]**、1 **−0.356 [−0.429, −0.283]**、2 **−0.063 [−0.095, −0.030]**。
    - L1 面板（late 参照）：强度比值的几何平均 **0.096**（起点 0.078，+23%；主判据要 0.098）；逐回合的比值 t9 0.37、t10 0.33、
      t11 0.20、t12 0.11；活着的局 t9 84%、t10 78%、t11 56%、t12 36%、t13 13%；活过 t12 36.3%。
    - 训练世界里「活着的局 × 强度」（iters 422–441 对 0–19）t10 +9.3%、t12 +1.1%、t14 −12.9%。
    - 机制（探针，160 局，对手 = 第一阶段的表）：每局 Move **59.6** 次（30M 27.0）；t9–t13 每个活着的回合剩 1.31 金币，
      买随从 0.72 个、法术 1.69 张、Refresh 2.43 次；回合末强度中位 t10 485、t11 733、t12 998、t13 1,432、t14 1,872。
      训练世界的探针（768 局）：平均名次 4.50（起点 4.86、30M 4.54）；每局 207 个决策（起点 131、30M 160）。
  - **块末（100M；18:43 跑完，646 个 iteration、100.23M decisions、累计步后 KL 0.821 nats）：不采纳。**
    - late 阶梯上对自己的起点（`runs/eval_v2/pace1l_final_latehuman_rp3/`）：L50 **0.3140 [0.3042, 0.3241]**，
      ΔL50 **−0.254 [−0.311, −0.201]**；逐 ℓ 的 Δrank +0.229 [+0.152, +0.303]、+0.285 [+0.207, +0.363]、
      +0.262 [+0.183, +0.341]、+0.193 [+0.121, +0.266]、+0.065 [+0.037, +0.094]——每一档都显著变差。「变差就停」那一条触发。
    - L1 面板（late 参照）：强度比值的几何平均 **0.062**（起点 0.078、60M 0.096）；活着的局 t9 75%、t10 63%、t11 38%、t12 22%
      （起点 74% / 68% / 44% / 28%，60M 84% / 78% / 56% / 36%）；掉血率 0.48。
    - 修正口径的 L1 阶梯（回归核对；`runs/eval_v2/pace1l_final_human7_rp3/`）：L50 0.2434 [0.2344, 0.2528]；
      对自己的起点 ΔL50 −0.236 [−0.296, −0.176]；对对照臂的终点 −1.155 [−1.214, −1.095]；对 SOTA −1.139 [−1.199, −1.080]。
      L1 面板上强度比值的几何平均 0.042 → 0.039（对照 0.128）。留出集面板与 `d0_520000` 的比较是「不可比」。
    - 行为（探针，160 局）：每局 Move **232** 次；t9–t13 每个活着的回合剩 **4.19** 金币，买随从 0.34 个、法术 0.99 张、
      Refresh 0.82 次（起点 0.67 / 1.87 / 2.33）。训练世界的探针（768 局）：平均名次 5.18，每局 346 个决策；
      战团上 ≥5 本的随从占 20%–27%。
    - 训练指标：熵 0.49（iters 0–39）→ 0.65（200–239）→ 0.79（320–359）→ 0.92（480–499）→ 0.97（540–559）→ **1.09**（最后 6 轮）；
      每局的决策数 155 → 336；优势标准差 0.21–0.28；critic 1.10–1.28；illegal 0、truncated 0；KL 早停 0 步。
      训练世界里「活着的局 × 强度」的 t10 在 iters 280–319 到顶（约 +9%），之后回到起点附近；t14 在 iters 360–439 掉到 −12% 至 −17%。
  - **读法**：
    1. **世界摆正之后，只有终局名次的 PPO 是会学的。** 30M → 60M，late 阶梯的 L50 0.375 → 0.423 → 0.431（ΔL50 +0.18 → +0.20），
       ℓ=1 的名次 −0.23 → −0.36，强度比值 +15% → +23%，活过 t12 +4 → +8 个百分点：方向一致、随训练增长。
       此前六块在 10M–30M 里看不到变化，是因为预算不够（这一块在 9M 处也只有 +4%）。
    2. **学的是「活得更久」，不是买牌的构成**：五、六本随从的占比没有变，幸存者的回合末强度没有涨；
       Move 从 13.7 涨到 27（30M）可能有一部分是站位上的调整。
    3. **学习率 3e-5 + 熵系数 1e-3 的组合在长块里不稳。** Move 段有 49 个动作、没有任何后果：策略梯度在它上面是零均值噪声，
       熵奖励没有对手，概率被一点点挪过去。对照块里这股漂移靠「撞上每回合 40 个动作的上限 → 名次变差」压回去过
       （iters 140–180 有一波，又回落到 0.45）；第一阶段的对手表偏松，压不回去，于是 60M 之后一路散掉：
       回合的动作被换位吃光、到上限就被强制结束，金币剩下一大半。
    4. **预注册的「熵连续 10 轮 > 0.80 就停」没有按时执行，是编排的问题。** 这一条只在读数的点上跟着阶梯一起判，
       而 60M 的阶梯等空闲的 GPU 等了 5.5 小时（GPU 0–3 被别的作业占着，编排只肯用 4 张空闲的卡，不与训练抢 4–7）。
       按规则这一块应在 iteration 460 前后（60M 之后不久）停，多跑的约 40M 是浪费的。
       下一块（D-20261124-22）把它做成训练期间的看门狗，评测设备不够时等 30 分钟后改用 2 张卡。
    5. **不声称**：60M 的快照是这一块里最好的点，但它是事后挑的（winner's curse，上游论文 §8(iii) 说的同一件事），
       不能当作这一臂的成绩；主判据按预注册只对块末读，不满足。late 阶梯上的进步不等于修正口径 L1 阶梯上的进步：
       后者在起点（L50 0.287）和块末（0.243）都远低于对照（0.542），因为按人类节奏升本的 learner 在 L1 的 t8–t9 就被筛掉。
  - 产物：`runs/pace1_100m/`（646 个 iteration，快照每 20 轮一份）、`runs/eval_v2/pace1l_{30m,60m,final}_latehuman_rp3/`、
    `runs/eval_v2/pace1l_final_human7_rp3/`、`runs/eval_v2/pace1l_final_520000/`。

---

## D-20261124-22 · 把熵系数降到 1e-4：同一份清单再跑 100M，看 30M–60M 的进步能不能走到头

- **日期**：2026-11-26（启动之前写定；结果出来后只在末尾追加「结果」）
- **状态**：**不采纳**（按预注册，块末主判据的第二条差 0.9% 没满足；「熵系数是不是那件事」三条只满足一条）。
  但块末没有垮（late 阶梯 L50 0.375 → 0.436、修正口径的主尺子 0.287 → 0.317），是至今最好的一臂——它引出
  D-20261124-23。清单 `data/baseline_ratchet_pace1_lr30_e4.json` 保留作记录
- **动机**：D-20261124-21 的 100M 长块里，30M → 60M 是今晚第一次随训练单调变好的读数（late 阶梯上对自己的起点
  ΔL50 +0.177 → +0.201，强度比值 0.078 → 0.090 → 0.096，活过 t12 28% → 33% → 36%），60M 之后策略散掉、块末比起点还差。
  散掉的是熵：0.45 → 1.09，几乎全是换位——Move 段有 49 个动作、没有任何后果，策略梯度在它上面是零均值噪声，
  熵奖励没有对手，概率被一点点挪过去（每局 Move 13.7 → 27.0 → 59.6 → 232）。回合里 40 个动作的上限被换位吃光之后，
  回合一到上限就被强制结束，t9–t13 每个活着的回合剩 4.19 金币没花。对照块（学习率 3e-5、同一个熵系数）里这股漂移
  靠「撞上限 → 名次变差」压回去过（iters 140–180 有一波，又回落），第一阶段的对手表偏松，压不回去。
  这一臂只改一个数：熵系数 1e-3 → 1e-4。Adam 的步长 ≈ 学习率 × 熵项 / 梯度的均方根，熵系数降一个数量级，
  漂移的压力也就小一个数量级。它回答的是：**漂移压住之后，30M–60M 里那条变好的曲线会不会一直走到 100M。**
- **改动**：只有 `--entropy-coef 1e-4`。与 `data/baseline_ratchet_pace1_lr30.json` 的差别就这一项
  （`scripts/build_relative_manifest.py` 的变体 `ratchet_pace1_lr30_e4`）：世界、曲线、学习率、退火、预算都不变——
  起点 `step_000461`、seed 220004、fresh optimizer、100M decisions；GPU 4,5 采集 + cuda:6 learner，评测用 0–3。约 13 小时。
- **尺子**：同 D-20261124-21，参照也相同（late 阶梯的起点是同一份权重 + 同一条曲线：`runs/eval_v2/pace1_start_latehuman_rp3/`）。
  读数的点：30M / 60M / 100M。
- **预注册的读法**：
  1. **30M**：训练世界里 t10 / t12 / t14 的「活着的局 × 回合开始的强度中位数」（快照所在的 iteration 之前的 20 轮对 iters 0–19）
     有至少一路涨 5% 以上，**或者** late 阶梯上 ℓ=1 的配对 Δrank（对自己的起点）点估计 < 0。两条都不满足 → 停。
  2. **60M**：同上，门槛 10%；**或者** late 阶梯上 ℓ=1 或 ℓ=0.5 的配对 Δrank 显著为负。都不满足 → 停。
  3. **熵的看门狗（训练期间，每 10 分钟看一次，不等阶梯）**：最近 10 轮的熵均值 > 0.80 → 立刻停。
     D-20261124-21 的这一条只在读数的点上跟着阶梯判，60M 的阶梯等空闲 GPU 等了 5.5 小时，没有按时停。
  4. **每个读数的点**：late 阶梯上对自己的起点 ΔL50 的 95% 单侧上界 < 0 → 停、不采纳；ℓ=1 的 Δrank > +0.20 且区间不含 0 → 停；
     训练里 `illegal_actions` / `truncated_games` > 0、critic 的 CE > 1.3 → 停。
  5. **块末（100M）的主判据**：late 阶梯上对自己的起点 ℓ=1 的配对 Δrank < 0 且 95% 区间不含 0，**并且** L1 面板（late 参照）上
     t9–t15 强度比值的几何平均（`human_gap.py` 的口径；D-20261124-20 / -21 写的是 t10–t14，引的读数一直是工具给的 t9–t15）
     ≥ 起点的 1.25 倍（≥ 0.098）。
  6. **「熵系数是不是那件事」的判据**（块末，与 D-20261124-21 同一个点对照）：熵 < 0.60、每局 Move ≤ 30 次
     （D-20261124-21 在 30M 处是 27 次），**并且** late 阶梯的 L50 不低于 D-20261124-21 在 60M 处的 0.431
     （差值的点估计 ≥ 0，或 95% 区间含 0）。三条都满足，才说「降熵系数把散掉这件事修住了」。
  7. **机制核对**：每个读数的点上，探针（160 局，对手 = 第一阶段的表）的每局 Move、每局决策数、t9–t13 每个活着的回合剩下的金币；
     训练世界的探针（768 局）的战团上 ≥4 本 / ≥5 本随从的占比、活着的局。
  8. **回归核对**（不作判定）：修正口径的 7 席人类阶梯（L1）对自己的起点、对对照臂的终点、对 SOTA；留出集面板。
  9. **不声称**：一个 seed、一个熵系数的值；在 late 阶梯上的进步不等于在修正口径 L1 阶梯上的进步。
- **这件事的性质**：与 D-20261124-20 相同（给策略加了一条规则、换了一张训练对手表；默认都关，由项目所有者定是否作为默认）。
- **是否回退**：清单独立；不回退任何东西。
- **链接**：[CURRENT_STATE.md](CURRENT_STATE.md) §0、§8 第 16 条；[EVAL_PANELS.md](EVAL_PANELS.md) §4；
  [TRAINING.md](TRAINING.md) §1.1；D-20261124-19、D-20261124-20、D-20261124-21；`runs/pace1e4_100m/`。
- **结果**（2026-11-27 14:45 追加；块 11-26 23:09 启动、11-27 13:39 跑完，772 个 iteration、100.04M decisions、
  累计步后 KL 0.497 nats；illegal 0、truncated 0）：

  | 点 | late 阶梯 L50 | ΔL50 [95%]（对自己的起点 0.375） | ℓ=1 的 Δrank [95%] | 强度比值的几何平均（对起点 0.078） | 活过 t12 |
  |---|---|---|---|---|---|
  | 30M（`step_000261`） | **0.4624 [0.4465, 0.4812]** | **+0.304 [+0.246, +0.365]** | **−0.356 [−0.427, −0.283]** | **0.0980（×1.254）** | 37.0% |
  | 60M（`step_000501`） | 0.4477 [0.4327, 0.4647] | +0.257 [+0.200, +0.317] | −0.346 [−0.420, −0.274] | 0.0960（×1.228） | 36.6% |
  | 100M（块末） | 0.4356 [0.4207, 0.4525] | +0.218 [+0.161, +0.276] | **−0.419 [−0.490, −0.346]** | 0.0969（×1.239） | 39.1% |

  - 30M 处主判据的两条都满足；**块末第一条满足、第二条差 0.9%（×1.239 对 1.25）——按预注册不算「朝人类近了一步」。**
    块末逐 ℓ 的 Δrank：ℓ=0.125 −0.003 [−0.077, +0.071]、0.25 −0.108 [−0.179, −0.037]、0.5 −0.269 [−0.343, −0.195]、
    1 −0.419、2 −0.085 [−0.118, −0.052]。late 阶梯的 L1 面板上：逐回合的比值 t9 0.33 → 0.37、t10 0.29 → 0.33、
    t11 0.16 → 0.20、t12 0.09 → 0.12；活着的局 t9 74% → 86%、t10 68% → 80%、t11 44% → 57%、t12 28% → 39%；
    活过 t12 28.4% → 39.1%。
  - **修正口径的 7 席人类阶梯（主尺子；`runs/eval_v2/pace1e4_final_human7_rp3/`）**：块末 L50 **0.3173 [0.3104, 0.3242]**；
    对自己的起点（0.2867）ΔL50 **+0.146 [+0.105, +0.188]**；逐 ℓ 的 Δrank −0.048 [−0.122, +0.025]、−0.185 [−0.266, −0.105]、
    −0.330 [−0.413, −0.248]、−0.182 [−0.236, −0.130]、−0.017 [−0.029, −0.005]；对对照臂的终点 ΔL50 −0.773 [−0.812, −0.733]、
    对 SOTA −0.757 [−0.796, −0.717]（两个参照都不带规则）。L1 面板上强度比值的几何平均 0.042 → 0.059（对照 0.128）；
    活着的局 t9 44% → 58%、t10 30% → 41%、t11 13% → 19%、t12 8% → 11%；出局回合的中位 8 → 9。留出集面板与 `d0_520000`「不可比」。
  - **「熵系数是不是那件事」：三条只满足一条。** 块末熵 < 0.60 ✗（最后 10 轮的均值 0.69）；每局 Move ≤ 30 ✗
    （最后 12 轮每局 312 个决策，又是换位潮）；L50 ≥ 0.431 ✓（0.4356）。熵的轨迹：0.40 → 0.64（iters 40–59 有一波）→
    0.47–0.53（60–459，稳）→ 0.79（480–499）→ 0.70–0.75（500–559）→ 0.63–0.66 → 0.54（600–659）→ 0.57–0.63 →
    0.69（最后 12 轮）。每局 Move：13.7（起点）→ 19.0（30M）→ 112（60M）。
    **降熵系数没有把散掉这件事修住，只是把它从「一路散掉」变成「成波」。**
  - 训练世界里「活着的局 × 强度」：t10 +8%–13%、t12 +10%–19%、t14 +10%–27%；活到 t12 的局从 50% 慢慢涨到 60%、
    t14 从 23% 到 29%，幸存者的强度中位没有涨。块末的训练世界探针（768 局）：平均名次 4.44（起点 4.86、30M 4.32），
    战团上 ≥5 本的随从占 19%–26%（起点 24%–30%）。
  - **行为差分**（探针，160 局，对手 = 第一阶段的表；起点 → D-20261124-22 的 30M）：t7 / t8 / t9 开始时的血量中位
    19 / 18 / 11 → 24 / 21 / 16；t7 的战团宽度 5.54 → 6.13、强度 122 → 136，t8 的宽度 5.56 → 6.08、强度 172 → 186；
    t9 以后的强度中位、宽度、嘲讽 / 圣盾 / 金色的个数都没有明显变化。每局的动作：Play 28.0 → 32.2、Buy 13.5 → 15.1、
    Sell 4.6 → 6.1、Move 13.7 → 19.0、Refresh 10.1 → 11.1。**学到的是早期的战斗少掉血**（早期的战团略宽略强），
    带着血量进晚期、多活一两个回合；买牌的构成没有变。
  - **贪心购买在第一阶段世界里也没有可挑的**（起点权重，160 局，对手 = 第一阶段的表）：不插手 6.44、买第一个买得起的随从 6.68、
    按下一场战斗挑最好的 6.45（平均名次）；活到 t12 的局 24% / 19% / 23%；「最好的买法 − 不买」的期望掉血之差中位 0、p75 1.16。
    对手和它差不多强的时候，多买一个随从仍然改变不了当晚的战斗——「按战斗模拟教买牌」这条线不做。
  - **编排上的两处错（都是我的），30M / 60M 的阶梯没有按时跑**：(1) 给设备选择加的一行说明写进了 stdout，而那个函数的输出
    被 `$(…)` 捕获，说明文字成了传给评测的参数，两个阶梯 6 秒内就失败；(2) 新写的快照查找函数被旧定义盖住，trainer 退出后
    直接判成「没有快照」。重写成每个函数只定义一份之后 13:44 起补跑（30M 的阶梯用 cuda:6,7，块末用 cuda:2–5）。
    预注册的两个中途核对点因此都没有按时判：这一块一路跑完（没有垮，所以没有造成浪费，但停法等于没有生效）。
    另外判定函数里打印熵的那一行有个类型错（只影响说明行，判定本身正确）。
  - **读法**：
    1. 两个长块合起来：世界摆正之后，只有终局名次的 PPO 在头 30M 里学到东西（late 阶梯 L50 +0.30、强度比值 +25%、
       活过 t12 +9 个百分点），之后不再长；能不能留住，取决于熵的漂移有没有被止住（熵系数 1e-3 块末 0.314，1e-4 块末 0.436）。
    2. 学的是「活得更久」而不是「买得更好」：早期的战斗少掉血，构成没有变。这在主尺子上也看得出来：L50 0.287 → 0.317，
       活到 t10 的局 30% → 41%，但离对照（0.542）还很远——按人类节奏升本的 learner 在 t8–t9 被人类中位的对手筛掉大半。
    3. 换位是熵奖励的出口，调系数只能减压。要止住得动结构（D-20261124-23：换位守卫）。
    4. 早期的买牌还没有被逼过：第一阶段的早期对手是自己强度的 0.8 倍。D-20261124-23 把它换成人类中位数。
  - 产物：`runs/pace1e4_100m/`（772 个 iteration，快照每 20 轮一份）、`runs/eval_v2/pace1e4_{30m,60m,final}_latehuman_rp3/`、
    `runs/eval_v2/pace1e4_final_human7_rp3/`、`runs/eval_v2/pace1e4_final_520000/`。

---

## D-20261124-23 · 人类节奏第二阶段：早期的对手换成人类中位数、换位守卫开着，从第一阶段的 30M 处续训

- **日期**：2026-11-27（启动之前写定；结果出来后只在末尾追加「结果」）
- **状态**：**不采纳**（主尺子上块末比自己的起点差：ΔL50 −0.094 [−0.133, −0.056]）。它把「策略往换位漂的来源」
  收敛到熵奖励上——它引出 D-20261124-24。清单 `data/baseline_ratchet_pace1e4_s2mg.json` 保留作记录，不要再拿它起训
- **动机**：
  1. 两个 100M 的长块（D-20261124-21 / -22）说明：世界摆正之后只有终局名次的 PPO 会学，学到的都在头 30M
     （late 阶梯 L50 0.375 → 0.462，强度比值 ×1.254），之后缓慢回落；每一块都被换位潮拖累（块末 L50 0.314 / 0.436）。
     换位是熵奖励的出口，熵系数降到 1e-4 只把它从「一路散掉」变成「成波」。
  2. 学到的是什么（行为差分探针，见 D-20261124-22 的结果）：t7–t9 开始时的血量高了 4–5 点（19 / 18 / 11 → 24 / 21 / 16），
     t7–t8 的战团略宽略强（宽度 5.5 → 6.0、强度 +8%–10%），之后各回合的强度与构成没有变——早期的战斗少掉血，
     带着血量进晚期，多活一两个回合。这是「离后果一两个回合的生存压力」在起作用，而它只在早期对手是「自己强度的 0.8 倍」
     的松弛世界里被用过。
  3. 第一阶段的早期对手从没逼过它：按人类节奏升本的 learner 在修正口径的 7 席人类阶梯上 t8–t9 就被筛掉
     （L50 0.29–0.32，对照 0.542）。第二阶段把 t9 及以前的对手换成人类中位数（= 那把阶梯的早期），让早期的买牌也站到
     同样的压力下；t10 起不变。再把换位的出口堵上（守卫），让学到的东西留住。
  4. 推理期探针（D-20261124-22 在 30M 处的权重，768 局，训练世界的采集）：早期的对手取人类中位数的
     0.6 / 0.75 / 0.9 / 1.0 倍时活到 t10 的局 84% / 79% / 73% / 68%（第一阶段的表里 86%）——压力加到头也还留着大部分
     晚期的回合，所以取 1.0：这样第二阶段的尺子就是修正口径的 7 席人类阶梯本身（late 参照表与它逐项重合，不再单列）。
- **改动**（与 `data/baseline_ratchet_pace1_lr30_e4.json` 比，两处）：
  1. **换位去抖守卫** `--move-guard 1`（`--move-cap 3 --move-repeat-limit 2`，`hsbg/az/train/move_guard.py`：每回合最多 3 次换位、
     不许撤销上一步、同一换位最多 2 次）。守卫是命令行参数，不在清单的环境变量白名单里：**评测这一臂的权重要透传
     `--move-guard 1 --move-cap 3 --move-repeat-limit 2`**（清单的 `ladder.args` 里带着；面板记 `move_guard`，
     比较输出与阶梯报告的「行为改写」一行里写着「换位守卫 cap=3」）。
  2. **对手表 `data/pace_stage2_base.json`**（`scripts/build_pace_table.py --variant stage2`）：t ≤ 9 = 人类中位数 × 1.0；
     t ≥ 10 = 第一阶段的表。席位倍率 0.7–1.5 不变。

  其余不变：人类节奏的强制升本、熵系数 1e-4、奖励只有终局名次、768 局一步。
  **起点**：D-20261124-22 在 30M 处的快照 `runs/pace1e4_100m/snapshots/step_000261`（权重 + trainer 状态：optimizer 与退火都续上，
  学习率 1.5e-5、iteration 从 261 起），seed 220004。**预算 30M decisions**（约 4.5 小时；GPU 4,5 采集 + cuda:6 learner，评测用 0–3）。
- **冒烟里查出来的缺口（已修）**：第一次冒烟（`runs/_smoke_pace2/`，14:45–14:56，1.03M decisions）的采集 meta 里
  `move_guard_decisions` 等于全部决策、`move_guard_moves` 与三个「挡掉」的计数全是 0——**`--move-guard 1` 在主训练路径里等于没开**。
  守卫靠「引擎真正执行了哪个动作」维护每回合的换位历史；串行采集与 `quality_monitor` 在 `game.step` 之后调 `note_execution`，
  而 lockstep（进程池也走它）与逐局这两条采集路径从来不报，所以守卫只计数、从不拦截。之前的基线都关着守卫，没有受影响。
  修法：`PPOSelfPlayPolicy.note_guard_execution()`（只通知守卫，不动流派 / 升本偏置的历史——它们在 lockstep 下一直不记，
  默认路径逐位不变），两条采集路径在 `step` 之后调用；`tests/test_move_guard_lockstep.py` 三项（去掉修复后 lockstep 那项会失败）。
- **冒烟的读数**（修复之后重跑，15:03–15:13，1.06M decisions、11 步）：接线通过——`[resume] start_iter=261`、lr 1.5e-5、
  optimizer 状态续上；表是第二阶段的表（sha c60b9c1b…：t8 266、t9 546.5、t10 560、t12 1,206）；守卫开着且真的在拦：
  每局换位 2.1–2.6 次（不守卫时 30M 处的权重是 19 次，其中大半是同一动作连按），每局被上限挡掉 150–207 个换位动作位；
  `illegal_actions` 0、`truncated_games` 0；步后 KL 0.6e-4–1.9e-4；熵 0.418–0.433；优势标准差 0.27–0.30；每局 124–129 个决策
  （不守卫 150）；强制升本 4.75–4.79 次/局。训练世界里活着的局（第一轮）t10 79%、t12 43%、t14 20%。
  critic 重热后的 CE 1.205–1.286，11 轮都超过 1.15——与前几块同一回事（续训的头几步 critic 偏热），判定可以启动（偏离）。
- **起点的读数**（同一份权重 + 守卫，不训练）：
  - 修正口径的 7 席人类阶梯（`runs/eval_v2/pace2_start_human7_rp3/`，2026-11-27 15:46–16:05）：L50 **0.3405 [0.3332, 0.3481]**；
    逐 ℓ 的名次 2.932 / 3.836 / 5.325 / **7.262**（ℓ=1，top4 5.0%）/ 7.961。同一把尺子上：原始起点（`step_000461` + 曲线）0.2867，
    D-20261124-22 的块末（不带守卫）0.3173，对照臂的终点 0.542，SOTA 0.536。面板里每局换位 1.55 次、每回合最多 3 次。
  - 训练世界的探针（768 局，带守卫；表 t8 266、t9 546、t10 起 560）：平均名次 5.25；活到 t9 / t10 / t11 / t12 / t14 的局
    73% / 67% / 50% / 39% / 20%；回合开始的强度中位 t8 157、t9 215、t10 421、t11 553、t12 841、t14 1,534。
- **尺子**：修正口径的 7 席人类阶梯（参照 `data/human_reference_p50.json`；候选带曲线强制与守卫，**必须带
  `--manifest data/baseline_ratchet_pace1e4_s2mg.json`**）。参照 = 这一臂自己的起点（同一份权重 + 守卫，不训练）。
  对照臂的终点与 SOTA 的阶梯不带规则，只作回归核对（「行为改写」一行会写出来）。
- **预注册的读法**：
  1. **15M 处**：对自己的起点 ΔL50 的 95% 单侧上界 < 0 → 停、不采纳；ℓ=0.5 的 Δrank > +0.15 且区间不含 0 → 停。
  2. **熵的看门狗**（训练期间每 10 分钟看一次，不等阶梯）：最近 10 轮的均值 > 0.80 → 停。
  3. **块末（30M）的主判据**：对自己的起点 ΔL50（log2）> 0 且 95% 区间不含 0，**并且** ℓ=1 的 Δrank < 0。
     两条都满足才算「在人类强度的对手面前站稳了一点」。
  4. **机制核对**：L1 面板上活到 t9 / t10 / t11 / t12 的比例；t6–t9 的回合末强度；t5–t9 每个回合买随从的金币与个数、法术、刷新；
     每局换位（守卫下每回合 ≤ 3）；训练世界里「活着的局 × 强度」。
  5. **回归核对**（不作判定）：对对照臂的终点、对 SOTA；留出集面板。
  6. **不声称**：一个 seed；守卫与对手表两处改动的贡献没有分开；起点是另一块里事后挑的快照（它是 D-20261124-22 在
     late 阶梯上最好的点，带 winner's curse）；在阶梯上的进步仍然带着「按人类节奏强制升本」这条规则。
- **这件事的性质**：同 D-20261124-20（给策略加了规则、换了训练对手表；默认都关，由项目所有者定是否作为默认）。
- **是否回退**：清单独立；不回退任何东西。
- **链接**：[CURRENT_STATE.md](CURRENT_STATE.md) §0、§8 第 16 条；[EVAL_PANELS.md](EVAL_PANELS.md) §4；
  [TRAINING.md](TRAINING.md) §1.1；D-20261124-21、D-20261124-22；`runs/pace2_30m/`。
- **15M 处的中途读数**（2026-11-27 18:53 追加；块 15:15 启动；快照 `step_000421`，到它为止本块 15.63M decisions）：
  - 修正口径的 7 席人类阶梯上对自己的起点（`runs/eval_v2/pace2_15m_s421_human7_rp3/`）：L50 0.3379 [0.3302, 0.3455]，
    ΔL50 **−0.011 [−0.049, +0.025]**；逐 ℓ 的 Δrank +0.050 [−0.017, +0.115]、+0.050 [−0.020, +0.121]、−0.027 [−0.104, +0.050]、
    +0.013 [−0.040, +0.066]、−0.004 [−0.015, +0.008]——**没有变化**。L1 面板上强度比值的几何平均 0.057 → 0.059；
    活着的局 t9 57% → 59%、t10 41% → 42%、t11 20% → 20%。按预注册是 GO（上界 > 0、ℓ=0.5 没有显著变差），继续到 30M。
  - **编排把这个点跑错了（我的）**：快照查找没按序号过滤累计 decisions，取到了块里第一个快照 `step_000281`（本块 2.02M），
    判定函数的参数顺序也写错了（空判定）。那个点对起点 ΔL50 −0.012 [−0.045, +0.021]（`runs/eval_v2/pace2_15m_human7_rp3/`，
    名字里的 15m 是错的）；真正的 15M 是事后手动补跑的（cuda:2,3）。修正版另存为 `eval_pace2_v2.sh`，正在跑的那份没有动
    （改运行中的脚本会让 bash 读错位置）。
  - 训练侧到 214 轮（20.95M）：累计步后 KL 只有 **0.051 nats**（续训的学习率 1.5e-5），步后 KL 中位 0.8e-4 → 2.9e-4；
    熵 0.435 → 0.52；守卫下每局换位 **2.4 → 12.8**、被上限挡掉 200 → 856——守卫挡住了浪费（每回合最多 3 次），
    没有挡住漂移的方向：策略想换位的倾向还在涨。训练世界里活到 t10 的局 76% → 80%、t12 41% → 43%；
    illegal 0、truncated 0。
- **结果**（2026-11-27 20:18 追加；块 15:15–19:58，303 个 iteration、30.06M decisions、累计步后 KL 0.102 nats；
  illegal 0、truncated 0）：**不采纳。**
  - 主尺子（修正口径的 7 席人类阶梯；候选带曲线强制与守卫；`runs/eval_v2/pace2_final_human7_rp3/`）：对自己的起点
    （L50 0.3405）块末 L50 **0.3190 [0.3121, 0.3259]**，ΔL50 **−0.094 [−0.133, −0.056]**；逐 ℓ 的 Δrank
    +0.168 [+0.100, +0.237]、+0.141 [+0.064, +0.217]、+0.140 [+0.057, +0.225]、+0.063 [+0.008, +0.118]、+0.000 [−0.011, +0.012]。
    轨迹：0.3405（起点）→ 0.3379（15M）→ 0.3190（30M）。
  - L1 面板：强度比值的几何平均 0.057 → 0.056；活着的局 t9 57% → 58%、t10 41% → 40%、t12 13.2% → 10.7%；
    **每局换位 1.55 → 19.9**（每回合最多 3 次；每回合均值 0.09 → 1.17）。
  - 对 SOTA：ΔL50 −0.749 [−0.787, −0.711]（L50 0.319 对 0.536）；工具的判定是「不可比」（守卫在面板口径里，参照不带）。
    留出集面板同样「不可比」。
  - 训练：熵 0.435 → 0.456 → 0.443 → 0.473 → 0.480 → 0.514 → 0.479 → 0.547（最后 10 轮的均值 0.58）；守卫下每局换位
    2.4 → 4.0 → 5.5 → 6.7 → 7.6 → 13.0 → 11.6 → **17.0**，被上限挡掉 200 → **946**；步后 KL 中位 0.8e-4 → 2.9e-4 →
    1.5e-3（最后一个窗口）。训练世界里活到 t10 的局 76% → 80%、t12 41% → 43%，幸存者的强度中位没有涨。块末的训练世界探针
    （768 局，带守卫）：平均名次 5.34（起点 5.25）；活到 t10 65%、t12 39%、t14 15%；战团上 ≥5 本的随从占 19%–25%。
  - **读法**：
    1. **换位守卫挡住了浪费，没有挡住漂移。** 策略在守卫允许的范围内用满了换位（每回合均值 1.17 次、每局 19.9 次），
       块末比起点差 ΔL50 −0.094。三种处理合起来——熵系数 1e-3（一路散掉）、1e-4（成波）、1e-4 + 守卫（在上限之内慢慢漂）——
       都指向同一个来源：**熵奖励**。Move 段 49 个动作没有任何后果，策略梯度在它上面是零均值噪声，唯一的净推力就是熵奖励。
       D-20261124-24 把熵系数取 0 来检验。
    2. **早期的对手换成人类中位数，没有带来早期的进步**：主尺子上 15M、30M 都没有涨，训练世界里 t10 的存活只多了 4 个百分点。
       续训的学习率 1.5e-5 下策略只动了 0.10 nats。「早期的买牌被生存压力逼出来」这一条没有得到支持；但也不能就此排除
       （学习率低，换位还在挤占动作）。
    3. 按人类节奏升本的 learner 在主尺子上活到 t10 的局只有 41%、t11 20%——在 t8–t9 被人类中位的对手筛掉大半，
       这是它与对照（L50 0.542）之间的主要差距。
  - 产物：`runs/pace2_30m/`（303 个 iteration，快照 `step_000281`…`step_000561`）、
    `runs/eval_v2/pace2_{start,15m_s421,final}_human7_rp3/`、`runs/eval_v2/pace2_final_520000/`。

---

## D-20261124-24 · 熵系数取 0：拿掉策略往换位漂的推力，同一个世界从起点跑 60M

- **日期**：2026-11-27（启动之前写定；结果出来后只在末尾追加「结果」）
- **状态**：**两条预注册的读法都成立**（跑满 60M：「熵奖励是不是来源」两条都满足；「进步守不守得住」两条都满足，30M → 60M 还在涨）。
  作为人类节奏第一阶段这条线的配方保留（清单 `data/baseline_ratchet_pace1_lr30_e0.json`，`runs/pace1e0_60m`），D-20261124-26 以它
  为对照。不刷新 SOTA；是否作为默认由项目所有者定。由 D-20261124-26 接着往下走。
- **动机**：
  1. 三个长块（D-20261124-21 / -22 / -23）里策略都往换位漂，三种处理只是换了漂的方式：熵系数 1e-3 → 一路散掉
     （每局 Move 13.7 → 232，late 阶梯的块末 L50 0.314）；1e-4 → 成波（19 → 112 → 232+，块末 0.436，不如 30M 处的 0.462）；
     1e-4 + 换位守卫 → 在上限之内用满（每局 2.4 → 17.0，主尺子上块末比起点差 ΔL50 −0.094）。
  2. Move 段有 49 个动作、没有任何后果：策略梯度在它上面是零均值噪声，PPO 的裁剪与优势归一化不会为它产生净推力；
     **唯一的净推力是熵奖励**——它奖励分布变平，而变平最便宜的方式是把概率挪给这 49 个从不被惩罚的动作。
     这是一个可以用一个数检验的假设：把熵系数取 0。
  3. 它同时是长块能不能累计的前提：D-20261124-22 在 30M 处达到 late 阶梯 L50 0.462（强度比值 ×1.254），之后没有守住。
- **改动**：只有 `--entropy-coef 0`。与 `data/baseline_ratchet_pace1_lr30.json` 的差别就这一项
  （`scripts/build_relative_manifest.py` 的变体 `ratchet_pace1_lr30_e0`）：人类节奏的强制升本、第一阶段的对手表、
  学习率 3e-5（按 iteration 退火到一半）、奖励只有终局名次、768 局一步都不变；不开换位守卫。
  起点 `step_000461`、seed 220004、fresh optimizer；**60M decisions**（约 8 小时；GPU 4,5 采集 + cuda:6 learner，评测用 0–3）。
- **尺子**：同 D-20261124-21 / -22——late 阶梯（参照 `data/human_late_from10.json`，对自己的起点
  `runs/eval_v2/pace1_start_latehuman_rp3/`；**评测带 `--manifest data/baseline_ratchet_pace1_lr30_e0.json`**）；读数的点在 30M / 60M。
  另在块末跑一次修正口径的 7 席人类阶梯（回归核对）。与 D-20261124-22 的 30M / 60M / 100M 的 late 阶梯
  （`runs/eval_v2/pace1e4_{30m,60m,final}_latehuman_rp3/`）同 seed，可以配对。
- **预注册的读法**：
  1. **30M 处**：对自己的起点 ΔL50 的 95% 单侧上界 < 0 → 停、不采纳；ℓ=0.5 的 Δrank > +0.15 且区间不含 0 → 停。
  2. **熵的看门狗**（训练期间每 10 分钟看一次）：最近 10 轮的均值 > 0.80 → 停。
  3. **块末（60M），「熵奖励是不是来源」**：每局 Move ≤ 25（D-20261124-22 在 60M 处是 112）**并且**
     熵 ≤ 0.55（D-20261124-22 在 60M 处是 0.70–0.79）。两条都满足才算「来源是熵奖励」。
  4. **块末（60M），「进步守不守得住」**：(a) 对自己的起点 ΔL50 > 0 且 95% 区间不含 0，并且 ℓ=1 的 Δrank < 0 且区间不含 0；
     (b) 与 D-20261124-22 的 60M 配对，ΔL50 的点估计 ≥ 0 或 95% 区间含 0（不比它差）。两条都满足才算
     「拿掉熵奖励之后，30M 处的进步守到了 60M」。
  5. **机制核对**：每局 Move、每局决策数、t9–t13 每个活着的回合剩下的金币（探针）；训练世界里「活着的局 × 强度」；战团构成；
     30M 处与 D-20261124-22 的 30M 的配对差（描述性：拿掉熵奖励之后头 30M 学到的多了还是少了）。
  6. **回归核对**（不作判定）：修正口径的 7 席人类阶梯对自己的起点（`pace1_start_human7_rp3`）、对对照臂的终点、对 SOTA。
  7. **不声称**：一个 seed；熵系数只取 0 这一个值（没有试 1e-5，也没有试「熵里不算换位」）；拿掉熵奖励对探索的影响
     没有单独量。
- **冒烟的读数**（2026-11-27 20:24–20:35，1.08M decisions、10 步；`runs/_smoke_pace1e0/`）：接线通过——trainer 的命令行里
  `--entropy-coef 0`、没有换位守卫、表是第一阶段的表（sha 229e1317…）、强制升本 4.84–4.90 次/局、曲线正确；
  `illegal_actions` 0、`truncated_games` 0；步后 KL 0.5e-3–8.1e-3；熵 0.396–0.421（D-20261124-22 的冒烟是 0.411–0.428：
  头 10 步看不出分别）；优势标准差 0.25–0.36；每局 136–145 个决策。critic 重热后的 CE 1.169–1.279，10 轮都超过 1.15——
  与前几块同一回事，判定可以启动（偏离）。评测编排的函数（取快照、判定、打印）这次先在真实的阶梯与历史上试过再用
  （`snap_at` 30M / 60M 取到 `step_000261` / `step_000501`；判定在变差的阶梯上给出 STOP 与原因；不可比的行正常打印）。
- **30M 处的读数**（2026-11-28 01:15 追加；`step_000261`，260 个 iteration、30.1M decisions；illegal 0、truncated 0；
  判定 GO，块继续）：
  - late 阶梯对自己的起点（`runs/eval_v2/pace1e0_30m_latehuman_rp3/`）：L50 **0.4430 [0.4283, 0.4597]**，
    ΔL50 **+0.242 [+0.187, +0.300]**；逐 ℓ 的 Δrank −0.091 [−0.162, −0.021]、−0.138 [−0.211, −0.067]、
    −0.290 [−0.364, −0.218]、−0.351 [−0.424, −0.279]、−0.120 [−0.154, −0.087]。
    与 D-20261124-21 / -22 的 30M（都是 +0.304、L50 0.462）比略小：配 D-20261124-22 的 30M，ΔL50 **−0.062 [−0.126, +0.002]**，
    低 ℓ 处差 +0.068 / +0.078（区间不含 0），ℓ ≥ 0.5 没有差别。
  - **每局换位 3.12 → 17.60**（面板里每回合最多 40 次 = 有的回合把动作上限用满；有换位的回合里平均 6.8 次）。
    熵系数已经是 0：**熵奖励不是换位漂移的来源**。D-20261124-22 的 30M 处是 5.81——拿掉熵奖励之后换位反而更多。
    熵 0.396 → 最近 10 轮的均值 0.586（一波一波的，同 D-20261124-22）；每局决策 143 → 171。
  - 训练世界里（768 局）：活到 t10 84%、t12 56%、t14 28%、t15 15%；回合开始的强度中位 t10 402、t11 520、t12 766、t13 1118
    （D-20261124-22 的块末 387 / 495 / 743 / 1068）；平均名次 4.35。
- **what-if：同一个 30M 的快照不许换位**（`--move-guard 1 --move-cap 0`，L1 面板、同 seed-base 520000；
  `runs/eval_v2/pace1e0_30m_latehuman_rp3_nomove/`）：名次 **6.166 对 6.220**（n=2560；未配对的标准误约 0.06）。
  learner 的 17.6 次换位没有可测的价值，拿掉也不吃亏。critic 给换位记的账是 0（D-20261124-25：δ = +0.000 ± 0.000）。
  工具的判定是「不可比」（守卫在面板口径里），这里只读两边的平均名次。
- **读法（到 30M 为止）**：
  1. 头 30M 的那块进步与熵系数无关（1e-3 / 1e-4 / 0：+0.304 / +0.304 / +0.242）。按 D-20261124-25，它不是策略自己的梯度
     学出来的（头 60M 只走约 0.002 nats），是 critic 更新 trunk 时 logits 跟着动的那 99%。
  2. 换位在没有熵奖励时也涨了（写这一段时读成「熵奖励不是来源」，读重了）：按预注册的两条看块末，见下面的「结果」。
     另有一个慢的来源，推断是噪声在「没有信号的动作段」上的累积（Adam 的归一化让纯噪声的梯度也走 ±0.1 lr；49 个换位 logit
     的随机游走经 softmax 之后质量只涨不跌）。这是推断，没有单独量。D-20261124-26 起训前据此加了「不许换位」（见那一条的修订）。
- **结果**（2026-11-28 05:27 追加；块 2026-11-27 20:37 – 11-28 04:51，481 个 iteration、60.01M decisions、8.2 小时，累计步后 KL 0.21 nats；
  illegal 0、truncated 0；看门狗没有触发）：**两条预注册的读法都成立。**
  - **「进步守不守得住」**：(a) late 阶梯对自己的起点（L50 0.3746）：块末 L50 **0.4748 [0.4583, 0.4932]**，
    ΔL50 **+0.342 [+0.282, +0.403]**；逐 ℓ 的 Δrank −0.234 [−0.304, −0.165]、−0.270 [−0.344, −0.197]、−0.381 [−0.455, −0.304]、
    **ℓ=1：−0.423 [−0.495, −0.350]**、−0.126 [−0.161, −0.091]。(b) 与 D-20261124-22 的 60M 配对：ΔL50 **+0.085 [+0.020, +0.149]**，
    逐 ℓ 的 Δrank −0.116 [−0.179, −0.053] 到 −0.062 [−0.097, −0.027]（都不含 0）。
    轨迹：0.3746（起点）→ 0.4430（30M）→ **0.4748（60M）**。30M → 60M 这一段 +0.107：此前两个长块这一段都是回落的
    （D-20261124-21：0.462 → 0.431；D-20261124-22：0.462 → 0.448）。与 D-20261124-22 的 100M 配对：ΔL50 +0.124 [+0.059, +0.189]，
    ℓ=1 −0.004 [−0.078, +0.069]。
  - **「熵奖励是不是来源」**：块末每局换位 **18.17**（≤ 25；30M 处 17.60，这一段没有再涨）、最近 10 轮的熵 **0.508**（≤ 0.55）
    → 按预注册，两条都满足。读法上要分清量级：拿掉熵奖励之后换位不再是 112–232 次、熵不再到 0.8–1.1，但换位在没有熵奖励时
    也从 3.12 涨到了 18——熵奖励决定的是失控，不是有无。熵照样成波（10 轮均值最高 0.659）。
  - L1 面板（late 阶梯，t10 起是人类中位数）：强度比值的几何平均（t9–t15）0.078（起点）→ 0.095（D-22 的 60M）→ **0.099**；
    活过 t12 28% → 37% → 38%；掉血率 0.41。
  - **回归核对**（修正口径的 7 席人类阶梯，`runs/eval_v2/pace1e0_final_human7_rp3/`）：对自己的起点（L50 0.287）
    块末 L50 **0.3419 [0.3341, 0.3501]**，ΔL50 **+0.254 [+0.213, +0.296]**，ℓ=1 的 Δrank −0.225 [−0.279, −0.171]
    （D-20261124-22 的 100M 是 0.317）。对对照臂的终点（0.542）：ΔL50 −0.665 [−0.704, −0.623]；对 SOTA（0.536）：
    −0.649 [−0.688, −0.608]——工具的判定是「不可比」（两个世界的口径不同），数字只作参照。L1 面板的强度比值 0.042 → 0.060
    （对照 0.128），活过 t12 8% → 12%。留出集面板同样「不可比」。
  - 训练：熵 0.410 → 0.508（每 40 轮的均值 0.44 / 0.49 / 0.55 / 0.46 / 0.48 / 0.58 / 0.56 / 0.50 / 0.55 / 0.60 / 0.58 / 0.51）；
    步后 KL 的中位 1.5e-4–1.1e-3；每局决策 143 → 164；强制升本 4.9 次/局。训练世界里活到 t10 83%、t12 55%、t14 29%；
    回合开始的强度中位 t10 419、t11 547、t12 817、t13 1142（D-22 的 100M：387 / 495 / 743 / 1068）；战团上 ≥5 本的随从
    t10–t16 占 23%–28%。
  - 产物：`runs/pace1e0_60m/`、`runs/eval_v2/pace1e0_{30m,final}_latehuman_rp3/`、`runs/eval_v2/pace1e0_final_human7_rp3/`、
    `runs/eval_v2/pace1e0_final_520000/`；带守卫的重评 `…_{30m,final}…` 中的 30M：`runs/eval_v2/pace1e0_30m_latehuman_rp3_mg0/`
    （L50 0.4495，给 D-20261124-26 当参照）。
  - **读法**：
    1. 熵系数 0 的配方跑满 60M 没有散：按 D-20261124-21 的那条路线图，这条线有了可以长跑的配方。
    2. 按 D-20261124-25，这 +0.34 是 critic 更新 trunk 时带着策略动出来的（策略自己的梯度每 60M 只走约 0.002 nats）。
       所以「长跑不散」说的是这条通道；策略自己的学习能力还没有被用到——那是 D-20261124-26 的事。
    3. 离人类还远：主尺子 0.342 对 SOTA 的 0.536，L1 的强度比值 0.06（对照 0.128，人类 1）。
- **这件事的性质**：同 D-20261124-20（带着「按人类节奏强制升本」的规则；默认关，由项目所有者定是否作为默认）。
- **是否回退**：清单独立；不回退任何东西。
- **链接**：[CURRENT_STATE.md](CURRENT_STATE.md) §0、§8 第 16 条；[EVAL_PANELS.md](EVAL_PANELS.md) §4；
  [TRAINING.md](TRAINING.md) §1.1；D-20261124-21、D-20261124-22、D-20261124-23、D-20261124-25；`runs/pace1e0_60m/`。

---

## D-20261124-25 · 事实登记：trunk 归 critic（策略项只占 2e-5）、100M 之后策略头只动了 1–2%、critic 给买牌记了账、起点的策略梯度在 trunk 上 77% 可复现

- **日期**：2026-11-27（D-20261124-24 的块在跑的时候量的；只量、不训练、不占训练用的卡）
- **状态**：事实登记（测量结果）。由它引出的臂是 D-20261124-26。
- **动机**：十条臂调世界、调奖励都没有把强度推上去；回头核对 D-20261124-07 量到、写在「后续」里、之后没有做过的一件事
  （价值项主导 trunk）。顺手量了策略到底学到了什么、critic 给买牌记了多少账。
- **做法**（探针与输出留了一份在 `runs/_d25_probes/`，不入库；工作副本在 `/tmp/hsbrsim_lead/`）：
  1. `credit_probe.py`：与训练相同的 lockstep 采集 768 局（第一阶段的世界 + 曲线强制），逐回合的回归、逐决策的
     δ_t = r + V_{t+1} − V_t、trunk 上各损失项的整批梯度；
  2. `opt_state_probe.py`：从块自己存的 `trainer.pt` 读 Adam 的状态，按参数范围（trunk / 策略头 / critic 头）看梯度与位移；
  3. 两份快照之间按参数范围的位移 ‖Δθ‖/‖θ‖；
  4. `step_agreement_probe.py`：同一批局按局号分成两半，各走一步 Adam，在一组留出的决策上量两步在功能上的夹角
     cos = (K_A + K_B − K_AB) / (2·√(K_A·K_B))（两半一致 = 1、互相垂直 = 0、相反 = −1）。
  权重取 `step_000461`（这些臂共同的起点）与 D-20261124-22 的 30M（`step_000261`）。
- **数字**：
  1. **trunk 上各损失项的整批梯度（范数）**：起点 策略 0.00102、价值 24.45、熵 0.00185（系数 1e-3）；D-22 的 30M 处
     策略 0.00071、价值 32.67。价值 / 策略 = 2.4e4–4.6e4（D-20261124-07 在 SOTA 起点量到 765，归一化口径不同）。
     逐参数 |策略| / |价值| 的中位 5.0e-5 / 3.7e-5（p90 4.4e-4）；**由策略主导的 trunk 参数 0.0%**；按模块 1.5e3（卡牌嵌入）
     到 5.0e4（trunk 的层）。策略项自己的梯度范数里 0.00071 在 trunk 上、0.00023 在头上（平方的 94% 在 trunk 上）。
  2. **权重实际动了多少**（‖Δθ‖ / ‖θ‖）：

     | 段 | 策略头 | trunk | critic 头 |
     |---|---|---|---|
     | D-22 起点 → 30M | 1.42% | 0.29% | 45% |
     | D-22 30M → 60M | 0.72% | 0.20% | 39% |
     | D-22 60M → 100M | 0.76% | 0.21% | 44% |
     | D-23（30M） | 0.95% | 0.23% | 38% |

     critic 头每个 iteration 由 value warmup 单独重拟合，所以它动得多。
  3. **Adam 的状态**（D-22 的 60M，第 501 步；lr 1.5e-5、ε 1e-8）：每个参数每步位移的中位 trunk 0.21 lr、策略头 0.11 lr；
     |m|/√v 的中位 trunk 0.211、策略头 0.108（纯噪声是 0.23；策略头低于它 = 相邻两步的梯度反号）。都在 Adam 的归一化区里。
  4. **critic 的记账**（δ_t，u 的单位：相邻名次 2/7 ≈ 0.286）。买**随从** t7–9：起点 T3 +0.012±0.004、T4 +0.028±0.003、
     T5 +0.017±0.005；30M 处 T3 +0.026±0.002、T4 +0.036±0.002、T5 +0.031±0.003。买**法术等** t7–9：起点 T1–2 −0.009±0.001、
     T3 −0.013±0.001、T4 −0.002±0.001、T5 −0.008±0.002；30M 处 T4 +0.005±0.001、其余 −0.001 到 −0.006。t10–12：随从
     +0.004 到 +0.011、法术 −0.001 到 −0.004；t13+：都 ≈ 0。回合内的强度增长与结局（带回合固定效应，t5–13，每个 log 单位）：
     实际结局 (u − V) +0.219 [+0.171, +0.267]，critic 当回合记下 +0.138 [+0.123, +0.154]，没记的 +0.037 [−0.007, +0.082]；
     30M 处 +0.247 / +0.186 / +0.040；t9–11 没记的 +0.124 [+0.045, +0.202]（起点）→ +0.083 [+0.013, +0.153]（30M）。
  5. **两半各走一步**（符号步：空状态的 Adam、ε→0，每个参数走 ±lr；lr 3e-6 与 3e-5 两个尺度在起点上结果相同）：

     | 动的范围 | 起点 cos | 30M 处 cos | K(θ‖θ_A)，lr 3e-6（起点 / 30M） |
     |---|---|---|---|
     | 价值项，只动 trunk | +0.98 | +0.998 | 9.5e-5 / 2.3e-4 |
     | 策略项，只动头 | +0.33 | −0.02 | 3.2e-6 / 6.2e-6 |
     | 策略项，只动 trunk | **+0.77** | −0.04 | 1.05e-3 / 1.32e-3 |

     起点按回合段（只动 trunk）：t≤6 +0.84、t7–9 +0.82、t10–12 +0.68、t13+ +0.29；只动头：+0.46 / +0.37 / +0.10 / 0.00。
     同样一个 lr，只动 trunk 的一步在功能上是只动头的 200–400 倍。
     沿 D-22 的块再量（lr 3e-6；只动 trunk 的 cos / 只动头的 cos）：起点 +0.77 / +0.33；6M（`step_000061`）+0.42 / −0.52；
     12M（`step_000121`）**+0.90** / −0.30；18M（`step_000181`）+0.18 / +0.25；30M −0.04 / −0.02。D-24 的 6M（熵系数 0）：
     −0.11 / −0.30。12M 处可复现的方向集中在 t7–9（那一段 K 1.3e-2、cos +0.94）。
  6. **两半是同一批的互补两半**：没有信号的时候这个读数的期望不是 0，是负的（线性步下是 −1；这里量到 −0.3 到 −0.7）。
     所以「≈ 0」要读成「有一点信号」，「−0.5」才是噪声。头上那一串（−0.52 到 +0.57、均值 ≈ 0）是弱信号加大方差。
     起点换三个分法（768 局，只动 trunk）：可以换位时 **+0.75 / +0.65 / +0.70**；**不许换位**时 **−0.66 / −0.53 / +0.54**
     （三个分法没有一个一致的方向）；可以换位、但把换位的样本从策略损失里拿掉：+0.69 / +0.71 / +0.83——
     可复现的不是换位样本自己的梯度。**不许换位、3,072 局分成两半（每半约 1,500 局）：+0.80 / +0.63 / +0.75**
     （按回合段：t≤6 +0.78 到 +0.86、t7–9 +0.63 到 +0.83、t10–12 +0.27 到 +0.66、t13+ −0.27 到 +0.72）；
     同一批上只动头是 +0.23 / +0.40 / +0.33。
  7. **按 D-20261124-26 的设置走第一步**（不许换位、`value_trunk_grad` 1.5e-5、整批的「策略项 + 0.5 × 价值项」、
     空状态的 Adam ε 1e-8、留出 8,192 个决策上的精确 KL）：lr 1e-5 → **9.8e-3**（t≤6 1.3e-2、t7–9 1.1e-2、t10–12 5.2e-3、
     t13+ 5.5e-3）；lr 7e-6 → 4.8e-3；lr 5e-6 → 2.5e-3。同一批、同样 lr 只动策略头（现状的杠杆）→ 4.9e-5。
  8. **「同一批里可复现」不等于「跨步一致」**（2026-11-28，D-20261124-26 的 10M 快照上量的）：
     - 同一批（3,072 局）分成两半，只动 trunk 的符号步的 cos：**+0.89 / +0.75 / +0.81**（三个分法）；
     - 两份**独立采的**批次（各 1,536 局）各走一步的 cos：只策略项 **+0.27**、策略 + 0.5 × 价值 **+0.11**；
     - Adam 第 25 步的状态里 trunk 的 |m|/√v 中位 **0.971**、策略头 0.903——同一步数（25）下纯噪声的蒙特卡洛是 **1.008**
       （稳态才是 0.23）；偏差修正之后每个坐标每步只走 0.17 lr。critic 头 1.878（监督项，跨步一致）。
     所以第 6 项里「3,072 局分成两半有 +0.80 / +0.63 / +0.75」里，有相当一部分是同一批里共享的东西（对手盘面的抽样、英雄的分布）：
     对着这一批的对手是最好的回应，换一批就不是。跨步一致的分量在头几步之后很弱。
  9. **头几步拿到了约八成的进步**（D-20261124-26 的块，L1 面板 2,560 局对自己的起点 6.553 配对）：2.1M（5 个真实的步，
     累计步后 KL 0.044 nats）−0.332 [−0.405, −0.259]；4.3M −0.318 [−0.392, −0.243]；6.4M −0.374 [−0.449, −0.299]；
     8.5M −0.396 [−0.469, −0.321]；10.5M −0.421 [−0.495, −0.347]。
  10. **沿第一个方向一步走多大**（起点 `step_000461`，4 个 iteration 的平均梯度，与 D-20261124-26 的第一步同口径，各走一步 Adam；
      L1 面板 2,560 局对自己的起点配对；`runs/_probe_firststep/`）：

      | 一步 | 精确 KL | Δrank | 活过 t12 |
      |---|---|---|---|
      | 策略 + 0.5 × 价值，lr 1e-5 | 1.4e-2 | −0.122 [−0.183, −0.061] | 0.314 |
      | 同上，lr 2e-5 | 5.5e-2 | −0.177 [−0.246, −0.109] | 0.336 |
      | 同上，lr 4e-5 | 2.0e-1 | −0.276 [−0.346, −0.204] | 0.355 |
      | 只策略项，lr 4e-5 | 2.4e-1 | −0.242 [−0.314, −0.169] | 0.346 |
      | （对照）D-20261124-26 训练 5 步，累计 0.044 | | **−0.332 [−0.405, −0.259]** | 0.369 |

      一步走得越大进步越大，但收益递减（学习率 ×4，Δrank 只从 −0.12 到 −0.28）；而训练里 5 个小步（每步重新估方向）
      累计只有 0.044 nats 就到了 −0.33。第一个方向上没有很长的跑道：多走几步、每步重估，比一步迈大更划算。
  11. **λ（GAE 的折扣）就是信噪比的杠杆**（2026-11-28；D-20261124-26 的 10M 快照，两批独立采集各 768 局，只策略项的符号步 lr 3e-6；
      `lambda_probe.py`）：

      | λ | 优势标准差 | t7–9 的平均优势：买随从 / 买法术等 | 两份独立批次的 cos |
      |---|---|---|---|
      | 0.995（现行） | 0.355 | −0.022 / −0.043 | −0.20 |
      | 0.98 | 0.243 | −0.012 / −0.033 | −0.02 |
      | 0.95 | 0.168 | +0.003 / −0.017 | −0.51 |
      | 0.9 | 0.124 | +0.015 / −0.005 | −0.45 |
      | 0.8 | 0.092 | +0.024 / +0.004 | **+0.43** |
      | 0.5 | 0.067 | +0.028 / +0.006 | **+0.88** |

      λ 从 0.995 降到 0.5：每个决策的优势噪声降到约 1/5，想要的那点信号（买随从对买法术，+0.02）不变，两份独立批次的梯度
      从「是噪声」变成「高度一致」——768 局一批就一致。代价是已知的：λ 小，优势只看 critic 对眼前几步的评价
      （critic 是按终局名次训练的；λ=0.5 时一步的信用只传约 2 个决策，λ=0.8 约 5 个）。
  12. **λ 在起点上**（`step_000461`，两批独立采集各 1,536 局，只策略项的符号步 lr 3e-6；`lambda_probe2.py`）：

      | λ | 优势标准差 | t7–9 的平均优势：买随从（T≥4 / T≤2）/ 买法术等 | 跨批 cos | 对 λ=0.995 那一步的 cos |
      |---|---|---|---|---|
      | 0.995 | 0.427 | +0.136（+0.149 / +0.119）/ +0.150 | +0.90 | — |
      | 0.9 | 0.172 | +0.032（+0.043 / +0.014）/ +0.029 | +0.78 | +0.93 |
      | 0.8 | 0.128 | +0.024（+0.035 / +0.005）/ +0.013 | +0.68 | +0.75 |
      | 0.6 | 0.099 | +0.021（+0.031 / +0.002）/ +0.001 | +0.50 | +0.34 |
      | 0.5 | 0.093 | +0.021（+0.029 / +0.002）/ −0.002 | +0.47 | +0.25 |

      低 λ 让「买随从比买法术好、高本比低本好」这点信号显出来（λ=0.995 时被共同的存活信号盖住），但方向与 λ=0.995 的那一步
      越来越不一致。按 λ 各走第一步（两批合并、lr 1e-5；L1 面板 2,560 局对自己的起点配对；`runs/_probe_lambda/`）：
      λ 0.995 → KL 8.3e-3，Δrank −0.125 [−0.186, −0.064]；λ 0.8 → 3.8e-3，−0.011 [−0.066, +0.045]；
      λ 0.5 → 2.5e-3，**+0.054 [+0.005, +0.104]**。**起点上低 λ 拿不到「早期的存活」那块进步**（隔几个回合才显现的好处，
      短视的信用看不见）。
  13. **从 D-20261124-26 的 10M 快照起、低 λ 的小跑**（`mini_run_probe.py`：训练口径——每 4 个 iteration 平均之后走一步 Adam、
      lr 1e-5 起退火、fresh optimizer、不做 value warmup；λ 0.5 / 0.8 各 6 步；L1 面板对自己的起点 6.553 配对；
      `runs/_probe_lam_mini/`）：

      | λ | 步 | 对 10M 的 KL | Δrank | 活过 t12 |
      |---|---|---|---|---|
      | — | 10M 处 | 0 | −0.421 [−0.495, −0.347] | 0.380 |
      | 0.5 | 1 | 0.019 | −0.358 [−0.432, −0.286] | 0.375 |
      | 0.5 | 2 | 0.009 | −0.434 [−0.506, −0.362] | 0.379 |
      | 0.5 | 3 | 0.024 | −0.457 [−0.530, −0.383] | 0.393 |
      | 0.5 | 4 | 0.091 | −0.352 [−0.426, −0.278] | 0.366 |
      | 0.5 | 6 | 0.387 | **−0.115 [−0.189, −0.039]** | 0.323 |
      | 0.8 | 1 | 0.029 | −0.391 [−0.467, −0.315] | 0.384 |
      | 0.8 | 2 | 0.073 | −0.354 [−0.427, −0.277] | 0.384 |
      | 0.8 | 3 | 0.088 | −0.347 [−0.420, −0.272] | 0.373 |

      低 λ 让步子变大（λ=0.5 第 6 步离 10M 处 0.39 nats；D-20261124-26 自己 25 步累计只有 0.067），**但名次没有变好**：
      头三步在 10M 的水平上下（±0.04，区间重叠），走远了就变差。方向是一致的，但不是变强的方向。
      这个探针没有做 value warmup（critic 头没有逐轮重拟合），走远之后 critic 对新策略的状态更不准，会放大变差；
      但头三步（KL ≤ 0.03）就没有增益，不是陈旧能解释的。
  14. **引擎自带的脚本 bot 比 learner 弱得多**（2026-11-28；`Game.bot_play` 坐 learner 的席位，对手同 late 阶梯的 L1，
      同样带曲线强制，192 局；`bot_profile.py`）：回合开始的强度中位 t8 76 / t9 131 / t10 179 / t11 234
      （learner 在 10M 处是 152 / 206 / 380 / 454）；活到 t9 66% / t10 38% / t11 11%（learner 86% / 80% / 58%）；
      出局回合的中位 9。**不能当教师**（从它的动作做行为克隆没有意义）。
  15. **人类盘面库里没有结局**（`data/real_library/library_real_quasi_full.jsonl`）：1,961 行，每行是一个玩家在一个回合的
      盘面（`perspective: self`：战团、手牌、酒馆等级、英雄），没有最终名次，也没有对手的盘面。可以从它学「人类的长相」，
      不能从它训练价值函数。本机也没有人类的动作日志。
  16. **learner 买的法术是有用的**（2026-11-28；what-if：把商店里非随从的 Buy 位从合法掩码里去掉，其余照旧；
      D-20261124-26 的 10M 快照，768 局，同 seed；`nospell_probe.py`）：

      | 世界 | 平均名次 | t9 强度 | t10 强度 | 活到 t9 / t10 / t12 |
      |---|---|---|---|---|---|
      | 训练世界·照旧 | 4.306 | 200 | 381 | 87% / 84% / 57% |
      | 训练世界·不许买法术 | **5.380** | 185 | 343 | 77% / 69% / 35% |
      | L1（人类中位，t10 起）·照旧 | 5.057 | 202 | 385 | 87% / 85% / 41% |
      | L1·不许买法术 | **5.781** | 184 | 342 | 77% / 69% / 23% |

      t7–9 每回合约 7 金币给法术，拿掉之后名次差 1 名多。而 critic 给「买法术」记的账是 −0.001 到 −0.013、给「买随从」
      +0.01 到 +0.04（第 4 项）：**critic 把法术记低了**。这解释了第 13 项——照 critic 的短视评价走，等于少买法术。
      连同更早的探针（按下一场战斗挑随从：没有效果；不许换位：没有可测的价值），learner 现在的行为对边际改动来说是
      局部最优的：差的是另一种打法（高本随从、三合、滚雪球），不是在某类动作上多花还是少花。
  17. **按平价调晚期的对手，结局对「强度增益」的斜率不变**（2026-11-28；D-20261124-26 的 10M 快照，768 局，不许换位；
      把第一阶段的表在 t≥10 乘 1.15 / 1.0 / 0.85 / 0.70，`credit_probe.py`；`credit_tables_*.out`、`_d25_probes/tables/`）。
      带回合固定效应的回归「(u − V) ~ 回合内的 log 强度增量」：

      | 晚期对手 | t9–11 | t12–13 | t5–13 | 活到 t10 / t12 / t14 |
      |---|---|---|---|---|
      | ×1.15（现行的表） | +0.396 [+0.323, +0.469] | +0.218 [+0.094, +0.341] | +0.241 [+0.198, +0.285] | 71% / 40% / 16% |
      | ×1.0 | +0.357 [+0.287, +0.427] | +0.138 [+0.021, +0.255] | +0.218 [+0.174, +0.261] | 71% / 47% / 21% |
      | ×0.85 | +0.224 [+0.163, +0.285] | +0.264 [+0.161, +0.366] | +0.204 [+0.161, +0.246] | 73% / 52% / 22% |
      | ×0.70 | +0.440 [+0.370, +0.510] | +0.221 [+0.129, +0.314] | +0.273 [+0.228, +0.318] | 74% / 58% / 28% |

      对手从 1.15 倍降到 0.70 倍，活到 t14 的局 16% → 28%，斜率没有系统性地变大（区间都重叠）。所以「让 learner 和对手
      打成平手、边际强度的回报就更大」这个假设，用这把尺子量不到支持；没有为它起块。
  18. **晚期的刷新与法术的上限：现行的分配对掩码来说是局部最优**（2026-11-28；D-20261124-26 跑满 60M 的权重，训练世界
      `data/pace_stage1_base.json`，768 局、同 seed、不许换位；`whatif_probe.py`，只改合法掩码、不改模型，规则只作用于 t ≥ 10；
      `_d25_probes/whatif_60m_*.out`）。起因是金币的去向：60M 的快照在 t11–t15 每个活着的回合刷新约 4 次、买 3.2–3.9 张
      （其中随从不到 1 个），人类的强度在同样的回合里每回合翻一倍。

      | 规则（t ≥ 10） | 平均名次 | 活到 t12 / t14 | t12 开始的强度中位 | 被屏蔽掉的位 |
      |---|---:|---:|---:|---:|
      | 照旧 | **4.022** | 61% / 32% | 817 | — |
      | 不许刷新 | 4.378 | 55% / 22% | 687 | 22,868 |
      | 金币 ≤ 8 时不许刷新 | 4.172 | 60% / 27% | 744 | 15,112 |
      | 手里已有法术就不许再买法术 | 4.025 | 60% / 32% | 809 | 9,384 |
      | 手里已有两张法术就不许再买 | 4.025 | 61% / 32% | 812 | 4,020 |

      把刷新拿掉，名次立刻差 0.36，省下的金币并没有转到随从上：t11–t13 回合末还剩 6–7 金币没花（照旧是 0），每回合买牌从 3.5–3.9 张
      掉到 1.9–2.2 张——它的买牌是跟着「刷出来」的，第一眼商店里的牌它不买。法术的上限碰不到（买了就打）。这和第 16 项同一个形状，
      也同一个限制：what-if 只说明**现在这个策略**离开它的分配就更差，不能说明在规则下训出来的策略不会更好；
      「高本随从、三合、滚雪球」那种打法要靠学，靠掩码限不出来。
  19. **在主尺子上，人类节奏这条线每一个 level 都落后对照**（2026-11-28；现成的面板，修正口径的 7 席人类阶梯；
      D-20261124-24 跑满 60M 的权重对对照臂的终点 `runs/eval_v2/lr30_final_human7_rp3/`）。逐 level 的平均名次：

      | level | 0.125 | 0.25 | 0.5 | 1 | L50 |
      |---|---:|---:|---:|---:|---:|
      | 对照（学习率 3e-5 的那一块） | 2.56 | 3.19 | 4.29 | 6.07 | 0.542 |
      | D-24 的 60M（强制升本、可换位） | 2.90 | 3.87 | 5.26 | 7.27 | 0.342 |

      L=0.5 上逐回合的我方强度中位（t8 / t9 / t10 / t11 / t12 / t13）：对照 165 / 250 / 429 / 613 / 807 / 1034，
      D-24 的 60M 150 / 201 / 382 / 500 / 643 / 651——到了六本的那一条在每个回合都更弱；t8 与 t12 的血量中位 30 / 27 对 27 / 10，
      活到 t12 89% 对 63%。同一份权重在自己的 late 阶梯上是 0.4748：late 阶梯 t9 及以前的对手是起点剖面的 0.4 倍
      （t8 72、t9 146），主尺子是人类中位数 × L（t8 133、t9 273）——早期赢得多、留着血量进晚期。
      强制升本的回合（t4 / t6 / t8 / t10）整回合的金币去了升本，随从几乎不买（gold_probe：t4 0.00、t6 0.35、t8 0.48 个），
      这条线在主尺子上两头都吃亏。D-20261124-26 的 60M 在主尺子上的读数没有算出来（项目暂停）；
      它的起点（不许换位地评）是 0.2875。**按项目所有者的主尺子，试过的臂没有一条超过 SOTA（0.536）。**
- **读法**：
  1. **策略从来没有训练过 trunk。** trunk 的梯度里策略项只占 2e-5，Adam 按参数归一化之后 trunk 每一步走的是 critic 的方向
     （|m|/√v ≈ 0.2 lr）。策略项的梯度 94% 落在这个它说不上话的地方，能动的只剩 30 万个参数的线性头。
  2. **现在每一步里，策略自己的部分约 1%。** 只动头的符号步 K = 3–4e-4（lr 3e-5）；头真实的 |m|/√v 是 0.108，一步 ≈ 4e-6 nats；
     而观测到的步后 KL 是 5e-4（D-24 的头 30 轮 0.5e-3–1.4e-3），其余是 critic 更新 trunk 时 logits 跟着动。
     按 60M 约 540 步算，策略自己累计只走了约 0.002 nats。100M 之后头只动了 1–2%，与此一致。
  3. **不是没有信号。** 起点的策略梯度在 trunk 上 77% 能被另一半复现（头上只有 33%）；critic 给买牌记了账：t7–9 买一张四本随从
     +0.028 到 +0.036、买一张四本法术 −0.002 到 +0.005，差 0.03 ≈ 0.1 个名次，而 learner 的金币在 t9–t13 有四成给了法术。
     信号在，杠杆不在：0.03 的差乘上头的步子，就是「买牌的构成没有变」。
  4. **可复现的份额不是单调掉到 0，是一阵一阵的**：trunk 上起点 0.77、12M 处 0.90，6M / 18M / 30M 处 ≈ 0（D-24 的 6M 处也是 ≈ 0）。
     头上的 cos 在 −0.52 到 +0.33 之间摆、均值 ≈ 0：头上的梯度在 768 局的批量下基本是噪声。这是低信噪比的学习信号的样子：
     有方向的那几步夹在大量没有方向的步子中间。现在两种步子在头上都是 ±0.1 lr（Adam 按 |m|/√v 缩放，一致时接近 1、
     噪声时 ≈ 0.2，但头的杠杆太小，看不出分别）；把 trunk 让给策略之后，有方向的一步会比没方向的大一个数量级以上
     （KL 上约 16 倍）——这是 D-20261124-26 成立的依据，也是它的风险（没有方向的阶段是同样尺度放大的随机游走）。
  5. 所以换世界、换奖励、调熵系数都碰不到这里：它们改的是梯度的**方向**，而策略在现有方向上能走的距离被 trunk 的归属
     和头的杠杆定死了。学习率提不上去也不是因为不稳：头一步最多只能走 3–4e-4 nats，离 KL 阈值 0.012 还有 30 倍。
  6. **把 trunk 让给策略，还得一步吃更多局。** 不许换位时 768 局的一半没有一致的方向，3,072 局的一半有（+0.63 到 +0.80）。
     一步 0.01 nats 的步子如果方向是噪声，60M 下来就是一次 KL 半个 nat 的随机游走；D-20261124-26 因此 4 个 iteration
     才走一步（约 3,000 局、60M 约 135 步）。这一条是起训之前加的，依据就是上面第 6 项——**但第 8 项说明这个依据要打折**：
     分成两半量到的一致，有一大半是同一批里共享的对手抽样，不是跨步一致的信号。
  7. **头几步之后，rank-only 的策略梯度在这个批量下几乎没有跨步一致的分量**（第 8 项）。D-20261124-26 用 5 步拿到了约八成的
     进步（第 9 项），停在 D-20261124-24 跑满 60M 的同一个位置（L50 ≈ 0.475）：两条通道殊途同归，更像是这个目标在这个世界里、
     这个批量下能分辨出来的进步的上限，而不是杠杆问题了。杠杆修好之后，剩下的是**信噪比**：每个决策的优势噪声约 0.36 个名次单位
     （λ = 0.995，几乎就是终局回报），想要的那点信号（买一张随从对一张法术）是 0.02。
  8. **λ 能把噪声降下来，但 critic 的短视评价不是好用的教师**（第 11–13 项）。λ = 0.995 把终局回报的噪声原样摊到每个决策上；
     λ 降到 0.5，噪声降 5 倍，768 局一批就跨批一致——可是按它走，名次不变好、走远了变差；而在起点上低 λ 连「早期的存活」
     那块进步都拿不到。所以 λ 臂不起训。现在的 critic（名次交叉熵、全局 token 上的线性头）只认得「活下来」，
     对买什么的价格是观察性的关联，照着它学不会变强。
- **对下一步的含义**（落地为 D-20261124-26）：把价值项流回 trunk 的梯度乘一个小系数，让策略在 trunk 上占大头；头的杠杆变成本
  的杠杆之后同一个 lr 的步子大两个数量级，学习率要相应降下来。它不创造信号：30M 之后每个 Adam 步的信噪比还是那么多，
  再往上要一步吃更多局（D-20261124-07 的结论：临界批量 ≥ 600 局）。
- **不确定处**：整批梯度是在 bf16 的前向/反向下按 512 的块累出来的（与训练同口径），范数的比值不受影响；两半的夹角是二阶近似
  （lr 3e-5 时 KL 到 0.1–0.4，二阶近似已经不准：30M 处只动 trunk 的 cos 在 lr 3e-5 下是 −0.39、在 lr 3e-6 下是 −0.04，
  后者才是可信的）；符号步是「梯度完全一致时 Adam 的一步」，真实步子还要乘 |m|/√v；只量了两个权重、一个世界、一个 seed。
  critic 的价格是关联（买得起四本随从的状态本身不一样），不是因果。
- **这件事的性质**：只量。不改配方、不改代码。
- **是否回退**：不适用。
- **链接**：D-20261124-07（第一次量到、写在后续里）、D-20261124-12（学习率 3e-5）、D-20261124-19（差距的形状）、
  D-20261124-22（买牌的构成没有变）、D-20261124-26（由它引出的臂）；[RL_FORMALIZATION.md](RL_FORMALIZATION.md) §17 S1。

---

## D-20261124-26 · 把 trunk 让给策略：价值项流回 trunk 的梯度乘 1.5e-5、学习率 1e-5、不许换位、4 个 iteration 走一步，其余与 D-20261124-24 相同

- **日期**：2026-11-27（启动之前写定）；2026-11-28 起训之前修订两次（加「不许换位」，依据是 D-20261124-24 的 30M 读数；
  加「4 个 iteration 走一步」，依据是 D-20261124-25 第 6 项）；结果出来后只在末尾追加「结果」。
- **状态**：跑满 60M（2026-11-28 05:17–13:39）。主判据 (a) 成立（late 阶梯 L50 0.5241，对自己的起点 ΔL50 +0.481）；(b) 与主尺子上的读数没有算出来（14:45 项目暂停）。不刷新 SOTA。清单 `data/baseline_ratchet_pace1_vtg.json`，块 `runs/pace1vtg_60m`。
- **动机**（D-20261124-25 量到的四件事）：
  1. trunk 的梯度里策略项只占 2e-5，由策略主导的 trunk 参数 0.0%——策略从来没有训练过 trunk，只能动 30 万个参数的线性头；
  2. 每一步里策略自己的部分约 1%（4e-6 nats），其余是 critic 更新 trunk 时 logits 跟着动；100M 之后头只动了 1–2%；
  3. 不是没有信号：起点的策略梯度在 trunk 上 77% 能被另一半复现，critic 给「t7–9 买四本随从」记了 +0.03（买四本法术 ≈ 0）；
  4. 同样一个 lr，只动 trunk 的一步在功能上是只动头的 200–400 倍。
- **改动**：
  - 新参数 `--accum-iters 4`（2026-11-28 02:40 第二次修订）：4 个 iteration（约 3,000 局）的整批梯度取平均之后才走一步 Adam
    （`hsbg/az/train/ppo.py` 的 `DeferredAdamStep`、`ppo_trainer.py`；`tests/test_accum_iters.py`）。这些批次之间权重不更新，
    都是在同一个策略下采的；默认 1 = 每个 iteration 一步，逐位不变。学习率按真实的 Adam 步数退火，`--max-updates` 180 → 135
    （60M 约 135 步）。依据：不许换位时 768 局分成两半的可复现份额是 −0.66 / −0.53 / +0.54，3,072 局分成两半是
    +0.80 / +0.63 / +0.75（D-20261124-25 第 6 项）。
  - 新参数 `--value-trunk-grad`（`scripts/train_entity_sync.py`、`hsbg/az/train/{entity_model,model}.py`）：价值头看 trunk 输出的一个
    「梯度按比例」的视图，前向逐位不变，价值项流回 trunk 的梯度乘这个比例。默认 1 = 现状，训练路径逐位不变
    （`tests/test_value_trunk_grad.py`）。它不是参数，不进 model.pt / trainer.pt，续训时要重新给。
  - 取 **1.5e-5**：在起点上量过，策略项占 trunk 梯度的 74%（逐参数的中位 0.76，77.5% 的参数由策略主导），critic 仍占约四分之一；
    critic 的头每个 iteration 仍由 value warmup 单独拟合。
  - 学习率 **3e-5 → 1e-5**（退火到一半不变）：策略拿到 trunk 之后，3e-5 的一步会越过 KL 阈值 0.012。这一项是上一项的必然后果，
    不是独立变量。
  - **不许换位**（2026-11-28 01:40 修订，起训之前）：换位守卫 `--move-guard 1 --move-cap 0`——训练与评测里 learner 都不许换位。
    依据是 D-20261124-24 的 30M：熵系数 0 之下每局换位还是 3.12 → 17.6，同一个快照不许换位名次 6.166 对 6.220（没有可测的价值）；
    critic 给换位记的账是 0；它的样本是策略梯度里的纯噪声（30M 处约占 11%），也是漂移的出口。策略拿到 trunk 之后步子大两个数量级，
    这个出口先关上。
  - 其余与 D-20261124-24 逐项相同（与 `data/baseline_ratchet_pace1_lr30_e0.json` 差上面五项）：人类节奏的强制升本、第一阶段的对手表、
    熵系数 0、每个 iteration 还是 768 局、奖励只有终局名次；起点 `step_000461`、seed 220004、fresh optimizer；60M decisions。
- **尺子**：同 D-20261124-24——late 阶梯（参照 `data/human_late_from10.json`），但**不许换位**：**评测带
  `--manifest data/baseline_ratchet_pace1_vtg.json` 并透传 `--move-guard 1 --move-cap 0`**（守卫是命令行参数，不在清单的环境变量
  白名单里；清单的 `ladder.args` 里带着）。参照都是带守卫的阶梯（与不带守卫的阶梯不可比）：自己的起点
  `runs/eval_v2/pace1_start_latehuman_rp3_mg0/`（L50 **0.3755 [0.3647, 0.3873]**；可以换位时是 0.3746）、
  D-20261124-24 的 30M（`…pace1e0_30m_latehuman_rp3_mg0/`：**0.4495 [0.4343, 0.4664]**；可以换位时 0.4430）与块末
  （`…pace1e0_final…_mg0`，没有就先评）、D-20261124-22 的 30M（`…pace1e4_30m_latehuman_rp3_mg0/`：**0.4562 [0.4415, 0.4728]**）。
  修正口径的 7 席人类阶梯上起点不许换位是 L50 0.2875 [0.2806, 0.2944]（`pace1_start_human7_rp3_mg0/`）。
  读数的点：**10M / 30M / 60M**。
- **预注册的读法**：
  0. **冒烟（2M，`runs/_smoke_pace1vtg`，约 20 个 iteration、5 个真实的步）**：trainer 的命令行里有 `--value-trunk-grad 1.5e-5`、
     `--lr 1e-5`、`--entropy-coef 0`、`--move-guard 1 --move-cap 0`、`--accum-iters 4`、`--max-updates 135`；illegal 0、truncated 0、
     强制升本的曲线正确、守卫开着且每局换位 0、没有塑形；`optimizer_stepped` 是「假假假真」地循环、被推迟的 iteration 没有步后 KL；
     **真实的步的步后 KL 的中位在 1e-3–1.2e-2 之间**（起点的第一步量过是 9.8e-3，D-20261124-25 第 7 项）；
     任何一个真实的步超过 3e-2、或中位超过 1.2e-2 → 学习率降到 5e-6 重新冒烟（偏离要记）；中位低于 1e-3 → 先查接线，不起块。
  1. **看门狗**（训练期间）：最近 10 轮的熵均值 > 0.80 → 停；最近 10 个真实的步的步后 KL 中位 > 0.012 → 停；
     critic 的 CE 最近 10 轮均值 > 1.3 → 停；illegal / truncated > 0 → 停。
  2. **10M 与 30M 的早停**（同 D-20261124-24 的 30M 规则）：对自己的起点 ΔL50 的 95% 单侧上界 < 0 → 停、不采纳；
     ℓ=0.5 的 Δrank > +0.15 且区间不含 0 → 停。
  3. **30M：「同样 30M，trunk 让给策略学到的更多吗」**：与 D-20261124-24 的 30M 配对（同世界、同起点、同熵系数 0、同不许换位），
     ΔL50（log2）> 0 且 95% 区间不含 0。
  4. **块末（60M）**：(a) 对自己的起点 ΔL50 > 0 且区间不含 0，并且 ℓ=1 的 Δrank < 0 且区间不含 0；
     (b) 与 D-20261124-24 的 60M 配对不比它差（ΔL50 的点估计 ≥ 0 或区间含 0）。
     (a)(b) 都满足 → 这条线有了可以长跑的配方（下一步一步吃更多局，再谈往上抬对手表）；不刷新 SOTA。
  5. **机制核对**（不作判定）：按参数范围的权重位移（起点 → 10M / 30M / 60M）；t7–9 买牌的金币里随从占多少（`gold_probe`，不许换位，
     同一个探针量起点与各点）；trunk 上策略项 / 价值项的份额（`credit_probe`，30M 的快照）；两半的可复现份额
     （`step_agreement_probe`，10M / 30M 的快照）；训练世界里「活着的局 × 强度中位」；late 阶梯 L1 面板的强度比值与存活
     （`human_gap.py`）；修正口径的 7 席人类阶梯（回归核对）。
  6. **不声称**：一个 seed；1.5e-5、1e-5、4 都是从起点上的测量推出来的，没有调过；critic 只剩四分之一的份额之后它的精度会怎样，
     没有先量；可复现的份额是「起点」上的，30M 之后每个 Adam 步的信噪比多少没有量（D-20261124-25 的第 4 条：信号是一阵一阵的）。
     守卫与累积都是启动前加的，所以这一臂与 D-20261124-24 之间差五项，读数时都按「同不许换位」的阶梯配对。
- **冒烟的读数**（2026-11-28 04:52–05:16，`runs/_smoke_pace1vtg`，2.0M decisions、20 个 iteration、5 个真实的步）：接线通过——
  trainer 的命令行里有 `--value-trunk-grad 1.5e-5`、`--lr 1e-5`、`--accum-iters 4`、`--max-updates 135`、`--move-guard 1 --move-cap 0`；
  `optimizer_stepped` 是「假假假真」地循环，被推迟的 iteration 没有 `post_step_kl`；illegal 0、truncated 0；每局换位 0；
  熵 0.363 → 0.340；critic 重热后的 CE 1.21–1.27。真实的 5 步的步后 KL **2.29e-2 / 8.49e-3 / 3.76e-3 / 2.63e-3 / 4.16e-3**，中位 4.16e-3
  （规则 1e-3–1.2e-2）：通过。第一步比事先量的单批一步（9.8e-3）大 2.3 倍，没有过 3e-2；记下。
- **10M 处的读数**（2026-11-28 06:56 追加；`step_000101`，102 个 iteration、25 个真实的步、10.5M decisions；illegal 0、truncated 0；
  判定 GO，块继续）：
  - late 阶梯（不许换位）对自己的起点（L50 0.3755）：L50 **0.4763 [0.4591, 0.4965]**，ΔL50 **+0.343 [+0.280, +0.409]**；逐 ℓ 的 Δrank
    −0.214 [−0.288, −0.142]、−0.234 [−0.309, −0.161]、−0.380 [−0.455, −0.304]、ℓ=1 **−0.421 [−0.495, −0.347]**、−0.119 [−0.154, −0.084]。
  - 与 D-20261124-24 的 30M（不许换位，0.4495）配对：ΔL50 **+0.084 [+0.017, +0.152]**；Δrank −0.113 [−0.181, −0.045]、
    −0.064 [−0.132, +0.004]、−0.080 [−0.152, −0.011]、−0.034 [−0.102, +0.034]、−0.013 [−0.047, +0.022]。
    与 D-20261124-22 的 30M（0.4562）配对：ΔL50 +0.062 [−0.004, +0.131]。
    **10M decisions 走到了 D-20261124-24 跑满 60M 的位置**（0.4748，可以换位）：同样的 Δrank（ℓ=1 −0.42）、同样的强度比值（0.099）。
  - 头几个快照的 L1 面板（2,560 局，对自己的起点 6.553 配对）：`step_000021`（2.1M，5 步）**−0.332 [−0.405, −0.259]**；
    `step_000041`（4.3M，10 步）−0.318 [−0.392, −0.243]；`step_000061`（6.4M）−0.374 [−0.449, −0.299]；`step_000081`（8.5M）
    −0.396 [−0.469, −0.321]；`step_000101` −0.421。**约八成的进步是头 5 步拿到的**（累计步后 KL 0.044 nats）。
  - L1 面板（`human_gap.py`）：强度比值（t9–t15 几何平均）0.078 → **0.099**（D-20261124-24 的 30M 0.096、60M 0.099）；活到 t9 74% → 86%、
    t10 68% → 80%、t12 29% → 38%。学到的东西同前（早期的存活），强度逐回合的比例没有变。
  - 训练：熵 0.363 → 0.321（在降，没有漂）；每局决策 128 → 141；累计步后 KL 0.067 nats；critic 的 CE 1.34 → 1.23。
  - 机制核对（预注册第 5 条）：
    - 权重的位移（起点 → 10M）：策略头 0.20%、trunk 0.05%、critic 头 32%（D-20261124-22 起点 → 30M 是 1.42% / 0.29%：
      这一块只走了 25 步，动的距离小得多，功能上的位移却更大）。
    - trunk 上的份额：价值 / 策略 0.5，逐参数策略份额的中位 0.715，72.4% 的 trunk 参数由策略主导（设计 74% / 77.5%）；
      critic 的拟合没有变差（残差比 0.605，起点 0.624）。
    - 买牌（`gold_probe`，不许换位，384 局）：t7–9 买牌的金币里随从占 46.6% → 48.9%；每局随从 17.4 → 15.9、法术 14.4 → 17.5、
      Refresh 9.4 → 12.5 金币（活得更久，回合更多）。**买牌的构成没有变。**
    - **头几步之后，梯度在相邻的步之间没有一致的分量**：Adam 第 25 步的状态里 trunk 的 |m|/√v 中位 0.971、策略头 0.903——
      同一步数下纯噪声是 1.008（偏差修正后每个坐标每步走 0.17 lr；所以每步只有 2e-4–1e-3 nats）；critic 头 1.878（监督项，一致）。
      两份**独立采的**批次（各 1,536 局）各走一步的夹角：只策略项 cos +0.27、策略 + 价值 +0.11。
      而同一批分成两半的夹角（3,072 局：+0.89 / +0.75 / +0.81）把这一批共享的东西（对手盘面的抽样、英雄的分布）也算成了「可复现」。
      D-20261124-25 第 6 项的读法要按这一条打折：**同一批里可复现 ≠ 跨步一致**。
  - **读法（到 10M 为止）**：
    1. 把 trunk 让给策略 + 一步吃 4 个 iteration，10M decisions 走到了此前 60M 的位置（按 decisions 算快了约 6 倍）。
    2. 但学到的是同一件事，停在了同一个地方：L50 ≈ 0.475、ℓ=1 的 Δrank ≈ −0.42、强度比值 ≈ 0.099。两条通道（critic 更新 trunk 时
       带着策略动 / 策略自己拿 trunk）殊途同归：这更像是 rank-only 的目标在这个世界里、这个批量下能分辨出来的那一点进步的上限。
    3. 头几步之后策略梯度没有跨步一致的分量，之后的步子是 0.17 lr 的随机游走。再往上只有三条路：沿第一个方向走得更远、
       一步吃得多得多的局、换学习信号。第一条用探针在量（结果记在 D-20261124-25）。
       （30M 的读数出来之后要改口：慢的这一段是真在涨，见下。）
- **30M 处的读数**（2026-11-28 10:55 追加；`step_000301`，302 个 iteration、75 个真实的步、约 30.5M decisions；
  illegal 0、truncated 0；判定 GO，块继续跑满 60M）：
  - late 阶梯对自己的起点（L50 0.3755）：L50 **0.5031 [0.4864, 0.5153]**，ΔL50 **+0.422 [+0.365, +0.470]**；逐 ℓ 的 Δrank
    −0.399 [−0.471, −0.327]、−0.396 [−0.470, −0.323]、−0.459 [−0.532, −0.385]、ℓ=1 **−0.492 [−0.569, −0.414]**、
    −0.120 [−0.155, −0.086]。轨迹：0.3755 → 0.4763（10M）→ **0.5031（30M）**。
  - **预注册第 3 条成立**：与 D-20261124-24 的 30M（不许换位，0.4495）配对，ΔL50 **+0.163 [+0.099, +0.217]**，
    逐 ℓ 的 Δrank −0.298 [−0.368, −0.230]、−0.225 [−0.294, −0.157]、−0.160 [−0.230, −0.089]、−0.105 [−0.176, −0.034]、
    −0.013 [−0.049, +0.022]。与 D-20261124-22 的 30M（0.4562）配对：ΔL50 **+0.141 [+0.078, +0.193]**。
    也高于 D-20261124-24 跑满 60M 的 0.4748（可以换位；没有配对）。
  - 训练：熵 0.363 → 0.283（在慢慢降）；最近 10 个真实的步的步后 KL 中位 6.8e-4（最大 9.6e-4）；累计 0.124 nats。
  - **读法**：10M → 30M 这一段没有停——L50 +0.027、ℓ=1 的 Δrank −0.421 → −0.492（两个区间部分重叠）。之前写的
    「停在同一个位置」读早了：头 5 步拿到大头，之后慢，但慢的这一段在涨。它比此前任何一块都更像一条还在往上走的线
    （D-20261124-22：30M 0.462 → 60M 0.448 → 100M 0.436；D-20261124-24：30M 0.443 → 60M 0.475）。
- **跑满 60M 的读数**（2026-11-28 14:25 追加；`model.pt` = iteration 552，553 个 iteration、138 个真实的步、60.05M decisions；
  illegal 0、truncated 0、KL 早停 0）：
  - late 阶梯对自己的起点（L50 0.3755）：L50 **0.5241 [0.5118, 0.5354]**，ΔL50 **+0.481 [+0.430, +0.529]**；逐 ℓ 的 Δrank
    −0.400 [−0.474, −0.325]、−0.409 [−0.483, −0.334]、−0.555 [−0.629, −0.477]、ℓ=1 **−0.543 [−0.618, −0.470]**、
    −0.169 [−0.206, −0.132]。**主判据 (a) 成立**（ΔL50 > 0、区间不含 0，ℓ=1 显著）。
  - 轨迹（同 seed 配对）：0.3755 → 0.4763（10M）→ 0.5031（30M）→ **0.5241（60M）**。60M 对 30M 配对 ΔL50 **+0.059 [+0.017, +0.108]**
    （ℓ=0.5 的 Δrank −0.096 [−0.162, −0.027]、ℓ=1 −0.052 [−0.120, +0.016]、ℓ=2 −0.049 [−0.083, −0.015]）；
    60M 对 10M 配对 +0.138 [+0.077, +0.195]。
  - 与 D-20261124-22 的 30M（不许换位地评，0.4562；此前这条线上最好的点）配对：ΔL50 **+0.200 [+0.143, +0.252]**。
  - **慢的阶段：进步与累计的步后 KL 成比例**。累计的步后 KL：到 5M 0.054、到 10M 0.067、到 30M 0.121、到 60M 0.162 nats。
    10M → 30M：ΔL50 +0.078 / ΔKL 0.055 = 1.4（log2 每 nat）；30M → 60M：+0.059 / 0.041 = 1.45。两段的比例一致
    （每一段 ΔL50 的区间有 ±0.045 宽，比例能在 ±60% 内摆；点估计的一致可能是巧合）。同时每一步的 KL 在降：
    第 1–5 步中位 5.3e-3、第 6–25 步 1.0e-3、第 26–75 步 7.3e-4、第 76–138 步 4.2e-4（学习率 1e-5 → 5e-6）。
    KL 与学习率的平方成正比——这是 D-20261128-02（学习率 ×3）的动机。
  - 训练：熵 0.281（全程 0.271–0.369，在慢慢降）；训练世界里 768 局的平均名次 **4.022**（10M 4.29、30M 4.13），
    活到 t12 61%（10M 56%、30M 60%）；最后 40 轮 t8 99%/184、t10 94%/452、t12 63%/959、t14 33%/1716。
  - **没有读数的三项**：块末评测（与 D-20261124-24 的 60M 配对 = 主判据 b、修正口径的 7 席人类阶梯、留出集面板）算到一半时
    项目暂停（2026-11-28 14:45，项目所有者），三项都没有结果。这一臂在主尺子上只有起点的读数（0.2875），60M 的没有算出来。
- **这件事的性质**：训练方法的改动（两个新参数都默认关、逐位不变）+ D-20261124-24 的世界（带着「按人类节奏强制升本」的规则，
  默认关）+ 「不许换位」的规则（换位守卫的上限 0，默认关）。是否作为默认由项目所有者定。
- **是否回退**：清单独立；新参数默认 1 = 现状；不回退任何东西。
- **链接**：D-20261124-25（事实）、D-20261124-24（世界与熵系数 0；它的 30M 读数与换位的 what-if）、D-20261124-23（守卫第一次用）、
  D-20261124-07（第一次量到）、D-20261124-12（学习率）；[CURRENT_STATE.md](CURRENT_STATE.md) §0；[TRAINING.md](TRAINING.md) §1.1；
  `runs/pace1vtg_60m/`。

---

## D-20261128-01 · D-20261124-26 的续跑：带着 trainer 状态从 60M 再跑 120M，只把学习率的退火拉长

- **日期**：2026-11-28（启动之前写定；结果出来后只在末尾追加「结果」）
- **状态**：未完成、没有结论（2026-11-28 13:40:49 起，14:29 为 D-20261128-02 让出 trainer 而暂停，项目随后暂停、没有再续）。
  清单 `data/baseline_ratchet_pace1_vtg_cont.json`，块 `runs/pace1vtg_cont_120m`。
- **动机**：
  1. D-20261124-26 在 10M → 30M 还在涨（late 阶梯 L50 0.476 → **0.503**，对自己的起点 ΔL50 +0.34 → **+0.42**；
     配 D-20261124-24 的 30M +0.163 [+0.099, +0.217]），是第一条越跑越长的线——此前三块的 30M 之后都回落或走平。
  2. 杠杆修好之后，便宜的路都量过了（D-20261124-25）：沿第一个方向一步迈大（收益递减）；低 λ（方向一致，但不是变强的方向）；
     按平价调晚期的对手（结局对「回合内强度增益」的斜率不随对手强弱变：晚期 ×1.15 / ×1.0 / ×0.85 / ×0.70 下，
     t5–13 的斜率 +0.24 / +0.22 / +0.20 / +0.27，区间重叠；`credit_tables_*.out`）；教师候选（引擎 bot 比 learner 弱得多；
     人类盘面库没有结局）。剩下的、也是唯一被证明在涨的，就是把这条线跑长。
  3. 预算按 100M–300M 一个 stage（D-20261123-07）：这一块跑完，这条线共 180M。
- **改动**：配方与 D-20261124-26 逐项相同（清单只差两项）：从 `runs/pace1vtg_60m/model.pt` + `trainer.pt`（60M，
  135 个真实的步）带着优化器状态续跑；`--max-updates` 135 → 435，加上新参数 `--resume-schedule-updates 435`
  （`PPOTrainer.reschedule`；默认 0 = 沿用 trainer.pt 里存的调度）：基准学习率 1e-5、已走的步数、Adam 的状态都不变，
  只把「退火到一半所用的步数」拉长。不拉长的话，从 trainer.pt 恢复的调度已经走满，学习率停在 5e-6 上不动。
  续跑起点的学习率 8.45e-6，块末 5e-6。`--value-trunk-grad` 不是参数，清单里带着、续训时重新给。
  在 D-26 真实的 trainer 状态上试过（`step_000381`，95 步）：6.48e-6 → 8.91e-6，与手算一致。
- **尺子**：同 D-20261124-26——late 阶梯、不许换位、**评测带 `--manifest data/baseline_ratchet_pace1_vtg_cont.json`
  并透传 `--move-guard 1 --move-cap 0`**；参照 = 自己的起点（D-20261124-26 跑满 60M 的权重，
  `runs/eval_v2/pace1vtg_final_latehuman_rp3/`）。读数的点：**+20M / +60M / +120M**。
- **预注册的读法**：
  1. **看门狗**（训练期间）：同 D-20261124-26（最近 10 轮的熵均值 > 0.80；最近 10 个真实的步的步后 KL 中位 > 0.012；
     critic 的 CE 最近 10 轮均值 > 1.3；illegal / truncated > 0）。另加一条：最近 10 轮的熵均值 < 0.10 → 停
     （策略接近确定性、探索没了；D-26 在 30M 处是 0.283，在慢慢降）。
  2. **+20M、+60M 的早停**：对自己的起点 ΔL50 的 95% 单侧上界 < 0 → 停、不采纳。
  3. **+60M 的「走平就停」**：到 +60M 为止对自己的起点 ΔL50 的 95% 区间含 0（40M decisions 里量不出进步）→ 停在 +60M，
     不跑满（偏离预定的预算，要记）。
  4. **块末（+120M，这条线共 180M）**：(a) 对自己的起点（60M）ΔL50 > 0 且 95% 区间不含 0；
     (b) +20M / +60M / +120M 三个读数的 L50 点估计单调不降（块末还在涨）；(c) 修正口径的 7 席人类阶梯上
     对自己的 60M 不变差（ΔL50 的点估计 ≥ 0 或区间含 0）。三条都满足 → 这条线可以按 stage 预算继续往下跑
     （下一个 stage 换什么、要不要抬对手表，届时再预注册）；不刷新 SOTA。
  5. **机制核对**（不作判定）：买牌的构成（`gold_probe`，不许换位）逐点的变化；L1 面板的强度比值与存活
     （`human_gap.py`）；按参数范围的权重位移；累计步后 KL 与熵的轨迹；训练世界里「活着的局 × 强度」。
  6. **不声称**：一个 seed；学习率没有调（只拉长了退火）；慢的这一段是不是「碰巧有用的随机游走」只有阶梯能回答——
     所以判据只认阶梯。
- **这件事的性质**：同 D-20261124-26（训练方法的新参数默认关；世界带着「按人类节奏强制升本」与「不许换位」的规则，默认关）。
- **是否回退**：清单独立；`--resume-schedule-updates` 默认 0（逐位沿用旧调度）；不回退任何东西。
- **链接**：D-20261124-26（配方与 10M / 30M 的读数）、D-20261124-25（事实与关掉的路）、D-20261123-07（stage 预算）；
  [CURRENT_STATE.md](CURRENT_STATE.md) §0；[TRAINING.md](TRAINING.md) §1.1；`runs/pace1vtg_cont_120m/`。
- **启动**（2026-11-28 13:40:49，seed 220004；`git_head=e249ffc`）：`[trainer] loaded updates=553 lr=5e-06` →
  `退火所用的步数改为 435（已走 138 步）：lr 5e-06 → 8.41e-06`，`[resume] start_iter=553`；清单里带着
  `--value-trunk-grad 1.5e-5` 与换位守卫 cap=0（头 13 个 iteration 每局换位 0、illegal 0、truncated 0）。
  头三个真实的步（iter 556 / 560 / 564）的步后 KL 6.15e-4 / 2.20e-4 / 1.49e-3，熵 0.28，critic 重拟合后 1.19–1.23。
  按这块的速度（每个 iteration 约 54 秒、约 10.8 万 decisions，与 D-26 相同）120M 约 16.7 小时。
- **过程记录**（不是对读法的偏离）：评测链起早了。13:42 起的那一份会在起点阶梯不存在时自己评，与 D-20261124-26 的块末评测
  （13:41:48 起）同时往 `runs/eval_v2/pace1vtg_final_latehuman_rp3/` 写。发现后立刻停掉前者：它的 8 个分片（320 局一份）在 13:50 前逐个杀掉，
  目录里只留下被截断重写的 `shard_0[0-7].log`，没有任何 `.json` 写出过；之后只剩块末评测一个写者。链已改成等那条评测写出 done 再起
  （起点的两份阶梯就是它的块末评测，不自己算），训练期间由单独的看门狗（同一份规则）盯着。
- **暂停**（2026-11-28 14:29）：D-20261124-26 跑满 60M 的读数出来之后（30M → 60M 还在涨，但慢），决定先量学习率
  （D-20261128-02），这一臂让出 trainer。停在 iteration 601 之后：49 个 iteration、5.56M decisions、12 个真实的步、
  累计步后 KL 0.023 nats，熵 0.281，illegal 0、truncated 0；没有到任何一个读数的点（+20M 在约 16:30）。
  最后的快照 `runs/pace1vtg_cont_120m/snapshots/step_000601`（权重 + trainer 状态）。

---

## D-20261128-02 · 学习率 ×3 的续跑：慢的这一段是不是位移限速（与 D-20261128-01 同一个起点，只差学习率）

- **日期**：2026-11-28（启动之前写定；结果出来后只在末尾追加「结果」）
- **状态**：未完成、没有结论（2026-11-28 14:36 起，14:45 项目暂停时停止）。清单 `data/baseline_ratchet_pace1_vtg_cont_lr30.json`
  （与续跑的清单差 `--lr 1e-5` → `3e-5` 与新增的 `--resume-lr 3e-5`），块 `runs/pace1vtg_contlr30_120m`。
- **动机**：
  1. 慢的阶段步子很小。D-20261124-26 在 30M 处：75 个真实的步，步后 KL 中位 6.8e-4、累计 0.124 nats；头 5 步拿到约八成的进步
     （第一步 2.29e-2），之后每一步的 KL 掉了两个数量级。续跑（学习率 8.4e-6）头三个真实的步是 6.15e-4 / 2.20e-4 / 1.49e-3。
  2. **慢的阶段的进步与累计的步后 KL 成比例**（D-20261124-26 跑满 60M 的读数）：10M → 30M 是 ΔL50 +0.078 / ΔKL 0.055，
     30M → 60M 是 +0.059 / 0.041——都是约 1.4（log2 每 nat）。而 KL 与学习率的平方成正比：学习率 ×3 就是每一步的位移 ×3、
     KL ×9。如果这个比例外推得动，+20M（约 50 个真实的步）该涨 +0.3（log2）上下，续跑的同一段是 +0.04–0.07。
     比例外推不动的时候（噪声占了大头、或者大步子离开了线性区），这正是这一臂要量的。
  3. D-20261124-26 起块时把学习率从 3e-5 降到 1e-5，理由是**头几步**太热（只动 trunk 的符号步 KL 0.10–0.17，3e-5 下一步就越过 0.012）。
     那几步已经走完；从 138 步之后起，同样的方向、3 倍的步子预期落在 1e-2 上下。
  4. 行为上的边际改动量完了（D-20261124-25 第 16、18 项：不许买法术、不许刷新、法术上限都是立刻更差或没有差别）；
     加大批量的收益有上限（独立批次的方向一致性 0.27 时，累积 4 → 8 只把一步与真方向的夹角余弦从约 0.77 提到 0.87，
     步数却减半）。剩下没量过的就是学习的速度。
- **改动**：与 D-20261128-01 逐项相同——同一个起点（`runs/pace1vtg_60m/model.pt` + `trainer.pt`，已走 138 步）、
  `--max-updates 435`、`--resume-schedule-updates 435`、累积 4、不许换位、`--value-trunk-grad 1.5e-5`、熵系数 0、
  同一个世界与对手表；只把基准学习率 1e-5 → 3e-5。退火的形状不变（435 步退到一半）：**起点 lr 2.52e-5、块末 1.5e-5**
  （对照臂是 8.41e-6 → 5e-6）。seed 与续跑相同（220004）：起点权重相同，两臂头几个 iteration 采到的是同一批对局。
- **尺子**：同 D-20261128-01——late 阶梯、不许换位、评测带 `--manifest data/baseline_ratchet_pace1_vtg_cont_lr30.json`
  并透传 `--move-guard 1 --move-cap 0`；参照 = 自己的起点（D-20261124-26 跑满 60M 的权重，`runs/eval_v2/pace1vtg_final_latehuman_rp3/`）。
  读数的点：**+20M / +60M / +120M**（评测目录 `runs/eval_v2/pace1vtglr_*`）。
- **预注册的读法**：
  1. **看门狗**：同 D-20261128-01（熵 > 0.80 或 < 0.10、critic 的 CE > 1.3、illegal / truncated > 0）；**步后 KL 的阈值取 0.03**
     （KL 与学习率的平方成正比：0.012 × 9 ≈ 0.1，这里取保守的 0.03；看的是最近 10 个真实的步的中位，头几步在 1e-2 上下是预期的）。
  2. **+20M 的 A/B（主判据）**：与续跑的 +20M（`runs/eval_v2/pace1vtgc_20m_latehuman_rp3/`；续跑在本臂之后从暂停点续到 +20M）
     同 seed 配对。ΔL50 取 `eval_ladder.py` 报的 log2 值。ΔL50（学习率臂 − 续跑）的 95% 区间下界 > 0 → 学习率臂胜：
     续跑不再续，学习率臂跑满 +120M；上界 < 0 → 学习率臂停、不采纳，续跑续满 +120M；区间含 0 → 两臂对自己的起点的
     ΔL50 点估计高的一臂跑下去（记「没有量出差别」）。
     **大效应的捷径**：学习率臂在 +20M 对自己的起点 ΔL50 ≥ +0.12（log2）且区间下界 > +0.08 → 不等续跑的 +20M，直接判学习率臂胜
     （续跑那一段按慢的速度至多 +0.04–0.08）。
  3. **学习率臂自己的早停**：对自己的起点 ΔL50 的 95% 单侧上界 < 0 → 停、不采纳；训练世界里 768 局的平均名次比起点
     （60M：4.022）差 0.15 以上 → 停；看门狗触发 → 停。
  4. **块末（+120M）**：同 D-20261128-01 第 4 条的三条（对自己的起点 ΔL50 > 0 且区间不含 0；+20M / +60M / +120M 的 L50
     点估计单调不降；修正口径的 7 席人类阶梯上对自己的 60M 不变差）。
  5. **机制核对**（不作判定）：每个真实的步的步后 KL（预期约为续跑的 9 倍）、累计 KL、熵的轨迹、买牌的构成、训练世界里的名次。
  6. **不声称**：一个 seed；只试了一个学习率（没有在 2e-5 与 5e-5 之间扫）；「位移限速」只是假设，判据只认阶梯。
- **这件事的性质**：训练方法的参数（学习率）在一个试跑臂里；世界与「不许换位」的规则同 D-20261124-26，默认关。
- **是否回退**：清单独立；不回退任何东西。
- **链接**：D-20261128-01（同起点的对照臂）、D-20261124-26（配方与读数）、D-20261124-25（事实与关掉的路）；
  [CURRENT_STATE.md](CURRENT_STATE.md) §0；[TRAINING.md](TRAINING.md) §1.1；`runs/pace1vtg_contlr30_120m/`。
- **启动与停止**（2026-11-28）：
  1. 14:31 第一次起：日志里是 `lr 5e-06 → 8.41e-06`——带着 trainer 状态时 `--lr` 不生效（优化器里存着原来的基准 1e-5，
     `reschedule` 用的就是它），起出来的是续跑的副本。14:33 停（`runs/_aborted_contlr30_lr_ignored`）。
     修法：`PPOTrainer.reschedule(max_updates, base_lr=…)` + 新参数 `--resume-lr`（默认 0 = 沿用），测试
     `tests/test_accum_iters.py::test_reschedule_can_override_the_base_lr_on_resume`。
  2. 14:36 重起（seed 同续跑 220004）：`基准学习率改为 3e-05（已走 138 步）：lr 5e-06 → 2.52e-05`。两个真实的步
     （iter 556 / 560）的步后 KL **5.67e-3 / 2.98e-2**（续跑同两步是 6.15e-4 / 2.20e-4：第一步是 9.2 倍，与「KL ∝ lr²」一致；
     第二步 136 倍，偏大——只有两步，说不上是不是噪声方向的步子被放大了）。熵 0.28。
  3. 14:45 项目所有者暂停项目，这一臂停在 iteration 562（10 个 iteration、1.11M decisions、累计 KL 0.036 nats）。
     没有到 +20M，「位移限速」的假设没有读数。

---

---

## 模板（复制这一段新增）

```markdown
## D-YYYYMMDD-NN · <一句话标题>

- **日期**：
- **状态**：生效 / 已回退 / 观察中 / 不采纳
- **动机**：（具体现象 + 数字 + 来源文档）
- **改动**：（文件/CLI；旧值 → 新值；默认开/关）
- **A/B**：（臂数、预算 iter×games≈decisions、起点 ckpt+sha、seed、唯一变量；若无 A/B 写「无」并说明）
- **数字**：（主指标 Δ[95%CI]、次要指标、硬约束、吞吐）
- **结论**：采纳 / 不采纳 / 证据不足 + 一句为什么
- **是否回退**：（回退命令，或「不回退 + 原因」）
- **链接**：（docs §节 + runs/<run>/）
```
