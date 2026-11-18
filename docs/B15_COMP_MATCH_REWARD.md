# B15 全套路终局阵容匹配奖励设计

> 目标：不再只对单一 comp20 给目标奖励，而是用**所有可选套路的终局参考阵容**计算模型终局盘面的匹配程度；
> 公用卡降权，避免“通用 goodstuff”被多套同时高分；按匹配程度奖/罚，插入当前 16M 模型继续训练。

## 1. 参考集合

来源：`data/comp_bias_current_25.json`（B2 25 个可达套路；如以后扩到 31 套，只换 spec 路径）。

对每个 comp `c`：

- 参考终局阵容 `R_c`：优先 `comp["keep"]`；
- 没有 `keep` 时退回 `loops[].keep`，再退回 `loops[].buy`；
- 只取 minion card code；不把“可买但终局不留”的牌算进参考；
- 每套最多 7 张终局上场随从。

## 2. 公用卡降权

对每张参考卡 `i` 统计它出现在多少套 `R_c` 中：

```text
freq_i = |{c : i ∈ R_c}|
w_i = 1 / (1 + alpha * log1p(freq_i))
```

- `alpha=0.7` 默认；`alpha=0` 退化为所有卡权重 1；
- 唯一卡 `freq=1`：`w≈0.67`；
- 25 套都带的公用卡 `freq=25`：`w≈0.30`；
- 这样公用卡仍有贡献，但不会主导匹配分数。

## 3. 单套匹配度

模型终局盘面集合 `S`（只算已上场，不含手牌；同卡多份去重）。

```text
inter = S ∩ R_c
cover_c = Σ_{i∈inter} w_i / Σ_{i∈R_c} w_i
prec_c  = Σ_{i∈inter} w_i / Σ_{i∈S} w_i
f1_c    = 2*cover_c*prec_c / (cover_c+prec_c)
```

核心/放大器要求：

```text
ben_c  = min(1, beneficiary 命中数 / min_count)
amp_c  = |S ∩ amplifiers_c| / |amplifiers_c|
req_c  = 0.5*ben_c + 0.5*amp_c
```

最终：

```text
M_c = 0.65*cover_c + 0.20*req_c + 0.15*f1_c
```

## 4. 全套路匹配分数

不固定 active comp，取所有参考套路的**最大匹配**：

```text
M = max_c M_c
best_c = argmax_c M_c
second_c = 第二高
```

同时记录 `best`/`second` 的 `cover/precision/req/hit`，用于诊断“到底像哪套”。

为什么取 max 而不是平均：

- 平均会奖励“所有套都沾一点”的通用盘，和降权公用卡的目标相反；
- max 允许模型最终选择任意一套，符合“可选套路的终局阵容作为参考”；
- `second` 只用于诊断，不参与奖励，避免跨套摇摆。

## 5. 奖罚

只在终局帧，且只在非 truncated 时：

```text
S(t) = 1                     if t >= 15
     = (t/15)^1.5            if t < 15
r = clip(coef * S(t) * (M - threshold), -cap, +cap)
```

默认：

```text
threshold=0.35
cap=0.40
coef 初版 0.25 ~ 0.40
```

- `M > threshold`：正奖励；
- `M < threshold`：负惩罚；
- 早死时 `S<1`，避免早死局用低质量盘面刷/吃大罚；
- `truncated` 直接 0，避免 15 回合截断被当成真实终局。

## 6. 与现有奖励的关系

- 与 `target_reward_coef` **互斥**：当前 `target_reward` 是单一 comp20 目标，新的 `comp_match` 是全套路；
- 与 `tier_target` 可共存：tier 负责“何时升本”，comp_match 负责“最终像哪套阵容”；
- 与 `rank_utility` 可共存：rank 是主奖励，comp_match 是终局结构塑形；
- 默认 `comp_match_coef=0`，不改变旧路径。

## 7. 接入点

新模块：`hsbg/az/train/comp_match_reward.py`

- `load_spec(path)`
- `card_weights(spec, alpha)`
- `match_board(board, spec, alpha)`
- `match_reward(result, coef, threshold, cap, turn, truncated)`
- `apply_to_records(...)`

采集侧在 `parallel_collect._attach_comp_match_reward` 调用：

- 终局 board 由 `pj["board"]` 的 `card+1` 得到（与 target_reward 同编码）；
- 只在最后一帧调用一次；
- 失败必须抛错，不能静默把 NaN 变 0。

配置：

```text
--comp-match-coef 0.3
--comp-match-spec data/comp_bias_current_25.json
--comp-match-threshold 0.35
--comp-match-cap 0.40
--comp-match-alpha 0.7
```

`comp_match_coef=0` 时逐位等价旧路径。

## 8. 训练插入方式

当前 16M + tier 罚分 run 继续跑；设计确认后：

1. 从当前 run 最新 `model.pt` + `trainer.pt` 续训；
2. `TIER_COEF` 保持 1.0；
3. `RANK_UTILITY_COEF=1.0`；
4. `COMP_MATCH_COEF=0.3`，threshold 0.35，cap 0.40；
5. 关闭 `TARGET_REWARD_COEF`；
6. 每 10M 同时看 bot 胜率和 `best_comp/M` 分布。

## 9. 验收

- 训练启动前：离线对 320 个终局盘面复算，确认 `M∈[0,1]`，无 NaN；
- `comp_match_coef=0` 时与旧路径逐位一致；
- 训练中：`comp_match_applied` 与终局局数一致，`best_comp` 分布不塌缩到单套；
- 评估：human 96 不退，bot win 不退，`M` 中位数上升；
- 若 `M` 不升而 rank 下降，回退 coef。

## 10. A-lite 实现（2026-11-18）

没有完整人类动作数据，先实现最小 A：

- 单目标 comp20；
- 每回合开始计算 comp20 参考阵容的 weighted cover `M_t`；
- 奖励 `0.2 * (M_t - M_{t-1})`，加到该回合第一条 decision；
- 不启用 target reward / comp match terminal reward；
- 训练仍用 1 learner + 7 人类盘面对手；tier 罚分保留；
- 50M 诊断，先验证 human 是否恢复、comp20 覆盖是否上升。

这是 A 的最小可证伪版本；完整 A（comp 条件输入 + HER）待此步验证后扩展。
