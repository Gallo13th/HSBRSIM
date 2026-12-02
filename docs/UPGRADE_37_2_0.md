# 37.2.0.258741 全量忠实升级：拆分、估时与里程碑

> 状态：**计划稿（2026-12-02）**。本文只做拆分、估时与里程碑；**没有实施**——仓库的引擎数据、模型输入表、
> 版本锁仍然是 37.0.2.256589。依据：项目所有者 2026-12-02 决定做「37.2.0.258741 全量忠实升级」，
> 本次先给拆分与估时（[DECISIONS.md](DECISIONS.md) D-20261202-01）。
>
> 三个并行清点（只读仓库，产物在 `runs/upgrade_372/`，不入库）：
> 数据层（data-372）、Rust 机制（engine-372）、迁移耦合与门禁（env-372）。口径：**1 人日 = 6 有效小时**；
> 不确定项给区间；人日相加不等于墙钟（M2/M2c/M4b 可多流并行）。

## 0.5 实施进度（2026-12-02，进行中）

**已完成**
- 数据基座：`data/bg_372/` + `data/p2_372/`（4293 卡；minion 256/spell 77/hero 120/trinket 234/tier7 12/timewarp 505），
  引擎 `data/cards.json` 已换到 37.2.0.258741，`data_info()` 实测 4293/4294；旧表字节不变。
- `CardId` u16→u32（4293 卡、197 张新下标 ≥4096）；layout v2（3317/4559，RESILIENT 第 13 关键词位）。
- 16 项系统：Resilient/KwGained/Mission（含战斗回写）/Deity(x)+N'Zoth/TempDR/Excess/RaceBonus/HandSpell/
  bg_cost+SlotPrice/Bounty/Ooze/tier 酒馆 aura/AURA/Activate/Wisdomball helpful/自定义亡语等。
- 卡脚本：67 新随从 + 41 回归随从 + 9 新法术 + 4 回归法术 + 50 张变化卡 + 2 英雄/2 技能/5 Power 法术；
  timewarp 已实现 60（tw）+40（tw2）+12（tw3/tw4）张；池覆盖守卫 `tests/upg372_pool_guard.rs`
  标准池只剩英雄技能 1 项（已随 Dawn of the Infinite 落地）。
- Python：obs_std 3317、version_lock 37.2（catalog/rules/layout hash）、index_map、`baseline_sota_372.json` 骨架。
- Rust 测试（私有 target 全量）：**1250 passed / 4 failed**，既有 37.0.2 测试全部迁移绿；失败为个别新卡 shown/
  测试口径（修复中）。

**最终状态（2026-12-02 收尾）**
- 16 项系统全部落地；池覆盖守卫 `tests/upg372_pool_guard.rs` 已转正（非 ignore）：
  标准池 + timewarp 池全部 implemented，**只剩 3 张 design gap**（白名单带原因）：
  - `BG34_Treasure_902/966`：上一局 warband 的跨局快照（训练/批量模拟无跨局语义）；
  - `BG37_Giant_910`：猜测下个对手 warband 的交互 UI（引擎无猜测/提交层）。
- 引擎测试：`cargo test --release -p hsbg-engine --no-fail-fast` → **60 targets，1269 passed / 0 failed / 2 ignored**。
- Python 数据/测试迁移：人类库/comp 规格按 `index_map` remap（`tools/migrate_human_library_372.py`，0 unmapped）；
  全量 pytest 实测 **23 项失败，全部落在暂停前已知失败（22）∪ 共享卡 OOM**，**无新增失败**；
  `test_p2_data_372`(40)/`obs_std`/`action_space_std`/`at_layout_contract`/`priv_features` 等全过。
  （本机默认 python3.14 的 torch 缺 nvidia CUDA 运行时；用 py3.10+torch 的 venv 跑全量，见 docs/CURRENT_STATE.md §7。）
- 文档：`rust/FORK.md` 登记 CardId/M0/M1；`AGENTS.md`/`README.md`/`docs/DATA.md`/`CURRENT_STATE.md` 已切到 37.2；
  最终提交见 git。


## 0. 结论（先看这段）

