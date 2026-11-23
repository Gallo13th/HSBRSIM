# B15 搜索蒸馏训练方案（v1）

> 依据：2026-11-19 320 局 human 面板确认，见 `runs/b15_search_eval/*_320.json`。
> 目标：把“推理期搜索 + 人类身材封顶”的增益固化进 16M 策略，而不是每次评测都跑搜索。

## 1. 已确认的对照

同一 B13-80M、同 seed 520000、同 human 面板（5 席 p0.9 / full / p75）：

| 配置 | n | rank | top4 | win | survive12 |
|---|---:|---:|---:|---:|---:|
| 无 cap 无搜索 | 320（同 seed 96 口径） | 5.688 | 22.9% | 0% | 31.3% |
| cap1.15 无搜索 | 320 | **5.091** | **30.9%** | 7.19% | 41.9% |
| **cap1.15 + search** | 320 | **4.791** | **40.3%** | 7.19% | 48.1% |

搜索配对：

```text
Δrank = -0.300
95% CI = [-0.588, -0.013]
```

这是目前第一个在 320 局上仍显著的正向结果。

搜索配置：

```text
--infer-search 1
--infer-search-turns 1
--infer-search-topk 8
--infer-search-action pi_argmax
--infer-search-tier-bonus 0.10
--infer-search-health-bonus 0.05
```

人类身材 cap：

```text
HSBRSIM_HUMAN_BOARD_CAP_JSON=data/b13_model_p90.json
HSBRSIM_HUMAN_BOARD_CAP_FACTOR=1.15
```

## 2. 训练要固化什么

不是固化“搜索本身”，而是固化搜索在关键决策上的**动作偏好**：

```text
teacher: π_search(a | s)
student: π_θ(a | s)
```

只在搜索触发且搜索切换动作的状态上蒸馏，避免把全部普通决策都强行拉向搜索。

## 3. 阶段 A：搜索蒸馏（先做，短）

### 数据

- 起点：B13-80M；
- 对手：5 席人类盘面 p0.9、cap1.15、full、p75；
- 采集：当前策略自博弈，遇到 `search_when=carrier_or_spell` 的决策时运行搜索；
- 只保存：
  - 状态特征 / cards / legal mask；
  - 搜索触发标记；
  - teacher top-k 动作与 π_search；
  - 终局 rank（作 value 辅助）。

目标规模：

```text
~100k–300k 搜索触发决策
（约 4k–12k 局；32 进程下数小时）
```

### 损失

```text
L = CE(π_θ(·|s), π_search(·|s))      # 只在触发状态
  + 0.1 * rank_value_loss            # 终局名次辅助
  + 0.01 * entropy_bonus             # 防塌缩
```

不对非触发状态做额外约束。

### 预算

```text
10M decisions
LR 3e-5 ~ 1e-4
每 5M 做 human 320 cap 面板
```

### 接受条件

- human 320 rank < **4.79** 或 top4 > **40.3%**；
- 不退化为“只会在触发状态动作”；
- 普通状态仍保持原策略。

## 4. 阶段 B：PPO 微调（如果 A 有效）

在 A 的 checkpoint 上：

- 对手 cap1.15 人类盘面；
- PPO rank 主奖励；
- 搜索标签作辅助项：

```text
L = PPO + 0.05 * CE(π_θ, π_search)
```

预算 20–50M，LR 3e-6。

目的：把蒸馏后的动作偏好重新放回 on-policy 的回合信用里。

## 5. 阶段 C：comp 加入搜索值（最后）

先不改训练，只改搜索叶值：

```text
leaf = L(Σ)
     + 0.10*(tier/6)
     + 0.05*(health/30)
     + 0.10*M_comp
```

其中 `M_comp` 用 `comp_match_reward.match_board` 对目标 comp 计算。

先 comp20，再 comp24。

只有在：

- human 320 不退；
- comp 覆盖上升；

才把 comp 项加入蒸馏标签。

## 6. 训练配置草案

```text
CK: runs/az_stage300m_b13/eval/ckpt_080005726.pt
arch: entity 16.4M
opponent: bot + human 5 seats p0.9
HB cap: data/b13_model_p90.json factor 1.15
HB fidelity: full
HB sample: p75
ban: BG36_MagicItem_414
t15
rank utility: 1.0
terminal strength: 0
tier: 0（先只做 search distillation；不要 tier 罚分）
comp: 0
A: 0
LR: 3e-5（蒸馏）/ 3e-6（PPO）
```

## 7. 停止条件

任一阶段出现：

- human 320 rank > 5.0；
- top4 < 30%；
- 蒸馏 CE 不降；

就停止，不进入下一阶段。

## 8. 结论

确认结果支持：

> 人类身材封顶 + tier/health 搜索是有效的；  
> 下一步应把搜索动作蒸馏进 16M 策略，而不是继续调奖励或直接烧 300M。
