# AGENTS.md — HSBRSIM 协作指南

> HSBRSIM：在 AutoTavern 的 Rust 引擎 `hsbg_engine` 上训练炉石酒馆战棋的智能体。长期方向是不完全信息 MCTS + 8 座自对弈 + PPO，
> **现状是纯 PPO**（单 learner、`--sims 0`、奖励只有终局名次）。
> **2026-12-02 起执行「37.2.0.258741 全量引擎补全」**（项目所有者批准；计划/进度见 `docs/UPGRADE_37_2_0.md`）；
> 2026-11-28 的暂停状态仍见 `docs/DECISIONS.md`（§0/§3/§5）。
>
> - 唯一数据基线：官方 **37.2.0.258741**（`rust/crates/hsbg-engine/data/cards.json`，4293 卡；
>   官方派生数据在 `data/bg_372/`，模型输入表在 `data/p2_372/`）。旧 37.0.0/37.0.2 表冻结不动。`data/bg_*.json` 与 `data/p2/` 是
>   37.0.0 生成链的产物，作为模型输入表冻结使用，见 `docs/DATA.md`。
> - 唯一搜索/训练栈：`hsbg/az`。不要重新引入其它引擎、其它搜索或其它训练路线。
> - **现行基线**：`data/baseline_sota.json`（仓库里唯一的清单），权重 `runs/b15_16m_dynamic_frozen_block2/model.pt`，没有变过。
> - **尺子**：主尺子是修正口径的 7 席人类阶梯（`--human-board-resolve-pending 3`），SOTA 的 L50 是 **0.536**
>   （人类强度的一半左右）；留出集面板只作判定与回归核对。试过的臂没有一条在主尺子上超过 SOTA。
> - **文档**：`docs/DECISIONS.md`、`docs/CURRENT_STATE.md`、`docs/ROADMAP.md`、`docs/EVAL_PANELS.md`、`docs/TRAINING.md`
>   都是 2026-11-28 的压缩版；带过程的全文在 `docs/_history/*_full_2026-11-28.md`。
> - **2026-11-28 的清理**：20 份试跑臂的派生清单与试跑块的权重已删除。清单在提交 `0da86ec` 里
>   （`git show 0da86ec:data/baseline_<臂名>.json`）；权重只留了 `runs/pace1vtg_60m/{model.pt,trainer.pt}`。

## 1. 目录

```text
rust/                    # 唯一主引擎：hsbg_engine（AutoTavern TavernGym fork，MIT）
data/                    # 37.2 官方派生数据（data/bg_372/）、模型输入表（data/p2_372/）、人类库、基线清单
data/p2_372/             # AutoTavern schema cards_372.json / MANIFEST / index_map（4293 卡，37.2）
hsbg/env/                # action_space_std（245+29）/ obs_std（layout v2：3317+124）
hsbg/az/                 # 唯一搜索/自对弈/训练栈（search/belief/puct/env_api + train/）
hsbg/live/               # Windows 实时代打（脚本式，不加载模型）
hsbg/eval/metrics.py     # 纯函数指标
benchmarks/tavernbench/  # vendored TavernBench（只做评分复现）
tests/                   # AZ / 标准 profile / 数据 / Rust 适配 / 基线
scripts/                 # train_baseline / baseline / eval_panel_sharded / eval_ladder / human_gap / eval_sota_panel（旧口径）/ quality_monitor / verify_all / az_* / train_az_ppo
tools/                   # 数据工具（generate_bg_data / rea_fetch_hsdata / p2_data / comp 规格）
docs/                    # 现行文档（压缩版）；历史报告与长文档全文在 docs/_history/
checkpoints/             # 不入库：基线权重与未入库输入的本机备份
```

## 2. 核心契约

- **引擎是机制/数值唯一权威**：Rust `hsbg_engine` + `rust/crates/hsbg-engine/data/cards.json`。
  改机制/数据必须登记 `rust/FORK.md`，并跑 `cargo test --release -p hsbg-engine`。
