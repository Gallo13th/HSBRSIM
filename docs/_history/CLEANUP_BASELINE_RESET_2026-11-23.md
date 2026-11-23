# 清理审计：基线重置（2026-11-23）

> 一次性记录。分支 `cleanup/baseline-reset`，从 `master` 的 `768c732` 分出。
> 决策见 [`../DECISIONS.md`](../DECISIONS.md) D-20261123-01 到 -06；现状见 [`../CURRENT_STATE.md`](../CURRENT_STATE.md)。

## 1. 做了什么

| 步骤 | 提交 | 内容 |
|---|---|---|
| 快照 | `99affca` | `.gitignore` 修复（`.pt` → `*.pt`；新增 `_incoming*/`、`artifacts/`、`.zcode/`）；把工作区 52 个未提交文件原样入库（B15 回放课程线 43 个新文件 + 8 个已修改文件 + `.gitignore`）。此后所有入库内容的删除都可回退 |
| 镜像清理 | `a4e924e` | 删除 1790 个已入库的陈旧镜像文件 |
| 退役线路 | `036bb2b` | 删除 308 个已入库文件（脚本、模块、测试、数据） |
| 基线固化 | `87dc6b3` | `data/baseline_sota.json`、`scripts/baseline.py`、`scripts/train_baseline.sh`、`scripts/eval_sota_panel.sh`、测试 |
| 文档与收尾 | 见 `git log` | 102 篇文档归档、现状文档重写、版本串更正、`--help` 修复、旧入口移除、本记录 |

## 2. 删除清单

### 2.1 已入库、可从 git 历史取回

| 类别 | 数量 | 内容 |
|---|---:|---|
| `scripts/` 下的整仓镜像 | 1790 | `scripts/{data,docs,tests,rust,benchmarks,tools,_history,.github,.remote,.tmp_trace,.tmp_undo,rollouts,_archive}`；顶层 135 个 `.md`、93 个 `test_*.py`、`conftest.py`/`pyproject.toml`/`Makefile`/`requirements.txt`/`metrics.py` 副本与一次性输出；`data/real_library/{data,scripts}/` 与 21 个旧 `.md` |
| 已退役线路的脚本 | 169 + 1 | s 系列启动器与 A/B shell、`run_stage300m*.sh`、`train_block_clean.sh`、复利/沙盒/缩放、搜索标签与 A/B、Firestone 与 BC、外部资产评测、阵容脚本等；收尾时又删了 `train_stage1.sh`（它调用已删除的 `train_bc_bot.py`） |
| `tools/` 的 B06–B13 运维脚本 | 25 | `watchdog_b0*`、`relabel_b0*`、`eval_b0*_panels.sh`、`resume_b11_when_gpu.sh` |
| 训练模块 | 6 | `batchenv_collect`、`search_exit`、`small_expert`、`small_expert_distill`、`compound_prior`、`combat_sandbox` |
| 测试 | 13 | 只删被测对象已删除的：`test_az_search_exit`、`test_small_expert*`、`test_compound_prior`、`test_combat_sandbox`、`test_carrier_scaling`、`test_compound_bc`、`test_compound_script`、`test_bc_pretrain`、`test_bc_move_supervision`、`test_comp_sandbox`、`test_mix_human_libraries`、`test_b14_ab_report` |
| 入库数据 | 95 个文件，约 400 MB | `data/search_labels*`（约 370 MB 搜索蒸馏标签）、`data/scaling/compound_bc`、`data/firestone_bc`、`data/external/human_12000`、`data/firestone_replays` 的入库文件 |
| `artifacts/` 的入库文件 | 32 | B15 回放课程的 manifest 与复盘 |

合计：入库文件 2887 → 765；入库体积 472.5 MB → 40.6 MB；`scripts/` 入库 1536 → 110。

### 2.2 未入库、不可恢复

