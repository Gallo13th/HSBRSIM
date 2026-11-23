# comp-specific GRPO pilot 设计（海盗倒转 / 双罗杰斯）

## 目标

验证「核心牌受限环境 + 组采样 GRPO + 发育奖励」能否让当前 16M 策略
在 200 步级内学会一个原本不会的 growth loop；稳定后再设计接入主训练。

## 核心牌

```text
BG33_823  Sky Admiral Rogers  空军上将罗杰斯
BG33_823_G 金色版本
```

## 环境构造（已验证可用）

本仓 `hsbg_engine` 支持：

```text
excluded_cards   限制商店池
lobby_types      强制 PIRATE
add_minion       注入双罗杰斯
set_player       tier/gold/health
set_turn         起始回合
```

smoke 结果：

```text
allowed cards = 465
excluded cards = 199
lobby_types = PIRATE
双罗杰斯注入成功
tier6 / gold10 设置成功
turn1 shop 可正常开出 PIRATE 牌
```

注意：直接 `set_turn(9)` 不会自动初始化 shop/phase；pilot 从 turn1 开始，
通过 set_player + add_minion 构造起始盘面，避免依赖未初始化状态。

## 奖励

```text
reward = final_board_strength
       + 0.5 * vs_human_p75_combat_strength
       - 超行动/超回合惩罚
```

最终强度取 turn15 或游戏结束时的 `sum(atk+hp)`；另记录 tier5+、满场、
存活回合，防止只养一个怪。

## GRPO

```text
同一 seed 起 N=4~8 局
组内 reward 归一化
policy gradient + entropy
200 optimizer steps
```

对照：

```text
A 原始模型（无课程）
B 同环境 PPO
C 同环境 GRPO
```

## 判据

- holdout seeds 上 reward 稳定上升；
- 对冻结人类盘面战斗强度提升；
- 不出现无限 Move/Refresh 刷分；
- 200 步内学会 Rogers 运转。

## 接入主训练

稳定后三选一：

1. 作为短课程阶段，再回 rank-only 自对弈；
2. 把学到的 comp 策略作为冻结对手；
3. 蒸馏回主模型。

主训练始终保持 rank-only，不把发育奖励直接混入主目标。

## 当前状态

- 环境 smoke 通过；
- GRPO 训练循环尚未实现；
- block10 30M 自对弈继续运行，不受影响。

## 结论（2026-11-23，pilot 暂停）

已跑通：
- 受限 PIRATE 环境、双 Rogers 注入、turn1 tier6/gold10；
- GRPO 组采样、组内 advantage、逐 episode 反传、固定 seed 前后评估；
- 5 步与 20 步 smoke 均可运行，无崩溃。

但小样本结果不支持“学会”：
- 16 seed pre-eval strength 方差极大（约 1.1k 到 26k）；
- 20 步 group4 训练 reward 在 6.7~8.4 间波动，无稳定上升；
- 每步约 1 分钟，200 步成本过高；
- 尚未做 PPO 对照与冻结人类盘面评估。

判定：**当前 pilot 不稳定/无收益，不进入接入阶段。**
下一步若要继续：缩短 horizon、稳定 reward、降低单步成本，再重做 200 步。