- **动作**：0..244 与 AutoTavern 逐位一致；245..273 是扩展段（Unfreeze / 备用技能槽 /
  备用选择槽 / FreezeSlot），总宽 274。前 245 永远冻结；**扩展 29 维目前仅 Python 侧声明，
  引擎未实现**（`legal_mask` 固定 245 位，`apply_index ≥ 245` 直接拒绝）。
- **观测**：layout v2 **3317 floats + 124 cards**（37.2 起 RESILIENT 为第 13 个关键词位）；卡牌下标
  跨数据版本不可复用。引擎另有 `Game.observe_privileged(seat)`（4559 floats + 231 cards，
  全量信息），**只允许进 critic，不进 actor**（D-20261123-07）。
- **确定性**：同 seed + 同动作序列逐位一致；`state_json` 精确 save/restore。
- **搜索**：只允许 `hsbg/az` 的不完全信息 MCTS（PIMC/ISMCTS + PUCT）与自对弈。
  现状：搜索未进入训练主线；`Game.copy()` 连同 RNG 状态一起复制，搜索会偏向「已实现的未来」。
  `Game.reseed(seed)` 已有，推理期搜索（`train/infer_search.py`）用它给副本重播种；
  `hsbg/az/search.py`、`belief.py` 与 Rust `search.rs` 还没有。全部改完并在 `DECISIONS.md` 登记之前，
  搜索不能用作教师。
- **训练**：长期路线是 MCTS 自对弈 → 策略/价值监督 → PPO（masked、clip、GAE）。新增方法先写测试。
- **基线**：训练只从 `scripts/train_baseline.sh` 起，配方取自 `data/baseline_sota.json`；
  SOTA 判定只用 `scripts/eval_panel_sharded.py`（协议 v2：留出集、每局重播种、与现任同 seed 配对，
  规则预注册在 `DECISIONS.md` D-20261124-02，操作见 `docs/EVAL_PANELS.md`）。对手参数由脚本预设；
  `--compare` 的判定写「不可比」或「非判定口径」时，数字不能当判定用（D-20261124-06）。
  `scripts/eval_sota_panel.sh` 是旧口径（320 局），只用于核对基线清单。改配方要另存清单，不得原地改基线命令。
  **主尺子**是修正口径的 7 席人类阶梯（`docs/EVAL_PANELS.md` §4；参照 `runs/eval_v2/*_rp3/`），
  不带 `--human-board-resolve-pending 3` 的阶梯与它不可比。
- **语言**：代码注释/文档中文；标识符英文；UTF-8。

**操作上的硬规则**（每条都错过一次）：

- **禁止并行启动训练**（launcher 默认拒绝；不要用 `ALLOW_RUNNING=1` 绕过）。一次只跑一个块。
- **读法在结果出来之前写定**（预注册）；偏离要记在 `DECISIONS.md`。跑一块之前先冒烟、看头几步的步后 KL。
- **长块里熵的漂移是必须盯的量**（最近 10 轮的均值 > 0.80 就停，要在训练期间看，不能等阶梯）。
- **续训时 `--lr` 不生效**：换基准学习率用 `--resume-lr`；`--value-trunk-grad` 不是参数，续训要重新给。
- **评测编排**：两条链不要同时往一个目录里写；`pkill -f` 的模式会匹配到自己的命令行；
  共享的卡按空闲显存挑、训练用的卡永远不用。详见 `docs/TRAINING.md` §6。
- 训练在跑的时候不要动 `/dev/shm`。

## 3. 命令

