# FORK.md — hsbg_engine（AutoTavern TavernGym fork）

## 1. 来源与许可

| 项 | 值 |
|---|---|
| 上游 | `MCG-NJU/AutoTavern` |
| commit | `1c2086a997afde46d68c6c5992cab194ddcfce88`（AutoTavern 1.1.0 / TavernGym 1.1.0，Battlegrounds **37.0.2**） |
| 许可 | MIT（`LICENSE` / `NOTICE` / `CITATION.cff` 原样保留） |
| 引擎数据 | AutoTavern schema，官方 **37.0.2.256589**（3983 卡，ID 与顺序同 37.0.0） |
| fork 日期 | 2026-10-26；**2026-11-05 升级到 37.0.2**（提交 `263f3f2`） |

## 2. 重命名

| 上游 | 本 fork |
|---|---|
| `crates/taverngym/` | `crates/hsbg-engine/` |
| crate `taverngym` | `hsbg-engine`（lib `hsbg_engine`） |
| `crates/taverngym-py/` | `crates/hsbg-engine-py/` |
| Python 包 `taverngym` | `hsbg_engine` |
| maturin `module-name = taverngym._core` | `hsbg_engine._core` |

## 3. 相对上游的实质改动

1. **数据替换**：`crates/hsbg-engine/data/cards.json` = 上游 37.0.2.256589 数据（3983 卡，ID/顺序同 37.0.0；含上游 37.0.2 的随从/法术/饰品/池/暗赠规则）；编译期 `include_str!`，换数据后必须 `pip install -e .`。
2. **版本 meta 驱动**：`game_version()` / `server_rules_version()` 读 `cards.json.meta`；`db_info()` / `data_info()` 供一行核对。
3. **搜索**：新增 `src/search.rs`（逐步 MCTS，PyO3 `mcts_search`）与 `src/turn_search.rs`（回合内搜索；不进入 AZ 主路径）。
4. **Naga**：默认随机大厅不主动抽 NAGA；显式 `lobby_types` 含 `NAGA` 时按 37.0.2 允许
   （池内 2 张双种族卡：BG31_330 DEMON/NAGA、BG32_820 NAGA/DRAGON；不再用随机种族替换）。
5. **构建**：macOS `cargo build --release` 的 `-undefined dynamic_lookup` 链接参数；maturin 兼容。
6. **回合末场面快照镜像**（新增能力，默认不启用）：`src/snapshot.rs` 的 `Game::apply_turn_snapshots(snaps, advance)` +
   PyO3 `Game.apply_turn_snapshots`（同时暴露只读 `Game.pool_balance()` / `pool_species_violations()` /
   `invariant_violations()` 与 `snapshot_schema_version()`）。语义与白名单见 `docs/_history/MIRROR_SNAPSHOT_DESIGN.md`
   「实现状态」：字段白名单替换 + typed EID 重映射 + `pool_delta_unknown`（旧持有物按 pool parts 归还、
   注入实体 `pool_copies=0`）。不改变任何既有机制/数值与默认行为（无调用时零影响）。
7. **人类战团（board-only）注入**（新增能力，默认不启用）：`src/snapshot.rs` 的
   `Game::inject_board(seat, minions, tier)` + PyO3 `Game.inject_board(seat, [[card, atk, hp], ...], tier=None)`。
   只替换 `board`（+ 可选 `tier`）与派生 `last_board`；hand/shop/资源/生命周期/配对全部保留；
   新随从 `alloc_eid()` 重分配且 `pool_copies=0`（`pool_delta_unknown`），旧 board 持有量归还共享池；
   指向被移除旧实体的 typed 引用（`link/group/src`、`hats`、`revert_golden`、`discover_targets`）就地清空；
   逐座位事务（非法输入不改状态/`next_eid`）；**不设置** `ended_turn`。语义与近似边界见
   `docs/HUMAN_BOARD_OPPONENT.md`。不改变任何既有机制/数值与默认行为（无调用时零影响）。
8. **`Game.reseed(seed)`**（引擎接口扩展第 2 期，2026-11-23；新增能力，不被调用时零影响）：
   `g.rng = Rng::new(seed); g.seed = seed`。**只用于 `copy()` 出来的 rollout 副本或续局**：副本默认
   带着真实对局的 RNG 状态，在上面续局等于按「已实现的随机数」求值（`docs/RL_FORMALIZATION.md`
   §3.3 的 oracle 量）；`reseed` 之后副本的随机数只由 `seed` 决定。两个字段必须一起改：`seed` 在
   正常对局路径上还决定鼠王的类型轮转与 Pigeon Lord 的免费刷新（`recruit.rs::rat_king_type`）。
   不改变任何现有对局。回归：`tests/reseed.rs`。
