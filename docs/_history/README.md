# docs/_history — 历史报告归档区

> 建立于 **2026-11-04**（P1 清理，Lead 批准）。规则：`docs/` 只放**当前有效**的设计/契约/台账；
> 已被新结论取代或一次性完成的报告移入本目录，**不删除**，保留原文与 git 历史。
> 所有入链已改为 `docs/_history/<name>.md`（docs/ 内相对链接为 `_history/<name>.md`）。

## 归档清单（23 篇）

| 文档 | 归档理由 |
|---|---|
| `STAGE3_PLAN.md` | 旧 stage-3 可执行配方，已被 s73 干净配方取代 |
| `STAGE5_REPORT.md` | stage-5 阶段报告（100M decisions） |
| `STAGE6_REPORT.md` | stage-6 阶段报告（90M decisions） |
| `TRAINING_RUN_2026-10-27.md` | 1h tiny 试训负结果 |
| `THROUGHPUT_FINAL_REPORT.md` | 10-28 吞吐战役终版报告 |
| `THROUGHPUT_PLAN.md` | 10-28 吞吐调研计划 |
| `THROUGHPUT_TIMELINE.md` | 单 iteration 时间轴分析 |
| `TRAINING_THROUGHPUT_NOTES.md` | 吞吐笔记（异步 C0 评测/多 GPU actor） |
| `COMPUTE_BENCHMARK.md` | 18M/4 GPU 旧基准 |
| `COMPUTE_PLAN_4GPU.md` | 旧 4 GPU 长训练计划 |
| `RESOURCE_PROFILE.md` | 资源时间轴 profile |
| `ASTRA_FINAL_REVIEW.md` | GPT-6 Astra 终审（一次性） |
| `REVIEW_PPAI.md` | 同上（2026-10-28） |
| `REVIEW_PLATEAU.md` | 平台终审 6.34–6.45 |
| `REVIEW_LIBRARY_POOL.md` | 镜像对手库终审 |
| `REVIEW_MIRROR_SNAPSHOT.md` | 快照镜像终审 |
| `REVIEW_TRAJECTORY_LIBRARY.md` | 轨迹镜像库 v2 终审 |
| `REVIEW_RUST_COLLECTOR.md` | Rust collector spike 终审 |
| `RUST_COLLECTOR_PLAN_2S.md` | 已停的追 2s 方案 |
| `MERGE_CHECKLIST.md` | 并行 agent 时代合并清单 |
| `HUMAN_PLAY_3GAMES.md` | 人类手打 3 局一次性分析 |
| `HUMAN_TRACE_CHECK.md` | 5 条模型侧结论轨迹核对 |
| `FIRESTONE_MIX_AB.md` | s13→s14 Firestone 混池 A/B（结论已进 DECISIONS/EXPERIMENTS） |

## 恢复方式（任一篇）

```bash
git mv docs/_history/<name>.md docs/<name>.md
# 再把引用改回：docs/_history/<name>.md -> docs/<name>.md；docs 内 _history/<name>.md -> <name>.md
git grep -l "_history/<name>.md" -- docs README.md scripts
```

## 2026-11-28 归档（5 篇，项目暂停时的压缩）

现行文档改写成了压缩版；下面是压缩之前的全文，描述的是各自成文时的状态（其中提到的派生清单、对手表与
试跑块的权重已在 2026-11-28 删除，清单在提交 `0da86ec` 里）。

| 文档 | 内容 |
|---|---|
| `DECISIONS_full_2026-11-28.md` | 全部决定的预注册与逐步读数（D-20261028-01 到 D-20261128-02，约 3,100 行） |
| `CURRENT_STATE_full_2026-11-28.md` | 11-24 至 11-28 的现状长文（含试跑过程的中间读数） |
| `ROADMAP_full_2026-11-28.md` | 工作顺序与各项的过程读数 |
| `EVAL_PANELS_full_2026-11-28.md` | 评测面板说明全文（含旧协议时期 `human_panel_eval.py` 的协议与试跑臂的 late 阶梯） |
| `TRAINING_full_2026-11-28.md` | 训练指南全文（含各试跑臂的配方说明） |
| `AGENTS_full_2026-11-28.md` | 压缩之前的 AGENTS.md（开头是流水式的现状） |

## 2026-11-23 归档（102 篇，基线重置清理）

现状一律以 `docs/CURRENT_STATE.md` 为准；下列文档描述的是各自成文时的状态，
其中提到的脚本、数据和 run 可能已删除，路径按成文时保留、不再更新。