```bash
# 依赖
python -m pip install -e .
cd rust && python -m pip install -e . && cd ..

# 门禁
python scripts/verify_all.py --fast       # Rust/Python 测试 + smoke + TavernBench
python scripts/verify_all.py              # 再加 AZ smoke
python -m pytest tests -q
cargo test --release --no-fail-fast --manifest-path rust/Cargo.toml -p hsbg-engine
python scripts/run_tavernbench.py --check
python scripts/baseline.py check          # 基线：权重与输入的 sha256、命令一致性

# 基线训练
bash scripts/train_baseline.sh --check
OUT=runs/<块名> SEED=<seed> bash scripts/train_baseline.sh --dry-run
OUT=runs/<块名> SEED=<seed> bash scripts/train_baseline.sh
# 判定（协议 v2）：留出集、同 seed 配对、每臂 2,560 局
python scripts/eval_panel_sharded.py --checkpoint runs/<块名>/model.pt --games 2560 --seed-base 520000 \
  --shards 64 --devices cuda:0,cuda:1,cuda:2,cuda:3 --human-board-split evaluation \
  --out-dir runs/eval_v2/<块名>_520000 --compare runs/eval_v2/d0_520000/panel.json
# 主尺子：修正口径的 7 席人类阶梯（5 个 level 各 2,560 局）
python scripts/eval_ladder.py --checkpoint runs/<块名>/model.pt --games 2560 --seed-base 520000 \
  --shards 64 --devices cuda:0,cuda:1,cuda:2,cuda:3 \
  --reference-table data/human_reference_p50.json --reference-factor 1.0 \
  --levels 0.125,0.25,0.5,1,2 --human-board-seats 7 --human-board-resolve-pending 3 \
  --out-dir runs/eval_v2/<块名>_human7_rp3 --compare runs/eval_v2/d0_human7_rp3/ladder.json

# 37.2 数据自检（当前引擎/模型输入表的来源；旧 37.0.0 生成链保留为历史）
python tools/p2_data/gen_carddb_372.py --check
python tools/generate_bg_data.py --tag 258741 --out data/bg_372
```

## 4. 写范围（并行 agent）

| 角色 | 写范围 |
|---|---|
| Lead | `README.md`、`AGENTS.md`、`docs/`、`pyproject.toml`、`scripts/verify_all.py`、最终提交 |
| engine | `rust/**`（机制/数据）、`rust/FORK.md`、`tests/test_rust_engine.py` |
| az-search | `hsbg/az/{search,belief,puct,env_api,policy,toy_env}.py`、`tests/test_az_search.py` |
| az-train | `hsbg/az/train/**`、`scripts/az_*.py`、`scripts/train_az_ppo.py`、`scripts/{baseline.py,train_baseline.sh,eval_sota_panel.sh}`、`data/{baseline_sota,sota_pool}.json`、`tests/test_az_*.py`、`tests/test_baseline_launcher.py` |
| env-profile | `hsbg/env/action_space_std.py`、`hsbg/env/obs_std.py`、对应测试 |
| data | `data/bg_372/**`、`data/p2_372/**`、`tools/**` |

规则：一个文件同一时间只允许一个 writer；写前 30 秒内重读；冲突时先告知 Lead。
禁止 `git reset --hard` / `git checkout -- .` / `git clean` / 全仓格式化。
任务板：`team_task_*` claim/complete，带 revision 与证据。

## 5. 验收

- `python scripts/verify_all.py` 全绿（0 failed / 0 crash / 0 invalid）。
- 改算法：固定 seed 对比 random / engine bot / 历史 checkpoint，报告 mean rank / top4 / win / legal rate。
- 改数据：`gen_carddb_372.py --check` 幂等、Rust 测试全绿、`data_info()` = 37.2.0.258741。
- 改基线或配方：`python scripts/baseline.py check` 通过；新旧配方各跑一块，用 `eval_panel_sharded.py` 的留出集配对面板
  按预注册规则比较（`DECISIONS.md` D-20261124-02）；在 `DECISIONS.md` 登记。
- 纯文档：只做链接/路径自检，不跑长测试。
- 不把历史文档/旧 checkpoint/旧引擎当作现状；旧实现已删除。
- 现有已知失败（早于 2026-11-23 的清理）列在 `docs/CURRENT_STATE.md` §7；交付时逐项对照，不得把改前就失败的项算作通过，也不得引入新的失败。
