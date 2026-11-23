# 开发进度快照（2026-11-10 16:10）

> 本文件是交接用的**事实记录**：做了什么、验证到什么程度、哪里坏了、下一步该干什么。
> 不含推测；所有数字均可在文中给出的命令/文件里复核。

## 1. 训练（B13）已完结

| 项 | 值 |
|---|---|
| run | `runs/az_stage300m_b13` |
| 最终累计 | **303.21M**（预设 300M；`--stop-at-decisions` 传参有 bug，多跑 3.2M 后手动停） |
| 终评 | 768 局 bot 面板 + human 96：`runs/eval_panel/b13_300M_bot768.json`、`b13_300M_human96.json` |
| 体面收尾 | `/tmp/watchdog_b13.pause` 已写；trainer/watchdog 均已停 |
| 巡检定时任务 | **已暂停**（`schedule-66e4386a…`，训练停止期间不再空转） |

B13 终评数字（768 局，强制升本 + ban 加重护手）：

| 指标 | B13 | B12 | B11(384g) | B08 |
|---|---:|---:|---:|---:|
| rank | 1.594 | 1.589 | 1.617 | **1.484** |
| top4 | 99.9% | 99.5% | 99.2% | — |
| win | 50.9% | 52.3% | 54.2% | **61.3%** |
| 长强局 n / win | 62 / 9.7% | 64 / 18.8% | 27 / 25.9% | — |
| tier≥5 @t12/@t15 | 86.8% / 100% | 86.2% / 99.8% | 85.7% / 100% | 7.7% |
| 死亡强度 p50 | 740 | 718.5 | 765 | — |
| human 96 局 rank | **5.802** | — | ~6.0 | — |

前二阵容（36/48 局进前二，252 卡位）：放大器 **18 张 = 7.14%**（人类 7.02%），
其中提图斯 7 / 达卡莱 6 / 布莱恩 5；T5+ 卡位 21.4%。

**结论**：规则层（买+留）成功；协同层未涌现（长强局胜率 9.7%、rank 与 B12 同级）。
明细见 `docs/_history/B13_DESIGN.md`。

## 2. 本轮修掉的真实 bug（都已提交）

| # | Bug | 影响 | 提交 |
|---|---|---|---|
| 1 | `ceiling_head` 扩到 4 输出后，旧 2 维 checkpoint 加载 size mismatch | B12 终评 / B13 起训直接失败 | `ef7d983` |
| 2 | 路线 2 的两个目标（has_amp / growth）在 3 处字段传递点全漏 | ceiling 头后 3 维**从未受训**（权重恒 0） | `f82cb02` |
| 3 | `library.py` 卡 id 少 +1 | build_bot_library 取到错卡 | `b65fd9b` |
| 4 | `selfplay.py` 漏传 `config_json` | selfplay 模式下 ban 饰品/降费失效 | `b65fd9b` |
| 5 | monitor 续训记账口径错（cum-offset / dev-offset / relabel offset） | 200M–300M 点位静默丢失 | 见 `/tmp/fix_mon_offset.sh` 与 B13 文档 |
| 6 | relabel 双重偏移（已 relabel 的全局名被再 +offset） | 出现 `ckpt_466267875` 之类假快照 | 手工清理 + 账本登记 |
| 7 | watchdog hist_len 把 header 行算进去、SNAPSHOT_EVERY=100 漂移 | 续训 DONE 少算 3.6M | `tools/watchdog_b13.py` |
| 8 | `run_stage300m_*.sh` 的 STOP 换算 | 训练跑到 303.2M 才停 | **未修**（见 §5） |

## 3. 攻略形式化（本轮主要工作）

### 3.1 已落地文件

| 文件 | 内容 | 状态 |
|---|---|---|
| `docs/HSBG.md` | 攻略原文（440 行，31 套） | ✓ 入库 |
| `data/comp_plans.json` | 我按原文拆的 31 套：econ/start/pay/amp/syn/flex/pivot + window + position + loop 摘要 | ✓ 已提交 `e0e13ac` |
| `data/comp_exec.json` | **子智能体产出**的 31 套可执行规格：beneficiary(+why)/loops(keep,buy,play_then_sell,phase)/position/start_window/checklist | ✓ 新增（未提交） |
| `scripts/check_comp_exec.py` | 上述规格的自检（卡名可解析/in_pool/受益者命中/min_count） | ✓ 自检 31/31 通过，负面测试有效 |
| `runs/comp_exec_check.md` | 逐套自检表 | ✓ |

