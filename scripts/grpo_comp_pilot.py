#!/usr/bin/env python3
"""Comp-specific GRPO pilot: pirate Rogers growth environment.

Restricted shop pool (pirates + neutral + tavern spells), start at turn 1 with
two Sky Admiral Rogers on the board, tier 6 and 10 gold.  Reward is final board
strength plus a small survival term.  GRPO samples a group from the same seed.

Usage:
  PYTHONPATH=rust/python:. python scripts/grpo_comp_pilot.py \
      --checkpoint runs/b15_16m_dynamic_frozen_block2/model.pt \
      --steps 2 --group 2 --smoke
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import sys
import time

import numpy as np
import torch
from torch.distributions import Categorical

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import hsbg_engine as E  # noqa: E402
from hsbg.az.train.common import mask_from_bytes, obs_arrays  # noqa: E402
from hsbg.az.train.model import load_checkpoint  # noqa: E402

ROGERS = "BG33_823"


def card_pool() -> tuple[list[str], list[str]]:
    cat = json.loads(E.catalog_json())
    allowed = set()
    for c in cat:
        if not c.get("in_pool"):
            continue
        races = set(c.get("races") or [])
        if (c.get("kind") == "spell" or "PIRATE" in races or not races
                or c.get("id") in (ROGERS, ROGERS + "_G")):
            allowed.add(str(c["id"]))
    excluded = [str(c["id"]) for c in cat
                if c.get("in_pool") and c.get("kind") in ("minion", "spell")
                and str(c["id"]) not in allowed]
    return sorted(allowed), excluded


def game_config() -> str:
    allowed, excluded = card_pool()
    cfg = json.loads(E.default_config_json())
    cfg["lobby_races"] = 1
    cfg["lobby_types"] = ["PIRATE"]
    cfg["excluded_cards"] = excluded
    cfg["turn_action_caps"] = [60]
    cfg["max_turns"] = 15
    cfg["continue_until_turn"] = 15
    return json.dumps(cfg)


def start_game(seed: int) -> E.Game:
    g = E.Game(seed=int(seed), config_json=game_config())
    # hero selection + first shop initialization
    while not g.is_over() and int(g.turn) == 0:
        if g.needs_action(0):
            m = np.frombuffer(g.legal_mask(0), np.uint8).astype(bool)
            nz = np.flatnonzero(m)
            g.step(0, int(nz[0]) if nz.size else 0)
        for s in range(8):
            if g.needs_action(s):
                g.step(s, int(g.bot_action(s)))
    g.debug(json.dumps({"cmd": "set_player", "p": 0, "tier": 6, "gold": 10, "health": 30}))
    for pos in range(2):
        g.debug(json.dumps({"cmd": "add_minion", "p": 0, "zone": "board",
                            "card": ROGERS, "pos": pos, "golden": False}))
    g.debug(json.dumps({"cmd": "refresh_shop", "p": 0}))
    return g


def board_strength(g: E.Game) -> int:
    try:
        pj = json.loads(g.player_json(0))
        return int(sum(int(m.get("atk") or 0) + int(m.get("hp") or 0)
                       for m in (pj.get("board") or [])))
    except Exception:
        return 0


def run_episode(model, seed: int, device: torch.device, max_turn: int, deterministic: bool,
                max_decisions: int = 3000):
    g = start_game(seed)
    rows = []
    decisions = 0
    while not g.is_over() and int(g.turn) <= int(max_turn) and decisions < int(max_decisions):
        for s in range(8):
            if not g.needs_action(s):
                continue
            if s == 0:
                f, c = obs_arrays(g.observe(0))
                mask = mask_from_bytes(g.legal_mask(0))
                ft = torch.from_numpy(np.asarray(f, np.float32)[None]).to(device)
                ct = torch.from_numpy(np.asarray(c, np.int64)[None]).to(device)
                mt = torch.from_numpy(mask[None].astype(bool)).to(device)
                with torch.no_grad():
                    logits, _rank, _value = model(ft, ct, mt)
                    logits = logits.masked_fill(~mt, -1e9)
                    dist = Categorical(logits=logits)
                    a = int(dist.mode.item()) if deterministic else int(dist.sample().item())
                    logp = float(dist.log_prob(torch.tensor([a], device=device)).item())
                rows.append((ft.detach(), ct.detach(), mt.detach(),
                             torch.tensor([a], device=device), torch.tensor([logp], device=device)))
                g.step(0, a)
                decisions += 1
            else:
                g.step(s, int(g.bot_action(s)))
        if int(g.turn) > int(max_turn):
            break
    strength = board_strength(g)
    turn = int(g.turn)
    reward = math.log1p(strength) + 0.1 * min(turn, max_turn) / max_turn
    return {"reward": reward, "strength": strength, "turn": turn,
            "decisions": decisions, "rows": rows}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--checkpoint", default="runs/b15_16m_dynamic_frozen_block2/model.pt")
    ap.add_argument("--out", default="runs/b15_grpo_pilot")
    ap.add_argument("--steps", type=int, default=2)
    ap.add_argument("--group", type=int, default=2)
    ap.add_argument("--seed", type=int, default=12345)
    ap.add_argument("--max-turn", type=int, default=15)
    ap.add_argument("--lr", type=float, default=1e-6)
    ap.add_argument("--entropy-coef", type=float, default=0.002)
    ap.add_argument("--device", default="cuda:4")
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--eval-games", type=int, default=8)
    ap.add_argument("--eval-seed-base", type=int, default=90000)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    torch.set_num_threads(4)
    model, meta = load_checkpoint(args.checkpoint, device=args.device)
    model.train()
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr)
    rng = random.Random(args.seed)
    def eval_fixed():
        vals = []
        for j in range(int(args.eval_games)):
            ep = run_episode(model, args.eval_seed_base + j, torch.device(args.device),
                             args.max_turn, True)
            vals.append((ep["strength"], ep["reward"], ep["turn"]))
        return {"strength_mean": float(np.mean([v[0] for v in vals])),
                "reward_mean": float(np.mean([v[1] for v in vals])),
                "turn_mean": float(np.mean([v[2] for v in vals])),
                "strengths": [v[0] for v in vals]}
    pre = eval_fixed()
    print(json.dumps({"pre_eval": pre}, ensure_ascii=False), flush=True)
    history = []
    for step in range(int(args.steps)):
        groups = []
        rewards = []
        for j in range(int(args.group)):
            seed = args.seed + step * 1000 + j
            ep = run_episode(model, seed, torch.device(args.device), args.max_turn, False)
            groups.append(ep["rows"])
            rewards.append(ep["reward"])
        r = torch.tensor(rewards, dtype=torch.float32)
        adv = (r - r.mean()) / (r.std(unbiased=False) + 1e-6)
        opt.zero_grad(set_to_none=True)
        loss_val = 0.0
        for ep_rows, a in zip(groups, adv):
            seq_logp = torch.zeros((), device=args.device)
            for ft, ct, mt, action, _old in ep_rows:
                logits, _rank, _value = model(ft, ct, mt)
                logits = logits.masked_fill(~mt, -1e9)
                dist = Categorical(logits=logits)
                seq_logp = seq_logp + dist.log_prob(action)
            seq_logp = seq_logp / max(1, len(ep_rows))
            loss = -a * seq_logp / max(1, len(groups))
            loss.backward()
            loss_val += float(loss.item())
            del seq_logp, loss, ep_rows
            torch.cuda.empty_cache()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()
        loss = torch.tensor(loss_val)
        rec = {"step": step, "loss": float(loss.item()),
               "reward_mean": float(r.mean()), "reward_std": float(r.std(unbiased=False)),
               "decisions": int(sum(len(x) for x in groups)),
               "rewards": [round(x, 3) for x in rewards]}
        history.append(rec)
        print(json.dumps(rec, ensure_ascii=False), flush=True)
        if args.smoke and step + 1 >= int(args.steps):
            break
    post = eval_fixed()
    print(json.dumps({"post_eval": post}, ensure_ascii=False), flush=True)
    torch.save({"state_dict": model.state_dict(), "meta": meta},
               os.path.join(args.out, "model.pt"))
    with open(os.path.join(args.out, "history.jsonl"), "w", encoding="utf-8") as f:
        for rec in history:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