9. **`Game.observe_privileged(p)` / `obs::observe_privileged`**（同上；布局 v1，`obs::PRIV_VERSION = 1`）：
   训练侧 critic 的**特权**输入，**不得用于策略决策**。`PRIV_FLOATS = 4440`、`PRIV_CARDS = 231`，
   Python 侧模块级常量 `PRIV_FLOATS` / `PRIV_CARDS` 一并导出；布局见 `docs/ENGINE.md`「特权观测」。
   纯函数：不改状态、不消耗随机数；普通观测（3227 + 124）不变。回归：`src/obs.rs` 单测。

除上面列出的新增与已登记的改动外，上游已有的公开 API 与行为不变：245 动作、3227+124 观测、
`state_json`、seed 确定性、BatchEnv 语义与上游一致。**`legal_mask` 不是逐位与上游相同**：fork 加了
`A_CANCEL` 逃生口（2026-11-08 引入，2026-11-23 收窄为只认付费饰品单，见文末两条）。

## 4. 数据

- `data/cards.json` 由上游 AutoTavern 37.0.2 发布物提供（3983 卡，ID 与顺序与 37.0.0 相同）；
  不再由 `tools/p2_data/gen_carddb_37.py` 生成，禁止手改。
- 当前数据版本：`37.0.2.256589`；`game_version()` 实测返回该值。
- 换数据：替换 JSON → `cd rust && python -m pip install -e .` → `cargo test --release -p hsbg-engine`。
- **37.0.2 升级**（2026-11-05）：公开接口不变（245 动作 / 3227+124 观测 / state_json / seed 确定性）；
  变化集中在随从/法术/饰品数值、池成员、大厅 t7–9 类型保底、Dark Gift 规则与 Kiri's Eclipse/Minion Bait。
  旧 37.0.0 checkpoint 可直接加载（卡表顺序不变）。

## 5. 测试/构建

```bash
cd rust
python -m pip install -e .
cargo build --release -p hsbg-engine
cargo test --release -p hsbg-engine
cargo build --release -p hsbg-engine-py          # PyO3 绑定 crate 至少要能编译
python -m pytest ../tests/test_rust_engine.py -q
python -m pytest ../tests/test_rust_engine_ext.py ../tests/test_infer_search.py -q   # reseed / 特权观测 / rollout 重播种
```

当前（2026-11-23 实测，`A_CANCEL` 逃生口收窄之后）：45 个集成测试文件 + 库内单测，共 47 个测试目标；
956 通过 / 0 失败 / 1 ignored。默认的 `cargo test` 遇到第一个失败的测试二进制就停，
要看到全貌必须加 `--no-fail-fast`。`N_ACTIONS=245`、`OBS_FLOATS=3227`、`OBS_CARDS=124`、
`PRIV_FLOATS=4440`、`PRIV_CARDS=231`。（收窄前：45 个目标，937 通过 / 1 失败 / 1 ignored，失败的是
`cards_diagnostics::no_action_step_and_environment_done_agree_without_terminal_reward`。）

## 6. 规则权威

- 机制/数值以 `hsbg_engine` + 官方 37.0.2.256589 数据为准；AutoTavern 是第三方重建，不是官方服务端。
- 任何机制修正必须：写失败测试 → 改 Rust → 跑全量 Rust 测试 → 记录到本文件（动机/证据/影响）。
- 不保留其它引擎作为 fallback。

## 2026-11-03 `tier_upgrade_discount`（A/B 关卡，默认 0 = 逐位等价）

- `RulesConfig::tier_upgrade_discount: i32`（默认 0，`#[serde(default)]`）：`upgrade_price()` 返回
  `(upgrade_cost + power_extra − discount).max(0)`。**只改升本费用计算**，收入/商店/其他规则一律不变。
- **默认 0 逐位等价**：`tier_upgrade_discount_zero_is_default` 断言默认配置下 `upgrade_price(0) == 5`；
  `tier_upgrade_discount_two` 断言折扣 2 下回合 1 升级价 5 → 3。
- 传播路径：训练入口 `--tier-upgrade-discount N` → 环境变量 `HSBG_TIER_UPGRADE_DISCOUNT` →
  `hsbg/az/train/game_rules.py::game_config_json()` → `E.Game(seed, config_json=...)`
  （采集 worker / 评估 / collector 的全部创建点）。
- 依据与 A/B 判据：`docs/_history/ECONOMY_CEILING.md` §5①（s28 系列：升本与盘子零和；A2 判据 t9 tier p50≥5、
  t9 Σ≥280、death≥11、human≤6.30）。

## 2026-11-05 `sell_minion` 越界防御 + 目标侧校验（B03 采集崩溃修复）

- 现象：B03（`runs/az_stage300m_b03`）在 77.69M decisions 时 `worker16` panic：
  `crates/hsbg-engine/src/recruit.rs:634:35: removal index (is 6) should be < len (is 5)`，
  发生在 `bot_play` 的招募阶段；训练进程 rc=1 退出。