1. **目标版本 = 37.2.0.258741**（HearthSim/hsdata tag `258741`，README `Version: 37.2.0.258741`，
   2026-12-01 推送；本轮已归档到 `reversed/hsdata_258741/`）。**当前基线 = 37.0.2.256589**。
   上游 AutoTavern 最新提交仍是 `1c2086a`（2026-11-04，37.0.2），**没有 37.2 的引擎数据与脚本可移植**，
   所以这是一次自建升级：数据用官方 hsdata 重建，机制按官方卡面重新实现。
2. **规模**：引擎卡表 3983 → 约 **4293**（+310；`N_CARDS` 3984 → 4294，若时光扭曲池补全还会更大）。
   * 新入池随从 **67**（S 2 / M 47 / L 18）、**回归池随从 41**（其中 39 张 37.0.2 无脚本）、新入池法术 **9**、
     回归法术 **4**、有效出池 110 随从 + 9 法术（轮换不影响引擎，只要 `pools` 标对）；
   * 397 张字段变化、170 条文本变化，其中 **50 张已实现卡必须改 Rust 脚本**（Mission 化 2 / 纯数值 14 / 重做 34）；
   * 新英雄 20 个 = **2 个可选中 + 18 个皮肤**；2 个新英雄技能；5 张 Power 法术；
   * **37.2 没有新增饰品 / 异变 / 暗赠 / 任务奖励 / 伙伴**（这些系统的旧内容只有数值/文本变化）。
3. **三个硬阻塞，必须先拍板**：
   * `CardId(u16)` 用 `INSTANCE_MASK=0xf000` 剥出实例位，**基下标只能到 4095**；trial 表有 197 张卡落在
     4096..4292，`idx()` 会**静默**指向错误卡（不报错）。→ 扩容（推荐 u32，或 14 位基下标 + 2 位实例）。
   * 新关键词 RESILIENT 必须进关键词枚举 → `MINION_F 31→32`、`ITEM_F 40→41`，
     **观测 3227→3317**、特权观测 4440→4559。这是布局 v2，**旧 checkpoint / 旧面板 / 旧 meta 数字全部不可比**。
   * 时光扭曲池：258741 有 **505** 张 `BACON_TIMEWARPED` 标记，旧池只有 253，缺 252 张（其中 151 张新卡，
     可玩 70 随从 + 11 法术）。要么纳入范围，要么在版本锁/文档里显式登记为已知缺口。
4. **估时**：核心（不含时光扭曲）**约 190 人日（约 160–225）**；含时光扭曲**约 225 人日（约 190–270）**。
   关键路径 M0→M1→M2→M5→M6。**6 人约 22–30 周；8 人约 16–22 周；4 人约 30–40 周**。
   M0/M1 结束（约第 4 周）用实测速度复估一次（§6.4）。
5. **本轮交付**：数据归档 + 差量清单 + 逐卡机制映射 + 迁移/门禁设计 + 本计划；**未改任何数据/代码**。
6. 引擎既有的「异变系统缺口」（无 `CardKind::Anomaly`）是 37.0 遗留项，**不在本次范围**；如要补，另立 15–25 人日项目。

## 1. 目标与不变量

- **忠实**：37.2 的池子/数值/文本/机制以官方 hsdata 258741 + 官方卡面为准；引擎继续是机制与数值的唯一权威。
  宁可显式报缺口，也不允许「卡在池里但没有脚本（白板）」或「文本已换、脚本未换」的静默偏差。
- **单源**：37.2 起引擎 `data/cards.json` 由 `data/p2_372/` 生成（不再依赖上游 AutoTavern 发布物，
  也不再维护两套 3983 表）。MANIFEST 记生成命令与 sha256。
- **门禁**：每个里程碑结束都必须能过对应测试；**不允许把「改前就失败」的测试算通过**（[CURRENT_STATE.md](CURRENT_STATE.md) §7）。
- **不进训练**：升级期间训练与 SOTA 判定冻结；只有 M6 做完再开新块。旧 `4.523 / L50 0.536` 只作历史。
- **范围外**：训练配方改动、搜索/自对弈改动、竞技场/人类数据授权、异变系统（遗留缺口）。

