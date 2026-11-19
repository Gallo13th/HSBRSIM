#!/usr/bin/env python3
"""Collect search-teacher labels for B15 Phase A (search distillation).

Runs the same human-board panel as quality_monitor, wraps PPOSelfPlayPolicy with
InferSearchPolicy, and saves only decisions where search produced a teacher pi.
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
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from hsbg.az.train.common import mask_from_bytes, obs_arrays  # noqa: E402
from hsbg.az.train.human_board_pool import load_pool  # noqa: E402
from hsbg.az.train.infer_search import InferSearchConfig, InferSearchPolicy  # noqa: E402
from hsbg.az.train.model import load_checkpoint  # noqa: E402
from hsbg.az.train.ppo import CollectConfig, PPOEvaluator, PPOSelfPlayPolicy  # noqa: E402
from quality_monitor import _play  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--checkpoint", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--games", type=int, default=200)
    ap.add_argument("--seed-base", type=int, default=520000)
    ap.add_argument("--device", default="cuda:0")
    ap.add_argument("--human-boards", default="data/real_library/library_real_quasi_full.jsonl")
    ap.add_argument("--human-board-p", type=float, default=0.9)
    ap.add_argument("--human-board-seats", type=int, default=5)
    ap.add_argument("--human-board-sample", default="p75")
    ap.add_argument("--human-board-fidelity", default="full")
    ap.add_argument("--shard-size", type=int, default=2000)
    args = ap.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)
    model, meta = load_checkpoint(args.checkpoint, device=args.device)
    ev = PPOEvaluator(model, device=args.device,
                      norm_mean=meta.get("norm_mean"), norm_std=meta.get("norm_std"))
    cfg = CollectConfig(games=1, seed=int(args.seed_base), opponent="bot",
                        behavior="net", max_steps=20000)
    base = PPOSelfPlayPolicy(model, device=args.device, config=cfg, eval_fn=ev,
                             seed=int(args.seed_base), move_model=False)
    scfg = InferSearchConfig(
        enabled=1, turns=1, max_searches_per_turn=3, topk=8,
        search_when="carrier_or_spell", action="pi_argmax",
        tier_bonus=0.10, health_bonus=0.05, seed=int(args.seed_base),
        use_base_prior=0).validate()
    pol = InferSearchPolicy(base, evaluator=ev, config=scfg, device=str(args.device))

    buf: List[Dict[str, Any]] = []
    shard = 0

    def flush() -> None:
        nonlocal buf, shard
        if not buf:
            return
        path = os.path.join(args.out_dir, f"labels_{shard:05d}.npz")
        np.savez_compressed(
            path,
            features=np.stack([x["f"] for x in buf]).astype(np.float32),
            cards=np.stack([x["c"] for x in buf]).astype(np.int16),
            mask=np.stack([x["m"] for x in buf]).astype(np.bool_),
            pi=np.stack([x["pi"] for x in buf]).astype(np.float16),
            action=np.array([x["a"] for x in buf], dtype=np.int16),
            turn=np.array([x["t"] for x in buf], dtype=np.int16),
            seed=np.array([x["s"] for x in buf], dtype=np.int32),
        )
        print(f"[labels] wrote {path} n={len(buf)}", flush=True)
        buf = []
        shard += 1

    orig_decide = pol.decide

    def decide(game: Any, seat: int):  # noqa: ANN001
        dec = orig_decide(game, seat)
        try:
            if (dec.pi is not None
                    and bool((dec.info or {}).get("search"))
                    and not bool((dec.info or {}).get("forced"))):
                f, c = obs_arrays(game.observe(int(seat)))
                m = mask_from_bytes(game.legal_mask(int(seat)))
                p = np.asarray(dec.pi, dtype=np.float32).reshape(-1)
                if p.size == int(m.size):
                    buf.append({"f": np.asarray(f, dtype=np.float32).copy(),
                                "c": np.asarray(c, dtype=np.int16).copy(),
                                "m": m.copy(), "pi": p.copy(),
                                "a": int(dec.action), "t": int(game.turn),
                                "s": int(args.seed_base)})
                    if len(buf) >= int(args.shard_size):
                        flush()
        except BaseException as exc:  # noqa: BLE001 - labels must not kill games
            print(f"[labels] capture failed: {exc!r}", file=sys.stderr, flush=True)
        return dec

    pol.decide = decide  # type: ignore[assignment]
    pool = load_pool(args.human_boards, sample=args.human_board_sample)
    cfg_dict: Dict[str, Any] = {
        "human_board_pool": pool,
        "human_board_p": float(args.human_board_p),
        "human_board_seats": int(args.human_board_seats),
        "human_board_sample": str(args.human_board_sample),
        "human_board_set_tier": True,
        "human_board_fidelity": str(args.human_board_fidelity),
        "human_board_fast_inject": True,
    }
    t0 = time.time()
    for g in range(int(args.games)):
        _play(int(args.seed_base) + g, pol, cfg_dict)
        if (g + 1) % 10 == 0:
            print(f"[labels] games={g+1} samples={shard*args.shard_size+len(buf)} "
                  f"elapsed={time.time()-t0:.0f}s", flush=True)
    flush()
    print(f"[labels] done games={args.games} shards={shard} elapsed={time.time()-t0:.0f}s",
          flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
