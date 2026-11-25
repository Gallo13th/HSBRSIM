#!/usr/bin/env python3
"""强度阶梯：对 ``--levels``（默认 ``0.5,1,2,4``）各跑一个分片面板，量 learner 的名次随
对手强度的变化，并算出 ``L50``（mean_rank = 4.5 对应的 level）。

每个 level 调一次 ``scripts/eval_panel_sharded.py``：目标强度模式 ``--human-board-level L``
（目标 = L × 参考乘数 × 表[turn]；默认参考乘数 1.15、表取自 ``--human-board-reference-table``、下限 5.0，即现行
封顶的数值）。**以人类强度为参照的阶梯**：``--reference-table data/human_reference_p50.json
--reference-factor 1.0 --levels 0.25,0.5,1,2``，此时 level 是人类高手（10k+ MMR 玩家回合末战团强度的
中位数）的几倍，``L50`` 是 learner 与这个倍数的对手打成平手时的倍数——离人类高手有多近的直接读数。
``--cap none``（与 legacy 封顶互斥）、``per_game``。其余参数原样透传
（``--checkpoint`` / ``--games`` / ``--seed-base`` / ``--shards`` / ``--devices`` /
``--human-boards`` / ``--human-board-split`` ……）。

用法::

  python scripts/eval_ladder.py --checkpoint runs/x/model.pt --games 2560 --seed-base 520000 \\
      --shards 16 --devices cuda:0,cuda:1,cuda:2,cuda:3 --out-dir runs/eval_v2/d0_ladder \\
      --human-boards data/real_library/library_real_quasi_full.jsonl \\
      --human-board-seats 5 --human-board-p 0.9 --human-board-fidelity full --human-board-sample p75 \\
      --human-board-split evaluation [--compare REF_LADDER.json]

产出（``--out-dir`` 下）：

- ``level_<L>/``：该 level 的分片面板（``panel.json`` / ``panel.rows.jsonl`` / ``panel.env.json``）；
- ``ladder.json``：每个 level 的 mean_rank / top4 / win / survive12 / tier 指标与标准误
  （逐局 bootstrap，各 level 用**同一组**重采样下标——seed 相同，所以是配对的）、``L50``、
  可选的逐 level 配对比较；
- ``LADDER.md``：上面这些的一页表格。

``L50``：按 ``log2(level)`` 在相邻两个 level 之间线性插值到 ``mean_rank = 4.5``。最小 level 的
mean_rank 已经 ≥ 4.5 时写「< 最小 level」，最大 level 仍 ≤ 4.5 时写「> 最大 level」；
各 level 之间不单调时取最低 level 处的第一次上穿，并标 ``monotone=false``。
"""

from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import subprocess
import sys
import time
import warnings
from typing import Any, Dict, List, Optional, Sequence

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from scripts.eval_panel_sharded import (MIN_BOOTSTRAP, paired_compare, panel_series,  # noqa: E402
                                    rewrite_note)

SHARDED = os.path.join("scripts", "eval_panel_sharded.py")

#: 阶梯面板里逐局重算并给标准误的指标；``_PANEL_KEY`` 是它们在 quality_monitor 输出里的键
#: （点估计必须逐项相同，``_check_point`` 会核对）
_MEAN_KEYS = ("mean_rank", "top4", "win", "survive12", "tier_ge4_ratio", "tier_ge3_t12_ratio",
              "tier_ge4_t15_ratio", "upgrades_mean")
_MEDIAN_KEYS = ("tier_p50_t12", "tier_p50_t15", "learner_turn_p50", "max_tier_p50")
_RATIO_KEYS = ("tier_ge4_turn_ratio",)
#: 只在阶梯里给、面板 JSON 没有同名键的指标：该回合**还活着**的局的 tier 中位数。
#: 面板的 ``tier_p50_tN`` 取该回合全部逐局行（learner 淘汰后引擎仍然每回合向 0 号座位要动作，
#: ``_play`` 会记下这些 ``alive=False`` 的回合行），所以另给一个只算存活局的版本。
_ALIVE_KEYS = ("tier_p50_t12_alive", "tier_p50_t15_alive")
ALL_METRICS = _MEAN_KEYS + _MEDIAN_KEYS + _RATIO_KEYS + _ALIVE_KEYS
_PANEL_KEY = {
    "mean_rank": "mean_rank", "top4": "top4", "win": "win",
    "survive12": "survive_t12_ratio", "tier_ge4_ratio": "tier_ge4_ratio",
    "tier_ge3_t12_ratio": "tier_ge3_t12_ratio", "tier_ge4_t15_ratio": "tier_ge4_t15_ratio",
    "upgrades_mean": "upgrades_per_game_mean", "tier_p50_t12": "tier_p50_t12",
    "tier_p50_t15": "tier_p50_t15", "learner_turn_p50": "learner_turn_p50",
    "max_tier_p50": "max_tier_p50", "tier_ge4_turn_ratio": "tier_ge4_turn_ratio",
}
#: 表格里按百分比（± 百分点）显示的指标
_PCT_KEYS = frozenset(("top4", "win", "survive12", "tier_ge4_ratio", "tier_ge3_t12_ratio",
                       "tier_ge4_t15_ratio", "tier_ge4_turn_ratio"))


