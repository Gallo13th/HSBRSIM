# AGENTS.md — HSBRSIM 协作指南（AutoTavern-only）

> 目标：在 AutoTavern 的 Rust 引擎 `hsbg_engine` 上训练 AlphaZero 风格智能体：
> **不完全信息 MCTS + 8 座自对弈 + PPO**。
> 唯一数据基线：官方 **37.0.2.256589**（2026-11-16 用户授权，替换历史 37.0.0.255790；
> `rust/crates/hsbg-engine/data/cards.json`，取自上游发布物）。`data/bg_*.json` 与 `data/p2/` 是 37.0.0 生成链的产物，
> 作为模型输入表冻结使用，见 `docs/DATA.md`。
> 唯一搜索/训练栈：`hsbg/az`。不要重新引入其它引擎、其它搜索或其它训练路线。
> **当前训练基线**（2026-11-23）：纯 PPO，单 learner + 2 席网络对手 + 5 席人类盘面注入（cap1.15），`--sims 0`。
> 那 2 席在参数上写作「冻结 checkpoint」，实际由 learner 的当前权重驱动，且从第 2 个 iteration 起每回合只按 EndTurn
> （`DECISIONS.md` D-20261124-01；等于两席空壳，尚未修）。
> SOTA 与配方固化在 `data/baseline_sota.json`；现状见 `docs/CURRENT_STATE.md`；方向与工作顺序见 `docs/ROADMAP.md`。
> **目标与尺子**（2026-11-24 晚，项目所有者，`DECISIONS.md` D-20261124-11）：只关心让强度逼近人类高手。
> 主尺子是 7 席人类参照阶梯（`scripts/eval_ladder.py`，参考表 `data/human_reference_p50.json`，
> 加 `--human-board-resolve-pending 3`）与 `scripts/human_gap.py`（逐回合强度比值、酒馆等级）；留出集面板只作回归核对。
> 不加 `--human-board-resolve-pending 3` 的阶梯偏松（t6、t9 的注入被拒），与修正口径不可比。
> 主尺子是**修正口径**的 7 席阶梯（`--human-board-resolve-pending 3`，参照 `runs/eval_v2/*_rp3/`）：SOTA 的 L50 是 0.54。
> 此前调世界都没有把强度推上去：学习率 3e-5 的块（D-20261124-12）策略动了 0.093 nats、升本翻倍，强度没有变；
> 人类形状的世界（D-20261124-14）更差（L50 0.542 → 0.479，升本塌到每局 0.52 次），不采纳。
> what-if（D-20261124-15）：learner 的战团 ×1.55 就能和人类中位的对手打平，差的是随从本身的质量。
> 把强度变化直接记给每个决策（D-20261124-15）不采纳：行为被改了、方向是坏的（升本被挤掉、法术被挤掉），L50 0.542 → 0.483。
> **Σ(攻+血) 的强度信用四种记法全部停用**（D-20261124-15 到 -18）：`baseline_ratchet_f30_lr30_shape.json`（塑形进回报）、
> `…_direct.json`（直接记分第二版）、`…_turn.json` 与 `…_turnr.json`（回合层的两种）、`…_owned3.json`（直接记分第三版），
> 都不要再拿它们起训——要么把行为改坏（L50 0.542 → 0.483），要么 10M 处强度不动（第三版还把熵从 0.40 推到 0.65）。
> **差距的形状**（D-20261124-19，`scripts/human_curve_profile.py`）：人类 10k+ 玩家 t8 五本、t9–t10 六本，强度集中在几张
> 五、六本的引擎随从上，t8→t14 每回合翻一倍；learner 停在三本，t10–t12 战团上八成是 1–3 本随从，每回合 ×1.4。
> 六本随从的基础属性只有 24——只看一个回合之内 Σ(攻+血) 的信用量不出这件事。
> **人类节奏第一阶段**（D-20261124-20，9M 处按规则停，不采纳）：升本按人类的节奏走规则（`HSBRSIM_FORCE_UPGRADE=1
> HSBRSIM_FORCE_UPGRADE_CURVE=2:2,4:3,6:4,8:5,10:6 HSBRSIM_FORCE_UPGRADE_MAX_TIER=6`），对手表换成 `data/pace_stage1_base.json`
> （起点权重在这条曲线下的强度剖面 × 0.8（t9 及以前）/ 1.15（t10 起），固定、不带棘轮），奖励只有终局名次。
> 世界摆正了（t11 起 99% 六本、一半的局活到 t12），买牌没有变（+4.0% / +2.3% / −0.7%）。
> **人类节奏第一阶段的长块**（D-20261124-21，100M，块末不采纳）：同一份清单跑满 100M（`runs/pace1_100m`）。
> 30M → 60M 是今晚第一次随训练单调变好的读数：late 阶梯上对自己的起点 ΔL50 +0.177 → +0.201（log2），强度比值
> 0.078 → 0.090 → 0.096，活过 t12 28% → 33% → 36%；60M 之后策略散掉，块末 L50 0.314（ΔL50 −0.254）。散掉的是熵：
> 学习率 3e-5 + 熵系数 1e-3 下，Move 段（49 个没有任何后果的动作）是熵奖励的出口，每局 Move 13.7 → 59.6（60M）→ 232（100M），
> 回合的 40 个动作被换位吃光。**长块里熵的漂移是必须盯的量**（最近 10 轮的均值 > 0.80 就停，要在训练期间看，不能等阶梯）。
> **熵系数 1e-4 的长块**（D-20261124-22，100M，不采纳）：同一份清单只把熵系数降到 1e-4（`data/baseline_ratchet_pace1_lr30_e4.json`，
> `runs/pace1e4_100m`）。块末没有垮：late 阶梯 L50 0.375 → 0.436（ΔL50 +0.218 [+0.161, +0.276]），修正口径的主尺子 0.287 → 0.317；
> 最好的点在 30M（late 阶梯 0.462、强度比值 ×1.254）。但换位潮还是来了（60M、块末各一次，每局 Move 19 → 112 → 更多）：
> 降熵系数只把「一路散掉」变成「成波」，块末主判据的第二条差 0.9%。学到的是早期的战斗少掉血（t7–t9 开始时的血量 +4–5），
> 买牌的构成没有变。
> **人类节奏第二阶段**（D-20261124-23，30M，不采纳）：从上面那一块 30M 处的快照续训，换位守卫 + t9 及以前的对手换成
> 人类中位数。守卫挡住了浪费、没挡住漂移：每局换位 2.4 → 17.0（上限 3 之内用满），主尺子上块末比起点差（L50 0.340 → 0.319）。
> **三个长块合起来，策略往换位漂的来源是熵奖励**：Move 段 49 个动作没有任何后果，策略梯度在它上面是零均值噪声，
> 唯一的净推力就是熵奖励（1e-3：一路散掉；1e-4：成波；1e-4 + 守卫：在上限之内慢慢漂）。
> **熵系数 0**（D-20261124-24，跑满 60M，**两条预注册的读法都成立**）：熵系数取 0，其余与人类节奏第一阶段完全相同
> （`data/baseline_ratchet_pace1_lr30_e0.json`，`runs/pace1e0_60m`，从 `step_000461` 起 60M；不开守卫）。尺子是 late 阶梯
> （同 D-20261124-21 / -22）。结果：L50 0.3746 → 0.4430（30M）→ **0.4748**（60M），ΔL50 +0.342 [+0.282, +0.403]，
> 配 D-20261124-22 的 60M +0.085 [+0.020, +0.149]；主尺子 0.287 → 0.342（SOTA 0.536）；每局换位 18.17、熵 0.508——
> 拿掉熵奖励之后不再失控，但换位还是从 3 涨到 18（熵奖励决定的是量级，不是有无）。这 +0.34 是 critic 更新 trunk 时带着策略
> 动出来的（下一条），不是策略自己的梯度。
> **评这一臂的权重必须带 `--manifest data/baseline_ratchet_pace1_lr30_e0.json`**（`eval_ladder.py` 透传给分片评测；
> 分片评测会清掉继承的 `HSBRSIM_*` 再套清单白名单，只在 shell 里 export 没用），否则评的是另一个策略。
> **事实（D-20261124-25，只量）**：trunk（1450 万参数）的梯度里策略项只占 2e-5，由策略主导的 trunk 参数 0.0%——
> **策略从来没有训练过 trunk**，只能动 30 万个参数的线性头；100M decisions 之后策略头只动了 1–2%、trunk 0.3%；
> 现在每一步里策略自己的部分约 1%（其余是 critic 更新 trunk 时 logits 跟着动）。信号是有的：起点的策略梯度在 trunk 上
> 65–77% 能被另一半复现（换三个分法都是；D-22 的 12M 处 0.90；6M / 18M / 30M 处 ≈ 0——一阵一阵的；头上一直是弱信号）；
> **不许换位时 768 局分成两半没有一致的方向（−0.66 / −0.53 / +0.54），3,072 局分成两半有（+0.80 / +0.63 / +0.75）**；
> 两半互补，纯噪声的读数是负的（约 −0.5），不是 0。critic 给「t7–9 买四本随从」记了 +0.03（四本法术 ≈ 0）。同样一个学习率，只动 trunk 的一步在功能上是
> 只动头的 200–400 倍。
> **现行试跑**（D-20261124-26，2026-11-28 05:17 起；冒烟通过——真实的 5 步的步后 KL 2.29e-2 / 8.5e-3 / 3.8e-3 / 2.6e-3 / 4.2e-3）：
> `--value-trunk-grad 1.5e-5`（价值项流回 trunk 的梯度
> 乘 1.5e-5，策略占 trunk 梯度的 74%；默认 1 = 逐位不变；不是参数，续训要重新给）+ 学习率 1e-5 + **不许换位**
> （`--move-guard 1 --move-cap 0`：D-20261124-24 在 30M 处熵系数 0 之下每局换位还是 3.12 → 17.6，同一个快照不许换位名次 6.166 对 6.220），
> + `--accum-iters 4`（4 个 iteration 的整批梯度平均之后才走一步 Adam，60M 约 135 步；默认 1 = 逐位不变；学习率按真实的步数
> 退火，`--max-updates 135`），其余与 D-20261124-24 相同（`data/baseline_ratchet_pace1_vtg.json`，`runs/pace1vtg_60m`，
> 10M / 30M / 60M 读数）。
> 评这一臂的权重带 `--manifest data/baseline_ratchet_pace1_vtg.json` 并透传 `--move-guard 1 --move-cap 0`；参照必须是带守卫的阶梯
> （`*_mg0/`：起点 L50 0.3755、D-24 的 30M 0.4495、D-22 的 30M 0.4562）。被推迟的 iteration 没有步后 KL，读 KL 只看真的走了步的。
> 读数：10M L50 0.4763（ΔL50 +0.343）、30M **0.5031 [0.4864, 0.5153]**（ΔL50 +0.422 [+0.365, +0.470]；配 D-24 的 30M
> +0.163 [+0.099, +0.217]）——10M → 30M 还在涨，是第一条越跑越长的线。
> **续跑 = 现行试跑（D-20261128-01，2026-11-28 13:40 起；D-26 的块 13:39 跑满 60M）**：同一份配方从 `runs/pace1vtg_60m` 的 60M 权重 + trainer 状态再跑 120M
> （这条线共 180M），只把学习率退火所用的步数从 135 拉长到 435（`--resume-schedule-updates 435`：读入 trainer.pt 之后生效，
> 默认 0 = 沿用存下来的调度；**必须带 TS 起**）。清单 `data/baseline_ratchet_pace1_vtg_cont.json`，块 `runs/pace1vtg_cont_120m`，
> +20M / +60M / +120M 读数（约 16:30 / 22:00 / 次日 06:30 到点）；评它的权重带那份清单并同样透传守卫。
> 看门狗同 D-26，另加「最近 10 轮的熵均值 < 0.10 → 停」；+60M 量不出进步（对自己的起点 ΔL50 的区间含 0）→ 停在 +60M。
> **评测链不与别的链同时往一个目录里写**（2026-11-28 13:42 错过一次：两条链同时评同一个起点，后者被杀掉才算干净）。
> 带换位守卫的那一份（`…_pace1e4_s2mg.json`，已停用）评测时还要透传 `--move-guard 1 --move-cap 3 --move-repeat-limit 2`
> （守卫是命令行参数，不在清单的环境变量白名单里）。
> **换位守卫从 2026-11-27（`9218cbd`）起才在主训练路径里生效**：之前 lockstep / 进程池采集不向守卫报执行的动作，只计数不拦截。
> **长块里熵的漂移是必须盯的量**（最近 10 轮的均值 > 0.80 就停，要在训练期间看，不能等阶梯）。
> **评测编排的脚本：每个函数只定义一份；输出被 `$(…)` 捕获的函数不能往 stdout 打说明；累计决策数要按快照序号过滤**
> （2026-11-27 这三处各错过一次）。第四处：`pkill -f` 的模式会匹配到自己的命令行（同一条命令里再写到那个脚本名，
> 就把自己杀掉了）——模式用 bracket 技巧，同一条命令里不再出现原名。
> 这些臂都给策略加了规则、换了对手表，是否作为默认由项目所有者定；默认都关。

