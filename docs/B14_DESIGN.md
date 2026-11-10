# B14：31 套攻略规格 → 条件式训练偏置（comp_plan_bias）

> 状态：**实现完成、单测/真实引擎探针/训练 smoke 全绿；A/B pilot 待跑**（2026-11-10 17:00）。
> 起点 = B13 终态权重（`runs/az_stage300m_b13/model.pt` + `trainer.pt`）。

## 0. 一句话

B13 证明了「规则层」能造出复利盘面（放大器卡位 7.14%，接近人类 7.02%），但
「协同层」没有涌现（长强局胜率 9.7%）。B14 把 `comp_exec.json` 的 31 套人工规格
编译成采集期的**条件式偏置**：已承诺阵容 → 活动 loop 买卡加权、放大器 → 同机制协同、
受益者补位、keep 不卖；默认关闭、闸门齐全，先跑 10M×2 臂 A/B 再决定是否进 300M 主线。

## 1. 先复盘 B13：三个"以为做了其实没做"的点

| # | 事实 | 证据 | 影响 |
|---|---|---|---|
| 1 | **路线 1（配套强制）实际没开** | `runs/az_stage300m_b13/BLOCK_INFO.txt` 最终命令里 `--comp-buy-partner 0`；`run_stage300m_b13.sh` 从未 export `COMP_BUY_PARTNER`，而 `train_block_clean.sh` 默认 0 | 设计文档里的"六道闸门/配套强制"在 300M 里一次都没跑；"0 次触发"不是规则太窄，是根本没启用 |
| 2 | **沙盒执行器动作编码错** | `comp_run2.py` v2 / `comp_lab.py` / `comp_run.py` 用 `A_PLAY + hand`；引擎是 `A_PLAY + hand*8 + pos`（`rust/.../actions.rs`） | 旧沙盒一直在打 `hand[0]` 的其它位置；"31 套只有 4 套 OK/强度恒定"是执行器 bug，不是套路不可行 |
| 3 | **STOP 换算/续训预算错** | B13 日志 `[loop] decisions 2275875 >= 2230794`；`BLOCK_INFO.txt` 里 `--stop-at-decisions 2230794`、`--ramp-start-decisions 297769206` | 300M 块多跑 3.2M 后手动停；续训预算需要在起训后核对 `/proc/<pid>/cmdline` |

另外：`scripts/hsbg/` 是 Nov-8 的**过时快照**，以脚本方式运行时 `sys.path[0]=scripts`
会把它当成 `hsbg` 包抢在仓库根之前（旧快照缺 `az.train`/`banned_trinkets`），
导致 `python scripts/xxx.py` 与 `import` 模式行为不一致。comp_run2 v3 内已强制
把 ROOT/rust/python 提到最前；该快照建议删除（见 §7）。

## 2. 新的数据链

```
docs/HSBG.md（31 套攻略原文）
  └─ data/comp_plans.json（人工拆解：econ/start/pay/amp/syn/flex/pivot）
  └─ data/comp_exec.json（子智能体形式化：beneficiary(+why)/loops(keep,buy,phase,
        play_then_sell)/position/start_window/checklist/evidence/unavailable）
       ├─ scripts/check_comp_exec.py         # 31/31 通过（卡名/in_pool/受益者命中）
       ├─ scripts/comp_run2.py               # 沙盒验证：31/31 机制链路 OK（见 §4）
       └─ tools/gen_comp_bias.py             # → data/comp_bias.json（训练期索引）
              └─ hsbg/az/train/comp_plan_bias.py
                     ├─ soft：加性 logit（默认）
                     └─ must：mask 改写（对照臂）
```

