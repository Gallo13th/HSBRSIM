#!/usr/bin/env python3
"""B15 comp_bias 对齐教师轨迹：用 comp_lab 沙盒执行 comp_bias 的 31 套 keep/amp/econ。

与 `gen_comp_lab_bc.py` 的区别：plan 直接由 `data/comp_bias.json` 的卡 ID 生成，
因此最终盘面标签与 W-off 验收的 comp_bias 口径一致。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, List

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT, os.path.join(ROOT, "rust", "python"), os.path.join(ROOT, "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

import comp_lab as CL  # noqa: E402
from gen_comp_lab_bc import run_plan  # noqa: E402


def _name(cid: int) -> str:
    c = CL.CAT.get(int(cid)) or {}
    return str(c.get("name_zh") or "")


def _names(ids: List[int]) -> List[str]:
    out = []
    for cid in ids:
        n = _name(int(cid))
        if n:
            out.append(n)
    return out


def _plan(cid: str, c: Dict[str, Any]) -> Dict[str, Any]:
    keep = _names(c.get("keep") or [])
    amps = _names(c.get("amplifiers") or [])
    econ = _names(c.get("econ") or [])
    return {"id": cid, "name": str(c.get("name") or cid),
            "start": list(dict.fromkeys(keep + amps)),
            "pay": [], "amp": amps,
            "syn": list(dict.fromkeys(keep)),
            "econ": econ, "flex": []}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default="data/comp_bias_bc")
    ap.add_argument("--comps", default="")
    ap.add_argument("--seeds", type=int, default=2)
    ap.add_argument("--turns", type=int, default=10)
    ap.add_argument("--seed0", type=int, default=28660)
    ap.add_argument("--limit-comps", type=int, default=0)
    args = ap.parse_args()
    spec = json.load(open(os.path.join(ROOT, "data", "comp_bias.json"), encoding="utf-8"))
    keys = sorted((spec.get("comps") or {}).keys())
    if args.comps:
        want = {x.strip() for x in str(args.comps).split(",") if x.strip()}
        keys = [k for k in keys if k in want]
    if int(args.limit_comps) > 0:
        keys = keys[:int(args.limit_comps)]
    out = os.path.abspath(args.out_dir)
    os.makedirs(out, exist_ok=True)
    all_recs: List[Dict[str, Any]] = []
    eps: List[Dict[str, Any]] = []
    for ci, cid in enumerate(keys):
        c = spec["comps"][cid]
        plan = _plan(cid, c)
        for si in range(int(args.seeds)):
            seed = int(args.seed0) + ci * 1009 + si * 7919
            r = run_plan(plan, seed, ci, int(args.turns))
            eid = len(eps)
            m = r["metrics"]
            for rec in r["recs"]:
                rec["episode_id"] = eid
                rec["keep3"] = m["keep3"]
                rec["benefit"] = m["benefit"]
                rec["amp"] = m["amp"]
                rec["payoff"] = m["payoff"]
            all_recs.extend(r["recs"])
            eps.append({"comp_id": ci, "comp": cid, "name": c.get("name"),
                        "episode_id": eid, "seed": seed, "decisions": len(r["recs"]),
                        **m, "board_len": len(r["board"])})
            print(f"[comp-bias-bc] {ci+1}/{len(keys)} {cid} {c.get('name')} "
                  f"recs={len(all_recs)} keep={m['keep_hits']} ben={m['benefit']}", flush=True)
    if not all_recs:
        print("[comp-bias-bc] no records", file=sys.stderr)
        return 1
    feat = np.stack([r["features"] for r in all_recs])
    cards = np.stack([r["cards"] for r in all_recs])
    mask = np.stack([r["mask"] for r in all_recs])
    npz = os.path.join(out, "comp_bias_bc.npz")
    np.savez_compressed(
        npz, features=feat, cards=cards, mask=mask,
        action=np.asarray([r["action"] for r in all_recs], np.uint8),
        turn=np.asarray([r["turn"] for r in all_recs], np.uint8),
        tier=np.asarray([r["tier"] for r in all_recs], np.uint8),
        gold=np.asarray([r["gold"] for r in all_recs], np.int16),
        comp_id=np.asarray([r["plan_id"] for r in all_recs], np.int16),
        episode_id=np.asarray([r["episode_id"] for r in all_recs], np.int32),
        final_keep3=np.asarray([r["keep3"] for r in all_recs], bool),
        final_benefit=np.asarray([r["benefit"] for r in all_recs], bool),
        final_amp=np.asarray([r["amp"] for r in all_recs], bool),
        final_payoff=np.asarray([r["payoff"] for r in all_recs], bool))
    meta = {"n_records": len(all_recs), "n_episodes": len(eps), "comps": len(keys),
            "seeds": int(args.seeds), "turns": int(args.turns),
            "qualified": sum(1 for e in eps if e["keep3"] and e["benefit"]),
            "payoff": sum(1 for e in eps if e["payoff"]), "episodes": eps}
    with open(os.path.join(out, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    print(f"[comp-bias-bc] wrote {npz} recs={len(all_recs)} eps={len(eps)} "
          f"qualified={meta['qualified']} payoff={meta['payoff']}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
