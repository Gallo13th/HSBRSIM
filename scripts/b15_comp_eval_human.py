#!/usr/bin/env python3
"""B15 W-off 阵容验收（human-board 训练分布版）。

用 `quality_monitor` 在训练同分布（5 human boards）下打 96 局，dump 每局 learner
最后盘面，再用 current comp_bias 评分；这是比 `top2_lineups`（纯 bot）更贴近训练的
W-off 检查。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections import Counter
from typing import Any, Dict, List

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT,):
    if p not in sys.path:
        sys.path.insert(0, p)

from hsbg.az.train.ppo import CollectConfig  # noqa: E402
from hsbg.az.train.comp_plan_bias import CompPlanBias  # noqa: E402


def _codes(board: List[Any]) -> List[int]:
    out = []
    for x in board:
        if isinstance(x, dict):
            c = x.get("card")
            if c is None:
                c = x.get("cid")
            if c is None:
                continue
            out.append(int(c) + 1)
        elif isinstance(x, int):
            out.append(int(x) + 1)
        elif isinstance(x, str) and x.strip().isdigit():
            out.append(int(x) + 1)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ckpt", required=True)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--games", type=int, default=96)
    ap.add_argument("--device", default="cuda:3")
    ap.add_argument("--out", default="")
    ap.add_argument("--human-boards", default="data/real_library/library_real_quasi_full.jsonl")
    ap.add_argument("--human-p", type=float, default=0.9)
    ap.add_argument("--human-seats", type=int, default=5)
    ap.add_argument("--min-per-comp", type=int, default=0)
    ap.add_argument("--w", type=float, default=0.0)
    ap.add_argument("--keep-w", type=float, default=0.0)
    ap.add_argument("--mode", default="soft")
    ap.add_argument("--spec", default=os.environ.get(
        "HSBRSIM_COMP_PLAN_SPEC", "data/comp_bias_current.json"))
    ap.add_argument("--accept-min-keep", type=int, default=2)
    ap.add_argument("--accept-mode", choices=("any", "benefit", "amp", "benefit_or_amp"),
                    default="benefit_or_amp")
    ap.add_argument("--accept-min-qual", type=int, default=12)
    ap.add_argument("--judge", choices=("strict", "relaxed"), default="strict")
    ap.add_argument("--ban-trinkets", default=os.environ.get(
        "HSBRSIM_BAN_TRINKETS", "BG36_MagicItem_414"))
    args = ap.parse_args()
    qout = os.path.join("runs", "b15_human_eval", args.tag + ".json")
    os.makedirs(os.path.dirname(qout), exist_ok=True)
    env = dict(os.environ)
    env["HSBRSIM_COMP_PLAN_W"] = str(float(args.w))
    env["HSBRSIM_COMP_PLAN_KEEP_W"] = str(float(args.keep_w))
    env["HSBRSIM_COMP_PLAN_MODE"] = str(args.mode)
    env["HSBRSIM_COMP_PLAN_SPEC"] = args.spec
    env["HSBRSIM_BAN_TRINKETS"] = str(args.ban_trinkets or "")
    # W-off 只关 comp 偏置；强制升本规则是训练/部署的一部分，默认保留。
    env.setdefault("HSBRSIM_FORCE_UPGRADE", "1")
    env.setdefault("HSBRSIM_FORCE_UPGRADE_MAX_TIER", "5")
    cmd = [sys.executable, "scripts/quality_monitor.py",
           "--checkpoint", args.ckpt, "--device", args.device,
           "--games", str(args.games), "--seed-base", "520000",
           "--human-boards", args.human_boards,
           "--human-board-seats", str(args.human_seats),
           "--human-board-p", str(args.human_p),
           "--human-board-fidelity", "full", "--human-board-sample", "p75",
           "--human-board-set-tier", "1", "--dump-boards", "1",
           "--out", qout]
    print("[b15-human] run:", " ".join(cmd), flush=True)
    subprocess.run(cmd, env=env, check=True)
    d = json.load(open(qout, encoding="utf-8"))
    cp = CompPlanBias(CollectConfig(comp_plan_w=2.0,
                                   comp_plan_spec=args.spec))
    names = {str(k): str(v.get("name")) for k, v in cp.spec.comps.items()}
    by = Counter()
    qual = Counter()
    rqual = Counter()
    pay = Counter()
    amp = Counter()
    rows = []
    for b in d.get("boards") or []:
        codes = _codes(b.get("board") or [])
        if not codes:
            continue
        m = cp.final_metrics(codes) or {}
        cid = str(m.get("comp") or "")
        if not cid:
            continue
        name = names.get(cid, cid)
        k3 = int(m.get("keep_hits", 0)) >= 3
        ben = bool(m.get("benefit_ok"))
        by[name] += 1
        if k3 and ben:
            qual[name] += 1
        if k3 and ben and bool(m.get("amp")):
            pay[name] += 1
        if bool(m.get("amp")):
            amp[name] += 1
        _k = int(m.get("keep_hits", 0))
        _ok = _k >= args.accept_min_keep and (
            args.accept_mode == "any" or
            (args.accept_mode == "benefit" and ben) or
            (args.accept_mode == "amp" and bool(m.get("amp"))) or
            (args.accept_mode == "benefit_or_amp" and (ben or bool(m.get("amp")))))
        if _ok:
            rqual[name] += 1
        rows.append({"name": name, "keep": int(m.get("keep_hits", 0)),
                     "benefit": int(m.get("benefit", 0)), "benefit_ok": ben,
                     "amp": bool(m.get("amp")), "qualified": bool(k3 and ben),
                     "relaxed_qualified": bool(_ok)})
    all_names = sorted(names.values())
    lines = [f"# B15 W-off human-board 验收（{args.tag}）", "",
             f"- ckpt: `{args.ckpt}`", f"- games: {len(rows)}", "",
             "| comp | 出现 | keep≥3&benefit | keep≥2&(benefit|amp) | payoff_proxy | amp |",
             "|---|---:|---:|---:|---:|---:|"]
    for n in all_names:
        lines.append(f"| {n} | {by.get(n,0)} | {qual.get(n,0)} | {rqual.get(n,0)} | {pay.get(n,0)} | {amp.get(n,0)} |")
    bad = [n for n in all_names if qual.get(n, 0) < args.min_per_comp]
    rbad = [n for n in all_names if rqual.get(n, 0) < args.accept_min_qual]
    lines += ["", "## 判定", ""]
    if args.min_per_comp > 0:
        lines.append(f"- strict {'未达标' if bad else '全部达标'}（min_per_comp={args.min_per_comp}）")
        if bad:
            lines.append("- strict 未达标：" + "、".join(bad))
        else:
            lines.append(f"- strict 全部 {len(all_names)} 套达标")
    lines.append(f"- relaxed keep≥{args.accept_min_keep}&{args.accept_mode}："
                 f"{len(all_names)-len(rbad)}/{len(all_names)} 套 qual≥{args.accept_min_qual}")
    if rbad:
        lines.append("- relaxed 未达标：" + "、".join(rbad))
    out = args.out or os.path.join("runs", "b15_accept", f"b15_human_woff_{args.tag}.md")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    open(out, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    json.dump({"tag": args.tag, "rows": rows, "by": by, "qualified": qual,
               "relaxed_qualified": rqual, "spec": args.spec,
               "payoff": pay, "amp": amp}, open(out + ".json", "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print("\n".join(lines))
    print(f"[b15-human] wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
