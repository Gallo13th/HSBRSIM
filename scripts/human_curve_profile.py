#!/usr/bin/env python3
"""人类参照库里「强度从哪里来」的剖面：逐回合的酒馆等级分布、强度分位、金色率、出场最多的随从。

读 ``data/real_library/library_real_quasi_full.jsonl``（训练用的那个人类盘面库，只在本机）：
每一行是 10k+ MMR 玩家某一回合结束时被观测到的战团（``board_detail`` 带卡、属性、是否金色）。
卡名、本数、规则文本取自引擎卡表 ``rust/crates/hsbg-engine/data/cards.json``（按 ``card_id`` 对上，
库里的 ``card`` 是当时的下标，37.0.2 换过下标，不能直接用）。只读，不改任何东西。

用法::

  python scripts/human_curve_profile.py                     # 默认库与卡表
  python scripts/human_curve_profile.py --turns 9-14 --top 15
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import statistics as S
from typing import Any, Dict, List, Sequence

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_LIBRARY = "data/real_library/library_real_quasi_full.jsonl"
DEFAULT_CARDS = "rust/crates/hsbg-engine/data/cards.json"


def load_library(path: str) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    with open(path if os.path.isabs(path) else os.path.join(ROOT, path), encoding="utf-8") as f:
        for line in f:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def load_cards(path: str) -> Dict[str, Dict[str, Any]]:
    """``card_id`` -> 引擎卡表里的条目。"""
    with open(path if os.path.isabs(path) else os.path.join(ROOT, path), encoding="utf-8") as f:
        cards = json.load(f)["cards"]
    return {str(c.get("id")): c for c in cards if c.get("id")}


def turn_profile(rows: Sequence[Dict[str, Any]], lo: int, hi: int, min_rows: int = 10) -> List[Dict[str, Any]]:
    """逐回合：行数、酒馆等级分布、强度分位、战团宽度中位、金色随从占比。"""
    out = []
    for t in range(lo, hi + 1):
        rs = [r for r in rows if int(r.get("turn") or 0) == t]
        if len(rs) < min_rows:
            continue
        st = sorted(int(r.get("strength") or 0) for r in rs)
        q = lambda p: st[min(len(st) - 1, int(p * len(st)))]  # noqa: E731
        ms = [m for r in rs for m in (r.get("board_detail") or [])]
        tiers = collections.Counter(int(r.get("tier") or 0) for r in rs)
        out.append({
            "turn": t, "rows": len(rs), "tier_share": {k: v / len(rs) for k, v in sorted(tiers.items())},
            "tier_median": float(S.median(int(r.get("tier") or 0) for r in rs)),
            "strength_p25": q(0.25), "strength_p50": q(0.5), "strength_p75": q(0.75),
            "width_median": S.median(len(r.get("board_detail") or []) for r in rs),
            "golden_share": (sum(1 for m in ms if m.get("golden")) / len(ms)) if ms else 0.0,
        })
    return out


def top_cards(rows: Sequence[Dict[str, Any]], lo: int, hi: int, cards: Dict[str, Dict[str, Any]],
              top: int = 12) -> List[Dict[str, Any]]:
    """回合 lo–hi 的战团上出场最多的随从：出现在多大比例的战团上、属性中位、金色率、卡名与本数。"""
    rs = [r for r in rows if lo <= int(r.get("turn") or 0) <= hi]
    cnt: Dict[str, int] = collections.Counter()
    stats: Dict[str, List[int]] = collections.defaultdict(list)
    golden: Dict[str, int] = collections.Counter()
    for r in rs:
        seen = set()
        for m in r.get("board_detail") or []:
            cid = str(m.get("card_id") or "")
            if not cid:
                continue
            cnt[cid] += 1
            stats[cid].append(int(m.get("atk") or 0) + int(m.get("hp") or 0))
            golden[cid] += bool(m.get("golden"))
            seen.add(cid)
    boards_with = collections.Counter()
    for r in rs:
        boards_with.update({str(m.get("card_id") or "") for m in (r.get("board_detail") or [])})
    out = []
    for cid, n in cnt.most_common(top):
        c = cards.get(cid, {})
        out.append({
            "card_id": cid, "name": c.get("name_zh") or c.get("name") or cid, "tier": c.get("tier"),
            "board_share": boards_with[cid] / max(1, len(rs)), "per_board": n / max(1, len(rs)),
            "stats_median": S.median(stats[cid]), "golden_share": golden[cid] / n,
            "text": (c.get("text_zh") or c.get("text") or "").strip(),
        })
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--library", default=DEFAULT_LIBRARY)
    ap.add_argument("--cards", default=DEFAULT_CARDS)
    ap.add_argument("--turns", default="1-16", help="回合范围，如 9-14")
    ap.add_argument("--cards-turns", default="", help="「出场最多的随从」的回合段，逗号分隔，如 10-12；默认与 --turns 相同")
    ap.add_argument("--top", type=int, default=12)
    ap.add_argument("--json", default="", help="把结果写到这个 JSON 文件")
    args = ap.parse_args()
    lo, hi = (int(x) for x in args.turns.split("-"))
    rows, cards = load_library(args.library), load_cards(args.cards)
    prof = turn_profile(rows, lo, hi)
    print("库 %s：%d 行；来源 %s" % (args.library, len(rows), dict(collections.Counter(r.get("source") for r in rows))))
    print("回合  行数  酒馆等级分布            强度 p25/p50/p75      宽度  金色率")
    for p in prof:
        print("  t%-2d %5d  %-22s %6d/%6d/%6d   %3.0f  %3.0f%%" % (
            p["turn"], p["rows"], " ".join("%d:%d%%" % (k, round(100.0 * v)) for k, v in p["tier_share"].items()),
            p["strength_p25"], p["strength_p50"], p["strength_p75"], p["width_median"], 100.0 * p["golden_share"]))
    segs = [tuple(int(x) for x in s.split("-")) for s in (args.cards_turns or args.turns).split(",") if s]
    tops = {}
    for a, b in segs:
        print("\n== t%d–t%d 出场最多的随从（出现在多大比例的战团上；每战团张数；属性中位；金色率）" % (a, b))
        tc = top_cards(rows, a, b, cards, args.top)
        tops["%d-%d" % (a, b)] = tc
        for c in tc:
            print("  %4.0f%%  %.2f张  T%s  属性中位 %6.0f  金色 %3.0f%%  %s｜%s" % (
                100.0 * c["board_share"], c["per_board"], c["tier"], c["stats_median"], 100.0 * c["golden_share"],
                c["name"], c["text"][:44]))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"library": args.library, "rows": len(rows), "turn_profile": prof, "top_cards": tops},
                      f, ensure_ascii=False, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