## 1. 目录

```text
rust/                    # 唯一主引擎：hsbg_engine（AutoTavern TavernGym fork，MIT）
data/                    # 模型输入表（37.0.0 生成链）、人类盘面库、阵容规格、基线清单
data/p2/                 # AutoTavern schema cards_37.json / MANIFEST（模型卡牌文本表，冻结）
hsbg/env/                # action_space_std（245+29）/ obs_std（3227+124）
hsbg/az/                 # 唯一搜索/自对弈/训练栈（search/belief/puct/env_api + train/）
hsbg/live/               # Windows 实时代打（脚本式，不加载模型）
hsbg/eval/metrics.py     # 纯函数指标
benchmarks/tavernbench/  # vendored TavernBench（只做评分复现）
tests/                   # AZ / 标准 profile / 数据 / Rust 适配 / 基线
scripts/                 # train_baseline / baseline / eval_panel_sharded / eval_ladder / eval_sota_panel（旧口径）/ quality_monitor / verify_all / az_* / train_az_ppo
tools/                   # 数据工具（generate_bg_data / rea_fetch_hsdata / p2_data / comp 规格）
docs/                    # 当前文档；历史报告在 docs/_history/
checkpoints/             # 不入库：基线权重与未入库输入的本机备份
```

## 2. 核心契约

