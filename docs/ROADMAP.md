# ROADMAP — 训练方向（2026-11-24 更新）

> 2026-11-23 重订。依据 [RL_FORMALIZATION.md](RL_FORMALIZATION.md) 与 [DECISIONS.md](DECISIONS.md) D-20261123-07。
> 基线与现状见 `CURRENT_STATE.md`；每项改动都必须预注册判据、唯一变量、回退方式，并在 `DECISIONS.md` 登记。
> 实现细节在逐项落地时补全；下面的顺序是工作顺序，不是承诺的时间表。

## 已定的方向（D-20261123-07）

1. 对手强度不再用固定的上限表。原定「跟随 learner」；W1 证明跟随不成立（D-20261124-05 的结果），
   2026-11-24 改为固定参考 × 倍率（D-20261124-10），晚间再加上只升不降的棘轮：参考表只在 learner 扛得住时
   向人类强度抬（D-20261124-11）。
2. 允许改引擎（`reseed` 接口等；涉及对局语义的改动登记 `rust/FORK.md`）。
3. critic 可以用全量信息，actor 仍只用观测。
4. 预算按 100M–300M 一个 stage。

不变的：奖励只有终局名次；actor 的输入契约；不做全游戏尺度的 GRPO。

**目标（2026-11-24 晚重申，D-20261124-11）**：只关心让强度逼近人类高手。进度的尺子是人类强度表
（`data/human_reference_p50.json`）、7 席人类参照阶梯与 `scripts/human_gap.py`，不是留出集面板上的名次。

## 工作顺序

状态更新到 2026-11-24 晚。第 1、3、5 项已完成；第 4、6 项在棘轮 stage 里一起跑；第 8 项是它要回答的问题。

| 序 | 项 | 内容 | 状态 |
|---|---|---|---|
| 1 | S0 评测底座 | 评测按 seed 并行；用库里现成的 `split=evaluation` 行做留出集；SOTA 在多个不相交 seed 面板上重评；把「点估计更低即刷新」换成带显著性要求的规则 | **已完成**（`bdb752b`，D-20261124-02；[EVAL_PANELS.md](EVAL_PANELS.md)） |
| 2 | D1 度量审计 | 梯度噪声尺度、各损失项在主干上的梯度占比、按回合的优势残差方差、KL 的数值地板 | **已完成**（D-20261124-07）：临界批量 ≥ 约 600 局而一步只有 9.6 局；价值项占 trunk 梯度 1.000；pipeline lag 1 有恢复力 |
| 3 | 引擎接口 | `Game.reseed(seed)`（同时改 `rng` 与 `seed`）；另加 `Game.observe_privileged(seat)` 给 critic 用；`A_CANCEL` 逃生口收窄。都不改变任何现有对局 | **已完成**（`f141946`，D-20261124-03） |
| 3b | 冻结席位的权重来源 | 「冻结对手」席位原先由 learner 当前权重驱动。加显式开关，默认保持 as-trained 行为 | 代码与测试完成（D-20261124-01）；训练入口的开关随第 4 项接入 |
| 4 | 对手的目标强度 | 跑步机（跟随 learner 自己的中位数）**不采纳**：W1 在 18.8M 处对固定对手显著变差（D-20261124-05 的结果）。改为**固定参考 × 倍率**：旧封顶世界里对手的实际强度 × 0.7–1.5，参考表固定；再加**棘轮**：参考表在基准表与人类强度表之间按对数插值，learner 连续 10 个 iteration 平均名次 ≤ 4.0 才上调 0.05，永不下调 | pilot 20M：留出集配对 Δrank 三个面板合并 −0.210 [−0.267, −0.152]。但 58M 处对人类强度的对手只在 ℓ ≤ 0.25 量得出进步（7 席阶梯 ΔL50 +0.027 [−0.012, +0.065]）。棘轮 stage `runs/fr_stage_100m` 跑到 100M（D-20261124-11） |
| 5 | 特权 critic | critic 用全量信息；先做离线检验（残差方差比），通过才接入 | **不采纳**（D-20261124-08）：离线检验的残差方差比 0.99–1.01，区间都含 1 |
| 6 | 批量 / trunk / pipeline | 批量：一个 iteration 768 局、只走一步（`--games 768 --grad-accum 512`，约 16 万个决策），lr 1.2e-5，`--pipeline 0`——与第 4 项一起在 pilot 里。价值项到 trunk 的梯度（拆 trunk 或截断）没有处理 | 随棘轮 stage 一起跑；归因对照臂不再要求 |
| 7 | 回合级改进算子 | 续局重播种 + critic 值；只有 D2 显示回合级有信号才做 | 搁置 |
| 8 | 让强度逼近人类高手 | 已知：learner 整局停在酒馆 3 级，强度曲线在 t10 以后是平的，而人类中位强度 t8→t14 每回合翻一倍（`CURRENT_STATE.md` §8 第 16 条）。棘轮 stage 检验「后期对手抬向人类之后，只有终局名次的 PPO 会不会学会升本」。只靠名次门槛时棘轮停在 `s = 0.15–0.2`：训练世界的名次对对手强度不敏感（对手到人类中位数名次也只差 0.18），而 `s ≥ 0.35` 之后奖励对「更强一点」没有区分度。所以 stage 的第三段给 `s` 加了下限 0.30（最弱的注入席位在 t12 / t14 比 learner 高约 8% / 23%）。69M 的中途读数：强度比值不动，对人类强度的对手名次变差（ℓ=1 的 Δrank +0.108 [+0.040, +0.178]） | 进行中：按 D-20261124-11 的预注册读结果（主判据：7 席人类阶梯的配对 ΔL50 与强度比值）。下一步的候选：门槛改用「learner 强度 ÷ 最弱注入席位」；把 2 席空壳换成注入席位；注入前先清掉席位待定的选择（t6、t9 现在 100% 被拒） |