`data/comp_bias.json`（62,848 B，确定性生成、`--check` 幂等）：
31 comps / 61 loops / 138 卡（minion 126 + tavern_spell 12），全部卡编码 `cid+1`，
只收 `in_pool=True`；含 `amp_mech`（提图斯→亡语 / 达卡莱→回合结束 / 布莱恩→战吼）、
每卡 roles（keep/buy/econ/amp）与 comps，以及每套的 beneficiary/phase/keep/econ/
amplifiers/start_window。生成：`python tools/gen_comp_bias.py --write`。

## 3. CompPlanBias 的规则（默认关闭）

| 分项 | 触发条件 | 权重（乘 `comp_plan_w`） |
|---|---|---:|
| 放大器 ↔ 同机制协同 | 场上已有真放大器（3 张之一）；商店卡带对应机制（亡语/战吼/回合结束） | `w_syn=0.6` |
| 已承诺 → 活动 loop 买卡 | own 有该套 **非 econ keep** 卡；tier 在该 loop.phase 窗口内；own<max_copies | `w_loop=1.0` |
| 受益者补位 | 受益者（race/mechanic/card）场上数量 < min_count；商店同种族/机制卡 | `w_ben=0.5` |
| 循环件打出 | 手牌是活动 loop 的 `play_then_sell` 卡；其 Play 动作 | `w_cycle=0.8` |
| 开局放大器 | 血量>15、回合≤12、场上放大器<2 | `w_amp=0.5` |
| keep 保护 | must 模式：已承诺阵容的 keep（除 econ）与 amplifiers 禁止卖出 | 硬约束 |

闸门（任一不满足即交回模型）：血量 > `health_floor`(12)、回合 ≤ `late_turn`(17)、
tier ≥ `tier_min`(3)（仅 loop/cycle）、同卡 < `max_copies`(2)、已承诺阵容 < 2 条、
每回合最多 `max_per_turn`(4) 个偏置决策。

设计约束：
- **承诺必须由非经济核心触发**。罗杰斯/私掠者/逃兵同时出现在 10+ 套里，只买它们
  只说明"在滚经济"；因此 `_committed` 排除 `econ`，由自动起床号/疑之影/邪能野猪人
  等真正的核心触发（这也让 01/11 这类"纯手速"套路能被识别）。
- **soft 只加不减**：不屏蔽任何合法动作，PPO 仍可偏离；`must` 才改写 mask。
- **关闭恒等**：`comp_plan_w=0` 时不构造对象、不碰 logits/mask、不新增 meta 键。

## 4. 证据（可复核）

### 4.1 沙盒执行器 v3：31/31 机制链路 OK

命令：`PYTHONPATH=rust/python:. python scripts/comp_run2.py --all --turns 12`
产物：`runs/comp_sim_report.md`、`runs/comp_sim.json`。

- OK 31 / WEAK 0 / IMPL_ERR 0 / POOL_MISSING 0；成长倍数 min/median/max =
  3.2× / 38.0× / 489.9×；每回合上限实测买≤12、循环≤8、动作≤145（未跑飞）。
- **不是"沙盒都能过"就完事**：报告逐套记机制证据。例：
  - 01 磁力吸附 134 次，终局 自动起床号 13251/11376；
  - 02 施法 506 次，邪能野猪人 2112/2110（每 3 法术吞噬酒馆）；
  - 04 酒馆元素被养 +248 攻，活化艾泽里特 820/861；
  - 16 买酒馆法术 89 次、战吼 80 次（真菌学家造 1/1 学徒）；
  - 30 战吼 178 次，卡雷苟斯 906/965、巢母 1195/1293（铜须翻倍=每次战吼全龙+4/+4）。
- 报告也写明：沙盒 12 买/回合 + 免费注入会把绝对值放大（17/28 的 271×/490× 是引擎
  滚雪球），**不能**当真实对局强度；它证明的是"购买/施法/磁力/酒馆/战吼链路打通"。
- 单测 `tests/test_comp_sandbox.py` 15 项：动作编码（hand=2,pos=3→65）、回合记录、
  上限不跑飞、三态判定、POOL_MISSING、规格编译。

