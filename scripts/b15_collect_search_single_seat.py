#!/usr/bin/env python3
"""Single-seat valid PIMC search data closure / asymmetric search self-play.

At each game one seat is the search seat; the other seats use a fixed opponent
(engine bot or frozen net). The search seat rotates by default, so the collected
samples cover all 8 seats without paying 8x search cost.

This is the non-symmetric search bootstrap; it is deliberately not 8-seat
all-search self-play (which is ~8x slower and is a later phase).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from hsbg.az.train.model import NetEvaluator, load_checkpoint  # noqa: E402
from hsbg.az.train.policies import (  # noqa: E402
    AZSearchPolicy, Decision, EngineBotPolicy, NetworkPolicy, Policy)
from hsbg.az.train.selfplay import play_selfplay_game  # noqa: E402


class MixedPolicy(Policy):
    """search seat (rotating) search; other seats fixed opponent."""

    name = "mixed_search_opponent"
    supports_pi = True

    def __init__(self, search: Policy, opponent: Policy, search_seat: int = 0) -> None:
        self.search = search
        self.opponent = opponent
        self.search_seat = int(search_seat)

    def reset(self) -> None:
        self.search.reset()
        self.opponent.reset()

    def decide(self, game, seat: int) -> Decision:  # noqa: ANN001
        if int(seat) == int(self.search_seat):
            return self.search.decide(game, int(seat))
        return self.opponent.decide(game, int(seat))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--checkpoint", required=True)
    ap.add_argument("--games", type=int, default=2)
    ap.add_argument("--seed", type=int, default=95000)
    ap.add_argument("--sims", type=int, default=2)
    ap.add_argument("--determinizations", type=int, default=1)
    ap.add_argument("--device", default="cuda:0")
    ap.add_argument("--engine-backend", default="rust")
    ap.add_argument("--opponent", default="bot", choices=["bot", "net"])
    ap.add_argument("--search-seat", type=int, default=0)
    ap.add_argument("--rotate-search-seat", type=int, default=1)
    ap.add_argument("--out", default="runs/b15_search_single_seat.json")
    ap.add_argument("--samples-out", default="")
    args = ap.parse_args()

    net, meta = load_checkpoint(args.checkpoint, device=args.device)
    ev = NetEvaluator(net, device=args.device,
                      norm_mean=meta.get("norm_mean"), norm_std=meta.get("norm_std"))
    search = AZSearchPolicy(
        simulations=int(args.sims), determinizations=int(args.determinizations),
        evaluator=ev, engine_backend=str(args.engine_backend),
        seed=int(args.seed) + 900000, temperature=1.0)
    if str(args.opponent) == "net":
        opp_pol: Policy = NetworkPolicy(ev)
    else:
        opp_pol = EngineBotPolicy()
    mixed = MixedPolicy(search, opp_pol, search_seat=int(args.search_seat))

    rows = []
    all_samples = []
    rank_counts = Counter()
    t0 = time.time()
    for g in range(int(args.games)):
        if int(args.rotate_search_seat):
            mixed.search_seat = int(g % 8)
        seat = int(mixed.search_seat)
        seed = int(args.seed) + g
        samples, gm = play_selfplay_game(mixed, seed=seed, game_id=g, collect=True)
        all_samples.extend(samples)
        placement = int((gm.get("placements") or [0] * 8)[seat])
        rank_counts[placement] += 1
        rows.append({
            "seed": seed,
            "search_seat": seat,
            "placement": placement,
            "decisions": int(gm.get("decisions") or 0),
            "illegal": int(gm.get("illegal") or 0),
            "elapsed_s": float(gm.get("elapsed_s") or 0.0),
            "search_samples": sum(1 for s in samples if int(s.get("seat", -1)) == seat
                                  and int(s.get("source", 0)) == 1),
            "seat0_samples": sum(1 for s in samples if int(s.get("seat", -1)) == seat),
        })
    elapsed = time.time() - t0
    # Each game's samples already carry seat/source/rank; keep search-seat samples.
    search_samples = [s for s in all_samples
                      if int(s.get("source", 0)) == 1 and int(s.get("rank", 0)) > 0]
    actions = Counter(int(s["action"]) for s in search_samples)
    report = {
        "schema": "hsbg.b15.search_single_seat.v2",
        "checkpoint": args.checkpoint,
        "sims": int(args.sims),
        "determinizations": int(args.determinizations),
        "engine_backend": args.engine_backend,
        "opponent": args.opponent,
        "rotate_search_seat": bool(args.rotate_search_seat),
        "games": int(args.games),
        "elapsed_s": round(elapsed, 3),
        "decisions": sum(r["decisions"] for r in rows),
        "illegal": sum(r["illegal"] for r in rows),
        "search_samples": len(search_samples),
        "search_ms_per_decision": round(1000.0 * elapsed / max(1, len(search_samples)), 2),
        "search_seat_rank_counts": dict(sorted(rank_counts.items())),
        "search_seat_mean_rank": round(
            sum(k * v for k, v in rank_counts.items()) / max(1, sum(rank_counts.values())), 3),
        "actions": dict(sorted(actions.items())),
        "games_detail": rows,
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    if args.samples_out:
        np.savez_compressed(
            args.samples_out,
            features=np.stack([s["features"] for s in search_samples]).astype(np.float32),
            cards=np.stack([s["cards"] for s in search_samples]).astype(np.int16),
            mask=np.stack([s["mask"] for s in search_samples]).astype(bool),
            pi=np.stack([s["pi"] for s in search_samples]).astype(np.float16)
            if search_samples and search_samples[0].get("pi") is not None else np.zeros((0, 245)),
            action=np.array([s["action"] for s in search_samples], dtype=np.int16),
            turn=np.array([s["turn"] for s in search_samples], dtype=np.int16),
            rank=np.array([s.get("rank", 0) for s in search_samples], dtype=np.int16),
            utility=np.array([s.get("utility", 0.0) for s in search_samples], dtype=np.float32),
        )
    print(f"[single-seat] {json.dumps({k: report[k] for k in ('games','elapsed_s','decisions','illegal','search_samples','search_ms_per_decision','search_seat_mean_rank')}, ensure_ascii=False)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
