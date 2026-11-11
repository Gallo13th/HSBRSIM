#!/usr/bin/env python3
"""B15 直接理想教师：按 current spec 的 keep/amp card code 直接注入 7 张目标牌。

绕过 comp_plans/name 解析：每回合把目标卡 add_minion 到手牌，再按合法 play 动作打出，
记录 seat0 的 obs/mask/action；终局用 CompPlanBias 打分。目标是 31 套每套 N=20 合格。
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


def metrics(codes: List[int]) -> Dict[str, Any]:
    cp = CompPlanBias(CollectConfig(comp_plan_w=2.0,
                                   comp_plan_spec=os.environ.get(
                                       "HSBRSIM_COMP_PLAN_SPEC",
                                       "data/comp_bias_current.json")))
    met = cp.final_metrics(codes) or {}
    k3 = int(met.get("keep_hits", 0)) >= 3
    ben = bool(met.get("benefit_ok"))
    amp = bool(met.get("amp"))
    return {"keep3": k3, "benefit": ben, "amp": amp,
            "payoff": bool(k3 and ben and amp), "keep_hits": int(met.get("keep_hits", 0)),
            "benefit_n": int(met.get("benefit", 0)), "comp": str(met.get("comp") or "")}


class Traced:
    def __init__(self, g: Any, recs: List[Dict[str, Any]], comp_id: int, comp: str):
        self.g = g
        self.recs = recs
        self.comp_id = comp_id
        self.comp = comp

    def step(self, p: int, a: int) -> None:
        if int(p) == 0 and self.g.needs_action(0):
            try:
                feat, cards, mask = EA.obs_eval_inputs(self.g, 0)
                st = CL.state(self.g, 0)
                me = st.get("me") or {}
                self.recs.append({"features": np.asarray(feat, np.float16),
                                  "cards": np.asarray(cards, np.int16),
                                  "mask": np.asarray(mask, bool),
                                  "action": int(a), "turn": int(self.g.turn),
                                  "tier": int(me.get("tier") or 0),
                                  "gold": int(me.get("gold") or 0),
                                  "comp_id": int(self.comp_id)})
            except BaseException:  # noqa: BLE001
                pass
        self.g.step(int(p), int(a))

    def __getattr__(self, name: str) -> Any:
        return getattr(self.g, name)


def _add(g: Any, code: int) -> bool:
    c = CL.CAT.get(int(code)) or {}
    sid = str(c.get("id") or "")
    if not sid:
        return False
    try:
        r = g.debug(json.dumps({"cmd": "add_minion", "p": 0, "zone": "hand",
                                "card": sid}, ensure_ascii=False))
        return isinstance(r, str) and '"ok":true' in r.replace(" ", "")
    except BaseException:  # noqa: BLE001
        return False


def run_one(comp_id: int, comp: Dict[str, Any], seed: int, turns: int) -> Dict[str, Any]:
    g0 = E.Game(int(seed), game_config_json())
    recs: List[Dict[str, Any]] = []
    g = Traced(g0, recs, comp_id, str(comp.get("name") or comp_id))
    CL.setup(g, 0)
    own = list(dict.fromkeys([int(x) for x in (comp.get("keep") or [])]
                             + [int(x) for x in (comp.get("amplifiers") or [])]))[:7]
    # 保证 beneficiary race 达到 min_count（否则 teacher 终局 benefit 永远 false）。
    ben = comp.get("beneficiary") or {}
    if str(ben.get("kind")) == "race":
        rv = str(ben.get("value") or "")
        need = int(ben.get("min_count") or 0)
        have = [c for c in own if rv in (CL.CAT.get(int(c), {}).get("races") or [])]
        if len(have) < need:
            cands = [c for c, meta in CL.CAT.items()
                     if meta.get("in_pool") and rv in (meta.get("races") or [])
                     and c not in own]
            for c in cands:
                if len(own) >= 7:
                    # 替换一个非 beneficiary 的卡位
                    for i in range(len(own) - 1, -1, -1):
                        if rv not in (CL.CAT.get(int(own[i]), {}).get("races") or []):
                            own[i] = c
                            break
                else:
                    own.append(c)
                if sum(1 for x in own if rv in (CL.CAT.get(int(x), {}).get("races") or [])) >= need:
                    break
    own = own[:7]
    for _turn in range(int(turns)):
        CL.dbg(g, cmd="set_player", p=0, gold=999, health=999, free_refreshes=99)
        if not g.needs_action(0):
            break
        st = CL.state(g, 0)
        have = {int(m.get("card") or 0) for m in (st.get("board") or [])}
        have |= {int(m.get("card") or 0) for m in (st.get("hand") or [])}
        for code in own:
            if code not in have:
                _add(g, code)
        # 打出所有目标手牌（minion 用 A_PLAY=46，pos 0；非法则用现有 comp_lab 动作）
        empty_plan = {"id": str(comp.get("name") or comp_id),
                      "name": str(comp.get("name") or comp_id),
                      "start": [], "pay": [], "amp": [], "syn": [], "econ": [], "flex": []}
        CL.play_turn(g, empty_plan, 0)
        for _ in range(40):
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
    raw = CL.state(g, 0).get("board") or []
    codes = [int(m.get("card") or 0) for m in raw if int(m.get("card") or 0) > 0]
    met = metrics(codes)
    return {"recs": recs, "metrics": met, "board": codes}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default="data/ideal_comp_bc")
    ap.add_argument("--games-per-comp", type=int, default=20)
    ap.add_argument("--comps", default="")
    ap.add_argument("--seed0", type=int, default=28700)
    ap.add_argument("--turns", type=int, default=15)
    ap.add_argument("--limit-comps", type=int, default=0)
    args = ap.parse_args()
    spec = json.load(open(os.path.join(ROOT, "data", "comp_bias_current.json"),
                          encoding="utf-8"))["comps"]
    keys = sorted(spec.keys())
    if args.comps:
        want = set(str(args.comps).split(","))
        keys = [k for k in keys if k in want]
    if int(args.limit_comps) > 0:
        keys = keys[:int(args.limit_comps)]
    out = os.path.abspath(args.out_dir)
    os.makedirs(out, exist_ok=True)
    all_recs: List[Dict[str, Any]] = []
    eps: List[Dict[str, Any]] = []
    for ci, cid in enumerate(keys):
        for gi in range(int(args.games_per_comp)):
            seed = int(args.seed0) + ci * 1009 + gi * 7919
            r = run_one(ci, spec[cid], seed, int(args.turns))
            eid = len(eps)
            m = r["metrics"]
            for rec in r["recs"]:
                rec["episode_id"] = eid
                rec["keep3"] = m["keep3"]
                rec["benefit"] = m["benefit"]
                rec["amp"] = m["amp"]
                rec["payoff"] = m["payoff"]
            all_recs.extend(r["recs"])
            eps.append({"comp_id": ci, "comp": cid, "name": spec[cid].get("name"),
                        "episode_id": eid, "seed": seed, "decisions": len(r["recs"]),
                        **m, "board_len": len(r["board"])})
        print(f"[ideal-bc] {ci+1}/{len(keys)} {cid} eps={len(eps)} recs={len(all_recs)}", flush=True)
    if not all_recs:
        print("[ideal-bc] no records", file=sys.stderr)
        return 1
    npz = os.path.join(out, "ideal_comp_bc.npz")
    np.savez_compressed(
        npz,
        features=np.stack([r["features"] for r in all_recs]),
        cards=np.stack([r["cards"] for r in all_recs]),
        mask=np.stack([r["mask"] for r in all_recs]),
        action=np.asarray([r["action"] for r in all_recs], np.uint8),
        turn=np.asarray([r["turn"] for r in all_recs], np.uint8),
        tier=np.asarray([r["tier"] for r in all_recs], np.uint8),
        gold=np.asarray([r["gold"] for r in all_recs], np.int16),
        comp_id=np.asarray([r["comp_id"] for r in all_recs], np.int16),
        episode_id=np.asarray([r["episode_id"] for r in all_recs], np.int32),
        final_keep3=np.asarray([r["keep3"] for r in all_recs], bool),
        final_benefit=np.asarray([r["benefit"] for r in all_recs], bool),
        final_amp=np.asarray([r["amp"] for r in all_recs], bool),
        final_payoff=np.asarray([r["payoff"] for r in all_recs], bool))
    meta = {"n_records": len(all_recs), "n_episodes": len(eps), "comps": len(keys),
            "games_per_comp": int(args.games_per_comp), "turns": int(args.turns),
            "qualified": sum(1 for e in eps if e["keep3"] and e["benefit"]),
            "payoff": sum(1 for e in eps if e["payoff"]), "episodes": eps}
    with open(os.path.join(out, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    print(f"[ideal-bc] wrote {npz} eps={len(eps)} qualified={meta['qualified']} "
          f"payoff={meta['payoff']}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
