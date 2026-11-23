# B15 新阶段设计 Brief：升级 bias + 可购买/可选择 replay 课程

> 给 Astra 的设计输入。只做设计，不改训练；Lead 最终执行训练。

## 1. 当前状态

- 已暂停 `runs/b15_lowpressure_300m_v2`：
  - 累计约 **244,343,077 decisions**（iters≈4167）
  - 最新 `model.pt` / `trainer.pt` 时间 2026-11-16 12:16
  - 停止原因：用户要求暂停，进入新方案。
- 刚修复的重要 eval/engine bug：
  - `banned_trinkets` 旧逻辑只过滤 `offer_trinkets`；
  - `Orb of the Unknown` 等 `grant_trinket` 路径可绕过，导致 **加重护手 3037** 污染；
  - 已在 `rust/crates/hsbg-engine/src/flow.rs::trinket_eligible` 加 ban，重编译；
  - clean 320 局 max strength 从 25,242 降到 **4,407**，3037 计数 0。
  - 新训练/评测都必须保持：
    `HSBRSIM_BAN_TRINKETS=BG36_MagicItem_414`（加重护手）。
- 当前 v2 结果（clean eval）：
  - 110/120/140/200M 等节点 comp24 偶尔 1/25；160/170/180/210/230M 多为 0/25；
  - 只有 comp24 一套反复出现，未扩散；
  - human rank 最好 5.771（230M），未稳定。

## 2. 用户的新要求

### 2.1 强制升本改成“升本 bias”

现在训练有：

```text
FORCED_UPGRADE=1
FORCED_UPGRADE_MARGIN=-3
FORCED_UPGRADE_MAX_TIER=5
```

问题：训练时强制升本，模型在完全 free 的状态下反而容易“根本不升本”。

要求：

- 不再用硬强制升级；
- 把“升本”做成**动作 bias**（soft bias / action prior），可在 free 状态下自然选择升级；
- 需要可调强度、可关闭、可评估；
- 必须避免“为了升级而牺牲血量/经济”；
- 需要报告：free 模式下每局升级次数、tier/turn 曲线、升本动作概率、rank/health 代价。

### 2.2 按“历史可购买/可选择随从”规划阵容，再用 replay 逐一学习

不要用“卡池里存在”当可玩性；要从**历史实际商店出现/可选/可购买**的随从记录中，规划可能匹配的阵容。

流程要求：

1. 从历史 observation / shop / action ledger / review dump 中提取：
   - 实际出现过的卡；
   - 实际可购买/可选择时机；
   - 实际 keep / buy / roll 轨迹；
2. 据此构建**可行 comp 候选**（不是沙盒无限资源）；
3. 给 comp 排序，做**逐个 comp 的课程**；
4. 每个 comp 在**对应 replay** 上学习（BC / PPO / aux，具体由 Astra 设计）；
5. 通过一个 comp 的 gate 后再学下一个；
6. 评测必须用 clean eval（ban 加重护手，bot-only，t15 W-off，N≥20）。

## 3. 可用数据/代码线索（Astra 自行核查）

- `runs/b15_lowpressure_300m_v2/`：当前 run、snapshots、eval panels、`review_dump`（若有）
- `runs/b15_lowpressure_300m/`：旧 300M、review/lineup 数据
- `artifacts/b15_curriculum/`：review、300M review、lineup、comp 数据
- `data/comp_bias_current_25.json`：当前 25 套 spec
- `data/comp_cards.json`、`data/comp_bias*.json`
- `data/real_library/library_real_quasi_full.jsonl`
- `scripts/b15_comp_review.py`、`scripts/b15_comp_eval_human.py`
- `hsbg/az/train/comp_plan_bias.py`、`parallel_collect.py`、`ppo.py`
- `scripts/run_stage300m_b14.sh`、`scripts/train_block_clean.sh`
- 历史 replay / board dump 是否存在，需要实际检查；不要假设。

## 4. 交付要求

Astra 先写设计文档：

`docs/_history/B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM.md`

必须包含：

- 硬强制升级 → soft bias 的具体机制、插入点、参数、guard、关闭方式；
- 历史可购买数据提取口径；
- 可行 comp 候选生成算法；
- replay 数据结构/schema；
- 课程顺序、每 comp 的 gate；
- 训练目标（BC/PPO/aux 如何组合）；
- 与现有 `comp_plan_bias`、`run_stage300m`、`train_block_clean` 的接口；
- 评测/反作弊（尤其 ban 加重护手、防止 keep 买卖 hack）；
- 失败回退与 checkpoint 选择；
- 需要 DeepSeek Flash 实现的文件清单与验收测试。

不要在本阶段启动训练。

## 5. 2026-11-17 用户修正 B 的口径（覆盖先前 strict success 要求）

用户明确：

> replay 只需要某一套阵容需要的卡牌都曾经出现在**观察到的可选选项**中即可；
> 不需要该阵容在整局中曾经真正完成过。
> 我们只确认“有可能出现这个阵容”，然后进入 replay 让模型对着学习；
> 甚至可以奖励最后阵容与目标阵容是否一致。

因此新口径：

1. **可行性**：
   - 目标 comp 的必需卡/关键卡，在历史 capture 的 shop / discover / choose / 可选选项中至少各出现过一次；
   - 不要求同局、不要求曾经 keep≥3、不要求 payoff 事件、不要求 strict_success；
   - 用“observed_offer_coverage”作为可行证据，而不是“历史完成过”。
2. **replay**：
   - 在确认可行后，构建目标条件 replay / 目标条件采样；
   - replay 可以来自观察到的可选动作链，不必是完整成功局；
   - 允许用目标卡出现时的动作作为正样本，或构造 target-conditioned demonstration。
3. **reward**：
   - 增加“终局阵容与目标阵容一致度”奖励；
   - 例如按目标卡命中、核心卡命中、最终盘面相似度给 reward；
   - 不再以 strict payoff 作为 replay-ready/晋级唯一门槛。
4. **gate**：
   - 评测改为：目标卡覆盖可行性、目标阵容匹配度、clean W-off N≥20；
   - 不再要求 20 个历史 strict payoff 成功大厅。
5. **A 项**：
   - soft upgrade bias 可以先落地；它不依赖 replay 成功数据。

请保留 ban `BG36_MagicItem_414` 和 clean eval；不要伪造观察数据。