## 2. 事实基座（2026-12-02 实测）

| 层 | 文件 | 版本 / 规模 | 备注 |
|---|---|---|---|
| 引擎数据 | `rust/crates/hsbg-engine/data/cards.json` | **37.0.2.256589**；3983 卡；sha256 `7a02d107…` | `include_str!`，换表必须重装 |
| 模型输入表 | `data/p2/cards_37.json` | **37.0.0.255790**；3983 卡；sha256 `26e40386…` | 冻结，模型 `card_text` 的来源 |
| 原始快照 | `reversed/hsdata_255790/`、`reversed/hsdata_258741/` | 255790 / **258741**（本轮新归档） | 258741 的 XML sha256 `839b37f3…` |
| 观测 / 动作 | `hsbg/env/obs_std.py`、`action_space_std.py` | 3227 floats + 124 cards；245（+29 仅声明） | 布局由引擎 `obs.rs` 决定 |
| 版本锁 | `hsbg/az/train/version_lock.py` | `RUNTIME_BASELINE=37.0.2.256589` | 其它版本 fail-closed |
| SOTA | `runs/b15_16m_dynamic_frozen_block2/model.pt` | `card_static (3984,66)`、`card_text (3984,64)`、`card_id (3984,48)`、`card_head (3983,384)` | 换表后形状不匹配会硬失败（好事） |
| 评测 | `runs/eval_v2/`、`data/baseline_sota.json`、`data/sota_pool.json` | 4.523 ± 0.023（7,680 局）；主尺子 L50 0.536 | 跨版本一律「不可比」 |
| TavernBench | `benchmarks/tavernbench/` | 26/26（仅评分复现） | 36.6.3 states 不可加载进新引擎 |

本轮归档（`reversed/hsdata_258741/`，`reversed/` 不入库）：`CardDefs.Bacon.xml` 17,276,383 B /
sha256 `839b37f3def60aef61380394df2ada5d9731d3d15335f3adc3180955a5b6fe07` / `build="258741"` / 6173 Entity；
`RaceTagMap.xml`、`README.md`、`source.json`、`.sha256` sidecar。

## 3. 37.2.0 相对 37.0.2 的差量

### 3.1 官方数据（与 HSJSON 同源交叉核对）

- HSJSON 全卡 36,390 → 36,802（+412 = 新增 413 − 删 1）；BATTLEGROUNDS 5,787 → 6,173（+386 = 387 − 1），
  与 XML 的 6173 个 Entity 一一对应。
- `tools/generate_bg_data.py` 用 258741 XML **dry-run 成功且不写文件**：新池 minion 250
  （tier 1–7：21/34/45/55/53/30/12；含 Activate 16）/ 法术 80；`bg_cards` 3534→3840、heroes 118→120、
  hero_powers 165→167、tavern_spells 205→226。
- 258741 XML **自带 zhCN**（新池 76/76 有中文名/文）。现有 `data/card_zhcn.json` 是旧快照
  （0 张新卡、327 处与 258741 不同），需要从 XML 重建（见 D5）。
- 新 tag 尚未被 `generate_bg_data.py` 映射：`KEYWORD_RESILIENT(4983)`、`BACON_MISSION(4607)`、
  `BACON_SUBSET_ABERRATION`、`END_OF_TURN_TRIGGER`、`AURA`、`TAG_SCRIPT_DATA_NUM_6`；
  `BACON_TIMEWARPED(4503)` 有映射但**从未导出**（见 §3.4）。
- p2 试跑（用 258741 数据、生成器常量未改）：3983 → **4293**（mapped 3695→4005、compat 288 不变、
  脚本引用缺失 id = 0）；但 `pools.timewarp=253`、`pools.trinket=236` 仍是继承值，**不是最终产物**。

### 3.2 内容差量

