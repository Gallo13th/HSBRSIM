#!/usr/bin/env python3
"""Phase A: distill InferSearchPolicy π_search into the 16M entity policy."""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import time
from typing import Any, Dict, List, Tuple

import numpy as np
import torch
import torch.nn.functional as F

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from hsbg.az.train.model import load_checkpoint  # noqa: E402


def _load_shards(path: str) -> Tuple[np.ndarray, ...]:
    files = sorted(glob.glob(os.path.join(path, "labels_*.npz")))
    if not files:
        raise SystemExit(f"no labels_*.npz in {path}")
    fs, cs, ms, ps, acts, turns = [], [], [], [], [], []
    for f in files:
        with np.load(f) as z:
            fs.append(z["features"])
            cs.append(z["cards"])
            ms.append(z["mask"])
            ps.append(z["pi"])
            acts.append(z["action"])
            turns.append(z["turn"])
    print(f"[distill] shards={len(files)} samples={sum(len(x) for x in fs)}", flush=True)
    return (np.concatenate(fs), np.concatenate(cs).astype(np.int64),
            np.concatenate(ms).astype(bool), np.concatenate(ps).astype(np.float32),
            np.concatenate(acts).astype(np.int64), np.concatenate(turns))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--checkpoint", required=True)
    ap.add_argument("--labels", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--device", default="cuda:0")
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--lr", type=float, default=3e-5)
    ap.add_argument("--batch", type=int, default=256)
    ap.add_argument("--val-frac", type=float, default=0.05)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    torch.manual_seed(int(args.seed))
    np.random.seed(int(args.seed))
    model, meta = load_checkpoint(args.checkpoint, device=args.device)
    model.train()
    f, c, m, pi, act, turn = _load_shards(args.labels)
    n = len(f)
    idx = np.random.permutation(n)
    nval = max(1, int(n * float(args.val_frac))) if n > 20 else 0
    val_idx = idx[:nval]
    tr_idx = idx[nval:]
    print(f"[distill] train={len(tr_idx)} val={nval} pi_dim={pi.shape[1]}", flush=True)
    opt = torch.optim.AdamW(model.parameters(), lr=float(args.lr), weight_decay=0.01)
    best = float("inf")
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    for ep in range(int(args.epochs)):
        np.random.shuffle(tr_idx)
        tot = 0.0
        nb = 0
        t0 = time.time()
        model.train()
        for i in range(0, len(tr_idx), int(args.batch)):
            sel = tr_idx[i:i + int(args.batch)]
            fb = torch.as_tensor(f[sel], device=args.device)
            cb = torch.as_tensor(c[sel], device=args.device)
            mb = torch.as_tensor(m[sel], device=args.device)
            pb = torch.as_tensor(pi[sel], device=args.device, dtype=torch.float32)
            pb = pb / pb.sum(dim=1, keepdim=True).clamp_min(1e-8)
            try:
                out = model(fb, cb, mb)
                logits = out[0] if isinstance(out, tuple) else out
            except TypeError:
                logits = model.forward_model(fb, cb, mb)
            logp = F.log_softmax(logits, dim=-1)
            loss = -(pb * logp).sum(dim=-1).mean()
            opt.zero_grad(set_to_none=True)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            tot += float(loss.detach())
            nb += 1
            if nb % 20 == 0:
                print(f"[distill] ep={ep} b={nb} loss={tot/nb:.4f}", flush=True)
        tr_loss = tot / max(1, nb)
        val_loss = float("nan")
        if nval:
            model.eval()
            with torch.no_grad():
                sel = val_idx
                fb = torch.as_tensor(f[sel], device=args.device)
                cb = torch.as_tensor(c[sel], device=args.device)
                mb = torch.as_tensor(m[sel], device=args.device)
                pb = torch.as_tensor(pi[sel], device=args.device, dtype=torch.float32)
                pb = pb / pb.sum(dim=1, keepdim=True).clamp_min(1e-8)
                out = model(fb, cb, mb)
                logits = out[0] if isinstance(out, tuple) else out
                val_loss = float(-(pb * F.log_softmax(logits, dim=-1)).sum(dim=-1).mean())
        print(f"[distill] epoch={ep} train={tr_loss:.4f} val={val_loss:.4f} "
              f"elapsed={time.time()-t0:.0f}s", flush=True)
        if val_loss < best:
            best = val_loss
            md = dict(meta or {})
            md["search_distill"] = {"labels": os.path.abspath(args.labels),
                                    "samples": int(n), "epoch": int(ep),
                                    "val_ce": float(val_loss)}
            torch.save({"state_dict": model.state_dict(), "meta": md}, args.out)
            print(f"[distill] saved best -> {args.out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
