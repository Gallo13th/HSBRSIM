"""相对对手世界的训练侧跑步机（Part B）：维护人类席的目标强度表。

训练入口（``scripts/train_entity_sync.py``，``--human-board-strength-table`` 非空时启用）每个
iteration 做三件事：

1. 采集前把**当前**的表交给采集（``CollectConfig.human_board_strength_table``），第 k 个人类席在
   回合 τ 的目标 = ``seat_multipliers[k] × table[τ]``；
2. 本轮 batch 到手后调 :meth:`StrengthTreadmill.observe`：用最近 ``pool_iters`` 个 iteration 的
   回合末强度更新表（逐回合取中位数，再与上一轮的表做指数滑动 + 单步限幅），并原子写到
   ``<out>/strength_table.json``；
3. 把表的指纹与各回合的中位数 / 旧值 / 新值写进 history。

**锚（可选）**（``floor``，一张 ``{turn: 强度}`` 的绝对下限表）：给了之后交给采集的表是
``max(指数滑动的表, 下限)``。纯跑步机的目标取 learner 自己的中位数，是自指的：训练到均衡时对手永远处在
它自己的典型水平，名次信号只奖励在自己的分布里偏上，不包含把整体水平抬高的成分（2026-11-24 的 1M 冒烟
里已经看到升本次数变少）。加锚之后，learner 低于下限的那些回合里对手不跟着变弱（变强仍然有回报），
高于下限的回合里才跟着走（往上没有天花板）。指数滑动的状态本身不受下限影响。

**固定表**（``halflife_iters=0``）：表不随 learner 更新，对手强度只由参考表与倍率决定。纯跑步机
（目标取 learner 自己的中位数）在均衡点上对「整体水平」中性——W1 训练到 19M 时对固定对手的配对 Δrank
+0.19 [+0.09, +0.29]（`DECISIONS.md` D-20261124-05），所以现行配方用固定表：参考表取旧封顶世界里对手的
实际强度，席位乘数把它从弱到强排开。``observe`` 仍然统计 learner 的回合末强度（供监控），但不动表。

**棘轮（只升不降）**（``ratchet_human``，一张人类强度的 ``{turn: 强度}`` 表）：交给采集的参考表在
基准表与人类表之间逐回合按对数插值，``base^(1−s) × human^s``。``s = 0`` 就是基准表（与固定表逐位相同），
``s = 1`` 是每个回合都取人类强度。learner 在训练世界里连续 ``ratchet_every`` 个 iteration 的平均名次不高于
``ratchet_rank`` 时 ``s`` 加 ``ratchet_step``，上限 ``ratchet_max_s``；**永不下调**。
动机（D-20261124-10 的结果之后）：目标是在强度上逼近人类高手；固定参考表的后期上限太低，
learner 很快就没有压力。W1 的跑步机会跟着 learner 变弱（对「整体水平」中性）；棘轮只朝一个方向走，
变弱不会被对手迁就。

**冷启动**（前 ``cold_start_updates`` 次更新，默认到窗口填满为止）：样本足够的回合直接取训练 batch
的中位数，不做指数滑动。初值表来自评测面板（贪心策略、2 席 bot、每回合 7 抽 5 的人类席），和训练
世界（采样策略、2 席 learner 镜像、固定 5 席）不是一个分布——实测 SOTA 在训练世界里 t12–t16 的
回合末强度比初值表高 30%–50%；指数滑动一步只走 6.7%，要几十个 iteration 才追得上，这段时间
高回合的对手大多比 learner 自己弱。冷启动让表从第 2 个 iteration 起就贴着训练世界。

表只依赖 learner 自己的回合末强度（:mod:`hsbg.az.train.learner_strength`），与名次无关：对手跟着
learner 的**战团强度**走，不跟着它的胜率走。依据 ``docs/DECISIONS.md`` D-20261123-07 与
``docs/ROADMAP.md`` 第 4 项。

本模块只有纯 Python 状态机（不碰 torch / 引擎），可以在 CPU 上单测。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import random
from collections import deque
from typing import Any, Deque, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from .learner_strength import (DEFAULT_SEAT_MULTIPLIERS, eot_strength_by_game, legacy_cap_conflict,
                               load_table, save_table, table_for_inject, turn_medians,
                               update_table_eot)

#: history 里逐回合记录的回合（其余回合只计入汇总）。
HISTORY_TURNS: Tuple[int, ...] = (3, 6, 8, 10, 12, 14, 16, 18)

#: 表指纹的算法（与 ``parallel_collect.collect_ppo_lockstep`` 写进采集 meta 的
#: ``human_board_strength_table_sha`` 相同，训练时用来核对 worker 用的就是这张表）。
_SHA_LEN = 16


def table_sha(table: Mapping[int, float]) -> str:
    """规范化后按回合排序的 JSON 的 sha256 前 16 位。"""
    canon = json.dumps([[int(t), float(v)] for t, v in sorted((int(k), float(x))
                                                              for k, x in table.items())],
                       separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:_SHA_LEN]


def parse_multipliers(text: Any) -> Tuple[float, ...]:
    """``"0.7,0.9,1.1,1.3,1.5"`` → ``(0.7, 0.9, 1.1, 1.3, 1.5)``；空串 → ``()``。"""
    s = str(text if text is not None else "").strip()
    if not s:
        return ()
    out: List[float] = []
    for tok in s.replace("，", ",").split(","):
        tok = tok.strip()
        if not tok:
            continue
        v = float(tok)
        if not (v == v) or v in (float("inf"), float("-inf")) or v < 0.0:
            raise ValueError(f"--human-board-seat-multipliers 非法（需要有限且 ≥ 0）: {text!r}")
        out.append(v)
    if not out:
        raise ValueError(f"--human-board-seat-multipliers 非法（一个数都没有）: {text!r}")
    return tuple(out)


def permute_multipliers(mults: Sequence[float], rng: random.Random) -> List[float]:
    """把乘数的顺序随机置换一次（训练入口给每个对局做一次，用该局的 human_rng 派生）。

    采集侧注入名单固定时（基线：座位 3–7，升序），按座位序号取乘数等于「座位 3 永远 0.7×、
    座位 7 永远 1.5×」。每局置换一次，策略就学不到「某个座位号 = 弱 / 强」这种在固定阶梯
    评测（各席位同强度）里不成立的先验。``mults`` 至多一个元素时原样返回且不消耗随机数。
    """
    m = [float(x) for x in mults]
    if len(m) <= 1:
        return m
    return [m[j] for j in rng.sample(range(len(m)), len(m))]


class StrengthTreadmill:
    """目标强度表的状态：当前表 + 最近几个 iteration 的回合末强度（滑动窗口）。

    - ``observe(batch)``：把本轮的回合末强度压入窗口，窗口里**全部** iteration 的局一起取
      中位数后更新表（``pool_iters=4``、192 局/iteration 时每个回合约 768 局，晚期回合也够
      ``min_games``）；每轮都更新，所以 ``halflife_iters`` 仍按 iteration 数计；
    - 前 ``cold_start_updates`` 次更新（默认 ``pool_iters`` 次）是冷启动：样本足够的回合直接取
      中位数（见模块说明）；
    - 可选的绝对下限 ``floor``：交给采集的表逐回合取 ``max(滑动的表, 下限)``（见模块说明）；
    - 可选的棘轮 ``ratchet_human``（需要固定基准表）：参考表 = base^(1−s) × human^s，``s`` 只升不降（见模块说明）；
      ``ratchet_min_s`` 是 ``s`` 的下限（启动与续训时都生效）；
    - ``save`` / :meth:`load`：原子落盘与续训恢复（文件格式见 :func:`save_table`；下限是配置，不进落盘的表）。
    """

    def __init__(self, table: Any, *, halflife_iters: float = 10.0,
                 max_rel_change: float = 0.10, min_games: int = 50, pool_iters: int = 4,
                 cold_start_updates: int = -1, cold_max_rel_change: float = 1.0,
                 floor: Any = None,
                 ratchet_human: Any = None, ratchet_every: int = 20, ratchet_rank: float = 4.0,
                 ratchet_step: float = 0.05, ratchet_max_s: float = 1.0, ratchet_s0: float = 0.0,
                 ratchet_min_s: float = 0.0,
                 norm_mean: Any = None, norm_std: Any = None, seat: int = 0):
        if int(pool_iters) < 1:
            raise ValueError(f"pool_iters 需要 ≥ 1，得到 {pool_iters!r}")
        self.table: Dict[int, float] = table_for_inject(table)
        if not (float(halflife_iters) >= 0.0 and float(halflife_iters) == float(halflife_iters)):
            raise ValueError(f"halflife_iters 需要 ≥ 0（0 = 表固定不更新），得到 {halflife_iters!r}")
        self.halflife_iters = float(halflife_iters)
        # 半衰期 0 = 固定表：observe 只统计 learner 的回合末强度（供监控），表本身不动
        self.fixed = bool(self.halflife_iters == 0.0)
        self.max_rel_change = float(max_rel_change)
        self.min_games = int(min_games)
        self.pool_iters = int(pool_iters)
        # 冷启动的更新次数：< 0 表示「到窗口填满为止」（= pool_iters）；0 = 关闭
        self.cold_start_updates = int(0 if self.fixed else (
            self.pool_iters if int(cold_start_updates) < 0 else cold_start_updates))
        self.cold_max_rel_change = float(cold_max_rel_change)
        # 绝对下限（空 = 纯跑步机）。只影响交给采集的表，不影响 self.table（滑动的状态）
        self.floor: Optional[Dict[int, float]] = (table_for_inject(floor) if floor else None)
        # 棘轮（只升不降）：给了人类强度表才启用；基准表必须是固定表（半衰期 0）
        self.human: Optional[Dict[int, float]] = (table_for_inject(ratchet_human) if ratchet_human else None)
        self.ratchet = self.human is not None
        self.ratchet_every = int(ratchet_every)
        self.ratchet_rank = float(ratchet_rank)
        self.ratchet_step = float(ratchet_step)
        self.ratchet_max_s = float(ratchet_max_s)
        self.ratchet_min_s = float(ratchet_min_s)
        self.s = float(ratchet_s0)
        if self.ratchet:
            if not self.fixed:
                raise ValueError("棘轮需要固定基准表：halflife_iters 必须是 0")
            if self.ratchet_every < 1:
                raise ValueError(f"ratchet_every 需要 ≥ 1，得到 {ratchet_every!r}")
            if not (math.isfinite(self.ratchet_rank) and self.ratchet_rank > 0.0):
                raise ValueError(f"ratchet_rank 需要是正数，得到 {ratchet_rank!r}")
            if not (math.isfinite(self.ratchet_step) and self.ratchet_step > 0.0):
                raise ValueError(f"ratchet_step 需要是正数，得到 {ratchet_step!r}")
            if not (0.0 <= self.ratchet_max_s <= 1.0):
                raise ValueError(f"ratchet_max_s 需要在 [0, 1]，得到 {ratchet_max_s!r}")
            if not (0.0 <= self.s <= self.ratchet_max_s):
                raise ValueError(f"ratchet_s0 需要在 [0, ratchet_max_s]，得到 {ratchet_s0!r}")
            if not (0.0 <= self.ratchet_min_s <= self.ratchet_max_s):
                raise ValueError(f"ratchet_min_s 需要在 [0, ratchet_max_s]，得到 {ratchet_min_s!r}")
        elif self.ratchet_min_s != 0.0:
            raise ValueError(f"ratchet_min_s 只在棘轮模式下有效（需要 ratchet_human），得到 {ratchet_min_s!r}")
        self.rank_window: List[Tuple[int, float]] = []       # 窗口里每个 iteration 的 (局数, 名次和)
        self.ratchet_events: List[Dict[str, Any]] = []
        self._apply_floor()            # 初值低于下限时从下限起（没有可清的窗口，只记事件）
        self.norm_mean = norm_mean
        self.norm_std = norm_std
        self.seat = int(seat)
        self.pool: Deque[Dict[int, Dict[int, float]]] = deque(maxlen=self.pool_iters)
        self.updates = 0
        self.observations = 0
        self.games_seen = 0
        self.last_info: Optional[Dict[str, Any]] = None
        self.last_rank: Optional[Dict[str, Any]] = None

    # ── 更新 ──────────────────────────────────────────────────────────

    def in_cold_start(self) -> bool:
        """本次更新是否属于冷启动（按**更新前**的次数判断）；固定表恒为 False。"""
        return (not self.fixed) and self.updates < self.cold_start_updates

    def observe_fixed(self, batch: Any) -> Dict[str, Any]:
        """固定表：只统计 learner 的回合末强度（窗口里全部局的中位数），表不动。"""
        eot = eot_strength_by_game(batch, norm_mean=self.norm_mean, norm_std=self.norm_std,
                                   seat=self.seat)
        self.pool.append(eot)
        med = turn_medians(list(self.pool))
        turns: Dict[str, Dict[str, Any]] = {}
        for t, rec in med.items():
            prev = self.table.get(int(t))
            turns[str(t)] = {"n": int(rec["n"]), "median": float(rec["median"]), "prev": prev,
                             "new": prev, "limited": False,
                             "status": "fixed" if prev is not None else "no_table_entry"}
        info: Dict[str, Any] = {"fixed": True, "cold_start": False, "pool_iters": int(len(self.pool)),
                                "games": int(len(eot)), "turns": turns}
        self.games_seen += int(len(eot))
        self.observations += 1
        self.last_info = info
        self.last_rank = None
        if self.ratchet:
            self.last_rank = self._ratchet_observe(batch)
            if self.last_rank is not None:
                info["learner_rank"] = self.last_rank
        return info

    def _apply_floor(self) -> bool:
        """``s`` 的下限：低于 ``ratchet_min_s`` 就抬到下限，记一条 ``kind="floor"`` 的事件，
        并清空没判定的窗口（窗口里的局是在旧表下采集的，名次不能与新表下的混在一起）。返回是否抬过。
        """
        if not self.ratchet or self.s >= self.ratchet_min_s - 1e-12:
            return False
        before = float(self.s)
        self.s = float(self.ratchet_min_s)
        self.rank_window = []
        # 构造时 observations 还没初始化（第一次观测之前的下限），用 getattr
        self.ratchet_events.append({"observation": int(getattr(self, "observations", 0)), "games": 0,
                                    "mean_rank": None, "s_before": before, "s_after": float(self.s),
                                    "raised": True, "kind": "floor"})
        return True

    def _ratchet_observe(self, batch: Any) -> Optional[Dict[str, Any]]:
        """棘轮一步：把本轮 learner 的终局名次记进窗口；窗口满了就判定是否上调 ``s``。

        名次取自 batch（每局一个终局名次，1 = 最好；训练世界里 8 席）。返回本轮的名次统计与判定结果
        （batch 里没有名次时返回 ``None``）。
        """
        ranks = getattr(batch, "ranks", None)
        gids = getattr(batch, "game_ids", None)
        seats = getattr(batch, "seats", None)
        if ranks is None or gids is None:
            return None
        ranks = np.asarray(ranks, dtype=np.float64).reshape(-1)
        gids = np.asarray(gids, dtype=np.int64).reshape(-1)
        if ranks.size == 0 or ranks.size != gids.size:
            return None
        if seats is not None and np.asarray(seats).reshape(-1).size == ranks.size:
            keep = np.asarray(seats, dtype=np.int64).reshape(-1) == self.seat
            ranks, gids = ranks[keep], gids[keep]
        if ranks.size == 0:
            return None
        last: Dict[int, float] = {}
        for gi, rk in zip(gids.tolist(), ranks.tolist()):      # 同一局的名次相同；留一条即可
            last[gi] = float(rk)
        vals = np.asarray(list(last.values()), dtype=np.float64)
        self.rank_window.append((int(vals.size), float(vals.sum())))
        info: Dict[str, Any] = {"games": int(vals.size), "rank_mean": float(vals.mean()),
                                "s": float(self.s), "window_iters": int(len(self.rank_window))}
        wn = sum(w[0] for w in self.rank_window)
        info["window_mean_rank"] = (sum(w[1] for w in self.rank_window) / wn) if wn else None
        if len(self.rank_window) >= self.ratchet_every:
            mean = float(info["window_mean_rank"])
            ev: Dict[str, Any] = {"observation": int(self.observations), "games": int(wn),
                                  "mean_rank": mean, "s_before": float(self.s),
                                  "s_after": float(self.s), "raised": False}
            # 按整数步推进（floor(s / step) + 1）：不用 s + step，避免 0.1 累加十次得到 0.999… 而多走一步
            if mean <= self.ratchet_rank and self.s < self.ratchet_max_s - 1e-12:
                nxt = (math.floor(self.s / self.ratchet_step + 0.5) + 1) * self.ratchet_step
                self.s = float(min(self.ratchet_max_s, nxt))
                ev.update(s_after=self.s, raised=bool(self.s > ev["s_before"] + 1e-12))
            self._apply_floor()         # 常规情况下是空操作（s 不会低于下限）
            self.ratchet_events.append(ev)
            self.rank_window = []
            info["check"] = ev
            info["s"] = float(self.s)
        return info

    def observe(self, batch: Any) -> Dict[str, Any]:
        """用本轮的 batch 更新表，返回 ``info``（逐回合的 n / median / prev / new / limited / status）。

        常规：指数滑动 + 单步限幅。冷启动期间，样本足够的回合在滑动之后**直接换成**中位数
        （仍受 ``cold_max_rel_change`` 的限幅），状态记 ``replaced_cold_start``。
        """
        if self.fixed:
            return self.observe_fixed(batch)
        cold = self.in_cold_start()
        eot = eot_strength_by_game(batch, norm_mean=self.norm_mean, norm_std=self.norm_std,
                                   seat=self.seat)
        self.pool.append(eot)
        self.table, info = update_table_eot(
            self.table, list(self.pool), halflife_iters=self.halflife_iters,
            max_rel_change=self.max_rel_change, min_games=self.min_games)
        if cold:
            for t, rec in (info.get("turns") or {}).items():
                if rec.get("status") != "updated":
                    continue
                med, prev = float(rec["median"]), float(rec["prev"])
                new = med
                if prev > 0.0:
                    lo, hi = prev * (1.0 - self.cold_max_rel_change), prev * (1.0 + self.cold_max_rel_change)
                    new = min(max(med, lo), hi)
                self.table[int(t)] = float(new)
                rec["new"], rec["status"] = float(new), "replaced_cold_start"
                rec["limited"] = bool(new != med)
        info["cold_start"] = bool(cold)
        self.updates += 1
        self.games_seen += int(len(eot))
        self.last_info = info
        return info

    # ── 读 ──────────────────────────────────────────────────────────

    def effective_table(self) -> Dict[int, float]:
        """交给 ``CollectConfig.human_board_strength_table`` 的表：滑动的表，逐回合与下限取大（拷贝）。

        只在一边出现的回合照用那一边的值（下限里有而滑动表里还没有的回合，用下限）。
        """
        out: Dict[int, float] = {int(t): float(v) for t, v in self.table.items()}
        if self.ratchet and self.s > 0.0:
            # 对数插值：base^(1−s) × human^s。s = 0 走上面的原样拷贝（与固定表逐位相同）。
            # 只在一边出现的回合、或基准值为 0 的回合（插值没有定义）：取有值的那一边 / 基准值。
            assert self.human is not None
            for t in set(self.table) | set(self.human):
                b, h = self.table.get(int(t)), self.human.get(int(t))
                if b is None:
                    out[int(t)] = float(h)
                elif h is None or b <= 0.0 or h <= 0.0:
                    out[int(t)] = float(b)
                else:
                    out[int(t)] = math.exp((1.0 - self.s) * math.log(b) + self.s * math.log(h))
        if self.floor:
            for t, f in self.floor.items():
                if out.get(int(t)) is None or float(f) > out[int(t)]:
                    out[int(t)] = float(f)
        return out

    def table_for_cfg(self) -> Dict[int, float]:
        """同 :meth:`effective_table`（JSON 往返后键是字符串）。"""
        return self.effective_table()

    def anchored_turns(self) -> List[int]:
        """下限高于滑动表的回合（升序）；没有下限时是空表。"""
        if not self.floor:
            return []
        return sorted(int(t) for t, f in self.floor.items()
                      if self.table.get(int(t)) is None or float(f) > float(self.table[int(t)]))

    def sha(self) -> str:
        """交给采集的表的指纹（与采集 meta 的 ``human_board_strength_table_sha`` 同一算法）。"""
        return table_sha(self.effective_table())

    def ema_sha(self) -> str:
        return table_sha(self.table)

    def history_entry(self, info: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        """history.jsonl 的 ``relative_world`` 段：表指纹、窗口局数、若干回合的更新明细。

        ``info`` 是本轮 :meth:`observe` 的返回值（还没更新过的第一轮传 ``None``）。
        """
        info = info if info is not None else {}
        turns = (info or {}).get("turns") or {}
        n_lim = sum(1 for rec in turns.values() if rec.get("limited"))
        status: Dict[str, int] = {}
        for rec in turns.values():
            st = str(rec.get("status"))
            status[st] = status.get(st, 0) + 1
        anchored = self.anchored_turns()
        out: Dict[str, Any] = {
            "table_sha": self.sha(),
            "ema_sha": self.ema_sha(),
            "anchored_turns": anchored,
            "table_updates": int(self.updates),
            "pool_iters": int(len(self.pool)),
            "pool_games": int(sum(len(e) for e in self.pool)),
            "games_seen": int(self.games_seen),
            "fixed": bool(self.fixed),
            "cold_start": bool(self.updates <= self.cold_start_updates and self.cold_start_updates > 0),
            "limited_turns": int(n_lim),
            "status_counts": status,
            "turns": {},
        }
        if self.ratchet:      # 只在棘轮模式下多两个键（其它模式的 history 结构不变）
            out["learner_rank_mean"] = (self.last_rank or {}).get("rank_mean")
            out["ratchet"] = {
                "s": float(self.s), "window_iters": int(len(self.rank_window)),
                "window_mean_rank": (self.last_rank or {}).get("window_mean_rank"),
                "checks": int(len(self.ratchet_events)),
                "last_check": (self.ratchet_events[-1] if self.ratchet_events else None)}
        eff = self.effective_table()
        for t in HISTORY_TURNS:
            if t in eff:
                rec = turns.get(str(t))
                entry: Dict[str, Any] = {"table": float(eff[t])}
                if self.table.get(t) is None or eff[t] != self.table[t]:
                    entry["ema"] = None if self.table.get(t) is None else float(self.table[t])
                out["turns"][str(t)] = {
                    **entry,
                    **({} if rec is None else {k: rec.get(k) for k in
                                               ("n", "median", "prev", "limited", "status")}),
                }
        return out

    def params(self) -> Dict[str, Any]:
        return {"halflife_iters": self.halflife_iters, "max_rel_change": self.max_rel_change,
                "min_games": self.min_games, "pool_iters": self.pool_iters, "seat": self.seat,
                "cold_start_updates": self.cold_start_updates,
                "cold_max_rel_change": self.cold_max_rel_change,
                "floor_turns": len(self.floor) if self.floor else 0,
                **({"ratchet_every": self.ratchet_every, "ratchet_rank": self.ratchet_rank,
                    "ratchet_step": self.ratchet_step, "ratchet_max_s": self.ratchet_max_s,
                    "ratchet_min_s": self.ratchet_min_s}
                   if self.ratchet else {})}

    # ── 落盘 ──────────────────────────────────────────────────────────

    def save(self, path: str, meta: Optional[Mapping[str, Any]] = None) -> str:
        m = dict(self.params())
        m.update({"updates": int(self.updates), "games_seen": int(self.games_seen),
                  "observations": int(self.observations)})
        if self.ratchet:      # 棘轮的状态随表落盘：s、没判定的窗口、判定记录
            m["ratchet_state"] = {"s": float(self.s),
                                  "window": [[int(n), float(sm)] for n, sm in self.rank_window],
                                  "events": list(self.ratchet_events)}
        m.update(dict(meta or {}))
        return save_table(path, self.table, meta=m)

    @classmethod
    def load(cls, path: str, **kw: Any) -> "StrengthTreadmill":
        """从 :meth:`save` 写的文件恢复表（续训）；文件里记录的更新次数一并恢复。"""
        table, meta = load_table(path)
        tm = cls(table, **kw)
        tm.updates = int(meta.get("updates", 0) or 0)
        tm.games_seen = int(meta.get("games_seen", 0) or 0)
        tm.observations = int(meta.get("observations", 0) or 0)
        rs = meta.get("ratchet_state")
        if tm.ratchet and isinstance(rs, dict):       # 只在本次也启用棘轮时恢复
            tm.s = float(rs.get("s", tm.s))
            tm.rank_window = [(int(n), float(sm)) for n, sm in (rs.get("window") or [])]
            tm.ratchet_events = [dict(e) for e in (rs.get("events") or [])]
            tm._apply_floor()        # 下限高于落盘的 s（课程中途抬下限）：抬上去，旧窗口作废
        return tm


def collect_summary(collect_meta: Mapping[str, Any]) -> Dict[str, Any]:
    """从一轮采集的 meta 里挑出相对对手世界的可观测项（没有这些键时返回空字典）。

    逐回合的缩放事件（``human_scale_by_turn``）不进 meta，这里只有汇总计数。
    """
    keys = ("human_board_strength_mode", "human_board_strength_factor",
            "human_board_strength_table_sha", "human_board_seat_multipliers",
            "human_board_seat_multipliers_shuffled", "human_board_split",
            "human_scale_mode", "human_scale_count", "human_scale_changed",
            "human_scale_floored", "human_scale_nearest_table")
    return {k: collect_meta[k] for k in keys if k in collect_meta}


# ────────────────────────── 训练入口用的两个纯函数 ──────────────────────────

#: 跑步机在训练输出目录里的表（每个 iteration 原子更新；续训时从它恢复）。
RUN_TABLE_NAME = "strength_table.json"


def resolve_table_source(out_dir: str, init_path: str, start_iter: int) -> Tuple[str, str]:
    """跑步机的起点表 → ``(路径, 来源)``。

    续训（``start_iter > 0``）且 ``<out>/strength_table.json`` 已存在时用它（``"resumed"``）；
    其余情况用清单给的初值表（``"init"``）。表文件比模型快照新几个 iteration 也无妨：
    它本来就是平滑过的。
    """
    run_table = os.path.join(out_dir, RUN_TABLE_NAME)
    if int(start_iter) > 0 and os.path.isfile(run_table):
        return run_table, "resumed"
    return str(init_path), "init"


def check_relative_world_args(*, strength_table: str = "", human_boards: str = "",
                              human_board_p: float = 0.0, lockstep: int = 0, processes: int = 0,
                              multipliers: Sequence[float] = (), shuffle: int = 0,
                              halflife: float = 10.0, max_rel_change: float = 0.10,
                              min_games: int = 50, pool_iters: int = 4, cold_start: int = -1,
                              floor: str = "", use_checkpoint: int = 0, frozen_opponent: str = "",
                              frozen_seats: int = 0,
                              ratchet_table: str = "", ratchet_every: int = 20,
                              ratchet_rank: float = 4.0, ratchet_step: float = 0.05,
                              ratchet_max_s: float = 1.0, ratchet_s0: float = 0.0,
                              ratchet_min_s: float = 0.0) -> List[str]:
    """训练入口里相对对手世界参数的校验，返回错误列表（空 = 通过）。

    目标强度模式关闭、乘数与置换都没给、``use_checkpoint=0`` 时恒通过（默认路径不设限）。
    legacy 封顶的环境变量在这里读（:func:`learner_strength.legacy_cap_conflict`）。
    """
    errs: List[str] = []
    table_on = bool(str(strength_table or "").strip())
    mults = tuple(multipliers or ())
    if not table_on and (mults or int(shuffle)):
        errs.append("--human-board-seat-multipliers / --human-board-seat-mult-shuffle 只在给了 "
                    "--human-board-strength-table（目标强度模式）时生效，否则它们会被静默忽略")
    if int(cold_start) < -1:
        errs.append(f"--human-board-strength-cold-start 需要 ≥ 0（或 -1 = 等于 pool-iters），得到 {cold_start!r}")
    if str(floor or "").strip():
        if not table_on:
            errs.append("--human-board-strength-floor 只在给了 --human-board-strength-table（目标强度模式）时生效")
        else:
            fpath = str(floor).strip()
            if not os.path.isfile(fpath):
                errs.append(f"--human-board-strength-floor 文件不存在: {fpath}")
            else:
                try:
                    load_table(fpath)
                except (ValueError, OSError, json.JSONDecodeError) as exc:
                    errs.append(f"--human-board-strength-floor 不是强度表: {fpath}（{exc}）")
    # 棘轮（只升不降）：需要目标强度模式 + 固定基准表；人类表要存在且是强度表；参数逐项校验
    if str(ratchet_table or "").strip():
        rpath = str(ratchet_table).strip()
        if not table_on:
            errs.append("--human-board-ratchet-table 只在给了 --human-board-strength-table（目标强度模式）时生效")
        elif float(halflife) != 0.0:
            errs.append("--human-board-ratchet-table 需要固定基准表：--human-board-strength-halflife 0")
        if int(ratchet_every) < 1:
            errs.append(f"--human-board-ratchet-every 需要 ≥ 1，得到 {ratchet_every!r}")
        if not (float(ratchet_rank) > 0.0 and float(ratchet_rank) == float(ratchet_rank)):
            errs.append(f"--human-board-ratchet-rank 需要是正数，得到 {ratchet_rank!r}")
        if not (float(ratchet_step) > 0.0 and float(ratchet_step) == float(ratchet_step)):
            errs.append(f"--human-board-ratchet-step 需要是正数，得到 {ratchet_step!r}")
        if not (0.0 <= float(ratchet_max_s) <= 1.0):
            errs.append(f"--human-board-ratchet-max-s 需要在 [0, 1]，得到 {ratchet_max_s!r}")
        elif not (0.0 <= float(ratchet_s0) <= float(ratchet_max_s)):
            errs.append(f"--human-board-ratchet-s0 需要在 [0, --human-board-ratchet-max-s]，得到 {ratchet_s0!r}")
        if not (0.0 <= float(ratchet_min_s) <= float(ratchet_max_s)):
            errs.append(f"--human-board-ratchet-min-s 需要在 [0, --human-board-ratchet-max-s]，得到 {ratchet_min_s!r}")
        if not os.path.isfile(rpath):
            errs.append(f"--human-board-ratchet-table 文件不存在: {rpath}")
        else:
            try:
                load_table(rpath)
            except (ValueError, OSError, json.JSONDecodeError) as exc:
                errs.append(f"--human-board-ratchet-table 不是强度表: {rpath}（{exc}）")
    elif float(ratchet_min_s) != 0.0:
        errs.append("--human-board-ratchet-min-s 只在给了 --human-board-ratchet-table 时生效")
    if table_on:
        if not (str(human_boards or "").strip() and float(human_board_p) > 0.0):
            errs.append("--human-board-strength-table 需要人类盘面注入：--human-boards 与 --human-board-p > 0")
        if not (int(lockstep) == 1 and int(processes) > 1):
            errs.append("--human-board-strength-table 只在 --lockstep 1 且 --processes > 1 的采集路径生效")
        cap = legacy_cap_conflict(1)
        if cap is not None:
            errs.append(cap)
        if not (float(halflife) >= 0.0 and float(halflife) == float(halflife)):
            errs.append(f"--human-board-strength-halflife 需要 ≥ 0（0 = 表固定不更新），得到 {halflife!r}")
        if not (float(max_rel_change) >= 0.0 and float(max_rel_change) == float(max_rel_change)):
            errs.append(f"--human-board-strength-max-step 需要 ≥ 0，得到 {max_rel_change!r}")
        if int(min_games) < 1:
            errs.append(f"--human-board-strength-min-games 需要 ≥ 1，得到 {min_games!r}")
        if int(pool_iters) < 1:
            errs.append(f"--human-board-strength-pool-iters 需要 ≥ 1，得到 {pool_iters!r}")
        path = str(strength_table).strip()
        if not os.path.isfile(path):
            errs.append(f"--human-board-strength-table 文件不存在: {path}")
        else:
            try:
                load_table(path)
            except (ValueError, OSError, json.JSONDecodeError) as exc:
                errs.append(f"--human-board-strength-table 不是目标强度表: {path}（{exc}）")
    if int(shuffle) not in (0, 1) or (int(shuffle) and len(mults) <= 1):
        errs.append("--human-board-seat-mult-shuffle 取 0 / 1；取 1 时需要至少两个乘数，否则没有东西可置换")
    if int(use_checkpoint) not in (0, 1):
        errs.append(f"--frozen-seats-use-checkpoint 取 0 / 1，得到 {use_checkpoint!r}")
    if int(use_checkpoint) == 1 and not (str(frozen_opponent or "").strip() and int(frozen_seats) > 0):
        errs.append("--frozen-seats-use-checkpoint 1 需要 --frozen-opponent 与 --frozen-seats > 0")
    return errs


__all__ = ["DEFAULT_SEAT_MULTIPLIERS", "HISTORY_TURNS", "RUN_TABLE_NAME", "StrengthTreadmill",
           "check_relative_world_args", "collect_summary", "parse_multipliers", "permute_multipliers",
           "resolve_table_source", "table_sha"]
