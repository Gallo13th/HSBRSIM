# 架构（AutoTavern-only）

> 2026-11-23 注：下面的「一次决策」与「自对弈 / 训练」两张图是 AlphaZero 方向的**设计目标**。
> 当前训练基线是纯 PPO（单 learner + 2 席网络席位 + 人类盘面注入，`--sims 0`），不走搜索；
> 那 2 席在参数上写作「冻结对手」，实际由 learner 的当前权重驱动（`DECISIONS.md` D-20261124-01）。
> 见 [TRAINING.md](TRAINING.md)。两张图描述的模块都保留并有冒烟测试。

```text
scripts/ (train/eval/verify)
        │
hsbg/az/                          ← 唯一搜索 / 自对弈 / 训练栈
├── env_api.py    引擎鸭子接口：observe(seat) / legal_mask(seat) / step / state_json
├── belief.py     determinization / 信念采样（只用公开信息）
├── puct.py       PUCT 选择 / Dirichlet 根噪声 / visit 分布
├── search.py     PIMC：每个隐藏世界一棵树，根 visit 跨世界聚合
├── policy.py     叶评估器（uniform / heuristic / bot prior / rollout）与基线 agent
└── train/        entity transformer / 数据 / selfplay / PPO / 评测 / 报告
        │
hsbg/env/                        ← 唯一动作/观测 profile
├── action_space_std.py           0..244 AutoTavern 逐位一致；245..273 扩展（引擎未实现）
└── obs_std.py                    3227 floats + 124 cards；layout() 32 项
        │
rust/ hsbg_engine                ← 唯一模拟器（AutoTavern TavernGym fork）
        │  observe / legal_mask / state_json（PyO3）；数据 37.0.2.256589
        │  reseed(seed)：给副本重播种；observe_privileged(seat)：全量信息，只给 critic 用
data/ + data/p2/                 ← 人类盘面库、阵容规格、基线清单；data/p2 是冻结的模型输入表（37.0.0 生成链）
benchmarks/tavernbench/          ← 静态决策基准（只读 vendored）
```

## 当前基线：一块训练的数据流

```text
scripts/train_baseline.sh
  │ 读 data/baseline_sota.json → 渲染命令（只允许块级覆盖）+ 环境变量白名单
  ▼
scripts/train_entity_sync.py
  ├─ ProcessActorPool：16 个 actor 进程，每局 lockstep 批量前向
  │    learner 1 席（产生轨迹）；2 席网络席位（第 2 个 iteration 起只按 EndTurn）；5 席每回合注入人类盘面（cap1.15）
  ├─ PPOTrainer：GAE(λ=0.995)、clip 0.2、target KL 0.02、rank-utility value
  └─ 块末：model.pt / trainer.pt / history.jsonl / BLOCK_INFO.txt
  ▼
scripts/eval_panel_sharded.py → quality_monitor.py（留出集 2,560 局，按 seed 分片并行）
  → 与现任同 seed 配对 → 预注册判定
scripts/eval_ladder.py → 固定阶梯（level 0.5 / 1 / 2 / 4）→ L50（绝对进度）
```

## 数据流：一次决策

```text
hsbg_engine Game
  │ observe(seat) -> features[3227] + cards[124]
  │ legal_mask(seat) -> mask[245]
  ▼
hsbg.az.search.search(game, seat, config)
  ├─ belief sampler：从公开观测采样 W 个隐藏世界
  ├─ 每个世界：PUCT（Rust mcts_search 或 Python 对照）
  ├─ 根 visit 跨世界聚合成 π[245]
  └─ 采样 / argmax + 根先验 tie-break -> action
  ▼
game.step(seat, action)
```

## 自对弈 / 训练

```text
8 座自对弈（MCTS 或网络策略）
  → (features, cards, mask, π, action, rank)
  → 策略 CE(π) + 名次价值 CE（AlphaZero 监督）
  → PPO（masked、clip、GAE、KL 早停；π 可作辅助目标）
  → checkpoint → 固定 seed 评测（mean rank / top4 / win / legal rate）
```

## 不变量

- 引擎规则不在 Python 层重写；搜索/训练只调用引擎公开 API。
- 决策输入只允许 `observe(seat)` 与 `legal_mask(seat)`，不允许 `view/state_json` 的隐藏字段进策略。
  `observe_privileged(seat)`（2026-11-24 起）是例外，只允许进 critic，不进 actor（`DECISIONS.md` D-20261123-07）。
- 同 seed + 同动作序列 ⇒ 同轨迹。
- 每步候选 = `legal_mask` 允许的动作；非法概率必须为 0。
- 观测不含对手手牌/金币/酒馆；对手信息仅公开血量/等级/上次见到的战团。
- 全仓库只保留这一套引擎/搜索/训练栈；没有其他 fallback。