# ────────────────────────── 逐局量 ──────────────────────────


def per_game(rows: Sequence[dict]) -> Dict[str, np.ndarray]:
    """逐局原始行 -> 每局一个值的各个量（定义与 quality_monitor.aggregate 逐项相同）。"""
    n = len(rows)

    def f() -> np.ndarray:
        return np.zeros(n, dtype=np.float64)

    rank, alive_turn, max_tier, upgrades = f(), f(), f(), f()
    tier12, tier15 = f(), f()
    has12 = np.zeros(n, dtype=bool)       # 该回合有逐局行（含 learner 已淘汰后的行）
    has15 = np.zeros(n, dtype=bool)
    alive12 = np.zeros(n, dtype=bool)     # 该回合 learner 还活着
    alive15 = np.zeros(n, dtype=bool)
    ge3_12, ge4_15 = np.zeros(n, dtype=bool), np.zeros(n, dtype=bool)
    alive_n, tier4_n = f(), f()
    for i, r in enumerate(rows):
        rank[i] = int(r["placement"])
        upgrades[i] = int(r.get("upgrades", 0) or 0)
        alive_turn[i] = max((int(x["turn"]) for x in r["turns"]
                             if bool(x.get("alive", True))), default=0)
        max_tier[i] = max((int(x["tier"]) for x in r["turns"]), default=0)
        for x in r["turns"]:
            t = int(x.get("turn", 0))
            al = bool(x.get("alive", True))
            tier = int(x.get("tier", 0))
            if al:
                alive_n[i] += 1.0
                if tier >= 4:
                    tier4_n[i] += 1.0
            if t == 12:
                has12[i] = True          # 面板的 by_turn 不筛 alive
                tier12[i] = tier
                if al:
                    alive12[i] = True
                    ge3_12[i] = tier >= 3
            if t == 15:
                has15[i] = True
                tier15[i] = tier
                if al:
                    alive15[i] = True
                    ge4_15[i] = tier >= 4
    return {"rank": rank, "alive_turn": alive_turn, "max_tier": max_tier,
            "upgrades": upgrades, "tier12": tier12, "tier15": tier15,
            "has12": has12, "has15": has15, "alive12": alive12, "alive15": alive15,
            "ge3_12": ge3_12, "ge4_15": ge4_15, "alive_n": alive_n, "tier4_n": tier4_n}


def stats_over(g: Dict[str, np.ndarray], idx: np.ndarray) -> Dict[str, np.ndarray]:
    """按 ``idx``（B × n）重采样后逐行算各指标（返回 B 维数组；``idx`` 可以只有一行）。"""
    rank = g["rank"][idx]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)      # 整行 NaN 的 nanmedian
        out = {
            "mean_rank": rank.mean(axis=1),
            "top4": (rank <= 4).mean(axis=1),
            "win": (rank == 1).mean(axis=1),
            "survive12": (g["alive_turn"][idx] >= 12).mean(axis=1),
            "tier_ge4_ratio": (g["max_tier"][idx] >= 4).mean(axis=1),
            "tier_ge3_t12_ratio": g["ge3_12"][idx].mean(axis=1),
            "tier_ge4_t15_ratio": g["ge4_15"][idx].mean(axis=1),
            "upgrades_mean": g["upgrades"][idx].mean(axis=1),
            "tier_p50_t12": np.nanmedian(np.where(g["has12"][idx], g["tier12"][idx], np.nan),
                                         axis=1),
            "tier_p50_t15": np.nanmedian(np.where(g["has15"][idx], g["tier15"][idx], np.nan),
                                         axis=1),
            "tier_p50_t12_alive": np.nanmedian(np.where(g["alive12"][idx], g["tier12"][idx], np.nan),
                                               axis=1),
            "tier_p50_t15_alive": np.nanmedian(np.where(g["alive15"][idx], g["tier15"][idx], np.nan),
                                               axis=1),
            "learner_turn_p50": np.median(g["alive_turn"][idx], axis=1),
            "max_tier_p50": np.median(g["max_tier"][idx], axis=1),
            "tier_ge4_turn_ratio": (g["tier4_n"][idx].sum(axis=1)
                                    / np.maximum(g["alive_n"][idx].sum(axis=1), 1.0)),
        }
    return out


def _is_nan(x: Any) -> bool:
    try:
        return x is None or (isinstance(x, float) and math.isnan(x))
    except (TypeError, ValueError):
        return False


