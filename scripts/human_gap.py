#!/usr/bin/env python3
"""离人类高手还有多远：把一个评测面板读成「强度差距」。

项目所有者只关心让强度逼近人类高手（D-20261124-11）。名次在这个引擎的大厅里会饱和——输一场掉的血有上限，
对手再强也只会稍早一点出局——所以这里不用名次当主尺子，而是三样东西：

1. **强度比值**：learner 回合末战团强度中位数 ÷ 人类中位数，逐回合（人类表 ``data/human_reference_p50.json``：
   10k+ MMR 玩家回合末战团 Σ(攻击 + 生命) 的中位数）。t9–t15 取几何平均成一个数。
2. **回合差**：learner 在回合 t 的强度相当于人类曲线上的第几回合（对数插值），``t − τ`` 就是落后几个回合。
3. **掉血率**：相邻两个回合开始时血量下降的比例，近似「这一场战斗输了」。逐回合、按对手强度给。

面板是 ``scripts/quality_monitor.py`` 的输出（``panel.json`` + ``panel.rows.jsonl``）。

用法::

  python scripts/human_gap.py PANEL_DIR [PANEL_DIR …] [--turns 8-17]
  python scripts/human_gap.py runs/eval_v2/fw_w2_20m_520000 --label W2-20M --json out.json
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from typing import Any, Dict, List, Optional, Sequence

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HUMAN_TABLE = "data/human_reference_p50.json"
DEFAULT_RANGE = (9, 15)          # 强度比值几何平均的回合范围


def load_human(path: str = HUMAN_TABLE) -> Dict[int, float]:
    with open(path if os.path.isabs(path) else os.path.join(ROOT, path), encoding="utf-8") as f:
        doc = json.load(f)
    return {int(k): float(v) for k, v in doc["p90"].items()}


def strength_ratio(by_turn: Sequence[dict], human: Dict[int, float]) -> Dict[int, Dict[str, float]]:
    """逐回合：``{"ours", "human", "ratio"}``。面板里该回合没有 learner 存活的局时 ``ours`` 为 None。"""
    out: Dict[int, Dict[str, float]] = {}
    for rec in by_turn:
        t = int(rec.get("turn"))
        if t not in human or not int(rec.get("n") or 0):
            continue
        ours = rec.get("ours_p50")
        h = human[t]
        out[t] = {"ours": None if ours is None else float(ours), "human": h,
                  "ratio": None if ours is None else (float(ours) / h if h > 0 else float("nan"))}
    return out


def human_curve_value(human: Dict[int, float], tau: float) -> Optional[float]:
    """人类曲线在回合 ``tau``（可以是小数）上的值：相邻两个有数据的回合之间对数插值。"""
    ts = sorted(t for t, v in human.items() if v > 0)
    if not ts or tau < ts[0] or tau > ts[-1]:
        return None
    for a, b in zip(ts, ts[1:]):
        if a <= tau <= b:
            if b == a:
                return human[a]
            w = (tau - a) / (b - a)
            return math.exp((1.0 - w) * math.log(human[a]) + w * math.log(human[b]))
    return human[ts[-1]]


def turns_behind(ours: float, turn: int, human: Dict[int, float]) -> Optional[float]:
    """强度 ``ours`` 相当于人类曲线上的第几回合：``turn − τ``（正 = 落后）。超出曲线范围返回 None。"""
    if not (ours > 0):
        return None
    ts = sorted(t for t, v in human.items() if v > 0)
    if ours < human[ts[0]] or ours > human[ts[-1]]:
        return None
    for a, b in zip(ts, ts[1:]):
        ha, hb = human[a], human[b]
        if ha <= ours <= hb:
            w = math.log(ours / ha) / math.log(hb / ha) if hb > ha else 0.0
            return float(turn) - (a + w * (b - a))
    return float(turn) - ts[-1]


def geo_mean_ratio(ratios: Dict[int, Dict[str, float]], lo: int = DEFAULT_RANGE[0],
                   hi: int = DEFAULT_RANGE[1]) -> Optional[float]:
    """``[lo, hi]`` 内强度比值的几何平均；一个回合都没有时 None。"""
    vals = [r["ratio"] for t, r in ratios.items() if lo <= t <= hi and r["ratio"] and r["ratio"] > 0]
    return float(math.exp(sum(math.log(v) for v in vals) / len(vals))) if vals else None


def loss_rates(rows: Sequence[dict], lo: int, hi: int) -> Dict[str, Any]:
    """逐回合掉血率：回合 t−1 与 t 开始时都活着的局里，``health(t) < health(t−1)`` 的比例。"""
    by: Dict[int, List[int]] = {}
    for r in rows:
        h = {int(x["turn"]): int(x.get("health", 0)) for x in (r.get("turns") or []) if x.get("alive")}
        for t in range(lo, hi + 1):
            if t in h and (t - 1) in h:
                by.setdefault(t, []).append(1 if h[t] < h[t - 1] else 0)
    per = {t: float(np.mean(v)) for t, v in sorted(by.items())}
    allv = [x for v in by.values() for x in v]
    return {"by_turn": per, "n": {t: len(v) for t, v in sorted(by.items())},
            "overall": float(np.mean(allv)) if allv else None}


def load_rows(path: str) -> List[dict]:
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                out.append(json.loads(line))
    return out


def summarize(panel_dir: str, *, human: Optional[Dict[int, float]] = None,
              lo: int = DEFAULT_RANGE[0], hi: int = DEFAULT_RANGE[1]) -> Dict[str, Any]:
    """一个面板目录 → 强度比值、回合差、掉血率。``rows.jsonl`` 不存在时没有掉血率。"""
    human = human or load_human()
    pj = panel_dir if os.path.isfile(panel_dir) else os.path.join(panel_dir, "panel.json")
    with open(pj, encoding="utf-8") as f:
        panel = json.load(f)
    ratios = strength_ratio(panel.get("by_turn") or [], human)
    turns = {}
    for t, r in sorted(ratios.items()):
        if r["ours"] is None:
            continue
        turns[str(t)] = {"ours": r["ours"], "human": r["human"], "ratio": r["ratio"],
                         "turns_behind": turns_behind(r["ours"], t, human)}
    out: Dict[str, Any] = {
        "panel": os.path.relpath(pj, ROOT) if pj.startswith(ROOT) else pj,
        "games": int(panel.get("games") or 0),
        "mean_rank": panel.get("mean_rank"),
        "level": ((panel.get("strength") or {}).get("level")),
        "human_board_seats": ((panel.get("human_board") or {}).get("seats")),
        "turn_range": [lo, hi],
        "geo_mean_ratio": geo_mean_ratio(ratios, lo, hi),
        "turns": turns,
    }
    rj = os.path.join(os.path.dirname(pj), "panel.rows.jsonl")
    if os.path.isfile(rj):
        out["loss_rate"] = loss_rates(load_rows(rj), lo, hi)
    return out


def format_table(sums: Sequence[Dict[str, Any]], lo: int, hi: int) -> str:
    labels = [s.get("label") or os.path.basename(os.path.dirname(s["panel"])) for s in sums]
    head = ["turn", "human"] + [f"{lb}: ours  ratio  behind  loss" for lb in labels]
    L = [" | ".join(head), " | ".join("---" * 3 for _ in head)]
    for t in range(lo, hi + 1):
        cells = []
        for s in sums:
            tr = s["turns"].get(str(t))
            if tr is None:
                cells.append("      —      —       —     —")
                continue
            lr = ((s.get("loss_rate") or {}).get("by_turn") or {}).get(t)
            cells.append("%8.0f %5.2f %7s %5s" % (
                tr["ours"], tr["ratio"],
                ("%+.1f" % tr["turns_behind"]) if tr["turns_behind"] is not None else "n/a",
                ("%.2f" % lr) if lr is not None else "—"))
        h = sums[0]["turns"].get(str(t), {}).get("human")
        L.append(" | ".join(["t%-3d" % t, ("%6.0f" % h) if h else "     —"] + cells))
    L.append(" | ".join(["几何平均 t%d–t%d" % (lo, hi), ""] + [
        "%5.3f" % s["geo_mean_ratio"] if s.get("geo_mean_ratio") else "  —  " for s in sums]))
    L.append(" | ".join(["掉血率 t%d–t%d" % (lo, hi), ""] + [
        "%.2f" % s["loss_rate"]["overall"] if (s.get("loss_rate") or {}).get("overall") is not None else "  —  "
        for s in sums]))
    return "\n".join(L)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("panels", nargs="+", help="面板目录（含 panel.json / panel.rows.jsonl）或 panel.json")
    ap.add_argument("--label", action="append", default=[], help="每个面板一列的标签（按顺序）")
    ap.add_argument("--turns", default="%d-%d" % DEFAULT_RANGE, help="回合范围，如 9-15")
    ap.add_argument("--human-table", default=HUMAN_TABLE)
    ap.add_argument("--json", default="", help="把结果写到这个 JSON 文件")
    a = ap.parse_args(argv)
    lo, hi = (int(x) for x in str(a.turns).split("-"))
    human = load_human(a.human_table)
    sums = []
    for i, p in enumerate(a.panels):
        s = summarize(p, human=human, lo=lo, hi=hi)
        if i < len(a.label):
            s["label"] = a.label[i]
        sums.append(s)
    print(format_table(sums, lo, hi))
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(sums, f, ensure_ascii=False, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