| 项 | 数量 | 说明 |
|---|---:|---|
| 新入池随从 | 67 | tier 1–6 = 3/7/16/18/16/7；种族 ABERRATION 9、BEAST 9、ELEMENTAL 8、UNDEAD 7、MECHANICAL 6、PIRATE 6、DRAGON 5、MURLOC 5、QUILBOAR 4、NONE 4、DEMON 4 |
| 回归池随从 | 41 | 37.0.2 在数据里但不在池；其中 39 张引擎无脚本，漏做会被 `implemented()` 静默滤掉 |
| 新入池法术 | 9 | BG37_311/320/890–894/900/901 |
| 回归法术 | 4 | Echoing Roar / Sanctify / Deepwater Clan 无脚本，Pointy Arrow 已实现 |
| 有效出池 | 110 随从 + 9 法术 | 141 张带旧池标记的卡不再进池（轮换只在数据层，不需要引擎改动） |
| 字段变化 | 397 | 396 + armor（C'Thun 20→12）；池标记 153、cost 32、文本 170 |
| 需改脚本的已实现卡 | 50 | Mission 化 2 / 纯数值-关键词 14 / 重做 34 |

### 3.3 机制差量（16 项系统，engine-372 逐项给证据与落点）

| 系统 | 现状 | 人日 | 关键点 |
|---|---|---:|---|
| Resilient（新关键词） | 无 | 2.5 | 被攻击半伤向上取整、攻击不减；Cleave 口径先用测试锁死 |
| Mission（随从任务） | 无 | 2.0 | 在场累计、完成一次、三连重置保留进度；数据 `BACON_MISSION(4607)` + `TAG_SCRIPT_DATA_NUM_1` |
| KwGained（获得 Bonus Keyword 事件） | 无 | 2.0 | 需统一 `give_kw*` 派发并防递归（触及所有给关键字路径） |
| Deity(x) + N'Zoth | 部分 | 2.5 | 阈值改每卡自带（4/4/3）；N'Zoth 同 combat 再次唤醒 |
| Bounty 刷新系统 | 部分 | 1.5 | 刷新替换/追加 Bounty 槽；卖出自带 Bounty |
| Growing Ooze | 无 | 1.5 | 新 token + 弃牌成长 + Can't be tripled |
| 手牌法术数值加成 | 无 | 1.0 | 数据驱动判定「gives stats」 |
| 临时亡语 | 无 | 1.5 | 到下一回合；死亡批次/金卡合并语义 |
| excess-summon 触发 | 无 | 1.0 | 满场召唤被拒时派发 |
| Beast 全局加成 | 部分 | 1.0 | 复用 Undead 路径 |
| Bonus Keyword 集合 | 已有 | 1.0 | Stealth → Resilient（含观测/展示） |
| 依赖旧卡补齐 | 部分 | 2.25 | Echoing Roar / Sanctify / Ancestral Automaton / Recurring Nightmare |
| BG 费用覆盖 | 无 | 0.5 | `BACON_OVERRIDE_BG_COST(2437)` |
| Activate 补全 | **已完整** | 0.5 | A_ACTIVATE 23..30、每回合 1 次、26 个现有脚本；245 动作不变 |
| Rally | **已完整** | 0 | 已有 `run_rally` |
| Timewarp 系统 | 已有 | 0.5 | `is_power` 前缀加 `BG37_` |

合计 **21.25 人日**；其中 obs/PRIV 编码（layout v2）另计 2.5 人日（M1）。

### 3.4 时光扭曲（是否纳入见 D3）

258741 有 505 张 `BACON_TIMEWARPED`；旧池 253。差 252 张（151 张新卡），可玩拆成 **70 随从 + 11 法术**，
逐卡脚本估 **34.55 人日（±30%）**。旧管线「从 36.6.3 继承 timewarp 池」的做法在 37.2 下是错的，必须从 tag 4503 重算。

### 3.5 对首轮口径的修正（数据层复算）

1. 「67/9」是**新卡入池**，不是净增量——实际新带池标记 108/13（41/4 张老卡回池），净池 252→250、76→80。
2. 「轮换出池 132」含 22 张 NAGA（2 张同时 BGDUO）；**有效单人池出池 110 + 9**。
3. 字段变化应为 **397**（漏了 armor 的 C'Thun）。
4. 「hsdata 无本地化」不成立——258741 XML 自带 zhCN。
5. 本机 `reversed/hsdata_256589/` 为空，逐卡 XML diff 只能拿 HSJSON 256589 当旧侧；归档 258741 后此问题不再扩大。