- 修复（`Ctx::sell_minion` 与三个脚本调用方）：
  - `sell_minion` 在 `Vec::remove` 前检查 `idx < boards[side].len()`；越界时向 stderr 打印
    不变量违例 + 调用点回溯（`std::backtrace::Backtrace::force_capture`）并**跳过**该次 sell，
    不再 panic 打死采集 worker。
  - `EBG_Spell_032`（Channel the Devourer）、`BG20_HERO_301p`（Nightmare Ectoplasm）改用
    `locate` 返回的 `side`（原实现用 `me.side`），并校验 `i < boards[side].len()`；
    `BG23_HERO_306_Buddy` 增加同样的界检查。
- 回归：`tests/mechanics.rs::sell_minion_out_of_range_is_skipped`（越界 no-op、合法 sell
  仍生效）；`cargo test --release -p hsbg-engine` 全绿（2026-11-05）。
- 说明：触发该越界的唯一路径未定位（纯 bot fuzz 约 10 万局未复现），防御 + 回溯日志用于
  下一次复现时定位；三种改法都不改变合法路径的行为。

## 2026-11-03 `gold_bonus_by_turn`（A/B 关卡，默认空 = 逐位等价）

- `RulesConfig::gold_bonus_by_turn: Vec<(u32, i32)>`（默认空）：`start_turn_player` 时
  `gold = min(base + max_gold_bonus, 99) + gold_bonus_at(turn) + gold_next_turn`；
  **只加指定回合的额外金币**，其余规则不变。依据：Firestone 真实成功组 p90 收入差额 t5 +1 / t7 +1 / t9 +3。
- **默认空逐位等价**：`gold_bonus_by_turn_zero_is_default` 断言默认无加成；`_applies` 断言 t2 base 4 + 1 = 5。
- 传播：训练入口 `--gold-bonus-turn "5:1,7:1,9:3"` → `HSBG_GOLD_BONUS_TURNS` → `game_config_json()` → 全部 `E.Game(config_json=...)`。
- **2026-11-07 `RulesConfig::banned_trinkets: Vec<String>`（默认空）**：生成饰品报价时
  `flow.rs::trinket_offer` 的候选集里直接剔除这些 card id（按 `CardDef.id` 字符串比对）。
  用途：`docs/_history/B07_DESIGN.md §9` 的「加重护手（`BG36_MagicItem_414`）禁用」对照实验——
  该饰品回合结束 +1/+1 且每回合翻倍，会让低本阵容把属性滚到 5 倍以上，干扰"升本换核心"的评估。
- 传播：环境变量 `HSBRSIM_BAN_TRINKETS="id1,id2"` → `hsbg/az/train/game_rules.banned_trinkets()`
  → `game_config_json()` → 全部 `E.Game(config_json=...)`；训练/评测同时生效。
- 测试：`tests/trinket_ban.rs`（禁用它后 24 个种子 × lesser/greater 报价均不含该 id；
  禁掉全部 lesser 饰品时报价退化为空且不 panic）。
- **2026-11-08 空 mask 死锁修复（付费饰品单买不起时无合法动作）**：
  现象：训练采集持续报 `存在无合法动作的行（mask 全 False）`（今天 194 个现场 dump）。
  根因：`Pending::Trinket { free: false }` 的报价单挂起后金币被花掉，四个选项
  `trinket_price(p, t) > gold` 全部不可选，而 `Pending::cancellable()` 对饰品单恒为
  false —— `legal_mask` 的 pending 分支只置 `A_CHOOSE*`/`A_CANCEL`，于是整座 mask 全
  false，`needs_action` 又为 true，整局卡死。
  修复：①`actions.rs::legal_mask` 在 pending 分支统计"有没有任何合法选项"，若一个都
  没有则**强制放行 `A_CANCEL`**（逃生口；2026-11-23 收窄为只认付费饰品单，见文末对应条目）；
  ②`recruit.rs::cancel` 识别"付费饰品单一个
  都买不起"的情形，走已有的 `drop_unaffordable_trinket_offers` 放弃该单（而不是报
  `nothing to cancel`）。
  验证：`tests/empty_mask.rs` 用现场 dump（`tests/fixtures/empty_mask_trinket.json`）
  断言修复后 mask 含 `A_CANCEL`、`apply` 成功；离线重放 **194/194** 个历史 dump 全部
  恢复出合法动作（修复前 18/194 复现空 mask）。

## 2026-11-23 `A_CANCEL` 逃生口收窄（`legal_mask` 与 `apply` 的一致性修复）

- 现象：`tests/cards_diagnostics.rs::no_action_step_and_environment_done_agree_without_terminal_reward`
  自 2026-11-16 起失败（§5 的旧条目记为「原因未定位」）。在反事实配置「全部英雄被禁」下，
  `SoloEnv::legal_mask()` 不再是全 False（断言 `!e.legal_mask().iter().any(|v| *v)` 失败）。
