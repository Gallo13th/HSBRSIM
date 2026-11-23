# 引擎 hsbg_engine（AutoTavern TavernGym fork）

## 来源与许可

| 项 | 值 |
|---|---|
| 上游 | `MCG-NJU/AutoTavern`，MIT（保留 `LICENSE/NOTICE/CITATION.cff`） |
| 初始 fork 基点 | commit `fb61201a557ddd36a411cf44aac51ce4d9b606ce`（TavernGym v1.0.0，2026-10-26） |
| 当前基线 | 上游 TavernGym 1.1.0（commit `1c2086a`）的数据与规则，2026-11-05 由 `263f3f2` 移植 |
| 引擎数据 | **37.0.2.256589**（3983 卡；`game_version()` 实测返回该值） |
| 包版本号 | `version()` 仍返回 `1.0.0`（公开 API，未改） |

## 与上游的关系

- 目录/包名重命名：`crates/taverngym → crates/hsbg-engine`，`python/taverngym → python/hsbg_engine`，PyO3 模块仍为 `_core`。
- 相对上游的实质增量：`search.rs`（逐步 PUCT，PyO3 `mcts_search`）、`turn_search.rs`（回合内枚举 + 两两战斗胜率）、
  `snapshot.rs`（回合末快照 `apply_turn_snapshots`、board-only 注入 `inject_board`）、`RustCollector`、
  `db_info/data_info`、版本 meta 驱动、macOS 链接参数。
- 训练用规则开关（默认值下行为不变）：`tier_upgrade_discount`、`gold_bonus_by_turn`、`banned_trinkets`、`continue_until_turn`。
- Naga：默认随机大厅不抽 NAGA；显式 `lobby_types` 含 `NAGA` 时按 37.0.2 允许。
- 245 动作、3227+124 观测、`state_json`、seed 确定性与上游一致。`legal_mask` 有一处 fork 改动：
  付费饰品单全部买不起时强制放行 `A_CANCEL`（空 mask 死锁修复，2026-11-08）。
- 详细台账：`rust/FORK.md`。

## 构建

```bash
cd rust
python -m pip install -e .     # 需要 Rust 1.98.1 + maturin>=1.15
python -c "import hsbg_engine as E; print(E.game_version(), E.data_info())"
# 37.0.2.256589 {'cards': 3983, 'game_version': '37.0.2.256589', 'server_rules_version': '37.0.2', 'n_cards': 3984}
```

## 公开 API（Python）

- `Game`：`turn/num_players/is_over/needs_action/legal_mask/step/observe/bot_action/bot_play/placements/truncated_combats/health/state_json/from_json/copy/view/debug`，
  fork 新增 `set_player_from_json/player_json/apply_turn_snapshots/inject_board`
- `SoloEnv`：1 学习座 vs 7 脚本 bot
- `BatchEnv`：多局并行、任意 controlled 座位、save/load
- 函数：`version/game_version/server_rules_version/db_info/build_info/action_name/card_info/card_static/catalog_json/default_config_json/layout/run_bot_games`，
  fork 新增 `mcts_search/turn_search/snapshot_schema_version`
- 常量：`N_ACTIONS=245`、`OBS_FLOATS=3227`、`OBS_CARDS=124`、`N_CARDS=3984`

## 数据

`crates/hsbg-engine/data/cards.json` 编译期 `include_str!`，内容取自上游 AutoTavern 的 37.0.2 发布物，
**不再由本仓库的生成器产生，禁止手改**。换数据后必须 `pip install -e .` 重建。
本机没有 37.0.2 的 hsdata 原始快照，这份数据无法在仓库内重新生成。详见 `DATA.md`。

## 确定性与性能

- 单一 xoshiro256**（SplitMix64 播种）；seed + 动作序列逐位复现；`state_json` 精确存档。
- `Game.copy()` 连同 RNG 状态一起复制；Python 层没有重播种接口。在副本上做 rollout 会看到原对局未来的商店与战斗结果，
  用搜索前必须处理（见 `CURRENT_STATE.md` 的未决风险）。
- 单核 8 人 bot：约 190–280 局/s；后期战斗 52–76k 场/s（论文口径）。
- 精确 legal mask：`legal_mask` 允许的动作一定被 `step` 接受。

## 测试

```bash
cargo test --release --no-fail-fast --manifest-path rust/Cargo.toml -p hsbg-engine
python -m pytest tests/test_rust_engine.py -q
```

`--no-fail-fast` 不能省：默认遇到第一个失败的测试二进制就停，后面的套件不会运行。当前状态见 `CURRENT_STATE.md`。
