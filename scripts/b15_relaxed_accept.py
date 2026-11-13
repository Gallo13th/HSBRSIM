#!/usr/bin/env python3
"""B15 放宽验收：按 comp 统计 keep>=min_keep 与 benefit/amp，输出是否达到 N=20/12。

不改变训练；只读 quality_monitor / b15_human_eval JSON。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from typing import Any, Dict, List

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from hsbg.az.train.comp_plan_bias import CompPlanBias  # noqa: E402
from hsbg.az.train.ppo import CollectConfig  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--spec", default="data/comp_bias_current_25.json")
    ap.add_argument("--min-keep", type=int, default=2)
    ap.add_argument("--mode", choices=("any", "benefit", "amp", "benefit_or_amp"),
                    default="benefit_or_amp")
    ap.add_argument("--min-games", type=int, default=20)
    ap.add_argument("--min-qual", type=int, default=12)
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    cp = CompPlanBias(CollectConfig(comp_plan_w=2.0, comp_plan_spec=args.spec))
    data = json.load(open(args.input, encoding="utf-8"))
    boards = data.get("boards") or data.get("all") or data.get("games") or []
    by: Dict[str, Dict[str, Any]] = {
        cid: {"comp": cid, "name": c.get("name", ""), "n": 0, "qual": 0,
              "keep_sum": 0, "max_keep": 0, "qualified": False}
        for cid, c in (cp.spec.comps.items() if cp.spec is not None else [])
    }
    for b in boards:
        codes = [int(x) + 1 for x in (b.get("board") or []) if str(x).isdigit()]
        m = cp.final_metrics(codes) or {}
        cid = str(m.get("name", ""))
        cid = next((k for k, v in (cp.spec.comps.items() if cp.spec else [])
                    if v.get("name") == cid), None)
        if cid is None:
            continue
        r = by[cid]
        k = int(m.get("keep_hits", 0))
        r["n"] += 1
        r["keep_sum"] += k
        r["max_keep"] = max(r["max_keep"], k)
        ben, amp = bool(m.get("benefit_ok")), bool(m.get("amp"))
        ok = k >= args.min_keep and (
            (args.mode == "any") or
            (args.mode == "benefit" and ben) or
            (args.mode == "amp" and amp) or
            (args.mode == "benefit_or_amp" and (ben or amp)))
        if ok:
            r["qual"] += 1
    for r in by.values():
        r["mean_keep"] = (r["keep_sum"] / r["n"]) if r["n"] else 0.0
        r["qualified"] = bool(r["n"] >= args.min_games and r["qual"] >= args.min_qual)
    out = {"input": args.input, "spec": args.spec, "min_keep": args.min_keep,
           "mode": args.mode, "min_games": args.min_games, "min_qual": args.min_qual,
           "n_pass": sum(1 for r in by.values() if r["qualified"]),
           "rows": list(by.values())}
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
        json.dump(out, open(args.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"[relaxed] {args.input}: pass {out['n_pass']}/{len(by)} "
          f"(keep>={args.min_keep}, {args.mode}, n>={args.min_games}, qual>={args.min_qual})")
    for r in sorted(by.values(), key=lambda x: (-x["qual"], x["comp"])):
        print(f"  {r['comp']} {r['name']}: n={r['n']} qual={r['qual']} "
              f"mean_keep={r['mean_keep']:.2f} max={r['max_keep']} "
              f"{'PASS' if r['qualified'] else ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
