#!/usr/bin/env python3
"""B14 训练监控报告（30 分钟例行）：训练曲线 + 测试曲线 + 最新前二阵容 + 资源。

只读 ``runs/<run>/`` 与 ``runs/point_reports/<run>/``，不启动/不改训练、不占 GPU。
给定时任务 / 人工巡检用：

    python scripts/b14_status_report.py --run runs/az_stage300m_b14
    python scripts/b14_status_report.py --run runs/az_stage300m_b14 \
        --out runs/az_stage300m_b14/reports/status.md
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import statistics as st
from datetime import datetime
from typing import Any, Dict, List, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AMP_NAMES = ("布莱恩·铜须", "达卡莱附魔师", "提图斯·瑞文戴尔")
TARGET_DECISIONS = 300_000_000


def _load_jsonl(path: str) -> List[Dict[str, Any]]:
    if not os.path.isfile(path):
        return []
    out = []
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception:  # noqa: BLE001
            continue
    return out


def _load_comp_match():
    p = os.path.join(ROOT, "scripts", "comp_match.py")
    spec = importlib.util.spec_from_file_location("_cm_for_status", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def _fmt_num(x: Any, nd: int = 3) -> str:
    try:
        return f"{float(x):.{nd}f}"
    except (TypeError, ValueError):
        return "—"


def _fmt_pct(x: Any, nd: int = 1) -> str:
    try:
        return f"{100.0 * float(x):.{nd}f}%"
    except (TypeError, ValueError):
        return "—"


def training_summary(run: str) -> Dict[str, Any]:
    hist = [r for r in _load_jsonl(os.path.join(run, "history.jsonl"))
            if isinstance(r.get("collect"), dict)]
    if not hist:
        return {}
    decisions = [int((r.get("collect") or {}).get("decisions") or 0) for r in hist]
    cum = sum(decisions)
    last = hist[-1]
    col = last.get("collect") or {}
    ppo = last.get("ppo") or {}
    ep = (ppo.get("epochs") or [{}])[0] or {}
    dps = [float((r.get("collect") or {}).get("decisions_per_s") or 0)
           for r in hist[-10:]]
    dps_mean = st.mean(dps) if dps else 0.0
    # comp_plan：最近 20 iter 的触发率（每千决策）
    cp = {k: 0.0 for k in ("comp_plan_calls", "comp_plan_loop", "comp_plan_syn",
                           "comp_plan_ben", "comp_plan_amp", "comp_plan_cycle",
                           "comp_plan_release")}
    by_comp: Dict[str, float] = {}
    n_recent = 0
    for r in hist[-20:]:
        c = r.get("collect") or {}
        n_recent += int(c.get("decisions") or 0)
        for k in cp:
            cp[k] += float(c.get(k) or 0.0)
        for k, v in c.items():
            if str(k).startswith("comp_plan_c") and str(k)[len("comp_plan_c"):].isdigit():
                cid = str(k)[len("comp_plan_c"):]
                by_comp[cid] = by_comp.get(cid, 0.0) + float(v or 0.0)
    per1k = {k: (1000.0 * v / n_recent if n_recent else 0.0) for k, v in cp.items()}
    alerts = _load_alerts(run)
    tail = _tail_iter_line(run)
    return {
        "iters": len(hist), "last_iter": last.get("iter"),
        "cum": cum, "progress": cum / TARGET_DECISIONS,
        "dps": dps_mean,
        "eta_min": ((TARGET_DECISIONS - cum) / dps_mean / 60.0) if dps_mean > 0 else None,
        "entropy": ep.get("entropy"), "approx_kl": ep.get("approx_kl"),
        "total": ep.get("total"), "policy_loss": ep.get("policy_loss"),
        "value_loss": ep.get("value_loss"),
        "ceiling_aux_loss": ep.get("ceiling_aux_loss"),
        "clip_frac": ep.get("clip_frac"),
        "illegal": int(col.get("illegal_actions") or 0),
        "truncated": int(col.get("truncated_games") or 0),
        "restarts": int(col.get("restarts") or 0),
        "comp_plan_per1k": per1k, "comp_plan_by_comp": by_comp,
        "alerts": alerts, "tail": tail,
    }


def _load_alerts(run: str) -> List[str]:
    p = os.path.join(run, "alerts.log")
    if not os.path.isfile(p):
        return []
    lines = [ln.rstrip("\n") for ln in open(p, encoding="utf-8") if ln.strip()]
    return lines[-5:]


def _tail_iter_line(run: str) -> str:
    p = os.path.join(run, "train.log")
    if not os.path.isfile(p):
        return ""
    last = ""
    for ln in open(p, encoding="utf-8", errors="ignore"):
        if "[iter " in ln:
            last = ln.strip()
    return last


def ceiling_rows(run: str) -> List[float]:
    """最新 snapshot 的 ceiling 4 维行范数；row1/2/3 非零才说明 route2 在学。"""
    import glob
    try:
        cands = glob.glob(os.path.join(run, "snapshots", "step_*", "model.pt"))
        if not cands:
            return []
        p = max(cands, key=os.path.getmtime)
        import torch
        sd = torch.load(p, map_location="cpu")
        sd = sd.get("state_dict", sd) if isinstance(sd, dict) else sd
        w = sd.get("ceiling_head.weight")
        if w is None:
            return []
        return [round(float(w[i].norm()), 4) for i in range(w.shape[0])]
    except Exception:  # noqa: BLE001 - 监控脚本不能因 torch/权重问题挂掉
        return []


def points_table(run: str, limit: int = 8) -> List[Dict[str, Any]]:
    pts = _load_jsonl(os.path.join(run, "points.jsonl"))
    rows = []
    for d in pts[-limit:]:
        rows.append({
            "point_m": (int(d.get("point_decisions") or 0) // 1_000_000),
            "decisions": d.get("point_decisions"),
            "rank": d.get("rank"), "top4": d.get("top4"), "win": d.get("win"),
            "strength": d.get("strength"),
            "tier5": d.get("tier_ge5_t15"), "survive12": d.get("survive12"),
            "bot_rank": d.get("bot_rank"), "bot_win": d.get("bot_win"),
            "status": d.get("status"),
        })
    return rows


def latest_lineups(run: str) -> Dict[str, Any]:
    base = os.path.join(ROOT, "runs", "point_reports", os.path.basename(run.rstrip("/")))
    if not os.path.isdir(base):
        return {}
    cands = []
    for tag in os.listdir(base):
        p = os.path.join(base, tag, "lineups.json")
        if os.path.isfile(p):
            cands.append((os.path.getmtime(p), tag, p))
    if not cands:
        return {}
    _m, tag, path = max(cands)
    try:
        d = json.load(open(path, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"tag": tag}
    rows = []
    for r in (d.get("rows") or []):
        m = r.get("model") or {}
        if not (0 < int(m.get("placement") or 0) <= 2):
            continue
        board = m.get("board") or []
        rows.append({
            "placement": int(m.get("placement") or 0),
            "turn": r.get("final_turn"), "tier": m.get("tier"),
            "hero": m.get("hero"), "strength": m.get("strength"),
            "board": board,
        })
    # comp_match：给每个前二盘面找最像的阵容
    best = []
    try:
        cm = _load_comp_match()
        idx = cm._spec_index(cm.load_spec())
        for r in rows:
            best.append(cm.score_board(idx, [c.get("card") for c in r["board"]]))
    except Exception:  # noqa: BLE001
        best = []
    return {"tag": tag, "path": path, "games": d.get("games"),
            "placement_counts": d.get("placement_counts") or {},
            "rows": rows, "best": best}


def comp_structure(run: str) -> Dict[str, Any]:
    """最新前二阵容的 comp_match 结构指标（keep 命中 / 受益达标 / 放大器在场）。"""
    lu = latest_lineups(run)
    path = lu.get("path") or ""
    if not path or not os.path.isfile(path):
        return {}
    try:
        cm = _load_comp_match()
        idx = cm._spec_index(cm.load_spec())
        d = json.load(open(path, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    amps = ("布莱恩·铜须", "达卡莱附魔师", "提图斯·瑞文戴尔")
    n = k3 = bok = amp = 0
    keeps = []
    comps = {}
    for g in d.get("all") or []:
        m = g.get("model") or {}
        b = m.get("board") or []
        if not g.get("ok") or not (0 < int(m.get("placement") or 0) <= 2) or not b:
            continue
        n += 1
        sc = cm.score_board(idx, [int(x.get("card") or 0) for x in b])
        k3 += int(sc.get("keep_hits", 0) >= 3)
        bok += int(bool(sc.get("benefit_ok")))
        amp += int(any(x.get("name") in amps for x in b))
        keeps.append(float(sc.get("keep_hits", 0)))
        comps[str(sc.get("name") or "")] = comps.get(str(sc.get("name") or ""), 0) + 1
    if not n:
        return {}
    return {
        "tag": lu.get("tag"), "n": n, "keep_ge3": k3, "benefit_ok": bok,
        "amp_present": amp, "mean_keep": round(st.mean(keeps), 2),
        "top_comps": sorted(comps.items(), key=lambda kv: -kv[1])[:6],
    }


def system_summary(run: str) -> Dict[str, Any]:
    sysj = _load_jsonl(os.path.join(run, "system.jsonl"))
    if not sysj:
        return {}
    d = sysj[-1]
    return {
        "ts": d.get("ts"), "load1": d.get("load1"),
        "cpu_pct": d.get("cpu_pct"), "rss_mb": d.get("rss_mb"),
        "train_pids": d.get("trainer_pids") or [],
        "train_etime": d.get("trainer_etime"),
        "gpus": d.get("gpus") or [],
        "gpu_util_max": d.get("gpu_util_max"),
        "train_gpus": d.get("train_gpus") or [],
        "disk_free_gb": d.get("disk_free_gb"),
    }


def _fmt_board(board: List[Dict[str, Any]]) -> str:
    cells = []
    for c in board:
        nm = str(c.get("name") or f"#{c.get('card')}")
        star = "★" if nm in AMP_NAMES else ""
        gold = "金" if c.get("golden") else ""
        cells.append(f"{star}{nm}{gold} {int(c.get('atk') or 0)}/{int(c.get('hp') or 0)}")
    return "、".join(cells) or "（空）"


def render(run: str) -> str:
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    tr = training_summary(run)
    pts = points_table(run)
    lu = latest_lineups(run)
    sy = system_summary(run)
    L: List[str] = [f"# B14 训练监控（{now}）", ""]
    if not tr:
        L.append("> 尚无 history.jsonl（训练可能仍在启动）。")
        return "\n".join(L)
    eta = ("?" if tr["eta_min"] is None
           else f"{tr['eta_min'] / 60.0:.1f} h")
    L += ["## 1. 训练曲线",
          f"- 进度：**{tr['cum'] / 1e6:.1f}M / 300M（{100 * tr['progress']:.1f}%）**"
          f"，trainer iter={tr.get('last_iter')}，最近 {tr['dps']:.0f} dec/s，ETA≈{eta}",
          f"- loss：total={_fmt_num(tr['total'], 4)} / policy={_fmt_num(tr['policy_loss'], 4)}"
          f" / value={_fmt_num(tr['value_loss'], 4)} / ceiling_aux={_fmt_num(tr['ceiling_aux_loss'], 4)}",
          f"- entropy={_fmt_num(tr['entropy'], 4)} / approx_kl={_fmt_num(tr['approx_kl'], 5)}"
          f" / clip_frac={_fmt_num(tr['clip_frac'], 4)}"
          f" / illegal={tr['illegal']} truncated={tr['truncated']} restarts={tr['restarts']}",
          ""]
    cp = tr["comp_plan_per1k"]
    prow = ceiling_rows(run)
    if prow:
        _note = ("row1/2 已开始学" if prow[1] or prow[2] else "row1/2 仍为 0（plumbing 未生效？）")
        L += [f"- ceiling 行范数（最新 snapshot）：{prow}（{_note}；row3 需要 t15 成长样本）"]
    L += ["### comp_plan 触发（最近 20 iter，每千决策）",
          f"- calls={cp['comp_plan_calls']:.1f} / loop={cp['comp_plan_loop']:.1f}"
          f" / ben={cp['comp_plan_ben']:.1f} / syn={cp['comp_plan_syn']:.1f}"
          f" / amp={cp['comp_plan_amp']:.1f} / cycle={cp['comp_plan_cycle']:.1f}"
          f" / release={cp['comp_plan_release']:.1f}",
          f"- 触发最多阵容：{json.dumps(dict(sorted(tr['comp_plan_by_comp'].items(), key=lambda kv: -kv[1])[:6]), ensure_ascii=False)}",
          ""]
    if tr["alerts"]:
        L += ["### alerts", *[f"- {x}" for x in tr["alerts"]], ""]
    if tr["tail"]:
        L += [f"- 训练日志尾部：`{tr['tail']}`", ""]
    L += ["## 2. 测试曲线（canonical 96 局 human + bot）", ""]
    if not pts:
        L += ["- 尚无 10M 计点（stage_monitor 每 10M 打点一次；首个点约在 10M decisions）。", ""]
    else:
        L += ["| 点 | human rank | top4 | win | strength | tier≥5@t15 | survive12 | bot rank | bot win |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for p in pts:
            L.append(f"| {p['point_m']}M | {_fmt_num(p['rank'])} | {_fmt_pct(p['top4'])} |"
                     f" {_fmt_pct(p['win'])} | {_fmt_num(p['strength'], 1)} |"
                     f" {_fmt_pct(p['tier5'])} | {_fmt_pct(p['survive12'])} |"
                     f" {_fmt_num(p['bot_rank'])} | {_fmt_pct(p['bot_win'])} |")
        if len(pts) >= 2 and pts[-2]["rank"] is not None and pts[-1]["rank"] is not None:
            d = float(pts[-1]["rank"]) - float(pts[-2]["rank"])
            L += ["", f"- 最近两点 rank Δ：**{d:+.3f}**（|Δ|<0.3 记噪声）"]
        L.append("")
    L += ["## 3. 最新测试对局前二阵容", ""]
    if not lu.get("rows"):
        L += [f"- 尚无前二阵容表（watcher 会在每个 10M 点跑 point_report；"
              f"当前最新点：{lu.get('tag') or '无'}）。", ""]
    else:
        L += [f"- 点：**{lu['tag']}**（{lu.get('games')} 局；名次分布 "
              f"{lu.get('placement_counts')}）"]
        for i, r in enumerate(lu["rows"][:3]):
            bst = lu["best"][i] if i < len(lu["best"]) else {}
            L += ["",
                  f"**#{r['placement']}**  turn={r['turn']} tier={r['tier']}"
                  f" hero={r['hero']} strength={r['strength']}"
                  f"   最像：{bst.get('name', '—')}（keep={bst.get('keep_hits')}"
                  f"/受益={bst.get('benefit')}）",
                  f"- {_fmt_board(r['board'])}"]
        L.append("")
    cs = comp_structure(run)
    if cs:
        L += ["## 3.5 前二阵容结构（comp_match；沙盒理想 = 31/31 keep≥3、受益达标）", "",
              f"- {cs['tag']} 前二盘面 n={cs['n']}：keep≥3 **{cs['keep_ge3']}** / "
              f"受益者达标 **{cs['benefit_ok']}** / 真放大器在场 **{cs['amp_present']}** / "
              f"平均 keep 命中 **{cs['mean_keep']}**",
              f"- 最像阵容：{cs['top_comps']}", ""]
    L += ["## 4. 资源", ""]
    if sy:
        tramp = ", ".join(str(x) for x in (sy.get("train_gpus") or []))
        L += [f"- trainer pids={sy.get('train_pids')} etime={sy.get('train_etime')}"
              f" load1={sy.get('load1')} cpu={sy.get('cpu_pct')}% rss={sy.get('rss_mb')}MB",
              f"- 训练卡 [{tramp}]；全局 util_max={sy.get('gpu_util_max')}%；"
              f"disk_free={sy.get('disk_free_gb')}GB"]
        for g in sy.get("gpus") or []:
            if int(g.get("index", -1)) in {int(x) for x in (sy.get("train_gpus") or []) if str(x).isdigit()} or \
                    int(g.get("index", -1)) == 7:
                L.append(f"  - GPU{g['index']}: used={g.get('used')}MiB util={g.get('util')}%")
    else:
        L.append("- 尚无 system.jsonl（stage_monitor 每 60s 采样）。")
    L += ["", "## 5. 产物", "",
          f"- 曲线：`{run}/curves.png`；dashboard：`{run}/dashboard.md`；"
          f"points：`{run}/points.jsonl`",
          f"- 前二阵容：`runs/point_reports/{os.path.basename(run.rstrip('/'))}/"
          f"{lu.get('tag') or '<点>'}/lineups.json`", ""]
    return "\n".join(L)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="B14 训练监控报告")
    ap.add_argument("--run", default="runs/az_stage300m_b14")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    md = render(args.run)
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
        open(args.out, "w", encoding="utf-8").write(md + "\n")
        print(f"[b14-status] wrote {args.out}")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
