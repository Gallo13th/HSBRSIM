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
  `db_info/data_info`、版本 meta 驱动、macOS 链接参数；引擎接口扩展（2026-11-23）加了 `Game.reseed`
  （副本重播种）与 `Game.observe_privileged`（特权观测，critic 专用）。
- 训练用规则开关（默认值下行为不变）：`tier_upgrade_discount`、`gold_bonus_by_turn`、`banned_trinkets`、`continue_until_turn`。
- Naga：默认随机大厅不抽 NAGA；显式 `lobby_types` 含 `NAGA` 时按 37.0.2 允许。
- 245 动作、3227+124 观测、`state_json`、seed 确定性与上游一致。`legal_mask` 有一处 fork 改动：
  付费饰品单全部买不起时放行 `A_CANCEL`（空 mask 死锁修复，2026-11-08）；放行条件在 2026-11-23 收窄为
  只认这一种情形，其余「无可选项」的待选 mask 如实全 False（由驱动按「无合法动作」停局）。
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
  fork 新增 `set_player_from_json/player_json/apply_turn_snapshots/inject_board`；
  引擎接口扩展（2026-11-23）新增 `reseed/observe_privileged`（见下面两节）
- `SoloEnv`：1 学习座 vs 7 脚本 bot
- `BatchEnv`：多局并行、任意 controlled 座位、save/load
- 函数：`version/game_version/server_rules_version/db_info/build_info/action_name/card_info/card_static/catalog_json/default_config_json/layout/run_bot_games`，
  fork 新增 `mcts_search/turn_search/snapshot_schema_version`
- 常量：`N_ACTIONS=245`、`OBS_FLOATS=3227`、`OBS_CARDS=124`、`N_CARDS=3984`；
  引擎接口扩展新增 `PRIV_FLOATS=4440`、`PRIV_CARDS=231`（特权观测的布局，模块级，`hsbg_engine` 再导出）

## 数据

`crates/hsbg-engine/data/cards.json` 编译期 `include_str!`，内容取自上游 AutoTavern 的 37.0.2 发布物，
**不再由本仓库的生成器产生，禁止手改**。换数据后必须 `pip install -e .` 重建。
本机没有 37.0.2 的 hsdata 原始快照，这份数据无法在仓库内重新生成。详见 `DATA.md`。

## 确定性与性能

- 单一 xoshiro256**（SplitMix64 播种）；seed + 动作序列逐位复现；`state_json` 精确存档。
- `Game.copy()` 连同 RNG 状态一起复制。副本上做 rollout 会看到原对局未来的商店与战斗结果（等于在已实现的
  随机数上求值，`RL_FORMALIZATION.md` §3.3 的 oracle 量），所以副本必须先重播种，接口见下面「重播种」一节。
  （2026-11-23 之前 Python 层没有这个接口，只能改 `state_json` 的 `rng.s` / `seed` 再 `from_json`。）
- 单核 8 人 bot：约 190–280 局/s；后期战斗 52–76k 场/s（论文口径）。
- 精确 legal mask：`legal_mask` 允许的动作一定被 `step` 接受。

## 重播种（`Game.reseed(seed)`，2026-11-23）

`g.reseed(seed)` 做两件事：`rng = Rng::new(seed)`，同时把 `Game.seed` 改成同一个值（两者都随
`state_json()` 序列化，键 `seed`、`rng.s`）。除这两个字段外状态逐键不变。

- **只用于 `copy()` 出来的 rollout 副本或续局**。副本的随机数由 `seed` 决定，与真实对局的未来无关；
  不同 `seed` 的副本之间相互独立。原局不受影响（方法只改被调用的那个对象）。
- 两个字段一起改是必须的：`seed` 在正常对局路径上还决定鼠王的类型轮转与 Pigeon Lord 的免费刷新
  （`recruit.rs::rat_king_type`，只读 `seed`、不读随机流）。
- 没有调用时行为与之前逐位相同。
- 调用方：`hsbg/az/train/infer_search.py` 对每个 rollout 副本 `copy().reseed(salt)`，`salt` 只由
  `(base_seed, 第几次搜索, 候选序号, 副本序号)` 决定。这是**有意的语义变化**：搜索结果不再与
  「副本带着真实对局随机流」的旧路径逐位相同；引擎没有 `reseed` 时搜索直接抛 `ReseedUnavailable`，
  不回退。
- 回归：`rust/crates/hsbg-engine/tests/reseed.rs`（字段级）、`tests/test_rust_engine_ext.py`（接口）、
  `tests/test_infer_search.py` 第 7 节（搜索）。