块级的 SOTA 刷新（`data/baseline_sota.json`、`data/sota_pool.json`）在棘轮 stage 跑完之前不做；
2026-11-24 晚起项目所有者不再要求簿记（D-20261124-11），但现行 SOTA 仍是所有配对比较的参照：
它是 8 个块里挑出的最小值，新块要和它比，只能用同 seed 配对与预注册的规则（`EVAL_PANELS.md` §1）。
在此之前 `data/baseline_sota.json` 的权重与命令不动。

第 2 项与第 5 项的结论（`DECISIONS.md` D-20261124-07/08）：批量确实是瓶颈，但远比原计划估计的严重——
临界批量至少约 600 局，一个 Adam 步只有 9.6 局；价值项的梯度占 trunk 的 1.000，策略参数往哪走基本由 critic 的拟合决定；
pipeline 的 lag 1 带来一项加大批量也压不掉的恢复力。特权 critic 对终局名次没有超出 learner 自己观测的预测力，不做。

第 1 项落地时得到的事实（细节见 `CURRENT_STATE.md` §1）：协议 v2 下 SOTA 在留出集上是 4.523 ± 0.023（7,680 局），
固定阶梯 `L50 = 0.97`；level 2 与 4 上名次是 6.77 与 7.50，这半边是以后主要看的地方。
换成人类参照的 7 席阶梯（D-20261124-11）：SOTA 的 L50 是 0.629 [0.616, 0.642]，强度中位数在 t12 是人类的 0.17、t15 是 0.03。

## 仍然有效的旧条目

- **P0 门禁转绿**（下节）：剩 pytest 18 项。Rust 那 1 项已随第 3 项解决；`test_fast_injection` 已查清，
  fast 路径没有问题（`CURRENT_STATE.md` §7）。
- **P4 精简训练入口、P5 两个数据版本、P6 流程与合规**：不变。
- P1（重跑联赛）、P2（给 SOTA 补统计基础）、P3（搜索重播种）：分别被上表的第 4、1、3 项吸收，下面的原文保留作背景。
  P2 已做完。P3 只做了推理期搜索（`train/infer_search.py`）；`hsbg/az/search.py`、`belief.py` 与 Rust 侧 `search.rs`
  的副本仍然带着原来的随机数流。

---

# 以下为 2026-11-23 早些时候的版本（背景）

## 已完成（2026-11-23）

- 基线重置：SOTA block2 的权重、命令、环境变量、评测口径固化为 `data/baseline_sota.json`（D-20261123-01）。
- 320 局面板逐项复现；新 launcher 冒烟通过。
- 清理：陈旧镜像、退役线路、旧产物（D-20261123-03），释放约 362 GB。
- 修复 `train_entity_sync.py --help` 崩溃（D-20261123-06），7 个 pytest 用例转绿。

## P0 · 门禁转绿

现状：Rust 1 项失败、pytest 19 项失败（清单在 `CURRENT_STATE.md` §7）。判据：`verify_all.py --fast` 0 failed。

按影响排序：

1. **`test_fast_injection.py::test_fast_inject_stdlib_backend_identical`** —— 直接关系到基线（`--human-board-fast-inject 1`）。
   查清 fast 路径与参考路径在哪一步不一致；如果是 fast 路径错了，修代码并重跑 SOTA 的 320 局面板确认数字不变。
2. **`test_az_ppo.py::test_ppo_trainer_state_roundtrip`** —— 仅凭 trainer 状态文件重建 `PPOConfig` 会失败。
   主入口因为显式传 `config` 不受影响，但「精确续训」只靠这一条路径保证。修法：把 `comp_match_schema` 变成
   `PPOConfig` 的字段，或保存时排除动态属性。
