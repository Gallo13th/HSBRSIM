# docs 索引（2026-11-28 项目暂停时）

> 规则：本目录只放**当前有效**的文档；已被新结论取代或一次性完成的报告在 [`_history/`](_history/README.md)，**不删除**。
> 根级契约见 [`../AGENTS.md`](../AGENTS.md)、[`../README.md`](../README.md)。历史文档描述的是成文时的状态，
> 其中提到的脚本与数据可能已不存在。

## 从哪里开始

1. [CURRENT_STATE.md](CURRENT_STATE.md) —— **唯一现状来源**：基线是什么、怎么来的、门禁状态、未决风险。
2. [TRAINING.md](TRAINING.md) —— 训练一块、判定 SOTA 的操作指南。
3. [DECISIONS.md](DECISIONS.md) —— 决定与结论：2026-11-28 的精简版（暂停时的状态、量到的事实、关掉的路、从哪里接）；
   带预注册与逐步读数的全文在 [`_history/DECISIONS_full_2026-11-28.md`](_history/DECISIONS_full_2026-11-28.md)。
4. [ROADMAP.md](ROADMAP.md) —— 工作顺序与判据。
5. [RL_FORMALIZATION.md](RL_FORMALIZATION.md) —— **形式化定义与数学推导**：随机性的结构、策略梯度与方差、评测统计、
   GRPO 一族的适用性、候选训练方案及其判据。讨论训练方案前先读它。

## 按职责

| 职责 | 文档 |
|---|---|
| 现状 / 决策 / 协作 | **CURRENT_STATE**、**ROADMAP**、**DECISIONS**、AGENT_TEAM、**RL_FORMALIZATION**（训练方向的形式化依据） |
| 上手与训练 | QUICKSTART、**TRAINING**、TRAINING_DESIGN（搜索与训练的完整设计，部分未实现） |
| 性能 | TRAINING_COMPILE、TRAIN_THROUGHPUT、PERF_COLLECT、ACTOR_RUST_OPTIONS |
| 架构 / 引擎 / 数据 / 契约 | ARCHITECTURE、ENGINE、DATA、ACTION_OBS、AT_LAYOUT_CONTRACT、VERIFICATION、INTERFACE_AUDIT（11-04 的审计快照） |
| 37.2.0 升级 | **UPGRADE_37_2_0**（2026-12-02 的拆分/估时/里程碑计划，**未实施**；当前基线仍是 37.0.2.256589） |
| 评测 | EVAL_PANELS、WEIGHTED_EVAL、STRENGTH_CALIBRATION、BOT_STRENGTH_CURVES、PRESSURE_AUDIT、CARD_IMPACT |
| 当前对手分布 | HUMAN_BOARD_OPPONENT、FIDELITY_INJECTION |
| AutoTavern 对标 | AUTOTAVERN_REFERENCE、AUTOTAVERN_PAPER_TRAINING、AUTOTAVERN_HUMAN_DATA、AZ_AUTOTAVERN_MODEL_TRANSFER、TAVERNBENCH |
| 搜索（未进入训练主线） | AZ_MCTS_SELFPLAY_DESIGN、AZ_IMPERFECT_SEARCH_DESIGN、INFERENCE_SEARCH |
| 人类对战界面 / 竞技场 / 实时代打 | HUMAN_ARENA、HUMAN_ARENA_UI_SPEC、HUMAN_ARENA_UI_SPEC_V2、ARENA、ARENA_GUARD、LIVE_UI_AUTOMATION_PLAN |
| 攻略原文 | HSBG（31 套阵容，`data/comp_plans.json` 的来源） |

## 带日期的文档

下面这些文档成文时引擎数据还是 37.0.0.255790，每份的文件头都加了 2026-11-23 的说明；正文里的版本号与「现状」描述按当时保留。
当前数据版本是 **37.2.0.258741**（2026-12-02 全量补全中），以 `DATA.md` 与 `UPGRADE_37_2_0.md` 为准。

- 审计与对标：INTERFACE_AUDIT、AUTOTAVERN_REFERENCE、AUTOTAVERN_PAPER_TRAINING、STRENGTH_CALIBRATION、ARENA、TAVERNBENCH、HUMAN_ARENA_UI_SPEC
- 搜索与训练设计：AZ_MCTS_SELFPLAY_DESIGN、AZ_IMPERFECT_SEARCH_DESIGN、TRAINING_DESIGN —— 设计中的大部分搜索能力尚未实现，文件头列了实现状态

> 惯例：改结论先改 `DECISIONS.md`，再改设计文档；文档中文、UTF-8。