## 4. 先拍板的决定（D1–D8）

| ID | 问题 | 建议 | 影响 / 不做的后果 |
|---|---|---|---|
| D1 | `CardId` 容量 | **扩容**：u32（推荐），或 `u16` 保留 14 位基下标 + 2 位实例位；`INSTANCE_MASK` 改为 3 位 | 不做：197 张卡静默指向错误卡，obs/脚本/embedding 全错 |
| D2 | 布局 v2 | **批准** `OBS_FLOATS 3317`、`PRIV_FLOATS 4559`、`MINION_F 32`、`ITEM_F 41`；RESILIENT 放关键词末位（A 方案）以最小化特征列手术 | 不做：Resilient 无法表示；做了：全部旧 checkpoint/面板不可比（本来就不可比） |
| D3 | 时光扭曲范围 | 建议**纳入**（否则 37.2 池不完整）；若不做，版本锁/文档显式登记 252 张缺口 | 不做：timewarp 无法忠实；做：+25–45 人日 |
| D4 | SOTA 处理 | **按 id remap + PPO 续训**（约 2–4 人日 + 1 个 10M 块）；从头重训约 30–60 人日 + 1–2 月 GPU，不推荐 | remap 失败/漂移大时回退重训，两条都先在新 d0 重标定 |
| D5 | 中文源 | 用 258741 XML 的 zhCN **重建** `data/card_zhcn.json`（D3 in data-372） | 不重建：新卡中文全空、327 处旧文本不一致 |
| D6 | 单源 | 37.2 起引擎 `cards.json` **由 `data/p2_372/` 生成**（MANIFEST 记命令+sha256） | 不单源：245/256 类池计数继续分叉 |
| D7 | NAGA | 37.2 池内 Naga 只剩 1 张（BG31_330）；确认硬编码排除是否保留 | 不确认：默认大厅可能抽不到/多抽 Naga |
| D8 | 人员 | 推荐 **6 人**：数据/引擎系统 1、卡脚本 2–3、训练/评测 1、Lead 1 | 4 人 → 30–40 周；8 人 → 16–22 周 |

## 5. 里程碑与工作分解

