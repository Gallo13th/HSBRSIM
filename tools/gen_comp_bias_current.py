#!/usr/bin/env python3
"""从当前卡池重建 comp_bias：把 data/comp_plans.json（31 套、当前卡名）编译成
`data/comp_bias_current.json`，替换旧 comp_exec（其卡多数 in_pool=False）。

旧的 `data/comp_bias.json` 里 31 套 keep 的 in_pool 都不足 3 张，导致 B14/B15 的
comp_plan/keep/benefit 在物理上不可达；本工具用 comp_plans 的当前卡名重新解析。
"""
from __future__ import annotations

import json
import os
import sys
from collections import Counter
from typing import Any, Dict, List

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT, os.path.join(ROOT, "rust", "python"), os.path.join(ROOT, "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

import hsbg_engine as E  # noqa: E402
import comp_lab as CL  # noqa: E402

OUT = os.path.join(ROOT, "data", "comp_bias_current.json")
OLD = os.path.join(ROOT, "data", "comp_bias.json")


def _code(name: str, pool: set) -> int:
    for cid, _ in CL.NAME2ID.get(name, []):
        code = int(cid) + 1
        if code in pool:
            return code
    return 0


def _cat(code: int) -> Dict[str, Any]:
    return CL.CAT.get(int(code) - 1) or {}


def main() -> int:
    plans = json.load(open(os.path.join(ROOT, "data", "comp_plans.json"),
                           encoding="utf-8"))["plans"]
    old = json.load(open(OLD, encoding="utf-8"))
    old_comps = old.get("comps") or {}
    old_cards = {int(k): dict(v) for k, v in (old.get("cards") or {}).items()}
    pool = {int(c["cid"]) + 1 for c in json.loads(E.catalog_json()) if c.get("in_pool")}
    old_by_name = {str(c.get("name")): c for c in old_comps.values()}
    cards: Dict[str, Any] = {str(k): dict(v) for k, v in old_cards.items()}
    comps: Dict[str, Any] = {}
    unresolved: List[str] = []
    for plan in plans:
        cid = str(plan.get("id") or "").strip()
        if not cid:
            continue
        roles = {r: [] for r in ("start", "pay", "amp", "syn", "econ", "flex")}
        for r in roles:
            for nm in plan.get(r) or []:
                code = _code(str(nm), pool)
                if code:
                    roles[r].append(code)
        keep = []
        for r in ("start", "pay", "amp", "syn"):
            for code in roles[r]:
                if code not in keep and str(_cat(code).get("kind") or "") == "minion":
                    keep.append(code)
        econ = [c for c in roles["econ"] if str(_cat(c).get("kind") or "") == "minion"]
        amps = [c for c in roles["amp"] if str(_cat(c).get("kind") or "") == "minion"]
        # 若 comp_plans 的 amp 缺失，继承旧同名套路的 amplifiers 中仍在池里的。
        if not amps:
            oc = old_by_name.get(str(plan.get("name"))) or old_comps.get(cid) or {}
            amps = [int(c) for c in (oc.get("amplifiers") or []) if int(c) in pool]
        if len(keep) < 3:
            unresolved.append(f"{cid} {plan.get('name')}: keep={len(keep)}")
        # cards 元数据：旧表优先；缺的从 engine catalog 补。
        for code in set(keep + econ + amps + roles["start"] + roles["pay"] + roles["syn"]):
            k = str(code)
            if k not in cards:
                c = _cat(code)
                cards[k] = {"name": str(c.get("name_zh") or c.get("name") or ""),
                            "id": str(c.get("id") or ""), "kind": "minion",
                            "tier": int(c.get("tier") or 0),
                            "races": [], "mech": [], "roles": []}
            roles_meta = cards[k].setdefault("roles", [])
            if code in amps and "amp" not in roles_meta:
                roles_meta.append("amp")
        ob = old_by_name.get(str(plan.get("name"))) or old_comps.get(cid) or {}
        ben = ob.get("beneficiary") or {}
        if not ben:
            races = Counter()
            for code in keep:
                for r in (_cat(code).get("races") or []):
                    races[str(r)] += 1
            if races:
                ben = {"kind": "race", "value": races.most_common(1)[0][0], "min_count": 3}
            else:
                ben = {"kind": "card", "value": str(_cat(keep[0]).get("name_zh") or ""),
                       "min_count": 1} if keep else {}
        comps[cid] = {
            "name": str(plan.get("name") or ob.get("name") or cid),
            "grade": str(plan.get("grade") or ""),
            "keep": keep, "econ": econ, "amplifiers": amps,
            "beneficiary": ben, "keep_max_slots": 7,
            "start_window": plan.get("window"),
            "loops": [{"name": "current_plan", "phase": [1, 99],
                       "buy": list(dict.fromkeys(roles["pay"] + roles["start"] + roles["syn"])),
                       "keep": keep, "play_then_sell": False}],
        }
    out = {"version": "b15-current", "source": "data/comp_plans.json + engine pool",
           "amp_mech": dict(old.get("amp_mech") or {}), "cards": cards,
           "comps": comps, "unresolved": unresolved}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")
    print(f"[gen-comp-bias-current] comps={len(comps)} unresolved={len(unresolved)} -> {OUT}")
    for u in unresolved:
        print("  [unresolved]", u)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
