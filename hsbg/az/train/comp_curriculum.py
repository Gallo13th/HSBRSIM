"""逐套 comp replay 课程状态机、gate 与真实回退（B15 设计 §7）。

本模块只做**状态与判定**，不启动训练、不写 runs/。设计要点：

- 状态机：``inventory → candidate → replay_ready → active(bootstrap→mixed→
  free_consolidate) → gate → mastered``；失败回到本套 ``mixed`` 或 ``data_repair``，
  **绝不自动进入下一套**；
- gate：数据 / 学习 / 行为 / 稳定 / 防遗忘 / 升本专项，全部满足才可晋级；
  证据不足 -> ``insufficient``（不是 pass）；每个 gate 都必须绑定
  active/spec/checkpoint/seed/数据验证报告；
- 预算：每套窗口 0.25M learner decisions 一次评测，最多 2M；只有 Lead 明确批准才执行；
- 升本采集强度：w = 0.5 → 0.25 → 0（最后 ≥25% decisions 必须全 free）；
- 回退：:class:`RollbackSnapshot` 真正保存/恢复 model / optimizer / numpy RNG /
  curriculum state，不只记录路径。

所有输入都是**已产出的报告 dict**；本模块不做评测、不伪造数字。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence

__all__ = [
    "CURRICULUM_SCHEMA",
    "DEFAULT_BUDGET",
    "GATE_NAMES",
    "RollbackError",
    "RollbackSnapshot",
    "STAGES",
    "CurriculumState",
    "behavior_gate",
    "behavior_gate_v2",
    "data_gate",
    "data_gate_v2",
    "evaluate_gates",
    "forgetting_gate",
    "learning_gate",
    "learning_gate_v2",
    "load_curriculum",
    "probe_evidence_sha256",
    "stability_gate",
    "upgrade_gate",
    "wilson_interval",
    "wilson_lower",
]

CURRICULUM_SCHEMA = "hsbg.comp_curriculum.v1"

#: 状态机（顺序即只进不退；失败走 data_repair / active_mixed）
STAGES = (
    "inventory",
    "candidate",
    "replay_ready",
    "active_bootstrap",
    "active_mixed",
    "active_free_consolidate",
    "gate",
    "mastered",
    "data_repair",
)

#: 设计 §7.1 的 gate（binding 单独一门：active/spec/checkpoint/seed/证据）
GATE_NAMES = ("binding", "data", "learning", "behavior", "stability",
              "forgetting", "upgrade")

#: 预算（设计 §7；仅记录，执行由 Lead 批准）
DEFAULT_BUDGET = {
    "eval_window_decisions": 250_000,
    "max_decisions_per_comp": 2_000_000,
    "min_free_tail_frac": 0.25,
    "behavior_lobbies": 320,
    "behavior_lobbies_max": 2048,
    "min_eligible": 20,
    "min_strict_success": 20,
    "min_probe_eligible": 20,
}

#: 采集期 upgrade bias 强度（按课程进度；最后 >=25% 必须 0）
UPGRADE_BIAS_SCHEDULE = ((0.40, 0.5), (0.70, 0.25), (1.01, 0.0))


class RollbackError(RuntimeError):
    """回退快照缺失/无法恢复（fail-fast，不能只写路径继续训练）。"""


def wilson_lower(successes: float, n: float, z: float = 1.959963984540054) -> float:
    """95% Wilson 下界（n<=0 -> 0）。"""
    n = float(n)
    if n <= 0.0:
        return 0.0
    p = max(0.0, min(1.0, float(successes) / n))
    denom = 1.0 + z * z / n
    centre = p + z * z / (2.0 * n)
    margin = z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * n)) / n)
    return max(0.0, (centre - margin) / denom)


def wilson_interval(successes: float, n: float,
                    z: float = 1.959963984540054) -> Optional[List[float]]:
    """95% Wilson 区间 ``[lo, hi]``；n<=0 / 非有限 -> ``None``（不是伪造区间）。"""
    try:
        n_f = float(n)
        k_f = float(successes)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(n_f) and math.isfinite(k_f)) or n_f <= 0.0:
        return None
    if k_f < 0.0 or k_f > n_f:
        return None
    p = k_f / n_f
    denom = 1.0 + z * z / n_f
    centre = p + z * z / (2.0 * n_f)
    margin = z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * n_f)) / n_f)
    return [max(0.0, (centre - margin) / denom),
            min(1.0, (centre + margin) / denom)]


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()


#: forgetting probe 证据字段（CI 只能由这些真实内容派生；hash 绑定整块）
PROBE_EVIDENCE_FIELDS = (
    "comp", "successes_before", "successes_after", "eligible_n",
    "success_rate_before", "success_rate_after", "probe_seed",
    "checkpoint_sha256", "report_sha256", "ci95_before", "ci95_after",
)


def probe_evidence_sha256(probe: Mapping[str, Any]) -> str:
    """probe 证据块 hash：CI/count/seed/checkpoint/report 全部纳入。

    报告生成方必须写 ``probe_sha256 = probe_evidence_sha256(probe)``；gate 重算比对，
    因此伪造/拼接 CI（与 count/n 不一致）或换 checkpoint/seed 都会失配。
    """
    payload = {k: probe.get(k) for k in PROBE_EVIDENCE_FIELDS}
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _gate_result(name: str, checks: Mapping[str, Any],
                 details: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """把 ``{check: bool|None}`` 变成统一 gate 结果；None = insufficient。"""
    reasons: List[str] = []
    insufficient = False
    for k, v in checks.items():
        if v is None:
            insufficient = True
            reasons.append(f"{k}=insufficient")
        elif not bool(v):
            reasons.append(f"{k}=fail")
    status = "insufficient" if insufficient else (
        "pass" if not reasons else "fail")
    out = {"gate": name, "status": status, "ok": status == "pass",
           "checks": {str(k): v for k, v in checks.items()},
           "reasons": reasons}
    if details:
        out["stats"] = {str(k): v for k, v in details.items()}
    return out


def _num(d: Mapping[str, Any], *keys: str) -> Optional[float]:
    for k in keys:
        if k in d and d[k] is not None:
            try:
                return float(d[k])
            except (TypeError, ValueError):
                return None
    return None


def _bool(d: Mapping[str, Any], *keys: str) -> Optional[bool]:
    for k in keys:
        if k in d and d[k] is not None:
            return bool(d[k])
    return None


def _nonempty(d: Mapping[str, Any], *keys: str) -> Optional[bool]:
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return bool(str(d[k]).strip())
    return None


# ══════════════════════════════════════════════════════════════════════
# 绑定门：active/spec/checkpoint/seed/证据
# ══════════════════════════════════════════════════════════════════════
def binding_gate(binding: Optional[Mapping[str, Any]], *, active_comp: str,
                 expect_spec_sha: str = "",
                 expect_checkpoint_sha: str = "") -> Dict[str, Any]:
    """gate 输入必须绑定到**同一个** active comp / spec / checkpoint / seed 面板。"""
    b = dict(binding or {})
    comp = str(b.get("comp", "") or "")
    seeds = b.get("seed_bases") or []
    if isinstance(seeds, (int, float, str)):
        seeds = [seeds]
    try:
        seeds = [int(x) for x in seeds]
    except (TypeError, ValueError):
        seeds = []
    checkpoint = str(b.get("checkpoint_sha256", "") or "")
    spec_sha = str(b.get("spec_sha256", "") or "")
    checks = {
        "binding_present": bool(b),
        "comp==active": bool(comp) and comp == str(active_comp),
        "spec_sha": bool(spec_sha) and (
            not expect_spec_sha or spec_sha == str(expect_spec_sha)),
        "checkpoint_sha": bool(checkpoint) and (
            not expect_checkpoint_sha
            or checkpoint == str(expect_checkpoint_sha)),
        "seed_bases": bool(seeds) and len(set(seeds)) == len(seeds),
        "manifest_sha": bool(str(b.get("manifest_sha256", "") or "")),
        "evidence_source": bool(str(b.get("evidence_source", "") or "")),
    }
    out = _gate_result("binding", checks)
    out["stats"] = {"comp": comp, "active_comp": str(active_comp),
                    "seed_bases": seeds, "checkpoint_sha256": checkpoint,
                    "spec_sha256": spec_sha}
    return out


# ══════════════════════════════════════════════════════════════════════
# 六类 gate
# ══════════════════════════════════════════════════════════════════════
def data_gate(comp: Mapping[str, Any], *, min_success: int = 20,
              min_val: int = 20) -> Dict[str, Any]:
    """数据门：当前 comp ≥20 独立成功训练大厅 + val≥20 完整 episode。"""
    success = _num(comp, "success_episodes", "n_success")
    val = _num(comp, "val_episodes", "n_val")
    lobbies = _num(comp, "strict_success_lobbies", "success_lobbies")
    complete = _num(comp, "complete_rate", "mask_action_source_complete")
    illegal = _num(comp, "illegal", "illegal_actions")
    ban = _num(comp, "ban_hits", "ban_pollution")
    eng = _bool(comp, "engine_verified")
    enc_unc = _bool(comp, "encoding_uncertain")
    checks = {
        "success_episodes>=%d" % int(min_success):
            None if success is None else success >= float(min_success),
        "strict_success_lobbies>=%d" % int(min_success):
            None if lobbies is None else lobbies >= float(min_success),
        "val_episodes>=%d" % int(min_val):
            None if val is None else val >= float(min_val),
        "complete_rate==1": None if complete is None else complete >= 0.999999,
        "illegal==0": None if illegal is None else illegal <= 0.0,
        "ban_hits==0": None if ban is None else ban <= 0.0,
        "engine_verified": eng,
        "encoding_not_uncertain": None if enc_unc is None else (not enc_unc),
        "candidate_status==replay_ready":
            None if "candidate_status" not in comp
            else str(comp.get("candidate_status", "") or "") == "replay_ready",
    }
    out = _gate_result("data", checks, {
        "success_episodes": success, "val_episodes": val,
        "strict_success_lobbies": lobbies, "complete_rate": complete,
        "illegal": illegal, "ban_hits": ban,
        "engine_verified": eng, "encoding_uncertain": enc_unc})
    return out


def learning_gate(report: Mapping[str, Any]) -> Dict[str, Any]:
    """学习门：heldout masked BC NLL 降 ≥10%，anchor KL ≤0.02，无 NaN。"""
    start = _num(report, "bc_nll_start")
    end = _num(report, "bc_nll_end")
    anchor = _num(report, "anchor_kl")
    nan = bool(report.get("nan", False))
    drop_ok = None
    if start is not None and end is not None:
        drop_ok = (start > 0.0 and (start - end) / start >= 0.10)
    checks = {
        "bc_nll_drop>=0.10": drop_ok,
        "anchor_kl<=0.02": None if anchor is None else anchor <= 0.02,
        "no_nan": not nan,
    }
    out = _gate_result("learning", checks)
    out["stats"] = {"bc_nll_start": start, "bc_nll_end": end,
                    "nll_drop": (None if (start is None or end is None or start <= 0)
                                 else (start - end) / start),
                    "anchor_kl": anchor}
    return out


def behavior_gate(comp: Mapping[str, Any], *, min_eligible: int = 20,
                  min_success: int = 20) -> Dict[str, Any]:
    """行为门：全 free W-off 面板，320 大厅、bot-only、t15、clean、严格证据。

    20 局/20 成功的小样本不能通过；``games`` 必须 >= 320（最多扩到 2048 仍不足
    即 insufficient）。
    """
    n_eligible = _num(comp, "eligible_n", "n_eligible")
    n_success = _num(comp, "strict_success_lobbies", "n_strict_success")
    n_games = _num(comp, "games", "lobbies")
    panel_free = _bool(comp, "panel_free")
    bot_only = _bool(comp, "bot_only")
    clean = _bool(comp, "clean")
    verified = _bool(comp, "evidence_verified")
    cut = _num(comp, "continue_until_turn")
    max_turns = _num(comp, "max_turns")
    ckpt = _nonempty(comp, "checkpoint_sha256")
    seed = _nonempty(comp, "seed_base")
    eligible_ok = (None if n_eligible is None
                   else n_eligible >= float(min_eligible))
    success_ok = (None if n_success is None
                  else n_success >= float(min_success))
    bounds_ok = None
    if None not in (n_success, n_eligible, n_games):
        # 严格计数必须自洽：success <= eligible <= games
        bounds_ok = bool(0 <= n_success <= n_eligible <= n_games)
    checks = {
        "games>=320": None if n_games is None else n_games >= 320.0,
        "games<=2048": None if n_games is None else n_games <= 2048.0,
        "eligible_n>=%d" % int(min_eligible): eligible_ok,
        "strict_success>=%d" % int(min_success): success_ok,
        "success<=eligible<=games": bounds_ok,
        "panel_free": panel_free,
        "bot_only": bot_only,
        "clean": clean,
        "evidence_verified": verified,
        "continue_until_turn==15": None if cut is None else cut == 15.0,
        "max_turns==15": None if max_turns is None else max_turns == 15.0,
        "checkpoint_bound": ckpt,
        "seed_bound": seed,
    }
    out = _gate_result("behavior", checks)
    succ_rate = (None if (n_success is None or n_games in (None, 0))
                 else float(n_success) / float(n_games))
    elig_rate = (None if (n_success is None or n_eligible in (None, 0))
                 else float(n_success) / float(n_eligible))
    out["stats"] = {
        "games": n_games, "eligible_n": n_eligible,
        "strict_success_lobbies": n_success,
        "success_rate_all": succ_rate, "success_rate_eligible": elig_rate,
        "wilson_lower_all": (None if (n_success is None or n_games in (None, 0))
                             else wilson_lower(n_success, n_games)),
        "wilson_lower_eligible": (None if (n_success is None or n_eligible in (None, 0))
                                  else wilson_lower(n_success, n_eligible)),
    }
    return out


def stability_gate(report: Mapping[str, Any]) -> Dict[str, Any]:
    """稳定门：两份**独立 seed 面板**、同一 checkpoint，配对基线差达标。

    只给四个标量不足以通过：必须给 ``panels`` 两份，且 seed 区间不重叠、
    每份 >=320 大厅、bot-only/free/t15/clean。
    """
    rank_ub = _num(report, "mean_rank_diff_ub95", "rank_diff_ub")
    top4_lb = _num(report, "top4_diff_lb95", "top4_diff_lb")
    surv_lb = _num(report, "survive_t15_diff_lb95", "survive_diff_lb")
    str_ratio = _num(report, "strength_t15_ratio", "strength_ratio")
    panels = list(report.get("panels") or [])
    panel_checks: Dict[str, Any] = {"panels_len==2": len(panels) == 2}
    ckpts = set()
    ranges: List[tuple] = []
    if len(panels) == 2:
        for i, p in enumerate(panels):
            games = _num(p, "games")
            seed = _num(p, "seed_base")
            ck = str(p.get("checkpoint_sha256", "") or "")
            ckpts.add(ck)
            if seed is not None and games is not None:
                ranges.append((int(seed), int(seed) + int(games)))
            panel_checks[f"panel{i}:games>=320"] = (
                None if games is None else games >= 320.0)
            panel_checks[f"panel{i}:bot_only"] = _bool(p, "bot_only")
            panel_checks[f"panel{i}:free"] = _bool(p, "panel_free")
            cut_i = _num(p, "continue_until_turn")
            mt_i = _num(p, "max_turns")
            panel_checks[f"panel{i}:t15"] = (
                None if (cut_i is None or mt_i is None)
                else (cut_i == 15.0 and mt_i == 15.0))
            panel_checks[f"panel{i}:clean"] = _bool(p, "clean")
            panel_checks[f"panel{i}:checkpoint"] = bool(ck)
            # B6：每个 panel 自己是完整行为门（320 大厅、eligible/严格成功计数）
            _ge = _num(p, "eligible_n", "n_eligible")
            _gs = _num(p, "strict_success_lobbies", "n_strict_success")
            panel_checks[f"panel{i}:eligible>=20"] = (
                None if _ge is None else _ge >= 20.0)
            panel_checks[f"panel{i}:strict_success>=20"] = (
                None if _gs is None else _gs >= 20.0)
            panel_checks[f"panel{i}:success<=eligible<=games"] = (
                None if (games is None or _ge is None or _gs is None)
                else bool(0 <= _gs <= _ge <= games))
        if len(ranges) == 2:
            (a0, a1), (b0, b1) = ranges
            panel_checks["seed_ranges_disjoint"] = (a1 <= b0) or (b1 <= a0)
        panel_checks["same_checkpoint"] = len(ckpts) == 1 and "" not in ckpts
    checks = {
        "mean_rank_diff_ub<=0.30": None if rank_ub is None else rank_ub <= 0.30,
        "top4_diff_lb>=-0.05": None if top4_lb is None else top4_lb >= -0.05,
        "survive_t15_diff_lb>=-0.03": None if surv_lb is None else surv_lb >= -0.03,
        "strength_t15_ratio>=0.90": None if str_ratio is None else str_ratio >= 0.90,
        **panel_checks,
    }
    out = _gate_result("stability", checks)
    out["stats"] = {"mean_rank_diff_ub95": rank_ub, "top4_diff_lb95": top4_lb,
                    "survive_t15_diff_lb95": surv_lb,
                    "strength_t15_ratio": str_ratio,
                    "panels": len(panels)}
    return out


def forgetting_gate(probes: Sequence[Mapping[str, Any]], *,
                    mastered: Sequence[str] = (),
                    first_comp: bool = False,
                    max_drop_pp: float = 0.05,
                    min_eligible: int = 20) -> Dict[str, Any]:
    """防遗忘门：每个已 mastered comp 的冻结 probe 成功率下降 ≤5pp。

    - ``n=0`` 的 probe 是 fail（不能空样本通过）；
    - 必须覆盖**全部** mastered comp；
    - **CI 必须绑定真实报告/probe 内容**（B6）：probe 需带 ``checkpoint_sha256``、
      ``probe_seed``、``report_sha256``（有 ``report_path`` 时还要匹配文件 hash）、
      以及 ``probe_sha256 == probe_evidence_sha256(probe)``；CI 必须与
      ``successes/eligible_n`` 的 Wilson 区间一致。缺任一证据 -> 不 pass；
    - 首套没有旧 comp：只有显式 ``first_comp=True`` 才走“无旧 comp 例外”，
      并在结果里写明 ``no_old_comp_exception``，不是静默 pass。
    """
    mastered_set = {str(x) for x in mastered if str(x)}
    if not probes:
        if not mastered_set:
            if first_comp:
                out = _gate_result("forgetting", {"first_comp_no_old_comp": True})
                out["exception"] = "no_old_comp_exception"
                out["stats"] = {"probes": 0, "mastered": 0}
                return out
            return _gate_result("forgetting", {"probes_present": None,
                                               "first_comp_declared": False})
        return _gate_result("forgetting", {"probes_present": None})
    checks: Dict[str, Any] = {}
    stats: Dict[str, Any] = {}
    seen: set = set()
    for p in probes:
        cid = str(p.get("comp", p.get("id", "")) or "?")
        seen.add(cid)
        before = _num(p, "success_rate_before", "before")
        after = _num(p, "success_rate_after", "after")
        n = _num(p, "eligible_n", "n")
        ci_b = p.get("ci95_before") or p.get("wilson_before")
        ci_a = p.get("ci95_after") or p.get("wilson_after")
        seed = p.get("probe_seed")
        ckpt = str(p.get("checkpoint_sha256", "") or "")
        report_sha = str(p.get("report_sha256", "") or "")
        probe_sha = str(p.get("probe_sha256", "") or "")
        if before is None or after is None or n is None or seed is None:
            checks[f"{cid}:probe"] = None
            continue
        # ── 证据绑定：缺 hash/checkpoint/seed/报告 -> False（不是 pass）──
        checks[f"{cid}:checkpoint_bound"] = bool(ckpt)
        checks[f"{cid}:probe_seed_bound"] = seed is not None
        if not report_sha:
            checks[f"{cid}:report_bound"] = False
        else:
            _rp = str(p.get("report_path", "") or "")
            if _rp:
                checks[f"{cid}:report_file_hash"] = bool(
                    os.path.isfile(_rp) and _sha256_file(_rp) == report_sha)
            else:
                checks[f"{cid}:report_bound"] = True
        checks[f"{cid}:probe_hash"] = bool(
            probe_sha and probe_sha == probe_evidence_sha256(p))
        checks[f"{cid}:rates_in_0_1"] = bool(
            0.0 <= before <= 1.0 and 0.0 <= after <= 1.0)
        if n <= 0:
            checks[f"{cid}:n>0"] = False
        else:
            checks[f"{cid}:n>=%d" % int(min_eligible)] = n >= float(min_eligible)
        # ── CI 绑定计数：Wilson(95%) 必须由 successes/n 重算得到 ──
        sb = _num(p, "successes_before")
        sa = _num(p, "successes_after")
        wilson_b = wilson_a = None
        if sb is None or sa is None or n is None or n <= 0:
            checks[f"{cid}:ci_from_counts"] = None
        elif not (0.0 <= sb <= n and 0.0 <= sa <= n):
            checks[f"{cid}:ci_from_counts"] = False
        else:
            if abs(float(sb) / float(n) - float(before)) > 1e-9 or \
                    abs(float(sa) / float(n) - float(after)) > 1e-9:
                checks[f"{cid}:rates_match_counts"] = False
            else:
                checks[f"{cid}:rates_match_counts"] = True
            wilson_b = wilson_interval(sb, n)
            wilson_a = wilson_interval(sa, n)
            checks[f"{cid}:ci_from_counts"] = bool(
                wilson_b is not None and wilson_a is not None)
        if not (isinstance(ci_b, (list, tuple)) and len(ci_b) == 2
                and isinstance(ci_a, (list, tuple)) and len(ci_a) == 2):
            checks[f"{cid}:ci95"] = None
            conservative = None
        else:
            try:
                _cb = [float(ci_b[0]), float(ci_b[1])]
                _ca = [float(ci_a[0]), float(ci_a[1])]
            except (TypeError, ValueError):
                checks[f"{cid}:ci95"] = False
                _cb = _ca = None
            if _cb is None or _ca is None:
                conservative = None
            elif not (0.0 <= _cb[0] <= _cb[1] <= 1.0
                      and 0.0 <= _ca[0] <= _ca[1] <= 1.0):
                checks[f"{cid}:ci95_ordered"] = False
                conservative = None
            else:
                checks[f"{cid}:ci95_ordered"] = True
                # CI 必须等于 Wilson(计数) —— 任意数值区间不能冒充真实 CI
                if wilson_b is not None and wilson_a is not None:
                    checks[f"{cid}:ci95_matches_wilson"] = bool(
                        abs(_cb[0] - wilson_b[0]) <= 1e-6
                        and abs(_cb[1] - wilson_b[1]) <= 1e-6
                        and abs(_ca[0] - wilson_a[0]) <= 1e-6
                        and abs(_ca[1] - wilson_a[1]) <= 1e-6)
                else:
                    checks[f"{cid}:ci95_matches_wilson"] = False
                conservative = _cb[1] - _ca[0]
                checks[f"{cid}:conservative_drop<={max_drop_pp:.2f}"] = (
                    conservative <= float(max_drop_pp))
        drop = before - after
        checks[f"{cid}:drop<={max_drop_pp:.2f}"] = drop <= float(max_drop_pp)
        stats[cid] = {"before": before, "after": after, "drop": drop,
                      "conservative_drop": conservative, "n": n,
                      "successes_before": sb, "successes_after": sa,
                      "ci95_before": ci_b, "ci95_after": ci_a,
                      "wilson_before": wilson_b, "wilson_after": wilson_a,
                      "checkpoint_sha256": ckpt,
                      "report_sha256": report_sha,
                      "probe_sha256": probe_sha,
                      "probe_seed": seed}
    missing = sorted(mastered_set - seen)
    checks["covers_all_mastered"] = not missing
    out = _gate_result("forgetting", checks)
    out["stats"] = {"probes": stats, "mastered": sorted(mastered_set),
                    "missing_probes": missing}
    if not mastered_set:
        out["exception"] = "no_mastered_but_probes_present"
    return out


def upgrade_gate(baseline: Mapping[str, Any], arm: Mapping[str, Any], *,
                 min_pi_delta: float = 0.02,
                 min_tier5_delta_pp: float = 0.10) -> Dict[str, Any]:
    """升本专项门：安全可升级机会 pi0(upgrade) +0.02；tier5@t12 +10pp。

    基线 tier5@t12 已 >=90% 时改为“不降 >2pp”（设计 §7.1）。
    """
    b_pi = _num(baseline, "pi0_upgrade", "upgrade_prob")
    a_pi = _num(arm, "pi0_upgrade", "upgrade_prob")
    b_t5 = _num(baseline, "tier5_t12_ratio")
    a_t5 = _num(arm, "tier5_t12_ratio")
    base_health_ok = _bool(baseline, "health_guard_ok")
    arm_health_ok = _bool(arm, "health_guard_ok")
    base_rank_ok = _bool(baseline, "rank_guard_ok")
    arm_rank_ok = _bool(arm, "rank_guard_ok")
    tier5_ok: Optional[bool] = None
    tier5_branch = "unknown"
    if b_t5 is not None and a_t5 is not None:
        if b_t5 >= 0.90:
            tier5_branch = "noninferior_-2pp"
            tier5_ok = (a_t5 - b_t5) >= -0.02
        else:
            tier5_branch = "gain_+10pp"
            tier5_ok = (a_t5 - b_t5) >= float(min_tier5_delta_pp)
    checks = {
        "pi0_delta>=%.2f" % float(min_pi_delta):
            None if (b_pi is None or a_pi is None)
            else (a_pi - b_pi) >= float(min_pi_delta),
        "tier5_t12_branch": tier5_ok,
        "health_guard_baseline": base_health_ok,
        "health_guard_arm": arm_health_ok,
        "rank_guard_baseline": base_rank_ok,
        "rank_guard_arm": arm_rank_ok,
    }
    out = _gate_result("upgrade", checks)
    out["stats"] = {"pi0_baseline": b_pi, "pi0_arm": a_pi,
                    "tier5_baseline": b_t5, "tier5_arm": a_t5,
                    "tier5_branch": tier5_branch}
    return out


# ══════════════════════════════════════════════════════════════════════
# B15 V2 gate（用户 2026-11-17 口径：coverage + target match + clean W-off N>=20）
# ══════════════════════════════════════════════════════════════════════
def data_gate_v2(comp: Mapping[str, Any], *,
                 min_episodes_with_offer: int = 20,
                 min_samples: int = 2000,
                 min_offer_take: int = 20,
                 min_min_episodes: int = 1) -> Dict[str, Any]:
    """数据门 v2：observed coverage 完全满足 + 目标样本量（不再要求 strict 成功）。

    ``n_offer_take < min_offer_take`` 不 fail：打 ``preference_only`` 标记，
    训练侧关闭目标动作硬 CE、只走 preference+aux+reward（design §5.6）。
    """
    cov = _num(comp, "coverage_lineup")
    min_ep = _num(comp, "min_episodes_required_card")
    status = str(comp.get("candidate_status", "") or "")
    channels = _bool(comp, "coverage_channels_verified")
    gold = _bool(comp, "coverage_gold_verified")
    enc = _bool(comp, "coverage_encoding_verified")
    ban_clean = _bool(comp, "coverage_ban_clean")
    _ben = comp.get("beneficiary_observed") or {}
    ben = _bool(_ben, "ok") if isinstance(_ben, Mapping) else None
    n_offer_ep = _num(comp, "n_episodes_with_target_offer")
    n_samples = _num(comp, "samples_n_total", "n_samples_total")
    n_take = _num(comp, "samples_n_offer_take", "n_offer_take")
    checks = {
        "coverage_lineup==1": None if cov is None else cov >= 0.999999,
        "min_episodes_required_card>=%d" % int(min_min_episodes):
            None if min_ep is None else min_ep >= float(min_min_episodes),
        "beneficiary_observed": ben,
        "channels_verified": channels,
        "gold_verified": gold,
        "encoding_verified": enc,
        "ban_clean": ban_clean,
        "candidate_status_in[feasible_seed,replay_ready]":
            status in ("feasible_seed", "replay_ready"),
        "n_episodes_with_target_offer>=%d" % int(min_episodes_with_offer):
            None if n_offer_ep is None else n_offer_ep >= float(min_episodes_with_offer),
        "n_samples_total>=%d" % int(min_samples):
            None if n_samples is None else n_samples >= float(min_samples),
    }
    preference_only = bool(n_take is not None and n_take < float(min_offer_take))
    n_frame = _num(comp, "samples_n_lineup_frame", "n_lineup_frame")
    frame_bucket = bool(n_frame is not None and n_frame >= 20)
    out = _gate_result("data", checks, {
        "coverage_lineup": cov, "min_episodes_required_card": min_ep,
        "candidate_status": status,
        "n_episodes_with_target_offer": n_offer_ep,
        "n_samples_total": n_samples, "n_offer_take": n_take,
        "preference_only": preference_only,
        "lineup_frame_bucket": frame_bucket,
        "n_lineup_frame": n_frame,
        "coverage_lower_bound": bool(comp.get("coverage_lower_bound", True)),
        "missing_required": list(comp.get("missing_required") or []),
    })
    out["preference_only"] = preference_only
    out["lineup_frame_bucket"] = frame_bucket
    return out


def learning_gate_v2(report: Mapping[str, Any]) -> Dict[str, Any]:
    """学习门 v2：只看目标相关子集（目标可选 step CE 降 ≥10%）+ preference 准确率。"""
    start = _num(report, "target_ce_start", "target_bc_nll_start")
    end = _num(report, "target_ce_end", "target_bc_nll_end")
    acc = _num(report, "preference_accuracy", "pref_acc")
    anchor = _num(report, "anchor_kl")
    nan = bool(report.get("nan", False))
    drop_ok = None
    if start is not None and end is not None:
        drop_ok = (start > 0.0 and (start - end) / start >= 0.10)
    checks = {
        "target_ce_drop>=0.10": drop_ok,
        "preference_accuracy>=0.70": None if acc is None else acc >= 0.70,
        "anchor_kl<=0.02": None if anchor is None else anchor <= 0.02,
        "no_nan": not nan,
    }
    out = _gate_result("learning", checks)
    out["stats"] = {"target_ce_start": start, "target_ce_end": end,
                    "target_ce_drop": (None if (start is None or end is None
                                                or start <= 0)
                                       else (start - end) / start),
                    "preference_accuracy": acc, "anchor_kl": anchor}
    return out


def _match_rate_of(d: Mapping[str, Any]) -> Optional[float]:
    v = _num(d, "match_rate", "target_match_rate")
    return v


def behavior_gate_v2(comp: Mapping[str, Any], *, min_games: int = 320,
                     min_eligible: int = 20,
                     min_match_gain: float = 0.10,
                     min_match_abs: float = 0.25,
                     min_mean_m_gain: float = 0.05,
                     max_early_death_worse: float = 0.02) -> Dict[str, Any]:
    """行为门 v2：clean W-off N≥20 + **目标阵容匹配度**提升（不再看 strict payoff）。"""
    n_games = _num(comp, "games", "lobbies")
    n_eligible = _num(comp, "eligible_n", "n_eligible")
    panel_free = _bool(comp, "panel_free")
    bot_only = _bool(comp, "bot_only")
    clean = _bool(comp, "clean")
    verified = _bool(comp, "evidence_verified")
    cut = _num(comp, "continue_until_turn")
    max_turns = _num(comp, "max_turns")
    ckpt = _nonempty(comp, "checkpoint_sha256")
    seed = _nonempty(comp, "seed_base")
    match_rate = _match_rate_of(comp)
    base_match = _num(comp, "baseline_match_rate", "match_rate_baseline")
    mean_m = _num(comp, "mean_M", "mean_m")
    base_m = _num(comp, "baseline_mean_M", "mean_m_baseline")
    edr = _num(comp, "early_death_rate")
    base_edr = _num(comp, "baseline_early_death_rate")
    match_gain_ok: Optional[bool] = None
    match_abs_ok: Optional[bool] = None
    if match_rate is not None:
        match_abs_ok = match_rate >= float(min_match_abs)
        if base_match is not None:
            match_gain_ok = (match_rate - base_match) >= float(min_match_gain)
    mean_m_ok: Optional[bool] = None
    if mean_m is not None:
        mean_m_ok = (None if base_m is None
                     else (mean_m - base_m) >= float(min_mean_m_gain))
    edr_ok: Optional[bool] = None
    if edr is not None:
        edr_ok = (None if base_edr is None
                  else (edr - base_edr) <= float(max_early_death_worse))
    checks = {
        "games>=%d" % int(min_games): None if n_games is None else n_games >= float(min_games),
        "games<=2048": None if n_games is None else n_games <= 2048.0,
        "eligible_n>=%d" % int(min_eligible):
            None if n_eligible is None else n_eligible >= float(min_eligible),
        "panel_free": panel_free,
        "bot_only": bot_only,
        "clean": clean,
        "evidence_verified": verified,
        "continue_until_turn==15": None if cut is None else cut == 15.0,
        "max_turns==15": None if max_turns is None else max_turns == 15.0,
        "checkpoint_bound": ckpt,
        "seed_bound": seed,
        # 用户口径：target match 是主判据（基线≈0 时要求绝对值 >=0.25）
        "target_match_rate": match_gain_ok if match_gain_ok is not None else match_abs_ok,
        "target_match_abs": match_abs_ok,
        "mean_M_gain": mean_m_ok,
        "early_death_not_worse": edr_ok,
    }
    out = _gate_result("behavior", checks)
    out["stats"] = {
        "games": n_games, "eligible_n": n_eligible,
        "match_rate": match_rate, "baseline_match_rate": base_match,
        "match_gain": (None if (match_rate is None or base_match is None)
                       else match_rate - base_match),
        "mean_M": mean_m, "baseline_mean_M": base_m,
        "early_death_rate": edr, "baseline_early_death_rate": base_edr,
    }
    return out


def evaluate_gates(*, comp: Mapping[str, Any],
                   binding: Optional[Mapping[str, Any]] = None,
                   active_comp: str = "",
                   expect_spec_sha: str = "",
                   expect_checkpoint_sha: str = "",
                   learning: Optional[Mapping[str, Any]] = None,
                   behavior: Optional[Mapping[str, Any]] = None,
                   stability: Optional[Mapping[str, Any]] = None,
                   forgetting: Optional[Sequence[Mapping[str, Any]]] = None,
                   mastered: Sequence[str] = (),
                   first_comp: bool = False,
                   upgrade_baseline: Optional[Mapping[str, Any]] = None,
                   upgrade_arm: Optional[Mapping[str, Any]] = None,
                   gates_version: str = "v1") -> Dict[str, Any]:
    """跑齐七门；任一 fail/insufficient -> ``all_pass=False``。

    ``gates_version="v2"``：数据门 = observed coverage + 目标样本量；行为门 =
    clean W-off N>=20 + target match 提升；不再要求 strict_success≥20。
    """
    active = str(active_comp or (binding or {}).get("comp", "") or "")
    v2 = str(gates_version).lower() in ("v2", "2")
    results = {
        "binding": binding_gate(binding, active_comp=active,
                                expect_spec_sha=expect_spec_sha,
                                expect_checkpoint_sha=expect_checkpoint_sha),
        "data": data_gate_v2(comp) if v2 else data_gate(comp),
        "learning": learning_gate_v2(learning or {}) if v2 else learning_gate(learning or {}),
        "behavior": (behavior_gate_v2(behavior or {}) if v2
                     else behavior_gate(behavior or {})),
        "stability": stability_gate(stability or {}),
        "forgetting": forgetting_gate(list(forgetting or []),
                                      mastered=mastered,
                                      first_comp=first_comp),
        "upgrade": upgrade_gate(upgrade_baseline or {}, upgrade_arm or {}),
    }
    # B6：各门报告必须与同一个 active/spec/checkpoint/seed 绑定；非空字段不算证据。
    bind = dict(binding or {})
    _b_ck = str(bind.get("checkpoint_sha256", "") or "")
    _b_spec = str(bind.get("spec_sha256", "") or "")
    _b_seeds = set()
    try:
        _b_seeds = {int(x) for x in (bind.get("seed_bases") or [])}
    except (TypeError, ValueError):
        _b_seeds = set()
    for _name, _rep in (("learning", learning or {}),
                        ("behavior", behavior or {}),
                        ("stability", stability or {})):
        _ck = str(_rep.get("checkpoint_sha256", "") or "")
        _sp = str(_rep.get("spec_sha256", "") or "")
        _g = results[_name]
        if not _ck or (_b_ck and _ck != _b_ck):
            _g["checks"]["bound_checkpoint"] = (
                None if not _ck else False)
            _g["status"] = ("insufficient" if not _ck else "fail")
            _g["ok"] = False
            _g["reasons"].append("bound_checkpoint")
        if _sp != str(_b_spec or "") and (_b_spec or _sp):
            _g["checks"]["bound_spec"] = False
            _g["status"] = "fail"
            _g["ok"] = False
            _g["reasons"].append("bound_spec")
    for _p in list(forgetting or []):
        try:
            _ps = int(_p.get("probe_seed"))
        except (TypeError, ValueError):
            continue
        if _ps in _b_seeds:
            results["forgetting"]["checks"]["probe_seed_disjoint"] = False
            results["forgetting"]["status"] = "fail"
            results["forgetting"]["ok"] = False
            results["forgetting"]["reasons"].append("probe_seed_disjoint")
    failed = [k for k, v in results.items() if v["status"] == "fail"]
    insuff = [k for k, v in results.items() if v["status"] == "insufficient"]
    return {
        "schema": ("hsbg.comp_curriculum.gate.v2" if v2
                   else "hsbg.comp_curriculum.gate.v1"),
        "comp": active,
        "binding": dict(binding or {}),
        "gates": results,
        "failed": failed,
        "insufficient": insuff,
        "all_pass": (not failed and not insuff),
    }


# ══════════════════════════════════════════════════════════════════════
# 真实回退：model / optimizer / RNG / curriculum
# ══════════════════════════════════════════════════════════════════════
def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class RollbackSnapshot:
    """上一个通过 gate 的完整训练状态快照（可真正恢复，不只是路径）。"""

    path: str
    model_file: str = ""
    optimizer_file: str = ""
    rng_file: str = ""
    curriculum_file: str = ""
    meta: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def capture(cls, out_dir: str, *, model: Any, optimizer: Any, rng: Any,
                curriculum: "CurriculumState", reason: str = "",
                extra_rngs: Optional[Mapping[str, Any]] = None
                ) -> "RollbackSnapshot":
        """保存 model/optimizer/全部 RNG/课程状态，并把索引写回 ``curriculum.rollback``。

        RNG 覆盖：numpy Generator/RandomState、torch CPU、全部可见 CUDA device、
        Python ``random``，以及调用方给的 ``extra_rngs``（replay/worker 等）。
        """
        import random as _random  # noqa: PLC0415
        import torch  # noqa: PLC0415
        p = os.path.abspath(out_dir)
        os.makedirs(p, exist_ok=True)
        model_file = os.path.join(p, "model.pt")
        opt_file = os.path.join(p, "optimizer.pt")
        rng_file = os.path.join(p, "rng.json")
        torch_rng_file = os.path.join(p, "rng_torch.pt")
        cur_file = os.path.join(p, "curriculum.json")
        torch.save(model.state_dict(), model_file)
        torch.save(optimizer.state_dict(), opt_file)
        state = rng.bit_generator.state if hasattr(rng, "bit_generator") else (
            rng.get_state())
        rng_payload: Dict[str, Any] = {
            "numpy": state,
            "python": _random.getstate(),
            "extra": {},
        }
        torch_payload: Dict[str, Any] = {
            "cpu": torch.get_rng_state(),
            "cuda": ([torch.cuda.get_rng_state(i)
                      for i in range(torch.cuda.device_count())]
                     if torch.cuda.is_available() else []),
        }
        for k, v in dict(extra_rngs or {}).items():
            try:
                if hasattr(v, "bit_generator"):
                    rng_payload["extra"][str(k)] = {"kind": "numpy",
                                                    "state": v.bit_generator.state}
                elif hasattr(v, "getstate") and hasattr(v, "setstate"):
                    rng_payload["extra"][str(k)] = {"kind": "python",
                                                    "state": v.getstate()}
            except Exception:  # noqa: BLE001 - 诊断 RNG 不可序列化时跳过
                continue
        with open(rng_file, "w", encoding="utf-8") as fh:
            json.dump(rng_payload, fh, ensure_ascii=False, sort_keys=True)
        torch.save(torch_payload, torch_rng_file)
        # 先写 rollback 索引再存 curriculum，保证 hash 覆盖最终内容
        snap_meta = {"reason": str(reason), "created_at": time_str(),
                     "schema": "hsbg.rollback_snapshot.v2"}
        curriculum.rollback = {
            "snapshot_dir": p, "model": model_file, "trainer": opt_file,
            "rng": rng_file, "rng_torch": torch_rng_file,
            "curriculum_manifest": cur_file,
            "reason": str(reason), "meta": dict(snap_meta),
        }
        curriculum.save(cur_file)
        snap = cls(path=p, model_file=model_file, optimizer_file=opt_file,
                   rng_file=rng_file, curriculum_file=cur_file, meta=snap_meta)
        snap.meta["hashes"] = {k: _sha256_file(v) for k, v in (
            ("model", model_file), ("optimizer", opt_file),
            ("rng", rng_file), ("rng_torch", torch_rng_file),
            ("curriculum", cur_file))}
        with open(os.path.join(p, "meta.json"), "w", encoding="utf-8") as fh:
            json.dump(snap.meta, fh, ensure_ascii=False, indent=2, sort_keys=True)
        return snap

    @classmethod
    def load(cls, out_dir: str) -> "RollbackSnapshot":
        p = os.path.abspath(out_dir)
        meta_path = os.path.join(p, "meta.json")
        if not os.path.isfile(meta_path):
            raise RollbackError(f"回退快照缺失 meta.json: {p}")
        with open(meta_path, encoding="utf-8") as fh:
            meta = json.load(fh)
        snap = cls(path=p, model_file=os.path.join(p, "model.pt"),
                   optimizer_file=os.path.join(p, "optimizer.pt"),
                   rng_file=os.path.join(p, "rng.json"),
                   curriculum_file=os.path.join(p, "curriculum.json"),
                   meta=dict(meta))
        for k in ("model_file", "optimizer_file", "rng_file", "curriculum_file"):
            if not os.path.isfile(getattr(snap, k)):
                raise RollbackError(f"回退快照缺文件: {getattr(snap, k)}")
        # B2：load 必须核 hash；被改写/半写快照不得当成可恢复
        want = dict((meta or {}).get("hashes") or {})
        paths = {"model": snap.model_file, "optimizer": snap.optimizer_file,
                 "rng": snap.rng_file, "curriculum": snap.curriculum_file}
        for k, path in paths.items():
            if k in want and _sha256_file(path) != str(want[k]):
                raise RollbackError(f"回退快照 {k} hash 不匹配（文件被改写/半写）")
        return snap

    def restore(self, *, model: Any, optimizer: Any, rng: Any,
                curriculum: Optional["CurriculumState"] = None,
                extra_rngs: Optional[Mapping[str, Any]] = None
                ) -> Dict[str, Any]:
        """真正恢复 model/optimizer/RNG（numpy/torch/CUDA/python）；返回课程状态。"""
        import random as _random  # noqa: PLC0415
        import torch  # noqa: PLC0415
        want = dict(self.meta.get("hashes") or {})
        # 文件 hash 必须在恢复前校验（不接受被改写的快照）
        for k, path in (("model", self.model_file),
                        ("optimizer", self.optimizer_file),
                        ("rng", self.rng_file),
                        ("curriculum", self.curriculum_file)):
            if k in want and _sha256_file(path) != str(want[k]):
                raise RollbackError(f"回退快照 {k} hash 不匹配（拒绝恢复）")
        model.load_state_dict(torch.load(self.model_file, map_location="cpu"))
        optimizer.load_state_dict(torch.load(self.optimizer_file,
                                             map_location="cpu"))
        with open(self.rng_file, encoding="utf-8") as fh:
            rng_payload = json.load(fh)
        st = rng_payload.get("numpy") if isinstance(rng_payload, Mapping) else rng_payload
        try:
            rng.bit_generator.state = st
        except AttributeError:  # 老式 RandomState
            rng.set_state(tuple(st))
        if isinstance(rng_payload, Mapping):
            if rng_payload.get("python") is not None:
                try:
                    _random.setstate(tuple(rng_payload["python"]))
                except (TypeError, ValueError):
                    pass
            for k, v in dict(rng_payload.get("extra") or {}).items():
                target = dict(extra_rngs or {}).get(k)
                if target is None:
                    continue
                try:
                    if v.get("kind") == "numpy":
                        target.bit_generator.state = v["state"]
                    elif v.get("kind") == "python":
                        target.setstate(tuple(v["state"]))
                except Exception:  # noqa: BLE001
                    continue
        torch_rng = os.path.join(self.path, "rng_torch.pt")
        if os.path.isfile(torch_rng):
            payload = torch.load(torch_rng, map_location="cpu",
                                 weights_only=False)
            torch.set_rng_state(payload["cpu"])
            if torch.cuda.is_available():
                for i, st_i in enumerate(payload.get("cuda") or []):
                    if i < torch.cuda.device_count():
                        torch.cuda.set_rng_state(st_i, i)
        cur = CurriculumState.load(self.curriculum_file)
        if curriculum is not None:
            curriculum.state = cur.state
            curriculum.active_comp = cur.active_comp
            curriculum.order = list(cur.order)
            curriculum.budget = dict(cur.budget)
            curriculum.history = list(cur.history)
            curriculum.last_gate = dict(cur.last_gate)
            curriculum.mastered = list(cur.mastered)
            curriculum.comp_decisions = float(cur.comp_decisions)
            curriculum.comp_start_decisions = float(cur.comp_start_decisions)
            curriculum.active_checkpoint = str(cur.active_checkpoint)
            curriculum.active_spec_sha = str(cur.active_spec_sha)
            curriculum.active_seed_base = int(cur.active_seed_base)
            curriculum.rollback = dict(cur.rollback)
        return {"model": self.model_file, "optimizer": self.optimizer_file,
                "rng": self.rng_file, "curriculum": self.curriculum_file,
                "state": cur.state, "active_comp": cur.active_comp,
                "comp_decisions": float(cur.comp_decisions),
                "mastered": list(cur.mastered)}


def time_str() -> str:
    import time
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


# ══════════════════════════════════════════════════════════════════════
# 状态机
# ══════════════════════════════════════════════════════════════════════
@dataclass
class CurriculumState:
    state: str = "inventory"
    active_comp: str = ""
    order: List[str] = field(default_factory=list)
    budget: Dict[str, Any] = field(default_factory=lambda: dict(DEFAULT_BUDGET))
    history: List[Dict[str, Any]] = field(default_factory=list)
    last_gate: Dict[str, Any] = field(default_factory=dict)
    #: 失败回退：上一个通过 gate 的 model/trainer/RNG/manifest 引用
    rollback: Dict[str, Any] = field(default_factory=dict)
    #: 已经 mastered 的 comp（用于防遗忘 probe）
    mastered: List[str] = field(default_factory=list)
    #: 本套已用 learner decisions（不是全局累计；恢复大 checkpoint 不会跳过 warmup）
    comp_decisions: float = 0.0
    comp_start_decisions: float = 0.0
    #: 绑定的 checkpoint / spec hash / seed 面板
    active_checkpoint: str = ""
    active_spec_sha: str = ""
    active_seed_base: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema": CURRICULUM_SCHEMA,
            "state": str(self.state),
            "active_comp": str(self.active_comp),
            "order": [str(x) for x in self.order],
            "budget": dict(self.budget),
            "history": list(self.history),
            "last_gate": dict(self.last_gate),
            "rollback": dict(self.rollback),
            "mastered": [str(x) for x in self.mastered],
            "comp_decisions": float(self.comp_decisions),
            "comp_start_decisions": float(self.comp_start_decisions),
            "active_checkpoint": str(self.active_checkpoint),
            "active_spec_sha": str(self.active_spec_sha),
            "active_seed_base": int(self.active_seed_base),
        }

    def save(self, path: str) -> str:
        p = os.path.abspath(path)
        os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, ensure_ascii=False, indent=2,
                      sort_keys=True)
        os.replace(tmp, p)
        return p

    @classmethod
    def load(cls, path: str) -> "CurriculumState":
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
        return cls(
            state=str(raw.get("state", "inventory") or "inventory"),
            active_comp=str(raw.get("active_comp", "") or ""),
            order=[str(x) for x in (raw.get("order") or [])],
            budget=dict(raw.get("budget") or dict(DEFAULT_BUDGET)),
            history=list(raw.get("history") or []),
            last_gate=dict(raw.get("last_gate") or {}),
            rollback=dict(raw.get("rollback") or {}),
            mastered=[str(x) for x in (raw.get("mastered") or [])],
            comp_decisions=float(raw.get("comp_decisions", 0.0) or 0.0),
            comp_start_decisions=float(
                raw.get("comp_start_decisions", 0.0) or 0.0),
            active_checkpoint=str(raw.get("active_checkpoint", "") or ""),
            active_spec_sha=str(raw.get("active_spec_sha", "") or ""),
            active_seed_base=int(raw.get("active_seed_base", 0) or 0),
        )

    # ── 本套进度 / 预算 ─────────────────────────────────────────────
    def max_decisions(self) -> float:
        return float(self.budget.get("max_decisions_per_comp",
                                     DEFAULT_BUDGET["max_decisions_per_comp"]))

    def progress(self) -> float:
        """本套课程进度（comp_decisions / 本套上限），不是全局 cum_decisions。"""
        m = max(1.0, self.max_decisions())
        return max(0.0, min(1.0, float(self.comp_decisions) / m))

    def add_decisions(self, n: float) -> float:
        self.comp_decisions = max(0.0, float(self.comp_decisions) + float(n))
        return self.progress()

    # ── 计划 / 激活 ──────────────────────────────────────────────────
    def plan(self, comps: Mapping[str, Mapping[str, Any]], *,
             allow_feasible_seed: bool = False) -> Dict[str, Any]:
        """按 manifest 的 comp 状态生成顺序；默认只有 replay_ready 才能 active。

        ``allow_feasible_seed=True``（B15 V2）：observed coverage 达标的
        ``feasible_seed`` 也可进课程（用户 2026-11-17 口径）。
        """
        eligible = {"replay_ready"}
        if allow_feasible_seed:
            eligible.add("feasible_seed")
        ready = [cid for cid, c in comps.items()
                 if str(c.get("candidate_status", "")) in eligible]
        ready.sort(key=lambda c: (-float(comps[c].get("score") or 0.0), str(c)))
        seed = [cid for cid, c in comps.items()
                if (str(c.get("candidate_status", "")) == "feasible_seed"
                    and cid not in ready)]
        rest = [cid for cid in comps if cid not in ready and cid not in seed]
        self.order = ready + sorted(seed) + sorted(rest)
        prev = str(self.active_comp)
        prev_status = str((comps.get(prev) or {}).get("candidate_status", "") or "")
        if prev and prev not in self.mastered and prev_status in eligible:
            # B2：重新 plan 不得换 active、不得清本套预算/decisions
            self.active_comp = prev
            if not str(self.state).startswith("active"):
                self.state = "replay_ready"
            # 正在训练的 active 必须排在 order 最前，否则 activate 会被 order 栅栏误拒
            if prev in self.order:
                self.order = [prev] + [c for c in self.order if c != prev]
            kept = True
        elif ready:
            nxt = str(ready[0])
            if prev != nxt:
                # 只有在上一套已 mastered、或上一套状态已被证据降级（不再 eligible）
                # 时才进入新一套；否则拒绝跳过未完成 comp。
                # B15 V2：coverage 重算后 active 可能从 feasible_seed 降为
                # needs_offer_capture；这不是「跳过」，必须允许重新 plan。
                if prev and prev not in self.mastered:
                    if prev_status in eligible:
                        raise ValueError(
                            f"plan 拒绝跳过未完成 {prev} 去激活 {nxt}（先过 gate）")
                    self.history.append(
                        {"event": "active_invalidated", "comp": prev,
                         "status": prev_status or "missing", "next": nxt})
                self.active_comp = nxt
                self.comp_decisions = 0.0
                self.comp_start_decisions = 0.0
                # 切换到新一套尚未开始 -> 回到 replay_ready（不是继承上一套 active_*）
                self.state = "replay_ready"
            if not str(self.state).startswith("active"):
                self.state = "replay_ready"
            kept = False
        else:
            self.state = "data_repair"
            self.active_comp = ""
            kept = False
        self.history.append({"event": "plan", "state": self.state,
                             "active_comp": self.active_comp,
                             "order": list(self.order), "kept_active": kept})
        return self.to_dict()

    def activate(self, comp: str, *, comps: Mapping[str, Mapping[str, Any]],
                 stage: str = "active_bootstrap",
                 checkpoint: str = "", spec_sha: str = "",
                 seed_base: int = 0,
                 allow_feasible_seed: bool = False) -> Dict[str, Any]:
        """显式激活一套（默认必须 replay_ready；**上一套未过 gate 不得切换**）。"""
        if str(comp) not in comps:
            raise KeyError(f"comp {comp!r} 不在 manifest")
        eligible = {"replay_ready"}
        if allow_feasible_seed:
            eligible.add("feasible_seed")
        status = str(comps[str(comp)].get("candidate_status", "") or "")
        if status not in eligible:
            raise ValueError(
                f"comp {comp} status={status!r} 不在 {sorted(eligible)}，不能激活")
        if stage not in ("active_bootstrap", "active_mixed",
                         "active_free_consolidate"):
            raise ValueError(f"非法 stage {stage!r}")
        prev = str(self.active_comp)
        if prev and prev != str(comp) and prev not in self.mastered:
            raise ValueError(
                f"上一套 {prev} 未通过 gate/mastered，禁止切到 {comp}（不绕过 gate）")
        # 只允许激活 order 中最靠前、尚未 mastered 的 ready comp
        pending = [c for c in self.order
                   if c not in self.mastered
                   and str(comps.get(c, {}).get("candidate_status", ""))
                   in eligible]
        if pending and str(pending[0]) != str(comp):
            raise ValueError(
                f"必须先完成 {pending[0]} 才能激活 {comp}（order 顺序，不跳过栅栏）")
        same = str(prev) == str(comp)
        self.active_comp = str(comp)
        self.state = stage
        if not same:
            # 只有真正切到新一套才清零；重复 activate 同一套不得重置预算
            self.comp_decisions = 0.0
            self.comp_start_decisions = 0.0
        self.active_checkpoint = str(checkpoint)
        self.active_spec_sha = str(spec_sha)
        self.active_seed_base = int(seed_base)
        self.history.append({"event": "activate", "comp": str(comp),
                             "stage": stage, "checkpoint": str(checkpoint),
                             "spec_sha": str(spec_sha),
                             "seed_base": int(seed_base)})
        return self.to_dict()

    # ── gate 结果 → 状态迁移 ─────────────────────────────────────────
    def record_gate(self, gate: Mapping[str, Any], *,
                    comps: Optional[Mapping[str, Mapping[str, Any]]] = None,
                    allow_next: bool = False,
                    allow_feasible_seed: bool = False,
                    expect: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        """记录 gate；失败只回本套 mixed/data_repair，**不自动切下一套**。

        ``expect`` 可给 ``checkpoint_sha256``/``spec_sha256``/``comp``；不匹配时
        把 gate 视为失败（防止把别的 comp/seed/checkpoint 的结果记到 active 上）。
        """
        g = dict(gate)
        bind = dict(g.get("binding") or {})
        active = str(self.active_comp)
        mismatch: List[str] = []
        gcomp = str(bind.get("comp", g.get("comp", "")) or "")
        if not gcomp or gcomp != active:
            mismatch.append(f"gate.comp={gcomp!r} != active={active!r}")
        exp = dict(expect or {})
        for key, field in (("checkpoint_sha256", "checkpoint_sha256"),
                           ("spec_sha256", "spec_sha256")):
            want = str(exp.get(key, "") or "")
            got = str(bind.get(field, "") or "")
            if want and got != want:
                mismatch.append(f"gate.{field}={got!r} != expected={want!r}")
        if mismatch:
            g = dict(g)
            g["all_pass"] = False
            g["failed"] = list(g.get("failed") or []) + ["binding"]
            g["binding_errors"] = mismatch
        self.last_gate = dict(g)
        if bool(g.get("all_pass", False)) and not mismatch:
            comp = active
            if comp and comp not in self.mastered:
                self.mastered.append(comp)
            self.state = "mastered"
            nxt = ""
            if allow_next:
                _elig = {"replay_ready"}
                if allow_feasible_seed:
                    _elig.add("feasible_seed")
                ready = {c for c, v in (comps or {}).items()
                         if str(v.get("candidate_status", "")) in _elig}
                for c in self.order:
                    if c in ready and c not in self.mastered:
                        nxt = c
                        break
            if nxt:
                self.active_comp = nxt
                self.state = "active_bootstrap"
                self.comp_decisions = 0.0
                self.history.append({"event": "gate_pass", "comp": comp,
                                     "next": nxt})
            else:
                self.history.append({"event": "gate_pass", "comp": comp,
                                     "next": ""})
        else:
            failed = list(g.get("failed") or [])
            insuff = list(g.get("insufficient") or [])
            if mismatch:
                failed = failed + ["binding"]
            if "data" in failed or "data" in insuff:
                self.state = "data_repair"
            else:
                self.state = "active_mixed"
            self.history.append({"event": "gate_fail", "comp": active,
                                 "state": self.state,
                                 "failed": failed, "insufficient": insuff,
                                 "binding_errors": mismatch})
        return self.to_dict()

    def mark_rollback(self, *, model: str, trainer: str, rng: str,
                      curriculum_manifest: str, reason: str,
                      snapshot_dir: str = "") -> Dict[str, Any]:
        """记录回退目标（上一个通过 gate 的完整状态）；不删除任何 checkpoint。"""
        self.rollback = {
            "model": str(model), "trainer": str(trainer), "rng": str(rng),
            "curriculum_manifest": str(curriculum_manifest),
            "snapshot_dir": str(snapshot_dir),
            "reason": str(reason),
        }
        self.history.append({"event": "rollback", **self.rollback})
        return self.to_dict()

    # ── 采集期升本 bias 强度 ─────────────────────────────────────────
    @staticmethod
    def upgrade_bias_w(progress: float,
                       schedule: Sequence[Sequence[float]] = UPGRADE_BIAS_SCHEDULE
                       ) -> float:
        """按课程进度给 w；最后 ≥25% 必须 0（设计 §7）。"""
        p = max(0.0, min(1.0, float(progress)))
        for bound, w in schedule:
            if p < float(bound):
                return float(w)
        return 0.0

    def free_tail(self) -> bool:
        """是否进入全 free 尾段（进度 >= 1 - min_free_tail_frac）。"""
        tail = float(self.budget.get("min_free_tail_frac",
                                     DEFAULT_BUDGET["min_free_tail_frac"]))
        return self.progress() >= (1.0 - float(tail))


def load_curriculum(path: str) -> CurriculumState:
    return CurriculumState.load(path)
