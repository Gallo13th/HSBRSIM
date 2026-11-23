#!/usr/bin/env python3
"""盘面 × 31 套攻略的**一致性指标**（B14 的“协同层”判据）。

B13 的放大器卡位只回答“有没有买放大器”；本脚本回答“盘面到底像不像某套
成型阵容”。数据来源：

- 盘面：``quality_monitor.py --dump-boards 1`` 输出的 ``boards[i].board``
  （元素是 **cid 字符串**，与 ``player_json().card`` 同口径；0 基）。
- 规格：``data/comp_bias.json``（code = cid+1，含每套 keep/econ/loops/beneficiary）。

对每个盘面，对 31 套逐个打分：

    score = keep 命中数
          + 0.5 × min(受益者场上数, min_count)
          + 0.25 × loop.buy 命中数
          + 0.5 × 真放大器命中数

取最高分作为“最像的阵容”。汇总：平均最高分、keep≥3 的盘面占比、
受益者达标的盘面占比、放大器在场占比、最像阵容分布。

用法：
    python scripts/comp_match.py runs/eval_panel/b14_ctl_boards.json
    python scripts/comp_match.py A.json --compare B.json     # 两臂对比
    python scripts/comp_match.py A.json --json runs/comp_match_ctl.json
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import statistics as st
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_SPEC = os.path.join(ROOT, "data", "comp_bias.json")

#: 打分常量（与文档一致；改这里要同步 docs/_history/B14_DESIGN.md）
W_BEN = 0.5
W_LOOP = 0.25
W_AMP = 0.5
MIN_KEEP_HITS = 3


def load_spec(path: str = "") -> dict:
    with open(path or DEFAULT_SPEC, encoding="utf-8") as f:
        return json.load(f)


def _spec_index(spec: dict) -> dict:
    """把 JSON 预处理成便于打分的索引（纯函数可测）。"""
    cards = {int(k): v for k, v in (spec.get("cards") or {}).items()}

    def codes_of(name: str) -> set:
        return {c for c, v in cards.items() if str(v.get("name") or "") == name}

    amp_mech = {str(k): str(v) for k, v in (spec.get("amp_mech") or {}).items()}
    amp_codes: set = set()
    amp_code_mech: dict = {}
    for name, mech in amp_mech.items():
        cs = codes_of(name)
        amp_codes |= cs
        for c in cs:
            amp_code_mech[c] = mech
    # 每套的 lookup
    comps = {}
    for cid, comp in (spec.get("comps") or {}).items():
        comps[str(cid)] = {
            "name": str(comp.get("name") or ""),
            "keep": set(int(x) for x in (comp.get("keep") or [])),
            "econ": set(int(x) for x in (comp.get("econ") or [])),
            "loops": [{"buy": set(int(x) for x in (lp.get("buy") or [])),
                       "phase": tuple(lp.get("phase") or (1, 99)),
                       "play_then_sell": bool(lp.get("play_then_sell"))}
                      for lp in (comp.get("loops") or [])],
            "beneficiary": dict(comp.get("beneficiary") or {}),
        }
    return {
        "cards": cards,
        "amp_codes": amp_codes,
        "amp_code_mech": amp_code_mech,
        "comps": comps,
    }


def _benefit_count(idx: dict, comp: dict, board: set) -> int:
    ben = comp.get("beneficiary") or {}
    kind = str(ben.get("kind") or "")
    val = str(ben.get("value") or "")
    cards = idx["cards"]
    if kind == "race":
        return sum(1 for c in board if val in (cards.get(c) or {}).get("races", []))
    if kind == "mechanic":
        return sum(1 for c in board if val in (cards.get(c) or {}).get("mech", []))
    if kind == "card":
        codes = {c for c, v in cards.items() if str(v.get("name") or "") == val}
        return sum(1 for c in board if c in codes)
    return 0


def score_board(idx: dict, board_cids, turn: int | None = None) -> dict:
    """单个盘面 → 最像的阵容与分项。board_cids 是 0 基 cid（int/str 都可）。"""
    board = {int(c) + 1 for c in board_cids if str(c).strip() not in ("", "None")}
    best = None
    for cid, comp in idx["comps"].items():
        keep_hits = sum(1 for c in board if c in comp["keep"])
        ben_cnt = _benefit_count(idx, comp, board)
        ben_min = int((comp["beneficiary"] or {}).get("min_count") or 0)
        loop_buy = set().union(*[lp["buy"] for lp in comp["loops"]]) if comp["loops"] else set()
        loop_hits = sum(1 for c in board if c in loop_buy)
        amp_hits = sum(1 for c in board if c in idx["amp_codes"])
        score = (keep_hits + W_BEN * min(ben_cnt, ben_min)
                 + W_LOOP * loop_hits + W_AMP * amp_hits)
        row = {
            "comp": cid, "name": comp["name"], "score": round(float(score), 3),
            "keep_hits": keep_hits, "benefit": ben_cnt, "benefit_min": ben_min,
            "loop_hits": loop_hits, "amp_hits": amp_hits,
            "benefit_ok": bool(ben_min and ben_cnt >= ben_min),
            "keep_ok": keep_hits >= MIN_KEEP_HITS,
        }
        if best is None or (row["score"], row["keep_hits"], row["benefit"]) > (
                best["score"], best["keep_hits"], best["benefit"]):
            best = row
    return best or {"comp": "", "name": "", "score": 0.0, "keep_hits": 0,
                    "benefit": 0, "benefit_min": 0, "loop_hits": 0, "amp_hits": 0,
                    "benefit_ok": False, "keep_ok": False}


def summarize(idx: dict, boards: list[dict], top2_only: bool = False) -> dict:
    rows = []
    for b in boards:
        if top2_only and not (0 < int(b.get("placement") or 0) <= 2):
            continue
        rows.append((b, score_board(idx, b.get("board") or [], b.get("turn"))))
    n = len(rows)
    if not n:
        return {"boards": 0}
    scores = [r[1]["score"] for r in rows]
    dist = collections.Counter(r[1]["name"] for r in rows)
    return {
        "boards": n,
        "mean_best_score": round(float(st.mean(scores)), 3),
        "median_best_score": round(float(st.median(scores)), 3),
        "keep_ok_ratio": round(sum(1 for r in rows if r[1]["keep_ok"]) / n, 4),
        "benefit_ok_ratio": round(sum(1 for r in rows if r[1]["benefit_ok"]) / n, 4),
        "amp_present_ratio": round(sum(1 for r in rows if r[1]["amp_hits"] > 0) / n, 4),
        "mean_keep_hits": round(float(st.mean([r[1]["keep_hits"] for r in rows])), 3),
        "mean_benefit": round(float(st.mean([r[1]["benefit"] for r in rows])), 3),
        "top_comps": dist.most_common(10),
    }


def _load_boards(path: str) -> list[dict]:
    d = json.load(open(path, encoding="utf-8"))
    if isinstance(d, dict) and isinstance(d.get("boards"), list):
        return d["boards"]
    if isinstance(d, dict) and isinstance(d.get("all"), list):   # lineups.json 兼容
        out = []
        for g in d["all"]:
            if not g.get("ok"):
                continue
            m = g.get("model") or {}
            out.append({"placement": m.get("placement"),
                        "board": [u["card"] for u in (m.get("board") or [])]})
        return out
    raise SystemExit(f"{path} 里没有 boards（先跑 quality_monitor --dump-boards 1）")


def _fmt(s: dict) -> str:
    if not s.get("boards"):
        return "（无盘面）"
    top = "、".join(f"{nm}×{n}" for nm, n in (s.get("top_comps") or [])[:5])
    return (
        f"boards={s['boards']} 平均最高分={s['mean_best_score']} "
        f"keep≥3={100 * s['keep_ok_ratio']:.1f}% 受益达标={100 * s['benefit_ok_ratio']:.1f}% "
        f"放大器在场={100 * s['amp_present_ratio']:.1f}% 平均keep命中={s['mean_keep_hits']} "
        f"平均受益={s['mean_benefit']}\n  最像阵容：{top}"
    )


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="盘面 × 31 套攻略一致性指标")
    ap.add_argument("panel", help="quality_monitor --dump-boards 1 的 JSON")
    ap.add_argument("--compare", default="", help="另一臂 JSON；给出两臂差")
    ap.add_argument("--top2", action="store_true", help="只看前二名盘面")
    ap.add_argument("--spec", default="")
    ap.add_argument("--json", default="")
    a = ap.parse_args(argv)
    idx = _spec_index(load_spec(a.spec))
    sa = summarize(idx, _load_boards(a.panel), a.top2)
    out = {"a": {"panel": a.panel, "summary": sa}}
    print(f"[A] {a.panel}\n  {_fmt(sa)}")
    if a.compare:
        sb = summarize(idx, _load_boards(a.compare), a.top2)
        out["b"] = {"panel": a.compare, "summary": sb}
        print(f"[B] {a.compare}\n  {_fmt(sb)}")
        if sa.get("boards") and sb.get("boards"):
            delta = {
                "mean_best_score": round(sb["mean_best_score"] - sa["mean_best_score"], 3),
                "keep_ok_ratio": round(sb["keep_ok_ratio"] - sa["keep_ok_ratio"], 4),
                "benefit_ok_ratio": round(sb["benefit_ok_ratio"] - sa["benefit_ok_ratio"], 4),
                "amp_present_ratio": round(sb["amp_present_ratio"] - sa["amp_present_ratio"], 4),
            }
            out["delta_b_minus_a"] = delta
            print(f"[B-A] {delta}")
    if a.json:
        os.makedirs(os.path.dirname(os.path.abspath(a.json)) or ".", exist_ok=True)
        json.dump(out, open(a.json, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        print(f"[json] {a.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