def _check_point(g: Dict[str, np.ndarray], panel: dict) -> List[str]:
    """用全量下标重算一遍，必须与面板 JSON 的点估计逐项相同；返回不一致的描述。"""
    st = stats_over(g, np.arange(g["rank"].size)[None, :])
    bad = []
    for name, key in _PANEL_KEY.items():
        mine, ref = float(st[name][0]), panel.get(key)
        if _is_nan(mine) and ref is None:
            continue
        if _is_nan(mine) != (ref is None) or (ref is not None and abs(mine - float(ref)) > 1e-9):
            bad.append(f"{name}: 阶梯 {mine!r} vs 面板 {ref!r}")
    return bad


def _se(x: np.ndarray) -> Optional[float]:
    x = x[np.isfinite(x)]
    return float(x.std(ddof=1)) if x.size > 1 else None


def _ci(x: np.ndarray) -> Optional[List[float]]:
    x = x[np.isfinite(x)]
    return [float(np.percentile(x, 2.5)), float(np.percentile(x, 97.5))] if x.size else None


def _clean(v: Any) -> Any:
    """numpy 标量 -> Python 标量，NaN -> None（JSON 里不写 NaN）。"""
    if isinstance(v, np.generic):
        v = v.item()
    if isinstance(v, float) and math.isnan(v):
        return None
    return v


# ────────────────────────── L50 ──────────────────────────


def l50_from_means(levels: Sequence[float], mean_ranks: Sequence[float], target: float) -> dict:
    """mean_rank 随 level 的折线上 ``mean_rank = target`` 的 level（按 log2(level) 线性插值）。

    返回 ``{"status": ok|below_min|above_max|no_crossing|single_level, "level", "log2",
    "bracket": [lo, hi] | None, "monotone": bool}``。``below_min`` = 最小 level 的 mean_rank
    已经 ≥ target（L50 比最小 level 还小）；``above_max`` = 最大 level 仍 ≤ target。
    """
    pts = sorted(zip([float(x) for x in levels], [float(y) for y in mean_ranks]))
    xs = [math.log2(l) for l, _ in pts]
    ys = [y for _, y in pts]
    mono = all(ys[i] <= ys[i + 1] for i in range(len(ys) - 1))
    out: Dict[str, Any] = {"target_mean_rank": float(target), "monotone": bool(mono)}
    if len(pts) < 2:
        out.update(status="single_level", level=None, log2=None, bracket=None)
        return out
    if ys[0] >= target:
        out.update(status="below_min", level=None, log2=None, bracket=None)
        return out
    if ys[-1] <= target:
        out.update(status="above_max", level=None, log2=None, bracket=None)
        return out
    for i in range(len(pts) - 1):
        if ys[i] <= target < ys[i + 1]:
            x = xs[i] + (target - ys[i]) * (xs[i + 1] - xs[i]) / (ys[i + 1] - ys[i])
            out.update(status="ok", level=float(2.0 ** x), log2=float(x),
                       bracket=[pts[i][0], pts[i + 1][0]])
            return out
    out.update(status="no_crossing", level=None, log2=None, bracket=None)
    return out


def l50_log2_replicates(levels: Sequence[float], Y: np.ndarray, target: float) -> np.ndarray:
    """逐次重采样的 L50（**log2 单位**；无定义的重采样为 NaN）。

    ``Y``：B × K，每行一次重采样、每列一个 level（与 ``levels`` 同序，内部会按 level 排序）。
    无定义 = 最小 level 的 mean_rank 已经 ≥ ``target``、最大 level 仍 ≤ ``target``，
    或各 level 之间没有上穿目标。
    """
    order = np.argsort(np.asarray(levels, dtype=np.float64))
    lv = [float(levels[i]) for i in order]
    Ym = np.atleast_2d(np.asarray(Y, dtype=np.float64))[:, order]
    xs = [math.log2(l) for l in lv]
    B, K = Ym.shape
    if K < 2:
        return np.full(B, np.nan)
    below = Ym[:, 0] >= target
    above = Ym[:, -1] <= target
    x = np.full(B, np.nan)
    for i in range(K - 1):
        y0, y1 = Ym[:, i], Ym[:, i + 1]
        hit = (~below) & (~above) & np.isnan(x) & (y0 <= target) & (y1 > target)
        if not hit.any():
            continue
        with np.errstate(divide="ignore", invalid="ignore"):
            xi = xs[i] + (target - y0) * (xs[i + 1] - xs[i]) / (y1 - y0)
        x[hit] = xi[hit]
    return x


def l50_bootstrap(levels: Sequence[float], mean_ranks_b: np.ndarray, target: float) -> dict:
    """逐次重采样的 L50（向量化）：95% 区间 + 「超出范围 / 没有上穿」的重采样占比。

    ``mean_ranks_b``：B × K，每列一个 level（与 ``levels`` 同序，内部会按 level 排序）。
    """
    Y = np.asarray(mean_ranks_b, dtype=np.float64)
    if Y.ndim != 2 or Y.shape[1] < 2:
        return {"ci95": None, "log2_ci95": None, "share": {"single_level": 1.0}}
    order = np.argsort(np.asarray(levels, dtype=np.float64))
    Y = Y[:, order]
    x = l50_log2_replicates(levels, Y, target)
    ok = np.isfinite(x)
    below = Y[:, 0] >= target
    above = Y[:, -1] <= target
    none = (~below) & (~above) & (~ok)
    return {"ci95": _ci(2.0 ** x[ok]), "log2_ci95": _ci(x[ok]),
            "share": {"ok": float(ok.mean()), "below_min": float(below.mean()),
                      "above_max": float(above.mean()), "no_crossing": float(none.mean())}}