### 4.2 comp_plan 接线：2 分钟训练 smoke 真的在触发

配置：B13 权重精确续训，`COMP_PLAN_W=2.0 soft`，48 局/iter × 8 进程，2 分钟。
（`/tmp/b14_smoke2`，history.jsonl 的 `collect.comp_plan_*`）

| 指标 | 值 |
|---|---:|
| comp_plan_calls（已承诺决策） | 2,949 |
| loop 买卡加权 | 113 |
| 放大器机制协同加权 | 19 |
| 受益者补位加权 | 126 |
| 开局放大器加权 | 17 |
| 闸门放行（release） | 634 |
| 触发最多的阵容 | 25(616) / 07(463) / 23(226) / 14(159) / 04(135) / 08(131) |

对比 B13 的"6 局 1420 决策 0 次"：新的分项在真实采集里**有稳定触发**。
真实引擎合成观测探针（`CompPlanBias` 直接跑）：04 盘面 + 商店 `酒馆旋风/商贩元素`
在 turn 5–8 命中 loop 加权；turn 1–4 只命中受益者补位；两者均按预期。

### 4.3 门禁

- `pytest tests/test_comp_plan_bias.py tests/test_comp_bias_gen.py tests/test_comp_buy.py
  tests/test_comp_sandbox.py` → **59 passed**（hiermolgen / opt-conda 两套解释器）。
- `pytest tests/test_az_ppo.py tests/test_az_train.py tests/test_resume_contract.py`
  → **42 passed**（hiermolgen，torch 可用）。
- 训练 smoke：rc=0，`illegal=0 / truncated=0`，eval_panel 96 局正常落盘。

## 5. A/B pilot（下一步）

唯一变量 = `COMP_PLAN_W`（0 vs 2.0），其余逐字相同，从 B13 终态精确续训：

```bash
# 对照臂（route 2 已修，但 comp_plan 关）
COMP_PLAN_W=0 OUT=runs/az_stage300m_b14_ctl SEED=28614 \
  MINUTES=75 STOP=10000000 TAG=az_stage300m_b14_ctl \
  bash scripts/run_stage300m_b14.sh
# 处理臂
COMP_PLAN_W=2.0 OUT=runs/az_stage300m_b14_trt SEED=28614 \
  MINUTES=75 STOP=10000000 TAG=az_stage300m_b14_trt \
  bash scripts/run_stage300m_b14.sh
```

判据（预注册）：
1. **机制门**：处理臂 `comp_plan_loop/syn/ben > 0`、`illegal=0`、entropy 不塌
   （>0.30）、KL 未持续 >0.02；ceiling 头第 2/3 行权重非零（B13 的 plumbing 修复生效）。
2. **描述门**：512 局 frozen panel，对比两臂 rank / win / 长强局 win / 放大器与
   T5+ 卡位；`|Δrank|<0.3` 记噪声，不宣布胜负。
3. **止损**：entropy<0.30、value_loss>1.75 连续 10 iter，或 10M 后 rank 比对照差
   >0.6 且机制指标无改善 → 关掉偏置、回 B13 配方。
4. 通过后再决定 300M 主线（`bash scripts/run_stage300m_b14.sh`）。

## 6. 风险

- **规则过拟合**：偏置只改变采集分布，PPO 仍可偏离；但长期训练可能学到"规则下的
  行为"，关掉后回退。A/B 必须同时看"开/关"两臂，不能只看开。
- **soft 权重尺度**：`w=2.0` 约等于把目标动作概率抬 `e^2≈7.4×`（相对 logits）。
  太大会压掉探索；pilot 先 2.0，必要时扫 1.0/3.0。
- **受益者补位**可能奖励"低质量同种族卡"；已有血量/回合/张数闸门 + 每回合上限，
  且权重只有 loop 的一半。
- **沙盒绝对值不可信**：见 §4.1；它只用于机制验证与规格回归，不能当强度指标。

