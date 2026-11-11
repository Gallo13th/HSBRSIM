#!/usr/bin/env python3
"""B15 W-off / W-on 阵容覆盖验收（31 套，per-comp 计数）。

流程：
  1) 用 point_report.py 打 N 局（默认 640）+ lineups.json（all 场次）；
  2) W-off：环境里 HSBRSIM_COMP_PLAN_W=0；W-on：W/keep 显式设置；
  3) 用 comp_match 对每个 learner 终局面板取最像的一套；
  4) 输出每套：出现次数、keep≥3、benefit_ok、amp、payoff_proxy（keep≥3 & benefit_ok & amp）
     与合格数；W-off 验收要求每套至少 N=20 个独立合格终局（默认阈值，可改）。

注意：这里是“操作定义”验收，不是统计充分性证明；必须固定 seed 集、独立于训练、
W-off，且排除人类注入/脚本/冻结对手盘面。point_report 的 all 字段是 learner 自己的
终局面板，恰好满足这一点；人类对手盘面不会进入 model.board。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from collections import Counter
from typing import Any, Dict, List

# 让 `from scripts import comp_match` 在直接执行本文件时可用。
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _run_point_report(ckpt: str, tag: str, games: int, device: str, w: float,
                      keep_w: float, mode: str, out_root: str) -> str:
    env = dict(os.environ)
    env["HSBRSIM_COMP_PLAN_W"] = str(float(w))
    env["HSBRSIM_COMP_PLAN_KEEP_W"] = str(float(keep_w))
    env["HSBRSIM_COMP_PLAN_MODE"] = str(mode)
    env["HSBRSIM_COMP_PLAN_SPEC"] = "data/comp_bias_current.json"
    env.setdefault("HSBRSIM_FORCE_UPGRADE", "1")
    env.setdefault("HSBRSIM_FORCE_UPGRADE_MAX_TIER", "5")
    env["HSBRSIM_FORCE_UPGRADE"] = "1"
    env["HSBRSIM_FORCE_UPGRADE_MAX_TIER"] = "5"
    env["HSBRSIM_BAN_TRINKETS"] = "BG36_MagicItem_414"
    run = os.path.join(out_root, "run_" + tag)
    os.makedirs(run, exist_ok=True)
    cmd = [sys.executable, "scripts/point_report.py",
           "--run", run, "--ckpt", ckpt, "--tag", tag,
           "--device", device, "--games", str(games),
           "--skip-curve"]
    print("[b15-eval] run:", " ".join(cmd), flush=True)
    subprocess.run(cmd, env=env, check=True)
    p = os.path.join("runs", "point_reports", os.path.basename(run), tag, "lineups.json")
    if not os.path.isfile(p):
        raise RuntimeError(f"lineups.json 未生成: {p}")
    return p


def _score(lineups: str) -> Dict[str, Any]:
    from scripts import comp_match as cm  # type: ignore
    idx = cm._spec_index(cm.load_spec())
    d = json.load(open(lineups, encoding="utf-8"))
    rows: List[Dict[str, Any]] = []
    for g in d.get("all") or []:
        m = g.get("model") or {}
        b = m.get("board") or []
        if not g.get("ok") or not b:
            continue
        # 只保留 learner 自己的终局面板；人类/脚本不进入 model.board。
        sc = cm.score_board(idx, [int(x.get("card") or 0) for x in b])
        keep3 = int(sc.get("keep_hits", 0)) >= 3
        ben = bool(sc.get("benefit_ok"))
        amp = bool(any(x.get("name") in (
            "布莱恩·铜须", "达卡莱附魔师", "提图斯·瑞文戴尔") for x in b))
        rows.append({"comp": str(sc.get("name")), "keep": int(sc.get("keep_hits", 0)),
                     "benefit": int(sc.get("benefit", 0)),
                     "benefit_min": int(sc.get("benefit_min", 0)),
                     "benefit_ok": ben, "amp": amp,
                     "benefit_ok": ben,
                     "qualified": bool(keep3 and ben),
                     "payoff_proxy": bool(keep3 and ben and amp)})
    by = Counter(r["comp"] for r in rows)
    qual = Counter(r["comp"] for r in rows if r["qualified"])
    pay = Counter(r["comp"] for r in rows if r["payoff_proxy"])
    ampn = Counter(r["comp"] for r in rows if r["amp"])
    return {"games": len(rows), "by_comp": dict(by), "qualified": dict(qual),
            "payoff_proxy": dict(pay), "amp": dict(ampn),
            "rows": rows}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ckpt", required=True)
    ap.add_argument("--tag", default="")
    ap.add_argument("--games", type=int, default=640)
    ap.add_argument("--device", default="cuda:3")
    ap.add_argument("--w", type=float, default=0.0)
    ap.add_argument("--keep-w", type=float, default=0.0)
    ap.add_argument("--mode", default="soft")
    ap.add_argument("--out-root", default="runs/b15_accept")
    ap.add_argument("--min-per-comp", type=int, default=20)
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    tag = args.tag or ("woff" if float(args.w) <= 0 else "won")
    lineups = _run_point_report(args.ckpt, tag, args.games, args.device,
                                args.w, args.keep_w, args.mode, args.out_root)
    data = _score(lineups)
    # 31 套列全；未出现的补 0。
    try:
        from scripts import comp_match as cm  # type: ignore
        specs = cm.load_spec()
        names = sorted({str(v.get("name")) for v in (specs.get("comps") or {}).values()})
    except Exception:  # noqa: BLE001
        names = sorted(data["by_comp"])
    lines = [f"# B15 阵容验收（{tag}）", "",
             f"- ckpt: `{args.ckpt}`",
             f"- games(learner 终局): **{data['games']}**；min_per_comp={args.min_per_comp}",
             f"- W={args.w} keep_w={args.keep_w} mode={args.mode}",
             "", "| comp | 出现 | keep≥3&benefit (合格) | payoff_proxy | amp |",
             "|---|---:|---:|---:|---:|"]
    for n in names:
        lines.append(f"| {n} | {data['by_comp'].get(n,0)} | "
                     f"{data['qualified'].get(n,0)} | "
                     f"{data['payoff_proxy'].get(n,0)} | {data['amp'].get(n,0)} |")
    lines += ["", "## 判定", ""]
    bad = [n for n in names if data["qualified"].get(n, 0) < args.min_per_comp]
    if bad:
        lines.append(f"- **未达标**：{len(bad)}/{len(names)} 套合格数 < {args.min_per_comp}。")
        lines.append("- 未达标套：" + "、".join(bad))
    else:
        lines.append(f"- **全部 {len(names)} 套达标**（每套 ≥{args.min_per_comp} 个独立合格终局）。")
    txt = "\n".join(lines) + "\n"
    out = args.out or os.path.join(args.out_root, f"b15_accept_{tag}.md")
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    open(out, "w", encoding="utf-8").write(txt)
    print(txt)
    print(f"[b15-eval] wrote {out}")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
