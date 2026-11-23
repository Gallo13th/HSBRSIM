# HSBRSIM 快速开始

> 目标：**克隆 → 装好环境 → 确认基线 → 训练第一块**。
> 操作细节见 [TRAINING.md](TRAINING.md)，现状与风险见 [CURRENT_STATE.md](CURRENT_STATE.md)。

## 0. 系统要求

| 组件 | 要求 | 说明 |
|---|---|---|
| OS | Linux（推荐）/ macOS | 实时代打模块（`hsbg/live/`）只在 Windows 上运行 |
| Python | ≥3.10 | 训练需要 PyTorch ≥2.0 |
| Rust | ≥1.98 | 编译 `hsbg_engine`；`rust/rust-toolchain.toml` 已固定版本 |
| GPU | 训练一块实测用 3 张 | actor 2 张（16 进程）+ learner 1 张；评测再占 1 张，可与 actor 错开 |
| 磁盘 | ≥20 GB | 引擎编译产物 + 每块约 1.3 GB（权重、快照、日志） |

## 1. 装环境

```bash
git clone https://github.com/Gallo13th/HSBRSIM.git
cd HSBRSIM
bash scripts/bootstrap.sh
```

它会装 Python 依赖（`pip install -e ".[train,dev,plot]"`）、编译安装 Rust 引擎
（`cd rust && python -m pip install -e .`）、打印引擎与数据版本、跑快速门禁（`scripts/verify_all.py --fast`）。
可选环境变量：`PYTHON=/path/to/python`、`SKIP_PIP=1`、`SKIP_ENGINE=1`。

装好后核对引擎：

```bash
python -c "import hsbg_engine as E; print(E.game_version(), E.data_info())"
# 37.0.2.256589 {'cards': 3983, 'game_version': '37.0.2.256589', 'server_rules_version': '37.0.2', 'n_cards': 3984}
```

## 2. 基线需要的本地文件

权重和两份人类盘面库不入库（`runs/`、`*.jsonl` 被 `.gitignore` 排除）。在一台新机器上要从别处拷来：

| 文件 | 说明 |
|---|---|
| `runs/b15_16m_dynamic_frozen_block2/model.pt`、`trainer.pt` | 当前 SOTA |
| `runs/b15_16m_frozen_league_110_anchor0/eval/ckpt_0{20020446,50014872}.pt` | 冻结对手池 |
| `runs/b15_16m_frozen_league_300m_v3/eval/ckpt_0{80009795,110023474}.pt` | 冻结对手池 |
| `runs/b15_16m_dynamic_frozen_block5/model.pt` | 冻结对手池 |
| `data/real_library/library_real_quasi_full.jsonl` | 训练用的人类盘面库 |
| `data/real_library/library_real_degraded.jsonl` | 训练内评测的默认库 |

本机的完整备份在 `checkpoints/baseline_sota_block2/`（同样不入库）。拷贝后校验：

```bash
python scripts/baseline.py check     # 权重与输入的 sha256、渲染命令与清单一致
```

`[baseline] OK` 表示基线文件齐全且未被改动。清单本身是 `data/baseline_sota.json`。

## 3. 训练第一块

```bash
# 预览（不训练）
OUT=runs/b15_block11 SEED=100011 bash scripts/train_baseline.sh --dry-run

# 真跑：10M decisions，SOTA 的布局（actor GPU 5,6；learner cuda:7；评测 cuda:0）
OUT=runs/b15_block11 SEED=100011 bash scripts/train_baseline.sh

# 卡不一样就换布局
OUT=runs/b15_block11 SEED=100011 GPUS=0,1 DEVICE=cuda:2 EVAL_DEVICE=cuda:3 bash scripts/train_baseline.sh
```

块结束后判定是否超过 SOTA（协议 v2：留出集、每局重播种、与现任同 seed 配对；规则见 `EVAL_PANELS.md`）：

```bash
python scripts/eval_panel_sharded.py --checkpoint runs/b15_block11/model.pt \
  --games 2560 --seed-base 520000 --shards 64 --devices cuda:0,cuda:1,cuda:2,cuda:3 \
  --human-board-split evaluation --out-dir runs/eval_v2/b15_block11_520000 \
  --compare runs/eval_v2/d0_520000/panel.json      # 约 4 分钟，末尾打印配对 Δrank 与判定
```

## 4. 仓库里有什么

| 目录 | 内容 |
|---|---|
| `rust/` | 引擎 `hsbg_engine`（AutoTavern TavernGym 的 fork）与 37.0.2.256589 数据 |
| `hsbg/env/` | 动作与观测的标准 profile（245 / 3227 + 124） |
| `hsbg/az/` | 搜索栈（`search`、`belief`、`puct`、`env_api`、`policy`）与训练栈（`train/`） |
| `hsbg/live/` | Windows 实时代打（脚本式，不加载模型） |
| `scripts/` | 入口脚本：训练、评测、门禁、绘图、数据工具 |
| `data/` | 模型输入表、人类盘面库、阵容规格、基线清单 |
| `benchmarks/tavernbench/` | 只读的 TavernBench 与评分复现 |
| `tests/`、`docs/` | 测试；当前文档在 `docs/`，历史报告在 `docs/_history/` |

不入库的还有 `reversed/hsdata_*/`（原始 xml）、`rust/target/`、`*.so`、`artifacts/`、`_incoming*/`、
`checkpoints/`、竞技场密钥（只从环境变量 `ARENA_API_KEY` 读）。

## 5. 常见问题

**Q: `pip install -e .` 报 `Cannot import 'maturin'`？**
A: 不要加 `--no-build-isolation`；离线时先 `pip install "maturin>=1.15,<2"`。

**Q: `verify_all.py` 里 `data_check` 被 SKIP？**
A: 正常。它校验的是 37.0.0 生成链，需要上游 AutoTavern checkout；引擎用的 37.0.2 数据不在本仓库生成。

**Q: 门禁不是全绿？**
A: 当前状态与已知失败清单见 `CURRENT_STATE.md` §7。清理没有引入新的失败，但有 18 项 pytest 失败早于这次清理
或与其无关（Rust 0 项）。

**Q: 训练要不要 MCTS？**
A: 当前基线不用（`--sims 0`）。AutoTavern 论文也不用。本仓库的搜索实现有 RNG 泄漏问题，见 `CURRENT_STATE.md`。

**Q: GPU 被别人占了？**
A: `nvidia-smi --query-gpu=index,memory.used --format=csv` 先看，只用空闲卡改 `GPUS` / `DEVICE` / `EVAL_DEVICE`。