- **引擎是机制/数值唯一权威**：Rust `hsbg_engine` + `rust/crates/hsbg-engine/data/cards.json`。
  改机制/数据必须登记 `rust/FORK.md`，并跑 `cargo test --release -p hsbg-engine`。
- **动作**：0..244 与 AutoTavern 逐位一致；245..273 是扩展段（Unfreeze / 备用技能槽 /
  备用选择槽 / FreezeSlot），总宽 274。前 245 永远冻结；**扩展 29 维目前仅 Python 侧声明，
  引擎未实现**（`legal_mask` 固定 245 位，`apply_index ≥ 245` 直接拒绝）。
- **观测**：3227 floats + 124 cards；`layout()` 32 项与 AutoTavern 一致；卡牌下标
  跨数据版本不可复用。2026-11-24 起引擎另有 `Game.observe_privileged(seat)`（4440 floats + 231 cards，
  全量信息），**只允许进 critic，不进 actor**（D-20261123-07）。
- **确定性**：同 seed + 同动作序列逐位一致；`state_json` 精确 save/restore。
- **搜索**：只允许 `hsbg/az` 的不完全信息 MCTS（PIMC/ISMCTS + PUCT）与自对弈。
  现状：搜索未进入训练主线；`Game.copy()` 连同 RNG 状态一起复制，搜索会偏向「已实现的未来」。
  2026-11-24 起有 `Game.reseed(seed)`，推理期搜索（`train/infer_search.py`）已用它给副本重播种；
  `hsbg/az/search.py`、`belief.py` 与 Rust `search.rs` 还没有。全部改完并在 `DECISIONS.md` 登记之前，
  搜索不能用作教师。
