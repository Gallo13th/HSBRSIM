#!/usr/bin/env python3
"""B15 Phase A：单套阵容复盘（只读）。

把已有 eval/线ups JSON 中的 learner 盘面，按 current comp spec 逐局评成
true / near / generic，并聚合 per-comp 信号；再按设计文档选择下一套目标。

本脚本**不训练、不写 runs/**；输出到 --out 指定目录（默认 artifacts/b15_curriculum）。
当前 Phase A 只使用终局盘面/强度/死亡回合；t5/8/12/15 快照和动作 ledger 在 Phase B 增加。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter, defaultdict
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from hsbg.az.train.comp_plan_bias import CompPlanSpec  # noqa: E402

# 设计文档的逐局权重
W_K, W_B, W_A, W_L, W_P, W_S, W_V, W_T = (0.30, 0.20, 0.15, 0.10,
                                          0.15, 0.05, 0.03, 0.02)


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, float(x)))


def board_codes(board: Sequence[Any]) -> List[int]:
    """盘面 → comp spec 的 code（cid+1）。

    兼容三种输入：
      - quality_monitor boards: ["1641", ...]（card 字段，需 +1）
      - state/player_json 风格: [{"card": 896, ...}]（同样 +1）
      - 已是 spec code 的 int：按 +1 约定处理，调用方需保证一致。
    """
    out: List[int] = []
    for x in board or []:
        if isinstance(x, dict):
            c = x.get("card", x.get("cid"))
            if c is None:
                continue
            c = int(c)
        elif isinstance(x, str):
            s = x.strip()
            if not s.isdigit():
                continue
            c = int(s)
        elif isinstance(x, (int, float)):
            c = int(x)
        else:
            continue
        if c > 0:
            out.append(c + 1)
    return out


def _benefit_count(spec: CompPlanSpec, comp: Dict[str, Any], board: set) -> int:
    ben = comp.get("beneficiary") or {}
    kind = str(ben.get("kind") or "")
    val = str(ben.get("value") or "")
    if kind == "race":
        return sum(1 for c in board if val in spec.races_of(c))
    if kind == "mechanic":
        return sum(1 for c in board if val in spec.mech_of(c))
    if kind == "card":
        codes = set(spec.name_codes.get(val, []))
        return sum(1 for c in board if c in codes)
    return 0


def score_board(spec: CompPlanSpec, board: Sequence[Any], *,
                strength: float = 0.0, death_turn: Optional[float] = None,
                tier: Optional[float] = None) -> Dict[str, Any]:
    """对单个盘面给出每套 comp 的 K/B/A/L/P/S/V/T 与 true/near/generic。

    返回 ``{"best": row, "rows": [...], "board_codes": [...]}``。
    """
    codes = board_codes(board)
    bset = set(codes)
    if not bset:
        return {"best": None, "rows": [], "board_codes": codes}
    alive12 = bool(death_turn is None or float(death_turn) >= 12.0)
    tier15 = float(tier or 0.0)
    rows: List[Dict[str, Any]] = []
    for cid, comp in spec.comps.items():
        keep_set = set(comp["keep"]) - set(comp["econ"])
        keep_hits = sum(1 for c in bset if c in keep_set)
        benefit_n = _benefit_count(spec, comp, bset)
        ben_min = int((comp.get("beneficiary") or {}).get("min_count") or 0)
        benefit_ok = bool(ben_min and benefit_n >= ben_min)
        amp = any(c in spec.amp_codes for c in bset)
        # loop 兑现：当前盘面命中任一 loop.buy 的次数
        loop_hits = 0
        for lp in comp.get("loops") or []:
            loop_hits += sum(1 for c in bset if c in lp.get("buy", set()))
        payoff = bool(keep_hits >= 3 and benefit_ok and (amp or loop_hits >= 1))
        K = _clamp(keep_hits / 3.0)
        B = _clamp(benefit_n / max(1, ben_min))
        A = 1.0 if amp else 0.0
        L = _clamp(loop_hits / 2.0)
        P = 1.0 if payoff else 0.0
        S = _clamp(__import__("math").log1p(max(0.0, float(strength))) /
                   __import__("math").log1p(1000.0))
        V = 1.0 if alive12 else 0.0
        T = _clamp(tier15 / 5.0)
        score = (W_K * K + W_B * B + W_A * A + W_L * L + W_P * P
                 + W_S * S + W_V * V + W_T * T)
        true = bool(payoff and keep_hits >= 3 and benefit_ok and alive12)
        if true:
            score = min(1.0, score + 0.10)
            kind = "true"
        elif keep_hits >= 3 or (keep_hits >= 2 and (benefit_ok or amp)) or (
                keep_hits >= 2 and strength >= 1000.0):
            kind = "near"
        else:
            kind = "generic"
            score *= 0.5
        rows.append({
            "comp": str(cid), "name": comp.get("name", ""),
            "keep_hits": int(keep_hits), "benefit_n": int(benefit_n),
            "benefit_min": int(ben_min), "benefit_ok": bool(benefit_ok),
            "amp": bool(amp), "loop_hits": int(loop_hits),
            "payoff": bool(payoff), "alive12": bool(alive12),
            "strength": float(strength), "tier": float(tier15),
            "K": round(K, 4), "B": round(B, 4), "A": A, "L": round(L, 4),
            "P": P, "S": round(S, 4), "V": V, "T": round(T, 4),
            "score": round(float(score), 4), "kind": kind,
        })
    # best 按 true > score > keep > benefit；保证 true 不会被 generic 高分抢走。
    rows.sort(key=lambda r: (r["kind"] == "true", r["score"], r["keep_hits"],
                             r["benefit_n"]), reverse=True)
    return {"best": rows[0], "rows": rows, "board_codes": codes}


def _extract_games(obj: Any) -> List[Dict[str, Any]]:
    """兼容 quality_monitor 输出 / 线ups all / games_meta / 裸 games 列表。"""
    if isinstance(obj, list):
        return [x for x in obj if isinstance(x, dict)]
    if not isinstance(obj, dict):
        return []
    for key in ("games_meta", "boards", "all", "games"):
        v = obj.get(key)
        if isinstance(v, list):
            return [x for x in v if isinstance(x, dict)]
    return []


def review_game(spec: CompPlanSpec, g: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Phase B：优先使用 comp_review（终局+t5/8/12/15），否则退回终局盘面。

    真成型额外要求中局持续：t8/t12/t15 至少两个相邻快照 keep>=2；否则降为 near。
    """
    cr = g.get("comp_review") if isinstance(g.get("comp_review"), dict) else None
    final = (cr or {}).get("final") or {}
    board = final.get("board") or _board_of(g)
    if not board:
        return None
    strength = float(final.get("strength") or _strength_of(g))
    tier = final.get("tier") or g.get("tier")
    death_turn = g.get("death_turn", g.get("turn"))
    base = score_board(spec, board, strength=strength, death_turn=death_turn, tier=tier)
    best = base.get("best")
    if best is None:
        return None
    if not cr:
        return base
    snaps = {int(k): v for k, v in (cr.get("snapshots") or {}).items()
             if isinstance(v, dict)}
    cid = str(best["comp"])
    series: Dict[int, int] = {}
    for t in (8, 12, 15):
        s = snaps.get(t)
        if not s:
            continue
        sr = score_board(spec, s.get("board") or [], strength=strength,
                         death_turn=death_turn, tier=s.get("tier") or tier)
        row = next((x for x in sr.get("rows", []) if x["comp"] == cid), None)
        if row:
            series[t] = int(row["keep_hits"])
    sustained = False
    for a, b in ((8, 12), (12, 15)):
        if series.get(a, 0) >= 2 and series.get(b, 0) >= 2:
            sustained = True
            break
    if best["kind"] == "true" and not sustained:
        best["kind"] = "near"
        best["score"] = round(min(float(best["score"]), 0.79), 4)
    best["sustained"] = bool(sustained)
    best["snapshot_keep"] = series
    # 目标 keep 在快照商店中的出现率（Phase B 可证伪“买不到”）。
    comp = spec.comps.get(cid) or {}
    keep_set = set(comp.get("keep", set())) - set(comp.get("econ", set()))
    seen = total = 0
    shops = cr.get("shops") or []
    if shops:
        for s in shops:
            shop = board_codes(s.get("shop") or [])
            if shop:
                total += len(shop)
                seen += sum(1 for c in shop if c in keep_set)
    else:
        for s in snaps.values():
            shop = board_codes(s.get("shop") or [])
            if shop:
                total += len(shop)
                seen += sum(1 for c in shop if c in keep_set)
    best["shop_seen"] = int(seen)
    best["shop_slots"] = int(total)
    best["shop_seen_rate"] = round(seen / total, 4) if total else 0.0
    return {**base, "best": best}