def l50_text(l50: dict, levels: Sequence[float]) -> str:
    """L50 的一句话说明（MD 用）。"""
    lv = sorted(float(x) for x in levels)
    st = l50.get("status")
    if st == "ok":
        ci = l50.get("ci95")
        s = (f"L50 = {l50['level']:.3g}（log2 = {l50['log2']:+.3f}，"
             f"在 {l50['bracket'][0]:g} 与 {l50['bracket'][1]:g} 之间")
        if ci:
            s += f"；bootstrap 95% 区间 {ci[0]:.3g}–{ci[1]:.3g}"
        s += "）"
        if not l50.get("monotone", True):
            s += "；各 level 不单调，取最低 level 处的第一次上穿"
        return s
    if st == "below_min":
        return f"L50 < 最小 level（{lv[0]:g}）：最小 level 的 mean_rank 已经 ≥ {l50['target_mean_rank']:g}"
    if st == "above_max":
        return f"L50 > 最大 level（{lv[-1]:g}）：最大 level 的 mean_rank 仍 ≤ {l50['target_mean_rank']:g}"
    if st == "single_level":
        return "只有一个 level，无法插值出 L50"
    return "各 level 之间没有上穿目标名次（不单调），L50 无定义"


# ────────────────────────── 主流程 ──────────────────────────


def _pm(x: Any, se: Any, pct: bool = False, nd: int = 3) -> str:
    if _is_nan(x):
        return "n/a"
    if _is_nan(se):
        return f"{100.0 * float(x):.2f}%" if pct else f"{float(x):.{nd}f}"
    if pct:
        return f"{100.0 * float(x):.2f} ± {100.0 * float(se):.2f}"
    return f"{float(x):.{nd}f} ± {float(se):.{nd}f}"


def _level_dir(out_dir: str, lv: float) -> str:
    return os.path.join(out_dir, f"level_{lv:g}")


def _panel_rel(lv: float) -> str:
    return f"level_{lv:g}/panel.json"