| 对象 | 大小 | 依据 |
|---|---:|---|
| `artifacts/` 全部 | 232 GB | B15 回放课程的 capture 与 replay（57% 没有任何引用）。7 轮评审无一放行，SOTA 血统不依赖；可用保留的血统锚点重新采集 |
| `runs/` 下 1623 个 `.pt` 与 `.npz` | 132.8 GB | 已结束线路的权重。日志（`history.jsonl`、`summary.json`、`BLOCK_INFO.txt`、评测 JSON）全部保留 |
| `data/scaling/compound_bc` 等 BC 数据 | 约 4.1 GB | 复利与 comp BC，结论为负 |
| `data/firestone_replays/` 的原始回放 | 933 MB | Firestone 线已退役，可从上游重新抓取 |
| `data/real_library/` 的 Firestone 1000 / mixed / winner 库 | 约 82 MB | 混池否决、board-only 被 quasi_full 取代 |
| `_incoming_eval2/`、`_incoming_eval3/` | 75 MB | 一次性评测权重，依赖它们的脚本已删除 |

共释放约 362 GB（`/home/data` 可用空间 4.1 TB → 4.5 TB）。

`runs/` 里保留的 10 个权重（共 0.74 GB）：

```text
runs/b15_16m_dynamic_frozen_block2/model.pt            SOTA
runs/b15_16m_dynamic_frozen_block2/trainer.pt          SOTA 的 trainer 状态
runs/b15_16m_frozen_league_110_anchor0/eval/ckpt_020020446.pt    池 20M
runs/b15_16m_frozen_league_110_anchor0/eval/ckpt_050014872.pt    池 50M
runs/b15_16m_frozen_league_300m_v3/eval/ckpt_080009795.pt        池 old80M
runs/b15_16m_frozen_league_300m_v3/eval/ckpt_110023474.pt        池 old110M
runs/b15_16m_dynamic_frozen_block5/model.pt            池 block5
runs/b15_16m_cap_ppo_100m/eval/ckpt_020043328.pt       血统
runs/az_stage300m_b13/eval/ckpt_080005726.pt           血统
runs/az_stage300m_b13_base.pt                          血统
```

sha256 都记在 `data/baseline_sota.json`，`python scripts/baseline.py check` 校验。

### 2.3 进程

结束了 65 个孤儿 python 进程：11-20 与 11-21 被中止的 5 个训练 run 留下的 `multiprocessing` worker 与
`resource_tracker`（父进程为 PID 1，工作目录在本仓库），其中两个 worker 累计 CPU 已到 12 小时 46 分和 5 小时 50 分，
并占着 GPU 5、6 上各约 16 GB 显存。先按「本人 uid、父进程为 1、cwd 在本仓库、命令行含 multiprocessing」列出清单再 SIGTERM。

## 3. 计划之外额外保留的（删除会造成新的断裂）

| 对象 | 谁依赖它 |
|---|---|
| `scripts/__init__.py` | 10 个测试以 `import scripts.xxx` 加载入口脚本 |
| `scripts/carrier_common.py` | `quality_monitor.py` 的 bootstrap CI |
| `scripts/profiling.py`（模块 `hsbg/az/train/profiling.py`） | `bench_actor_batch.py` |
| `scripts/comp_lab.py` | `tools/gen_comp_bias_current.py`、`tools/patch_comp_beneficiary.py`（生成主脚本默认路径上的 `data/comp_bias_current_25.json`） |
| `scripts/comp_scripts.py` | `train_entity_sync.py:407` 运行时用 importlib 加载 |
| `scripts/carrier_teacher.py` | `hsbg/az/train/economy_sandbox.py:1556` 的延迟 import |
| `scripts/policy_hybrid.py` | `quality_monitor.py:903`、`human_panel_eval.py:169` |
| `scripts/comp_state_ab.py`、`comp_handover.py`、`comp_metrics.py`、`compound_script.py` | `tier_split_eval.py`、`comp_state_ab`、`point_report.py`、`mechanics_audit.py` |
| 场面题线的脚本与数据 | `ppo_trainer.py` 顶层 import 了 `board_problems`；3 个测试按路径运行这些脚本 |
| `scripts/capture_trajectory.py` | `test_mirror_snapshot.py` 运行它 |
| `hsbg/az/train/{economy_sandbox,sandbox_rollout,sandbox_search}.py` | `infer_search.py` 顶层 import |
| `data/scaling/` 顶层 3 个 json | `quality_monitor.py --carriers` 的默认输入；为了 320 局面板逐项复现而保留 |
| `data/real_library/library_firestone_recent.jsonl` | `test_human_board_pool.py` 直接读取 |
| B15 回放课程线的模块、脚本、测试 | 暂停中的线路，整条保留，默认关闭 |
| `hsbg/live/` | 2026-11-23 刚恢复的工作，未动 |