- 根因：2026-11-08 的空 mask 死锁修复把 `actions.rs::legal_mask` 的待选分支写成
  `m[A_CANCEL] = top.cancellable() || !any` —— **任何**待选只要一个选项都点不了就放行 `A_CANCEL`；
  而 `recruit.rs::cancel` 只对「付费饰品单一个都买不起」返回 `Ok`，其余一律
  `Err("nothing to cancel")`。英雄选择单的选项为空时于是出现「mask 说合法、`apply` 报错」，
  违反「`legal_mask` 允许的动作一定被 `step` 接受」。
  逐个核对 `option_legal` 与各 `Pending` 的构造点：默认配置下能出现「无可选项」的只有付费饰品单
  （单子挂起后金币被花掉）。`Discover` / `Target` / `HeroPowerChoice` / `Quest` 的构造点都保证非空
  （`Discover` 的选项被就地筛空时整张单会被移除），`ChooseOne` 恒 2 项，`Timewarp` 恒有「离开」项，
  免费饰品单的选项恒可选；空的 `HeroSelect` 只在「大厅没有可选英雄」的反事实配置下出现。
- 修复：新增 `Game::unaffordable_paid_trinket(p, top)`（判定与 `cancel` 逐字对应，常规单与替换单
  都算），`legal_mask` 改为 `m[A_CANCEL] = top.cancellable() || self.unaffordable_paid_trinket(p, top)`。
  其余「无可选项」的待选 mask 如实全 False，交给各驱动已有的「无合法动作」路径：`SoloEnv::step` →
  `StoppedReason::NoProgress` + `illegal: "stalled: no legal action"`；`bot::run_bot_game` 与 `BatchEnv`
  的 bot 座位 → `NoProgress`；`BatchEnv` 的受控座位提交任何动作都被拒绝（`rejected`，与此前 `apply`
  报错时一样），采集侧的「mask 全 False」检查会如实看到全 False。`cancel` 本身没改，2026-11-08 的
  死锁修复（付费饰品单买不起 → 放弃该单）完整保留。
  `recruit.rs::cancel` 开头那句「与 `legal_mask` 的 `!any` 分支对应」的注释已过时
  （该文件不在本次写范围，未改）。
- 验证：`cards_diagnostics` 6/6 恢复通过（此前 1 项失败）；`tests/empty_mask.rs`（现场 dump，是一张
  付费**替换**单）仍通过；新增 `tests/cancel_escape.rs` 6 项 —— 空 `HeroSelect`（真实构造路径：全部英雄
  被禁）与 6 种无可选项的待选（含合成的空 `HeroSelect`）→ mask 全 False 且 `apply(Cancel)` 报错；
  付费常规单 / 替换单全买不起 → mask 含 `A_CANCEL` 且 `apply` 成功、该单被移除；买得起的 /
  免费饰品单与 Timewarp 不放行；可取消的目标选择照旧放行；12 局全 bot 对局里每个待选决策点上
  mask 允许的每个动作都在副本上被 `apply` 接受。
  `cargo test --release --no-fail-fast -p hsbg-engine`：47 个测试目标，956 通过 / 0 失败 / 1 ignored
  （修复前 45 个目标，937 通过 / 1 失败 / 1 ignored）。
- 影响：默认配置的正常对局没有行为变化。唯一差别是「无可选项且不可取消」的待选不再谎报一个会被
  拒绝的 `A_CANCEL`；这类局面在默认配置下只会由引擎缺陷产生，原先同样卡死。

## 2026-11-23 引擎接口扩展第 2 期：`Game.reseed` 与特权观测 `Game.observe_privileged`

- 动机：`docs/RL_FORMALIZATION.md` §3.3 —— 搜索在 `copy()` 出来的副本上续局，副本带着真实对局的
  RNG 状态，等于在已实现的随机数上求值（oracle 量）。`hsbg/az/train/infer_search.py` 自此对每个
  rollout 副本 `reseed`，种子只由 `(base_seed, 第几次搜索, 候选序号, 副本序号)` 决定 ——
  **有意的语义变化**：K=1 greedy 的搜索结果不再与旧路径逐位相同；引擎没有 `reseed` 时直接抛
  `ReseedUnavailable`，不回退。特权观测给训练侧 critic（同文 §17 的 S3）用。
- 改动：见 §3 第 8、9 条。不改任何机制 / 数值：`reseed` 只写两个公开字段，`observe_privileged`
  是纯函数。
- 验证：`tests/reseed.rs` 5 项、`src/obs.rs` 单测 7 项；Python 侧 `tests/test_rust_engine_ext.py` 9 项、
  `tests/test_infer_search.py` 19 项（临时安装下实测）。

## 2026-12-02 `CardId` 扩容 u16→u32（M0，37.2 升级前置）

