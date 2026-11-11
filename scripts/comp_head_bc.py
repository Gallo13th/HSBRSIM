#!/usr/bin/env python3
"""B15 comp head BC：冻结主干，只用 ideal teacher 的终局标签训练 4 维 comp_head。

不改变动作策略，避免全模型 BC 的灾难性遗忘；产出可直接接 PPO aux 的 head。
"""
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

from hsbg.az.train.model import attach_comp_head, load_checkpoint, save_checkpoint  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--samples", default="data/ideal_comp_bc_all/ideal_comp_bc.npz")
    ap.add_argument("--init", default="runs/b15_growth12_5m/model.pt")
    ap.add_argument("--out", default="runs/b15_comp_head_bc")
    ap.add_argument("--device", default="cuda:7")
    ap.add_argument("--steps", type=int, default=300)
    ap.add_argument("--batch", type=int, default=256)
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--holdout", type=float, default=0.2)
    args = ap.parse_args()
    d = np.load(args.samples)
    n = len(d["action"])
    ep = np.asarray(d["episode_id"])
    ue = np.unique(ep)
    rng = np.random.default_rng(20261112)
    rng.shuffle(ue)
    nv = max(1, int(round(len(ue) * float(args.holdout))))
    val_ep = set(int(x) for x in ue[-nv:])
    val = np.array([int(x) in val_ep for x in ep])
    tr = np.flatnonzero(~val)
    va = np.flatnonzero(val)
    feats = d["features"].astype(np.float32)
    cards = d["cards"].astype(np.int64)
    y = np.stack([np.asarray(d["final_keep3"]).astype(np.float32),
                  np.asarray(d["final_benefit"]).astype(np.float32),
                  np.asarray(d["final_amp"]).astype(np.float32),
                  np.zeros(n, np.float32)], axis=1)
    os.makedirs(args.out, exist_ok=True)
    model, meta = load_checkpoint(args.init, device=args.device)
    if getattr(model, "comp_head", None) is None:
        attach_comp_head(model)
    for p in model.parameters():
        p.requires_grad_(False)
    for p in model.comp_head.parameters():
        p.requires_grad_(True)
    model.comp_head.train()
    opt = torch.optim.Adam(model.comp_head.parameters(), lr=float(args.lr))
    rng2 = np.random.default_rng(7)

    def run(idx, train: bool):
        f = torch.from_numpy(np.ascontiguousarray(feats[idx])).to(args.device)
        c = torch.from_numpy(np.ascontiguousarray(cards[idx])).to(args.device)
        out = model.forward_comp(f, c)
        z = out[1] if isinstance(out, tuple) else out
        if z is None:
            raise RuntimeError("comp_head 未 attach")
        yy = torch.from_numpy(np.ascontiguousarray(y[idx])).to(args.device)
        loss = (F.binary_cross_entropy_with_logits(z[:, 0], yy[:, 0])
                + F.binary_cross_entropy_with_logits(z[:, 1], yy[:, 1])
                + F.binary_cross_entropy_with_logits(z[:, 2], yy[:, 2])) / 3.0
        return loss, z, yy

    best = (1e9, None)
    for step in range(int(args.steps)):
        idx = rng2.choice(tr, size=min(int(args.batch), len(tr)), replace=True)
        loss, z, yy = run(idx, True)
        if loss.requires_grad:
            opt.zero_grad(set_to_none=True)
            loss.backward()
            opt.step()
        if step % 10 == 0 or step == int(args.steps) - 1:
            with torch.no_grad():
                vl = 0.0
                nb = 0
                correct = 0
                tot = 0
                for i in range(0, len(va), int(args.batch)):
                    vi = va[i:i + int(args.batch)]
                    lv, zv, yv = run(vi, False)
                    vl += float(lv)
                    nb += 1
                    pred = (zv[:, :3] > 0).float()
                    correct += int((pred == yv[:, :3]).sum())
                    tot += int(pred.numel())
                vl /= max(1, nb)
            if vl < best[0]:
                best = (vl, {k: v.detach().clone() for k, v in model.comp_head.state_dict().items()})
            if step % 50 == 0 or step == int(args.steps) - 1:
                print(f"[comp-head-bc] step={step} train={float(loss):.4f} val={vl:.4f} "
                      f"acc={correct/max(1,tot):.3f} best={best[0]:.4f}", flush=True)
    if best[1] is not None:
        model.comp_head.load_state_dict(best[1])
    save_checkpoint(model, os.path.join(args.out, "model.pt"),
                    meta={**meta, "comp_head_bc": True, "comp_best_val": float(best[0])})
    json.dump({"init": args.init, "samples": args.samples, "best_val": float(best[0]),
               "steps": int(args.steps), "lr": args.lr},
              open(os.path.join(args.out, "meta.json"), "w"), indent=1)
    print(f"[comp-head-bc] wrote {args.out}/model.pt best_val={best[0]:.4f}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