`comp_exec.json` 的关键价值：**每条写明"谁是受益者、为什么"**（例如
"卡雷苟斯：每触发一次战吼，使你的龙 +2/+2 → 受益者是龙，不是元素"），
并区分 `keep`（留场）与 `play_then_sell`（买→打出→卖掉）的循环件。

### 3.2 沙盒执行器（三版并存，尚未收敛）

| 脚本 | 做法 | 状态 |
|---|---|---|
| `scripts/comp_lab.py` | 6本/10金/999血，注入商店，按角色优先级 | 早期版本，已被后两版取代 |
| `scripts/comp_exec.py` | 从 `comp_plans.json` **自动推导** keep/cycle/受益者 | 可用，但会误判（例：把"钢铁场地管理员"并入 keep；`野兽-美味龙虾` 曾因"龙虾"含"龙"被判成龙，已修） |
| `scripts/comp_run.py` | 用**自动推导**的 keep/cycle 跑沙盒（带卖卡+循环） | 31 套首轮：仅 1 套 OK |
| `scripts/comp_run2.py` | 用**子智能体规格** `comp_exec.json` 跑沙盒 | 31 套首轮：**4/31 OK**（见 §4） |

### 3.3 已确认的对照事实（comp 30 龙-战吼）

| 版本 | 场上龙数 | 卖卡/循环 | 终局强度 |
|---|---:|---:|---:|
| 最初（无卖卡、无受益者概念） | **2** | **0** | 167 |
| `comp_run.py`（自动推导 + 卖卡循环） | **7** | 5 | 324 |
| 规格驱动 `comp_run2.py` | 4/4 达标 | 7 | 240 |

## 4. 31 套规格驱动测试结果（`comp_run2.py --all --turns 10`）

汇总：**4/31 OK**（判定 = 受益者数 ≥ min_count 且 终局强度 ≥ 2× 首回合）。

已知问题（**这是当前最大的未完成项**）：

| 现象 | 例子 | 根因判断 |
|---|---|---|
| 强度逐回合恒定 | 02=87 恒定、03=102、28=62、30=240、31=66 | 每回合没有真正进入下一回合的招募（用 `needs_action` 判回合，而不是 `state_json.turn` 变化）→ 同一个盘面被重复记录 |
| 强度曲线错位跳变 | 01: [70,1940,70,3792,70,5651…] | 记录时机在"战斗后/招募初"之间错位 |
| 循环次数失真 | 28 套循环 2307 次、29 套 1668 次 | "卖出→再注入→再打出"没有按 `loops[].phase` 与每回合上限限流 |

## 5. 未完成 / 已知待修（按优先级）

1. **修 `comp_run2.py` 的回合推进**：以 `state_json()["turn"]` 变化判定新回合；每回合只记录一次盘面。
2. **循环限流**：按 `comp_exec.json` 的 `loops[].phase` 与"每回合最多 N 次"执行，杜绝 2307 次刷循环。
3. **重跑 31 套**，输出三态判定（正确 / 实现有误 / 卡池不可得）+ 强度曲线，逐套定位"实现有误"。
4. **`STOP` 换算 bug**：`scripts/run_stage300m_*.sh` → `train_block_clean.sh` 链路里
   `--stop-at-decisions` 实际拿到的是小值（B13 时是 2,230,794），必须核对
   `/proc/<pid>/cmdline` 的真实值再起训。
5. **收尾守卫重建**：B13 的 `finish_guard` 在重启中被清掉；每次起训必须重新拉起，
   否则到 300M 不会自动写 PAUSE / 造 `ckpt_300000000.pt`。