| 里程碑 | 内容 | 入口 → 出口 | 主要文件 | 人日 | 依赖 / 并行 |
|---|---|---|---:|---|
| **M0** | 数据基座：官方 258741 → `data/bg_372/` → `data/p2_372/` → 引擎 `cards.json`；CardId 扩容；版本 meta | 入口：D1/D2 拍板 + 258741 归档校验 → 出口：`data_info()=37.2.0.258741`、`N_CARDS` 正确、`gen_carddb_372 --check` 幂等、旧表哈希不变、FORK/AGENTS/DECISIONS 登记 | `tools/generate_bg_data.py`、`tools/p2_data/gen_carddb_372.py`、`data/bg_372/*`、`data/p2_372/*`、`rust/crates/hsbg-engine/data/cards.json`、`rust/.../src/{cards,lib}.rs`、`tests/test_p2_data*.py` | 15.5 | 数据线 ∥ CardId 线 |
| **M1** | 16 项系统 + layout v2（Rust + 金标） | 入口：M0 → 出口：每系统 ≥1 条行为测试、8 局 engine smoke、`E.layout()`=3317/124/245 通过 | `src/{types,script,event,state,flow,recruit,combat,engine,obs}.rs`、`content/*` | 24 | 按系统 2–3 流；obs 单写者 |
| **M2** | 67 新随从 + 9 新法术脚本 | 入口：M1 helper 稳定 → 出口：76 张全部注册且 `implemented()`；每卡文本→行为测试；100 局 bot 0 crash | `content/*`（按族/批次）、`tests/content_*` | 42 | 按 tier/race 2–3 流；同一文件单写者 |
| **M2r** | 回归池 41 随从 + 4 法术 | 入口：M1 → 出口：39+3 张无脚本卡全部补齐；池覆盖测试通过 | `content/*` | 19 | 与 M2 并行（不同族） |
| **M2c** | 50 张已实现变化卡整改 | 入口：M0 新数据 + M1 系统 → 出口：Mission 化 2 / 数值 14 / 重做 34 逐条文本→行为测试；旧行为差异登记 | `content/*`、`engine.rs` | 21 | 与 M2 并行 |
| **M3** | 2 真英雄 + 2 技能 + 5 Power 法术 | 入口：M1、M2 ≥50% → 出口：可解析可触发、100 局 0 panic | `content/heroes*`、`hero_powers*` | 5 | 与 M2 后半并行 |
| **M4** | 池子/规则：池计数、概率、种族、饰品节奏、Deity/Aberration、ban、timewarp 资格 | 入口：M0/M1 → 出口：与 37.2 一致、`rules_hash` 记录 | `flow.rs`、`RulesConfig`、`data/comp_*.json`、`cards.json pools` | 4 | 单写 `flow.rs` |
| **M4b** | 时光扭曲新池（70+11）+ 505 口径 | 入口：D3 纳入 + M1/M4 → 出口：81 张全部进池且 implemented；100 局 0 crash | `content/timewarp.rs`、`content/tw_*.rs`、`pools.timewarp` | 35 | 2 流；可后置 |
| **M5** | 观测/版本/checkpoint 迁移：obs_std 3317、KEYWORD_NAMES +RESILIENT、`card_index_map`、SOTA/pool remap、新清单、pytest | 入口：M0 + M1 → 出口：映射表自检、remap 后前向 0 NaN、合法率 100%、旧 state 被拒 | `hsbg/env/obs_std.py`、`hsbg/az/train/{common,version_lock,entity_model,bc_aux,model}.py`、`data/baseline_sota_372.json`、`data/sota_pool_372.json` | 12 | 映射/版本锁可先行；特征列手术等 layout v2 |
| **M6** | 评测重标定 + 训练重启：人类库按 id 重映射、panel signature 加版本/布局键、新 d0（3 seed 留出集 + 7 席人类阶梯 rp3）、TavernBench 口径登记、首块 10M PPO + 判定 | 入口：M0–M5 全部 → 出口：`verify_all` 0 failed、TavernBench 26/26（评分复现）、新 L50 + CI、首块判定 | `scripts/{eval_panel_sharded,eval_ladder,quality_monitor,baseline,train_baseline,verify_all}.py`、`docs/*` | 15 | GPU 串行；与 M4b 可并行收尾 |

**关键路径**：M0（约 3 周，双轨）→ M1（4 周）→ M2（3 流并行约 8–10 周）→ M5（4 周）→ M6（4 周），
合计约 **22–30 周**（6 人配置）；M2r / M2c / M4b / M3 / M4 都是可并行旁路，但会争同一批 `content/*` 文件，
必须按族/文件切写域（AGENTS.md §4）。

**耦合面**：关键词 grep 命中 164 个文件，其中 **120 个含版本/卡表/布局债**（75 个受 layout v2 影响），
57 个只含 124/245/274 布局常量（数据升级本身不改）。逐条 77 行清单：`runs/upgrade_372/env/coupling.tsv`；
卡下标映射工具 `runs/upgrade_372/env/card_index_map.py`（`--self-test` 恒等通过，trial 表实测 3434 位移 / 197 越界）。

## 6. 估时

### 6.1 自下而上

| 工作包 | 中位（人日） | 区间 | 来源 |
|---|---:|---:|---|
| M0 数据基座（官方数据 + p2 + 引擎表） | 10 | 8.5–11 | data-372 |
| M0 CardId 扩容 | 5.5 | 4–7 | env-372 |
| M1–M3 引擎移植（系统 21.25 + 新卡 41.7 + 回归池 18.75 + 变化卡 20.9 + 英雄 4.7 + 回归 6 + 集成 5 + 15% 缓冲） | 136 | 102–222 | engine-372 |
| M4 池/规则配置 | 4 | 3–5 | env-372 + data-372 |
| M5 观测/版本/checkpoint | 12 | 9–16 | env-372 |
| M6 评测重标定 + 首块 | 15 | 10–19 | env-372 |
| Lead/协调 | 5 | 4–6 | env-372 |
| **核心合计（不含时光扭曲）** | **约 190** | **约 160–225** | |
| M4b 时光扭曲（70+11） | 35 | 25–45 | engine-372 |
| **全量合计（含时光扭曲）** | **约 225** | **约 190–270** | |