- **训练**：长期路线是 MCTS 自对弈 → 策略/价值监督 → PPO（masked、clip、GAE）。新增方法先写测试。
- **基线**：训练只从 `scripts/train_baseline.sh` 起，配方取自 `data/baseline_sota.json`；
  SOTA 判定只用 `scripts/eval_panel_sharded.py`（协议 v2：留出集、每局重播种、与现任同 seed 配对，
  规则预注册在 `DECISIONS.md` D-20261124-02，操作见 `docs/EVAL_PANELS.md`）。对手参数由脚本预设；
  `--compare` 的判定写「不可比」或「非判定口径」时，数字不能当判定用（D-20261124-06）。
  `scripts/eval_sota_panel.sh` 是旧口径（320 局），只用于核对基线清单。改配方要另存清单，不得原地改基线命令。
  试跑的块不刷新 `data/baseline_sota.json`；它们的主尺子是 7 席人类参照阶梯
  （`--reference-table data/human_reference_p50.json --reference-factor 1.0 --human-board-seats 7`，
  参照 `runs/eval_v2/d0_human7/`，`docs/EVAL_PANELS.md` §4）。
- **语言**：代码注释/文档中文；标识符英文；UTF-8。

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
python scripts/eval_ladder.py --checkpoint runs/<块名>/model.pt \
  --out-dir runs/eval_v2/<块名>_ladder --compare runs/eval_v2/d0_ladder/ladder.json   # 固定阶梯，绝对进度