- 动机：`CardId` 的实例位占 bit 12..15，基下标上限 4095；37.2 表约 4293 张，4096..4292 会被
  `BASE_MASK=0x0fff` 静默折回（如 4292→196），`idx()` 指向错误卡且不报错。见 `docs/UPGRADE_37_2_0.md` D1。
- 改动：`pub struct CardId(pub u32)`；`COPY=0x8000_0000`、`INSTANCE_MASK=0xF000_0000`、
  `BASE_MASK=0x0FFF_FFFF`；`instance()/instance_ordinal()/copy()/base()/idx()` 的位段从 12 移到 28；
  全部 `CardId(x as u16)`→u32（`cards.rs` 加载、`script.rs`、`recruit.rs`、`content/*`、`debug.rs`、
  `guard.rs` 的 `u16::try_from`→`u32`、py 绑定、测试）；`recruit.rs` 两处硬编码 `| 0x8000` 改用
  `CardId::COPY`。
- 语义：小 id 的数值/序列化/JSON 不变；实例/副本标记移到高 4 位；`copy()` 仍是 mark 8（ordinal 1）。
  **旧 `state_json`/fixtures 里带实例标记的 CardId 需要迁移**
  （`tests/fixtures/empty_mask_trinket.json` 已按 `(old & 0x0fff) | ((old>>12)<<28)` 迁移 123 处）；
  跨卡表的存档本来就被 `check_loaded` 拒绝。
- 回归：`src/cards.rs::card_id_layout_supports_base_ids_above_4095`（4095/4096/4292 + 16 ordinal
  往返 + copy/base/idx）；`cargo test --release -p hsbg-engine --no-fail-fast`：47 targets，
  957 passed / 0 failed / 1 ignored（2026-12-02）。
- 后续：data-372 的 p2_372 表落地后替换 `data/cards.json` 并重装；N_CARDS 约 4293 远小于
  2^28，无需再动 CardId。

## 2026-12-02 M1：37.2 系统 + layout v2（engine-372）

- **观测 layout v2**：`Kw::RESILIENT` 追加为第 13 个关键词（bit 12，列 20，旧 12 位不动）；
  `MINION_F 31→32`、`ITEM_F 40→41`、`OBS_FLOATS 3227→3317`、`PRIV_FLOATS 4440→4559`、
  `OBS_CARDS 124`/`PRIV_CARDS 231` 不变；`PRIV_VERSION 1→2`；py `card_static` 的列数改用
  `Kw::NAMES.len()` 动态（66→67）。
- **Bonus Keyword**：`Kw::BONUS` 以 RESILIENT 替换 STEALTH（内容侧 `BONUS_KWS` 已改为引用
  `Kw::BONUS`）。新增 `Event::KwGained{side,eid,kw,temp}`（`ev::KW_GAINED`, bit 25），
  `give_kw/give_kw_temp` 只在新获得 BONUS 关键字时派发，`kw_gain_depth` 上限 16 防递归；
  `Ctx::kw_gain_events` 诊断计数。
- **Resilient**：`combat.rs::do_attack` 对被攻击方承伤 `(atk+1)/2`（向上取整），攻击方不减伤，
  Cleave 溅射同样减半；`tests/upg372_systems.rs` 锁死。
- **Mission**：`CardDef.mission`/`script_data[0]` = 目标；`Minion.mission_progress/mission_done`；
  `Ctx::mission_advance(eid,n)->bool`（完成那次 true，战斗内写回真实 warband）、`mission_left`、
  `mission_goal_of(eid|card)`；三连 `merge_golden` 重置（完成过的归零、未完成保留进度），
  `Minion::reset_mission` 供 `make_golden` 调用。
- **Deity (x)**：`CardDef.deity` 阈值（0→cfg fallback）；`flow::DEITIES` 加 N'Zoth 且按表过滤；
  `Ctx::deity_threshold`/`deity_to_sleep`（N'Zoth 同 combat 再唤醒）；`check_deity` 有 16 次唤醒上限。
- **事件载荷**：`Event::Discarded{atk,hp,kw}`、`Event::Sold{kw}`、`Event::ShieldLost{amount}`、
  `Event::SummonExcess{side,card}`（`ev::SUMMON_EXCESS`, bit 26）。
- **新 helper**：`last_sold()`（卖出快照）、`give_temp_deathrattle`/`Minion.temp_dr`（下回合到期）、
  `give_summon_deathrattle`/`give_temp_summon_deathrattle`（`SummonDr` 带 stats/kw/到期，无 enchant id）、
  `copy_rally_from`/`Minion.gained_rally`（动态 Rally）、`trigger_battlecry_of_card`、
  `trigger_deathrattles_now`、`trigger_rally`；`Script::aura`（AURA 动态 stats，bonus_of 应用）；
  `Kw::EXTRA_RALLY`（`flag::EXTRA_RALLY`，rally_mult 支持金色 3 次；Battlecry/Deathrattle 双 flag
  已支持金色 3 次）。