## 7. 待办 / 清理

1. 跑 §5 的 10M×2 A/B；把 `collect.comp_plan_*` 进 history（已接 process_pool 聚合）。
2. `scripts/hsbg/` 过时快照建议单独提交删除（会 shadow `import hsbg`）；本提交先
   在 comp_run2 内做了路径防御。
3. `run_stage300m_*.sh` 的 STOP 续训换算：起训后必须核对
   `runs/<OUT>/BLOCK_INFO.txt` 的 `--stop-at-decisions`；B14 脚本已显式校验 STOP 为整数。
4. `comp_exec.json` 规格层的小问题（keep 并集 >7 的 02/04/14/28、11/16 受益者不足、
   9 套含 unavailable 7 本卡）已在 `runs/comp_sim_report.md` "规格问题" 列出；
   是否加 `payoff` 字段/替代卡由下一轮决定。
5. 收尾守卫：每次起训重建（B13 的 guard 在重启中丢过）。

## 8. 文件清单

| 文件 | 作用 |
|---|---|
| `data/comp_bias.json` | 31 套 → 训练期卡编码/机制/循环/受益者索引（cid+1） |
| `tools/gen_comp_bias.py` | 上述生成器（`--write/--check`，确定性） |
| `hsbg/az/train/comp_plan_bias.py` | 条件式偏置（soft/must、闸门、keep 保护、统计） |
| `hsbg/az/train/ppo.py` | `CollectConfig.comp_plan_*` + `_observe`/`decide`/`decide_batch` 接线 |
| `hsbg/az/train/{parallel_collect,process_pool}.py` | worker → 父进程的 `comp_plan_*` 统计汇总 |
| `scripts/train_entity_sync.py` | 15 个 `--comp-plan-*` CLI flags |
| `scripts/train_block_clean.sh` / `run_stage300m.sh` / `run_stage300m_b14.sh` | 环境变量透传与 B14 起训脚本 |
| `scripts/comp_run2.py` | 沙盒执行器 v3（规格驱动、真实购买/施法、三态判定） |
| `tests/test_comp_plan_bias.py` / `test_comp_sandbox.py` / `test_comp_bias_gen.py` | 单测 |

## 9. A/B pilot（10M×2）与 route2 复盘（2026-11-10）

### 9.1 机制层

两臂均 207 iter / ~10.0M decisions，`illegal=0 / truncated=0`。
treatment 的 `collect.comp_plan_*` 每千决策：calls 487.9 / loop 15.8 / ben 21.2 /
syn 1.0 / amp 2.8 / cycle 0.6 / release 127.8；
触发最多的阵容：25(1.08M) / 07(381k) / 04(268k) / 17(228k) / 23(185k)。
entropy 0.372（control 0.376）、KL 0.0016（control 0.0011）——机制门通过。

### 9.2 96 局 human 面板初读（2×2：权重 × 推理期偏置）

96 局自动面板（train_block_clean 收尾，env 与训练同源）给出 2×2 的一角；
为区分「训练学到的权重」与「推理期偏置本身」，补跑了 treatment 权重关偏置、
control 权重开偏置两个 96 局点（cuda:6，同 env/seed 520000）：

| 权重 | 推理期 comp_plan | rank | top4 | strength | tier≥5@t15 | survive12 |
|---|---|---:|---:|---:|---:|---:|
| control (W=0) | 关 | **5.656** | **23.96%** | **519** | **78.3%** | **29.2%** |
| control (W=0) | 开 (W=2.0) | 5.719 | 25.0% | 505.5 | — | 31.2% |
| treatment (W=2.0) | 关 | 5.844 | 18.75% | 482.5 | — | 28.1% |
| treatment (W=2.0) | 开 (W=2.0) | 6.042 | 18.75% | 416.5 | 60.3% | 17.7% |

