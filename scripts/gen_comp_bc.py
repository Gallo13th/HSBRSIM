#!/usr/bin/env python3
"""B15 comp teacher BC 轨迹生成器（最小闭环）。

教师：``scripts/comp_scripts.py::CompPolicy``（固定阵容脚本，CPU）。
环境：完整 8 座对局（seat0 教师，其余引擎 bot），无人类注入。
记录 seat0 每个决策的 obs(3227+124)/mask/action，以及终局 keep/benefit/amp/payoff 标签。

产出 ``data/comp_bc/comp_bc.npz``：
  features[N,3227] float16, cards[N,124] int16, mask[N,245] bool,
  action[N] uint8, turn/tier uint8, gold int16, comp_id int16, episode_id int32,
  final_keep3/final_benefit/final_amp/final_payoff bool,
  ep_comp[N_EP] int16, ep_keep3/... bool, ep_board_len int16

用途：先验证教师能产生 31 套合格终局；随后接 comp-aware BC/PPO 微调。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Any, Dict, List

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
if os.path.join(ROOT, "scripts") not in sys.path:
    sys.path.insert(0, os.path.join(ROOT, "scripts"))

import hsbg_engine as E  # noqa: E402
from hsbg.az import env_api as EA  # noqa: E402
from hsbg.az.train.common import mask_from_bytes  # noqa: E402
from hsbg.az.train.ppo import CollectConfig  # noqa: E402
from hsbg.az.train.comp_plan_bias import CompPlanBias  # noqa: E402
from comp_scripts import COMPS, TRIBES, CompPolicy, comp_keys, view_of  # noqa: E402


def _config_json(spec: Any, seed: int) -> str:
    import random
    rng = random.Random(int(seed) * 7919 + 13)
    others = [t for t in TRIBES if spec is None or t != spec.tribe]
    rng.shuffle(others)
    types = others[:5] if spec is None else [spec.tribe] + others[:4]
    return json.dumps({"lobby_types": list(types)})


def _final_metrics(spec: Any, board: List[dict]) -> Dict[str, Any]:
    cfg = CollectConfig(comp_plan_w=2.0, comp_plan_mode="soft",
                        comp_plan_spec="data/comp_bias.json")
    cp = CompPlanBias(cfg)
    codes = [int(m.get("card") or 0) + 1 for m in board if int(m.get("card") or 0) > 0]
    met = cp.final_metrics(codes) or {}
    keep3 = bool(int(met.get("keep_hits", 0)) >= 3)
    ben = bool(met.get("benefit_ok"))
    amp = bool(met.get("amp"))
    return {"keep3": keep3, "benefit": ben, "amp": amp,
            "payoff": bool(keep3 and ben and amp),
            "keep_hits": int(met.get("keep_hits", 0))}


def run_one(comp_id: int, spec: Any, seed: int, *, max_steps: int = 4000,
            hybrid: bool = True) -> Dict[str, Any]:
    game = E.Game(int(seed), _config_json(spec, seed))
    EA.finish_hero_select(game)
    pol = CompPolicy(spec, auto=False, seed=int(seed) % 100000, exit_on_miss=True)
    recs: List[Dict[str, Any]] = []
    steps = 0
    while not game.is_over() and steps < int(max_steps):
        acted = False
        for p in range(8):
            if game.is_over() or not game.needs_action(p):
                continue
            acted = True
            steps += 1
            if p != 0:
                game.bot_play(p)
                continue
            mask = mask_from_bytes(game.legal_mask(0))
            v = view_of(game, 0)
            if hybrid:
                pol.observe(v, mask)
                ca = pol.comp_action(v, mask)
                a = int(ca) if ca is not None and 0 <= int(ca) < 245 and bool(mask[int(ca)]) \
                    else int(game.bot_action(0))
            else:
                a = int(pol.act(v, mask))
            if not (0 <= a < 245 and bool(mask[a])):
                nz = np.flatnonzero(mask)
                a = int(nz[0]) if nz.size else 0
            feat, cards, _m = EA.obs_eval_inputs(game, 0)
            me = (v.get("me") or {})
            gold = int(me.get("gold") or 0)
            tier = int(me.get("tier") or 0)
            turn = int(game.turn)
            recs.append({"features": np.asarray(feat, dtype=np.float16),
                         "cards": np.asarray(cards, dtype=np.int16),
                         "mask": np.asarray(mask, dtype=bool),
                         "action": int(a), "turn": turn, "tier": tier,
                         "gold": gold, "comp_id": comp_id, "episode_id": -1})
            game.step(0, a)
        if not acted and not game.is_over():
            break
    if not game.is_over():
        return {"ok": False, "decisions": len(recs), "recs": []}
    pj = json.loads(game.player_json(0))
    board = pj.get("board") or []
    met = _final_metrics(spec, board)
    for r in recs:
        r["final_keep3"] = met["keep3"]
        r["final_benefit"] = met["benefit"]
        r["final_amp"] = met["amp"]
        r["final_payoff"] = met["payoff"]
    return {"ok": True, "decisions": len(recs), "recs": recs, "metrics": met,
            "board": board, "keep_hits": met["keep_hits"]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default="data/comp_bc")
    ap.add_argument("--games-per-comp", type=int, default=4)
    ap.add_argument("--comps", default="")
    ap.add_argument("--seed", type=int, default=28640)
    ap.add_argument("--max-steps", type=int, default=4000)
    ap.add_argument("--hybrid", type=int, default=1)
    ap.add_argument("--limit-comps", type=int, default=0, help="只跑前 N 套，用于 smoke")
    args = ap.parse_args()
    keys = ([c.strip() for c in str(args.comps).split(",") if c.strip()]
            if args.comps else list(comp_keys()))
    keys = [k for k in keys if k in COMPS]
    if int(args.limit_comps) > 0:
        keys = keys[:int(args.limit_comps)]
    out = os.path.abspath(args.out_dir)
    os.makedirs(out, exist_ok=True)
    print(f"[comp-bc] comps={len(keys)} games_per={args.games_per_comp} out={out}", flush=True)
    all_recs: List[Dict[str, Any]] = []
    ep: List[Dict[str, Any]] = []
    t0 = time.time()
    for ci, key in enumerate(keys):
        spec = COMPS[key]
        for gi in range(int(args.games_per_comp)):
            seed = int(args.seed) + ci * 1009 + gi * 7919
            r = run_one(ci, spec, seed, max_steps=int(args.max_steps),
                        hybrid=bool(int(args.hybrid)))
            if not r.get("ok"):
                continue
            eid = len(ep)
            for rec in r["recs"]:
                rec["episode_id"] = eid
            all_recs.extend(r["recs"])
            m = r["metrics"]
            ep.append({"comp_id": ci, "comp": key, "episode_id": eid,
                       "seed": seed, "decisions": r["decisions"],
                       "keep3": m["keep3"], "benefit": m["benefit"],
                       "amp": m["amp"], "payoff": m["payoff"],
                       "keep_hits": m["keep_hits"], "board_len": len(r["board"])})
        print(f"[comp-bc] {ci+1}/{len(keys)} {key} done; recs={len(all_recs)}", flush=True)
    if not all_recs:
        print("[comp-bc] no records", file=sys.stderr)
        return 1
    # 拼 SoA（可以分块，最小实现先整体）
    n = len(all_recs)
    feat = np.stack([r["features"] for r in all_recs], axis=0)
    cards = np.stack([r["cards"] for r in all_recs], axis=0)
    mask = np.stack([r["mask"] for r in all_recs], axis=0)
    acts = np.asarray([r["action"] for r in all_recs], dtype=np.uint8)
    turns = np.asarray([r["turn"] for r in all_recs], dtype=np.uint8)
    tiers = np.asarray([r["tier"] for r in all_recs], dtype=np.uint8)
    golds = np.asarray([r["gold"] for r in all_recs], dtype=np.int16)
    comp_ids = np.asarray([r["comp_id"] for r in all_recs], dtype=np.int16)
    ep_ids = np.asarray([r["episode_id"] for r in all_recs], dtype=np.int32)
    npz = os.path.join(out, "comp_bc.npz")
    np.savez_compressed(npz, features=feat, cards=cards, mask=mask, action=acts,
                        turn=turns, tier=tiers, gold=golds, comp_id=comp_ids,
                        episode_id=ep_ids,
                        final_keep3=np.asarray([r["final_keep3"] for r in all_recs], bool),
                        final_benefit=np.asarray([r["final_benefit"] for r in all_recs], bool),
                        final_amp=np.asarray([r["final_amp"] for r in all_recs], bool),
                        final_payoff=np.asarray([r["final_payoff"] for r in all_recs], bool))
    meta = {"n_records": n, "n_episodes": len(ep), "comps": len(keys),
            "games_per_comp": int(args.games_per_comp), "hybrid": bool(int(args.hybrid)),
            "elapsed_s": round(time.time() - t0, 1),
            "episodes": ep,
            "qualified_episodes": sum(1 for e in ep if e["keep3"] and e["benefit"]),
            "payoff_episodes": sum(1 for e in ep if e["payoff"])}
    with open(os.path.join(out, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    print(f"[comp-bc] wrote {npz} n={n} eps={len(ep)} qualified={meta['qualified_episodes']} "
          f"payoff={meta['payoff_episodes']}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
