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
import os
import random
from collections import deque
from typing import Any, Deque, Dict, List, Mapping, Optional, Sequence, Tuple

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
    - ``save`` / :meth:`load`：原子落盘与续训恢复（文件格式见 :func:`save_table`；下限是配置，不进落盘的表）。
    """

    def __init__(self, table: Any, *, halflife_iters: float = 10.0,
                 max_rel_change: float = 0.10, min_games: int = 50, pool_iters: int = 4,
                 cold_start_updates: int = -1, cold_max_rel_change: float = 1.0,
                 floor: Any = None,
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
        self.norm_mean = norm_mean
        self.norm_std = norm_std
        self.seat = int(seat)
        self.pool: Deque[Dict[int, Dict[int, float]]] = deque(maxlen=self.pool_iters)
        self.updates = 0
        self.games_seen = 0
        self.last_info: Optional[Dict[str, Any]] = None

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
        self.last_info = info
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
                "floor_turns": len(self.floor) if self.floor else 0}

    # ── 落盘 ──────────────────────────────────────────────────────────

    def save(self, path: str, meta: Optional[Mapping[str, Any]] = None) -> str:
        m = dict(self.params())
        m.update({"updates": int(self.updates), "games_seen": int(self.games_seen)})
        m.update(dict(meta or {}))
        return save_table(path, self.table, meta=m)

    @classmethod
    def load(cls, path: str, **kw: Any) -> "StrengthTreadmill":
        """从 :meth:`save` 写的文件恢复表（续训）；文件里记录的更新次数一并恢复。"""
        table, meta = load_table(path)
        tm = cls(table, **kw)
        tm.updates = int(meta.get("updates", 0) or 0)
        tm.games_seen = int(meta.get("games_seen", 0) or 0)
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
                              frozen_seats: int = 0) -> List[str]:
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