def _board_of(g: Dict[str, Any]) -> List[Any]:
    b = g.get("board")
    if b is None:
        m = g.get("model") or {}
        b = m.get("board")
    return b or []


def _strength_of(g: Dict[str, Any]) -> float:
    if "strength" in g:
        return float(g.get("strength") or 0.0)
    m = g.get("model") or {}
    if "strength" in m:
        return float(m.get("strength") or 0.0)
    return 0.0


def aggregate(reviews: List[Dict[str, Any]], spec: CompPlanSpec) -> Dict[str, Any]:
    by: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in reviews:
        best = r.get("best")
        if best:
            by[str(best["comp"])].append(best)
    out: Dict[str, Any] = {}
    for cid, comp in spec.comps.items():
        rows = by.get(str(cid), [])
        n = len(rows)
        out[str(cid)] = {
            "comp": str(cid), "name": comp.get("name", ""), "n": n,
            "true_rate": (sum(1 for r in rows if r["kind"] == "true") / n) if n else 0.0,
            "near_rate": (sum(1 for r in rows if r["kind"] == "near") / n) if n else 0.0,
            "generic_rate": (sum(1 for r in rows if r["kind"] == "generic") / n) if n else 0.0,
            "payoff_rate": (sum(1 for r in rows if r["payoff"]) / n) if n else 0.0,
            "mean_score": (sum(r["score"] for r in rows) / n) if n else 0.0,
            "max_keep": max((r["keep_hits"] for r in rows), default=0),
            "sustained_rate": (sum(1 for r in rows if r.get("sustained")) / n) if n else 0.0,
            "shop_seen_mean": (sum(float(r.get("shop_seen", 0)) for r in rows) / n) if n else 0.0,
            "benefit_gap": max(0.0, 1.0 - (sum(
                1.0 if r["benefit_ok"] else 0.0 for r in rows) / n)) if n else 1.0,
        }
    return out