def build_ladder(records: List[dict], a) -> dict:
    """逐 level 的指标（点估计 / 标准误 / 95% 区间）、L50 与配对比较。"""
    levels = [rec["level"] for rec in records]
    seed_sets = [set(rec["seeds"]) for rec in records]
    common = sorted(set.intersection(*seed_sets)) if seed_sets else []
    n = len(common)
    if n == 0:
        raise SystemExit("[ladder] 各 level 没有公共 seed，无法配对")
    idx_common = []
    for rec in records:
        pos = {s: i for i, s in enumerate(rec["seeds"])}
        idx_common.append(np.asarray([pos[s] for s in common], dtype=np.int64))
    B = int(max(MIN_BOOTSTRAP, int(a.bootstrap)))
    rng = np.random.default_rng(int(a.boot_seed))
    acc: List[Dict[str, List[np.ndarray]]] = [{m: [] for m in ALL_METRICS} for _ in records]
    chunk = max(1, min(B, (1 << 24) // max(1, n)))
    for s in range(0, B, chunk):
        idx = rng.integers(0, n, size=(min(chunk, B - s), n))
        for k, (rec, ci) in enumerate(zip(records, idx_common)):
            st = stats_over(rec["g"], ci[idx])
            for m, v in st.items():
                acc[k][m].append(v)
    panels_out: List[dict] = []
    mean_b: List[np.ndarray] = []
    for rec, ci, ac in zip(records, idx_common, acc):
        pt = stats_over(rec["g"], ci[None, :])
        metrics = {}
        for m in ALL_METRICS:
            bs = np.concatenate(ac[m]) if ac[m] else np.asarray([])
            metrics[m] = {"point": _clean(pt[m][0]), "se": _clean(_se(bs)), "ci95": _ci(bs)}
        mb = np.concatenate(ac["mean_rank"])
        mean_b.append(mb)
        p = rec["panel"]
        dropped = len(rec["seeds"]) - n
        panels_out.append({
            "level": rec["level"], "panel_path": _panel_rel(rec["level"]),
            "games": int(n), "games_panel": int(p.get("games") or 0),
            "dropped_for_pairing": int(dropped),
            "seed_base": int(p.get("seed_base") or 0), "policy_rng": p.get("policy_rng"),
            "human_board_split": p.get("human_board_split"),
            "targets": dict(((p.get("strength") or {}).get("targets")) or {}),
            "metrics": metrics,
            # 面板 JSON 的原值（口径以 quality_monitor 为准；与 metrics.point 相同，除非为配对丢了局）
            "panel_values": {k: p.get(k) for k in ("mean_rank", "top4", "win", "survive_t12_ratio",
                                            "tier_ge4_ratio", "tier_ge4_turn_ratio",
                                            "tier_ge3_t12_ratio", "tier_ge4_t15_ratio",
                                            "tier_p50_t12", "tier_p50_t15", "max_tier_p50",
                                            "learner_turn_p50", "upgrades_per_game_mean")},
            "scaling": {k: v for k, v in (p.get("human_board_scaling") or {}).items()
                        if k != "by_turn"},
            "rejects": {k: v for k, v in (p.get("human_board_rejects") or {}).items()
                        if k != "last_rejected"},
            "human_board": dict(p.get("human_board") or {}),
            "shards": {k: (p.get("shards") or {}).get(k)
                       for k in ("k", "wall_seconds", "games_requested", "games_finished")},
            "engine_core_sha256": (p.get("engine") or {}).get("core_sha256"),
        })
    target = float(a.l50_target)
    l50_pt = l50_from_means(levels, [x["metrics"]["mean_rank"]["point"] for x in panels_out],
                            target)
    l50_bs = l50_bootstrap(levels, np.column_stack(mean_b), target)
    l50 = {**l50_pt, "ci95": l50_bs.get("ci95"), "log2_ci95": l50_bs.get("log2_ci95"),
           "boot_share": l50_bs.get("share"), "n_boot": int(B)}
    return {"levels": levels, "games_paired": int(n), "seed_base": int(records[0]["panel"].get("seed_base") or 0),
            "panels": panels_out, "L50": l50, "l50_text": l50_text(l50, levels)}


def do_compare(lad: dict, ref_path: str, a) -> List[dict]:
    """与参照阶梯逐 level 同 seed 配对（REF_LADDER.json 是另一次 eval_ladder.py 的 ladder.json）。"""
    with open(ref_path, "r", encoding="utf-8") as f:
        ref = json.load(f)
    ref_dir = os.path.dirname(os.path.abspath(ref_path))
    have = {round(float(x["level"]), 9): x for x in (ref.get("panels") or [])}
    out = []
    for rec in lad["panels"]:
        r = have.get(round(float(rec["level"]), 9))
        if r is None:
            continue
        rp = str(r.get("panel_path") or "")
        rpath = rp if os.path.isabs(rp) else os.path.join(ref_dir, rp)
        if not os.path.isfile(rpath):
            raise SystemExit(f"[ladder] 参照阶梯的 level {rec['level']:g} 面板不存在: {rpath}")
        with open(rpath, "r", encoding="utf-8") as f:
            rpanel = json.load(f)
        cp = str(rec.get("panel_path") or "")
        with open(cp if os.path.isabs(cp) else os.path.join(a.out_dir, cp), "r",
                  encoding="utf-8") as f:
            cpanel = json.load(f)
        cmp = paired_compare(cpanel, rpanel, bootstrap=int(max(MIN_BOOTSTRAP, int(a.bootstrap))),
                             seed=int(a.boot_seed), min_games=int(a.min_games),
                             max_point=float(a.max_point))
        cmp["level"] = rec["level"]
        cmp["reference_panel"] = rpath
        out.append(cmp)
    return out


def _resolve_panel(path: str, base_dir: str) -> str:
    return path if os.path.isabs(path) else os.path.join(base_dir, path)


def paired_ladder_l50(lad: dict, ref_path: str, a) -> dict:
    """与参照阶梯的同 seed 配对 ΔL50（Δ = 本阶梯 − 参照；level 越大越强，正值 = 变强）。

    两条阶梯在各 level 上取**同一组**公共 seed，每次重采样用同一组下标同时算出两条阶梯的
    L50（log2 单位）再取差，所以区间里不含「同一批 seed 难易」带来的共同噪声。
    任一侧 L50 无定义（超出范围 / 没有上穿）的重采样不计入区间，其占比写进 ``share_defined``；
    点估计那一侧无定义时整体写 ``status="无定义"``。
    """
    with open(ref_path, "r", encoding="utf-8") as f:
        ref = json.load(f)
    ref_dir = os.path.dirname(os.path.abspath(ref_path))
    have = {round(float(x["level"]), 9): x for x in (ref.get("panels") or [])}
    levels: List[float] = []
    cand_panels: List[dict] = []
    ref_panels: List[dict] = []
    for rec in lad["panels"]:
        r = have.get(round(float(rec["level"]), 9))
        if r is None:
            continue
        rpath = _resolve_panel(str(r.get("panel_path") or ""), ref_dir)
        if not os.path.isfile(rpath):
            raise SystemExit(f"[ladder] 参照阶梯的 level {rec['level']:g} 面板不存在: {rpath}")
        with open(rpath, "r", encoding="utf-8") as f:
            ref_panels.append(json.load(f))
        with open(_resolve_panel(str(rec.get("panel_path") or ""), a.out_dir), "r",
                  encoding="utf-8") as f:
            cand_panels.append(json.load(f))
        levels.append(float(rec["level"]))
    target = float(a.l50_target)
    out: Dict[str, Any] = {
        "reference": os.path.abspath(ref_path), "levels": levels,
        "target_mean_rank": target,
        "bootstrap": int(max(MIN_BOOTSTRAP, int(a.bootstrap))), "bootstrap_seed": int(a.boot_seed),
    }
    if len(levels) < 2:
        out.update(status="无定义", reason="两条阶梯只有不到两个公共 level，插不出 L50")
        return out
    A = [panel_series(p) for p in cand_panels]
    R = [panel_series(p) for p in ref_panels]
    for ca, ra in zip(cand_panels, ref_panels):
        if int(ca.get("seed_base") or 0) != int(ra.get("seed_base") or 0):
            raise SystemExit(f"配对比较要求 seed_base 相同：候选 {ca.get('seed_base')} vs "
                             f"参照 {ra.get('seed_base')}")
    common = sorted(set.intersection(*[set(s["seeds"]) for s in A + R]))
    n = len(common)
    out["n_paired"] = int(n)
    if n == 0:
        out.update(status="无定义", reason="两条阶梯没有公共 seed")
        return out

    def aligned(series: List[dict]) -> np.ndarray:
        cols = []
        for s in series:
            pos = {v: i for i, v in enumerate(s["seeds"])}
            cols.append(s["ranks"][[pos[v] for v in common]])
        return np.column_stack(cols).astype(np.float64)          # n × K

    RA, RR = aligned(A), aligned(R)
    pt_c = l50_from_means(levels, RA.mean(axis=0), target)
    pt_r = l50_from_means(levels, RR.mean(axis=0), target)
    out["candidate"] = {k: _clean(pt_c.get(k)) for k in ("status", "level", "log2", "monotone", "bracket")}
    out["reference"] = {k: _clean(pt_r.get(k)) for k in ("status", "level", "log2", "monotone", "bracket")}
    if pt_c["status"] != "ok" or pt_r["status"] != "ok":
        out.update(status="无定义",
                   reason=f"点估计的 L50 无定义（候选 {pt_c['status']}，参照 {pt_r['status']}）")
        return out
    B = int(out["bootstrap"])
    rng = np.random.default_rng(int(a.boot_seed))
    step = max(1, (1 << 22) // max(1, n))
    deltas: List[np.ndarray] = []
    K = len(levels)
    for s in range(0, B, step):
        idx = rng.integers(0, n, size=(min(step, B - s), n))
        # 每个 level 单独取（b × n 的下标矩阵），避免一次性物化 b × n × K
        xc = l50_log2_replicates(levels, np.column_stack(
            [RA[:, k][idx].mean(axis=1) for k in range(K)]), target)
        xr = l50_log2_replicates(levels, np.column_stack(
            [RR[:, k][idx].mean(axis=1) for k in range(K)]), target)
        deltas.append(xc - xr)
    d = np.concatenate(deltas)
    ok = np.isfinite(d)
    lref = float(pt_r["log2"])
    ci = _ci(d[ok])
    out.update(
        status="ok", delta_log2=float(pt_c["log2"] - pt_r["log2"]),
        delta_level=float(pt_c["level"] - pt_r["level"]),
        ci95_log2=ci, lower95_log2=float(np.percentile(d[ok], 5.0)), upper95_log2=float(np.percentile(d[ok], 95.0)),
        ci95_level=[float(2.0 ** (lref + ci[0]) - pt_r["level"]), float(2.0 ** (lref + ci[1]) - pt_r["level"])] if ci else None,
        share_defined=float(ok.mean()))
    return out


def render_md(lad: dict, a, compares: List[dict], l50_cmp: Optional[dict] = None) -> str:
    p0 = lad["panels"][0]
    rw = rewrite_note(p0)                                     # 硬行为改写（强制升本的曲线等）；free 的面板是 None
    L = [f"# 强度阶梯（{datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}）", "",
         f"- checkpoint：`{a.checkpoint}`",
         f"- 对手：目标强度模式，目标 = level × {float(getattr(a, 'reference_factor', 1.15)):g} × 参考表[turn]"
         f"（参考表 `{a.reference_table}`，下限 5.0）；库 split = {p0.get('human_board_split') or '全部'}",
         f"- 每 level {p0['games']} 局（配对局数 {lad['games_paired']}），seed_base "
         f"{lad['seed_base']}，policy_rng = {p0.get('policy_rng')}",
         f"- 注入（level {p0['level']:g}；其余 level 见 ladder.json）：attempt "
         f"{p0['human_board'].get('human_board_attempt')} / applied "
         f"{p0['human_board'].get('human_board_applied')} / 拒绝占比 "
         f"{100.0 * float((p0['rejects'] or {}).get('rejected_share') or 0.0):.1f}%",
         f"- 引擎二进制 sha256：`{str(p0.get('engine_core_sha256') or '')[:16]}…`",
         *([f"- 行为改写：{rw}"] if rw else []),
         "",
         "括号里是逐局 bootstrap 标准误（各 level 同一组重采样下标，即按 seed 配对）；"
         "百分比类指标的 ± 是百分点。", "",
         "tier p50 @tN 只算该回合 learner 还活着的局（面板 JSON 的 ``tier_p50_tN`` 含淘汰后的回合行，"
         "两者都在 ladder.json 里）", "",
         "| level | games | mean_rank | top4 | win | survive12 | tier≥4（局级） | "
         "tier≥4 回合占比 | tier p50 @t12（存活） | tier p50 @t15（存活） | 存活回合 p50 |",
         "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for rec in lad["panels"]:
        m = rec["metrics"]
        L.append("| {lv:g} | {n} | {mr} | {t4} | {w} | {s12} | {g4} | {g4t} | {tp12} | {tp15} | {at} |".format(
            lv=rec["level"], n=rec["games"], mr=_pm(m["mean_rank"]["point"], m["mean_rank"]["se"]),
            t4=_pm(m["top4"]["point"], m["top4"]["se"], pct=True),
            w=_pm(m["win"]["point"], m["win"]["se"], pct=True),
            s12=_pm(m["survive12"]["point"], m["survive12"]["se"], pct=True),
            g4=_pm(m["tier_ge4_ratio"]["point"], m["tier_ge4_ratio"]["se"], pct=True),
            g4t=_pm(m["tier_ge4_turn_ratio"]["point"], m["tier_ge4_turn_ratio"]["se"], pct=True),
            tp12=_pm(m["tier_p50_t12_alive"]["point"], m["tier_p50_t12_alive"]["se"], nd=1),
            tp15=_pm(m["tier_p50_t15_alive"]["point"], m["tier_p50_t15_alive"]["se"], nd=1),
            at=_pm(m["learner_turn_p50"]["point"], m["learner_turn_p50"]["se"], nd=1)))
    L += ["", f"**{lad['l50_text']}**", ""]
    if compares:
        L += ["## 与参照阶梯的同 seed 配对比较（Δ = 本阶梯 − 参照；名次越小越好）", "",
              "| level | 配对局数 | Δrank | 95% CI | 95% 单侧上界 | Δtop4 | Δwin | Δsurvive12 | 判定 |",
              "|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
        for c in compares:
            mr = (c.get("metrics") or {}).get("rank")
            if not mr:
                L.append(f"| {c['level']:g} | {c.get('n_paired')} | n/a | | | | | | "
                         f"{c.get('verdict')} |")
                continue

            def d(m: str) -> str:
                v = (c.get("metrics") or {}).get(m)
                return "n/a" if not v else f"{100.0 * v['delta']:+.2f} pp"

            L.append("| {:g} | {} | {:+.4f} | [{:+.4f}, {:+.4f}] | {:+.4f} | {} | {} | {} | {} |".format(
                c["level"], c["n_paired"], mr["delta"], mr["ci95"][0], mr["ci95"][1],
                mr["upper95"], d("top4"), d("win"), d("survive12"), c.get("verdict")))
        L.append("")
        if l50_cmp:
            L += [f"**{paired_l50_text(l50_cmp)}**", ""]
    return "\n".join(L)


def paired_l50_text(c: dict) -> str:
    """配对 ΔL50 的一句话说明（MD 用）。"""
    if c.get("status") != "ok":
        return f"配对 ΔL50：无定义（{c.get('reason', '')}）"
    s = (f"配对 ΔL50 = {c['delta_log2']:+.3f}（log2；参照 {c['reference']['level']:.3g} → 候选 "
         f"{c['candidate']['level']:.3g}，{c['n_paired']} 局同 seed 配对）")
    ci = c.get("ci95_log2")
    if ci:
        s += f"；95% 区间 [{ci[0]:+.3f}, {ci[1]:+.3f}]，单侧下界 {c['lower95_log2']:+.3f}"
        cl = c.get("ci95_level")
        if cl:
            s += f"，换算成 level [{cl[0]:+.3g}, {cl[1]:+.3g}]"
    if float(c.get("share_defined") or 0.0) < 0.99:
        s += f"；{100.0 * (1.0 - float(c['share_defined'])):.1f}% 的重采样里有一侧 L50 无定义，已剔除"
    return s


def run_ladder(a, rest: Sequence[str]) -> int:
    from scripts import quality_monitor as Q
    levels = sorted({float(x) for x in str(a.levels).split(",") if x.strip()})
    if len(levels) != len([x for x in str(a.levels).split(",") if x.strip()]):
        raise SystemExit(f"--levels 有重复: {a.levels}")
    if not levels or any((not math.isfinite(l)) or l < 0 for l in levels):
        raise SystemExit(f"--levels 非法: {a.levels}")
    if any(l <= 0 for l in levels) and len(levels) > 1:
        raise SystemExit(f"L50 按 log2(level) 插值，--levels 必须 > 0: {levels}")
    a.out_dir = os.path.abspath(a.out_dir)
    os.makedirs(a.out_dir, exist_ok=True)
    started = time.strftime("%Y-%m-%d %H:%M:%S")
    records: List[dict] = []
    for lv in levels:
        ldir = _level_dir(a.out_dir, lv)
        pj = os.path.join(ldir, "panel.json")
        rj = os.path.join(ldir, "panel.rows.jsonl")
        if int(a.resume) and os.path.isfile(pj) and os.path.isfile(rj):
            print(f"[ladder] level {lv:g}: 已有面板，复用（--resume 1）", flush=True)
        else:
            cmd = [sys.executable, SHARDED, "--out-dir", ldir,
                   *[str(x) for x in rest]]
            if str(a.checkpoint or "").strip():
                cmd += ["--checkpoint", str(a.checkpoint)]
            # 本脚本的参数放在透传参数**之后**：用户重复给时以这里为准
            cmd += ["--cap", "none",
                    "--human-board-level", f"{lv:g}",
                    "--human-board-reference-table", str(a.reference_table),
                    "--human-board-reference-factor", f"{float(getattr(a, 'reference_factor', 1.15)):g}"]
            print(f"[ladder] {time.strftime('%H:%M:%S')} level {lv:g}: " + " ".join(cmd), flush=True)
            t0 = time.time()
            rc = subprocess.call(cmd, cwd=ROOT)
            if rc != 0:
                raise SystemExit(f"[ladder] level {lv:g} 的面板失败（rc={rc}）；日志在 "
                                 f"{ldir}/shards/shard_XX.log")
            print(f"[ladder] level {lv:g} 完成：{time.time() - t0:.0f}s", flush=True)
        with open(pj, "r", encoding="utf-8") as f:
            panel = json.load(f)
        rows = Q.load_rows(rj)
        g = per_game(rows)
        bad = _check_point(g, panel)
        if bad:
            raise SystemExit(f"[ladder] level {lv:g}: 阶梯指标与面板点估计不一致（定义漂移）：{bad}")
        records.append({"level": lv, "panel": panel, "g": g,
                        "seeds": [int(r["seed"]) for r in rows]})
    lad = build_ladder(records, a)
    compares = do_compare(lad, a.compare, a) if str(a.compare or "").strip() else []
    # 两条阶梯整体的配对 ΔL50（各 level 同一组 seed 与重采样下标）
    l50_cmp = paired_ladder_l50(lad, a.compare, a) if compares else None
    lad["created"] = started
    lad["checkpoint"] = str(a.checkpoint)
    lad["reference_table"] = str(a.reference_table)
    lad["reference_factor"] = float(getattr(a, 'reference_factor', 1.15))
    lad["bootstrap"] = int(max(MIN_BOOTSTRAP, int(a.bootstrap)))
    lad["boot_seed"] = int(a.boot_seed)
    lad["compare"] = compares
    lad["compare_L50"] = l50_cmp
    lad["compare_reference"] = (os.path.abspath(a.compare) if compares else None)
    with open(os.path.join(a.out_dir, "ladder.json"), "w", encoding="utf-8") as f:
        json.dump(lad, f, ensure_ascii=False, indent=1)
    md = render_md(lad, a, compares, l50_cmp)
    with open(os.path.join(a.out_dir, "LADDER.md"), "w", encoding="utf-8") as f:
        f.write(md)
    print(md)
    print(f"[ladder] 已写出 {os.path.join(a.out_dir, 'ladder.json')} 与 LADDER.md")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--levels", default="0.5,1,2,4", help="目标强度 level，逗号分隔（必须 > 0）")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--reference-table", default=os.path.join(ROOT, "data", "b13_model_p90.json"),
                    help="参考表（目标 = level × 参考乘数 × 表[turn]，下限 5.0）。默认 B13 的 p90 表；"
                         "以人类强度为参照时用 data/human_reference_p50.json 并配 --reference-factor 1.0，"
                         "此时 level 就是人类高手（10k+ MMR 中位数）战团强度的倍数")
    ap.add_argument("--reference-factor", type=float, default=1.15,
                    help="参考表的乘数（默认 1.15，即现行封顶的数值；人类参照表用 1.0）")
    ap.add_argument("--l50-target", type=float, default=4.5, help="L50 对应的 mean_rank")
    ap.add_argument("--bootstrap", type=int, default=10000, help="逐局 bootstrap 次数（≥ 10,000）")
    ap.add_argument("--boot-seed", type=int, default=20261123)
    ap.add_argument("--compare", default="", help="参照阶梯的 ladder.json（逐 level 同 seed 配对）")
    ap.add_argument("--min-games", type=int, default=2560)
    ap.add_argument("--max-point", type=float, default=-0.10)
    ap.add_argument("--resume", type=int, default=0, choices=(0, 1),
                    help="1=已有 panel.json 的 level 直接复用，不重跑")
    ap.add_argument("--checkpoint", default="", help="透传给分片评测（也写进 ladder.json）")
    a, rest = ap.parse_known_args(argv)
    return run_ladder(a, rest)


if __name__ == "__main__":
    raise SystemExit(main())