6. **路线 2 真正验证**：B13 因早于修复启动而未生效；下一次训练必须验证
   ceiling 头第 1/2/3 行权重非零、`has_amp` 预测可用（脚本 `scripts/ceiling_hasamp_auc.py`）。
7. `comp_exec.json` 里 13 张 `unavailable` 卡（极性B-Box、惧之煞、微光机器人、
   三支尖利箭矢、飞行专家、霜咒者、潮汐召唤者等）需按当前卡池决定是否换替代卡；
   11/16 两套的"受益者不足"需决定是否允许把 token/生成物写进 buy 列表。

## 6. 可复核的命令

```bash
# 规格自检
PYTHONPATH=rust/python:. python scripts/check_comp_exec.py
# 单套沙盒（规格驱动）
PYTHONPATH=rust/python:. python scripts/comp_run2.py --plan 30 --turns 10
# 全量沙盒
PYTHONPATH=rust/python:. python scripts/comp_run2.py --all --turns 10 --out runs/comp_run2.json
# B13 终评复核
python -c "import json;d=json.load(open('runs/eval_panel/b13_300M_bot768.json'));print(d['mean_rank'],d['win'])"
```

## 7. 接手开发：B14 落地（2026-11-10 17:00）

> 本节是 §3–§6 的更新；旧结论仍保留，冲突时以本节为准。

### 7.1 交付

| 文件 | 内容 | 状态 |
|---|---|---|
| `scripts/comp_run2.py` | 沙盒执行器 v3：动作编码修正（`A_PLAY+hand*8+pos`）、商店注入+真实购买、施法/指向/ChooseOne/Discover、按 `state_json.turn` 推回合、phase 限流、三态判定 | ✓ 31/31 机制 OK，15 单测 |
| `runs/comp_sim_report.md` / `.json` | 31 套逐回合强度 + 机制证据 + 规格问题 | ✓ |
| `tools/gen_comp_bias.py` + `data/comp_bias.json` | comp_exec → 训练期索引（31 套/61 loop/138 卡，cid+1） | ✓ `--check` 幂等，16 单测 |
| `hsbg/az/train/comp_plan_bias.py` | 条件式偏置：放大器→同机制协同 / 活动 loop 买卡 / 受益者补位 / 循环件打出 / keep 保护；soft 加性 logit 与 must mask 两种模式；六道闸门 | ✓ 43 单测 + 真实引擎探针 |
| `ppo.py` + `parallel_collect.py` + `process_pool.py` | 接线与 `collect.comp_plan_*` 统计汇总 | ✓ smoke 中 stats 进 history |
| `--comp-plan-*`（15 个） | `train_entity_sync.py` / `train_block_clean.sh` / `run_stage300m.sh` | ✓ |
| `scripts/run_stage300m_b14.sh` | 从 B13 终态精确续训；comp_plan 默认 w=2.0 soft；显式 `COMP_BUY_PARTNER=0`；STOP 整数校验 | ✓ dry-run 核对 `--stop-at-decisions` |

### 7.2 §5 未完成项的现状

1. ~~修回合推进/循环限流~~ → comp_run2 v3 已修（另修了两个更致命的 bug：`A_PLAY` 编码、`player_json.card` 的 +1 off-by-one）。
2. ~~重跑 31 套三态判定~~ → 31/31 OK（机制链路），报告含逐套原因与"绝对值不可当真实强度"的警告。
3. **新增**：B13 的路线 1 实际是 `--comp-buy-partner 0`（脚本没 export `COMP_BUY_PARTNER`，默认 0）——所以"0 次触发"不是规则问题。
4. **新增**：B14 comp_plan 在 2 分钟 smoke 里 `calls=2949 / loop=113 / syn=19 / ben=126 / amp=17`，真实触发。
5. 仍待办：A/B pilot（10M×2）、`scripts/hsbg/` 过时快照删除、STOP/收尾守卫、路线 2 权重与 `has_amp` AUC 验证。

### 7.3 下一步

