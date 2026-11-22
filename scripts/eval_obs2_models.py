#!/usr/bin/env python3
"""Run obs2-native policies (DGH / handoff PPO) on the DGH taverngym 1.1 wheel.

Seat 0 is the policy; seats 1..7 are the engine's scripted bots.  A per-turn
action cap prevents the handoff policy's Move loop from stalling.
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
DGH = os.path.join(ROOT, "_incoming_eval2", "DGH")
sys.path.insert(0, DGH)
sys.path.insert(0, os.path.join(DGH, "code"))

import taverngym as tg  # noqa: E402
import tavern_rl_obs as O  # noqa: E402
from tavern_simple_model import TavernNet  # noqa: E402


class HandoffNet(nn.Module):
    def __init__(self, embedding_dim=16, hidden_sizes=(256, 256)):
        super().__init__()
        self.embedding = nn.Embedding(3984, embedding_dim, padding_idx=0)
        width = 3227 + 124 * embedding_dim
        layers = []
        for hid in hidden_sizes:
            layers += [nn.Linear(width, hid), nn.LayerNorm(hid), nn.Tanh()]
            width = hid
        self.encoder = nn.Sequential(*layers)
        self.actor = nn.Linear(width, 245)
        self.critic = nn.Linear(width, 1)

    def forward(self, f, c):
        f = f.sign() * f.abs().log1p()
        x = torch.cat((f, self.embedding(c.long()).flatten(1)), 1)
        x = self.encoder(x)
        return self.actor(x), self.critic(x).squeeze(-1)


def load_model(kind: str, path: str):
    if kind == "dgh":
        ck = torch.load(path, map_location="cpu", weights_only=False)
        net = TavernNet(**{}) if False else None
        from tavern_simple_model import NetConfig
        cfg = NetConfig(**{k: v for k, v in ck["net_cfg"].items()
                           if k in NetConfig.__dataclass_fields__})
        net = TavernNet(cfg)
        net.load_state_dict(ck["model"])
        net.eval()
        return net, "dgh", int(ck.get("iter", -1))
    ck = torch.load(path, map_location="cpu", weights_only=False)
    cfg = (ck.get("config") or {}).get("model") or {}
    net = HandoffNet(int(cfg.get("embedding_dim", 16)),
                     tuple(cfg.get("hidden_sizes") or (256, 256)))
    net.load_state_dict(ck["model"], strict=True)
    net.eval()
    return net, "handoff", int(ck.get("global_step") or -1)


def act(kind: str, net, f: np.ndarray, c: np.ndarray, mask: np.ndarray) -> int:
    if kind == "dgh":
        ob = O.split(f[None].astype(np.float32), c[None].astype(np.int32))
        batch = {k: torch.from_numpy(np.array(v, copy=True)) for k, v in ob.__dict__.items()}
        m = torch.from_numpy(mask[None].astype(bool))
        with torch.no_grad():
            logits = net.forward(batch)["logits"].masked_fill(~m, -1e9)
        return int(logits.argmax(1).item())
    ft = torch.from_numpy(f[:3227][None].astype(np.float32))
    ct = torch.from_numpy(c[:124][None].astype(np.int64))
    mt = torch.from_numpy(mask[None].astype(bool))
    with torch.no_grad():
        logits, _ = net(ft, ct)
        logits = logits.masked_fill(~mt, -1e9)
    return int(logits.argmax(1).item())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--kind", choices=["dgh", "handoff"], required=True)
    ap.add_argument("--checkpoint", required=True)
    ap.add_argument("--games", type=int, default=96)
    ap.add_argument("--seed-base", type=int, default=520000)
    ap.add_argument("--out", required=True)
    ap.add_argument("--cap", type=int, default=48)
    ap.add_argument("--max-steps", type=int, default=20000)
    args = ap.parse_args()
    net, kind, step = load_model(args.kind, args.checkpoint)
    cfg = json.loads(tg.default_config_json())
    cfg["turn_action_caps"] = [int(args.cap)]
    cfg_json = json.dumps(cfg)
    places, t0 = [], time.time()
    for gi in range(int(args.games)):
        game = tg.Game(seed=int(args.seed_base) + gi, config_json=cfg_json)
        steps = 0
        n_by_turn = {}
        while not game.is_over() and steps < int(args.max_steps):
            acted = False
            for s in range(8):
                if not game.needs_action(s):
                    continue
                acted = True
                if s == 0:
                    f = np.frombuffer(game.observe2(0)[0], np.float32)
                    c = np.frombuffer(game.observe2(0)[1], np.int32)
                    mask = np.frombuffer(game.legal_mask(0), np.uint8).astype(bool)
                    turn = int(game.turn)
                    n_by_turn[turn] = n_by_turn.get(turn, 0) + 1
                    if n_by_turn[turn] > int(args.cap) and mask[0]:
                        a = 0
                    else:
                        a = act(kind, net, f, c, mask)
                        if not (0 <= a < 245 and bool(mask[a])):
                            nz = np.flatnonzero(mask)
                            a = int(nz[0]) if nz.size else 0
                    game.step(0, a)
                else:
                    game.step(s, int(game.bot_action(s)))
                steps += 1
                if game.is_over():
                    break
            if not acted:
                break
        if game.is_over():
            places.append(int(game.placements()[0]))
        if (gi + 1) % 16 == 0:
            print(f"[{kind}] games={gi+1}/{args.games} valid={len(places)} "
                  f"elapsed={time.time()-t0:.0f}s", flush=True)
    out = {"kind": kind, "checkpoint": args.checkpoint, "step": step,
           "games": len(places), "placements": places,
           "mean_rank": round(float(np.mean(places)), 4) if places else None,
           "top4": round(float(np.mean([p <= 4 for p in places])), 4) if places else None,
           "win": round(float(np.mean([p == 1 for p in places])), 4) if places else None,
           "elapsed_s": round(time.time() - t0, 1)}
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    json.dump(out, open(args.out, "w"), ensure_ascii=False, indent=2)
    print(json.dumps(out, ensure_ascii=False)[:500])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
