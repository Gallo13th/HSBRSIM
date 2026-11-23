#!/usr/bin/env python3
"""B15 V3: all-comp final-lineup match reward (pure functions).

Reference: docs/_history/B15_COMP_MATCH_REWARD.md.

For a terminal board (unique minions) and every reference comp:

    cover_c = sum_{i in S∩R_c} w_i / sum_{i in R_c} w_i
    prec_c  = sum_{i in S∩R_c} w_i / sum_{i in S} w_i
    f1_c    = 2 cover prec / (cover + prec)
    req_c   = 0.5*beneficiary_c + 0.5*amplifier_c
    M_c     = 0.65*cover_c + 0.20*req_c + 0.15*f1_c

Common cards get an inverse-frequency weight:

    w_i = 1 / (1 + alpha * log1p(freq_i))

where ``freq_i`` is the number of reference comps whose final lineup contains
card ``i``.  This prevents a "universal goodstuff" board from scoring highly
against every comp.

The reward is terminal-only and symmetric around ``threshold``:

    S = 1 if turn >= 15 else (turn/15)^1.5
    r = clip(coef * S * (max_c M_c - threshold), -cap, +cap)

No torch / I/O in the core; it can be replayed offline from a board snapshot.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

SCHEMA = "hsbg.comp_match_reward.v1"


def _finite(x: Any) -> bool:
    try:
        return bool(math.isfinite(float(x)))
    except (TypeError, ValueError):
        return False


def _clip(x: float, lo: float, hi: float) -> float:
    return max(float(lo), min(float(hi), float(x)))


def _card_codes(spec: Mapping[str, Any], name: str) -> List[int]:
    out: List[int] = []
    for code, meta in (spec.get("cards") or {}).items():
        if str((meta or {}).get("name", "")) == str(name):
            try:
                out.append(int(code))
            except (TypeError, ValueError):
                pass
    return out


def _card_meta(spec: Mapping[str, Any], code: int) -> Mapping[str, Any]:
    return dict((spec.get("cards") or {}).get(str(int(code))) or {})


def _beneficiary_frac(comp: Mapping[str, Any], board: Sequence[int],
                      spec: Mapping[str, Any]) -> float:
    ben = dict(comp.get("beneficiary") or {})
    kind = str(ben.get("kind", "") or "")
    val = str(ben.get("value", "") or "")
    need = int(ben.get("min_count", 1) or 1)
    if need <= 0:
        return 1.0
    if kind == "card":
        codes = set(_card_codes(spec, val))
        n = sum(1 for c in board if int(c) in codes)
    elif kind == "race":
        n = sum(1 for c in board
                if val in (_card_meta(spec, int(c)).get("races") or []))
    elif kind == "mechanic":
        n = sum(1 for c in board
                if val in (_card_meta(spec, int(c)).get("mech") or []))
    else:
        return 1.0
    return _clip(float(n) / float(need), 0.0, 1.0)


def _amplifier_frac(comp: Mapping[str, Any], board: Sequence[int]) -> float:
    amps = [int(x) for x in (comp.get("amplifiers") or []) if int(x) > 0]
    if not amps:
        return 1.0
    b = set(int(c) for c in board)
    return _clip(float(sum(1 for x in amps if x in b)) / float(len(amps)), 0.0, 1.0)


def _ref_cards(comp: Mapping[str, Any]) -> List[int]:
    keep = [int(x) for x in (comp.get("keep") or []) if int(x) > 0]
    if keep:
        return keep
    for loop in (comp.get("loops") or []):
        k = [int(x) for x in (loop.get("keep") or []) if int(x) > 0]
        if k:
            return k
    out: List[int] = []
    for loop in (comp.get("loops") or []):
        out.extend(int(x) for x in (loop.get("buy") or []) if int(x) > 0)
    return out


def card_frequencies(spec: Mapping[str, Any]) -> Dict[int, int]:
    freq: Dict[int, int] = {}
    for comp in (spec.get("comps") or {}).values():
        for c in set(_ref_cards(comp)):
            freq[c] = int(freq.get(c, 0)) + 1
    return freq


def card_weights(spec: Mapping[str, Any], *, alpha: float = 0.7) -> Dict[int, float]:
    a = float(alpha)
    if not _finite(a) or a < 0.0:
        raise ValueError(f"alpha 必须是非负有限数，得到 {alpha!r}")
    freq = card_frequencies(spec)
    return {int(c): float(1.0 / (1.0 + a * math.log1p(float(f)))) for c, f in freq.items()}


def match_comp(board: Sequence[int], comp: Mapping[str, Any],
               spec: Mapping[str, Any], weights: Mapping[int, float]) -> Dict[str, Any]:
    s = set(int(c) for c in board if int(c) > 0)
    ref = set(_ref_cards(comp))
    if not ref:
        return {"comp": "", "score": 0.0, "cover": 0.0, "precision": 0.0,
                "f1": 0.0, "beneficiary": 0.0, "amplifier": 0.0, "hit": []}
    inter = s & ref
    w_ref = sum(float(weights.get(int(c), 1.0)) for c in ref)
    w_s = sum(float(weights.get(int(c), 1.0)) for c in s)
    w_inter = sum(float(weights.get(int(c), 1.0)) for c in inter)
    cover = w_inter / w_ref if w_ref > 0.0 else 0.0
    prec = w_inter / w_s if w_s > 0.0 else 0.0
    f1 = (2.0 * cover * prec / (cover + prec)) if (cover + prec) > 0.0 else 0.0
    ben = _beneficiary_frac(comp, board, spec)
    amp = _amplifier_frac(comp, board)
    req = 0.5 * ben + 0.5 * amp
    score = 0.65 * cover + 0.20 * req + 0.15 * f1
    return {"comp": str(comp.get("name", "")), "score": float(score),
            "cover": float(cover), "precision": float(prec), "f1": float(f1),
            "beneficiary": float(ben), "amplifier": float(amp),
            "hit": sorted(int(c) for c in inter)}


@dataclass
class CompMatchResult:
    score: float
    best_comp: str
    second_comp: str
    best: Dict[str, Any]
    second: Dict[str, Any]
    board: List[int]
    reason: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return {"score": float(self.score), "best_comp": self.best_comp,
                "second_comp": self.second_comp, "best": dict(self.best),
                "second": dict(self.second), "board": list(self.board),
                "reason": self.reason}


def match_board(board: Sequence[int], spec: Mapping[str, Any], *,
                alpha: float = 0.7) -> CompMatchResult:
    b = sorted(set(int(c) for c in board if int(c) > 0))
    if not b:
        return CompMatchResult(0.0, "", "", {}, {}, [], "empty_board")
    w = card_weights(spec, alpha=alpha)
    rows: List[Dict[str, Any]] = []
    for comp in (spec.get("comps") or {}).values():
        row = match_comp(b, comp, spec, w)
        if row["comp"]:
            rows.append(row)
    if not rows:
        return CompMatchResult(0.0, "", "", {}, {}, b, "no_comps")
    rows.sort(key=lambda r: (-float(r["score"]), str(r["comp"])))
    return CompMatchResult(float(rows[0]["score"]), str(rows[0]["comp"]),
                           str(rows[1]["comp"]) if len(rows) > 1 else "",
                           dict(rows[0]), dict(rows[1]) if len(rows) > 1 else {},
                           b)


def survival_factor(turn: Any, *, survival_turn: int = 15) -> float:
    try:
        t = float(turn)
    except (TypeError, ValueError):
        return 0.0
    if not _finite(t) or t < 0.0:
        return 0.0
    full = max(1.0, float(survival_turn))
    return _clip((t / full) ** 1.5, 0.0, 1.0)


def match_reward(res: CompMatchResult, *, coef: float, threshold: float = 0.35,
                 cap: float = 0.40, turn: Any = 15,
                 survival_turn: int = 15, truncated: bool = False) -> Tuple[float, Dict[str, Any]]:
    lam = float(coef)
    if not _finite(lam) or lam < 0.0:
        raise ValueError(f"comp_match_coef 必须非负有限，得到 {coef!r}")
    if not _finite(threshold) or not _finite(cap):
        raise ValueError("comp_match threshold/cap 必须有限")
    if float(cap) <= 0.0:
        raise ValueError(f"comp_match_cap 必须 > 0，得到 {cap!r}")
    if truncated:
        return 0.0, {"applied": False, "reason": "truncated", "score": res.score}
    s = survival_factor(turn, survival_turn=survival_turn)
    raw = lam * s * (float(res.score) - float(threshold))
    delta = _clip(raw, -float(cap), float(cap))
    return float(delta), {"applied": True, "score": float(res.score),
                          "best_comp": res.best_comp,
                          "second_comp": res.second_comp,
                          "survival": float(s), "raw": float(raw),
                          "delta": float(delta), "threshold": float(threshold),
                          "cap": float(cap)}


def load_spec(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        d = json.load(f)
    if not isinstance(d, dict) or not isinstance(d.get("comps"), dict):
        raise ValueError(f"comp spec 缺 comps: {path}")
    return d


def apply_to_records(recs: List[Dict[str, Any]], *, board: Sequence[int],
                     spec: Mapping[str, Any], coef: float,
                     threshold: float, cap: float, turn: Any,
                     survival_turn: int = 15, truncated: bool = False,
                     alpha: float = 0.7) -> Optional[Dict[str, Any]]:
    if not recs or float(coef) <= 0.0:
        return None
    res = match_board(board, spec, alpha=alpha)
    delta, meta = match_reward(res, coef=coef, threshold=threshold, cap=cap,
                               turn=turn, survival_turn=survival_turn,
                               truncated=truncated)
    if delta != 0.0:
        recs[-1]["reward"] = float(recs[-1].get("reward", 0.0)) + float(delta)
        meta["applied"] = True
    meta["match"] = res.as_dict()
    return meta
