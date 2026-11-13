#!/usr/bin/env python3
"""B15 spec 可达性校验：固定 tier 上限时，每套 keep / beneficiary 是否物理可达。

用法：
  python tools/check_comp_t5_reachability.py --spec data/comp_bias_current.json --max-tier 5
  python tools/check_comp_t5_reachability.py --spec data/comp_bias_current.json --max-tier 6
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, List

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from hsbg.az.train.comp_plan_bias import CompPlanSpec  # noqa: E402


def audit(spec: CompPlanSpec, max_tier: int) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for cid, comp in spec.comps.items():
        keep = sorted(comp["keep"] - comp["econ"])
        kt = [(c, int(spec.cards.get(c, {}).get("tier") or 9)) for c in keep]
        keep_ok = [c for c, t in kt if t <= max_tier]
        ben = comp.get("beneficiary") or {}
        kind, val = str(ben.get("kind") or ""), str(ben.get("value") or "")
        ben_ok = True
        ben_detail: Any = None
        if kind == "card":
            codes = [c for c in spec.name_codes.get(val, [])
                     if int(spec.cards.get(c, {}).get("tier") or 9) <= max_tier]
            ben_ok = bool(codes)
            ben_detail = codes
        rows.append({
            "comp": cid, "name": comp.get("name", ""),
            "keep_total": len(keep),
            "keep_le": len(keep_ok),
            "keep_tiers": [t for _c, t in kt],
            "keep_ok": len(keep_ok) >= 3,
            "benefit_kind": kind, "benefit_value": val,
            "benefit_ok": ben_ok, "benefit_codes_le": ben_detail,
            "reachable": bool(len(keep_ok) >= 3 and ben_ok),
        })
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", default="data/comp_bias_current.json")
    ap.add_argument("--max-tier", type=int, default=5)
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    spec = CompPlanSpec(args.spec)
    rows = audit(spec, args.max_tier)
    bad = [r for r in rows if not r["reachable"]]
    out = {"spec": args.spec, "max_tier": args.max_tier,
           "n": len(rows), "reachable": len(rows) - len(bad), "unreachable": bad,
           "all": rows}
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
        json.dump(out, open(args.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"[tier-audit] max_tier={args.max_tier} reachable={out['reachable']}/{out['n']} "
          f"unreachable={[r['comp'] for r in bad]}")
    for r in bad:
        print(f"  - {r['comp']} {r['name']}: keep<=t{args.max_tier}={r['keep_le']}/3 "
              f"benefit_ok={r['benefit_ok']} tiers={r['keep_tiers']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