96 局 SE≈0.15，四点差异都在噪声内；treatment 的 96 局负向在 512 局被推翻（见 9.3）。

### 9.3 512 局冻结面板（修正协议）

**协议修正（重要）**：第一次 512 跑在 orchestrator shell 里启动，没有继承
`HSBRSIM_FORCE_UPGRADE=1 / BAN_TRINKETS / COMP_BUY` 等训练 env，结果 tier≥5@t15=0
（无效，改名 `b14_ctl_512_noenv.json` 留档）。重跑时显式带 env；treatment 另带
`HSBRSIM_COMP_PLAN_W=2.0`（其训练/推理同分布），并给 treatment 权重补一个关偏置臂。

| 512 局 / seed 520000 | rank | top4 | strength | tier≥5@t15 | survive12 |
|---|---:|---:|---:|---:|---:|
| control 权重，偏置关 | **5.838** | **20.31%** | **454** | **68.7%** | **25.2%** |
| treatment 权重，偏置开 | 5.877 | 19.34% | 442 | 62.8% | 24.6% |
| treatment 权重，偏置关 | 5.889 | 18.95% | 441 | 65.4% | 22.3% |

**判定**：512 局上 T−C 的 rank 差只有 **+0.039 / +0.051**（远小于 0.3 噪声线），
top4/strength/tier5 也都在噪声内。**结论：W=2.0 在 10M 预算下没有收益，也没有
可判定的伤害；96 局的"变差"是噪声。** 机制层是真实的（见 9.1），只是 10M 太短，
或 w=2.0 的偏置强度/受益者补位分项需要再调。

### 9.4 盘面一致性（comp_match，256 局带 dump）

`quality_monitor --dump-boards 1` 的 256 局（非 top2，因为 rank≈5.8 时前二样本只有
1–2 个）；分数公式 = keep 命中 + 0.5×受益者(封顶 min) + 0.25×loop命中 + 0.5×真放大器：

| 指标 | control 偏置关 | treatment 偏置开 | treatment 偏置关 |
|---|---:|---:|---:|
| 平均最高分 | 1.44 | 1.40 | 1.39 |
| keep≥3 盘面占比 | 0.8% | 0.0% | 0.0% |
| 受益者达标占比 | 15.2% | 14.8% | 17.2% |
| 真放大器在场占比 | 3.1% | 5.1% | 4.3% |
| 最像阵容 top3 | 机械手速 42 / 永恒骑士 37 / 希望信使 25 | 机械手速 48 / 永恒骑士 35 / 希望信使 26 | 永恒骑士 41 / 机械手速 39 / 希望信使 32 |

T−C 的 Δ：平均分 **−0.04**、keep≥3 −0.8pp、受益达标 −0.4pp、放大器在场 +2.0pp
（256 局，均在噪声内）。**10M 的最终盘面没有出现可测的"更成体系"信号**，
与 512 局名次持平一致；偏置只改变了采集分布，不足以在 10M 内改变终局形态。

### 9.5 下一步

1. **B14 300M 主线**：用修好 route2 的代码 + `COMP_PLAN_W=2.0` 跑满 300M（10M 太短，
   不足以让协同层体现在名次上）；起训前用 1–2M smoke 确认 ceiling 行 1/2/3 非零。
2. **Ablation（可选，各 10M）**：`W=1.0`、`COMP_PLAN_BEN_W=0`（受益者补位触发最多，
   最可能买低质量同种族卡）、`must` 模式各一臂，挑一个进 300M。
3. **推理期偏置**：512 显示 T-on 与 T-off 几乎相同；部署默认建议 `COMP_PLAN_W=0`
   （训练时用偏置塑形、评测/部署关掉），避免把规则带进最终策略。

### 9.6 route2 复盘（B13/B14 两轮都未生效，已修）

- 证据：B13 终态与 B14 两臂终态 `ceiling_head.weight` 行范数都是 `[~1.29, 0, 0, 0]`
  —— 第 1/2/3 行**从未**受训。