## 4. 测试改动

- `tests/test_b15_comp_review.py`：去掉对已删函数 `_comp_review_snapshot` 的 import 和 1 个用例。该函数在 `faae6f7` 已从
  `parallel_collect.py` 删除，遗留的 import 让整套 pytest 在收集阶段中断。
- `tests/test_human_arena.py`：replay → npz 用例改为内联的合并布局拆分，不再加载已删除的 `train_compound_bc.py`；用例的断言不变。
- `tests/test_human_panel_eval.py`、`scripts/quality_monitor.py`、`scripts/probe_frozen_strength.py`、`scripts/human_panel_eval.py`：
  默认 checkpoint 从已删除的 `champion_c0_*.pt` 改为 SOTA。
- `scripts/train_entity_sync.py:2133`：help 文本里的 `%` 转义为 `%%`，修复 `--help` 崩溃（rc 1 → 0）。
- `hsbg/az/train/library_pool.py`：一个 `NotImplementedError` 的消息里不再指向已删除的脚本。

## 5. 文档改动中的一次返工

第一次修链接的脚本有两个错误，已从 HEAD 原文重新生成修正：

1. 用「替换第一次出现」改写链接，显示文字与目标同名时改错了位置；
2. 第二版没有跳过外部 URL，把 163 份文档里的 `https://` 改成了 `https:/`。

第三版只改相对路径的目标，并处理 `<...>` 形式。复核方法：每份文档的外部 URL 集合与 HEAD 逐份比较（0 处差异），
现行文档的相对链接目标全部存在。此外修正了 4 条改前就坏的链接（`DECISIONS.md` 3 条、`AGENT_TEAM.md` 1 条）。

同一个脚本家族还把两个 CRLF 文件的换行符改成了 LF（`hsbg/az/train/economy_sandbox.py`、`docs/HUMAN_ARENA.md`），
都已按字节恢复，最终各自只差 13 行和 1 行内容。收尾时对所有已暂存文件做了一次「CRLF 行数与 HEAD 是否一致」的检查，
没有第三处。

## 6. 验证

| 项 | 改前（`768c732`） | 改后 |
|---|---|---|
| `cargo test --release --no-fail-fast -p hsbg-engine` | 45 个目标，44 通过，1 失败；932 项通过 | 相同 |
| `pytest tests -q` | 1 个收集错误 + 27 项失败 | 19 项失败，1213 通过，13 跳过 |
| 新增失败 | — | 0 |
| 消失的失败 | — | 9：1 个收集错误、1 项随线路删除、7 项因 `--help` 修复 |
| `run_tavernbench.py --check` | 26/26 | 26/26 |
| `python -m compileall`（hsbg、scripts、tests、tools） | — | 通过 |
| `train_baseline.sh --check` | — | 通过 |
| 冒烟：`train_baseline.sh`，1M decisions | — | rc=0；1,014,726 decisions；illegal 0、truncated 0、restart 0 |
| SOTA 320 局面板复现 | — | 91 个键相同，标量指标逐项相等 |

`verify_all.py --fast` 的结论是**未通过**（`ok: false`）：Rust 1 项与 pytest 19 项失败都是改前就有的，清单见
`CURRENT_STATE.md` §7。

## 7. 留下的尾巴

- `hsbg/live/` 的 3 个文件 import 会失败：`turn_search_live.py`、`live_pilot.py`、`live_bridge_pilot.py`。
- `train_entity_sync.py` 还有 342 个参数，其中约 260 个属于默认关闭的退役线路。
- 保留代码的 docstring 里仍有约 20 处提到已删除的脚本；`DECISIONS.md` 的历史条目里也有，作为历史记录不改编。
- `runs/` 7.6 GB 里除 10 个权重外都是旧实验的日志（单个 `history.jsonl` 最大 270 MB）。
- `.git` 有 443 MB 松散对象，没有执行 `git gc`。
- `data/scaling_teacher/`、`data/scaling_value/` 的本地文件（约 7 MB）不在批准的删除范围内，未动。
- 复现面板时，修正前的 `eval_sota_panel.sh` 没有传 `--out`，完整输出落到了默认路径 `runs/quality/quality.json`，
  覆盖了那里原有的一份历史产物；已把完整输出移到 `runs/sota_eval/`，脚本已改为显式传 `--out`。