> 区间按各模块最可能范围联合取，**不是各行上下限相加**——每项同时取最坏/最好会到约 140–290（核心），
> 那是极端情形，不作为计划口径。

### 6.2 日历（粗算，含评审/集成/GPU 等待）

| 配置 | 日历 | 说明 |
|---|---|---|
| 4 人 | 30–40 周 | M2/M2c/M4b 只能 1–2 条流，长杆串行 |
| **6 人（推荐）** | **22–30 周** | 数据/系统 1 + 卡脚本 2–3 + 训练评测 1 + Lead 1 |
| 8–10 人 | 16–22 周 | M2/M2c/M4b 各 2 条流；受 M0/M1 决议约束，不能无限并行 |

### 6.3 假设

1. 官方数据与授权在开工前到位；258741 已归档可用。
2. 37.2 的机制语义以官方卡面 + hsdata tag 为准；卡面歧义处先写测试锁死（engine-372 §9 列了 8 处 unclear）。
3. 卡脚本平均 0.6 人日/卡（S 2 张、M 47 张、L 18 张的加权）。
4. 不含 GPU 排队/外部本地化等待；评测墙钟见 [EVAL_PANELS.md](EVAL_PANELS.md)。
5. 不把「改前就失败」的 21 项 pytest 算作升级引入的失败。

### 6.4 复估门

M0/M1 完成（约第 4 周）后，用**实际速度**（每卡人日、每系统人日、测试返工率）重估 M2/M2c/M4b；
若偏差 >25%，以复估结果为准，并更新本文件与 DECISIONS。

## 7. 验收门禁（按里程碑）

| 里程碑 | 门禁 | 通过标准 |
|---|---|---|
| M0 | `gen_carddb_372 --check`；`E.data_info()`；旧表 sha256 不变；CardId round-trip 单测 | 37.2.0.258741 / 4293+ / 旧文件字节不变 / 197 张越界卡正确 |
| M1 | 每系统行为测试；`verify_all --fast`；`E.layout()` | 0 crash / 0 invalid；3317/124/245；`layout_hash` 记录 |
| M2 / M2r | 每批 `cargo test content::<batch>`；**池覆盖守卫**（新增 `every_pool_card_is_implemented`）；100 局 bot | 76+45 张全部 implemented；0 crash；0 缺失 id |
| M2c | 50 张变化卡的文本→行为测试 | 28 数值 / 4 Mission / 57 重做逐条一致；旧行为差异登记 |
| M3 / M4 | 英雄/技能测试；池计数断言；`rules_hash` | 可触发；池/概率/ban 与 37.2 一致 |
| M4b | 81 张 timewarp 卡进池且 implemented；隔离测试 | 0 crash；与普通池隔离 |
| M5 | `card_index_map --self-test`；特征列手术等价测试；remap 前向；版本锁 | 0 NaN；旧列子空间 1e-6 等价；旧 state 被拒；`baseline.py check` 过 |
| M6 | `verify_all`；`run_tavernbench.py --check`；留出集 ×3 seed；7 席阶梯 rp3；首块 | 0 failed / 0 crash / 0 invalid；26/26；新 L50 + CI；0 illegal、熵 ≤0.80、块末判定按 D-20261124-02 |

## 8. 风险登记（前 6）