- 根因：`pack_records_arrays` 只打包 `final_strength`；`collect_ppo_lockstep` 局末
  只挂 `final_strength/final_tier` 且无 `s_at_t15`。B13 的 `f82cb02` 漏了这两处。
- 修复：`5c12d90` + `tests/test_ceiling_targets_plumbing.py`；1.2M smoke 后行范数
  `[1.2898, 0.0035, 0.0035, 0]`（row1/2 已开始学；row3 需要更多局到 t15）。
- 本 A/B 两臂都在 route2 未生效的同一配方下训练，所以 comp_plan 单变量对比仍成立；
  route2 的真实效果要下一块（修复后）单独验证。

## 10. B14 正式训练与监控设计（2026-11-10 19:45 起）

**训练配置**：起点 B13 `model.pt + trainer.pt`，`runs/az_stage300m_b14`，seed 28614，
`COMP_PLAN_W=2.0 soft`、`COMP_BUY_BIAS=1 partner=0`、强制升本 ≤5、ceiling 4 维
（route2 已修）、300M decisions。GPU 分配（19:59 第二次起训，避开邻居占用的 0/1/2/3）：
**actors 4,5,6 / learner cuda:7 / eval cuda:3**；实测 collect≈6.3s、ppo≈5.7s、~7.5k dec/s，
ETA≈12h（第一次用 learner cuda:1 时 ppo≈13s，已被替换）。

**三路监控**：
1. `scripts/stage_monitor.py`（常驻）：按本 run 累计 decisions 每 10M 打一个 canonical 点
   （human 96 局 seed 520000 + bot 96 局 seed 620000），每 60s 采系统指标，每 5min 重绘
   `curves.png` / `dashboard.md`，异常写 `alerts.log`。
2. `scripts/b14_points_watch.sh`（常驻）：每个新 10M 点自动跑
   `point_report.py`（48 局前二阵容 + 96 局强度曲线），产物
   `runs/point_reports/az_stage300m_b14/<tag>/lineups.json|png`、`training.png`、
   `strength.png`、`summary.json`。
3. `scripts/b14_status_report.py`（每 30 分钟）：只读汇总
   训练曲线（loss/entropy/KL/clip/ceiling_aux/dec/s/ETA + ceiling 4 维行范数）、
   comp_plan 每千决策触发、测试曲线（human + bot 点表 + Δrank）、
   最新前二阵容（卡名/攻血/金色/★放大器/最像阵容）、资源与 alerts。

**30 分钟定时汇报**：`schedule-6b067919-2c53-49c7-846d-2a3052de9449`，每 30 分钟向本
会话投递只读报告；异常阈值：trainer 消失 / >25min 无新 10M 点 / illegal>0 /
entropy<0.30 / approx_kl 连续>0.02 / dec/s 明显下降 / GPU OOM。

**本地可读（重要）**：`runs/` 在 DSH 同步时属于 ignored 目录，`remote_sync` 不会拉；
每次汇报前先跑 `RUN=runs/az_stage300m_b14 bash scripts/b14_publish_latest.sh`，把
`curves.png / dashboard.md / points.jsonl / status_latest.md / <点>_lineups.png|json /
<点>_summary.json / MANIFEST.txt` 汇总到 `runs/az_stage300m_b14/latest/`，再用
`remote_download` 逐个拉到本地同路径；汇报里的链接必须是这些**本地相对路径**。

**为什么同时看 human 与 bot**：human 面板是主终点（rank/strength/tier5/survive12），
bot 面板（8 席全 bot）对策略细节更敏感、饱和更慢；两者分开报告，不混算。

**为什么每 10M 看前二阵容**：B14 的目标是"协同层"，终局阵容是比 rank 更直接的形态证据；
`comp_match` 再给每个盘面一个"最像 31 套中的哪套"的分数，但分数只作描述、不单独下结论。
