#!/usr/bin/env python3
"""B15 V2 A 项（soft 升本 bias）free 验收报告：A3–A6 配对比较。

输入是两块 **clean、W-off、bot-only、t15** 面板（``quality_monitor.py`` 的 JSON，
由 ``scripts/b15_comp_eval_human.py --free ... --upgrade-bias-w ...`` 产出）：

- base：``--upgrade-bias-w 0``（W-off 基线）
- arm：``--upgrade-bias-w 0.5``（soft 升本 bias 开启）

本脚本只做统计与判定，不跑引擎、不改训练。A1（w=0 逐位等价）与 A2（bias 不改 mask）
由纯函数单测覆盖（``tests/test_upgrade_bias_accept.py``）；A3–A6 需要真实面板。

用法::

    python scripts/b15_upgrade_accept.py \
      --base runs/b15_accept/free_base.json \
      --arm runs/b15_accept/free_upbias.json \
      --out runs/b15_accept/upgrade_accept.md
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import sys
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

__all__ = [
    "A3_UPGRADE_GAIN",
    "A3_ZERO_UPGRADE_DROP",
    "A4_TIER3_T12_GAIN",
    "A5_HEALTH_DROP",
    "A5_SURVIVE_DROP",
    "A6_RANK_DIFF",
    "A6_TOP4_DROP",
    "accept_report",
    "bootstrap_mean_ci",
    "paired_delta_ci",
    "wilson_interval",
]

#: design §8.2 阈值
A3_UPGRADE_GAIN = 0.30
A3_ZERO_UPGRADE_DROP = 0.10
A4_TIER3_T12_GAIN = 0.10
A5_HEALTH_DROP = 2.0
A5_SURVIVE_DROP = 0.03
A6_RANK_DIFF = 0.30
A6_TOP4_DROP = 0.05

Z95 = 1.959963984540054


def wilson_interval(successes: float, n: float,
                    z: float = Z95) -> Optional[List[float]]:
    n = float(n)
    k = float(successes)
    if not (math.isfinite(n) and math.isfinite(k)) or n <= 0.0:
        return None
    p = max(0.0, min(1.0, k / n))
    denom = 1.0 + z * z / n
    centre = p + z * z / (2.0 * n)
    margin = z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * n)) / n)
    return [max(0.0, (centre - margin) / denom),
            min(1.0, (centre + margin) / denom)]


def _mean(vals: Sequence[float]) -> Optional[float]:
    xs = [float(v) for v in vals if v is not None and math.isfinite(float(v))]
    return (sum(xs) / len(xs)) if xs else None


def bootstrap_mean_ci(vals: Sequence[float], *, n_boot: int = 2000,
                      seed: int = 0, alpha: float = 0.05
                      ) -> Optional[List[float]]:
    """非配对 bootstrap 均值 95% CI（用于无法配对时的稳健区间）。"""
    xs = [float(v) for v in vals if v is not None and math.isfinite(float(v))]
    if not xs:
        return None
    rng = random.Random(int(seed))
    n = len(xs)
    means: List[float] = []
    for _ in range(int(n_boot)):
        s = 0.0
        for _ in range(n):
            s += xs[rng.randrange(n)]
        means.append(s / n)
    means.sort()
    lo = max(0, int(math.floor(alpha / 2.0 * len(means))))
    hi = min(len(means) - 1, int(math.ceil((1.0 - alpha / 2.0) * len(means))) - 1)
    return [float(means[lo]), float(means[hi])]


def paired_delta_ci(base: Sequence[float], arm: Sequence[float], *,
                    n_boot: int = 2000, seed: int = 0,
                    alpha: float = 0.05) -> Optional[Dict[str, float]]:
    """配对差 ``arm-base`` 的均值与 bootstrap 95% CI（同 seed 面板）。"""
    if not base or not arm or len(base) != len(arm):
        return None
    diffs = []
    for b, a in zip(base, arm):
        try:
            bf, af = float(b), float(a)
        except (TypeError, ValueError):
            return None
        if not (math.isfinite(bf) and math.isfinite(af)):
            return None
        diffs.append(af - bf)
    n = len(diffs)
    if n == 0:
        return None
    rng = random.Random(int(seed))
    boot: List[float] = []
    for _ in range(int(n_boot)):
        s = 0.0
        for _ in range(n):
            s += diffs[rng.randrange(n)]
        boot.append(s / n)
    boot.sort()
    lo = max(0, int(math.floor(alpha / 2.0 * len(boot))))
    hi = min(len(boot) - 1, int(math.ceil((1.0 - alpha / 2.0) * len(boot))) - 1)
    return {"mean": float(sum(diffs) / n), "ci95": [float(boot[lo]),
                                                    float(boot[hi])],
            "n": int(n)}


def _rate_from_counts(p: Mapping[str, Any], key: str,
                      count_key: str) -> Optional[float]:
    v = p.get(key)
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def _scalar(p: Mapping[str, Any], *keys: str) -> Optional[float]:
    for k in keys:
        v = p.get(k)
        if v is None:
            continue
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(f):
            return f
    return None


def _sha(path: str) -> str:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return ""


def accept_report(base: Mapping[str, Any], arm: Mapping[str, Any], *,
                  games_min: int = 320) -> Dict[str, Any]:
    """A3–A6 判定；缺字段 -> ``insufficient``（不是 pass）。"""
    base_games = _scalar(base, "games")
    arm_games = _scalar(arm, "games")
    checks: Dict[str, Dict[str, Any]] = {}

    def add(name: str, value: Optional[float], ok: Optional[bool],
            detail: Optional[Mapping[str, Any]] = None) -> None:
        checks[name] = {"value": value,
                        "status": ("insufficient" if ok is None
                                   else ("pass" if ok else "fail")),
                        "detail": dict(detail or {})}

    # ── A3：free 升级率 ─────────────────────────────────────────────
    b_up = _scalar(base, "upgrades_per_game_mean")
    a_up = _scalar(arm, "upgrades_per_game_mean")
    up_ci = None
    bp = list(base.get("upgrades_per_game") or [])
    ap = list(arm.get("upgrades_per_game") or [])
    if bp and ap:
        up_ci = paired_delta_ci(bp, ap)
    add("A3_upgrade_gain", (None if (b_up is None or a_up is None)
                            else a_up - b_up),
        (None if (b_up is None or a_up is None)
         else (a_up - b_up) >= A3_UPGRADE_GAIN),
        {"baseline": b_up, "arm": a_up, "threshold": A3_UPGRADE_GAIN,
         "paired_ci95": (up_ci or {}).get("ci95")})
    b_zero = _scalar(base, "games_zero_upgrade_ratio")
    a_zero = _scalar(arm, "games_zero_upgrade_ratio")
    add("A3_zero_upgrade_drop", (None if (b_zero is None or a_zero is None)
                                 else b_zero - a_zero),
        (None if (b_zero is None or a_zero is None)
         else (b_zero - a_zero) >= A3_ZERO_UPGRADE_DROP),
        {"baseline": b_zero, "arm": a_zero,
         "threshold": A3_ZERO_UPGRADE_DROP})

    # ── A4：tier 曲线 ──────────────────────────────────────────────
    b_t3 = _scalar(base, "tier_ge3_t12_ratio", "tier_ge5_t12", "tier_p50_t12")
    a_t3 = _scalar(arm, "tier_ge3_t12_ratio", "tier_ge5_t12", "tier_p50_t12")
    add("A4_tier3_t12_gain", (None if (b_t3 is None or a_t3 is None)
                              else a_t3 - b_t3),
        (None if (b_t3 is None or a_t3 is None)
         else (a_t3 - b_t3) >= A4_TIER3_T12_GAIN),
        {"baseline": b_t3, "arm": a_t3, "threshold": A4_TIER3_T12_GAIN})
    b_t4 = _scalar(base, "tier_ge4_t15_ratio", "tier_ge4_ratio",
                   "tier_ge5_t15", "tier_p50_t15")
    a_t4 = _scalar(arm, "tier_ge4_t15_ratio", "tier_ge4_ratio",
                   "tier_ge5_t15", "tier_p50_t15")
    add("A4_tier4_t15_gain", (None if (b_t4 is None or a_t4 is None)
                              else a_t4 - b_t4),
        (None if (b_t4 is None or a_t4 is None) else (a_t4 - b_t4) >= 0.0),
        {"baseline": b_t4, "arm": a_t4, "note": "有可测提升即通过（>=0 记非劣）"})

    # ── A5：健康代价 ──────────────────────────────────────────────
    b_h = _scalar(base, "health_p50_t12")
    a_h = _scalar(arm, "health_p50_t12")
    add("A5_health_t12_drop", (None if (b_h is None or a_h is None)
                               else b_h - a_h),
        (None if (b_h is None or a_h is None)
         else (b_h - a_h) <= A5_HEALTH_DROP),
        {"baseline": b_h, "arm": a_h, "max_drop": A5_HEALTH_DROP})
    b_s = _scalar(base, "survive_t15_ratio", "survive_t12_ratio")
    a_s = _scalar(arm, "survive_t15_ratio", "survive_t12_ratio")
    add("A5_survive_drop", (None if (b_s is None or a_s is None)
                            else b_s - a_s),
        (None if (b_s is None or a_s is None)
         else (b_s - a_s) <= A5_SURVIVE_DROP),
        {"baseline": b_s, "arm": a_s, "max_drop": A5_SURVIVE_DROP,
         "metric": ("survive_t15_ratio" if base.get("survive_t15_ratio")
                    is not None else "survive_t12_ratio")})

    # ── A6：胜负代价 ──────────────────────────────────────────────
    b_r = _scalar(base, "mean_rank")
    a_r = _scalar(arm, "mean_rank")
    add("A6_mean_rank_diff", (None if (b_r is None or a_r is None)
                              else a_r - b_r),
        (None if (b_r is None or a_r is None)
         else (a_r - b_r) <= A6_RANK_DIFF),
        {"baseline": b_r, "arm": a_r, "max_diff": A6_RANK_DIFF})
    b_t4p = _scalar(base, "top4")
    a_t4p = _scalar(arm, "top4")
    add("A6_top4_drop", (None if (b_t4p is None or a_t4p is None)
                         else b_t4p - a_t4p),
        (None if (b_t4p is None or a_t4p is None)
         else (b_t4p - a_t4p) <= A6_TOP4_DROP),
        {"baseline": b_t4p, "arm": a_t4p, "max_drop": A6_TOP4_DROP})

    # 面板必须 clean/free/bot-only/t15 且 N>=games_min（证据不足 -> insufficient）
    panel_checks: Dict[str, Any] = {}
    for tag, p, n in (("base", base, base_games), ("arm", arm, arm_games)):
        panel_checks[f"{tag}:games>={games_min}"] = (
            None if n is None else bool(n >= float(games_min)))
        panel_checks[f"{tag}:bot_only"] = p.get("bot_only")
        panel_checks[f"{tag}:free"] = p.get("panel_free")
        panel_checks[f"{tag}:clean"] = p.get("clean")
        # ban_hits 必须是真实 0（缺字段 -> insufficient；非 0 -> fail）
        _hits = p.get("ban_hits")
        panel_checks[f"{tag}:ban_hits==0"] = (
            None if _hits is None else bool(int(_hits) == 0))
    add("panel_evidence", None,
        None if any(v is None for v in panel_checks.values())
        else all(bool(v) for v in panel_checks.values()),
        panel_checks)

    failed = [k for k, v in checks.items() if v["status"] == "fail"]
    insuff = [k for k, v in checks.items() if v["status"] == "insufficient"]
    return {
        "schema": "hsbg.upgrade_accept.v1",
        "checks": checks, "failed": failed, "insufficient": insuff,
        "all_pass": bool(not failed and not insuff),
        "base": {"games": base_games}, "arm": {"games": arm_games},
        "thresholds": {"A3_upgrade_gain": A3_UPGRADE_GAIN,
                       "A3_zero_drop": A3_ZERO_UPGRADE_DROP,
                       "A4_tier3_t12": A4_TIER3_T12_GAIN,
                       "A5_health_drop": A5_HEALTH_DROP,
                       "A5_survive_drop": A5_SURVIVE_DROP,
                       "A6_rank_diff": A6_RANK_DIFF,
                       "A6_top4_drop": A6_TOP4_DROP},
    }


def render_markdown(rep: Mapping[str, Any], *, base_path: str = "",
                    arm_path: str = "") -> str:
    lines = ["# B15 A 项：soft 升本 bias free 验收（A3–A6）", ""]
    if base_path:
        lines.append(f"- base: `{base_path}` sha256=`{_sha(base_path)[:16]}…`")
    if arm_path:
        lines.append(f"- arm: `{arm_path}` sha256=`{_sha(arm_path)[:16]}…`")
    lines += ["", "| 检查 | 值 | 阈值/说明 | 判定 |", "|---|---:|---|---|"]
    for name, c in rep["checks"].items():
        det = c.get("detail") or {}
        note = det.get("threshold", det.get("max_drop", det.get("max_diff", "")))
        val = c.get("value")
        lines.append(f"| {name} | {'—' if val is None else f'{float(val):+.4f}'} "
                     f"| {note} | {c['status']} |")
    lines += ["", "## 结论", ""]
    if rep["all_pass"]:
        lines.append("- **全部通过**：A3–A6 达标，可保留 `upgrade_bias_w=0.5` 课程调度。")
    else:
        if rep["failed"]:
            lines.append("- 失败：" + "、".join(rep["failed"])
                         + "；按设计 `w=0`，保留指标与面板，不改课程。")
        if rep["insufficient"]:
            lines.append("- 证据不足（面板缺失/字段缺）：" + "、".join(rep["insufficient"]))
    lines += ["", "注：A1（w=0 逐位等价）与 A2（bias 不改 mask）由 "
                  "`tests/test_upgrade_bias_accept.py` 覆盖；本报告只做 A3–A6 统计。"]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="B15 A 项 free 验收（A3–A6）")
    ap.add_argument("--base", required=True, help="W-off free 面板 JSON")
    ap.add_argument("--arm", required=True, help="升级 bias 开启的面板 JSON")
    ap.add_argument("--out", default="runs/b15_accept/upgrade_accept.md")
    ap.add_argument("--json", default="", help="判定 JSON 输出（默认 <out>.json）")
    ap.add_argument("--games-min", type=int, default=320)
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()
    try:
        base = json.load(open(args.base, encoding="utf-8"))
        arm = json.load(open(args.arm, encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"[upgrade_accept][error] 读取面板失败: {exc}", file=sys.stderr)
        return 2
    rep = accept_report(base, arm, games_min=int(args.games_min))
    out = args.out
    os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
    md = render_markdown(rep, base_path=args.base, arm_path=args.arm)
    open(out, "w", encoding="utf-8").write(md)
    jp = args.json or (out + ".json")
    with open(jp, "w", encoding="utf-8") as fh:
        json.dump(rep, fh, ensure_ascii=False, indent=2, sort_keys=True)
    if not args.quiet:
        print(md)
    print(f"[upgrade_accept] -> {out} / {jp} "
          f"(all_pass={rep['all_pass']}, failed={rep['failed']}, "
          f"insufficient={rep['insufficient']})")
    return 0 if rep["all_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
