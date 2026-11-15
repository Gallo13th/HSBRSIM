#!/usr/bin/env python3
"""B15 终局阵容可视化：strength 分布 + top 盘面卡片名单。"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, List

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager as fm
from matplotlib.patches import FancyBboxPatch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT, os.path.join(ROOT, "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

from hsbg.az.train.ppo import CollectConfig
from hsbg.az.train.comp_plan_bias import CompPlanBias
import comp_lab as CL


def _font(size: int = 11):
    path = "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc"
    if os.path.exists(path):
        return fm.FontProperties(fname=path, size=size)
    return fm.FontProperties(size=size)


def _cards(board: List[Any], detail: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for i, x in enumerate(board):
        c = x.get("card", x.get("cid")) if isinstance(x, dict) else x
        try:
            c = int(c)
        except (TypeError, ValueError):
            c = 0
        meta = CL.CAT.get(c) or {}
        d = detail[i] if i < len(detail) else {}
        out.append({
            "card": c,
            "name": str(meta.get("name_zh") or c),
            "atk": int(d.get("atk") or 0),
            "hp": int(d.get("hp") or 0),
            "tier": int(d.get("tier") or 0),
            "golden": bool(d.get("golden") or False),
        })
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--spec", default="data/comp_bias_current_25.json")
    ap.add_argument("--out", default="artifacts/b15_curriculum/lineups_lp300m.png")
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--sort", choices=("strength", "comp"), default="strength")
    args = ap.parse_args()
    cp = CompPlanBias(CollectConfig(comp_plan_w=2.0, comp_plan_spec=args.spec))
    d = json.load(open(args.input, encoding="utf-8"))
    rows = []
    for b in d.get("boards") or []:
        codes = [int(x) + 1 for x in (b.get("board") or []) if str(x).isdigit()]
        m = cp.final_metrics(codes) or {}
        rows.append({
            "strength": float(b.get("strength") or 0),
            "count": len(codes),
            "placement": b.get("placement"),
            "turn": b.get("turn"),
            "tier": b.get("tier"),
            "comp": m.get("name", ""),
            "keep": int(m.get("keep_hits", 0)),
            "benefit": bool(m.get("benefit_ok")),
            "amp": bool(m.get("amp")),
            "cards": _cards(b.get("board") or [], b.get("board_detail") or []),
        })
    ss = np.asarray([r["strength"] for r in rows], dtype=float)
    keeps = np.asarray([r["keep"] for r in rows], dtype=int)
    if args.sort == "comp":
        top = sorted(rows, key=lambda r: (r["keep"], r["benefit"], r["amp"], r["strength"]),
                     reverse=True)[:args.top]
    else:
        top = sorted(rows, key=lambda r: r["strength"], reverse=True)[:args.top]

    fp = _font(11); fpb = _font(13)
    fig = plt.figure(figsize=(18, 18), facecolor="#11151c")
    gs = fig.add_gridspec(3, 5, height_ratios=[1.0, 1.0, 2.6], hspace=0.35, wspace=0.25)
    _sub = "终局阵容（按 comp 接近度）" if args.sort == "comp" else "终局阵容（按 strength）"
    fig.suptitle(f"B15 低压力 300M：learner {_sub}（W-off, bot-only, t15）",
                 color="white", fontproperties=_font(20))

    ax = fig.add_subplot(gs[0, :3])
    ax.set_facecolor("#11151c")
    bins = np.logspace(np.log10(max(10, ss.min())), np.log10(max(11, ss.max())), 40)
    ax.hist(ss, bins=bins, color="#4fb3ff", alpha=.85)
    ax.set_xscale("log")
    for v, c, lab in ((np.median(ss), "#ffd166", "median"), (np.percentile(ss, 90), "#ff8c42", "p90"),
                      (ss.max(), "#ff5c7a", "max")):
        ax.axvline(v, color=c, ls="--", lw=1.5, label=f"{lab} {v:,.0f}")
    ax.set_title("终局盘面 strength 分布（Σ atk+hp）", color="white", fontproperties=fpb)
    ax.set_xlabel("strength（整场 7 格总和，log scale）", color="white", fontproperties=fp)
    ax.set_ylabel("局数", color="white", fontproperties=fp)
    ax.tick_params(colors="white")
    ax.legend(facecolor="#222a35", labelcolor="white", prop=fp)
    for s in ax.spines.values():
        s.set_color("#555")

    ax2 = fig.add_subplot(gs[0, 3:])
    ax2.set_facecolor("#11151c")
    vals = [int((keeps == k).sum()) for k in range(0, 4)]
    bars = ax2.bar(["keep 0", "keep 1", "keep 2", "keep ≥3"], vals,
                   color=["#7a869a", "#4fb3ff", "#ffd166", "#ff5c7a"])
    for b, v in zip(bars, vals):
        ax2.text(b.get_x() + b.get_width() / 2, v + 1, str(v), ha="center",
                 color="white", fontproperties=fp)
    ax2.set_title("目标 comp 的 keep 命中分布", color="white", fontproperties=fpb)
    ax2.tick_params(colors="white")
    ax2.set_facecolor("#11151c")
    for s in ax2.spines.values():
        s.set_color("#555")

    # 分布 vs keep
    ax3 = fig.add_subplot(gs[1, :])
    ax3.set_facecolor("#11151c")
    jit = np.random.default_rng(0).normal(0, .08, size=len(ss))
    ax3.scatter(keeps + jit, ss, s=18, c="#4fb3ff", alpha=.65)
    for k in range(4):
        v = ss[keeps == k]
        if v.size:
            ax3.plot([k - .25, k + .25], [np.median(v)] * 2, color="#ffd166", lw=3)
            ax3.text(k, np.median(v) * 1.10, f"med {np.median(v):,.0f}",
                     ha="center", color="#ffd166", fontproperties=fp)
    ax3.set_yscale("log")
    ax3.set_xticks([0, 1, 2, 3]); ax3.set_xticklabels(["keep 0", "keep 1", "keep 2", "keep ≥3"])
    ax3.set_title("strength vs keep：高强局集中在 keep 0/1（通用高强，不是 comp）",
                  color="white", fontproperties=fpb)
    ax3.set_ylabel("strength（log）", color="white", fontproperties=fp)
    ax3.tick_params(colors="white")
    for s in ax3.spines.values():
        s.set_color("#555")

    # 顶部盘面卡片（top10，2×5）
    sub = gs[2, :].subgridspec(2, 5, hspace=.35, wspace=.18)
    for i, r in enumerate(top[:10]):
        a = fig.add_subplot(sub[i // 5, i % 5])
        a.set_facecolor("#18202b")
        a.set_xticks([]); a.set_yticks([])
        for s in a.spines.values():
            s.set_color("#3a4658")
        a.set_title(f"#{i+1}  strength {r['strength']:,.0f}\n{r['comp']}",
                    color="white", fontproperties=_font(9.5))
        a.text(0.04, 0.90, f"keep={r['keep']}  benefit={r['benefit']}  amp={r['amp']}  "
                          f"place={r['placement']} turn={r['turn']}",
                transform=a.transAxes, color="#ffd166", fontproperties=_font(8.5))
        for j, cd in enumerate(r["cards"][:7]):
            col = "#ffd166" if cd["golden"] else "#dbe7f7"
            a.text(0.04, 0.77 - j * 0.105,
                   f"{j+1}. {cd['name']}  {cd['atk']}/{cd['hp']}",
                   transform=a.transAxes, color=col, fontproperties=_font(8.8))

    fig.text(0.5, 0.005,
             "strength = 整场 7 格 Σ(atk+hp)，不是单随从；death_strength_p50 只统计死亡/失败盘面，不是全体终局。",
             ha="center", color="#9fb0c7", fontproperties=_font(10))
    os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
    fig.savefig(args.out, dpi=160, facecolor=fig.get_facecolor(), bbox_inches="tight")
    print(f"[viz] wrote {args.out}  boards={len(rows)} top={len(top)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
