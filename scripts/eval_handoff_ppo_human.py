#!/usr/bin/env python3
"""Evaluate the handoff AutoTavern PPO policy on the B15 human cap panel.

The handoff ActorCritic consumes the v1 prefix (3227 floats / 124 cards), so it
can be driven by hsbg_engine directly.  Checkpoints: best.pt / latest.pt.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import numpy as np
import torch
from torch import nn

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from hsbg.az.train.common import mask_from_bytes, obs_arrays  # noqa: E402
from hsbg.az.train.human_board_pool import load_pool  # noqa: E402
from hsbg.az.train.policies import Decision, Policy  # noqa: E402
from quality_monitor import _play  # noqa: E402

OBS_FLOATS, OBS_CARDS, N_ACTIONS, N_CARDS = 3227, 124, 245, 3984


class ActorCritic(nn.Module):
    def __init__(self, embedding_dim: int = 16, hidden_sizes=(256, 256)):
        super().__init__()
        self.embedding = nn.Embedding(N_CARDS, embedding_dim, padding_idx=0)
        width = OBS_FLOATS + OBS_CARDS * embedding_dim
        layers = []
        for hidden in hidden_sizes:
            layers.extend([nn.Linear(width, hidden), nn.LayerNorm(hidden), nn.Tanh()])
            width = hidden
        self.encoder = nn.Sequential(*layers)
        self.actor = nn.Linear(width, N_ACTIONS)
        self.critic = nn.Linear(width, 1)

    def forward(self, features, cards):
        features = features.sign() * features.abs().log1p()
        x = torch.cat((features, self.embedding(cards.long()).flatten(start_dim=1)), dim=1)
        x = self.encoder(x)
        return self.actor(x), self.critic(x).squeeze(-1)


class HandoffPolicy(Policy):
    name = "handoff_ppo"
    supports_pi = False

    def __init__(self, ckpt: str, device: str):
        self.device = torch.device(device)
        ck = torch.load(ckpt, map_location=self.device, weights_only=False)
        cfg = (ck.get("config") or {}).get("model") or {}
        self.model = ActorCritic(int(cfg.get("embedding_dim", 16)),
                                 tuple(cfg.get("hidden_sizes") or (256, 256))).to(self.device)
        self.model.load_state_dict(ck["model"], strict=True)
        self.model.eval()
        self.step = int(ck.get("global_step") or -1)
        self._turn = -1
        self._n = 0

    def _cap(self, game, mask):
        t = int(game.turn)
        if t != self._turn:
            self._turn, self._n = t, 0
        self._n += 1
        if self._n > 48 and bool(mask[0]):
            return 0
        return None

    def decide(self, game, seat: int = 0) -> Decision:  # noqa: ANN001
        if int(seat) != 0:
            return Decision(int(game.bot_action(int(seat))), None, {"policy": "bot"})
        f, c = obs_arrays(game.observe(0))
        mask = mask_from_bytes(game.legal_mask(0))
        capped = self._cap(game, mask)
        if capped is not None:
            return Decision(capped, None, {"policy": self.name, "step": self.step})
        ft = torch.from_numpy(np.asarray(f, np.float32)[None]).to(self.device)
        ct = torch.from_numpy(np.asarray(c, np.int64)[None]).to(self.device)
        mt = torch.from_numpy(mask[None]).to(self.device)
        with torch.no_grad():
            logits, _ = self.model(ft, ct)
            logits = logits.masked_fill(~mt, -1e9)
            a = int(logits.argmax(1).item())
        return Decision(a, None, {"policy": self.name, "step": self.step})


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
    ap.add_argument("--max-steps", type=int, default=5000)
    args = ap.parse_args()
    pol = HandoffPolicy(args.checkpoint, args.device)
    pool = load_pool(args.human_boards, sample=args.human_board_sample)
    cfg = {"human_board_pool": pool, "human_board_p": float(args.human_board_p),
           "human_board_seats": int(args.human_board_seats),
           "human_board_sample": str(args.human_board_sample),
           "human_board_set_tier": True, "human_board_fidelity": "full",
           "human_board_fast_inject": True, "max_steps": int(args.max_steps)}
    rows, t0 = [], time.time()
    for g in range(int(args.games)):
        r = _play(int(args.seed_base) + g, pol, cfg)
        if r:
            rows.append(r)
        if (g + 1) % 16 == 0:
            print(f"[handoff] games={g+1}/{args.games} elapsed={time.time()-t0:.0f}s", flush=True)
    p = [int(r["placement"]) for r in rows]
    out = {"checkpoint": args.checkpoint, "policy": "handoff_ppo", "step": pol.step,
           "games": len(rows), "placements": p,
           "mean_rank": round(float(np.mean(p)), 4) if p else None,
           "top4": round(float(np.mean([x <= 4 for x in p])), 4) if p else None,
           "win": round(float(np.mean([x == 1 for x in p])), 4) if p else None,
           "elapsed_s": round(time.time() - t0, 1)}
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    json.dump(out, open(args.out, "w"), ensure_ascii=False, indent=2)
    print(json.dumps(out, ensure_ascii=False)[:500])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