- **经济/商店**：`CardDef.bg_cost` 覆盖随从买价（slot_price/obs/legal mask）；`Item::Spell` 读
  `ShopSlot.price`（Bounty 1 费）；`Player.next_battlecry_discount`（Future Fighter，买一张消费 1 层）；
  `Ctx::arm_spell_discount`（Seer 每回合 2 张 -2）、Concierge（给属性法术 -1/金 -2）、
  Timewarped Future Fighter（酒馆 Battlecry 随从 -1/金 -2）静态规则；
  `Ctx::append_bounty_slots`/`refresh_with_bounties`、`give_growing_ooze`/`growing_ooze_discarded`
  （BG36_305 脚本在 `content/upg372_sys`）；`buff_tavern_tier`（BG35_152）、`bump_race_bonus`
  （Beast/Dragon 全局）、`PlayerStats.damage_taken_total`（BG37_007 aura via `Script::aura`）、
  `automatons_summoned`（BG_TTN_401）、`minions_bought_turn`（BG37_HERO_300p）、`buy_lock_until_gold`
  （BG37_HERO_301p）。`TargetSpec::HandMinion`/`HandStatSpell`、`script::is_stat_spell`。
- **英雄**：`BG37_HERO_300p Strategic Edge`、`BG37_HERO_301p Dawn of the Infinite` 脚本在
  `content/upg372_sys`（跳首回合 + Major Timewarp，买牌锁到花掉 45 Gold）。
- **回归**：`tests/upg372_systems.rs` 28 条；`cargo test --release -p hsbg-engine --no-fail-fast`
  1259+ passed / 0 failed / 2 ignored（2026-12-02，共享 target）。

## 2026-12-02 M0：换表到 37.2.0.258741 + 数据管线（data-372 + Lead）

- **引擎数据**：`rust/crates/hsbg-engine/data/cards.json` = `data/p2_372/cards_372.json`
  （sha256 `e06dbc28…`，4293 卡：mapped 4005 + compat 288；`N_CARDS=4294`）。`lib.rs` 的
  `GAME_VERSION`/`SERVER_RULES_VERSION` 回退常量改为 `37.2.0.258741`/`37.2.0`；
  `game_version()` 实测 37.2.0.258741。旧 37.0.0/37.0.2 表字节不变（冻结）。
- **数据管线**：`tools/generate_bg_data.py --tag 258741 --out data/bg_372`（导出 Zod 新 tag：
  RESILIENT/MISSION/OLD_GOD/OVERRIDE_BG_COST/TIMEWARPED/NUM_6/SUBSET_ABERRATION/END_OF_TURN/AURA，
  内嵌 XML zhCN）；`tools/p2_data/gen_carddb_372.py`（输入 data/bg_372 + 37.0.2 compat，
  输出 `data/p2_372/{cards_372.json,MANIFEST.json,index_map.json,card_zhcn_372.json}`，`--check` 幂等）。
- **池口径**：minion 256 / spell 77 / hero 120 / trinket 234 / tier7 12 / **timewarp 505**
  （从 BACON_TIMEWARPED 重算；旧继承值 253 作废）。**Duos 独占 135 张 BGDUO：pools=[]、
  reachable=false，不实现**。NAGA 按官方池 tag（BG31_330 入池，D7）。trinket 池 234 沿用
  37.0.2 基线（37.2 无官方 offering 表，MANIFEST 记录）。
- **卡牌新字段**：`mission: bool`、`deity: u8`、`bg_cost: Option<i32>`、`script_data: Vec<i32>`
  （定长 6，新卡 {0}..{5} 数值）；`keywords` 只含真实关键词。
- **下标映射**：`data/p2_372/index_map.json`（old 3983 → new 4293；moved 3434；197 张
  new_index ≥4096；CardId 已 u32）。模型卡表路径改为 `data/p2_372/cards_372.json`
  （`entity_model` 集中常量；缺失时告警回退旧表）。
- **回归**：`pytest tests/test_p2_data_372.py` 40 passed；`--check` 幂等；旧表 sha 未变；
  `tests/upg372_pool_guard.rs`（非 ignore）池覆盖：标准池全 implemented，
  仅 3 张 design gap（BG34_Treasure_902/966 跨局 warband 快照、BG37_Giant_910 猜测 UI）。

### 37.2 跨局/隐藏信息类卡（引擎扩展，2026-12-02）

- **跨局战队快照 API**：`Player.last_warband: Vec<LastWarbandEntry>`（每个座位各自一条；serde default；
  `LastWarbandEntry{card,atk,hp,kw}`）、`Game::set_last_warband(seat, &[(CardId,atk,hp,kw)])` /
  `clear_last_warband(seat)`，Python `Game.set_last_warband(seat, entries)`。
  引擎本身不产生「上一局」语义，由模拟环境在开局前按座位注入（**训练默认空**）。
  `BG34_Treasure_902/966`（Timewarped Master Thief / Thief）用它做 Discover：空快照时显式 no-op。