| # | 风险 | 证据 | 影响 | 缓解 |
|---|---|---|---|---|
| 1 | `CardId` 4096 容量 → 静默错卡 | `cards.rs:62-105`；trial 197 张越界 | obs/脚本/embedding 全指向错卡，训练出废策略 | M0 先扩容 + round-trip 测试 + `N_CARDS<=capacity` 断言 |
| 2 | layout v2（3317/4559）契约破裂 | `obs.rs:17`；Kw 枚举 +RESILIENT | 旧 checkpoint/面板/人类库全部不可比 | M1 先定 layout v2；M5 特征列手术 + 旧面板隔离；所有跨版本数字标「不可比」 |
| 3 | 39 张回归池卡无脚本 → 静默少卡 | engine-372 核对；`flow.rs:151` 的 `implemented()` 过滤 | 池子少卡、行为不对，测试不报错 | 池覆盖守卫 + 每卡注册 + `implemented()` 断言 |
| 4 | 50 张变化卡「文本已换、脚本未换」 | engine-372 changed 清单；数字硬编码在 Rust | 看起来对、行为不对，比白板更隐蔽 | 每卡文本→行为测试；差异登记；34 张重做卡先写旧行为失败测试 |
| 5 | KwGained 事件递归/确定性 | 新事件触及所有给关键字路径 | 改变 956 个既有测试行为或死循环 | 派发统一入口 + 防递归 + 同 seed 确定性测试 |
| 6 | 训练/评测基线整体失效 | SOTA/池/TavernBench/人类库/面板全绑旧表 | 旧 4.523 / L50 0.536 被误当新 meta；假「通过」 | remap 全部权重；人类库按 id 重映射；panel signature 加版本/布局键；新 d0 重标定 |

## 9. 本轮交付 / 未做 / 下一步

**已做**（不入库，`runs/upgrade_372/`）：

| 产物 | 路径 |
|---|---|
| 37.2.0 官方数据归档 + sidecar | `reversed/hsdata_258741/` |
| 差量快照（旧/新 HSJSON + delta） | `runs/upgrade_372/input/` |
| 数据层清点 + trial p2 表（4293） | `runs/upgrade_372/data/` |
| 逐卡机制映射 + 系统估时 + 回归/测试策略 | `runs/upgrade_372/engine/` |
| 迁移耦合、下标映射工具、里程碑/门禁 | `runs/upgrade_372/env/` |
| 本计划 | `docs/UPGRADE_37_2_0.md` |

**未做**：任何 `data/**`、`rust/**`、`hsbg/**`、`tests/**` 的修改；未跑长测试；未改版本锁（仍是 37.0.2.256589）。

**建议的下一步**（按顺序）：
1. 项目所有者就 D1–D8 拍板（尤其 D1 CardId、D2 layout v2、D3 时光扭曲）。
2. 拍板后开 M0 双轨（数据线 + CardId 线），先出 `data/p2_372` 与可启动的 37.2 引擎表（此时**不接训练**）。
3. M0/M1 完成时按 §6.4 复估，并把 D1–D8 的决定写进 `DECISIONS.md`、基线写进 `AGENTS.md`/`DATA.md`。

## 10. 附录：复现与证据

```bash
# 归档校验
sha256sum reversed/hsdata_258741/CardDefs.Bacon.xml   # 839b37f3…
grep -o 'build="[0-9]*"' reversed/hsdata_258741/CardDefs.Bacon.xml

# 官方数据 dry-run（不写 data/）
HSBRSIM_HSDATA_XML=reversed/hsdata_258741/CardDefs.Bacon.xml \
  python tools/generate_bg_data.py --dry-run

# 下标映射（trial 表）与自检
python runs/upgrade_372/env/card_index_map.py \
  --old rust/crates/hsbg-engine/data/cards.json \
  --new runs/upgrade_372/data/trial_p2_258741/cards_37.json \
  --out runs/upgrade_372/env/card_index_map.trial_258741.json
# stats: old 3983 -> new 4293; moved 3434; shift_max 310; new_ids_at_or_above_4096 197

# 现有证据（只读）
runs/upgrade_372/data/inventory.md
runs/upgrade_372/engine/report.md
runs/upgrade_372/env/report.md
```

关键哈希：旧引擎表 `7a02d10794cf80c56fa77b1dd235d49b892c8d3e31c2cf56887f696e2cf922a6`；
旧 p2 表 `26e40386…`；258741 XML `839b37f3…`；trial p2 表 `6d1b412a…`。