# 37.0.0 生成链自检（模型输入表的来源；引擎数据不在此列）
python tools/p2_data/gen_carddb_37.py --check   # 需 HSBRSIM_AT_ROOT 或 ../AutoTavern
```

## 4. 写范围（并行 agent）

| 角色 | 写范围 |
|---|---|
| Lead | `README.md`、`AGENTS.md`、`docs/`、`pyproject.toml`、`scripts/verify_all.py`、最终提交 |
| engine | `rust/**`（机制/数据）、`rust/FORK.md`、`tests/test_rust_engine.py` |
| az-search | `hsbg/az/{search,belief,puct,env_api,policy,toy_env}.py`、`tests/test_az_search.py` |
| az-train | `hsbg/az/train/**`、`scripts/az_*.py`、`scripts/train_az_ppo.py`、`scripts/{baseline.py,train_baseline.sh,eval_sota_panel.sh}`、`data/{baseline_sota,sota_pool}.json`、`tests/test_az_*.py`、`tests/test_baseline_launcher.py` |
| env-profile | `hsbg/env/action_space_std.py`、`hsbg/env/obs_std.py`、对应测试 |
| data | `data/**`、`data/p2/**`、`tools/p2_data/**` |

规则：一个文件同一时间只允许一个 writer；写前 30 秒内重读；冲突时先告知 Lead。
禁止 `git reset --hard` / `git checkout -- .` / `git clean` / 全仓格式化。
任务板：`team_task_*` claim/complete，带 revision 与证据。

## 5. 验收

- `python scripts/verify_all.py` 全绿（0 failed / 0 crash / 0 invalid）。
- 改算法：固定 seed 对比 random / engine bot / 历史 checkpoint，报告 mean rank / top4 / win / legal rate。
- 改数据：`gen_carddb_37.py --check` 幂等、Rust 测试全绿、`data_info()` 版本正确。
- 改基线或配方：`python scripts/baseline.py check` 通过；新旧配方各跑一块，用 `eval_panel_sharded.py` 的留出集配对面板
  按预注册规则比较（`DECISIONS.md` D-20261124-02）；在 `DECISIONS.md` 登记。
- 纯文档：只做链接/路径自检，不跑长测试。
- 不把历史文档/旧 checkpoint/旧引擎当作现状；旧实现已删除。
- 现有已知失败（早于 2026-11-23 的清理）列在 `docs/CURRENT_STATE.md` §7；交付时逐项对照，不得把改前就失败的项算作通过，也不得引入新的失败。
