#!/usr/bin/env python3
"""由 ``data/baseline_sota.json`` 机械派生训练清单。两个变体：

- ``treadmill``（``data/baseline_relative_world.json``）：相对对手世界 / 纯跑步机。目标强度跟随 learner
  自己的回合末强度中位数。**W1 训练到 19M 时对固定对手的配对 Δrank +0.19 [+0.09, +0.29]，已停**
  （``docs/DECISIONS.md`` D-20261124-05）；清单保留作记录，不要再拿它起训。
- ``fixed``（``data/baseline_fixed_reference.json``）：固定参考 × 倍率，加上大批量。参考表是旧封顶世界里
  对手的实际强度，5 个席位分别是它的 0.7–1.5 倍，不依赖 learner；一个 iteration 768 局、只走一步
  （``--grad-accum 512``），lr 1.2e-5，关掉流水线（D-20261124-10）。20M 的 pilot 在留出集面板上比 SOTA 好 0.21 名。
- ``ratchet``（``data/baseline_ratchet.json``）：``fixed`` 加上只升不降的棘轮——参考表在基准表与人类强度表
  （``data/human_reference_p50.json``）之间按对数插值，``s`` 从 0 起，learner 在训练世界里稳定打赢时才上调，
  永不下调（D-20261124-11）。判定窗口 20 个 iteration。只跑了 iteration 361–381（``s`` 一直是 0）就被
  ``ratchet10`` 接替：从 58M 的快照起 learner 在基准世界里名次 3.85，离阈值 4.0 有余量，20 轮的窗口会让它在
  已经能通过的强度上多等 20 轮。文件保持那一段启动时的字节（BLOCK_INFO.txt 记了它的 sha256）。
- ``ratchet10``（``data/baseline_ratchet10.json``）：与 ``ratchet`` 只差判定窗口（10 个 iteration）。棘轮 stage 的
  第二段（iteration 381–440），``s`` 停在 0.15。
- ``ratchet10_floor30``（``data/baseline_ratchet10_floor30.json``）：与 ``ratchet10`` 只差 ``s`` 的下限 0.30
  （D-20261124-11）。棘轮 stage 的第三段。
- ``ratchet_f30_lr40`` / ``ratchet_f30_lr30``（``data/baseline_ratchet_f30_lr40.json`` / ``…_lr30.json``）：世界同
  ``ratchet10_floor30``，学习率 4e-5 / 3e-5、按块长退火，从快照以 fresh optimizer 起新块（D-20261124-12）。
  4e-5 的冒烟偏热，块用 ``ratchet_f30_lr30``。
- ``human_shape_lr30``（``data/baseline_human_shape_lr30.json``，现行试跑）：世界形状取人类曲线（基准表 = 人类表 × 0.6，
  棘轮的上端 = 人类表），注入前先清掉待定选择，学习率 3e-5（D-20261124-14）。
- ``ratchet_f30_lr30_shape``（``data/baseline_ratchet_f30_lr30_shape.json``）：D-20261124-12 的块 + 战团强度的势函数塑形，
  单变量 A/B（D-20261124-15）。只跑了 1M 的冒烟，没有通过（优势标准差 0.40–0.64），没有起块。
- ``ratchet_f30_lr30_direct``（``data/baseline_ratchet_f30_lr30_direct.json``）：塑形臂的第二版——「直接记分」：
  Φ = 战团 + 手牌里随从的 Σ(攻+血)，只把同一回合内相邻两次决策之间的变化记给前一条决策，不进 GAE，
  逐决策加到名次优势上（D-20261124-15 修订）。跑满 30M，不采纳：零信用的升本被排挤，强度比值 0.128 → 0.109。
- ``ratchet_f30_lr30_turn``（``data/baseline_ratchet_f30_lr30_turn.json``）：回合末强度奖励的 level 口径（每局每个回合的
  最后一条决策加 λ ×（log(1+回合末战团 Σ(攻+血)) − 同回合的同批局均值)，进回报与 GAE，λ=0.1）+ 按曲线强制升本
  （``HSBRSIM_FORCE_UPGRADE_CURVE=6:3,8:4,10:5,12:6``）。跑了 10M 强度没有动，已停用（D-20261124-16）。
- ``ratchet_f30_lr30_turnr``（``data/baseline_ratchet_f30_lr30_turnr.json``）：残差口径——同一回合上回归掉
  回合开始时的战团，残差（λ=1.0）平均记给该回合的每条决策、直接加到优势上；强制升本同上。10M 处停了，强度没动（D-20261124-17）。
- ``ratchet_f30_lr30_owned3``（``data/baseline_ratchet_f30_lr30_owned3.json``）：直接记分第三版——owned 口径加计价
  （法术记分价值 10、每金币折 1 强度、手牌折扣 0.5）+ 按曲线强制升本（D-20261124-18）。10M 处按预注册规则停了：
  训练世界里的强度没有动、熵从 0.40 涨到 0.65（D-20261124-18 的结果）。
- ``ratchet_pace1e4_s2mg``（``data/baseline_ratchet_pace1e4_s2mg.json``，已停用）：人类节奏第二阶段——``ratchet_pace1_lr30_e4`` +
  换位去抖守卫 + t9 及以前的对手换成人类中位数（``data/pace_stage2_base.json``）；从 D-20261124-22 在 30M 处的快照续训（D-20261124-23）。
- ``ratchet_pace1_lr30_e0``（``data/baseline_ratchet_pace1_lr30_e0.json``，跑满 60M，两条预注册的读法都成立）：同上，只把熵系数取 0——
  late 阶梯 L50 0.3746 → 0.4748，每局换位 18.17、熵 0.508；拿掉熵奖励之后不再失控，但换位还是从 3 涨到 18（D-20261124-24）。
- ``ratchet_pace1_vtg_cont``（``data/baseline_ratchet_pace1_vtg_cont.json``，跑 120M 中）：同上，从 D-20261124-26 的 60M 处
  带着 trainer 状态续跑 120M，只把学习率退火所用的步数拉长到 435（D-20261128-01）。
- ``ratchet_pace1_vtg_cont_lr30``（``data/baseline_ratchet_pace1_vtg_cont_lr30.json``）：与 ``ratchet_pace1_vtg_cont`` 同一个起点、
  同一份配方，只把基准学习率从 1e-5 提到 3e-5（D-20261128-02）——问慢的这一段是不是位移限速。
- ``ratchet_pace1_vtg``（``data/baseline_ratchet_pace1_vtg.json``，跑满 60M 中）：同上，把 trunk 让给策略——
  ``--value-trunk-grad 1.5e-5``（价值项流回 trunk 的梯度乘 1.5e-5，策略占 trunk 梯度的 74%）+ 学习率 1e-5
  （策略拿到 trunk 之后同样一个 lr 的步子大两个数量级）+ 不许换位 + ``--accum-iters 4``（D-20261124-25 的事实、
  D-20261124-26 的预注册）。
- ``ratchet_pace1_lr30``（``data/baseline_ratchet_pace1_lr30.json``）：人类节奏第一阶段——按人类节奏强制升本
  （``2:2,4:3,6:4,8:5,10:6``），对手表换成 ``data/pace_stage1_base.json``（起点权重在这条曲线下的回合末强度中位数 ×
  0.8 / 1.15，固定、不随 learner 更新、不带棘轮），奖励只有终局名次，学习率 3e-5（D-20261124-20）。
- ``ratchet_pace1_lr30_e4``（``data/baseline_ratchet_pace1_lr30_e4.json``）：同上，只把熵系数从 1e-3 降到 1e-4——
  100M 的长块（D-20261124-21）里熵 0.45 → 1.09，全是换位（D-20261124-22）。
- ``human_shape_lr30``（``data/baseline_human_shape_lr30.json``）：人类形状的世界。跑满 30M，不采纳（D-20261124-14 的结果）。

派生规则是**机械的**：拿 SOTA 清单的 ``recipe.command``，按变体的 :data:`DIFF_TREADMILL` / :data:`DIFF_FIXED`
逐项改、加，其余 token 原样保留；环境变量去掉 legacy 封顶的三个变量（它们与目标强度模式互斥），其余不变。
所以清单与 SOTA 配方的差别就是 ``diff_from_sota`` 里那几行，不用逐 token 对。

用法::

  python scripts/build_relative_manifest.py                          # 写出 treadmill 清单
  python scripts/build_relative_manifest.py --variant fixed          # 写出 fixed 清单
  python scripts/build_relative_manifest.py --variant ratchet10_floor30   # 写出 ratchet10_floor30 清单（现行）
  python scripts/build_relative_manifest.py --variant fixed --check  # 用同一套规则重算，要求与已有文件逐项相等
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import Any, Dict, List, Optional, Sequence

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from scripts.baseline import parse_command, sha256_of  # noqa: E402

SOTA_MANIFEST = "data/baseline_sota.json"
CREATED = "2026-11-24"

#: 对 SOTA 命令的改动：``flag -> {"new": [值…], "why": 理由}``；``new=None`` 表示删掉这个参数。
#: 顺序即写进 ``diff_from_sota`` 的顺序；新增参数追加在命令末尾。
DIFF_TREADMILL: Dict[str, Dict[str, Any]] = {
    # ── 预算：一个 stage = 100M decisions ─────────────────────────────────────────
    "--stop-at-decisions": {"new": ["100000000"], "why": "stage 预算 100M decisions（块级可覆盖）"},
    "--minutes": {"new": ["1440"], "why": "兜底时长 24 h：按 SOTA 的 2,732 decisions/s 约 10.2 h，留 2.3 倍余量"},
    "--iterations": {"new": ["20000"], "why": "iteration 上限抬高到不构成约束（100M 约 2,600 个 iteration）"},
    "--max-updates": {"new": ["2200"],
                      "why": "学习率按 iteration 线性退火到 lr_min_ratio（0.5）：设成计划的 iteration 数，"
                             "stage 末正好退到 1.5e-6；SOTA 的 20000 在 100M 里只退 6%。相对世界里每局约 240 个"
                             "决策（1M 冒烟实测 4.6 万/iteration），100M 约 2,170 个 iteration，取略小的 2200"},
    "--keep-snapshots": {"new": ["30"],
                         "why": "保留全部快照（每 100 个 iteration 一个），20M / 50M 的点要在训练后评测；"
                                "只影响落盘，不影响学习"},
    # ── 相对对手世界 ───────────────────────────────────────────────────────────
    "--human-board-split": {"new": ["train,calibration"],
                            "why": "训练只用 train / calibration 的盘面；evaluation 留给判定面板"},
    "--human-board-strength-table": {"new": ["data/relative_world_init_table.json"],
                                     "why": "目标强度模式（跑步机）：初值取 SOTA 面板的回合末强度中位数，"
                                            "之后每个 iteration 用 learner 自己的 batch 更新；与 legacy 封顶互斥"},
    "--human-board-strength-halflife": {"new": ["10"], "why": "表的指数滑动半衰期（iteration）"},
    "--human-board-strength-max-step": {"new": ["0.1"], "why": "单次更新的相对限幅 ±10%"},
    "--human-board-strength-min-games": {"new": ["50"], "why": "某回合样本局数不足时沿用旧值"},
    "--human-board-strength-pool-iters": {"new": ["4"],
                                           "why": "汇集最近 4 个 iteration 的局再取中位数（192 局/iteration 时"
                                                  "t17 单轮只有约 31 局）；PPO 的 iteration 大小不变"},
    "--human-board-strength-cold-start": {"new": ["4"],
                                          "why": "冷启动：前 4 次更新（窗口填满之前）样本足够的回合直接取训练 batch "
                                                 "的中位数。初值表来自评测面板（贪心策略、2 席 bot），SOTA 在训练世界里 "
                                                 "t12–t16 的回合末强度比它高 30%–50%，靠指数滑动要几十个 iteration 才追上"},
    "--human-board-seat-multipliers": {"new": ["0.7,0.9,1.1,1.3,1.5"],
                                       "why": "5 个人类席的目标强度倍率：2 弱 3 强，均值 1.1"},
    "--human-board-seat-mult-shuffle": {"new": ["1"],
                                        "why": "每个对局随机置换一次倍率的顺序：注入名单固定是座位 3–7，"
                                               "不置换就等于「座位 3 永远最弱、座位 7 永远最强」"},
    "--frozen-seats-use-checkpoint": {"new": ["0"],
                                      "why": "显式写出 as-trained 行为：2 席网络席位由 learner 当前权重驱动，"
                                             "且从第 2 个 iteration 起每回合只按 EndTurn（D-20261124-01）；"
                                             "W1 不改这一项"},
}

#: 固定参考 × 倍率 + 大批量（D-20261124-10）。
DIFF_FIXED: Dict[str, Dict[str, Any]] = {
    # ── 批量：一个 iteration 768 局，只走一步 ───────────────────────────────────
    "--games": {"new": ["768"],
                "why": "一个 iteration 768 局（约 18 万个决策）。配下面的 grad-accum 后每个 iteration 只走一步，"
                       "一步的批量约 768 局，落在度量审计估的临界批量附近（≥ 约 600 局；D-20261124-07），"
                       "是原来的约 80 倍（原来一步 2,048 个决策、约 9.6 局）"},
    "--grad-accum": {"new": ["512"],
                     "why": "不小于一个 iteration 的微批数（约 360 个 512）：每个 iteration 恰好一组、一步，"
                            "梯度是整批的精确均值。不改代码"},
    "--lr": {"new": ["1.2e-5"],
             "why": "原来的 4 倍。Adam 的步长由学习率决定、不随批量放大，所以一个 stage 从约 4.9 万步变成约 540 步后，"
                    "学习率不放大策略就几乎不动：冒烟实测 lr 3e-6 时每步的步后 KL 约 1.2e-4，整段只有约 0.07 nats；"
                    "1.2e-5 时每步约 1.4e-3–3.9e-3，是 target KL 0.02 的 7%–20%，整段约 1–2 nats，"
                    "与旧配方同样数据量下的移动量（约 7.8 nats，大部分是噪声）同量级"},
    "--pipeline": {"new": ["0"],
                   "why": "关掉流水线：一步变大之后，滞后一批数据带来的恢复力（D-20261124-07）也会跟着变大；"
                          "代价是吞吐降约 20%"},
    "--value-warmup-every": {"new": ["1"],
                             "why": "每个 iteration 更新前把 critic 头（rank_head）在本批上重热（基线是每 100 个 iteration）："
                                    "大批量下 trunk 每轮只走一步但方向一致，冒烟里 critic 的 CE 从 1.07 跳到 2.0、"
                                    "7 轮后仍只回到 1.4–1.7（W1 同期是 1.0–1.2）"},
    "--post-step-kl-samples": {"new": ["2048"],
                               "why": "诊断：每次 optimizer.step() 之后算步后 KL（默认 0 不算）。大批量 + 无流水线时"
                                      "逐步的 approx_kl 恒是地板，要靠它看一步走了多远"},
    # ── 预算与学习率调度：一个 stage = 100M decisions ────────────────────────────
    "--stop-at-decisions": {"new": ["100000000"], "why": "stage 预算 100M decisions（块级可覆盖；pilot 用 20M）"},
    "--minutes": {"new": ["1080"], "why": "兜底时长 18 h：按约 2,560 decisions/s 约 11 h，留 1.6 倍余量"},
    "--iterations": {"new": ["20000"], "why": "iteration 上限抬高到不构成约束（100M 约 540 个 iteration）"},
    "--max-updates": {"new": ["560"],
                      "why": "学习率按 iteration 线性退火到 lr_min_ratio（0.5）：设成计划的 iteration 数"
                             "（768 局 × 约 240 个决策 = 18 万/iteration，100M 约 543 个）"},
    "--snapshot-every": {"new": ["20"], "why": "每 20 个 iteration 一个快照（约 3.7M decisions），20M / 50M 的点要评"},
    "--keep-snapshots": {"new": ["40"], "why": "保留全部快照（100M 约 27 个）；只影响落盘，不影响学习"},
    # ── 固定参考 × 倍率 ────────────────────────────────────────────────────────
    "--human-board-split": {"new": ["train,calibration"],
                            "why": "训练只用 train / calibration 的盘面；evaluation 留给判定面板"},
    "--human-board-strength-table": {"new": ["data/relative_world_floor_cap115.json"],
                                     "why": "固定参考表：旧封顶世界里人类席注入后强度的中位数"
                                            "（scripts/build_strength_floor.py）。与 legacy 封顶互斥"},
    "--human-board-strength-halflife": {"new": ["0"],
                                        "why": "表固定，不随 learner 更新：纯跑步机的目标取 learner 自己的中位数，"
                                               "在均衡点上对整体水平中性（W1 的结果，D-20261124-05）"},
    "--human-board-strength-max-step": {"new": ["0.1"], "why": "固定表时不生效（保留给跟随模式）"},
    "--human-board-strength-min-games": {"new": ["50"], "why": "固定表时只影响监控统计的样本门槛"},
    "--human-board-strength-pool-iters": {"new": ["4"], "why": "固定表时只影响监控统计的汇集窗口"},
    "--human-board-strength-cold-start": {"new": ["0"], "why": "固定表不需要冷启动"},
    "--human-board-seat-multipliers": {"new": ["0.7,0.9,1.1,1.3,1.5"],
                                       "why": "5 个人类席的目标强度是参考表的 0.7–1.5 倍（2 弱 3 强，均值 1.1）："
                                              "变强一定有回报，到 1.5 倍之前没有天花板"},
    "--human-board-seat-mult-shuffle": {"new": ["1"],
                                        "why": "每个对局随机置换一次倍率的顺序：注入名单固定是座位 3–7，"
                                               "不置换就等于「座位 3 永远最弱、座位 7 永远最强」"},
    "--frozen-seats-use-checkpoint": {"new": ["0"],
                                      "why": "显式写出 as-trained 行为：2 席网络席位由 learner 当前权重驱动，"
                                             "且从第 2 个 iteration 起每回合只按 EndTurn（D-20261124-01）；"
                                             "本配方不改这一项"},
}

#: 棘轮变体 = fixed 的全部改动 + 棘轮（参考表在基准表与人类强度表之间按对数插值，s 只升不降）。
DIFF_RATCHET: Dict[str, Dict[str, Any]] = {
    **DIFF_FIXED,
    "--human-board-ratchet-table": {
        "new": ["data/human_reference_p50.json"],
        "why": "棘轮：参考表 = 基准表^(1−s) × 人类表^s（逐回合、对数插值）。s=0 与固定参考逐位相同，"
               "s=1 是每个回合都取人类高手（10k+ MMR）回合末战团强度的中位数。目标是让强度逼近人类高手："
               "固定参考表的后期上限太低（t14 最强席位 2,327，人类中位数 21,136），learner 很快就没有压力"},
    "--human-board-ratchet-every": {"new": ["20"], "why": "棘轮的判定窗口：20 个 iteration（约 330 万个决策）"},
    "--human-board-ratchet-rank": {"new": ["4.0"],
                                   "why": "上调门槛：窗口内 learner 的平均终局名次（8 席）不高于 4.0。"
                                          "2 席网络席位是空壳（不买东西，平均只活约 10 个回合），通常排在 learner 后面，"
                                          "所以 4.0 大致是在 6 个真实席位里排第 4——平均压过 5 个注入席位里的 2 个"},
    "--human-board-ratchet-step": {"new": ["0.05"], "why": "每次上调 s 加 0.05：t14 的参考强度乘 13.6^0.05 ≈ 1.14，t12 乘 1.07"},
    "--human-board-ratchet-max-s": {"new": ["1.0"], "why": "s 的上限：人类强度"},
}

#: ratchet10 = ratchet 的全部改动，只把判定窗口从 20 轮缩到 10 轮。
DIFF_RATCHET10: Dict[str, Dict[str, Any]] = {
    **DIFF_RATCHET,
    "--human-board-ratchet-every": {
        "new": ["10"],
        "why": "棘轮的判定窗口：10 个 iteration（7,680 局，平均名次的标准误约 0.026）。ratchet 用 20 轮；"
               "从 58M 的快照起 learner 在基准世界（s=0）里的名次是 3.85 ± 0.02，离阈值 4.0 有余量，"
               "窗口 20 轮会让它在已经能通过的强度上多等 20 轮；窗口缩短的代价只是判定更吵一点"
               "（误判一次 = 多走一小步 0.05，t14 的参考强度乘 1.14）"},
}

#: ``ratchet10_floor30`` = ratchet10 + ``s`` 的下限 0.30（棘轮 stage 中途的干预，D-20261124-11）。
DIFF_RATCHET10_F30: Dict[str, Dict[str, Any]] = {
    **DIFF_RATCHET10,
    "--human-board-ratchet-min-s": {
        "new": ["0.30"],
        "why": "s 的下限 0.30：续训时落盘的 s（0.15）低于它就抬上去。名次门槛对对手强度不敏感（对手参考表从基准表抬到"
               "人类中位数，训练世界里的平均名次只差 0.18），棘轮停在 0.15——那里 3 级战团打磨一下就够。"
               "0.30 时最弱的注入席位（0.7 倍）在 t12 / t14 比 learner 当时的强度中位数高约 9% / 19%，"
               "次弱席位（0.9 倍）高约 40% / 53%：再往上要升本才够得着；而 s ≥ 0.35 之后胜率 ≤ 1.3%、"
               "活过 t15 ≤ 12%，奖励对「更强一点」的区分度开始消失"},
}

#: ``ratchet_f30_lr40`` = ratchet10_floor30 + 学习率 4e-5、按块长设的退火（D-20261124-12）。
#: 大批量线上每步的步后 KL 只有 3e-5–9e-5（与学习率的平方成正比），74M decisions 累计 0.028 nats：策略几乎没动。
#: 从一个快照以 fresh optimizer 起新块时用这份清单。
DIFF_RATCHET_F30_LR40: Dict[str, Dict[str, Any]] = {
    **DIFF_RATCHET10_F30,
    "--lr": {
        "new": ["4e-5"],
        "why": "原来的 3.3 倍。大批量线（lr 1.2e-5，退火到 7.3e-6 之后）每步的步后 KL 只有 3e-5–9e-5，"
               "pilot 的 20M 到棘轮 stage 的 74M decisions 累计 0.028 nats，而且每步在变小；"
               "KL 与学习率的平方成正比（系数约 540），4e-5 对应稳态约 9e-4 一步"},
    "--max-updates": {
        "new": ["180"],
        "why": "学习率按 iteration 线性退火到 lr_min_ratio（0.5）：设成这个块的 iteration 数"
               "（30M decisions，约 18 万一个 iteration）"},
}

#: ``ratchet_f30_lr30``：同上，学习率 3e-5。lr 4e-5 的冒烟（D-20261124-12）头三步的步后 KL 是 6.0e-3 / 1.5e-2 / 7.6e-3，
#: critic 重热后的 CE 1.12–1.14（稳定时 1.05–1.09），熵三轮掉 0.016——偏热；块用 3e-5。
DIFF_RATCHET_F30_LR30: Dict[str, Dict[str, Any]] = {
    **DIFF_RATCHET10_F30,
    "--lr": {
        "new": ["3e-5"],
        "why": "原来的 2.5 倍。大批量线（lr 1.2e-5，退火到 7.3e-6 之后）每步的步后 KL 只有 3e-5–9e-5，"
               "74M decisions 累计 0.028 nats；KL 与学习率的平方成正比。4e-5 的冒烟头三步是 6.0e-3 / 1.5e-2 / 7.6e-3、"
               "critic 重热后 CE 1.12–1.14，偏热，所以块用 3e-5"},
    "--max-updates": {
        "new": ["180"],
        "why": "学习率按 iteration 线性退火到 lr_min_ratio（0.5）：设成这个块的 iteration 数"
               "（30M decisions，约 18 万一个 iteration）"},
}

#: ``human_shape_lr30``（D-20261124-14）：训练世界的形状直接取人类曲线。基准表 = 人类表 × 0.6，棘轮的上端 = 人类表，
#: 所以参考表 = 人类表 × 0.6^(1−s)（s 从 0 走到 1，倍数从 0.6 走到 1）；席位倍率围绕基准表 0.5–1.3；
#: 注入前先清掉席位待定的选择（t6、t9 的注入才进得去）；学习率 3e-5、按块长退火。
#: 与 ratchet_f30_lr30 的差别：基准表、席位倍率、去掉 s 的下限（它只在 ``DIFF_RATCHET10_F30`` 里加过，
#: 不在 SOTA 的命令里，所以是「不加」而不是「删掉」）、加 --human-board-resolve-pending。
DIFF_HUMAN_SHAPE_LR30: Dict[str, Dict[str, Any]] = {
    **{k: v for k, v in DIFF_RATCHET10_F30.items() if k != "--human-board-ratchet-min-s"},
    "--human-board-strength-table": {
        "new": ["data/human_shape_base_l60.json"],
        "why": "基准表换成人类形状：人类强度表 × 0.6（scripts/build_human_shape_table.py）。旧的基准表是旧封顶世界里对手的"
               "实际强度，t8 比人类中位数高、t10 以后远低于人类中位数，形状与目标不一致；对数插值的棘轮只能一点一点把它"
               "拉向人类。ℓ0 = 0.6 取自修正口径下 learner 的 L50 约 0.55（7 席均匀）：席位倍率的均值是 0.9，"
               "平均席位 ≈ 0.54 × 人类，learner 开局在真实席位的中间"},
    "--human-board-seat-multipliers": {
        "new": ["0.5,0.7,0.9,1.1,1.3"],
        "why": "席位倍率围绕基准表 0.5–1.3（均值 0.9）：最弱席位 0.3 × 人类、最强 0.78 × 人类。早期回合（t3–t9）比现行世界"
               "松（learner 已经能赢），t11 起每个席位都远强于它——压力落在它最缺的地方"},
    "--human-board-resolve-pending": {
        "new": ["3"],
        "why": "注入前先清掉席位待定的选择（D-20261124-13）：t6 与 t9 的注入从 0% 到接近 100%。不开的话对手在 t9 带着"
               "t8 的战团打，人类曲线在 t9 的翻倍从来没有加上过（修正口径下 SOTA 的 L50 从 0.63 降到 0.54）"},
    "--lr": dict(DIFF_RATCHET_F30_LR30["--lr"]),
    "--max-updates": dict(DIFF_RATCHET_F30_LR30["--max-updates"]),
}

#: ``ratchet_f30_lr30_shape``（D-20261124-15）：与 ratchet_f30_lr30（D-20261124-12 的块）只差势函数塑形——
#: 每个决策加 λ·(Σ' − Σ)（战团强度 Σ(攻+血) 的差），只开强度项、不开升本项。对照就是 D-20261124-12 那一块：
#: 同起点、同世界、同学习率、同 seed。
DIFF_RATCHET_F30_LR30_SHAPE: Dict[str, Dict[str, Any]] = {
    **DIFF_RATCHET_F30_LR30,
    "--shaping-coef": {
        "new": ["5e-4"],
        "why": "势函数塑形 λ：learner 每个决策加 λ·(Φ(s') − Φ(s))，Φ = Σ(攻+血)（升本项关）。D-20261124-12 的结论是"
               "「策略在动、升本在涨、强度不变」；what-if 探针（D-20261124-15）显示把战团人为放大就能换来名次。"
               "终局名次对「买哪个随从」几乎没有信用，这一项把「战团变强」变成每个决策都能拿到的奖励。"
               "本配方的 critic 是名次交叉熵（只拿真实名次训练），不会去拟合 −λ·Σ，所以塑形项在优势里不会被抵消："
               "一个决策带来的强度增量在它自己的优势里净权重是 1 − 0.995^(到局末的步数)，越早变强权重越大。"
               "量级：+100 强度 = +0.05，末局项 −λ·Σ_T（Σ_T = 780 时 −0.39），名次效用的全距是 2"},
    "--shaping-w-tier": {"new": ["0.0"], "why": "升本项关掉：目标只有战团强度，不直接奖励酒馆等级"},
    "--human-board-ratchet-max-s": {
        "new": ["0.30"],
        "why": "世界固定在 s = 0.30：对照臂（D-20261124-12）里棘轮没有动过（名次一直在 4.0 以上），"
               "把上限也设成 0.30 之后塑形臂的世界与对照逐轮相同，唯一变量是塑形"},
}
SHAPE_COEF_NOTE = ("λ 的取值：名义公式下塑形整局望远镜求和为 0、不改变回报；但本配方的 critic 是名次交叉熵"
                   "（输出名次分布，值域 [-1, 1]），不会去拟合 −λ·Σ，所以塑形项在优势里不会被抵消："
                   "一个决策带来的强度增量在它自己的优势里权重是 1，末局的 −λ·Σ_T 以 λ_gae^(T−t) 的权重进入，"
                   "净权重 1 − 0.995^(T−t)——越早变强权重越大。量级：+100 强度 = +100λ；Σ_T = 780 时末局项 = −780λ。")

#: ``ratchet_f30_lr30_direct``（D-20261124-15 修订）：塑形臂的第二版，在 ratchet_f30_lr30_shape 之上只改口径与记分方式。
#: 第一版的冒烟没有通过：优势标准差 0.40–0.64（对照 0.21）。原因是塑形项进了回报、由 GAE 累加，优势里的塑形部分
#: 是「折扣后的未来强度 − 当前强度」——几乎与当前动作无关，只添方差，归一化之后还把名次信号稀释了一半。
#: 第二版：Φ 取「拥有的强度」（战团 + 手牌里的随从，买进手牌当场计入），只把同一回合内相邻两次决策之间的变化
#: 记给前一条决策（跨回合的那一笔隔着战斗，丢弃），不进 GAE，建批时逐决策加到名次优势上，不设局末项。
DIFF_RATCHET_F30_LR30_DIRECT: Dict[str, Dict[str, Any]] = {
    **DIFF_RATCHET_F30_LR30_SHAPE,
    "--shaping-mode": {
        "new": ["owned"],
        "why": "Φ = 战团 + 手牌里随从的 Σ(攻+血)：买随从、发现随从当场计入，这些动作才有直接的信号"
               "（sigma 口径下只有打出时才计，买这一步拿不到信用）"},
    "--shaping-credit": {
        "new": ["direct"],
        "why": "直接记分：第一版（return，进回报由 GAE 累加）的冒烟里优势标准差 0.40–0.64，对照 0.21——"
               "优势里的塑形部分是「折扣后的未来强度 − 当前强度」，几乎与动作无关。直接记分只记同一回合内相邻两次"
               "决策之间的变化（跨回合隔着战斗的那一笔丢弃），不进 GAE，逐决策加到名次优势上；一个决策的信用 = "
               "λ × 它自己造成的强度变化（+100 强度 = +0.05），没有局末项"},
}

#: 升本曲线（D-20261124-16）：到了这一回合、酒馆还没到这一本，就按曲线强制升本。
TURN_CURVE = "6:3,8:4,10:5,12:6"

#: ``ratchet_f30_lr30_owned3``（D-20261124-18）：直接记分第三版 = 第二版（owned + direct，D-20261124-15）
# + 按曲线强制升本 + owned 口径里的计价（法术记分价值 10、每金币折 1 强度、手牌折扣 0.5）。
# 依据：逐决策的即时信用是今晚唯一在几步之内就改了行为的信号（7 步 Refresh −25%、Move −73%、买随从 +18%），
# 它坏在偏袒：零信用的升本被排挤（现在走规则）、法术的信用晚一步（现在买的时候记分）、卖出挨罚 / 刷新不花钱（现在给金币计价）；
# 回合层的信用（level、残差）两块都跑出了「10M 强度不动」——太噪，优势的符号不一致，Adam 的步子就小。
DIFF_RATCHET_F30_LR30_OWNED3: Dict[str, Dict[str, Any]] = {
    **DIFF_RATCHET_F30_LR30_DIRECT,
    "--forced-upgrade": {
        "new": ["1"],
        "why": "按曲线强制升本：到了曲线上的回合、酒馆还没到那一本，买得起升级时只允许升级（D-20261124-16）。"
               "直接记分第二版里升本被零信用排挤（2.34 → 1.49）；升本这件回报延迟的事交给规则"},
    "--forced-upgrade-max-tier": {"new": ["6"], "why": "曲线的最高一档是 6 本（t12 起）"},
    "--shaping-hand-spell-value": {
        "new": ["10"],
        "why": "owned 口径里手牌法术的记分价值：买法术当场 +10，打出时记「实际增量 − 10」，合计仍是实际增量。"
               "不给的话法术的信用比随从晚一步——第二版里法术 22 → 14.5、每局多买的随从全是 1–2 本。"
               "10 是诊断里每次打出法术给战团带来的平均强度量级（Play 的平均增量 +5.2，其中随从打出在 owned 口径下是 0）"},
    "--shaping-gold-value": {
        "new": ["1"],
        "why": "每金币折 1 强度：买一张随从的信用 = 手牌折扣 × 属性和 − 价格（商店里随从都是 3 金币）。"
               "非金色随从的属性和中位数是 8 / 12 / 16 / 16 / 22 / 24（1–6 本），折扣 0.5 下买进手牌是 "
               "+1 / +3 / +5 / +5 / +8 / +9，打出再记 +4 / +6 / +8 / +8 / +11 / +12；法术买 +2、打出记「实际增量 − 5」；"
               "刷新 −1、英雄技能 −2（纯花金币）；卖出 +3 − 属性和——小随从略负、大牌很负。"
               "不取 2：那样 1–2 本的随从与法术在买的时候就成了负的，前五个回合什么都不想买。"
               "回合末没花掉的金币不扣（跨回合的那一笔不记）"},
    "--shaping-hand-factor": {
        "new": ["0.5"],
        "why": "手牌折扣 0.5：买进手牌只拿一半信用，打上场 / 打出去拿另一半。不打折的话买进手牌就拿满了信用，"
               "打出是 0、卖出是负——策略会囤在手里、不换牌"},
}


#: 人类节奏的升本曲线（D-20261124-19 / -20）：人类 10k+ 玩家众数是 t2 二本、t4 三本、t6 四本、t8 五本、t10 六本。
PACE_CURVE = "2:2,4:3,6:4,8:5,10:6"

#: ``ratchet_pace1_lr30``（D-20261124-20）：人类节奏第一阶段。固定参考 × 倍率的世界（DIFF_FIXED，不带棘轮），
#: 基准表换成起点权重在人类节奏曲线下的剖面 × (0.8, 1.15)，升本按人类节奏走规则，奖励只有终局名次，学习率 3e-5。
DIFF_PACE1_LR30: Dict[str, Dict[str, Any]] = {
    **DIFF_FIXED,
    "--lr": dict(DIFF_RATCHET_F30_LR30["--lr"]),
    "--max-updates": dict(DIFF_RATCHET_F30_LR30["--max-updates"]),
    "--human-board-strength-table": {
        "new": ["data/pace_stage1_base.json"],
        "why": "基准表换成人类节奏第一阶段的表（scripts/build_pace_table.py）：起点权重 step_000461 在人类节奏曲线下、"
               "现行对手表的世界里 768 局的回合末强度中位数，t9 及以前 × 0.8（大多能活到 t10：活到 t10 / t12 的局 76% / 44%，"
               "现行表下是 39% / 14%），t10 起 × 1.15（晚期的战斗有争夺）。表固定、不随 learner 更新，也不带棘轮——"
               "棘轮的下限 0.30 × 人类表在 t13 以后是 2,800 / 6,300，比 learner 的 1,050 / 1,400 高好几倍，一上来就把晚期筛没了",
    },
    "--forced-upgrade": {
        "new": ["1"],
        "why": "按人类节奏曲线强制升本（D-20261124-16 的守卫，换一条曲线）：人类 10k+ 的强度集中在五、六本的随从上"
               "（t10–t14 出场最多的 10 张里 9 张是五、六本；D-20261124-19），learner 停在三本，这些牌根本不在它的商店里。"
               "之前那条曲线（6:3,8:4,10:5,12:6）比人类慢两回合，六本要到 t12 才上、那时只剩两三成的局活着",
    },
    "--forced-upgrade-max-tier": {"new": ["6"], "why": "曲线的最高一档是 6 本（t10 起）；到了之后交给策略"},
}

#: ``ratchet_pace1_lr30_e4``（D-20261124-22）：D-20261124-21 的清单只把熵系数从 1e-3 降到 1e-4。
#: 依据：100M 的长块（runs/pace1_100m）里熵从 0.45 一路涨到 1.09，全是换位——每局 Move 13.7 → 59.6 次（60M 处），每局决策 131 → 336。
#: Move 段有 49 个动作、没有任何后果：策略梯度在它们上面是零均值噪声，熵奖励没有对手，就把概率一点点挪过去。
#: 对照块（学习率 3e-5、同一个熵系数）在 iters 140–180 也有过一波（0.44 → 0.56），靠撞上「每回合 40 个动作」的上限被名次信号压回去；
#: 第一阶段的对手表偏松，压不回去。Adam 的步长 ≈ lr × 熵项 / 梯度的均方根，熵系数降一个数量级，漂移的压力也就小一个数量级。
DIFF_PACE1_LR30_E4: Dict[str, Dict[str, Any]] = {
    **DIFF_PACE1_LR30,
    "--entropy-coef": {
        "new": ["1e-4"],
        "why": "原来的 1/10。100M 的长块（D-20261124-21）里熵 0.45 → 1.09、每局 Move 13.7 → 59.6 次（60M 处），"
               "预注册的「熵 > 0.80 就停」在 iteration 450 前后就该触发：Move 没有任何后果，熵奖励在它上面没有对手",
    },
}

#: ``ratchet_pace1e4_s2mg``（D-20261124-23）：人类节奏第二阶段 = ``ratchet_pace1_lr30_e4`` 的清单 + 两处改动：
#: (1) 换位去抖守卫（``--move-guard 1``）：Move 段是熵奖励的出口——100M 的两个长块（D-20261124-21 / -22）里每局 Move 13.7 → 232 / 312，
#:   熵系数降到 1e-4 只把它延后、变成波；(2) t9 及以前的对手换成人类中位数（``data/pace_stage2_base.json``）：
#:   第一阶段的块里 learner 在 t9–t12 多活了 8–12 个百分点，早期的对手却从没逼过它，按人类节奏升本的它在修正口径的 L1 阶梯上
#:   t8–t9 就被筛掉（L50 0.24–0.29，对照 0.54）。t10 起不变。起点是 D-20261124-22 在 30M 处的快照（权重 + trainer 状态）。
DIFF_PACE1E4_S2MG: Dict[str, Dict[str, Any]] = {
    **DIFF_PACE1_LR30_E4,
    "--human-board-strength-table": {
        "new": ["data/pace_stage2_base.json"],
        "why": "第二阶段的基准表（scripts/build_pace_table.py --variant stage2）：t9 及以前 = 人类中位数 × 1.0，t10 起 = 第一阶段的表。"
               "D-20261124-22 在 30M 处的权重在这个世界里活到 t10 / t12 的局 68% / 38%（第一阶段的表里 86% / 57%）——"
               "早期终于有了压力，晚期还留着可以学的回合。这样第二阶段的尺子就是修正口径的 7 席人类阶梯本身",
    },
    "--move-guard": {
        "new": ["1"],
        "why": "换位去抖守卫（每回合最多 3 次换位、不许撤销上一步、同一换位最多 2 次）：Move 段有 49 个没有任何后果的动作，"
               "熵奖励在它上面没有对手——100M 的两个长块里每局 Move 13.7 → 232 / 312，回合的 40 个动作被换位吃光。"
               "熵系数降到 1e-4 只把它延后、变成波（D-20261124-22 的结果）。评测这一臂的权重时要透传 "
               "--move-guard 1 --move-cap 3 --move-repeat-limit 2（清单的 ladder.args 里带着）",
    },
}

#: ``ratchet_pace1_lr30_e0``（D-20261124-24）：``ratchet_pace1_lr30`` 的清单只把熵系数取 0（不开换位守卫）。
#: 依据：三个长块里策略都往换位漂——熵系数 1e-3 时一路散掉（D-20261124-21），1e-4 时成波（-22），
#: 1e-4 + 换位守卫（上限 3）时守卫挡住了浪费、没挡住漂移：每局换位 2.4 → 17.0，块末比起点差（-23）。
#: Move 段 49 个动作没有任何后果，策略梯度在它上面是零均值噪声，唯一的净推力就是熵奖励。这一臂把推力拿掉，
#: 同一个世界、同一条曲线、同一个起点跑 60M：换位不再涨 → 熵奖励就是来源；30M 处的进步守到 60M → 长块能累计。
DIFF_PACE1_LR30_E0: Dict[str, Dict[str, Any]] = {
    **DIFF_PACE1_LR30,
    "--entropy-coef": {
        "new": ["0"],
        "why": "熵奖励取 0（原来是 1e-3）。Move 段 49 个动作没有任何后果，熵奖励是策略往换位漂的唯一净推力："
               "D-20261124-21 / -22 / -23 三个长块里每局 Move 13.7 → 232 / 232+ / 17（守卫上限 3 之内用满），"
               "块末都不如自己的最好点或起点",
    },
}

#: ``ratchet_pace1_vtg``（D-20261124-26）：``ratchet_pace1_lr30_e0`` + ``--value-trunk-grad 1.5e-5`` + ``--lr 1e-5``
#: + 换位守卫（上限 0 = 不许换位）+ ``--accum-iters 4``（4 个 iteration 的整批梯度平均之后才走一步 Adam）。
#: 依据（D-20261124-25）：trunk 上价值项的梯度是策略项的 2.4e4–4.6e4 倍，0.0% 的 trunk 参数由策略主导（D-20261124-07
#: 在 SOTA 起点量到 765 倍，之后没有处理）：策略只能通过最后的线性头学习，100M 之后头动了 1–2%、trunk 0.3%。
#: 起点的策略梯度在 trunk 上两半可复现的份额是 0.77（头上只有 0.33）；到 D-20261124-22 的 30M 处两边都 ≈ 0。
#: 价值项流回 trunk 的梯度乘 1.5e-5 之后策略占 trunk 梯度的 74%（逐参数 77.5% 由策略主导）。
#: 只动 trunk 的符号步 KL 是只动头的 200–400 倍，所以学习率降到 1e-5。
DIFF_PACE1_VTG: Dict[str, Dict[str, Any]] = {
    **DIFF_PACE1_LR30_E0,
    "--value-trunk-grad": {
        "new": ["1.5e-5"],
        "why": "价值项的梯度传回 trunk 时乘 1.5e-5（默认 1 = 现状）。trunk 上价值项的梯度是策略项的 2.4e4–4.6e4 倍、"
               "0.0% 的 trunk 参数由策略主导（D-20261124-25）：策略只能通过最后的线性头学习。乘 1.5e-5 之后策略占 trunk "
               "梯度的 74%（逐参数 77.5% 由策略主导），critic 仍占约四分之一。前向逐位不变；critic 的头每个 iteration "
               "仍由 value warmup 单独拟合。trainer.pt 不存这个值，续训时要重新给",
    },
    "--move-guard": {
        "new": ["1"],
        "why": "换位守卫、上限 0（见 --move-cap）：训练与评测都不许换位。D-20261124-24 在 30M 处熵系数已经是 0，"
               "每局换位还是 3.12 → 17.6（熵奖励不是来源）；同一个 30M 的快照不许换位再评一次，名次 6.166 对 6.220"
               "（n=2560，未配对的标准误约 0.06）——learner 的换位没有可测的价值。Move 段 49 个动作没有任何后果："
               "它的样本是策略梯度里的纯噪声（30M 处约占样本的 11%），也是漂移的出口。策略拿到 trunk 之后步子大两个数量级，"
               "这个出口先关上。评测这一臂的权重要透传 --move-guard 1 --move-cap 0（清单的 ladder.args 里带着）；"
               "与不带守卫的阶梯不可比",
    },
    "--move-cap": {
        "new": ["0"],
        "why": "每回合换位的上限取 0：任何回合都不许换位（守卫在采样前把 49 个换位位清 0；只剩 EndTurn 时由守卫结束回合，"
               "记 forced、不进策略损失）",
    },
    "--accum-iters": {
        "new": ["4"],
        "why": "跨 iteration 的梯度累积：4 个 iteration（约 3,000 局）的整批梯度取平均之后才走一步 Adam（60M 约 135 步）。"
               "依据（D-20261124-25）：两半各走一步的可复现份额——不许换位时 768 局分成两半是 −0.66 / −0.53 / +0.54"
               "（三个分法没有一个一致的方向；两半互补的时候纯噪声的读数约是 −0.5，不是 0），3,072 局分成两半是 "
               "+0.80 / +0.63 / +0.75（按回合段：t≤6 0.78–0.86、t7–9 0.63–0.83）。策略拿到 trunk 之后一步是 0.01 nats，"
               "方向得 mostly 是信号。这些批次之间权重不更新，都是在同一个策略下采的。学习率按真实的 Adam 步数退火，"
               "所以 --max-updates 相应改成 135",
    },
    "--max-updates": {
        "new": ["135"],
        "why": "学习率退火到一半所用的步数：accum-iters 4 时按真实的 Adam 步数数，60M 约 135 步（原来是按 iteration 数的 180）",
    },
    "--lr": {
        "new": ["1e-5"],
        "why": "学习率 3e-5 → 1e-5（退火到一半不变）。策略拿到 trunk 之后同样一个 lr 的步子在功能上大两个"
               "数量级（符号步的 KL：只动 trunk 0.10–0.17，只动头 3–4e-4），3e-5 会一步就越过 KL 阈值 0.012。"
               "冒烟时看第 5 轮起的步后 KL：中位在 1e-3–1.2e-2 之间才算接对了；任何一轮超过 3e-2 就把学习率降到 5e-6 重来"
               "（D-20261124-26 的冒烟规则）",
    },
}

#: ``ratchet_pace1_vtg_cont``（D-20261128-01）：D-20261124-26 跑满 60M 之后**带着 trainer 状态续跑** +120M（这条线共 180M），
#: 配方不变，只把学习率退火所用的步数从 135 拉长到 435（135 + 300：每 4 个 iteration 一步、一步约 0.1M decisions）。
#: 不拉长的话，从 trainer.pt 恢复的调度已经走满、学习率停在 5e-6（一半）上不动。
DIFF_PACE1_VTG_CONT: Dict[str, Dict[str, Any]] = {
    **DIFF_PACE1_VTG,
    "--max-updates": {
        "new": ["435"],
        "why": "续跑：学习率退火到一半所用的步数从 135 拉长到 435（已走 135 步，再走 300 步 ≈ 120M decisions）；"
               "基准学习率 1e-5 与已走的步数不变，由 --resume-schedule-updates 在读入 trainer.pt 之后生效",
    },
    "--resume-schedule-updates": {
        "new": ["435"],
        "why": "只在 --trainer-state 非空时有意义：读入 trainer.pt 之后把退火所用的步数换成 435"
               "（scripts/train_entity_sync.py、PPOTrainer.reschedule；默认 0 = 沿用 trainer.pt 里存的调度）",
    },
}

#: ``ratchet_pace1_vtg_cont_lr30``（D-20261128-02）：与 ``ratchet_pace1_vtg_cont`` 同一个起点（D-20261124-26 的 60M 权重 + trainer 状态）、
#: 同一份配方，只把基准学习率从 1e-5 提到 3e-5（退火的形状不变：435 步退到一半，已走 138 步 → 起点 2.52e-5、块末 1.5e-5）。
#: 问的是慢的这一段是不是「位移限速」：慢的阶段每个真实的步的步后 KL 只有 2e-4–1e-3（D-26 的 30M 处：
#: 75 步、中位 6.8e-4、累计 0.124 nats），而进步与累计的步后 KL 成比例（10M → 30M 是 ΔL50 +0.078 / ΔKL 0.055，
#: 30M → 60M 是 +0.059 / 0.041：log2 每 nat 约 1.4）。KL 与学习率的平方成正比：学习率 ×3 就是每一步的 KL ×9。
DIFF_PACE1_VTG_CONT_LR30: Dict[str, Dict[str, Any]] = {
    **DIFF_PACE1_VTG_CONT,
    "--lr": {
        "new": ["3e-5"],
        "why": "基准学习率 1e-5 → 3e-5，其余与续跑逐项相同（退火：435 步退到一半，已走 138 步 → 起点 2.52e-5、块末 1.5e-5）。"
               "慢的阶段每个真实的步的步后 KL 只有 2e-4–1e-3：同样的方向、3 倍的步子。D-20261124-26 起块时把 3e-5 降到 1e-5 "
               "是因为头几步在 3e-5 下一步就会越过 0.012；那几步已经走完，这一臂是从 138 步之后起。"
               "带着 trainer 状态续训时这一个参数本身不生效（见 --resume-lr），带着它只是让回显与真实的学习率一致",
    },
    "--resume-lr": {
        "new": ["3e-5"],
        "why": "只在 --trainer-state 非空时有意义：读入 trainer.pt 之后把基准学习率换成 3e-5（已走的步数、退火的形状、Adam 的状态不变；"
               "scripts/train_entity_sync.py、PPOTrainer.reschedule(base_lr=…)）。续训时优化器里存着原来的基准学习率，"
               "--lr 会被静默忽略——2026-11-28 14:31 第一次起这一臂时就是这样：日志里是 lr 5e-06 → 8.41e-06，起出来的是续跑的副本，"
               "两分钟后停掉（runs/_aborted_contlr30_lr_ignored）",
    },
}

#: ``ratchet_f30_lr30_turn``（D-20261124-16）：回合末强度奖励 + 按曲线强制升本。直接记分那一块（D-20261124-15）
# 的结论是逐决策的即时信用不行：零信用的升本被排挤、法术的信用被推迟、战斗损失不计。这一版把强度信号放到回合这一层
#' （只看回合结束时战团有多强，按同回合的同批局中心化，进 GAE），升本这件「回报延迟、现行的买法下又不划算」的事
#' 交给一条与人类节奏相同的硬规则。
DIFF_RATCHET_F30_LR30_TURN: Dict[str, Dict[str, Any]] = {
    **DIFF_RATCHET_F30_LR30,
    "--turn-strength-mode": {
        "new": ["level"],
        "why": "level = D-20261124-16 第一次启动的口径：回合最后一条决策加 λ×(对数强度 − 同回合的同批局均值)，"
               "进回报与 GAE。跑了 10M 就停了（强度没有动，见 D-20261124-16 的结果）；写在这里是为了那份配方可复现"},
    "--turn-strength-coef": {
        "new": ["0.1"],
        "why": "回合末强度奖励的 λ：每局每个回合的最后一条决策加 λ×(log(1+回合末战团 Σ(攻+血)) − 同回合的同批局均值)，"
               "进回报与 GAE。只看回合结束时战团有多强，不区分回合内是买、是升本还是施法，没有逐决策信用的偏袒。"
               "对照的 2,560 局里同回合的对数强度标准差是 0.38，λ=0.1 时每个回合末的奖励标准差约 0.04，"
               "比人类中位强 50% 的一局从头到尾累计约 +0.28（名次效用的全距是 2）"},
    "--human-board-ratchet-max-s": {
        "new": ["0.30"],
        "why": "世界固定在 s = 0.30：对照臂（D-20261124-12）里棘轮没有动过（名次一直在 4.0 以上），"
               "把上限也设成 0.30 之后这一臂的世界与对照逐轮相同"},
    "--forced-upgrade": {
        "new": ["1"],
        "why": "按曲线强制升本：到了曲线上的回合、酒馆还没到那一本，买得起升级时只允许升级（到点买不起时不许把金币花在别处）。"
               "升本的收益要 2–4 回合之后才兑现，纯 PPO 学不出来；对照的 2,560 局里同一回合酒馆等级高的局回合末强度反而低"
               "（t13：2 本 2,001、3 本 1,639、4 本 1,574）——现行买法下升本不划算，是个两头都要动的局部最优"},
    "--forced-upgrade-max-tier": {
        "new": ["6"],
        "why": "曲线的最高一档是 6 本（t12 起）；到了之后交给策略"},
}

#: 回合末强度项的残差口径的 λ（D-20261124-17）。
TURNR_COEF = "1.0"

#: ``ratchet_f30_lr30_turnr``（D-20261124-17）：残差口径。第一次启动（level、λ=0.1）跑了 10M 强度没有动：
#: 强度项只占优势方差的 3%，而且同回合的强度差大部分是「回合开始时就已经很强」的延续（相邻回合的相关 0.7–0.96）。
#: 这一版在同一回合上回归掉回合开始时的战团，只把残差（这一回合比同龄局多做了多少）记给该回合的每一条决策，
#: 直接加到优势上；λ 提到 1.0：残差的标准差是 0.25（t6–t9）到 0.10（t12 以后），强度项与名次项的优势同量级。
DIFF_RATCHET_F30_LR30_TURNR: Dict[str, Dict[str, Any]] = {
    **{k: v for k, v in DIFF_RATCHET_F30_LR30_TURN.items() if k != "--turn-strength-coef"},
    "--turn-strength-mode": {
        "new": ["residual"],
        "why": "残差口径：同一回合上用整批的 (局, 回合) 段做最小二乘 x_end ~ a + b·x_start，残差乘 λ 之后平均记给"
               "该回合的每一条决策，直接加到优势上（不进回报 / GAE）。回合开始时的战团是给定的，残差里只剩"
               "「这一回合做了什么」和商店的运气；每条决策拿到的信用相同，刷新 / 英雄技能 / 站位不会被零信用排挤；"
               "买进手牌不算、卖出不扣、法术在打出时体现"},
    "--turn-strength-target-std": {
        "new": ["0.25"],
        "why": "每个回合的残差拉到标准差 0.25。log 尺度下同样一笔购买在大战团上占比小：训练世界里残差的标准差是 "
               "0.30–0.45（t1–t3）、0.22–0.28（t5–t9）、0.10–0.16（t10–t14）；不拉平的话强度项几乎全是早期回合的事，"
               "而与人类的差距在 t10 以后。t10 买并打出一个四本随从（+20 对 460）拉平后是 +0.06，一个全战团 +10% 的法术是 +0.15"},
    "--turn-strength-coef": {
        "new": [TURNR_COEF],
        "why": "λ：拉平之后每个回合的强度项标准差都是 0.25，名次项的优势标准差是 0.21——强度项占优势方差的一半多，"
               "第一次启动是 3%。比同龄局多做出 30% 的强度 ≈ 每条决策 +0.3（按该回合的残差标准差折算）"},
}

#: 修正口径的评测阶梯（注入前清掉待定选择）：D-20261124-13 起的主尺子。参照由变体自己给。
HUMAN_LADDER_RP3_ARGS = ("--reference-table data/human_reference_p50.json --reference-factor 1.0 "
                         "--levels 0.125,0.25,0.5,1,2 --human-board-seats 7 --human-board-resolve-pending 3")

#: 评测阶梯：默认沿用清单里的旧封顶阶梯；变体可以用 ``ladder`` 覆盖。
DEFAULT_LADDER_ARGS = "--levels 0.5,1,2,4 --compare runs/eval_v2/d0_ladder/ladder.json"

#: 棘轮变体的评测阶梯：人类参照的 7 席版（D-20261124-11）。
HUMAN_LADDER = {
    "script": "scripts/eval_ladder.py",
    "args": ("--reference-table data/human_reference_p50.json --reference-factor 1.0 "
             "--levels 0.125,0.25,0.5,1,2 --human-board-seats 7 "
             "--compare runs/eval_v2/d0_human7/ladder.json"),
    "reference": ("人类强度表 data/human_reference_p50.json（10k+ MMR 玩家回合末战团强度的中位数）；"
                  "7 席全部注入。5 席版（2 席弱 bot）在 SOTA 上就饱和（L50 0.97），不要用"),
}

#: 两个棘轮变体共用的输入：基准表（下端）与人类强度表（上端）。
_RATCHET_INPUTS = {
    "reference_table": (
        "data/relative_world_floor_cap115.json",
        "固定参考表（基准表）：旧封顶世界里人类席注入后强度的中位数（scripts/build_strength_floor.py 生成）"),
    "human_reference": (
        "data/human_reference_p50.json",
        "人类强度表：10k+ MMR 玩家回合末战团强度的中位数（scripts/build_human_reference.py 生成）；"
        "棘轮的上端"),
}

#: ``ratchet`` 清单第一段启动时 ``--human-board-ratchet-rank`` 的说明文字。那句话写错了（平均名次 4.0 大致是在
#: 6 个真实席位里排第 4，不是第 2；D-20261124-11）。清单要保持那一段启动时的字节，所以只对这个已停用的变体沿用。
LEGACY_WHY_RANK = ("上调门槛：窗口内 learner 的平均终局名次（8 席）不高于 4.0。"
                   "2 席网络席位是空壳，等于在 6 个真实席位里平均排第 2")

#: 变体：输出文件、改动表、新增输入、说明。``treadmill`` 不改 ``--games``（派生时会核对）。
VARIANTS: Dict[str, Dict[str, Any]] = {
    "treadmill": {
        "out": "data/baseline_relative_world.json", "diff": DIFF_TREADMILL,
        "name": "relative_world",
        "new_inputs": {"strength_init_table": (
            "data/relative_world_init_table.json",
            "跑步机的初始目标强度表（scripts/build_strength_init.py 生成）")},
        "summary": ("SOTA 配方 + 相对对手世界：训练时 5 个人类席的目标强度 = 倍率 × learner 近期的回合末强度中位数"
                    "（跑步机），训练盘面只用 train,calibration；PPO 的优化器设置与 iteration 大小（192 局）不变；"
                    "学习率在一个 stage 内线性退火到一半。一个 stage = 100M decisions，从 SOTA 权重以 fresh optimizer 起训"),
        "decision": "docs/DECISIONS.md D-20261123-07（方向）、D-20261124-05（本清单与 W1 的预注册）",
        "status": "已停用：W1 训练到 19M 时对固定对手显著变差（D-20261124-05），保留作记录",
    },
    "ratchet": {
        "out": "data/baseline_ratchet.json", "diff": DIFF_RATCHET,
        "name": "ratchet",
        "new_inputs": dict(_RATCHET_INPUTS),
        "summary": ("固定参考 × 倍率 + 大批量 + 棘轮：与 fixed 相同，另加只升不降的棘轮——人类席的参考表在基准表与"
                    "人类强度表之间按对数插值，s 从 0 起；learner 在训练世界里连续 20 个 iteration 的平均名次不高于 4.0 时 "
                    "s 加 0.05，上限 1.0，永不下调"),
        "decision": "docs/DECISIONS.md D-20261124-10（fixed 的配方与结果）、D-20261124-11（棘轮）",
        "status": "现行：从 fixed 的 stage 快照精确续训",
        "notes": [
            "s = 0 时与 fixed 清单的世界逐位相同（基准表原样拷贝），所以可以从 fixed 的任意快照接着跑",
            "基准表在 t4–t7 已经是人类水平（库里的原始战团），在 t10 以后远低于人类中位数（t14 是 1/13.6）："
            "对数插值让早回合基本不动、晚回合逐步抬向人类",
        ],
    },
    "ratchet10": {
        "out": "data/baseline_ratchet10.json", "diff": DIFF_RATCHET10,
        "name": "ratchet10",
        "new_inputs": dict(_RATCHET_INPUTS),
        "summary": ("固定参考 × 倍率 + 大批量 + 棘轮（判定窗口 10 轮）：与 ratchet 相同，另加只升不降的棘轮——人类席的"
                    "参考表在基准表与人类强度表之间按对数插值，s 从 0 起；learner 在训练世界里连续 10 个 iteration 的"
                    "平均名次不高于 4.0 时 s 加 0.05，上限 1.0，永不下调"),
        "decision": "docs/DECISIONS.md D-20261124-10（fixed 的配方与结果）、D-20261124-11（棘轮与窗口）",
        "status": "现行：ratchet 清单跑了 iteration 361–381（s 一直是 0）之后，从 runs/fr_stage_100m/snapshots/step_000381 精确续训",
        "notes": [
            "s = 0 时与 fixed 清单的世界逐位相同（基准表原样拷贝），所以可以从 fixed 的任意快照接着跑",
            "基准表在 t4–t7 已经是人类水平（库里的原始战团），在 t10 以后远低于人类中位数（t14 是 1/13.6）："
            "对数插值让早回合基本不动、晚回合逐步抬向人类",
            "训练世界里的名次同时是棘轮的判据和监控量：不高于 4.0 就上调，所以它不会像纯跑步机那样停在 4.5 附近",
            "进度不只看名次：learner 的酒馆等级整局卡在 3 级，而人类中位强度从 t8 到 t14 每回合翻一倍。"
            "阶段末要同时报 tier_ge4_ratio / upgrades_per_game_mean（留出集面板）与逐回合强度比值"
            "（scripts/human_gap.py）",
        ],
        "ladder": HUMAN_LADDER,
    },
    "ratchet10_floor30": {
        "out": "data/baseline_ratchet10_floor30.json", "diff": DIFF_RATCHET10_F30,
        "name": "ratchet10_floor30",
        "new_inputs": dict(_RATCHET_INPUTS),
        "summary": ("固定参考 × 倍率 + 大批量 + 棘轮（判定窗口 10 轮，s 的下限 0.30）：与 ratchet10 相同，"
                    "另加下限——续训时 s 至少 0.30，之后 learner 连续 10 个 iteration 的平均名次不高于 4.0 时再上调 0.05，"
                    "上限 1.0，永不下调"),
        "decision": "docs/DECISIONS.md D-20261124-10（fixed 的配方与结果）、D-20261124-11（棘轮、窗口与下限）",
        "status": ("现行：棘轮 stage 的第三段。第一段 ratchet（窗口 20，iteration 361–380）、第二段 ratchet10（窗口 10，"
                   "381–440，s 停在 0.15）之后，从 runs/fr_stage_100m/snapshots/step_000441 精确续训到 100M"),
        "notes": [
            "s = 0 时与 fixed 清单的世界逐位相同（基准表原样拷贝）；s 的下限只在续训或启动时把 s 抬到 0.30，"
            "之后只升不降",
            "训练世界里的名次同时是棘轮的判据和监控量，但它对对手强度不敏感；进度看 7 席人类阶梯与逐回合强度比值",
            "learner 的酒馆等级整局停在 3 级；阶段末要同时报 tier_ge4_ratio / upgrades_per_game_mean 与 scripts/human_gap.py",
        ],
        "ladder": HUMAN_LADDER,
    },
    "ratchet_f30_lr40": {
        "out": "data/baseline_ratchet_f30_lr40.json", "diff": DIFF_RATCHET_F30_LR40,
        "name": "ratchet_f30_lr40",
        "new_inputs": dict(_RATCHET_INPUTS),
        "summary": ("棘轮世界（s 的下限 0.30、判定窗口 10 轮）+ 大批量 + 学习率 4e-5：从一个快照以 fresh optimizer 起新块，"
                    "30M decisions（--max-updates 180，学习率退火到一半）。世界与 ratchet10_floor30 相同，只改学习率与退火长度"),
        "decision": "docs/DECISIONS.md D-20261124-11（棘轮、窗口与下限）、D-20261124-12（学习率）",
        "status": "只跑了 1M 的冒烟：头三步的步后 KL 6.0e-3 / 1.5e-2 / 7.6e-3，critic 重热后 CE 1.12–1.14，偏热；块改用 ratchet_f30_lr30",
        "notes": [
            "从快照的权重起、TS 留空（fresh optimizer）：续训时改 --lr 不生效（优化器与调度器的状态从 trainer.pt 恢复）",
            "进度看 7 席人类阶梯与 scripts/human_gap.py；训练世界里的名次对对手强度不敏感",
        ],
        "ladder": HUMAN_LADDER,
    },
    "ratchet_f30_lr30": {
        "out": "data/baseline_ratchet_f30_lr30.json", "diff": DIFF_RATCHET_F30_LR30,
        "name": "ratchet_f30_lr30",
        "new_inputs": dict(_RATCHET_INPUTS),
        "summary": ("棘轮世界（s 的下限 0.30、判定窗口 10 轮）+ 大批量 + 学习率 3e-5：从一个快照以 fresh optimizer 起新块，"
                    "30M decisions（--max-updates 180，学习率退火到一半）。世界与 ratchet10_floor30 相同，只改学习率与退火长度"),
        "decision": "docs/DECISIONS.md D-20261124-11（棘轮、窗口与下限）、D-20261124-12（学习率）",
        "status": "现行试跑：检验「策略能动的条件下，s = 0.30 的世界会不会把强度推向人类」",
        "notes": [
            "从快照的权重起、TS 留空（fresh optimizer）：续训时改 --lr 不生效（优化器与调度器的状态从 trainer.pt 恢复）",
            "进度看 7 席人类阶梯与 scripts/human_gap.py；训练世界里的名次对对手强度不敏感",
        ],
        "ladder": HUMAN_LADDER,
    },
    "ratchet_f30_lr30_shape": {
        "out": "data/baseline_ratchet_f30_lr30_shape.json", "diff": DIFF_RATCHET_F30_LR30_SHAPE,
        "name": "ratchet_f30_lr30_shape",
        "new_inputs": dict(_RATCHET_INPUTS),
        "summary": ("D-20261124-12 的块（棘轮世界 s 的下限 0.30、学习率 3e-5、fresh optimizer、30M）+ 战团强度的势函数塑形："
                    "learner 每个决策加 λ·(Σ' − Σ)，λ = 见清单，升本项关。单变量 A/B，对照就是 D-20261124-12 那一块"
                    "（同起点 step_000461、同世界（s 固定 0.30）、同学习率、同 seed 220004）"),
        "decision": "docs/DECISIONS.md D-20261124-12（对照）、D-20261124-15（本清单、what-if 探针与预注册）、D-20261030-01（此前关掉塑形的决定）",
        "status": "已停用：只跑了 1M 的冒烟，没有通过（优势标准差 0.40–0.64，预注册的上限 0.42），没有起块；"
                  "由 ratchet_f30_lr30_direct 接替（D-20261124-15 修订）",
        "notes": [
            "从快照的权重起、TS 留空（fresh optimizer）：续训时改 --lr 不生效",
            "进度看修正口径的 7 席人类阶梯（--human-board-resolve-pending 3）与 scripts/human_gap.py；"
            "对照是 lr30 那一块的终点 runs/eval_v2/lr30_final_human7_rp3/",
        ],
        "ladder": {
            "script": "scripts/eval_ladder.py",
            "args": (HUMAN_LADDER_RP3_ARGS + " --compare runs/eval_v2/lr30_final_human7_rp3/ladder.json"),
            "reference": ("修正口径的 7 席人类阶梯：参照是对照臂（D-20261124-12 的块）的终点；"
                          "SOTA 在同一口径下是 runs/eval_v2/d0_human7_rp3/（L50 0.536）"),
        },
    },
    "ratchet_f30_lr30_direct": {
        "out": "data/baseline_ratchet_f30_lr30_direct.json", "diff": DIFF_RATCHET_F30_LR30_DIRECT,
        "name": "ratchet_f30_lr30_direct",
        "new_inputs": dict(_RATCHET_INPUTS),
        "summary": ("D-20261124-12 的块（棘轮世界 s 固定 0.30、学习率 3e-5、fresh optimizer、30M）+ 战团强度的直接记分："
                    "Φ = 战团 + 手牌里随从的 Σ(攻+血)，learner 每个决策的信用 = λ × 它在同一回合内造成的 Φ 变化"
                    "（λ = 见清单，升本项关），不进 GAE，逐决策加到名次优势上。单变量 A/B，对照就是 D-20261124-12 那一块"
                    "（同起点 step_000461、同世界、同学习率、同 seed 220004）"),
        "decision": ("docs/DECISIONS.md D-20261124-12（对照）、D-20261124-15（what-if、第一版与修订）、"
                     "D-20261030-01（此前关掉塑形的决定）"),
        "status": "已停用：跑满 30M（runs/direct_30m），不采纳——强度比值 0.128 → 0.109、L50 0.542 → 0.483："
                  "零信用的升本被排挤、法术的信用被推迟、战斗损失不计（D-20261124-15 的结果）；由 ratchet_f30_lr30_turn 接替",
        "notes": [
            "从快照的权重起、TS 留空（fresh optimizer）：续训时改 --lr 不生效",
            "进度看修正口径的 7 席人类阶梯（--human-board-resolve-pending 3）与 scripts/human_gap.py；"
            "对照是 lr30 那一块的终点 runs/eval_v2/lr30_final_human7_rp3/",
            "第一版（ratchet_f30_lr30_shape：塑形进回报、由 GAE 累加）的冒烟优势标准差 0.40–0.64，对照 0.21："
            "优势里的塑形部分几乎与动作无关。这一版不进 GAE，优势标准差应与对照相当",
        ],
        "ladder": {
            "script": "scripts/eval_ladder.py",
            "args": (HUMAN_LADDER_RP3_ARGS + " --compare runs/eval_v2/lr30_final_human7_rp3/ladder.json"),
            "reference": ("修正口径的 7 席人类阶梯：参照是对照臂（D-20261124-12 的块）的终点；"
                          "SOTA 在同一口径下是 runs/eval_v2/d0_human7_rp3/（L50 0.536）"),
        },
    },
    "ratchet_f30_lr30_turn": {
        "out": "data/baseline_ratchet_f30_lr30_turn.json", "diff": DIFF_RATCHET_F30_LR30_TURN,
        "name": "ratchet_f30_lr30_turn",
        "new_inputs": dict(_RATCHET_INPUTS),
        "env_set": {
            "HSBRSIM_FORCE_UPGRADE": ("1", "--forced-upgrade 1；评测这一臂的权重时带 --manifest 本清单（D-20261124-16）"),
            "HSBRSIM_FORCE_UPGRADE_CURVE": (TURN_CURVE, "升本曲线（回合:酒馆等级）：t6 起 3 本、t8 起 4 本、t10 起 5 本、t12 起 6 本"),
            "HSBRSIM_FORCE_UPGRADE_MAX_TIER": ("6", "--forced-upgrade-max-tier 6；给了曲线时守卫的上限取曲线的最高一档"),
        },
        "summary": ("D-20261124-12 的块（棘轮世界 s 固定 0.30、学习率 3e-5、fresh optimizer、30M）+ 回合末强度奖励"
                    "（λ = 见清单：每局每个回合的最后一条决策加 λ×(log(1+回合末战团 Σ(攻+血)) − 同回合的同批局均值)，"
                    "进回报与 GAE）+ 按曲线强制升本（6:3,8:4,10:5,12:6，训练与评测同源）。"
                    "升本走规则、回合内怎么买走 RL。对照是 D-20261124-12 那一块的终点（同起点 step_000461、同世界、同学习率）"),
        "decision": ("docs/DECISIONS.md D-20261124-12（对照）、D-20261124-15（直接记分的结果）、"
                     "D-20261124-16（本清单与预注册）、D-20261123-05（历史上强制升本的 B08）"),
        "status": "已停用：跑了 10M（runs/turn_30m）就停了——训练世界里逐回合的强度 73 轮没有动；"
                  "强度项只占优势方差的 3%（D-20261124-16 的结果）；由 ratchet_f30_lr30_turnr 接替（D-20261124-17）",
        "notes": [
            "从快照的权重起、TS 留空（fresh optimizer）：续训时改 --lr 不生效",
            "进度看修正口径的 7 席人类阶梯（--human-board-resolve-pending 3）与 scripts/human_gap.py；"
            "对照是 lr30 那一块的终点 runs/eval_v2/lr30_final_human7_rp3/",
            "评测这一臂的权重要带 --manifest data/baseline_ratchet_f30_lr30_turn.json（eval_ladder 透传给分片评测；"
            "分片评测会清掉继承的 HSBRSIM_* 再套清单白名单，只在 shell 里 export 是没用的）。"
            "面板的 panel_free 会是 false、free_config.force_upgrade_curve 记着曲线，比较输出里有一行「行为改写」；"
            "没带的话评的是「没按曲线升本」的另一个策略",
            "强制升本的决策不进策略损失（升级是当时唯一合法的动作，logprob 恒为 0）",
        ],
        "ladder": {
            "script": "scripts/eval_ladder.py",
            "args": (HUMAN_LADDER_RP3_ARGS + " --compare runs/eval_v2/lr30_final_human7_rp3/ladder.json"),
            "env": {"HSBRSIM_FORCE_UPGRADE": "1", "HSBRSIM_FORCE_UPGRADE_CURVE": TURN_CURVE,
                    "HSBRSIM_FORCE_UPGRADE_MAX_TIER": "6"},
            "manifest": "data/baseline_ratchet_f30_lr30_turn.json",
            "reference": ("修正口径的 7 席人类阶梯：参照是对照臂（D-20261124-12 的块）的终点；"
                          "SOTA 在同一口径下是 runs/eval_v2/d0_human7_rp3/（L50 0.536）"),
        },
    },
    "ratchet_f30_lr30_turnr": {
        "out": "data/baseline_ratchet_f30_lr30_turnr.json", "diff": DIFF_RATCHET_F30_LR30_TURNR,
        "name": "ratchet_f30_lr30_turnr",
        "new_inputs": dict(_RATCHET_INPUTS),
        "env_set": {
            "HSBRSIM_FORCE_UPGRADE": ("1", "--forced-upgrade 1；评测这一臂的权重时带 --manifest 本清单（D-20261124-16）"),
            "HSBRSIM_FORCE_UPGRADE_CURVE": (TURN_CURVE, "升本曲线（回合:酒馆等级）：t6 起 3 本、t8 起 4 本、t10 起 5 本、t12 起 6 本"),
            "HSBRSIM_FORCE_UPGRADE_MAX_TIER": ("6", "--forced-upgrade-max-tier 6；给了曲线时守卫的上限取曲线的最高一档"),
        },
        "summary": ("D-20261124-12 的块（棘轮世界 s 固定 0.30、学习率 3e-5、fresh optimizer、30M）+ 回合末强度项的残差口径"
                    "（λ = 见清单：同一回合上回归掉回合开始时的战团，残差平均记给该回合的每条决策，直接加到优势上）"
                    "+ 按曲线强制升本（6:3,8:4,10:5,12:6，训练与评测同源）。升本走规则、回合内怎么买走 RL。"
                    "对照是 D-20261124-12 那一块的终点（同起点 step_000461、同世界、同学习率）"),
        "decision": ("docs/DECISIONS.md D-20261124-12（对照）、D-20261124-15（直接记分的结果）、"
                     "D-20261124-16（第一次启动的结果）、D-20261124-17（本清单与预注册）"),
        "status": "已停用：10M 处按预注册的规则停了（runs/turnr_30m）——训练世界里 t10–t13 的回合末强度反而降了 2%–5%，"
                  "买牌没有变；回合层的信用太噪（D-20261124-17 的结果）；由 ratchet_f30_lr30_owned3 接替（D-20261124-18）",
        "notes": [
            "从快照的权重起、TS 留空（fresh optimizer）：续训时改 --lr 不生效",
            "进度看修正口径的 7 席人类阶梯（--human-board-resolve-pending 3）与 scripts/human_gap.py；"
            "对照是 lr30 那一块的终点 runs/eval_v2/lr30_final_human7_rp3/；这一臂自己的起点是 "
            "runs/eval_v2/turn_start_human7_rp3/（step_000461 + 曲线强制）",
            "评测这一臂的权重要带 --manifest data/baseline_ratchet_f30_lr30_turnr.json（eval_ladder 透传给分片评测；"
            "分片评测会清掉继承的 HSBRSIM_* 再套清单白名单，只在 shell 里 export 是没用的）。"
            "面板的 panel_free 会是 false、free_config.force_upgrade_curve 记着曲线，比较输出里有一行「行为改写」",
            "强制升本的决策不进策略损失（升级是当时唯一合法的动作，logprob 恒为 0）",
        ],
        "ladder": {
            "script": "scripts/eval_ladder.py",
            "args": (HUMAN_LADDER_RP3_ARGS + " --compare runs/eval_v2/lr30_final_human7_rp3/ladder.json"),
            "env": {"HSBRSIM_FORCE_UPGRADE": "1", "HSBRSIM_FORCE_UPGRADE_CURVE": TURN_CURVE,
                    "HSBRSIM_FORCE_UPGRADE_MAX_TIER": "6"},
            "manifest": "data/baseline_ratchet_f30_lr30_turnr.json",
            "reference": ("修正口径的 7 席人类阶梯：参照是对照臂（D-20261124-12 的块）的终点；"
                          "SOTA 在同一口径下是 runs/eval_v2/d0_human7_rp3/（L50 0.536）"),
        },
    },
    "ratchet_f30_lr30_owned3": {
        "out": "data/baseline_ratchet_f30_lr30_owned3.json", "diff": DIFF_RATCHET_F30_LR30_OWNED3,
        "name": "ratchet_f30_lr30_owned3",
        "new_inputs": dict(_RATCHET_INPUTS),
        "env_set": {
            "HSBRSIM_FORCE_UPGRADE": ("1", "--forced-upgrade 1；评测这一臂的权重时带 --manifest 本清单（D-20261124-16）"),
            "HSBRSIM_FORCE_UPGRADE_CURVE": (TURN_CURVE, "升本曲线（回合:酒馆等级）：t6 起 3 本、t8 起 4 本、t10 起 5 本、t12 起 6 本"),
            "HSBRSIM_FORCE_UPGRADE_MAX_TIER": ("6", "--forced-upgrade-max-tier 6；给了曲线时守卫的上限取曲线的最高一档"),
        },
        "summary": ("D-20261124-12 的块（棘轮世界 s 固定 0.30、学习率 3e-5、fresh optimizer、30M）+ 直接记分第三版："
                    "Φ = 战团 + 0.5 ×（手牌里随从的 Σ(攻+血) + 10 × 手牌里的法术）+ 1 × 金币，learner 每个决策的信用 = "
                    "λ × 它在同一回合内造成的 Φ 变化（λ = 见清单），不进 GAE；+ 按曲线强制升本（6:3,8:4,10:5,12:6）。"
                    "升本走规则、买什么走 RL。对照是 D-20261124-12 那一块的终点（同起点 step_000461、同世界、同学习率）"),
        "decision": ("docs/DECISIONS.md D-20261124-12（对照）、D-20261124-15（直接记分第二版的结果）、"
                     "D-20261124-16/-17（回合层的两次启动）、D-20261124-18（本清单与预注册）"),
        "status": ("已停用：10M 处按预注册规则停（训练世界里 t10 / t12 / t14 的强度 −2.0% / −3.7% / −5.1%；"
                   "L50 0.487，对自己的起点 ΔL50 −0.064、对对照的终点 −0.154；熵 0.40 → 0.65）。"
                   "逐决策的 Σ(攻+血) 信用这一线到此停用（D-20261124-18 的结果、D-20261124-19）"),
        "notes": [
            "从快照的权重起、TS 留空（fresh optimizer）：续训时改 --lr 不生效",
            "进度看修正口径的 7 席人类阶梯（--human-board-resolve-pending 3）与 scripts/human_gap.py；"
            "对照是 lr30 那一块的终点 runs/eval_v2/lr30_final_human7_rp3/；这一臂自己的起点是 "
            "runs/eval_v2/turn_start_human7_rp3/（step_000461 + 曲线强制）",
            "评测这一臂的权重要带 --manifest data/baseline_ratchet_f30_lr30_owned3.json（eval_ladder 透传给分片评测；"
            "分片评测会清掉继承的 HSBRSIM_* 再套清单白名单）。比较输出里有一行「行为改写」",
            "强制升本的决策不进策略损失（升级是当时唯一合法的动作，logprob 恒为 0）",
            "10M 处除了阶梯的早停规则，还有一条：训练世界里 t10 / t12 / t14 的强度中位数（回合开始时；iters 40–59 对 0–19）"
            "没有一路涨 5% 以上 → 停（D-20261124-18）",
        ],
        "ladder": {
            "script": "scripts/eval_ladder.py",
            "args": (HUMAN_LADDER_RP3_ARGS + " --compare runs/eval_v2/lr30_final_human7_rp3/ladder.json"),
            "env": {"HSBRSIM_FORCE_UPGRADE": "1", "HSBRSIM_FORCE_UPGRADE_CURVE": TURN_CURVE,
                    "HSBRSIM_FORCE_UPGRADE_MAX_TIER": "6"},
            "manifest": "data/baseline_ratchet_f30_lr30_owned3.json",
            "reference": ("修正口径的 7 席人类阶梯：参照是对照臂（D-20261124-12 的块）的终点；"
                          "SOTA 在同一口径下是 runs/eval_v2/d0_human7_rp3/（L50 0.536）"),
        },
    },
    "ratchet_pace1_lr30": {
        "out": "data/baseline_ratchet_pace1_lr30.json", "diff": DIFF_PACE1_LR30,
        "name": "ratchet_pace1_lr30",
        "new_inputs": {
            "pace_base": (
                "data/pace_stage1_base.json",
                "人类节奏第一阶段的基准表：起点权重在人类节奏曲线下的回合末强度中位数 × (0.8, 1.15)"
                "（scripts/build_pace_table.py 生成）；训练对手的目标"),
            "human_reference": (
                "data/human_reference_p50.json",
                "人类强度表：10k+ MMR 玩家回合末战团强度的中位数（scripts/build_human_reference.py 生成）；"
                "评测参照 late 表的来源"),
            "late_reference": (
                "data/human_late_from10.json",
                "这一阶段的评测参照：t9 及以前取第一阶段的表，t10 起取人类中位数（scripts/build_pace_table.py 生成）"),
        },
        "env_set": {
            "HSBRSIM_FORCE_UPGRADE": ("1", "--forced-upgrade 1；评测这一臂的权重时带 --manifest 本清单（D-20261124-16）"),
            "HSBRSIM_FORCE_UPGRADE_CURVE": (PACE_CURVE, "升本曲线（回合:酒馆等级）：t2 起 2 本、t4 起 3 本、t6 起 4 本、t8 起 5 本、t10 起 6 本（人类的节奏）"),
            "HSBRSIM_FORCE_UPGRADE_MAX_TIER": ("6", "--forced-upgrade-max-tier 6；给了曲线时守卫的上限取曲线的最高一档"),
        },
        "summary": ("人类节奏第一阶段：按人类节奏强制升本（2:2,4:3,6:4,8:5,10:6）+ 固定对手表 data/pace_stage1_base.json"
                    "（起点权重在这条曲线下的回合末强度中位数 × 0.8（t9 及以前）/ 1.15（t10 起），席位 0.7–1.5 倍，不随 learner 更新、"
                    "不带棘轮）+ 大批量 + 学习率 3e-5；奖励只有终局名次。从一个快照以 fresh optimizer 起新块，30M decisions"),
        "decision": ("docs/DECISIONS.md D-20261124-19（人类强度从哪里来）、D-20261124-20（本清单与预注册）；"
                     "D-20261124-12（学习率）、D-20261124-16（强制升本的守卫）"),
        "status": ("D-20261124-20 的 30M 块在 9M 处按预注册规则停（买牌没有变：+4.0% / +2.3% / −0.7）；"
                   "同一份清单的 100M 长块（D-20261124-21，runs/pace1_100m）30M → 60M 变好、60M 之后熵的漂移把策略散掉，块末不采纳；"
                   "由 ratchet_pace1_lr30_e4 接替（D-20261124-22）"),
        "notes": [
            "从快照的权重起、TS 留空（fresh optimizer）：续训时改 --lr 不生效",
            "进度先看训练世界里逐回合的「活着的局 × 回合开始时的强度中位数」（history 的 relative_world.turns），"
            "评测看这一阶段自己的阶梯（参照 data/human_late_from10.json：t9 及以前不筛人、t10 起是人类强度），"
            "修正口径的 7 席人类阶梯只作回归核对（这条曲线下 learner 在 t8–t9 就被筛掉，那个尺子量不到晚期的进步）",
            "评测这一臂的权重要带 --manifest data/baseline_ratchet_pace1_lr30.json（eval_ladder 透传给分片评测；"
            "分片评测会清掉继承的 HSBRSIM_* 再套清单白名单）。比较输出里有一行「行为改写」",
            "强制升本的决策不进策略损失（升级是当时唯一合法的动作，logprob 恒为 0）",
            "10M 处的早停：训练世界里 t10 / t12 / t14 的「活着的局 × 强度中位数」（回合开始时；iters 40–59 对 0–19）"
            "没有一路涨 10% 以上 → 停（D-20261124-20）",
        ],
        "ladder": {
            "script": "scripts/eval_ladder.py",
            "args": ("--reference-table data/human_late_from10.json --reference-factor 1.0 "
                     "--levels 0.125,0.25,0.5,1,2 --human-board-seats 7 --human-board-resolve-pending 3 "
                     "--compare runs/eval_v2/pace1_start_latehuman_rp3/ladder.json"),
            "env": {"HSBRSIM_FORCE_UPGRADE": "1", "HSBRSIM_FORCE_UPGRADE_CURVE": PACE_CURVE,
                    "HSBRSIM_FORCE_UPGRADE_MAX_TIER": "6"},
            "manifest": "data/baseline_ratchet_pace1_lr30.json",
            "reference": ("人类节奏第一阶段的阶梯：参照 data/human_late_from10.json（t9 及以前是第一阶段的表、t10 起是人类中位数）；"
                          "7 席全部注入、修正口径（注入前清待定选择）；比较的参照是这一臂自己的起点 "
                          "runs/eval_v2/pace1_start_latehuman_rp3/"),
        },
    },
    "ratchet_pace1_lr30_e4": {
        "out": "data/baseline_ratchet_pace1_lr30_e4.json", "diff": DIFF_PACE1_LR30_E4,
        "name": "ratchet_pace1_lr30_e4",
        "new_inputs": {
            "pace_base": (
                "data/pace_stage1_base.json",
                "人类节奏第一阶段的基准表：起点权重在人类节奏曲线下的回合末强度中位数 × (0.8, 1.15)"
                "（scripts/build_pace_table.py 生成）；训练对手的目标"),
            "human_reference": (
                "data/human_reference_p50.json",
                "人类强度表：10k+ MMR 玩家回合末战团强度的中位数（scripts/build_human_reference.py 生成）；"
                "评测参照 late 表的来源"),
            "late_reference": (
                "data/human_late_from10.json",
                "这一阶段的评测参照：t9 及以前取第一阶段的表，t10 起取人类中位数（scripts/build_pace_table.py 生成）"),
        },
        "env_set": {
            "HSBRSIM_FORCE_UPGRADE": ("1", "--forced-upgrade 1；评测这一臂的权重时带 --manifest 本清单（D-20261124-16）"),
            "HSBRSIM_FORCE_UPGRADE_CURVE": (PACE_CURVE, "升本曲线（回合:酒馆等级）：t2 起 2 本、t4 起 3 本、t6 起 4 本、t8 起 5 本、t10 起 6 本（人类的节奏）"),
            "HSBRSIM_FORCE_UPGRADE_MAX_TIER": ("6", "--forced-upgrade-max-tier 6；给了曲线时守卫的上限取曲线的最高一档"),
        },
        "summary": ("D-20261124-21 的 100M 长块（人类节奏的强制升本 + 第一阶段的对手表 + 大批量 + 学习率 3e-5，奖励只有终局名次）"
                    "只把熵系数从 1e-3 降到 1e-4：那一块里熵 0.45 → 1.09，全是换位（Move 没有任何后果，熵奖励在它上面没有对手）。"
                    "从同一个快照以 fresh optimizer 起新块，100M decisions"),
        "decision": ("docs/DECISIONS.md D-20261124-21（100M 长块）、D-20261124-22（本清单与预注册）；"
                     "D-20261124-19、D-20261124-20（世界与尺子）"),
        "status": "现行试跑：世界不变，把熵的漂移压下去，看 30M–60M 里的进步能不能一直走到 100M",
        "notes": [
            "从快照的权重起、TS 留空（fresh optimizer）：续训时改 --lr 不生效",
            "进度先看训练世界里逐回合的「活着的局 × 回合开始时的强度中位数」（history 的 relative_world.turns），"
            "评测看这一阶段自己的阶梯（参照 data/human_late_from10.json：t9 及以前不筛人、t10 起是人类强度），"
            "修正口径的 7 席人类阶梯只作回归核对（这条曲线下 learner 在 t8–t9 就被筛掉，那个尺子量不到晚期的进步）",
            "评测这一臂的权重要带 --manifest data/baseline_ratchet_pace1_lr30_e4.json（eval_ladder 透传给分片评测；"
            "分片评测会清掉继承的 HSBRSIM_* 再套清单白名单）。比较输出里有一行「行为改写」",
            "强制升本的决策不进策略损失（升级是当时唯一合法的动作，logprob 恒为 0）",
            "与 ratchet_pace1_lr30 只差 --entropy-coef（1e-3 → 1e-4）；世界、曲线、学习率、预算都相同。"
            "读数的点在 30M / 60M / 100M，尺子与参照同 D-20261124-21（late 阶梯对自己的起点 = step_000461 + 曲线强制）",
        ],
        "ladder": {
            "script": "scripts/eval_ladder.py",
            "args": ("--reference-table data/human_late_from10.json --reference-factor 1.0 "
                     "--levels 0.125,0.25,0.5,1,2 --human-board-seats 7 --human-board-resolve-pending 3 "
                     "--compare runs/eval_v2/pace1_start_latehuman_rp3/ladder.json"),
            "env": {"HSBRSIM_FORCE_UPGRADE": "1", "HSBRSIM_FORCE_UPGRADE_CURVE": PACE_CURVE,
                    "HSBRSIM_FORCE_UPGRADE_MAX_TIER": "6"},
            "manifest": "data/baseline_ratchet_pace1_lr30_e4.json",
            "reference": ("人类节奏第一阶段的阶梯：参照 data/human_late_from10.json（t9 及以前是第一阶段的表、t10 起是人类中位数）；"
                          "7 席全部注入、修正口径（注入前清待定选择）；比较的参照是这一臂自己的起点 "
                          "runs/eval_v2/pace1_start_latehuman_rp3/"),
        },
    },
    "ratchet_pace1_lr30_e0": {
        "out": "data/baseline_ratchet_pace1_lr30_e0.json", "diff": DIFF_PACE1_LR30_E0,
        "name": "ratchet_pace1_lr30_e0",
        "new_inputs": {
            "pace_base": (
                "data/pace_stage1_base.json",
                "人类节奏第一阶段的基准表：起点权重在人类节奏曲线下的回合末强度中位数 × (0.8, 1.15)"
                "（scripts/build_pace_table.py 生成）；训练对手的目标"),
            "human_reference": (
                "data/human_reference_p50.json",
                "人类强度表：10k+ MMR 玩家回合末战团强度的中位数（scripts/build_human_reference.py 生成）；"
                "评测参照 late 表的来源"),
            "late_reference": (
                "data/human_late_from10.json",
                "这一阶段的评测参照：t9 及以前取第一阶段的表，t10 起取人类中位数（scripts/build_pace_table.py 生成）"),
        },
        "env_set": {
            "HSBRSIM_FORCE_UPGRADE": ("1", "--forced-upgrade 1；评测这一臂的权重时带 --manifest 本清单（D-20261124-16）"),
            "HSBRSIM_FORCE_UPGRADE_CURVE": (PACE_CURVE, "升本曲线（回合:酒馆等级）：t2 起 2 本、t4 起 3 本、t6 起 4 本、t8 起 5 本、t10 起 6 本（人类的节奏）"),
            "HSBRSIM_FORCE_UPGRADE_MAX_TIER": ("6", "--forced-upgrade-max-tier 6；给了曲线时守卫的上限取曲线的最高一档"),
        },
        "summary": ("D-20261124-20 / -21 / -22 的世界（人类节奏的强制升本 + 第一阶段的对手表 + 大批量 + 学习率 3e-5，奖励只有终局名次）"
                    "只把熵系数取 0、不开换位守卫：熵奖励是策略往换位漂的来源。从同一个快照以 fresh optimizer 起新块，60M decisions。"
                    "世界：人类节奏第一阶段：按人类节奏强制升本（2:2,4:3,6:4,8:5,10:6）+ 固定对手表 data/pace_stage1_base.json"
                    "（起点权重在这条曲线下的回合末强度中位数 × 0.8（t9 及以前）/ 1.15（t10 起），席位 0.7–1.5 倍，不随 learner 更新、"
                    "不带棘轮）+ 大批量 + 学习率 3e-5；奖励只有终局名次。从一个快照以 fresh optimizer 起新块，30M decisions"),
        "decision": ("docs/DECISIONS.md D-20261124-21 / -22 / -23（三个长块里策略往换位漂）、D-20261124-24（本清单与预注册）；"
                     "D-20261124-19、D-20261124-20（世界与尺子）"),
        "status": ("跑满 60M，两条预注册的读法都成立：late 阶梯 L50 0.3746 → 0.4748（ΔL50 +0.342 [+0.282, +0.403]），"
                   "配 D-20261124-22 的 60M +0.085；每局换位 18.17、熵 0.508。作为人类节奏第一阶段这条线的配方保留，"
                   "不刷新 SOTA（D-20261124-24 的结果）；由 ratchet_pace1_vtg 接着往下走（D-20261124-26）"),
        "notes": [
            "从快照的权重起、TS 留空（fresh optimizer）：续训时改 --lr 不生效",
            "进度先看训练世界里逐回合的「活着的局 × 回合开始时的强度中位数」（history 的 relative_world.turns），"
            "评测看这一阶段自己的阶梯（参照 data/human_late_from10.json：t9 及以前不筛人、t10 起是人类强度），"
            "修正口径的 7 席人类阶梯只作回归核对（这条曲线下 learner 在 t8–t9 就被筛掉，那个尺子量不到晚期的进步）",
            "评测这一臂的权重要带 --manifest data/baseline_ratchet_pace1_lr30_e0.json（eval_ladder 透传给分片评测；"
            "分片评测会清掉继承的 HSBRSIM_* 再套清单白名单）。比较输出里有一行「行为改写」",
            "强制升本的决策不进策略损失（升级是当时唯一合法的动作，logprob 恒为 0）",
            "与 ratchet_pace1_lr30 只差 --entropy-coef（1e-3 → 0）；不开换位守卫。读数的点在 30M / 60M，"
            "尺子与参照同 D-20261124-21 / -22（late 阶梯对自己的起点 = step_000461 + 曲线强制）",
        ],
        "ladder": {
            "script": "scripts/eval_ladder.py",
            "args": ("--reference-table data/human_late_from10.json --reference-factor 1.0 "
                     "--levels 0.125,0.25,0.5,1,2 --human-board-seats 7 --human-board-resolve-pending 3 "
                     "--compare runs/eval_v2/pace1_start_latehuman_rp3/ladder.json"),
            "env": {"HSBRSIM_FORCE_UPGRADE": "1", "HSBRSIM_FORCE_UPGRADE_CURVE": PACE_CURVE,
                    "HSBRSIM_FORCE_UPGRADE_MAX_TIER": "6"},
            "manifest": "data/baseline_ratchet_pace1_lr30_e0.json",
            "reference": ("人类节奏第一阶段的阶梯：参照 data/human_late_from10.json（t9 及以前是第一阶段的表、t10 起是人类中位数）；"
                          "7 席全部注入、修正口径（注入前清待定选择）；比较的参照是这一臂自己的起点 "
                          "runs/eval_v2/pace1_start_latehuman_rp3/"),
        },
    },
    "ratchet_pace1_vtg": {
        "out": "data/baseline_ratchet_pace1_vtg.json", "diff": DIFF_PACE1_VTG,
        "name": "ratchet_pace1_vtg",
        "new_inputs": {
            "pace_base": (
                "data/pace_stage1_base.json",
                "人类节奏第一阶段的基准表：起点权重在人类节奏曲线下的回合末强度中位数 × (0.8, 1.15)"
                "（scripts/build_pace_table.py 生成）；训练对手的目标"),
            "human_reference": (
                "data/human_reference_p50.json",
                "人类强度表：10k+ MMR 玩家回合末战团强度的中位数（scripts/build_human_reference.py 生成）；"
                "评测参照 late 表的来源"),
            "late_reference": (
                "data/human_late_from10.json",
                "这一阶段的评测参照：t9 及以前取第一阶段的表，t10 起取人类中位数（scripts/build_pace_table.py 生成）"),
        },
        "env_set": {
            "HSBRSIM_FORCE_UPGRADE": ("1", "--forced-upgrade 1；评测这一臂的权重时带 --manifest 本清单（D-20261124-16）"),
            "HSBRSIM_FORCE_UPGRADE_CURVE": (PACE_CURVE, "升本曲线（回合:酒馆等级）：t2 起 2 本、t4 起 3 本、t6 起 4 本、t8 起 5 本、t10 起 6 本（人类的节奏）"),
            "HSBRSIM_FORCE_UPGRADE_MAX_TIER": ("6", "--forced-upgrade-max-tier 6；给了曲线时守卫的上限取曲线的最高一档"),
        },
        "summary": ("D-20261124-24 的世界（人类节奏的强制升本 + 第一阶段的对手表 + 大批量，奖励只有终局名次，熵系数 0）"
                    "把 trunk 让给策略：价值项流回 trunk 的梯度乘 1.5e-5（策略占 trunk 梯度的 74%），学习率 3e-5 → 1e-5，"
                    "并且不许换位（换位守卫的上限 0：D-24 在 30M 处熵系数 0 之下每局换位还是 3.12 → 17.6，"
                    "同一个快照不许换位名次 6.166 对 6.220），4 个 iteration 的梯度平均之后才走一步 Adam（--accum-iters 4；"
                    "不许换位时 768 局的一半没有一致的方向、3,072 局的一半有）。"
                    "世界：人类节奏第一阶段：按人类节奏强制升本（2:2,4:3,6:4,8:5,10:6）+ 固定对手表 data/pace_stage1_base.json"
                    "（起点权重在这条曲线下的回合末强度中位数 × 0.8（t9 及以前）/ 1.15（t10 起），席位 0.7–1.5 倍，不随 learner 更新、"
                    "不带棘轮）+ 大批量；奖励只有终局名次。从 step_000461 以 fresh optimizer 起新块，60M decisions"),
        "decision": ("docs/DECISIONS.md D-20261124-25（事实：trunk 归 critic、策略头几乎不动、策略梯度在 trunk 上的可复现份额）、"
                     "D-20261124-26（本清单与预注册）；D-20261124-07（第一次量到价值项主导 trunk）、D-20261124-24（熵系数 0）"),
        "status": "待启动：D-20261124-24 的块结束后冒烟（看头几步的步后 KL），再起 60M；读数的点在 10M / 30M / 60M",
        "notes": [
            "从快照的权重起、TS 留空（fresh optimizer）：续训时改 --lr 不生效",
            "--value-trunk-grad 不是参数、不进 model.pt / trainer.pt：从这一臂的快照续训时要重新给，否则回到默认的 1（现状）",
            "前向逐位不变：评测这一臂的权重不需要这个参数（只需要 --manifest 带强制升本的曲线）",
            "进度先看训练世界里逐回合的「活着的局 × 回合开始时的强度中位数」（history 的 relative_world.turns）与买牌的构成，"
            "评测看这一阶段自己的阶梯（参照 data/human_late_from10.json：t9 及以前不筛人、t10 起是人类强度），"
            "修正口径的 7 席人类阶梯只作回归核对",
            "评测这一臂的权重要带 --manifest data/baseline_ratchet_pace1_vtg.json（eval_ladder 透传给分片评测；"
            "分片评测会清掉继承的 HSBRSIM_* 再套清单白名单）",
            "与 ratchet_pace1_lr30_e0 差五项：--value-trunk-grad（新增 1.5e-5）、--lr（3e-5 → 1e-5）、换位守卫（0 → 1，上限 0）、"
            "--accum-iters（新增 4：4 个 iteration 平均之后才走一步）、--max-updates（180 → 135：按真实的 Adam 步数退火）；"
            "被推迟的 iteration 权重不变、history 的 ppo.epochs[0] 里没有 post_step_kl，有 optimizer_stepped=false；"
            "读步后 KL 只看真的走了步的 iteration",
            "尺子同 D-20261124-24，但参照都要是带守卫的阶梯（与不带守卫的阶梯不可比）：起点 runs/eval_v2/pace1_start_latehuman_rp3_mg0/",
            "评测这一臂的权重除了 --manifest 还要透传 --move-guard 1 --move-cap 0（守卫是命令行参数，不在清单的环境变量白名单里；"
            "清单的 ladder.args 里带着）",
        ],
        "ladder": {
            "script": "scripts/eval_ladder.py",
            "args": ("--reference-table data/human_late_from10.json --reference-factor 1.0 "
                     "--levels 0.125,0.25,0.5,1,2 --human-board-seats 7 --human-board-resolve-pending 3 "
                     "--move-guard 1 --move-cap 0 "
                     "--compare runs/eval_v2/pace1_start_latehuman_rp3_mg0/ladder.json"),
            "env": {"HSBRSIM_FORCE_UPGRADE": "1", "HSBRSIM_FORCE_UPGRADE_CURVE": PACE_CURVE,
                    "HSBRSIM_FORCE_UPGRADE_MAX_TIER": "6"},
            "manifest": "data/baseline_ratchet_pace1_vtg.json",
            "reference": ("人类节奏第一阶段的阶梯：参照 data/human_late_from10.json（t9 及以前是第一阶段的表、t10 起是人类中位数）；"
                          "7 席全部注入、修正口径（注入前清待定选择）、不许换位；比较的参照是这一臂自己的起点（同样不许换位）"
                          "runs/eval_v2/pace1_start_latehuman_rp3_mg0/"),
        },
    },
    "ratchet_pace1_vtg_cont": {
        "out": "data/baseline_ratchet_pace1_vtg_cont.json", "diff": DIFF_PACE1_VTG_CONT,
        "name": "ratchet_pace1_vtg_cont",
        "new_inputs": {
            "pace_base": (
                "data/pace_stage1_base.json",
                "人类节奏第一阶段的基准表：起点权重在人类节奏曲线下的回合末强度中位数 × (0.8, 1.15)"
                "（scripts/build_pace_table.py 生成）；训练对手的目标"),
            "human_reference": (
                "data/human_reference_p50.json",
                "人类强度表：10k+ MMR 玩家回合末战团强度的中位数（scripts/build_human_reference.py 生成）；"
                "评测参照 late 表的来源"),
            "late_reference": (
                "data/human_late_from10.json",
                "这一阶段的评测参照：t9 及以前取第一阶段的表，t10 起取人类中位数（scripts/build_pace_table.py 生成）"),
        },
        "env_set": {
            "HSBRSIM_FORCE_UPGRADE": ("1", "--forced-upgrade 1；评测这一臂的权重时带 --manifest 本清单（D-20261124-16）"),
            "HSBRSIM_FORCE_UPGRADE_CURVE": (PACE_CURVE, "升本曲线（回合:酒馆等级）：t2 起 2 本、t4 起 3 本、t6 起 4 本、t8 起 5 本、t10 起 6 本（人类的节奏）"),
            "HSBRSIM_FORCE_UPGRADE_MAX_TIER": ("6", "--forced-upgrade-max-tier 6；给了曲线时守卫的上限取曲线的最高一档"),
        },
        "summary": ("D-20261124-26 的配方（把 trunk 让给策略、不许换位、4 个 iteration 走一步、熵系数 0、第一阶段的对手表 + 曲线强制）"
                    "从它跑满 60M 的权重与 trainer 状态**续跑** +120M decisions（这条线共 180M），只把学习率退火所用的步数从 135 "
                    "拉长到 435。依据：D-20261124-26 在 10M → 30M 还在涨（late 阶梯 L50 0.476 → 0.503），是第一条越跑越长的线；"
                    "杠杆修好之后其它便宜的路都量过了（D-20261124-25）"),
        "decision": ("docs/DECISIONS.md D-20261128-01（本清单与预注册）、D-20261124-26（配方与 10M / 30M 的读数）、"
                     "D-20261124-25（事实与关掉的路）"),
        "status": "现行试跑：从 D-20261124-26 的 60M 处带着 trainer 状态续跑 120M；读数的点在 +20M / +60M / +120M",
        "notes": [
            "**必须带 TS 起**（launcher 的 TS=runs/pace1vtg_60m/trainer.pt、CK=runs/pace1vtg_60m/model.pt）：不带 trainer 状态的话 "
            "--resume-schedule-updates 会报错退出（新块的退火长度用 --max-updates 就行）",
            "退火：基准学习率 1e-5、已走 135 步不变，换成 435 步退到一半——续跑起点 lr 8.45e-6，块末 5e-6",
            "--value-trunk-grad 不是参数、不进 model.pt / trainer.pt：续训时要重新给（清单里带着），否则回到默认的 1（现状）",
            "前向逐位不变：评测这一臂的权重不需要 --value-trunk-grad（只需要 --manifest 带强制升本的曲线）",
            "进度先看训练世界里逐回合的「活着的局 × 回合开始时的强度中位数」（history 的 relative_world.turns）与买牌的构成，"
            "评测看这一阶段自己的阶梯（参照 data/human_late_from10.json），修正口径的 7 席人类阶梯作回归核对",
            "评测这一臂的权重要带 --manifest data/baseline_ratchet_pace1_vtg_cont.json（eval_ladder 透传给分片评测；"
            "分片评测会清掉继承的 HSBRSIM_* 再套清单白名单）并透传 --move-guard 1 --move-cap 0（守卫是命令行参数，"
            "不在清单的环境变量白名单里；清单的 ladder.args 里带着）",
            "与 ratchet_pace1_vtg 只差 --max-updates（135 → 435）与 --resume-schedule-updates（新增 435）；"
            "被推迟的 iteration 没有步后 KL，读 KL 只看真的走了步的 iteration",
        ],
        "ladder": {
            "script": "scripts/eval_ladder.py",
            "args": ("--reference-table data/human_late_from10.json --reference-factor 1.0 "
                     "--levels 0.125,0.25,0.5,1,2 --human-board-seats 7 --human-board-resolve-pending 3 "
                     "--move-guard 1 --move-cap 0 "
                     "--compare runs/eval_v2/pace1vtg_final_latehuman_rp3/ladder.json"),
            "env": {"HSBRSIM_FORCE_UPGRADE": "1", "HSBRSIM_FORCE_UPGRADE_CURVE": PACE_CURVE,
                    "HSBRSIM_FORCE_UPGRADE_MAX_TIER": "6"},
            "manifest": "data/baseline_ratchet_pace1_vtg_cont.json",
            "reference": ("人类节奏第一阶段的阶梯：参照 data/human_late_from10.json（t9 及以前是第一阶段的表、t10 起是人类中位数）；"
                          "7 席全部注入、修正口径（注入前清待定选择）、不许换位；比较的参照是这一臂自己的起点 = D-20261124-26 跑满 "
                          "60M 的权重 runs/eval_v2/pace1vtg_final_latehuman_rp3/"),
        },
    },
    "ratchet_pace1_vtg_cont_lr30": {
        "out": "data/baseline_ratchet_pace1_vtg_cont_lr30.json", "diff": DIFF_PACE1_VTG_CONT_LR30,
        "name": "ratchet_pace1_vtg_cont_lr30",
        "new_inputs": {
            "pace_base": (
                "data/pace_stage1_base.json",
                "人类节奏第一阶段的基准表：起点权重在人类节奏曲线下的回合末强度中位数 × (0.8, 1.15)"
                "（scripts/build_pace_table.py 生成）；训练对手的目标"),
            "human_reference": (
                "data/human_reference_p50.json",
                "人类强度表：10k+ MMR 玩家回合末战团强度的中位数（scripts/build_human_reference.py 生成）；"
                "评测参照 late 表的来源"),
            "late_reference": (
                "data/human_late_from10.json",
                "这一阶段的评测参照：t9 及以前取第一阶段的表，t10 起取人类中位数（scripts/build_pace_table.py 生成）"),
        },
        "env_set": {
            "HSBRSIM_FORCE_UPGRADE": ("1", "--forced-upgrade 1；评测这一臂的权重时带 --manifest 本清单（D-20261124-16）"),
            "HSBRSIM_FORCE_UPGRADE_CURVE": (PACE_CURVE, "升本曲线（回合:酒馆等级）：t2 起 2 本、t4 起 3 本、t6 起 4 本、t8 起 5 本、t10 起 6 本（人类的节奏）"),
            "HSBRSIM_FORCE_UPGRADE_MAX_TIER": ("6", "--forced-upgrade-max-tier 6；给了曲线时守卫的上限取曲线的最高一档"),
        },
        "summary": ("与 ratchet_pace1_vtg_cont 同一个起点（D-20261124-26 跑满 60M 的权重 + trainer 状态）、同一份配方，从那里再跑 120M，"
                    "只把基准学习率从 1e-5 提到 3e-5（退火的形状不变：435 步退到一半 → 起点 2.52e-5、块末 1.5e-5）。"
                    "问的是慢的这一段是不是位移限速：是的话学习率 ×3 就是速度 ×3（D-20261128-02）"),
        "decision": ("docs/DECISIONS.md D-20261128-02（本清单与预注册）、D-20261128-01（同起点的续跑 = 对照臂）、"
                     "D-20261124-26（配方与 10M / 30M / 60M 的读数）"),
        "status": "待启动：D-20261128-01 的续跑让出 trainer 之后起；读数的点在 +20M / +60M / +120M，+20M 与续跑的 +20M 配对",
        "notes": [
            "**必须带 TS 起**（launcher 的 TS=runs/pace1vtg_60m/trainer.pt、CK=runs/pace1vtg_60m/model.pt）：不带 trainer 状态的话 "
            "--resume-schedule-updates 与 --resume-lr 会报错退出",
            "**续训时 --lr 不生效**（优化器里存着原来的基准学习率）：换基准的是 --resume-lr 3e-5；起块后核对 [trainer] 这一行必须是 "
            "「基准学习率改为 3e-05 … lr 5e-06 → 2.52e-05」——14:31 第一次起的时候只有 --lr，日志里是 lr → 8.41e-06（续跑的副本）",
            "退火：基准学习率 3e-5、已走 138 步不变，换成 435 步退到一半——续跑起点 lr 2.52e-5，块末 1.5e-5"
            "（对照臂 ratchet_pace1_vtg_cont 是 8.41e-6 → 5e-6；两臂只差这一个数）",
            "步后 KL 与学习率的平方成正比：这一臂的看门狗里步后 KL 的阈值取 0.03（对照臂是 0.012）；头几步在 1e-2 上下是预期的",
            "--value-trunk-grad 不是参数、不进 model.pt / trainer.pt：续训时要重新给（清单里带着），否则回到默认的 1（现状）",
            "前向逐位不变：评测这一臂的权重不需要 --value-trunk-grad（只需要 --manifest 带强制升本的曲线）",
            "评测这一臂的权重要带 --manifest data/baseline_ratchet_pace1_vtg_cont_lr30.json（eval_ladder 透传给分片评测；"
            "分片评测会清掉继承的 HSBRSIM_* 再套清单白名单）并透传 --move-guard 1 --move-cap 0（守卫是命令行参数，"
            "不在清单的环境变量白名单里；清单的 ladder.args 里带着）",
            "与 ratchet_pace1_vtg_cont 只差 --lr 与 --resume-lr（都是 1e-5 → 3e-5；带着 trainer 状态时生效的是后者）；"
            "被推迟的 iteration 没有步后 KL，读 KL 只看真的走了步的 iteration",
        ],
        "ladder": {
            "script": "scripts/eval_ladder.py",
            "args": ("--reference-table data/human_late_from10.json --reference-factor 1.0 "
                     "--levels 0.125,0.25,0.5,1,2 --human-board-seats 7 --human-board-resolve-pending 3 "
                     "--move-guard 1 --move-cap 0 "
                     "--compare runs/eval_v2/pace1vtg_final_latehuman_rp3/ladder.json"),
            "env": {"HSBRSIM_FORCE_UPGRADE": "1", "HSBRSIM_FORCE_UPGRADE_CURVE": PACE_CURVE,
                    "HSBRSIM_FORCE_UPGRADE_MAX_TIER": "6"},
            "manifest": "data/baseline_ratchet_pace1_vtg_cont_lr30.json",
            "reference": ("人类节奏第一阶段的阶梯：参照 data/human_late_from10.json（t9 及以前是第一阶段的表、t10 起是人类中位数）；"
                          "7 席全部注入、修正口径（注入前清待定选择）、不许换位；比较的参照是这一臂自己的起点 = D-20261124-26 跑满 "
                          "60M 的权重 runs/eval_v2/pace1vtg_final_latehuman_rp3/"),
        },
    },
    "ratchet_pace1e4_s2mg": {
        "out": "data/baseline_ratchet_pace1e4_s2mg.json", "diff": DIFF_PACE1E4_S2MG,
        "name": "ratchet_pace1e4_s2mg",
        "new_inputs": {
            "pace_base": (
                "data/pace_stage2_base.json",
                "人类节奏第二阶段的基准表：t9 及以前 = 人类中位数 × 1.0，t10 起 = 第一阶段的表"
                "（scripts/build_pace_table.py --variant stage2 生成）；训练对手的目标"),
            "human_reference": (
                "data/human_reference_p50.json",
                "人类强度表：10k+ MMR 玩家回合末战团强度的中位数（scripts/build_human_reference.py 生成）；"
                "评测参照 late 表的来源"),
            "late_reference": (
                "data/human_late_from10.json",
                "这一阶段的评测参照：t9 及以前取第一阶段的表，t10 起取人类中位数（scripts/build_pace_table.py 生成）"),
        },
        "env_set": {
            "HSBRSIM_FORCE_UPGRADE": ("1", "--forced-upgrade 1；评测这一臂的权重时带 --manifest 本清单（D-20261124-16）"),
            "HSBRSIM_FORCE_UPGRADE_CURVE": (PACE_CURVE, "升本曲线（回合:酒馆等级）：t2 起 2 本、t4 起 3 本、t6 起 4 本、t8 起 5 本、t10 起 6 本（人类的节奏）"),
            "HSBRSIM_FORCE_UPGRADE_MAX_TIER": ("6", "--forced-upgrade-max-tier 6；给了曲线时守卫的上限取曲线的最高一档"),
        },
        "summary": ("人类节奏第二阶段：ratchet_pace1_lr30_e4（人类节奏的强制升本 + 熵系数 1e-4 + 大批量 + 学习率 3e-5，奖励只有终局名次）"
                    "+ 换位去抖守卫 + t9 及以前的对手换成人类中位数（t10 起不变）。从 D-20261124-22 在 30M 处的快照续训"
                    "（权重 + trainer 状态），30M decisions"),
        "decision": ("docs/DECISIONS.md D-20261124-21 / -22（两个 100M 长块的结果）、D-20261124-23（本清单与预注册）；"
                     "D-20261124-19、D-20261124-20（世界）"),
        "status": ("已停用：跑满 30M，不采纳——守卫挡住了浪费、没挡住漂移（每局换位 2.4 → 17.0），"
                   "主尺子上块末比起点差 ΔL50 −0.094 [−0.133, −0.056]（D-20261124-23 的结果）；由 ratchet_pace1_lr30_e0 接替（D-20261124-24）"),
        "notes": [
            "从快照的权重起、TS 留空（fresh optimizer）：续训时改 --lr 不生效",
            "进度先看训练世界里逐回合的「活着的局 × 回合开始时的强度中位数」（history 的 relative_world.turns），"
            "评测看这一阶段自己的阶梯（参照 data/human_late_from10.json：t9 及以前不筛人、t10 起是人类强度），"
            "修正口径的 7 席人类阶梯只作回归核对（这条曲线下 learner 在 t8–t9 就被筛掉，那个尺子量不到晚期的进步）",
            "评测这一臂的权重要带 --manifest data/baseline_ratchet_pace1e4_s2mg.json（eval_ladder 透传给分片评测；"
            "分片评测会清掉继承的 HSBRSIM_* 再套清单白名单）。比较输出里有一行「行为改写」",
            "强制升本的决策不进策略损失（升级是当时唯一合法的动作，logprob 恒为 0）",
            "与 ratchet_pace1_lr30_e4 只差 --move-guard（0 → 1）和 --human-board-strength-table（第一阶段的表 → 第二阶段的表）；"
            "曲线、熵系数、学习率不变。起点是 runs/pace1e4_100m/snapshots/step_000261（CK 与 TS 都取它，续训）",
            "尺子是修正口径的 7 席人类阶梯（候选带曲线强制与换位守卫，必须带 --manifest 本清单；ladder.args 里有守卫的透传参数）；"
            "参照是这一臂自己的起点 runs/eval_v2/pace2_start_human7_rp3/（同一份权重 + 守卫）",
        ],
        "ladder": {
            "script": "scripts/eval_ladder.py",
            "args": ("--reference-table data/human_reference_p50.json --reference-factor 1.0 "
                     "--levels 0.125,0.25,0.5,1,2 --human-board-seats 7 --human-board-resolve-pending 3 "
                     "--move-guard 1 --move-cap 3 --move-repeat-limit 2 "
                     "--compare runs/eval_v2/pace2_start_human7_rp3/ladder.json"),
            "env": {"HSBRSIM_FORCE_UPGRADE": "1", "HSBRSIM_FORCE_UPGRADE_CURVE": PACE_CURVE,
                    "HSBRSIM_FORCE_UPGRADE_MAX_TIER": "6"},
            "manifest": "data/baseline_ratchet_pace1e4_s2mg.json",
            "reference": ("修正口径的 7 席人类阶梯（参照 data/human_reference_p50.json），候选带曲线强制与换位守卫；"
                          "比较的参照是这一臂自己的起点 runs/eval_v2/pace2_start_human7_rp3/（D-20261124-22 在 30M 处的权重 + 守卫）"),
        },
    },
    "human_shape_lr30": {
        "out": "data/baseline_human_shape_lr30.json", "diff": DIFF_HUMAN_SHAPE_LR30,
        "name": "human_shape_lr30",
        "new_inputs": {
            **_RATCHET_INPUTS,
            "shape_base": (
                "data/human_shape_base_l60.json",
                "人类形状的基准表：人类强度表 × 0.6（scripts/build_human_shape_table.py 生成）；棘轮的起点"),
        },
        "summary": ("人类形状的对手世界 + 大批量 + 学习率 3e-5：人类席的参考表 = 人类强度表 × 0.6^(1−s)（5 个席位是它的"
                    "0.5–1.3 倍），注入前先清掉席位待定的选择，learner 连续 10 个 iteration 的平均名次不高于 4.0 时 s 加 0.05；"
                    "从一个快照以 fresh optimizer 起新块，30M decisions（学习率退火到一半）"),
        "decision": "docs/DECISIONS.md D-20261124-12（学习率）、D-20261124-13（注入前清待定选择）、D-20261124-14（本清单与预注册）",
        "status": "已停用：跑满 30M（runs/hs_30m），不采纳——对起点 ΔL50 −0.179，升本塌到每局 0.52 次（D-20261124-14 的结果）",
        "notes": [
            "从快照的权重起、TS 留空（fresh optimizer）：续训时改 --lr 不生效",
            "进度看修正口径的 7 席人类阶梯（--human-board-resolve-pending 3）与 scripts/human_gap.py",
        ],
        "ladder": {
            "script": "scripts/eval_ladder.py",
            "args": (HUMAN_LADDER_RP3_ARGS + " --compare runs/eval_v2/lr30_final_human7_rp3/ladder.json"),
            "reference": ("修正口径的 7 席人类阶梯：参照是这个块的起点（lr 3e-5 那一块的终点）在同一口径下的阶梯；"
                          "SOTA 在同一口径下是 runs/eval_v2/d0_human7_rp3/（L50 0.536）"),
        },
    },
    "fixed": {
        "out": "data/baseline_fixed_reference.json", "diff": DIFF_FIXED,
        "name": "fixed_reference",
        "new_inputs": {"reference_table": (
            "data/relative_world_floor_cap115.json",
            "固定参考表：旧封顶世界里人类席注入后强度的中位数（scripts/build_strength_floor.py 生成）")},
        "summary": ("SOTA 配方 + 固定参考 × 倍率 + 大批量：5 个人类席的目标强度 = 0.7/0.9/1.1/1.3/1.5 × 参考表"
                    "（旧封顶世界里对手的实际强度），不依赖 learner；训练盘面只用 train,calibration；"
                    "一个 iteration 768 局、只走一步（约 18 万个决策），lr 1.2e-5，无流水线，每个 iteration 重热 critic 头；"
                    "学习率在一个 stage 内线性退火到一半。一个 stage = 100M decisions，从 SOTA 权重以 fresh optimizer 起训"),
        "decision": "docs/DECISIONS.md D-20261124-10（本清单与 pilot 的预注册）",
        "status": "现行：先跑 20M 的 pilot，再决定是否跑满 100M",
        "notes": [
            "步后 KL 要用 --post-step-kl-samples 直接量：大批量 + 无流水线时逐步的 approx_kl 恒是地板（约 1e-4），"
            "KL 早停看不到一步走了多远",
            "冒烟实测（seed 220001，每步约 16 万个决策，各 7 步；用修好的诊断在 SOTA 采集的 batch 上量最终模型相对 SOTA 的 KL）："
            "lr 1.2e-5 不重热 critic 是 9.6e-3；lr 1.2e-5 每轮重热是 2.75e-2；lr 3e-6 每轮重热是 8.4e-4。"
            "诊断的第一版没有排除强制 EndTurn 的样本（record 的 logprob 记作 0），读出 0.05–0.14，那是量错了",
            "大批量下 critic 头会跟不上 trunk 的移动：lr 1.2e-5 的冒烟里 critic 的 CE 从 1.07 跳到 2.0，"
            "7 轮后仍只回到 1.4–1.7。每个 iteration 重热一次（--value-warmup-every 1）之后稳定在 1.07–1.12，"
            "代价是每个 iteration 多约 22 秒",
        ],
    },
}

#: 从环境变量里去掉的（与目标强度模式互斥）。
ENV_REMOVE = ("HSBRSIM_HUMAN_BOARD_CAP_JSON", "HSBRSIM_HUMAN_BOARD_CAP_FACTOR",
              "HSBRSIM_HUMAN_BOARD_CAP_FLOOR")

#: 清单 ``files`` / ``inputs`` 里保留 SOTA 清单的哪些条目，以及新增的条目。
#: ``files`` 的键保持 ``sota_model``：launcher 用它当默认的起点权重（CK）。
KEEP_FILES = {"sota_model": ("sota_model", "起点权重（SOTA；stage 的默认 CK，也是冻结席位的默认 checkpoint）")}
KEEP_INPUTS = ("human_boards", "human_boards_eval_default", "cap_table", "sota_pool",
               "card_text_table", "engine_cards", "eval_v2_panel_520000", "eval_v2_panel_522560",
               "eval_v2_panel_525120", "eval_v2_ladder")
INPUT_ROLE_OVERRIDE = {
    "cap_table": "固定阶梯的参考表（目标 = level × 1.15 × p90[turn]）；只用于评测，训练不用",
}

_INT_RE = re.compile(r"^[+-]?\d+$")


def _typed(v: str) -> Any:
    """命令行里的一个值 → int / float / str（与 SOTA 清单 ``recipe.args`` 的写法一致；非有限数保持字符串）。"""
    if _INT_RE.match(v):
        return int(v)
    try:
        f = float(v)
    except ValueError:
        return v
    return f if f == f and abs(f) != float("inf") else v


def args_of(command: Sequence[str]) -> Dict[str, Any]:
    """命令 token → ``{参数名: 值}``（重复的参数后者覆盖前者，与 argparse 的行为一致）。"""
    out: Dict[str, Any] = {}
    for group in parse_command(list(command)[1:]):
        vals = group[1:]
        out[group[0][2:].replace("-", "_")] = _typed(vals[0]) if len(vals) == 1 else [_typed(x) for x in vals]
    return out


def file_entry(path: str, role: str) -> Dict[str, Any]:
    return {"path": path, "sha256": sha256_of(os.path.join(ROOT, path)),
            "bytes": os.path.getsize(os.path.join(ROOT, path)), "role": role}


def build(sota_path: str = SOTA_MANIFEST, variant: str = "treadmill") -> Dict[str, Any]:
    if variant not in VARIANTS:
        raise SystemExit(f"未知的变体: {variant!r}（可选 {sorted(VARIANTS)}）")
    var = VARIANTS[variant]
    DIFF = var["diff"]
    if variant == "ratchet":      # 已停用的第一段：保持启动时的字节（含那句写错的说明文字）
        DIFF = {**DIFF, "--human-board-ratchet-rank": {**DIFF["--human-board-ratchet-rank"],
                                                       "why": LEGACY_WHY_RANK}}
    sota = json.load(open(os.path.join(ROOT, sota_path), encoding="utf-8"))
    recipe = sota["recipe"]
    groups = parse_command(list(recipe["command"])[1:])

    removed: List[Dict[str, Any]] = []
    changed: List[Dict[str, Any]] = []
    new_groups: List[List[str]] = []
    for flag, spec in DIFF.items():
        old = next((list(g[1:]) for g in groups if g[0] == flag), None)
        if spec["new"] is None:
            if old is None:
                raise SystemExit(f"{flag} 不在 SOTA 命令里，无法删除")
            removed.append({"flag": flag, "old": old, "why": spec["why"]})
        elif old is None:
            new_groups.append([flag, *spec["new"]])
            changed.append({"flag": flag, "old": None, "new": list(spec["new"]), "why": spec["why"],
                            "kind": "added"})
        else:
            changed.append({"flag": flag, "old": old, "new": list(spec["new"]), "why": spec["why"],
                            "kind": "changed"})
    out_groups: List[List[str]] = []
    for g in groups:
        spec = DIFF.get(g[0])
        if spec is None:
            out_groups.append(list(g))
        elif spec["new"] is not None:
            out_groups.append([g[0], *spec["new"]])       # 删除的参数不输出
    out_groups += new_groups
    command = [recipe["command"][0], *[t for g in out_groups for t in g]]

    env = {k: dict(v) for k, v in recipe["env"].items() if k not in ENV_REMOVE}
    env_unset = list(recipe.get("env_unset") or [])
    env_unset += [k for k in ENV_REMOVE if k not in env_unset]
    # 变体可以改写 / 新增环境变量（``env_set``：名字 → (值, 依据)）；同时保证它不在 env_unset 里。
    env_set: List[Dict[str, Any]] = []
    for name, (value, evidence) in (var.get("env_set") or {}).items():
        old = (env.get(name) or {}).get("value")
        env[name] = {"value": value, "evidence": evidence}
        env_unset = [k for k in env_unset if k != name]
        env_set.append({"name": name, "old": old, "new": value, "evidence": evidence})
    cmd_args = args_of(command)
    if variant == "treadmill" and args_of(recipe["command"]).get("games") != cmd_args.get("games"):
        raise SystemExit("派生规则改动了 --games：跑步机变体不应改变 PPO 的 iteration 大小")

    files = {}
    for old_key, (new_key, role) in KEEP_FILES.items():
        e = dict(sota["files"][old_key])
        e["role"] = role
        files[new_key] = e
    inputs = {}
    for key in KEEP_INPUTS:
        e = dict(sota["inputs"][key])
        if key in INPUT_ROLE_OVERRIDE:
            e["role"] = INPUT_ROLE_OVERRIDE[key]
        inputs[key] = e
    for key, (path, role) in var["new_inputs"].items():
        inputs[key] = file_entry(path, role)

    v2 = sota.get("eval_v2") or {}
    lad = (v2.get("ladder") or {})
    return {
        "schema": "hsbg.baseline.v1",
        "created": CREATED,
        "name": var["name"],
        "summary": var["summary"],
        "decision": var["decision"],
        **({"notes": list(var["notes"])} if var.get("notes") else {}),
        # treadmill 清单保持 W1 启动时的字节（BLOCK_INFO.txt 记了它的 sha256）：状态写在 DECISIONS 里。
        # 其它变体多带两个字段。
        **({} if variant == "treadmill" else {"variant": variant, "status": var["status"]}),
        "derived_from": {
            "path": sota_path,
            "rule": "recipe.command 按 diff_from_sota 逐项改动，其余 token 原样保留"
                    "（scripts/build_relative_manifest.py）",
            **({} if variant == "treadmill" else {"variant": variant}),
            "diff_from_sota": {
                "removed": removed, "changed": changed,
                "env_removed": [{"name": k, "old": recipe["env"][k]["value"]}
                                for k in ENV_REMOVE if k in recipe["env"]],
                **({"env_set": env_set} if env_set else {}),
            },
        },
        "files": files,
        "inputs": inputs,
        "recipe": {
            "source": f"由 {sota_path} 的 recipe.command 派生",
            "command": command,
            "args": cmd_args,
            "allowed_overrides": list(recipe["allowed_overrides"]),
            "fixed_note": "allowed_overrides 之外的参数不得改动；要改配方就新建一份 manifest 并在 DECISIONS.md 登记。",
            "env": env,
            "env_unset": env_unset,
            "entry_script": dict(recipe.get("entry_script") or {}),
            "block_defaults": {"stop_at_decisions": cmd_args["stop_at_decisions"],
                               "minutes": cmd_args["minutes"]},
        },
        "block_defaults_note": (
            "launcher（scripts/train_baseline.sh）在没有给 STOP_DECISIONS / MINUTES 时取 block_defaults；"
            "SOTA 清单没有这个字段，沿用脚本里的 10M / 1200"),
        "eval": {
            "protocol": "v2（docs/EVAL_PANELS.md §1；D-20261124-02）",
            "holdout_panel": {
                "script": "scripts/eval_panel_sharded.py",
                "args": ("--games 2560 --seed-base 520000 --shards 64 --human-board-split evaluation "
                         "--compare runs/eval_v2/d0_520000/panel.json"),
                "strength": "旧封顶语义（cap1.15，只缩不放）——与训练世界无关的固定尺子",
            },
            "ladder": var.get("ladder") or {
                "script": "scripts/eval_ladder.py",
                "args": DEFAULT_LADDER_ARGS,
                "reference": str(lad.get("reference") or ""),
            },
            "sota_reference": {"holdout": dict(v2.get("pooled") or {}),
                               "L50": lad.get("L50"), "L50_ci95": lad.get("L50_ci95")},
            "note": "训练里的名次在跑步机下按构造停在 4.5 附近，不能当进度；进度只看固定阶梯与留出集面板",
        },
        "known_issues": [
            {"id": "frozen-seats-are-mirrors",
             "decision": "docs/DECISIONS.md D-20261124-01",
             "summary": "本清单显式写 --frozen-seats-use-checkpoint 0：2 席网络席位的行为与 SOTA 训练时相同——"
                        "由 learner 当前权重驱动，且策略对象不 reset、回合动作计数跨局累加，从第 2 个 iteration "
                        "起每回合只按 EndTurn（等于两席空壳）。让网络席位真的下场打是另一项改动，尚未做"},
        ],
    }


def _report_diff(old: Any, new: Any, path: str, out: List[str]) -> None:
    """逐层列出两份 JSON 不同的键（最多下钻三层）。"""
    if isinstance(old, dict) and isinstance(new, dict) and path.count("/") <= 3:
        for k in sorted(set(old) | set(new)):
            if old.get(k) != new.get(k):
                _report_diff(old.get(k), new.get(k), f"{path}/{k}", out)
        return
    out.append(path)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--variant", default="treadmill", choices=sorted(VARIANTS),
                    help="treadmill = 相对对手世界（已停用，保留作记录）；fixed = 固定参考 × 倍率 + 大批量；"
                         "ratchet / ratchet10 = fixed + 只升不降的棘轮（ratchet10 现行）")
    ap.add_argument("--check", action="store_true", help="重算并与已有清单逐项比较，不写文件")
    ap.add_argument("--out", default="", help="输出路径（默认按变体）")
    a = ap.parse_args(argv)
    doc = build(variant=str(a.variant))
    out_path = os.path.join(ROOT, a.out or VARIANTS[str(a.variant)]["out"])
    if a.check:
        if not os.path.isfile(out_path):
            print(f"[relative-manifest] 不存在: {os.path.relpath(out_path, ROOT)}", file=sys.stderr)
            return 1
        old = json.load(open(out_path, encoding="utf-8"))
        if old == doc:
            print(f"[relative-manifest] OK：{os.path.relpath(out_path, ROOT)} 与派生规则一致"
                  f"（{len(doc['recipe']['command'])} 个 token）")
            return 0
        bad: List[str] = []
        _report_diff(old, doc, "", bad)
        print(f"[relative-manifest] 与派生规则不一致：{os.path.relpath(out_path, ROOT)}", file=sys.stderr)
        for b in bad[:40]:
            print(f"  {b}", file=sys.stderr)
        return 1
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"[relative-manifest] 已写出 {os.path.relpath(out_path, ROOT)}（{len(doc['recipe']['command'])} 个 token；"
          f"改动 {len(doc['derived_from']['diff_from_sota']['changed'])} 项，"
          f"环境变量去掉 {len(ENV_REMOVE)} 项）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
