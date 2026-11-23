# scripts — 入口脚本

2026-11-23 清理后只剩 110 个左右，按用途分组如下。已退役线路的脚本已删除，需要时从 git 历史取回
（删除提交 `036bb2b`）。历史文档里提到的 `train_block_clean.sh`、`run_stage300m*.sh`、`chain_300m.sh` 都不在了。

## 训练与基线

| 脚本 | 用途 |
|---|---|
| `train_baseline.sh` | **唯一训练入口**。读 `data/baseline_sota.json` 渲染命令，只允许块级覆盖；`--check`、`--dry-run` |
| `baseline.py` | 基线清单的 `render` / `check` / `env` |
| `eval_sota_panel.sh` | **旧协议的 SOTA 面板**（`--policy-rng legacy`，320 局 cap1.15，逐局复现 4.4875）；只用于核对基线清单，不再用于判定 |
| `train_entity_sync.py` | 训练主程序（342 个 argparse 参数，基线只用其中约 80 个） |
| `sample_sota_pool.py` | 从 `data/sota_pool.json` 抽冻结对手 |

## 评测

| 脚本 | 用途 |
|---|---|
| `eval_panel_sharded.py` → `quality_monitor.py` | **现行判定面板**：按 seed 分片并行（默认 16 片、2,560 局），每局重播种策略随机数；默认 `--preset holdout` 补上标准对手参数与留出集（`--preset none` 全部自己给）；`--compare` 先核对两个面板的口径（不同写「不可比」），再做同 seed 配对与预注册判定 |
| `eval_ladder.py` | **固定阶梯**（对手目标强度 = level × 参考表，默认 0.5/1/2/4）：量绝对进度，输出每个 level 的名次与 `L50` |
| `eval_panel.sh` → `quality_monitor.py` | 96 局库内面板（`legacy` 随机数，不带 cap，只看趋势） |
| `human_panel_eval.py`、`c0_gate.py`、`c0.py` | 11 月初的 human / bot 面板协议（512 局配对） |
| `eval_bot_panel.sh` | 8 席纯 bot 面板 |
| `async_eval.py`、`quality_watch.py`、`stage_monitor.py`、`point_report.py` | 训练内异步评测、ckpt 监控、曲线报告 |
| `eval_az_checkpoint.py`、`h2h_eval.py`、`exam_paired_eval.py`、`exam_summary.py`、`paired_panel_delta.py` | 单点评测、对战、配对 bootstrap |
| `bot_strength_curves.py`、`bot_weighted_eval.py`、`calibrate_strength.py` | 强度与加权评估 |
| `probe_frozen_strength.py` | 冻结对手是不是真的更强 |

## 门禁与冒烟

`verify_all.py`、`run_tavernbench.py`、`bootstrap.sh`；
搜索栈冒烟：`az_selfplay_smoke.py`、`az_eval_search.py`、`train_az_ppo.py`、`train_az_ppo_loop.py`、`eval_az_checkpoint.py`。

## 分析、审计与绘图

- 对局分析：`card_impact.py`、`trinket_impact.py`、`top2_lineups.py`、`show_lineups.py`、`t9_compare.py`、
  `tier_probe.py`、`tier_split_eval.py`、`amp_count.py`、`real_board_decompose.py`、`analyze_stage1.py`、`point_trend.py`
- 保真与规则审计：`mechanics_audit.py`、`mechanism_audit.py`、`fidelity_injection_audit.py`、`pressure_audit.py`、`support_coverage_audit.py`
- 绘图与性能：`plot_*.py`（8 个）、`bench_*.py`（8 个）、`resource_sampler.py`、`measure_rss.py`

## 人类数据与对战界面

`import_real_library.py`、`build_fidelity_library.py`（人类盘面库的构建脚本）；
`human_arena.py`、`build_arena_card_map.py`、`arena_agent.py`、`arena_client.py`；
实时代打：`livebot.py`、`live_pilot.py`、`live_bridge_pilot.py`（后两个依赖的 `hsbg/live/turn_search_live.py` 目前 import 会失败）。

## 休眠线路的工具（代码保留，基线中全部关闭）

- 阵容规格与买卡：`comp_scripts.py`（`train_entity_sync.py` 运行时会加载）、`comp_lab.py`、`comp_metrics.py`、`comp_match.py`、
  `comp_state_ab.py`、`comp_handover.py`、`policy_hybrid.py`、`compound_script.py`、`engine_ceiling_probe.py`、`build_archetype_table.py`
- 场面题：`build_board_problems.py`、`merge_board_problems.py`、`audit_board_problems.py`、`board_problem_probe.py`
- 镜像与轨迹：`capture_trajectory.py`
- 统计辅助：`carrier_common.py`（`quality_monitor.py` 的 bootstrap CI）、`carrier_teacher.py`（`economy_sandbox` 的延迟 import）
- B15 回放课程（暂停）：`b15_*.py`、`build_comp_replay_curriculum.py`、`run_comp_curriculum.py`
- GRPO pilot（暂停）：`grpo_comp_pilot.py`

这些脚本存在是因为仍被保留的代码或测试依赖，或者是一条暂停中的线路。它们不是当前配方的一部分。