## 特权观测（`Game.observe_privileged(p)`，布局 v1）

训练侧 **critic 的特权输入，不得用于策略决策**（策略只能用 `observe`）。实现是
`obs::observe_privileged`，纯函数：不改状态、不消耗随机数；普通观测（3227 + 124）不变。

- 接口：`g.observe_privileged(p) -> (bytes, bytes)`，与 `observe` 同样返回小端字节：
  `(float32[PRIV_FLOATS], int32[PRIV_CARDS])`。
- 常量：`hsbg_engine.PRIV_FLOATS = 4440`、`hsbg_engine.PRIV_CARDS = 231`（模块级，`hsbg_engine` 再导出）。
- 版本：`obs::PRIV_VERSION = 1`。长度、分段顺序、归一化任何一项变了就加一，并更新本节。
- 下游切片请用 `layout()` 的 `MINION_F` / `ITEM_F` / `N_BOARD` / `N_HAND` / `N_POWERS` / `N_SECRETS`
  加上本节的固定头部长度（全局 9、对手头部 16），不要在别处抄数字。

浮点段，4,440 维：

| 段 | 偏移 | 维度 | 内容 |
|---|---|---|---|
| 全局 | 0 | 9 | 酒馆等级 1..7 各等级随从在共享卡池里的「剩余 / 初始」张数（初始为 0 填 0）；酒馆法术的「剩余 / 初始」（与 `spell_copies_left` 同口径：任何酒馆与手牌里的法术算已发出）；存活人数 / 8 |
| 对手 0..6 | `9 + 633·k` | 每块 633 | 头部 16 + 当前战团 7 × `MINION_F`（31）+ 当前手牌 10 × `ITEM_F`（40） |

对手顺序与 `observe` 相同：`(p + k) % n`，k = 1..；不存在的座位整块填零。

每个对手的头部 16 维（块内偏移 0..15）：

0. 存在；1. 存活；2. 血量 / 40；3. 护甲 / 20；4. 酒馆等级 / 6；5. 金币 / 10；6. 手牌数 / 10；
7. 战团数 / 7；8. 是下个对手；9. 是上个对手；10. 名次 / 8；11. 饰品数 / 8；12. 上场胜；13. 上场负；
14. 待选种类 / 9（编号与 `observe` 的 one-hot 相同：0 无、1 HeroSelect、2 Discover、3 ChooseOne、
4 Target、5 HeroPowerChoice、6 Trinket、7 Quest、8 Timewarp）；15. 奥秘数 / 5。
其中「是下个 / 上个对手」取自 `p` 自己的 `next_opponent` / `last_opponent`。

- 当前战团：`MINION_F` 编码与 `observe` 里 learner 自己的战团相同（存在、攻击 / 10、血量 / 10、
  最大血量 / 10、等级 / 6、金色、附件数 / 3、护盾击数 / 3、12 个关键词位、11 个种族位）。
- 当前手牌：`ITEM_F` 编码与 `observe` 相同，只是 **cost 取卡表里的真实费用 / 5**（learner 自己的手牌在
  `observe` 里记 0）；标志位：临时、合体、本回合打出即死、保留位（恒 0）、成组。

卡牌段，231 维：每个对手 33 个 = 英雄 1 + 英雄技能 `N_POWERS`（2）+ 战团 7 + 手牌 10 + 饰品 8 +
奥秘 `N_SECRETS`（5）。下标同样是 `CardId + 1`，空槽 0。

**不含**对手酒馆的内容（下一次商店）等属于未来的信息。

回归：`rust/crates/hsbg-engine/src/obs.rs` 单测（长度、确定性、对手战团变化只进特权观测、不含酒馆、
卡池余量、对手顺序与填零）、`tests/test_rust_engine_ext.py`（接口、与 `player_json` 逐项对照）。

## 测试

```bash
cargo test --release --no-fail-fast --manifest-path rust/Cargo.toml -p hsbg-engine
cargo build --release --manifest-path rust/Cargo.toml -p hsbg-engine-py
python -m pytest tests/test_rust_engine.py tests/test_rust_engine_ext.py tests/test_infer_search.py -q
```

`--no-fail-fast` 不能省：默认遇到第一个失败的测试二进制就停，后面的套件不会运行。
当前状态：47 个测试目标，956 通过 / 0 失败 / 1 ignored（2026-11-23；`cards_diagnostics` 里那项
自 2026-11-16 起的失败已随 `A_CANCEL` 逃生口收窄修好，见 `rust/FORK.md`）。
