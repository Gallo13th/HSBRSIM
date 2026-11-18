#!/usr/bin/env python3
"""Build a ~1M entity model from a larger checkpoint by structured truncation.

The small model is a sub-network of the source: matching tensors copy the
top-left overlap; transformer layers copy the first ``n_layers``.  No data or
labels are fabricated.  Use ``--dry-run`` to print the parameter count only.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict

import torch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from hsbg.az.train.entity_model import build_entity_net  # noqa: E402


def _load_sd(path: str) -> Dict[str, Any]:
    obj = torch.load(path, map_location="cpu", weights_only=False)
    if isinstance(obj, dict) and "state_dict" in obj:
        return dict(obj["state_dict"])
    if isinstance(obj, dict):
        return dict(obj)
    raise ValueError(f"checkpoint 不是 dict: {path}")


def _copy_overlap(dst: torch.Tensor, src: torch.Tensor) -> None:
    """Copy overlapping top-left block (all dims)."""
    if dst.ndim == 0:
        dst.copy_(src)
        return
    n = min(dst.ndim, src.ndim)
    dst_shape = tuple(dst.shape[:n])
    src_shape = tuple(src.shape[:n])
    shape = tuple(min(a, b) for a, b in zip(dst_shape, src_shape))
    if any(s == 0 for s in shape):
        return
    idx = tuple(slice(0, s) for s in shape)
    dst[idx].copy_(src[idx])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--d-model", type=int, default=128)
    ap.add_argument("--n-layers", type=int, default=4)
    ap.add_argument("--n-heads", type=int, default=4)
    ap.add_argument("--dim-ff", type=int, default=512)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    src = _load_sd(args.src)
    model = build_entity_net(
        d_model=int(args.d_model), n_layers=int(args.n_layers),
        n_heads=int(args.n_heads), dim_ff=int(args.dim_ff),
        arch="entity", seq_head=False, bc_card_head=False,
        move_head_split=False, strength_head=False, process_head=False,
    )
    dst = model.state_dict()
    n_params = sum(int(p.numel()) for p in model.parameters())
    print(f"[small-init] src={args.src} d={args.d_model} layers={args.n_layers} "
          f"heads={args.n_heads} params={n_params / 1e6:.3f}M", flush=True)
    if args.dry_run:
        return 0
    copied = 0
    skipped = []
    with torch.no_grad():
        for k, d in dst.items():
            s = src.get(k)
            if s is None:
                skipped.append(k)
                continue
            _copy_overlap(d, s)
            copied += 1
    meta = {
        "arch": "entity",
        "d_model": int(args.d_model),
        "n_layers": int(args.n_layers),
        "n_heads": int(args.n_heads),
        "seq_head": False,
        "bc_card_head": False,
        "small_init": {
            "source": os.path.abspath(args.src),
            "mode": "structured_truncation_top_left",
            "source_tensors_copied": copied,
            "source_tensors_skipped": len(skipped),
        },
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    torch.save({"state_dict": model.state_dict(), "meta": meta}, args.out)
    print(f"[small-init] copied={copied} skipped={len(skipped)} -> {args.out}")
    print("[small-init] skipped:", ", ".join(skipped[:12]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