1. 跑 `docs/_history/B14_DESIGN.md` §5 的 10M×2 A/B（control vs treatment，同 seed），先看机制门再看 512 局面板。
2. 单独提交删除 `scripts/hsbg/`（它会 shadow `import hsbg`；本提交已在 comp_run2 内做路径防御）。
3. A/B 通过后再起 300M：`bash scripts/run_stage300m_b14.sh`；起训后核对 `runs/<OUT>/BLOCK_INFO.txt` 的 `--stop-at-decisions` 与 `/proc/<pid>/cmdline`。

### 7.4 A/B pilot 的第一个硬结果：route2 仍然没生效（已修）

- **证据**：B13 终态 `ceiling_head.weight` 行范数 `[1.2898, 0, 0, 0]`；
  B14 control/treatment 各再训 10M 后仍是 `[1.299, 0, 0, 0]` / `[1.2985, 0, 0, 0]`。
  即 B13 的"4 维终局头"在 300M + 20M 里**从未训练过第 1/2/3 行**。
- **根因**（B13 的 `f82cb02` 只修了 `build_batch_*` 与 process_pool 白名单，漏了两处）：
  1. `pack_records_arrays` 只打包 `final_strength`，`final_tier/final_has_amp/final_growth`
     在 worker→父进程时丢失；
  2. `collect_ppo_lockstep` 局末只挂 `final_strength/final_tier`，且没有 `s_at_t15`
     追踪（`final_growth = log1p(终局强度) - log1p(t15 强度)`）。
- **修复**：`5c12d90`（pack 增 3 个条件字段；lockstep 增 `s_at_t15` + has_amp/growth 挂载），
  回归测试 `tests/test_ceiling_targets_plumbing.py` 3 项；1.2M smoke 后行范数
  `[1.2898, 0.0035, 0.0035, 0]`（row1/2 开始学；row3 需要更多局到 t15 才非零）。
- **对 A/B 的影响**：两臂都在 route2 未生效的同一配方下训练，因此 comp_plan 的单变量
  对比仍成立；route2 的真实效果要下一块（修好后）再看。

### 7.5 A/B pilot（10M×2）结果

机制层：两臂 207 iter / ~10.03–10.04M decisions，`illegal=0 / truncated=0`；
treatment `comp_plan_*` 每千决策：calls 487.9 / loop 15.8 / ben 21.2 / syn 1.0 /
amp 2.8 / cycle 0.6 / release 127.8；entropy 0.372（control 0.376）、KL 0.0016。

**512 局冻结面板（修正协议：带 forced upgrade / ban trinkets / comp_buy env；
treatment 另带 comp_plan env；旧 noenv 结果作废留档）**：

| 512 局 / seed 520000 | rank | top4 | strength | tier≥5@t15 | survive12 |
|---|---:|---:|---:|---:|---:|
| control 权重，偏置关 | **5.838** | **20.31%** | **454** | **68.7%** | **25.2%** |
| treatment 权重，偏置开 | 5.877 | 19.34% | 442 | 62.8% | 24.6% |
| treatment 权重，偏置关 | 5.889 | 18.95% | 441 | 65.4% | 22.3% |

- T−C 的 rank 差 **+0.039 / +0.051**（远小于 0.3 噪声线），其余指标也在噪声内：
  **W=2.0 在 10M 下没有可测收益，也没有可判定伤害。** 96 局的"变差"是噪声。
- 盘面一致性（256 局 `comp_match`，全盘面）：平均最高分 1.44 / 1.40 / 1.39，
  keep≥3 占比 0.8% / 0% / 0%，受益达标 15.2% / 14.8% / 17.2%，放大器在场
  3.1% / 5.1% / 4.3%（T−C 均噪声内）。
- **结论**：偏置真实触发，但 10M 不足以改变终局形态/名次；下一步用修好 route2 的
  配方跑 B14 300M，或先做 `W=1.0` / `BEN_W=0` / `must` 的 10M ablation。
- 评测协议教训：`eval_panel.sh` 由 orchestrator 启动时必须显式带
  `HSBRSIM_FORCE_UPGRADE=1` 等训练 env，否则 tier≥5@t15 会掉到 0（第一次 512 即如此，
  已留档 `b14_ctl_512_noenv.json`）；`--dump-boards` 的 boards 必须进 `_show`
  才能随 stdout 落盘（已修）。
