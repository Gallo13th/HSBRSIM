#!/usr/bin/env python3
"""B15 comp_lab 教师轨迹生成器（沙盒理想盘面 → 动作标签）。

教师 = ``scripts/comp_lab.py`` 的沙盒执行器：无限金币 + 目标卡必到，按 plan 的
start→pay→amp→syn→econ→flex 优先级买/打，最终盘面即 31 套理想阵容。
本脚本把每次 seat0 的 `g.step` 前状态记录下来（obs/mask/action），供 comp-aware BC。

输出 ``data/comp_lab_bc/comp_lab_bc.npz``：
  features[N,3227] float16, cards[N,124] int16, mask[N,245] bool,
  action[N] uint8, turn/tier uint8, gold int16, plan_id int16, episode_id int32,
  final_keep3/final_benefit/final_amp/final_payoff bool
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

import hsbg_engine as E  # noqa: E402
from hsbg.az import env_api as EA  # noqa: E402
from hsbg.az.train.common import mask_from_bytes  # noqa: E402
from hsbg.az.train.ppo import CollectConfig  # noqa: E402
from hsbg.az.train.comp_plan_bias import CompPlanBias  # noqa: E402
from hsbg.az.train.game_rules import game_config_json  # noqa: E402
import comp_lab as CL  # noqa: E402


def _metrics(board: List[dict]) -> Dict[str, Any]:
    cp = CompPlanBias(CollectConfig(comp_plan_w=2.0,
                                   comp_plan_spec=os.environ.get(
                                       "HSBRSIM_COMP_PLAN_SPEC", "data/comp_bias.json")))
    codes = [int(m.get("card") or 0) + 1 for m in board if int(m.get("card") or 0) > 0]
    met = cp.final_metrics(codes) or {}
    k3 = bool(int(met.get("keep_hits", 0)) >= 3)
    ben = bool(met.get("benefit_ok"))
    amp = bool(met.get("amp"))
    return {"keep3": k3, "benefit": ben, "amp": amp,
            "payoff": bool(k3 and ben and amp), "keep_hits": int(met.get("keep_hits", 0))}


class Traced:
    """Game 代理：p=0 每次 step 前记录 obs/mask/action。"""

    def __init__(self, g: Any, recs: List[Dict[str, Any]], plan_id: int):
        self.g = g
        self.recs = recs
        self.plan_id = plan_id

    def step(self, p: int, a: int) -> None:
        if int(p) == 0 and self.g.needs_action(0):
            try:
                feat, cards, mask = EA.obs_eval_inputs(self.g, 0)
                st = CL.state(self.g, 0)
                me = st.get("me") or {}
                self.recs.append({
                    "features": np.asarray(feat, dtype=np.float16),
                    "cards": np.asarray(cards, dtype=np.int16),
                    "mask": np.asarray(mask, dtype=bool),
                    "action": int(a), "turn": int(self.g.turn),
                    "tier": int(me.get("tier") or 0),
                    "gold": int(me.get("gold") or 0),
                    "plan_id": int(self.plan_id),
                })
            except BaseException:  # noqa: BLE001
                pass
        self.g.step(int(p), int(a))

    def __getattr__(self, name: str) -> Any:
        return getattr(self.g, name)


def run_plan(plan: dict, seed: int, plan_id: int, turns: int) -> Dict[str, Any]:
    g0 = E.Game(int(seed), game_config_json())
    recs: List[Dict[str, Any]] = []
    g = Traced(g0, recs, plan_id)
    CL.setup(g, 0)
    for _ in range(int(turns)):
        CL.dbg(g, cmd="set_player", p=0, gold=999, health=999, free_refreshes=99)
        if not g.needs_action(0):
            break
        CL.inject_hand(g, plan, 0, n=7)
        CL.play_turn(g, plan, 0)
        for _r in range(40):
            acted = False
            for q in range(8):
                if q == 0 or not g.needs_action(q):
                    continue
                acted = True
                g.bot_play(q)
            if not acted:
                break
        if g.is_over():
            break
    board = (CL.snapshot(g, 0).get("board") or []) if recs else []
    # snapshot board entries: (name, atk, hp, golden, mech, ...) 不含 card id；
    # 用 state 的原始 board 取 card。
    raw = (CL.state(g, 0).get("board") or [])
    met = _metrics(raw)
    return {"recs": recs, "metrics": met, "board": raw}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default="data/comp_lab_bc")
    ap.add_argument("--plans", default="all")
    ap.add_argument("--seeds", type=int, default=1)
    ap.add_argument("--turns", type=int, default=10)
    ap.add_argument("--seed0", type=int, default=28650)
    ap.add_argument("--limit-plans", type=int, default=0)
    args = ap.parse_args()
    plans = list(CL.PLANS)
    if str(args.plans).lower() != "all":
        want = {x.strip() for x in str(args.plans).split(",") if x.strip()}
        plans = [p for p in plans if str(p.get("id")) in want]
    if int(args.limit_plans) > 0:
        plans = plans[:int(args.limit_plans)]
    out = os.path.abspath(args.out_dir)
    os.makedirs(out, exist_ok=True)
    all_recs: List[Dict[str, Any]] = []
    eps: List[Dict[str, Any]] = []
    for pi, plan in enumerate(plans):
        for si in range(int(args.seeds)):
            seed = int(args.seed0) + pi * 1009 + si * 7919
            r = run_plan(plan, seed, pi, int(args.turns))
            eid = len(eps)
            met = r["metrics"]
            for rec in r["recs"]:
                rec["episode_id"] = eid
                rec["keep3"] = met["keep3"]
                rec["benefit"] = met["benefit"]
                rec["amp"] = met["amp"]
                rec["payoff"] = met["payoff"]
            all_recs.extend(r["recs"])
            eps.append({"plan_id": pi, "plan": f'{plan.get("id")} {plan.get("name")}',
                        "episode_id": eid, "seed": seed, "decisions": len(r["recs"]),
                        **r["metrics"], "board_len": len(r["board"])})
        print(f"[comp-lab-bc] {pi+1}/{len(plans)} {plan.get('id')} recs={len(all_recs)}", flush=True)
    if not all_recs:
        print("[comp-lab-bc] no records", file=sys.stderr)
        return 1
    feat = np.stack([r["features"] for r in all_recs])
    cards = np.stack([r["cards"] for r in all_recs])
    mask = np.stack([r["mask"] for r in all_recs])
    npz = os.path.join(out, "comp_lab_bc.npz")
    np.savez_compressed(
        npz, features=feat, cards=cards, mask=mask,
        action=np.asarray([r["action"] for r in all_recs], np.uint8),
        turn=np.asarray([r["turn"] for r in all_recs], np.uint8),
        tier=np.asarray([r["tier"] for r in all_recs], np.uint8),
        gold=np.asarray([r["gold"] for r in all_recs], np.int16),
        plan_id=np.asarray([r["plan_id"] for r in all_recs], np.int16),
        episode_id=np.asarray([r["episode_id"] for r in all_recs], np.int32),
        final_keep3=np.asarray([r["keep3"] for r in all_recs], bool),
        final_benefit=np.asarray([r["benefit"] for r in all_recs], bool),
        final_amp=np.asarray([r["amp"] for r in all_recs], bool),
        final_payoff=np.asarray([r["payoff"] for r in all_recs], bool))
    meta = {"n_records": len(all_recs), "n_episodes": len(eps),
            "plans": len(plans), "seeds": int(args.seeds), "turns": int(args.turns),
            "qualified": sum(1 for e in eps if e["keep3"] and e["benefit"]),
            "payoff": sum(1 for e in eps if e["payoff"]), "episodes": eps}
    with open(os.path.join(out, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    print(f"[comp-lab-bc] wrote {npz} recs={len(all_recs)} eps={len(eps)} "
          f"qualified={meta['qualified']} payoff={meta['payoff']}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
