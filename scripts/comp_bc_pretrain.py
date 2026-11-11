#!/usr/bin/env python3
"""B15 comp-aware BC 最小实现：从 comp_lab/comp_bias 教师 npz 做 masked action CE。"""
from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np
import torch
import torch.nn.functional as F

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from hsbg.az.train.model import load_checkpoint, save_checkpoint  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--samples", default="data/comp_bias_bc/comp_bias_bc.npz")
    ap.add_argument("--init", default="runs/b15_current_spec_10m/model.pt")
    ap.add_argument("--out", default="runs/b15_comp_bc")
    ap.add_argument("--device", default="cuda:7")
    ap.add_argument("--steps", type=int, default=200)
    ap.add_argument("--batch", type=int, default=64)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--only-qualified", type=int, default=1)
    args = ap.parse_args()
    d = np.load(args.samples)
    n = len(d["action"])
    sel = np.arange(n)
    if int(args.only_qualified):
        q = np.asarray(d["final_keep3"]) & np.asarray(d["final_benefit"])
        if int(q.sum()) >= 8:
            sel = np.flatnonzero(q)
    print(f"[comp-bc] samples={n} selected={len(sel)}", flush=True)
    os.makedirs(args.out, exist_ok=True)
    model, meta = load_checkpoint(args.init, device=args.device)
    model.train()
    opt = torch.optim.Adam(model.parameters(), lr=float(args.lr))
    rng = np.random.default_rng(123)
    feats = d["features"].astype(np.float32)
    cards = d["cards"].astype(np.int64)
    masks = d["mask"].astype(bool)
    acts = d["action"].astype(np.int64)
    for step in range(int(args.steps)):
        idx = rng.choice(sel, size=min(int(args.batch), len(sel)), replace=True)
        f = torch.from_numpy(np.ascontiguousarray(feats[idx])).to(args.device)
        c = torch.from_numpy(np.ascontiguousarray(cards[idx])).to(args.device)
        m = torch.from_numpy(np.ascontiguousarray(masks[idx])).to(args.device)
        a = torch.from_numpy(np.ascontiguousarray(acts[idx])).to(args.device)
        out = model(f, c, m)
        logits = out[0] if isinstance(out, tuple) else out
        logits = logits.masked_fill(~m, -1e9)
        loss = F.cross_entropy(logits, a)
        opt.zero_grad(set_to_none=True)
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()
        if step % 20 == 0 or step == int(args.steps) - 1:
            with torch.no_grad():
                pred = logits.argmax(-1)
                acc = float((pred == a).float().mean())
            print(f"[comp-bc] step={step} loss={float(loss):.4f} acc={acc:.3f}", flush=True)
    model.eval()
    save_checkpoint(model, os.path.join(args.out, "model.pt"),
                    meta={**meta, "bc_pretrained": True, "bc_steps": int(args.steps),
                          "bc_samples": int(len(sel)), "bc_kind": "comp_action_ce"})
    with open(os.path.join(args.out, "meta.json"), "w", encoding="utf-8") as f:
        json.dump({"init": args.init, "samples": args.samples, "selected": int(len(sel)),
                   "steps": int(args.steps), "lr": args.lr,
                   "only_qualified": bool(int(args.only_qualified))}, f, indent=1)
    print(f"[comp-bc] wrote {args.out}/model.pt", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