- **猜测交互**：`BG37_Giant_910`（Timewarped Holmes）Activate(0)：选项 = 下个对手**上一次可见**战队的至多 3 张卡；
  `Script::discover_pick` 在结算时检查所选卡是否仍在该对手**当前**战队，命中才获得复制（否则消耗）。
  使用引擎已有的 Discover/Pending 交互层，没有新增 UI 协议。
- 池覆盖守卫 `upg372_pool_guard` 已去掉白名单：**全部池内卡 implemented**；新增测试
  `tests/upg372_design_gaps.rs`（5 条）。

## 2026-12-16 先攻：随从数相同时随机，不看酒馆等级

- 现象：`combat.rs::first_attacker` 在双方随从数相同时让酒馆等级高的一方先攻，等级也相同才随机（AutoTavern 原样）。
- 证据：
  - hearthstone.wiki.gg「Battlegrounds」页 Combat Phase / Attacking：“If the number of minions is equal for both
    players, one of the players is randomly selected to attack first.”，先攻规则里没有酒馆等级。
  - 国服 37.2.0.258741 的 `Power.log`（83 场能认出先攻方的战斗，取每场 GameState 的第一个 `BLOCK_START BlockType=ATTACK`）：
    随从数相同、等级不同的 3 场里 2 场是等级低的一方先攻（按旧规则应为 0 场）；随从数相同、等级也相同的 27 场里，
    记录日志的一方先攻 11 场。
- 修复：随从数相同即 `rng.below(2)`。
- 影响：随从数相同、等级不同的战斗多抽一次随机数，这类战斗在同 seed 下的结果与旧版不同；机制修正，不加开关。
- 回归：`tests/mechanics.rs` 的 `n1_higher_tier_attacks_first_on_equal_boards` 改为
  `n1_equal_boards_first_attacker_is_random_whatever_the_tiers`（双方各一个 3/3、等级 1 对 3，40 个 seed 里两边都有先攻）；
  `cargo test --release -p hsbg-engine` 全绿（2026-12-16）。Python 测试未跑。

## 2026-12-17 时空扭曲百夫长：显示本回合剩余次数（`shown`）

- 现象：`BG34_PreMadeChamp_200` Timewarped Centurion 的“每回合 3 次”记在 `counter` 里，但没有 `shown`，
  从游戏状态重建局面时（按卡面数字找 `counter`）无法知道本回合还剩几次，总当作 3 次。
- 证据：国服 `Power.log` 里它的 `TAG_SCRIPT_DATA_NUM_1` 新建时是 3，每次触发减 1（3→2→1→0），到 0 后再施放酒馆法术
  不再得到复制；按 3 次重建的局面在两局里有 70 余个出牌决定与日志不符（多一张复制）。
- 修复：`shown` 返回剩余次数（金色是 `[2, 剩余]`，与卡面数字对应）。
- 回归：`tests/shown_timewarp.rs::progress_counters_show_what_is_left` 加一条。

## 2026-12-17 被“倒转”的伤害仍算作英雄本局受到的伤害（痛苦汇集者）

- 现象：`rewind_hero_damage`（灰烬腐蚀者、时空扭曲倒带者等“英雄受到伤害后，将其倒转”）把这次伤害从
  `stats.damage_taken_total` 里减掉，`BG37_007` Pain Promoter（“你的英雄本局每受到 1 点伤害，便拥有 +1/+2”）因此不长。
- 证据：国服 `Power.log`，场上有灰烬腐蚀者和痛苦汇集者时，愤怒编织者对英雄造成 1 点伤害：护甲 5→4，腐蚀者触发把护甲
  倒回 5，之后痛苦汇集者 +1/+2（55/95→56/97）；一局里这样的决定有 6 个与引擎不符。
- 修复：倒转只恢复生命和护甲，不再改 `damage_taken_total`。
- 回归：`tests/upg372_systems.rs::hero_damage_total_drives_pain_promoter_aura` 加上被倒转的一次伤害。

## 2026-12-17 成长软泥怪：被弃掉时自己生效，“强化之后的成长软泥怪”加的是效果

- 现象：`BG36_305` Growing Ooze 的效果写成“在手牌中监听弃牌事件”，但弃牌事件发出时被弃的那张已经离开手牌，
  所以单独弃一张软泥怪什么也不发生；手里另有一张软泥怪时反倒由那张触发。“Improve future Growing Oozes”
  被实现成新软泥怪的身材变大（`give_growing_ooze`：2+2k/1+k）。
