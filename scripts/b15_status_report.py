#!/usr/bin/env python3
"""B15 轻量状态报告：训练进度 + 最新 eval panel + 可选 comp 结构 + 资源。

用法：
  PYTHONPATH=rust/python:. python scripts/b15_status_report.py \
      --run runs/b15_stage1_soft_keep_10m \
      --out runs/b15_stage1_soft_keep_10m/reports/status_$(date +%H%M).md

不依赖 stage_monitor/points.jsonl；B15 阶段0/1 的短跑也能出报告。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import subprocess
import sys
from datetime import datetime
from typing import Any, Dict, List, Optional


def _load_history(run: str) -> List[Dict[str, Any]]:
    p = os.path.join(run, "history.jsonl")
    rows = []
    if not os.path.isfile(p):
        return rows
    for line in open(p, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(d, dict) and isinstance(d.get("collect"), dict):
            rows.append(d)
    return rows


def _pid_for(run: str) -> Optional[int]:
    base = os.path.basename(run.rstrip("/"))
    try:
        out = subprocess.check_output(["ps", "-eo", "pid=,args="], text=True)
    except Exception:  # noqa: BLE001
        return None
    for line in out.splitlines():
        if "train_entity_sync.py" in line and base in line:
            try:
                return int(line.split(None, 1)[0])
            except Exception:  # noqa: BLE001
                pass
    return None


def _gpu_table() -> List[str]:
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=index,memory.used,utilization.gpu",
             "--format=csv,noheader"], text=True)
        return [x.strip() for x in out.splitlines() if x.strip()]
    except Exception:  # noqa: BLE001
        return []


def _eval_panel(run: str) -> Dict[str, Any]:
    base = os.path.basename(run.rstrip("/"))
    p = os.path.join("runs", "eval_panel", base + "_panel.json")
    if not os.path.isfile(p):
        return {}
    try:
        d = json.load(open(p, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    return {k: d.get(k) for k in (
        "games", "mean_rank", "top4", "win", "death_strength_p50",
        "tier_ge5_t15", "survive_t12_ratio")}


def _comp_structure(run: str) -> Dict[str, Any]:
    base = os.path.basename(run.rstrip("/"))
    paths = sorted(glob.glob(os.path.join("runs", "point_reports", base, "*", "lineups.json")))
    if not paths:
        return {}
    path = max(paths, key=os.path.getmtime)
    try:
        from scripts import comp_match as cm  # type: ignore
        idx = cm._spec_index(cm.load_spec())
        d = json.load(open(path, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"path": path}
    amps = ("布莱恩·铜须", "达卡莱附魔师", "提图斯·瑞文戴尔")
    rows = []
    for g in d.get("all") or []:
        m = g.get("model") or {}
        b = m.get("board") or []
        if not g.get("ok") or not (0 < int(m.get("placement") or 0) <= 2) or not b:
            continue
        sc = cm.score_board(idx, [int(x.get("card") or 0) for x in b])
        rows.append((sum(1 for x in b if x.get("name") in amps), sc))
    if not rows:
        return {"path": path}
    return {
        "path": path, "n": len(rows),
        "amp": sum(1 for a, _ in rows if a > 0),
        "keep3": sum(1 for _, s in rows if s.get("keep_hits", 0) >= 3),
        "benefit_ok": sum(1 for _, s in rows if s.get("benefit_ok")),
        "mean_keep": round(sum(float(s.get("keep_hits", 0)) for _, s in rows) / len(rows), 2),
        "top_comps": sorted(
            ((str(s.get("name")), 1) for _, s in rows),
            key=lambda kv: -kv[1])[:1],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    run = args.run.rstrip("/")
    rows = _load_history(run)
    total = sum(int(r["collect"].get("decisions") or 0) for r in rows)
    last = rows[-1]["collect"] if rows else {}
    panel = _eval_panel(run)
    structure = _comp_structure(run)
    pid = _pid_for(run)
    status = "RUNNING" if pid else "STOPPED"
    lines = [
        f"# B15 状态（{datetime.now().strftime('%F %T')}）",
        "",
        f"- run：`{run}`；状态：**{status}**" + (f"（pid {pid}）" if pid else ""),
        f"- 本 run collect decisions：**{total:,}**；iters：{len(rows)}",
        f"- 最近 iter：decisions={last.get('decisions')}，"
        f"dec/s={last.get('decisions_per_s')}，illegal={last.get('illegal_actions')}",
        f"- comp_plan：soft_keep={last.get('comp_plan_soft_keep')} "
        f"final_bonus={last.get('comp_plan_final_bonus')} "
        f"loop={last.get('comp_plan_loop')} ben={last.get('comp_plan_ben')}",
        f"- aux：comp_aux_loss={((rows[-1].get('ppo') or {}).get('comp_aux_loss') if rows else None)} "
        f"ceiling_aux_loss={((rows[-1].get('ppo') or {}).get('ceiling_aux_loss') if rows else None)}",
        "",
    ]
    if panel:
        lines += ["## 最新 eval panel（human 96）", "",
                  f"- games={panel.get('games')} rank={panel.get('mean_rank')} "
                  f"top4={panel.get('top4')} strength={panel.get('death_strength_p50')} "
                  f"tier5@t15={panel.get('tier_ge5_t15')} survive12={panel.get('survive_t12_ratio')}",
                  ""]
    if structure:
        lines += ["## 最新 comp 结构（前二盘面）", "",
                  f"- lineups=`{structure.get('path')}`",
                  f"- n={structure.get('n')} keep≥3={structure.get('keep3')} "
                  f"benefit_ok={structure.get('benefit_ok')} amp={structure.get('amp')} "
                  f"mean_keep={structure.get('mean_keep')}", ""]
    gpus = _gpu_table()
    if gpus:
        lines += ["## GPU", ""] + [f"- {g}" for g in gpus] + [""]
    txt = "\n".join(lines) + "\n"
    if args.out:
        os.makedirs(os.path.dirname(args.out), exist_ok=True)
        open(args.out, "w", encoding="utf-8").write(txt)
        print(f"[b15-status] wrote {args.out}")
    sys.stdout.write(txt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