3. **Rust `cards_diagnostics::no_action_step_and_environment_done_agree_without_terminal_reward`** —— 断言「无动作可做时
   mask 全 False」，与 11-08 的空 mask 修复（强制放行 `A_CANCEL`）方向相反。需要 engine 负责人裁定哪边是对的；
   改引擎要按 `AGENTS.md` 先写失败测试并登记 `rust/FORK.md`。
4. **9 项沙盒测试**（`test_sandbox_*`、`test_economy_*` 等）—— 被测模块只是 `infer_search.py` 的依赖。
   要么修到通过，要么把 `infer_search` 对沙盒的依赖拆掉后连同模块一起退役。
5. **6 项 `test_human_arena_*`、`test_ceiling_aux`、`test_move_guard`** —— 断言的是旧的 HTML 文本或旧的头维度。
   逐个判断是测试过时还是功能回归，过时的改断言，回归的修代码；不得为了变绿直接删。

## P1 · 用基线配方重跑联赛

背景：动态冻结联赛里只有 block3 是同配方对照，其余 7 块混入了三个变量（D-20261123-02），联赛本身有没有用还没有干净的证据。

- 做法：从 SOTA 起训 2–3 块，每块 10M，冻结对手按池抽取；唯一变量 = 冻结对手的选择。
- 判据：320 局面板 `mean_rank` 低于 4.4875，且与 SOTA 的配对差 95% CI 不含 0。
- 回退：SOTA 权重不动；未刷新的块只入池或不留。

## P2 · 给 SOTA 补上统计基础

- 现状：4.4875 来自单个 320 局面板，没有 CI；block5 的 4.522 与它未必可分。
- 做法：用第二个不重叠的 seed 面板（如 `SEED_BASE=520320`）再评一次 SOTA 与 block5，报告两面板的均值与配对 bootstrap CI。
- 判据：此后每个 SOTA 判定至少两个 seed 面板；`eval_sota_panel.sh` 的 sidecar 里记录 seed。

## P3 · 搜索的 RNG 重播种

- 现状：`search.py`、`belief.py`、`infer_search.py` 在 `game.copy()` 之后不重播种，搜索会看到真实对局的未来。
- 做法：Python 层加重播种接口（上游 TavernBench 的做法是改 `state_json` 里的 `rng.s` 再 `from_json`），
  加一条「搜索世界与真实对局的随机流独立」的测试，再做重播种前后的 A/B。
- 判据：测试通过；A/B 的增益在重播种后仍然存在，才允许把搜索用于训练。任何搜索教师方案在此之前不予考虑。

## P4 · 精简训练入口

- 现状：`train_entity_sync.py` 有 342 个参数，约 260 个属于默认关闭的退役线路。
- 做法：单独一个任务。每拆一组，用 `train_baseline.sh --dry-run` 确认渲染出的命令不再引用被拆的参数，
  并用固定 seed 的冒烟确认逐位一致。
- 判据：基线块的同 seed 冒烟 history 逐字节相同；`tests/` 里对应退役线路的测试随代码一起删除并列出。

## P5 · 两个数据版本的一致性

- 现状：引擎是 37.0.2.256589，模型的卡牌文本表来自 37.0.0（`data/p2/cards_37.json`，2832 张卡的条目不同）。
- 先做分析，不改表：统计 SOTA 对局里出现的卡有多少张文本或静态特征在两个版本间不同。
- 改表会改变模型输入，等于换基线；要做的话另开清单并在 `DECISIONS.md` 登记。

## P6 · 流程与合规

- 人类对局数据（`data/real_library/obs/`、Firestone）的来源与授权没有记录；对外分享或入库前需要确认。
- 37.0.2 的引擎数据无法在仓库内重新生成（本机没有对应的 hsdata 快照）。换版本前先补上拉取流程。
- 纯自博弈采集在当前入口不可用（OOM 或卡住）；要走自对弈需要换 `BatchEnv` 或重做采集路径。

## 工程护栏（长期）

- 训练只用 `scripts/train_baseline.sh`；SOTA 判定只用 `scripts/eval_panel_sharded.py`（协议 v2）；
  绝对进度看 `scripts/eval_ladder.py` 的 7 席人类阶梯；改配方另存清单并登记。
- 评测结论必须带「面板、局数、seed、cap、ban」；96 局面板不用于判定。
- 环境变量会影响采集（cap、ban、各项偏置）。手工运行训练或评测时，用 launcher 或 `baseline.py env` 的白名单，
  不要依赖 shell 里的残留值。
- `CURRENT_STATE.md` 是唯一现状来源；改结论先写 `DECISIONS.md`；一次性报告写完就归档，不再往里追加。
- 禁止 `git reset --hard`、`git clean`、`git checkout -- .`、全仓格式化；禁止并行启动训练。