- 证据：国服 `Power.log`（德雷阿佳丝一局）：弃掉软泥怪时由被弃的那张触发（`BLOCK_START BlockType=TRIGGER` 的实体就是它），
  所有随从 +2/+1；之后新得到的软泥怪身材仍是 2/1，`TAG_SCRIPT_DATA_NUM_1/2` 是 4/2，弃掉时所有随从 +4/+2；
  再往后 6/3、8/4……每弃一张软泥怪加一次基数。弃别的牌不影响它。
- 修复：弃牌时在 `content::on_discard` 里结算：随从和神明 +2k/+k（k = 1 + 本局已弃的软泥怪数），再计数；
  软泥怪的脚本只留 `shown`（显示 2k/k）；去掉 `give_growing_ooze`。
- 回归：`tests/upg372_systems.rs::growing_ooze_discarded_buffs_and_improves_the_next` 取代原来按身材成长的测试。

## 2026-12-17 时空扭曲劫掠者：被换成悬赏的酒馆随从要放回卡池

- 现象：`BG37_Giant_233` Timewarped Looter 把酒馆里 2 级及以下（金色 3 级）的随从换成悬赏时直接覆盖了格子，
  那张随从占着的卡池份数没有还回去，卡池每次少一份。`tests/games.rs::random_play_keeps_invariants`
  在卡牌数据稍有变化（对局走向不同）时就会在卡池守恒上失败（种子 3 第 10 回合，敌意砍价者少 1 份）。
- 修复：替换时把原来的随从 `pool.return_minion` 放回卡池。
- 回归：`tests/upg372_tw.rs::looter_replaces_low_tier_tavern_minions_with_bounties` 多断言一份放回卡池。

## 2026-12-17 星元自动机：手牌和酒馆里的那张把已召唤的都算作“其他”

- 现象：`BG_TTN_401` Ancestral Automaton 的加成按“本局召唤过的其他自动机”算，引擎一律用召唤数减 1。
  还没召唤的（手牌、酒馆里的）不该减：它打出后计数加 1、减去自己，属性不变；引擎却在打出时多给一份。
- 证据：国服 `Power.log` 里本局召唤数（玩家附魔的计数）是 5 时，手牌里那张的 `BG_TTN_401e` 是 +20/+10
  （5 份，热修后每份 +4/+2），打出后场上那张仍是 +20/+10，计数变 6。
- 修复：`bonus_of` 按随从所在位置（`Place`：战场、手牌、酒馆）算，只有战场上的减去自己。
- 回归：`tests/upg372_ret.rs::ancestral_automaton_in_hand_counts_every_one_summoned`。

## 2026-12-16 37.2 服务器热修的两处数值：星元自动机、邪恶仪式

- 现象：国服客户端仍是 37.2.0.258741（`cards.json` 的文本来自它），但服务器已按热修后的数值结算，与客户端卡牌文本不同：
  - `BG_TTN_401` Ancestral Automaton：每召唤过一个其他星元自动机 +4/+2（金色 +8/+4），引擎是 +3/+2（金色 +6/+4）。
  - `BG37_900` Unholy Ritual：亡语召唤一个 1/1 骷髅，引擎召唤两个。
- 证据：
  - HearthstoneJSON 当前（latest）的卡牌文本：BG_TTN_401 “Has +4/+2 for each other Ancestral Automaton…”，
    BG_TTN_401_G “+8/+4”，BG37_900 “Deathrattle: Summon one 1/1 Skeleton.”
  - 国服 37.2.0.258741 的 `Power.log`：同一局召唤过 3 只星元自动机时，场上每只是 11/8（3+2×4、4+2×2，按 +3/+2 应为 9/8），
    其附魔的 `TAG_SCRIPT_DATA_NUM_1/2` 是 4/2。邪恶仪式按两个骷髅模拟时，一个带十个仪式的随从那场被算成 86% 胜、实际输了；
    按一个骷髅是 45%。
- 修复：`engine.rs::bonus_of` 的 3→4；`upg372_spells` 的 `summon_n(.., 2, ..)` → 1。`cards.json` 不动（仍是 258741 官方数据）。
- 回归：`upg372_ret.rs::ancestral_automaton_scales_with_others_summoned`、`upg372_systems.rs::automaton_counter_scales_other_automatons`
  改为 +4/+2；`upg372_spells.rs` 的仪式测试改为一个骷髅；`cargo test --release -p hsbg-engine` 全绿（2026-12-16）。Python 测试未跑。


## 2026-12-23 酒馆战棋机制回归

- #10：切断克苏恩的触须与时空扭曲雏龙走私商之间的无限增益触发，保留走私商提供的生命值。
- #11：时空扭曲梦魇随机选择另一名友方亡灵，授予召唤梦魇的亡语。
- #12：群龙风暴和回荡咆哮叠加每次施法的回合结束增益，计入酒馆法术额外属性。邪恶仪式每次施放各赋予一个亡语。
