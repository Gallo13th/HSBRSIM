# 合作者外部资产评估（2026-11-22）

## 结论

| 资产 | 结论 |
|---|---|
| 12000 人类复盘 52 局 | **可用，最高价值**；已解析为统一事件数据集 |
| 90M b92v4 | 已移植到 hsbg_engine 并完成 human 面板评测；**未超过本仓 SOTA** |
| TavernAgent v0.3 | 静态审阅；动作空间不兼容，未完成相同面板评测 |
| opponents-per-turn CSV | 仅 10 局模拟对手曲线，适合校准，不适合训练 |

当前本仓最好仍是：

```text
block2 SOTA
human 320 cap1.15: 4.4875 / 46.875%
```

## 1. 12000 人类复盘

已解析：

```text
52 局
17,317 条操作
1,641 次选择
3,289 次换位
```

产物：

- `data/external/human_12000/games.jsonl.gz`
- `data/external/human_12000/operations.jsonl.gz`
- `data/external/human_12000/choices.jsonl.gz`
- `data/external/human_12000/moves.jsonl.gz`
- `data/external/human_12000/summary.json`

名次分布（33 局可解析）：

```text
第1:5 第2:6 第3:7 第4:6 第6:3 第7:3 第8:2；20 局名次缺失
```

操作分布：

```text
play_minion 4,142
cast_spell 3,607
sell 3,340
refresh 2,538
buy 2,360
other_active 1,079
hero_power 251
```

用途：人类动作 BC / holdout / 行为分析。  
限制：52 局，不足以单独训练大模型；timeline 中的隐藏选择/对手信息不能作为决策时输入。

## 2. 90M b92v4 移植与评测

适配方式：

- 新增 `taverngym.py` shim，把 `hsbg_engine.layout()/card_static()` 映射给 b92 包；
- `scripts/eval_b92_human.py` 实现 seat0 b92、其他座位引擎 bot + human board 注入；
- 实现 Tracker 22 维、FreezeOnce、245 动作解码。

结果：

| 面板 | 90M b92v4 | 本仓 SOTA block2 |
|---|---:|---:|
| human 96 | 4.4526 / 44.21% | 4.302 / 52.1% |
| human 320 | **4.7611 / 40.45%** | **4.4875 / 46.875%** |
| win 320 | 15.29% | 14.7% |
| 有效局 | 314/320（6 局未终局跳过） | 320/320 |

结论：**90M 参数模型在相同 human cap1.15 面板上没有超过本仓 16M SOTA**。  
训练分布/对手分布差异比参数规模更重要。

产物：
- `runs/b15_external_eval/b92_96.json`
- `runs/b15_external_eval/b92_320.json`
- `runs/b15_external_eval/b92_96.log`
- `runs/b15_external_eval/b92_320.log`

## 3. TavernAgent v0.3

静态审阅：

- 7,682,819 参数，12 层 × 256；
- 纯 NumPy 推理；
- 报告 mean placement 2.94，对 7 个固定早期 TavernAgent 策略；
- 压缩动作空间：去第 8 酒馆槽、无独立 Magnetize、Move 只能移到最左、Freeze=冻结+结束回合；
- 需要 `taverngym 1.1.0` 和对应 `agent_state` 字段。

结论：不能直接替换本仓 245 动作策略；需要动作/规则适配。  
其 2.94 不能与本仓 human cap1.15 的 4.4875 直接比较。

## 4. opponents-per-turn CSV

```text
1400 行 = 10 局 × 7 对手 × 20 回合
L0.5: 5 局，median strength 598.5
L1.0: 5 局，median strength 1494.5
L1.0 max 572,511（重尾）
```

用途：对手逐回合强度曲线/难度课程校准。  
限制：不是人类数据；只有 10 局，不能作为主训练集。

## 5. 建议

1. 用 12000 复盘做 **人类动作 BC/DAgger 的种子和 holdout**，不要单独大规模训练；
2. 90M b92v4 保留为**外部对照/池成员**，不作为 SOTA；
3. TavernAgent 只有在需要轻量 CPU 对手时再做动作适配；
4. CSV 用于校准对手曲线，不进入主训练。

## 6. 12000 人类状态-动作 BC 数据集（Round 2）

新增 `scripts/parse_12000_bc.py`，用 timeline snapshot/patch + operation_start 重建
可观测面，输出 `data/external/human_12000/bc_samples.jsonl.gz`。

经 `bc_aux.load_bc_samples(mmr_min=0)` 校验：

```text
16,073 条可用样本
sell 3,340 / reroll 2,538 / buy_minion 2,360
play_spell 3,514 / play_minion 4,070 / hero_power 251
card_valid 61.9%
```

限制：操作事件不含 end_turn/triple/部分 active；不是完整逐决策轨迹，先作为 BC 辅助/行为分析数据。

## 7. TavernAgent v0.3 适配尝试（Round 3）

新增 `scripts/eval_tavernagent_human.py` + `_incoming/tavernagent/taverngym.py` shim。
已接通 `Game.agent_state` 近似字段和 compact 动作映射，但模型内部 `FEATURES`/group 维度
与当前 view 派生特征存在 1 维不一致，smoke 报 `matmul size 42 vs 41`。因此
**尚未得到合法同面板结果**，不能把静态报告的 2.94 当作本仓结果。

## 8. TavernAgent v0.3 适配 smoke（Round 5）

已打通端到端运行；smoke 96 局：

```text
mean_rank 7.875 / top4 1.04% / win 1.04%
```

这不是模型强度结论：当前 shim 用零填充了 opponent/global 的缺失列（引擎 view 与
TavernAgent agent_state 语义不完全一致），结果明显不可用。**判定适配未通过**；
需要从 TavernAgent 原始 taverngym 取得完整 opponent/global 特征，不能继续用零占位。

## 9. TavernAgent 维度修复后仍无效（Round 6）

已按原始 `taverngym-py/src/lib.rs::agent_state` 修正 stats 10 维、opponent/global
缺失列；端到端 96 局仍为：

```text
mean_rank 7.875 / top4 1.04% / win 1.04%
```

说明不是单纯维度问题；`powers/trinkets/reward/shop_health_cost` 语义仍不完整，
该 shim 结果不能作为 TavernAgent 真实强度。判定适配失败。
