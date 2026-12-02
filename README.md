# HSBRSIM — AutoTavern 引擎上的酒馆战棋智能体

把《炉石传说·酒馆战棋》做成可训练、可评估、可复现的智能体。

**唯一模拟器**：`rust/` 的 `hsbg_engine`（[MCG-NJU/AutoTavern](https://github.com/MCG-NJU/AutoTavern)
TavernGym 的 fork，MIT），引擎数据 **37.2.0.258741**（2026-12-02 全量补全；4293 卡）。
**唯一动作/观测契约**：245 个离散动作（0..244，与 AutoTavern 逐位一致）+ 精确合法 mask；
layout v2 **3317 floats + 124 cards**（37.2 起 RESILIENT 为第 13 关键词位）。
**唯一训练/搜索栈**：`hsbg/az`。

## 现在用的是什么方法

**当前基线是纯 PPO**（没有搜索，也不是 8 座自对弈）：单个 learner，对手是 2 席网络席位（名义上是冻结
checkpoint，实际从第 2 个 iteration 起每回合只按 EndTurn，等于空壳）加 5 席人类盘面注入，奖励只有终局名次。
每块 10M decisions；是否刷新 SOTA 由留出集上的同 seed 配对面板决定（协议 v2），绝对进度看修正口径的 7 席人类阶梯。

**项目于 2026-11-28 暂停；2026-12-02 起执行「37.2.0.258741 全量引擎补全」**（进度见 [`docs/UPGRADE_37_2_0.md`](docs/UPGRADE_37_2_0.md)）。
暂停时的结论、量到的事实与「从哪里接」见 [`docs/DECISIONS.md`](docs/DECISIONS.md)。

- SOTA：`runs/b15_16m_dynamic_frozen_block2/model.pt`，留出集 7,680 局 rank 4.523 ± 0.023，
  固定阶梯 `L50 = 0.97`；主尺子（修正口径的 7 席人类阶梯）上 `L50 = 0.536`。
  （旧协议的 320 局面板是 4.4875，只用于核对基线清单。）
- 配方固化在 `data/baseline_sota.json`，训练入口 `scripts/train_baseline.sh`，
  判定面板 `scripts/eval_panel_sharded.py`，进度尺子 `scripts/eval_ladder.py`。

长期目标仍是不完全信息 MCTS + 自对弈 + PPO（`AGENTS.md`）。搜索栈（`hsbg/az/{search,belief,puct,env_api,policy}.py`）
保留并有冒烟测试，但尚未进入训练主线，且有已知的 RNG 泄漏问题。详见 [`docs/CURRENT_STATE.md`](docs/CURRENT_STATE.md)。

## 目录

```text
hsbg/
├── env/                # 标准 profile：action_space_std（245）、obs_std（layout v2：3317+124）
├── az/                 # 唯一搜索/训练栈
│   ├── env_api.py      # 引擎鸭子接口：observe / legal_mask / step
│   ├── belief.py       # determinization / 信念采样
│   ├── puct.py         # PUCT 节点 / Dirichlet / 访问分布
│   ├── search.py       # PIMC（Rust mcts_search 或 Python 对照）
│   └── train/          # entity transformer、采集、PPO、人类盘面注入
├── live/               # Windows 实时代打（脚本式，不加载模型）
└── eval/               # 纯函数评测指标
rust/                   # hsbg_engine：AutoTavern TavernGym fork（Rust + PyO3）
data/                   # 模型输入表、人类盘面库、阵容规格、基线清单
benchmarks/tavernbench/ # 只读的 TavernBench 与评分复现
scripts/                # 入口脚本：训练、评测、门禁、绘图、数据工具
tests/                  # 测试
docs/                   # 当前文档；历史报告在 docs/_history/
tools/                  # 数据工具
```

## 安装

```bash
git clone https://github.com/Gallo13th/HSBRSIM.git && cd HSBRSIM
bash scripts/bootstrap.sh        # 装 Python 依赖 + 编译 Rust 引擎 + 跑门禁
```

手动等价：

```bash
python -m pip install -e ".[train,dev,plot]"
cd rust && python -m pip install -e . && cd ..    # 需要 Rust 1.98 + maturin（自动装）
python -c "import hsbg_engine as E; print(E.game_version(), E.data_info())"
# 37.2.0.258741 {'cards': 4293, ..., 'n_cards': 4294}
```

## 训练

```bash
bash scripts/train_baseline.sh --check                        # 基线文件完好、命令与清单一致
OUT=runs/b15_block11 SEED=100011 bash scripts/train_baseline.sh --dry-run
OUT=runs/b15_block11 SEED=100011 bash scripts/train_baseline.sh
# 判定：留出集、同 seed 配对、每臂 2,560 局
python scripts/eval_panel_sharded.py --checkpoint runs/b15_block11/model.pt --games 2560 --seed-base 520000 \
  --shards 64 --devices cuda:0,cuda:1,cuda:2,cuda:3 --human-board-split evaluation \
  --out-dir runs/eval_v2/b15_block11_520000 --compare runs/eval_v2/d0_520000/panel.json
```

权重与人类盘面库不入库；需要的本地文件清单见 [`docs/QUICKSTART.md`](docs/QUICKSTART.md)。

## 门禁

```bash
python scripts/verify_all.py --fast                                    # Rust/Python 测试 + smoke + TavernBench
python scripts/verify_all.py                                           # 再加搜索冒烟
python -m pytest tests -q
cargo test --release --no-fail-fast --manifest-path rust/Cargo.toml -p hsbg-engine
python scripts/run_tavernbench.py --check
python scripts/baseline.py check
```

当前门禁不是全绿：Rust 0 项失败；有 17 项 pytest 失败早于 2026-11-23 的清理或与其无关，清单见
[`docs/CURRENT_STATE.md`](docs/CURRENT_STATE.md)。`cargo test` 必须带 `--no-fail-fast`，否则看不到失败的套件之后的结果。

## 文档

从这三份开始：

- [`docs/CURRENT_STATE.md`](docs/CURRENT_STATE.md) —— **唯一现状来源**（基线、门禁、未决风险）
- [`docs/TRAINING.md`](docs/TRAINING.md) —— 训练与评测的操作指南
- [`docs/DECISIONS.md`](docs/DECISIONS.md) —— 决定与结论（2026-11-28 的精简版；全文与试跑臂的读数在 `docs/_history/`）

其余：[`docs/README.md`](docs/README.md)（索引）、[`docs/ROADMAP.md`](docs/ROADMAP.md)（待办与判据）、
[`AGENTS.md`](AGENTS.md)（协作契约）、[`docs/_history/`](docs/_history/README.md)（历史报告，含已否决线路的结论）。

## 关键契约

- **引擎即权威**：规则/数值以 `hsbg_engine` + 37.2.0.258741 数据为准；任何偏离登记 `rust/FORK.md`。
- **动作**：0..244 与 AutoTavern 逐位一致；245..273 只在 Python 侧声明，引擎未实现。
- **观测**：layout v2 3317 floats + 124 cards；卡牌下标跨数据版本不可复用。
- **基线**：训练从 `data/baseline_sota.json` 出发；改配方要另存清单并在 `DECISIONS.md` 登记。
- **确定性**：同 seed + 同动作序列逐位一致；`state_json` 精确存档。