def select_target(agg: Dict[str, Any], *, mastered: Iterable[str] = (),
                  last_trained: Optional[Dict[str, int]] = None) -> Optional[Dict[str, Any]]:
    """按设计文档选择唯一目标：未掌握中最大化 near/score/coverage_gap。"""
    mastered = {str(x) for x in mastered}
    last_trained = last_trained or {}
    cands = []
    for cid, a in agg.items():
        if cid in mastered:
            continue
        # coverage_gap：keep 与 benefit 的缺口
        gap = (1.0 - min(1.0, a.get("max_keep", 0) / 3.0)
               + float(a.get("benefit_gap", 1.0))) / 2.0
        # Phase B：小样本收缩，避免 n=1 的 near 被选成 target。
        n = float(a.get("n", 0))
        rel = n / (n + 20.0) if n > 0 else 0.0
        utility = (0.55 * float(a.get("near_rate", 0.0)) * rel
                   + 0.25 * float(a.get("mean_score", 0.0)) * rel
                   + 0.20 * gap)
        cands.append({**a, "coverage_gap": round(gap, 4),
                      "reliability": round(rel, 4),
                      "utility": round(utility, 4)})
    if not cands:
        return None
    # utility desc；平分时最久未训练（last_trained 小优先），再按 comp id。
    cands.sort(key=lambda a: (-a["utility"], last_trained.get(a["comp"], 0), a["comp"]))
    return cands[0]


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="B15 Phase A 单套阵容复盘（只读）")
    ap.add_argument("--spec", default="data/comp_bias_current.json")
    ap.add_argument("--input", nargs="+", required=True,
                    help="quality/lineups JSON 文件（可多个）")
    ap.add_argument("--out", default="artifacts/b15_curriculum/phase_a_review.json")
    ap.add_argument("--md", default="", help="可选 Markdown 输出路径")
    ap.add_argument("--mastered", default="", help="逗号分隔已掌握 comp id")
    ap.add_argument("--last-trained", default="", help="JSON {comp: step}，用于平分")
    ap.add_argument("--replay-out", default="",
                    help="可选：按 comp 写 replay 索引 JSON（Phase B）")
    args = ap.parse_args(argv)
    spec = CompPlanSpec(args.spec)
    reviews: List[Dict[str, Any]] = []
    for path in args.input:
        try:
            if str(path).endswith(".jsonl"):
                obj = [json.loads(line) for line in open(path, encoding="utf-8")
                       if line.strip()]
            else:
                obj = json.load(open(path, encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            print(f"[phase-a] skip {path}: {exc}", file=sys.stderr)
            continue
        games = _extract_games(obj)
        for g in games:
            if isinstance(g.get("comp_review"), dict):
                r = review_game(spec, g)
                if r:
                    r["source"] = path
                    reviews.append(r)
                continue
            board = _board_of(g)
            if not board:
                continue
            r = score_board(
                spec, board, strength=_strength_of(g),
                death_turn=g.get("death_turn", g.get("turn")),
                tier=g.get("tier"))
            r["source"] = path
            reviews.append(r)
    agg = aggregate(reviews, spec)
    mastered = [x.strip() for x in str(args.mastered).split(",") if x.strip()]
    last = {}
    if args.last_trained:
        try:
            last = {str(k): int(v) for k, v in json.loads(args.last_trained).items()}
        except Exception:  # noqa: BLE001
            last = {}
    target = select_target(agg, mastered=mastered, last_trained=last)
    out = {"spec": args.spec, "inputs": list(args.input),
           "games": len(reviews), "aggregate": agg, "target": target,
           "mastered": mastered}
    os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
    json.dump(out, open(args.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    if args.replay_out:
        replay: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for r in reviews:
            best = r.get("best")
            if not best:
                continue
            replay[str(best["comp"])].append({
                "source": r.get("source", ""),
                "kind": best.get("kind"),
                "score": best.get("score"),
                "keep_hits": best.get("keep_hits"),
                "benefit_ok": best.get("benefit_ok"),
                "strength": best.get("strength"),
                "sustained": best.get("sustained", False),
            })
        os.makedirs(os.path.dirname(os.path.abspath(args.replay_out)) or ".", exist_ok=True)
        json.dump({k: v for k, v in replay.items()},
                  open(args.replay_out, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
    if args.md:
        lines = ["# B15 Phase A 单套复盘", "",
                 f"- inputs: {', '.join(args.input)}", f"- games: {len(reviews)}", ""]
        if target:
            lines += [f"## 下一目标：`{target['comp']} {target['name']}`", "",
                      f"- utility={target['utility']} near={target['near_rate']} "
                      f"mean_score={target['mean_score']} coverage_gap={target['coverage_gap']}",
                      ""]
        lines += ["| comp | n | true | near | generic | payoff | mean_score | max_keep |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|"]
        for cid in sorted(agg):
            a = agg[cid]
            lines.append(f"| {cid} {a['name']} | {a['n']} | {a['true_rate']:.2f} | "
                         f"{a['near_rate']:.2f} | {a['generic_rate']:.2f} | "
                         f"{a['payoff_rate']:.2f} | {a['mean_score']:.2f} | {a['max_keep']} |")
        os.makedirs(os.path.dirname(os.path.abspath(args.md)) or ".", exist_ok=True)
        open(args.md, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    print(f"[phase-a] games={len(reviews)} target={target['comp'] if target else None} "
          f"-> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
