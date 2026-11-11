#!/usr/bin/env python3
"""B15 comp-aware BC（带 holdout / early-stop / KL anchor）。

从 ideal teacher npz 取 qualified episode，按 episode 切 train/val；masked action CE
+ KL(initial policy || current) 锚定，val CE 早停，保存 best。
"""
from __future__ import annotations

import argparse
import copy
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


def _forward_logits(model, f, c, m):
    out = model(f, c, m)
    logits = out[0] if isinstance(out, tuple) else out
    return logits.masked_fill(~m, -1e9)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--samples", default="data/ideal_comp_bc_all/ideal_comp_bc.npz")
    ap.add_argument("--init", default="runs/b15_growth12_5m/model.pt")
    ap.add_argument("--out", default="runs/b15_comp_bc_holdout")
    ap.add_argument("--device", default="cuda:7")
    ap.add_argument("--steps", type=int, default=1000)
    ap.add_argument("--batch", type=int, default=128)
    ap.add_argument("--lr", type=float, default=3e-5)
    ap.add_argument("--holdout", type=float, default=0.2)
    ap.add_argument("--patience", type=int, default=200)
    ap.add_argument("--kl-coef", type=float, default=0.5)
    ap.add_argument("--only-qualified", type=int, default=1)
    args = ap.parse_args()
    d = np.load(args.samples)
    n = len(d["action"])
    sel = np.arange(n)
    if int(args.only_qualified):
        q = np.asarray(d["final_keep3"]) & np.asarray(d["final_benefit"])
        if int(q.sum()) >= 8:
            sel = np.flatnonzero(q)
    ep = np.asarray(d["episode_id"])[sel]
    ue = np.unique(ep)
    rng = np.random.default_rng(20261111)
    rng.shuffle(ue)
    n_val = max(1, int(round(len(ue) * float(args.holdout))))
    val_ep = set(int(x) for x in ue[-n_val:])
    is_val = np.array([int(x) in val_ep for x in ep])
    tr = sel[~is_val]
    va = sel[is_val]
    print(f"[comp-bc] samples={n} qualified={len(sel)} train={len(tr)} val={len(va)} "
          f"val_episodes={len(val_ep)}", flush=True)
    os.makedirs(args.out, exist_ok=True)
    model, meta = load_checkpoint(args.init, device=args.device)
    init_model = copy.deepcopy(model).eval()
    for p in init_model.parameters():
        p.requires_grad_(False)
    model.train()
    opt = torch.optim.Adam(model.parameters(), lr=float(args.lr))
    rng2 = np.random.default_rng(123)
    feats = d["features"].astype(np.float32)
    cards = d["cards"].astype(np.int64)
    masks = d["mask"].astype(bool)
    acts = d["action"].astype(np.int64)

    def batch(idx, train: bool):
        f = torch.from_numpy(np.ascontiguousarray(feats[idx])).to(args.device)
        c = torch.from_numpy(np.ascontiguousarray(cards[idx])).to(args.device)
        m = torch.from_numpy(np.ascontiguousarray(masks[idx])).to(args.device)
        a = torch.from_numpy(np.ascontiguousarray(acts[idx])).to(args.device)
        logits = _forward_logits(model, f, c, m)
        with torch.no_grad():
            ref = _forward_logits(init_model, f, c, m)
        ce = F.cross_entropy(logits, a)
        kl = F.kl_div(F.log_softmax(logits, -1), F.softmax(ref, -1),
                      reduction="batchmean")
        loss = ce + float(args.kl_coef) * kl
        return loss, ce, kl, logits, a

    best = (1e9, None, -1)
    bad = 0
    for step in range(int(args.steps)):
        idx = rng2.choice(tr, size=min(int(args.batch), len(tr)), replace=True)
        loss, ce, kl, logits, a = batch(idx, True)
        opt.zero_grad(set_to_none=True)
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()
        if step % 10 == 0 or step == int(args.steps) - 1:
            model.eval()
            with torch.no_grad():
                vloss = 0.0
                nvb = 0
                for i in range(0, len(va), int(args.batch)):
                    vi = va[i:i + int(args.batch)]
                    lv, _, _, _, _ = batch(vi, False)
                    vloss += float(lv)
                    nvb += 1
                vloss /= max(1, nvb)
            model.train()
            if vloss < best[0] - 1e-6:
                best = (vloss, copy.deepcopy(model.state_dict()), step)
                bad = 0
            else:
                bad += 10
            if step % 20 == 0 or step == int(args.steps) - 1:
                print(f"[comp-bc] step={step} ce={float(ce):.4f} kl={float(kl):.4f} "
                      f"val={vloss:.4f} best={best[0]:.4f}@{best[2]} bad={bad}", flush=True)
            if int(args.patience) > 0 and bad >= int(args.patience):
                print(f"[comp-bc] early stop at {step} (best {best[2]})", flush=True)
                break
    if best[1] is not None:
        model.load_state_dict(best[1])
    model.eval()
    save_checkpoint(model, os.path.join(args.out, "model.pt"),
                    meta={**meta, "bc_pretrained": True, "bc_steps": int(args.steps),
                          "bc_samples": int(len(tr)), "bc_val_samples": int(len(va)),
                          "bc_kind": "comp_action_ce_holdout_kl",
                          "bc_best_step": int(best[2]), "bc_best_val": float(best[0])})
    with open(os.path.join(args.out, "meta.json"), "w", encoding="utf-8") as f:
        json.dump({"init": args.init, "samples": args.samples,
                   "qualified": int(len(sel)), "train": int(len(tr)), "val": int(len(va)),
                   "val_episodes": len(val_ep), "steps": int(args.steps),
                   "lr": args.lr, "kl_coef": args.kl_coef,
                   "best_step": int(best[2]), "best_val": float(best[0])}, f, indent=1)
    print(f"[comp-bc] wrote {args.out}/model.pt best_val={best[0]:.4f}@{best[2]}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