| 类别 | 文档 |
|---|---|
| B01–B14 实验 | `B03_DESIGN` … `B11_DESIGN`、`B13_DESIGN`、`B14_DESIGN`、`STAGE300M_RUN`、`STAGE300M_MONITOR`、`STAGE300M_REPORT`、`THROUGHPUT_300M`、`TRAINING_CURVE_300M`、`RETRO_B08_B11`、`DEV_STATUS_2026-11-10`、`EXPERIMENTS`、`CLEANUP_PLAN`、`CLEANUP_DONE`、`TRAINING_STACK` |
| B15 实验日志与回放课程 | `B15_AUDIT_AND_PLAN`（11-11 到 11-22 的追加式日志，SOTA 的来龙去脉在此；现状已提炼进 `CURRENT_STATE.md`）、`B15_SINGLE_COMP_CURRICULUM`、`B15_SEARCH_DISTILL_PLAN`、`B15_COMP_MATCH_REWARD`、`B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM` 及其 `_BRIEF`、`_V2`、`_REVIEW`、`_REVIEW_V2/V3/V5/V6/V7` |
| 评审与计划（已执行或已取代） | `ASTRA_REVIEW_2026-11`、`BUG_AUDIT_SOL`、`RECIPE_IDEAS_REVIEW`、`PROJECT_MEMORY`、`RESEARCH_PLAN_V2`、`TRAINING_PLAN_V2`、`TRAINING_RUNTIME_HANDOFF`、`MULTISTAGE_TRAINING`、`RUST_COLLECTOR`、`QUICKSTART_STAGE1`（旧 stage-1 的上手说明）、`GRPO_COMP_PILOT` |
| 奖励与信用分配 | `REWARD_SHAPING`、`TIER_TARGET`、`CREDIT_ASSIGNMENT`、`CURRICULUM`、`CURRICULUM_SCALING`、`OBS_CREDIT_DISCUSSION`、`REWARD_OBS_AUDIT`、`BOARD_RAMP`、`ACTION_SEQUENCE_AUX` |
| 行为克隆与 DPO | `BC_PRETRAIN`、`BC_AUX`、`BC_DATA_FEASIBILITY`、`BC_12000_EVAL`、`DPO_UPGRADE`、`ARCHETYPE_BIAS`、`HUMAN_ACTION_RECIPE`、`HUMAN_DEMO_LIBRARY`、`FIRESTONE_REPLAY_INGEST`、`EXTERNAL_ASSETS_EVAL` |
| 复利、沙盒与缩放 | `CARRIER_SCALING`、`SCALING_SIGNAL`、`GATE_ACTION_BUFF`、`COMPOUND_BC`、`COMPOUND_CHAINS`、`COMPOUND_INCOME`、`COMPOUND_SCRIPT`、`COMPOUND_TEACHER`、`ECONOMY_SANDBOX`、`ECONOMY_CEILING`、`SANDBOX_ECON`、`COMBAT_SANDBOX`、`FULL_GAME_TRANSFER`、`CHAIN_FUNNEL` |
| 阵容脚本与买卡偏置 | `COMP_SCRIPTS`、`COMP_SCRIPTS_V2`、`COMP_SCRIPTS_FULL`、`COMP_SCRIPTS_TRAINING`、`COMP_SCRIPT_SEATS`、`COMP_SCRIPT_AB`、`COMP_LINES_TINY`、`EIGHT_SCRIPT_BOTS`、`BOARD_PROBLEMS`、`POSITION_ACTION_AUDIT`、`MOVE_GUARD` |
| 对手池、镜像与行为混合 | `LIBRARY_SEATS`、`LIBRARY_POOL_PLAN`、`MIRROR_SNAPSHOT_DESIGN`、`MIRROR_PROBE_DIAGNOSIS`、`BEHAVIOR_MIX_PPO` |
| 搜索蒸馏与小专家 | `SEARCH_DISTILL_THEORY`、`SEARCH_EXIT`、`STOCHASTIC_SEARCH`、`EXPERT_INJECTION_THEORY`、`SMALL_EXPERT_CURRICULUM`、`SMALL_EXPERT_DISTILL`、`SMALL_FULLGAME_RL`、`B15_SEARCH_DISTILL_PLAN`、`B15_SINGLE_COMP_CURRICULUM` |

清理本身的审计记录：`CLEANUP_BASELINE_RESET_2026-11-23.md`。

## 仍然有效的相邻项

`INTERFACE_AUDIT.md` 留在 `docs/`（接口契约审计）。
