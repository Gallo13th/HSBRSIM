#!/usr/bin/env python3
"""Evaluate the external 90M b92v4 policy on the B15 human-board cap panel.

The b92 package expects `taverngym`; a shim next to `agent/` maps the frozen
AutoTavern layout/card_static onto hsbg_engine.  Seat 0 is b92, other seats are
engine bots with optional human-board injection via quality_monitor._play.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import time

import numpy as np
import torch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "_incoming", "90m", "b92_model_pkg")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, PKG)

from hsbg.az.train.common import mask_from_bytes, obs_arrays  # noqa: E402
from hsbg.az.train.human_board_pool import load_pool  # noqa: E402
from hsbg.az.train.policies import Decision, Policy  # noqa: E402
from quality_monitor import _play  # noqa: E402
from infer import FreezeOnce, load_model, to_torch  # noqa: E402
from agent.encoding import ActionTable, ObsLayout, encode_batch  # noqa: E402
from agent.tracker import Tracker  # noqa: E402


class B92Policy(Policy):
    name = "b92_90m"
    supports_pi = False

    def __init__(self, ckpt: str, device: str):
        self.model, self.L, self.at, self.iteration, self.tier = load_model(
            ckpt, torch.device(device))
        self.device = torch.device(device)
        self.tracker = Tracker(1, self.L)
        self.fz = FreezeOnce(self.L.a_freeze, 1)
        self.prev = None

    def reset(self) -> None:
        self.tracker.reset()
        self.fz = FreezeOnce(self.L.a_freeze, 1)
        self.prev = None

    def decide(self, game, seat: int = 0) -> Decision:  # noqa: ANN001
        seat = int(seat)
        if seat != 0:
            return Decision(int(game.bot_action(seat)), None, {"policy": "bot"})
        f, c = obs_arrays(game.observe(seat))
        f = np.asarray(f, dtype=np.float32)
        c = np.asarray(c, dtype=np.int32)
        mask = mask_from_bytes(game.legal_mask(seat))
        obs = {"features": f[None, :].copy(), "cards": c[None, :].copy(),
               "action_mask": mask[None, :].copy()}
        self.prev = f.copy()
        self.fz.apply(obs, np.ones(1, dtype=bool))
        extra = self.tracker.render()
        enc = encode_batch(self.L, obs["features"], obs["cards"],
                           extra_global=extra, opp_cards=True)
        tens = to_torch(enc, self.device)
        m = torch.from_numpy(obs["action_mask"]).to(self.device)
        a, _logp, _v = self.model.act(tens, m, deterministic=True)
        action = int(a.item())
        if not (0 <= action < self.L.n_actions and bool(mask[action])):
            action = int(np.flatnonzero(mask)[0]) if mask.any() else 0
        return Decision(action, None, {"policy": self.name, "tier": self.tier})

    def note_execution(self, action: int, *, seat: int = 0, turn: int = 0,
                       accepted: bool = True, game=None) -> None:  # noqa: ANN001
        if game is None or self.prev is None:
            return
        try:
            f, _c = obs_arrays(game.observe(int(seat)))
            new = np.asarray(f, dtype=np.float32)
            self.tracker.update(self.prev[None, :], np.array([int(action)]),
                                new[None, :], None)
            self.prev = new
            self.fz.observe(np.array([int(action)]), np.array([False]))
        except Exception:
            pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--checkpoint", required=True)
    ap.add_argument("--games", type=int, default=96)
    ap.add_argument("--seed-base", type=int, default=520000)
    ap.add_argument("--device", default="cuda:0")
    ap.add_argument("--out", required=True)
    ap.add_argument("--human-boards", default="data/real_library/library_real_quasi_full.jsonl")
    ap.add_argument("--human-board-p", type=float, default=0.9)
    ap.add_argument("--human-board-seats", type=int, default=5)
    ap.add_argument("--human-board-sample", default="p75")
    ap.add_argument("--human-board-fidelity", default="full")
    ap.add_argument("--max-steps", type=int, default=5000)
    ap.add_argument("--game-timeout", type=int, default=180)
    args = ap.parse_args()

    pol = B92Policy(args.checkpoint, args.device)
    pool = load_pool(args.human_boards, sample=args.human_board_sample)
    cfg = {"human_board_pool": pool, "human_board_p": float(args.human_board_p),
           "human_board_seats": int(args.human_board_seats),
           "human_board_sample": str(args.human_board_sample),
           "human_board_set_tier": True,
           "human_board_fidelity": str(args.human_board_fidelity),
           "human_board_fast_inject": True,
           "max_steps": int(args.max_steps)}
    rows = []
    t0 = time.time()
    skipped = 0

    class _GameTimeout(Exception):
        pass

    def _alarm(_signum, _frame):
        raise _GameTimeout()

    signal.signal(signal.SIGALRM, _alarm)
    for g in range(int(args.games)):
        signal.alarm(max(1, int(args.game_timeout)))
        try:
            r = _play(int(args.seed_base) + g, pol, cfg)
        except _GameTimeout:
            r = None
            skipped += 1
        finally:
            signal.alarm(0)
        if r:
            rows.append(r)
        if (g + 1) % 16 == 0:
            print(f"[b92] games={g+1}/{args.games} elapsed={time.time()-t0:.0f}s",
                  flush=True)
    placements = [int(r["placement"]) for r in rows]
    by_turn = {}
    for r in rows:
        for row in r.get("turns") or []:
            by_turn.setdefault(int(row["turn"]), []).append(int(row["strength"]))
    turns = []
    for t in sorted(by_turn):
        v = np.asarray(by_turn[t], dtype=np.float64)
        turns.append({"turn": t, "n": int(v.size),
                      "ours_p50": round(float(np.percentile(v, 50)), 1),
                      "ours_p90": round(float(np.percentile(v, 90)), 1),
                      "ours_max": round(float(v.max()), 1)})
    out = {
        "checkpoint": args.checkpoint,
        "policy": "b92_90m",
        "games": len(rows),
        "skipped": int(skipped),
        "seed_base": int(args.seed_base),
        "human_board": {k: v for k, v in cfg.items() if k != "human_board_pool"},
        "placements": placements,
        "mean_rank": round(float(np.mean(placements)), 4) if placements else None,
        "top4": round(float(np.mean([p <= 4 for p in placements])), 4) if placements else None,
        "win": round(float(np.mean([p == 1 for p in placements])), 4) if placements else None,
        "survive_t12_ratio": round(float(np.mean([
            bool(r.get("game_turns", 0) >= 12) for r in rows])), 4) if rows else None,
        "by_turn": turns,
        "elapsed_s": round(time.time() - t0, 1),
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    json.dump(out, open(args.out, "w"), ensure_ascii=False, indent=2)
    print(f"[b92] {json.dumps({k:out[k] for k in ('games','mean_rank','top4','win','survive_t12_ratio')}, ensure_ascii=False)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
