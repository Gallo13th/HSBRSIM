# 12000 人类 BC 评估与接入结论

## 数据

- 52 局，16,073 条 state-action 样本
- 动作分布：sell 3,340 / reroll 2,538 / buy_minion 2,360 /
  play_spell 3,514 / play_minion 4,070 / hero_power 251
- 无 end_turn / upgrade / triple；不是完整逐决策 3227 轨迹
- 卡牌合法率 61.9%

## 离线评估

按 game_id 划分：45 局训练 / 7 局 holdout（13,684 / 2,389 样本）。

SOTA block2 在 game-heldout 上：

```text
type_ce  = 6.8424
type_acc = 0.2822
action_acc = 0.0142
```

说明 SOTA 与人类动作分布差异很大，BC 不是“补一点就对齐”的数据。

50 步 BC 预训练（随机 holdout，仅用于可学性）：

```text
type_acc 0.2925 -> 0.4742
action_acc 0.0137 -> 0.2197
KL(pre||post) mean = 3.6748
```

BC 可学，但会把策略显著推离 RL 起点；按历史 `BC_PRETRAIN` 结论，不做长 BC-only 预训练。

## 受控短训练 A/B

从 SOTA block2 起，同 seed 77001、同冻结 block5、同 human 5 席 cap1.15、2M decisions：

| 组 | BC | 96 mean rank | 96 top4 | 96 win |
|---|---|---:|---:|---:|
| SOTA block2 | - | **4.4875** | **46.875%** | 14.7% |
| BC aux | coef 0.004 every4 | 4.9375 | 40.625% | 7.29% |
| 无 BC 对照 | 0 | 4.8229 | 39.583% | 8.33% |

结论：

- 2M 训练本身已让两臂相对 SOTA 回退；
- BC 臂 rank 比无 BC 对照更差（4.94 vs 4.82）；
- top4 略高（40.6% vs 39.6%），但差距不足以抵消 rank/win 回退；
- **BC 没有带来可确认的收益。**

## 接入结论

**不接入 BC。**

原因：

1. 数据只有 52 局，且缺 end_turn/upgrade/triple；
2. SOTA 对 game-heldout 的人类动作拟合很差；
3. 小剂量辅助 BC 在受控 2M A/B 中没有超过无 BC 对照；
4. 长 BC 预训练会大幅漂移（KL 3.67），历史已证明会打崩强度。

保留 BC 仅用于行为分析/离线评估，不进入当前训练主目标。

## 下一步

除非补到：

- 完整逐决策动作（含 end_turn、upgrade、triple、move）；
- 至少数百局；
- 按 game 划分的 holdout；

否则不再尝试 BC 接入。

## 320 局确认

| 组 | 320 mean rank | 320 top4 | 320 win |
|---|---:|---:|---:|
| SOTA block2 | **4.4875** | **46.875%** | 14.7% |
| BC aux 2M | 4.8375 | 40.0% | 9.69% |
| 无 BC 对照 2M | 4.74375 | 41.5625% | 7.5% |

BC 臂 rank 仍差于无 BC 对照，top4 也低 1.6 个百分点；320 局确认 **BC 无收益**。
