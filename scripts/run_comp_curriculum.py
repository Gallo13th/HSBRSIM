#!/usr/bin/env python3
"""B15 replay 课程**训练入口**（默认 dry-run；不自动启动长训练）。

职责：

1. 读取 replay manifest + curriculum state，确定唯一 active comp；
2. 解析 free 协议（ban、forced=0、comp_buy=0、comp_plan soft + 上限、upgrade bias
   课程 w）并**显式写进**训练命令（不只依赖 env，避免 OR/fallback 重新打开硬规则）；
3. 输出 resolved JSON 与将要执行的命令；``--dry-run`` 默认，``--execute`` 需要
   Lead 明确批准参数 ``--i-have-lead-approval``；
4. 没有任何 ``replay_ready`` comp 时如实返回 3，不伪造训练启动。

用法::

    python scripts/run_comp_curriculum.py \
      --manifest artifacts/b15_replay_v1/manifest.json \
      --state artifacts/b15_replay_v1/curriculum_state.json --dry-run
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
from typing import Any, Dict, List, Mapping, Optional, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from hsbg.az.train.comp_curriculum import (  # noqa: E402
    CurriculumState,
    DEFAULT_BUDGET,
    data_gate_v2,
)
from hsbg.az.train.free_protocol import (  # noqa: E402
    BAN_TRINKET_REQUIRED,
    free_profile_env,
)
from hsbg.az.train.version_lock import (  # noqa: E402
    AUTHORIZED_RUNTIME_BASELINES,
    manifest_version_errors,
)
from hsbg.az.train.comp_replay import load_manifest, sha256_file  # noqa: E402

BAN_DEFAULT = BAN_TRINKET_REQUIRED
#: 新课程显式固定：不允许通过 env 的 OR/fallback 重新打开硬规则
FORBIDDEN_ENV = {
    "HSBRSIM_FORCE_UPGRADE": ("1", "true", "yes"),
}


def _check_free_protocol(env: Mapping[str, str]) -> List[str]:
    errs: List[str] = []
    for k, bad in FORBIDDEN_ENV.items():
        if (env.get(k, "") or "").strip().lower() in bad:
            errs.append(f"env {k}={env.get(k)!r} 会重新打开硬强制升本；新课程禁止")
    raw = (env.get("HSBRSIM_COMP_BUY_BIAS", "") or "").strip()
    if raw:
        try:
            if float(raw) != 0.0:
                errs.append(f"env HSBRSIM_COMP_BUY_BIAS={raw!r} 非 0；新课程禁止")
        except ValueError:
            errs.append(f"env HSBRSIM_COMP_BUY_BIAS={raw!r} 非法")
    mode = (env.get("HSBRSIM_COMP_PLAN_MODE", "") or "").strip()
    if mode and mode != "soft":
        errs.append(f"env HSBRSIM_COMP_PLAN_MODE={mode!r} 非 soft；新课程禁止")
    try:
        w = float((env.get("HSBRSIM_COMP_PLAN_W", "") or "0").strip() or 0)
        if w > 0.5:
            errs.append(f"env HSBRSIM_COMP_PLAN_W={w} > 0.5；新课程禁止")
    except ValueError:
        errs.append("env HSBRSIM_COMP_PLAN_W 非法")
    return errs


def _abs_manifest_path(manifest: Mapping[str, Any], p: str) -> str:
    if not p:
        return ""
    if os.path.isabs(p):
        return p
    base = str(manifest.get("_dir", "") or "")
    return os.path.abspath(os.path.join(base, p) if base else p)


def resolve(manifest: Mapping[str, Any], state: CurriculumState, *,
            progress: float, out_dir: str, python_exe: str,
            minutes: float, games: int, checkpoint: str = "",
            trainer_state: str = "",
            stop_decisions: float = 0.0,
            tempo_curve: str = "",
            comp_plan_w: float = 0.5,
            comp_plan_keep_w: float = 0.2,
            capture_replay_dir: str = "",
            seed_base: int = 0,
            target_reward_coef: float = 0.0,
            target_reward_cap: float = 0.6,
            target_reward_baseline_q10: Optional[float] = None,
            target_reward_baseline_sha: str = "",
            replay_preference_coef: float = 0.0005,
            replay_samples_mode: str = "auto",
            replay_sample_batch_size: int = 128) -> Dict[str, Any]:
    comps = dict(manifest.get("comps") or {})
    active = state.active_comp
    comp = comps.get(active) or {}
    status = str(comp.get("candidate_status", "") or "")
    base = str(manifest.get("_dir", "") or out_dir)
    # ban 不可静默补齐：manifest 自己必须含固定必禁 ID，否则旧数据不能当 clean。
    ban = [str(x) for x in (manifest.get("ban_ids") or [])]
    if BAN_DEFAULT not in ban:
        raise ValueError(
            f"manifest.ban_ids={ban} 缺少固定必禁 {BAN_DEFAULT}；"
            "不能由 launcher 静默补 ban 当成 clean")
    ver = manifest.get("version") or {}
    if not ver:
        raise ValueError("manifest.version 缺失（版本锁）；不能按 255790 冒充")
    if str(ver.get("runtime_baseline", "")) != str(
            manifest.get("build_number", "")):
        raise ValueError("manifest build_number 与 version.runtime_baseline 不一致")
    if str(ver.get("runtime_baseline", "")) not in AUTHORIZED_RUNTIME_BASELINES:
        raise ValueError(
            f"manifest.version.runtime_baseline={ver.get('runtime_baseline')!r} "
            f"不是授权基线 {list(AUTHORIZED_RUNTIME_BASELINES)}")
    verrs = manifest_version_errors(manifest, require=True, engine=None,
                                    ban_ids=ban)
    if verrs:
        raise ValueError("manifest 版本锁不通过：" + "; ".join(verrs[:4]))
    # 本套进度：优先 curriculum.comp_decisions（不是全局 cum / 手工 --progress）
    state_progress = state.progress() if state.comp_decisions > 0 else float(progress)
    progress = max(float(progress), float(state_progress))
    # gate 绑定：把 active/spec/checkpoint/seed 落进 state（不再只写路径）
    _spec_path = _abs_manifest_path(manifest, str(manifest.get("spec_path", "") or ""))
    if not os.path.isfile(_spec_path):
        _cand = os.path.join(ROOT, str(manifest.get("spec_path", "") or ""))
        if _cand and os.path.isfile(_cand):
            _spec_path = _cand
    if _spec_path and os.path.isfile(_spec_path):
        state.active_spec_sha = sha256_file(_spec_path)
    if checkpoint and os.path.isfile(checkpoint):
        state.active_checkpoint = sha256_file(checkpoint)
    state.active_seed_base = int(seed_base or state.active_seed_base or 0)
    w = CurriculumState.upgrade_bias_w(progress)
    # 全 free 尾段：>=75% 时自动清掉所有 soft/guard/override，不只升级 bias。
    free_tail = bool(state.free_tail() or progress >= float(
        1.0 - float((state.budget or DEFAULT_BUDGET).get(
            "min_free_tail_frac", 0.25))))
    if free_tail:
        w = 0.0
        comp_plan_w = 0.0
        comp_plan_keep_w = 0.0
    from hsbg.az.train.comp_curriculum import wilson_lower  # noqa: PLC0415

    def _gate_preview() -> Dict[str, Any]:
        """coverage + target match 的新数据门预览（不再要求 strict payoff 20）。"""
        g = data_gate_v2(comp)
        return {
            "gates_version": "v2",
            "data": {k: g.get(k) for k in ("status", "ok", "checks", "reasons")},
            "data_stats": dict(g.get("stats") or {}),
            "preference_only": bool(g.get("preference_only", False)),
            "coverage_status": str(comp.get("coverage_status", "")),
            "coverage_lineup": comp.get("coverage_lineup"),
            "coverage_summary": dict((manifest.get("coverage") or {}).get(
                "summary") or {}),
            "missing_required": list(comp.get("missing_required") or []),
            "n_episodes_with_target_offer": comp.get(
                "n_episodes_with_target_offer"),
            "n_samples_total": comp.get("samples_n_total"),
            "target_match": {
                "require": bool(float(target_reward_coef) > 0.0),
                "panel": comp.get("target_match_panel") or {},
                "min_match_gain": 0.10,
                "min_match_abs": 0.25,
                "min_mean_m_gain": 0.05,
                "min_clean_off_games": 20,
            },
            # 旧 strict 字段保留仅供对照（不再作为门槛）
            "legacy_strict": {
                "success_episodes": int(comp.get("success_episodes", 0) or 0),
                "val_episodes": int(comp.get("val_episodes", 0) or 0),
                "strict_success_lobbies": int(
                    comp.get("strict_success_lobbies", 0) or 0),
            },
        }
    replay_manifest = os.path.abspath(os.path.join(base, "manifest.json"))
    tempo = (os.path.abspath(tempo_curve) if tempo_curve else
             os.path.abspath(os.path.join(
                 base, str(manifest.get("tempo_curve", "tempo_curve.json") or ""))))
    state_path = os.path.abspath(os.path.join(out_dir, "curriculum_state.json"))
    budget = dict(state.budget or DEFAULT_BUDGET)
    _stop = float(stop_decisions) if float(stop_decisions) > 0 else float(
        budget.get("eval_window_decisions", 250_000))
    # 本套预算：不能凭 --stop-decisions 超过 max_decisions_per_comp
    _max_comp = float(budget.get("max_decisions_per_comp", 2_000_000))
    _remaining = max(0.0, _max_comp - float(state.comp_decisions))
    if _remaining <= 0.0:
        budget_exhausted = True
        _stop = 0.0
    else:
        budget_exhausted = False
        _stop = min(_stop, _remaining)
    resolved = {
        "schema": "hsbg.comp_curriculum.run.v1",
        "active_comp": active,
        "comp_name": str(comp.get("name", "")),
        "candidate_status": status,
        "state": str(state.state),
        "replay_ready_comps": [c for c, v in comps.items()
                               if str(v.get("candidate_status", ""))
                               == "replay_ready"],
        "feasible_seed_comps": [c for c, v in comps.items()
                                if str(v.get("candidate_status", ""))
                                == "feasible_seed"],
        "progress": float(progress),
        "free_tail": bool(free_tail),
        "budget_exhausted": bool(budget_exhausted),
        "remaining_decisions": float(_remaining),
        "budget": budget,
        "stop_at_decisions": _stop,
        "ban_ids": ban,
        "upgrade_bias_w": float(w),
        "upgrade_bias_tempo_curve": tempo,
        "replay_manifest": replay_manifest,
        "replay_bc_coef": 0.001,
        "replay_data": {
            "mode": str(replay_samples_mode),
            "samples": str(((manifest.get("samples") or {}).get("file")) or
                           (comp.get("samples_path") or "")),
            "shard": str(((manifest.get("samples") or {}).get("shard")) or
                         (comp.get("samples_shard") or "")),
            "steps_file": str((manifest.get("samples") or {}).get(
                "steps_file", "") or ""),
            "n_samples_total": comp.get("samples_n_total"),
            "n_offer_take": comp.get("samples_n_offer_take"),
            "n_preference": comp.get("samples_n_preference"),
            "n_lineup_frame": comp.get("samples_n_lineup_frame"),
            "preference_coef": float(replay_preference_coef),
            "source": "samples.jsonl+shard（不读 29GB replay）",
        },
        "train_out": os.path.abspath(os.path.join(out_dir, "train")),
        "curriculum_state": state_path,
        "gate_preview": _gate_preview(),
        "target_reward": {
            "coef": float(target_reward_coef),
            "cap": float(target_reward_cap),
            "comp": active,
            "baseline_q10": (None if target_reward_baseline_q10 is None
                             else float(target_reward_baseline_q10)),
            "baseline_sha": str(target_reward_baseline_sha or ""),
        },
        "free_protocol": {
            "forced_upgrade": 0, "comp_buy_bias": 0,
            "comp_plan_mode": "soft", "comp_plan_w": float(comp_plan_w),
            "comp_plan_keep_w": float(comp_plan_keep_w),
            "comp_plan_only": active,
            "move_guard": 0, "ban_ids": ban,
            "comp_plan_roll_w": 0.0, "upgrade_bias_w": float(w),
        },
        "warnings": [],
    }
    _sb = dict(manifest.get("samples") or {})
    if _sb and str(_sb.get("comp", "") or "") not in ("", str(active)):
        resolved.setdefault("warnings", []).append(
            f"manifest.samples.comp={_sb.get('comp')!r} != active={active!r}："
            "当前 active 没有目标样本（需先为 active 重建 samples，否则 "
            "data_gate_v2 不放行）")
    if not os.path.isfile(tempo):
        resolved["warnings"].append(
            f"tempo curve 不存在: {tempo}（w>0 时会保守返回 missing_tempo_curve）")
    else:
        try:
            with open(tempo, encoding="utf-8") as fh:
                _tc = json.load(fh)
            if int(_tc.get("n_games", 0) or 0) < int(_tc.get("min_games", 30) or 30):
                resolved["warnings"].append(
                    f"tempo curve 仅 {_tc.get('n_games', 0)} 独立局 < "
                    f"{_tc.get('min_games', 30)}，组件会保守关闭升本 bias")
        except (OSError, ValueError):
            resolved["warnings"].append(f"tempo curve 读取失败: {tempo}")
    _dgs = str((resolved["gate_preview"] or {}).get("data", {}).get("status", ""))
    # 只有 V2 manifest（comp 带 observed coverage 证据）才用 coverage 数据门拦训练；
    # 旧 fixture/旧 manifest 保持原语义（coverage 字段缺失不算 fail）。
    _has_cov = bool(str(comp.get("coverage_status", "") or ""))
    if _has_cov and _dgs and _dgs != "pass":
        resolved["status"] = "insufficient"
        resolved.setdefault("warnings", []).append(
            f"data_gate_v2={_dgs}：coverage/样本量不满足，先补采或补样本"
            "（不启动训练，不伪造样本）")
        return resolved
    eligible_status = {"replay_ready", "feasible_seed"}
    if status not in eligible_status or not active:
        resolved["status"] = "insufficient"
        return resolved
    if budget_exhausted:
        resolved["status"] = "insufficient"
        resolved["warnings"].append("本套 2M decisions 预算已耗尽；冻结 active，不晋级")
        return resolved
    cmd = [
        python_exe, "scripts/train_entity_sync.py",
        "--out", resolved["train_out"],
        "--minutes", str(float(minutes)),
        "--games", str(int(games)),
        "--stop-at-decisions", str(float(_stop)),
        # B15 free 协议（显式 CLI，不依赖 env fallback）
        "--upgrade-bias-w", str(float(w)),
        "--upgrade-bias-b-max", "1.5",
        "--upgrade-bias-bias-cap", "2.0",
        "--upgrade-bias-tempo-curve", tempo,
        "--forced-upgrade", "0",
        "--comp-buy-bias", "0",
        "--comp-plan-mode", "soft",
        "--comp-plan-w", str(float(comp_plan_w)),
        "--comp-plan-keep-w", str(float(comp_plan_keep_w)),
        "--comp-plan-spec", str(manifest.get("spec_path")
                                or "data/comp_bias_current_25.json"),
        # 全 free / bot-only：human 注入、脚本席、冻结对手都关闭
        "--human-board-p", "0", "--human-board-seats", "0",
        "--script-seats", "0", "--frozen-seats", "0",
        "--move-guard", "0",
        "--replay-manifest", replay_manifest,
        "--replay-bc-coef", "0.001",
        "--replay-target-comp", active,
        "--replay-samples-mode", str(replay_samples_mode),
        "--replay-sample-batch-size", str(int(replay_sample_batch_size)),
        "--replay-preference-coef", str(float(replay_preference_coef)),
        "--curriculum-state", state_path,
        "--target-reward-coef", str(float(target_reward_coef)),
        "--target-reward-cap", str(float(target_reward_cap)),
        "--target-reward-comp", active,
    ]
    if target_reward_baseline_q10 is not None:
        cmd += ["--target-reward-baseline-q10",
                str(float(target_reward_baseline_q10))]
    if str(target_reward_baseline_sha or ""):
        cmd += ["--target-reward-baseline-sha", str(target_reward_baseline_sha)]
    if checkpoint:
        cmd += ["--checkpoint", os.path.abspath(checkpoint)]
    if trainer_state:
        cmd += ["--trainer-state", os.path.abspath(trainer_state)]
    if capture_replay_dir:
        cmd += ["--capture-replay-dir", os.path.abspath(capture_replay_dir)]
    resolved["checkpoint"] = (os.path.abspath(checkpoint) if checkpoint else "")
    resolved["trainer_state"] = (os.path.abspath(trainer_state)
                                 if trainer_state else "")
    if not checkpoint:
        resolved.setdefault("warnings", []).append(
            "未指定 --checkpoint：真实训练前必须由 Lead 指定 clean free 起点")
    resolved["command"] = " ".join(shlex.quote(x) for x in cmd)
    resolved["command_argv"] = cmd
    # B7：统一 resolved free 配置（不是只清几个变量）；尾段/全 free 强制清零
    env = free_profile_env(base=os.environ, ban_ids=ban)
    if free_tail:
        env["HSBRSIM_UPGRADE_BIAS_W"] = "0"
        env["HSBRSIM_COMP_PLAN_W"] = "0"
        env["HSBRSIM_COMP_PLAN_KEEP_W"] = "0"
    else:
        env["HSBRSIM_UPGRADE_BIAS_W"] = str(float(w))
        env["HSBRSIM_COMP_PLAN_W"] = str(float(comp_plan_w))
        env["HSBRSIM_COMP_PLAN_KEEP_W"] = str(float(comp_plan_keep_w))
    # ONLY 只允许在训练环境；评测入口会显式删除（设计 §9）
    env["HSBRSIM_COMP_PLAN_ONLY"] = str(active)
    env["HSBRSIM_FORCE_UPGRADE"] = "0"
    env["HSBRSIM_COMP_BUY_BIAS"] = "0"
    env["HSBRSIM_FORCE_UPGRADE_MAX_TIER"] = "0"
    resolved["env"] = env
    resolved["status"] = "ready"
    return resolved


def _activate_ready(st: CurriculumState, resolved: Dict[str, Any],
                    comps: Mapping[str, Mapping[str, Any]], *,
                    seed_base: int = 0) -> Tuple[bool, str]:
    """数据门 pass 且 resolve=ready 时才 activate（B15 V6 F2）。

    - 不跳过 gate：``gate_preview.data.status`` 必须是 ``pass``；
    - 失败不得 activate：返回 False，由 main 把 status 降级并不启动训练；
    - 写入 state=active_bootstrap / active_comp / checkpoint / spec / seed。
    """
    if str(resolved.get("status", "")) != "ready":
        return False, f"status={resolved.get('status')!r}"
    gate = dict((resolved.get("gate_preview") or {}).get("data") or {})
    if str(gate.get("status", "")) != "pass":
        return False, f"data_gate={gate.get('status')!r}"
    active = str(resolved.get("active_comp", "") or "")
    if not active:
        return False, "active_comp 为空"
    try:
        st.activate(
            active, comps=comps, stage="active_bootstrap",
            checkpoint=str(st.active_checkpoint or ""),
            spec_sha=str(st.active_spec_sha or ""),
            seed_base=int(st.active_seed_base or seed_base or 0),
            allow_feasible_seed=True)
    except (KeyError, ValueError) as exc:
        return False, f"{type(exc).__name__}: {exc}"
    resolved["state"] = str(st.state)
    resolved["activated"] = True
    resolved["activation"] = {
        "event": "activate", "comp": active, "stage": "active_bootstrap",
        "checkpoint": str(st.active_checkpoint or ""),
        "spec_sha": str(st.active_spec_sha or ""),
        "seed_base": int(st.active_seed_base or 0),
    }
    return True, ""


def main() -> int:
    ap = argparse.ArgumentParser(description="B15 replay 课程训练入口（dry-run 默认）")
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--state", default="")
    ap.add_argument("--progress", type=float, default=0.0)
    ap.add_argument("--out", default="")
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--minutes", type=float, default=30.0)
    ap.add_argument("--games", type=int, default=384)
    ap.add_argument("--checkpoint", default="",
                    help="起始 clean free checkpoint（真实训练前必须指定）")
    ap.add_argument("--trainer-state", default="",
                    help="trainer.pt（与 checkpoint 配对；fresh optimizer 则留空）")
    ap.add_argument("--stop-decisions", type=float, default=0.0,
                    help="本块 decisions 上限（0=用课程预算 eval_window_decisions）")
    ap.add_argument("--tempo-curve", default="",
                    help="显式 tempo 曲线（覆盖 manifest）")
    ap.add_argument("--comp-plan-w", type=float, default=0.5,
                    help="训练期 comp soft 偏置权重（设计上限 0.5；0=关闭）")
    ap.add_argument("--comp-plan-keep-w", type=float, default=0.2,
                    help="训练期 soft keep 保护（设计上限 0.2；0=关闭）")
    ap.add_argument("--capture-replay-dir", default="",
                    help="真实 pre/apply/post replay capture 目录（空=不采）")
    ap.add_argument("--seed-base", type=int, default=0,
                    help="free 面板 seed base（gate 绑定用）")
    ap.add_argument("--target-reward-coef", type=float, default=0.0,
                    help="B15 V2 终局阵容匹配 reward 的 λ（默认 0=关闭）")
    ap.add_argument("--target-reward-cap", type=float, default=0.6,
                    help="单局 r_match 上限（设计固定 0.6）")
    ap.add_argument("--target-reward-baseline-q10", type=float, default=None,
                    help="冻结 clean 基线 t15 强度 q10（F 项）")
    ap.add_argument("--target-reward-baseline-sha", default="")
    ap.add_argument("--replay-preference-coef", type=float, default=0.0005,
                    help="目标 replay 成对偏好损失 λ_pref（上限 0.001）")
    ap.add_argument("--replay-samples-mode", default="auto",
                    choices=["auto", "target", "raw"])
    ap.add_argument("--replay-sample-batch-size", type=int, default=128)
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--dry-run", action="store_true",
                    help="显式 dry-run（默认行为；不启动训练）")
    ap.add_argument("--i-have-lead-approval", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()
    errs = _check_free_protocol(dict(os.environ))
    if errs:
        for e in errs:
            print(f"[run_comp][error] {e}", file=sys.stderr)
        return 2
    m = load_manifest(args.manifest)
    out_dir = os.path.abspath(args.out or os.path.dirname(os.path.abspath(
        args.manifest)))
    if args.state and os.path.isfile(args.state):
        st = CurriculumState.load(args.state)
    else:
        cur = m.get("curriculum") or {}
        st = CurriculumState(
            state=str(cur.get("state", "inventory") or "inventory"),
            active_comp=str(cur.get("active_comp", "") or ""),
            order=[str(x) for x in (cur.get("order") or [])],
            budget=dict(cur.get("budget") or dict(DEFAULT_BUDGET)),
            history=list(cur.get("history") or []),
            last_gate=dict(cur.get("last_gate") or {}),
            rollback=dict(cur.get("rollback") or {}),
            mastered=[str(x) for x in (cur.get("mastered") or [])])
        if st.state == "inventory":
            st.plan(dict(m.get("comps") or {}), allow_feasible_seed=True)
    # B15 V2：state 里的 active 若已不是 feasible_seed/replay_ready（例如 coverage
    # 被真实 train split 重算后降级），必须重新 plan，不能继续训练/假装 ready。
    _comps = dict(m.get("comps") or {})
    _st_status = str((_comps.get(str(st.active_comp or "")) or {}).get(
        "candidate_status", "") or "")
    if str(st.active_comp or "") and _st_status not in (
            "feasible_seed", "replay_ready"):
        st.plan(_comps, allow_feasible_seed=True)
    resolved = resolve(m, st, progress=float(args.progress), out_dir=out_dir,
                       python_exe=str(args.python), minutes=float(args.minutes),
                       games=int(args.games),
                       checkpoint=str(args.checkpoint or ""),
                       trainer_state=str(args.trainer_state or ""),
                       stop_decisions=float(args.stop_decisions),
                       tempo_curve=str(args.tempo_curve or ""),
                       comp_plan_w=float(args.comp_plan_w),
                       comp_plan_keep_w=float(args.comp_plan_keep_w),
                       capture_replay_dir=str(args.capture_replay_dir or ""),
                       seed_base=int(args.seed_base or 0),
                       target_reward_coef=float(args.target_reward_coef),
                       target_reward_cap=float(args.target_reward_cap),
                       target_reward_baseline_q10=(
                           None if args.target_reward_baseline_q10 is None
                           else float(args.target_reward_baseline_q10)),
                       target_reward_baseline_sha=str(
                           args.target_reward_baseline_sha or ""),
                       replay_preference_coef=float(
                           args.replay_preference_coef),
                       replay_samples_mode=str(args.replay_samples_mode),
                       replay_sample_batch_size=int(
                           args.replay_sample_batch_size))
    os.makedirs(out_dir, exist_ok=True)
    # 训练入口必须能读到 curriculum state（本套进度/预算/回退），不能只给路径。
    if resolved.get("status") == "ready":
        ok, why = _activate_ready(st, resolved, _comps,
                                  seed_base=int(args.seed_base or 0))
        if not ok:
            resolved["status"] = "insufficient"
            resolved["activated"] = False
            resolved.pop("command", None)
            resolved.pop("command_argv", None)
            resolved.setdefault("warnings", []).append(
                f"activate 未执行：{why}（不跳过 gate，不启动训练）")
        else:
            try:
                st.save(str(resolved["curriculum_state"]))
            except OSError as exc:
                print(f"[run_comp][error] 无法写 curriculum state: {exc}",
                      file=sys.stderr)
                return 2
    rp = os.path.join(out_dir, "resolved.json")
    with open(rp, "w", encoding="utf-8") as fh:
        json.dump(resolved, fh, ensure_ascii=False, indent=2, sort_keys=True)
    if not args.quiet:
        print(json.dumps(resolved, ensure_ascii=False, indent=2, sort_keys=True))
    print(f"[run_comp] -> {rp}")
    if resolved.get("status") != "ready":
        _why = [str(x) for x in (resolved.get("warnings") or [])]
        print("[run_comp] 未就绪：" + ("; ".join(_why) if _why else
              "没有 replay_ready/feasible_seed active comp")
              + "（数据不足是合法结论，不启动训练）", file=sys.stderr)
        return 3
    if not args.execute:
        print("[run_comp] dry-run：未启动训练；Lead 批准后加 --execute "
              "--i-have-lead-approval")
        return 0
    if not args.i_have_lead_approval:
        print("[run_comp][error] --execute 需要 --i-have-lead-approval（Lead 明确批准）",
              file=sys.stderr)
        return 2
    env = dict(os.environ)
    env.update(resolved.get("env") or {})
    print("[run_comp] execute:", resolved["command"], flush=True)
    r = subprocess.run(resolved["command_argv"], cwd=ROOT, env=env)
    return int(r.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
