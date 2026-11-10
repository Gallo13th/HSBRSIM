#!/usr/bin/env python3
"""B14 A/B 汇总：两臂的 history.jsonl + eval panel 对比，输出 markdown。

用于 10M×2 pilot 的快速判读：
- 机制层：decisions / dps / illegal / truncated / entropy / approx_kl；
  ``collect.comp_plan_*`` 触发次数与「每千决策」速率；各阵容触发分布。
- 效果层：eval panel 的 rank/top4/win/strength/tier5@t15/survive12；长强子集。
- 若给了 ``--boards-a/--boards-b``（quality_monitor --dump-boards 1），
  追加 ``comp_match`` 的盘面一致性对比（调用同目录的 comp_match 纯函数）。

用法：
    python scripts/b14_ab_report.py \
      --ctl runs/az_stage300m_b14_ctl --trt runs/az_stage300m_b14_trt \
      --panel-ctl runs/eval_panel/az_stage300m_b14_ctl_panel.json \
      --panel-trt runs/eval_panel/az_stage300m_b14_trt_panel.json \
      --out runs/b14_ab_report.md
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import statistics as st
from typing import Any, Dict, List

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CP_SUM = ("comp_plan_calls", "comp_plan_commit", "comp_plan_loop", "comp_plan_syn",
           "comp_plan_ben", "comp_plan_amp", "comp_plan_cycle", "comp_plan_must",
           "comp_plan_protect", "comp_plan_release")


def read_history(run_dir: str) -> Dict[str, Any]:
    path = os.path.join(run_dir, "history.jsonl")
    lines = [ln for ln in open(path, encoding="utf-8") if ln.strip()]
    rows = [json.loads(ln) for ln in lines]
    decisions = sum(int((r.get("collect") or {}).get("decisions") or 0) for r in rows)
    games = sum(int((r.get("collect") or {}).get("games") or 0) for r in rows)
    illegal = sum(int((r.get("collect") or {}).get("illegal_actions") or 0) for r in rows)
    trunc = sum(int((r.get("collect") or {}).get("truncated_games") or 0) for r in rows)
    dps = [float((r.get("collect") or {}).get("decisions_per_s") or 0.0) for r in rows]
    ents, kls, vls, ceils = [], [], [], []
    cp: Dict[str, float] = {k: 0.0 for k in _CP_SUM}
    by_comp: Dict[str, float] = {}
    for r in rows:
        ppo = r.get("ppo") or {}
        ep = (ppo.get("epochs") or [{}])[0] or {}
        if ep.get("entropy") is not None:
            ents.append(float(ep["entropy"]))
        if ep.get("approx_kl") is not None:
            kls.append(float(ep["approx_kl"]))
        if ep.get("value_loss") is not None:
            vls.append(float(ep["value_loss"]))
        if ep.get("ceiling_aux_loss") is not None:
            ceils.append(float(ep["ceiling_aux_loss"]))
        c = r.get("collect") or {}
        for k in _CP_SUM:
            if c.get(k) is not None:
                cp[k] += float(c[k])
        for k, v in c.items():
            # 只收 ``comp_plan_c<id>``（注意别把 comp_plan_calls/commit/cycle 也切进来）
            if re.fullmatch(r"comp_plan_c\d+", str(k)):
                by_comp[str(k)[len("comp_plan_c"):]] = (
                    by_comp.get(str(k)[len("comp_plan_c"):], 0.0) + float(v or 0.0))
    per1k = {k: round(1000.0 * cp[k] / max(1, decisions), 3) for k in _CP_SUM}
    return {
        "run": os.path.basename(os.path.normpath(run_dir)),
        "iters": len(rows), "decisions": decisions, "games": games,
        "illegal": illegal, "truncated": trunc,
        "dps_mean": round(st.mean(dps), 1) if dps else 0.0,
        "entropy_mean": round(st.mean(ents), 4) if ents else None,
        "approx_kl_mean": round(st.mean(kls), 5) if kls else None,
        "value_loss_mean": round(st.mean(vls), 4) if vls else None,
        "ceiling_aux_loss_mean": round(st.mean(ceils), 4) if ceils else None,
        "comp_plan": {k: round(float(v), 1) for k, v in cp.items()},
        "comp_plan_per_1k": per1k,
        "comp_plan_by_comp": dict(sorted(by_comp.items(), key=lambda kv: -kv[1])[:10]),
    }


def read_panel(path: str) -> Dict[str, Any]:
    if not path or not os.path.isfile(path):
        return {}
    d = json.load(open(path, encoding="utf-8"))
    ls = d.get("longstrong") or {}
    return {
        "panel": os.path.basename(path),
        "games": d.get("games"),
        "mean_rank": d.get("mean_rank"), "top4": d.get("top4"), "win": d.get("win"),
        "death_strength_p50": d.get("death_strength_p50"),
        "tier_ge5_t15": d.get("tier_ge5_t15"),
        "survive_t12_ratio": d.get("survive_t12_ratio"),
        "tier_ge4_ratio": d.get("tier_ge4_ratio"),
        "longstrong_n": ls.get("n"), "longstrong_win": ls.get("win"),
    }


def _load_comp_match():
    path = os.path.join(ROOT, "scripts", "comp_match.py")
    spec = importlib.util.spec_from_file_location("_comp_match_for_report", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def boards_compare(paths: List[str], spec_path: str = "") -> Dict[str, Any]:
    """返回 [summary_a, summary_b, delta]。paths 为空/like 缺文件时返回 {}。"""
    if len(paths) < 2 or not all(p and os.path.isfile(p) for p in paths):
        return {}
    cm = _load_comp_match()
    idx = cm._spec_index(cm.load_spec(spec_path))
    sa = cm.summarize(idx, cm._load_boards(paths[0]))
    sb = cm.summarize(idx, cm._load_boards(paths[1]))
    keys = ("mean_best_score", "keep_ok_ratio", "benefit_ok_ratio",
            "amp_present_ratio", "mean_keep_hits", "mean_benefit")
    delta = {k: round(float(sb.get(k) or 0) - float(sa.get(k) or 0), 4) for k in keys}
    return {"a": sa, "b": sb, "delta_b_minus_a": delta}


def _row(name: str, a: Any, b: Any) -> str:
    return f"| {name} | {a} | {b} |"


def render(a: Dict[str, Any], b: Dict[str, Any], pa: Dict[str, Any],
           pb: Dict[str, Any], boards: Dict[str, Any]) -> str:
    lines = ["# B14 A/B report（10M×2）", ""]
    lines += ["## 1. 机制层（history.jsonl 聚合）", "",
              "| 指标 | control | treatment |", "|---|---:|---:|"]
    for k in ("iters", "decisions", "games", "illegal", "truncated", "dps_mean",
              "entropy_mean", "approx_kl_mean", "value_loss_mean",
              "ceiling_aux_loss_mean"):
        lines.append(_row(k, a.get(k), b.get(k)))
    lines += ["", "### comp_plan 触发", "",
              "| 指标 | control | treatment |", "|---|---:|---:|"]
    for k in _CP_SUM:
        lines.append(_row(k, (a.get("comp_plan") or {}).get(k),
                          (b.get("comp_plan") or {}).get(k)))
    lines += ["", "每千决策速率：", "",
              "| 指标 | control | treatment |", "|---|---:|---:|"]
    for k in _CP_SUM:
        lines.append(_row(k, (a.get("comp_plan_per_1k") or {}).get(k),
                          (b.get("comp_plan_per_1k") or {}).get(k)))
    lines += ["", "处理臂触发最多的阵容（comp id → 次数）：",
              "", f"`{json.dumps(b.get('comp_plan_by_comp') or {}, ensure_ascii=False)}`", ""]
    if pa or pb:
        lines += ["## 2. 效果层（eval panel）", "",
                  "| 指标 | control | treatment |", "|---|---:|---:|"]
        for k in ("games", "mean_rank", "top4", "win", "death_strength_p50",
                  "tier_ge5_t15", "survive_t12_ratio", "tier_ge4_ratio",
                  "longstrong_n", "longstrong_win"):
            lines.append(_row(k, pa.get(k), pb.get(k)))
        lines.append("")
    if boards:
        lines += ["## 3. 盘面 × 31 套一致性（comp_match）", "",
                  "| 指标 | control | treatment | Δ(B-A) |", "|---|---:|---:|---:|"]
        da, db, dd = boards.get("a") or {}, boards.get("b") or {}, boards.get("delta_b_minus_a") or {}
        for k in ("boards", "mean_best_score", "keep_ok_ratio", "benefit_ok_ratio",
                  "amp_present_ratio", "mean_keep_hits", "mean_benefit"):
            lines.append(f"| {k} | {da.get(k)} | {db.get(k)} | {dd.get(k, '')} |")
        lines += ["", f"- control 最像阵容：`{da.get('top_comps')}`",
                  f"- treatment 最像阵容：`{db.get('top_comps')}`", ""]
    lines += ["## 4. 判读口径", "",
              "- `|Δrank|<0.3` 记噪声；本报告只做描述性汇总，显著性要看预注册判据。",
              "- 机制门：treatment 的 `comp_plan_loop/syn/ben > 0`、`illegal=0`、entropy 不塌。",
              "- 盘面一致性分数见 `docs/B14_DESIGN.md` §4.2；分数高只说明「更像某套」，",
              "  是否更强仍以 rank/win/长强局为准。", ""]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="B14 A/B 汇总")
    ap.add_argument("--ctl", required=True)
    ap.add_argument("--trt", required=True)
    ap.add_argument("--panel-ctl", default="")
    ap.add_argument("--panel-trt", default="")
    ap.add_argument("--boards-a", default="")
    ap.add_argument("--boards-b", default="")
    ap.add_argument("--spec", default="")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    a = read_history(args.ctl)
    b = read_history(args.trt)
    pa = read_panel(args.panel_ctl)
    pb = read_panel(args.panel_trt)
    boards = boards_compare([args.boards_a, args.boards_b], args.spec)
    md = render(a, b, pa, pb, boards)
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
        open(args.out, "w", encoding="utf-8").write(md + "\n")
        print(f"[b14-ab] wrote {args.out}")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
