#!/usr/bin/env python3
"""B15 逐套 replay 课程：plan / dry-run / gate（design §7/§9）。

不启动训练。``--plan-only`` 输出唯一 active comp、顺序与预算；``--gate`` 读取
已产出的评测报告并推进/回退状态机；失败**不会**自动进入下一套。

用法::

    python scripts/b15_replay_curriculum.py \
      --manifest artifacts/b15_replay_v1/manifest.json --plan-only
    python scripts/b15_replay_curriculum.py \
      --manifest artifacts/b15_replay_v1/manifest.json \
      --gate --gate-input artifacts/b15_replay_v1/gate_input.json \
      --state artifacts/b15_replay_v1/curriculum_state.json
    python scripts/b15_replay_curriculum.py \
      --manifest artifacts/b15_replay_v1/manifest.json \
      --dry-run --state artifacts/b15_replay_v1/curriculum_state.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, List, Mapping, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from hsbg.az.train.comp_curriculum import (  # noqa: E402
    CURRICULUM_SCHEMA,
    DEFAULT_BUDGET,
    CurriculumState,
    data_gate_v2,
    evaluate_gates,
)
from hsbg.az.train.comp_replay import load_manifest  # noqa: E402


def _read_json(p: str) -> Any:
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


def _state_from(manifest: Mapping[str, Any], state_path: str) -> CurriculumState:
    if state_path and os.path.isfile(state_path):
        return CurriculumState.load(state_path)
    cur = manifest.get("curriculum") or {}
    if cur:
        return CurriculumState(
            state=str(cur.get("state", "inventory") or "inventory"),
            active_comp=str(cur.get("active_comp", "") or ""),
            order=[str(x) for x in (cur.get("order") or [])],
            budget=dict(cur.get("budget") or dict(DEFAULT_BUDGET)),
            history=list(cur.get("history") or []),
            last_gate=dict(cur.get("last_gate") or {}),
            rollback=dict(cur.get("rollback") or {}),
            mastered=[str(x) for x in (cur.get("mastered") or [])],
            comp_decisions=float(cur.get("comp_decisions", 0.0) or 0.0),
            comp_start_decisions=float(
                cur.get("comp_start_decisions", 0.0) or 0.0),
            active_checkpoint=str(cur.get("active_checkpoint", "") or ""),
            active_spec_sha=str(cur.get("active_spec_sha", "") or ""),
            active_seed_base=int(cur.get("active_seed_base", 0) or 0),
        )
    st = CurriculumState()
    st.plan(dict(manifest.get("comps") or {}), allow_feasible_seed=True)
    return st


def _gate_preview(comp: Mapping[str, Any]) -> Dict[str, Any]:
    """B15 V2 数据门预览：coverage + 样本量 + target match（不再要求 strict）。"""
    g = data_gate_v2(dict(comp))
    return {
        "gates_version": "v2",
        "data": {k: g.get(k) for k in ("status", "ok", "checks", "reasons")},
        "data_stats": dict(g.get("stats") or {}),
        "preference_only": bool(g.get("preference_only", False)),
        "lineup_frame_bucket": bool(g.get("lineup_frame_bucket", False)),
        "coverage_status": str(comp.get("coverage_status", "") or ""),
        "coverage_lineup": comp.get("coverage_lineup"),
        "missing_required": list(comp.get("missing_required") or []),
        "n_episodes_with_target_offer": comp.get("n_episodes_with_target_offer"),
        "n_samples_total": comp.get("samples_n_total"),
        "target_match": {
            "min_match_gain": 0.10, "min_match_abs": 0.25,
            "min_mean_m_gain": 0.05, "min_clean_off_games": 20,
        },
        # 旧 strict 字段只作对照（不再是门槛）
        "legacy_strict": {
            "success_episodes": int(comp.get("success_episodes", 0) or 0),
            "val_episodes": int(comp.get("val_episodes", 0) or 0),
            "strict_success_lobbies": int(
                comp.get("strict_success_lobbies", 0) or 0),
        },
    }


def _resolve(m: Mapping[str, Any], st: CurriculumState,
             progress: float, out_dir: str) -> Dict[str, Any]:
    comps = dict(m.get("comps") or {})
    active = st.active_comp
    comp = comps.get(active) or {}
    w = CurriculumState.upgrade_bias_w(progress)
    base = str(m.get("_dir", "") or out_dir)
    replay = os.path.join(base, str(m.get("replay_file", "") or ""))
    tempo = os.path.join(base, str(m.get("tempo_curve", "") or ""))
    ban = [str(x) for x in (m.get("ban_ids") or [])]
    if "BG36_MagicItem_414" not in ban:
        raise ValueError(
            "manifest.ban_ids 缺少固定必禁 BG36_MagicItem_414（不能静默补/继承空值）")
    ver = dict(m.get("version") or {})
    if not ver:
        raise ValueError("manifest.version 缺失（版本锁）；不能按 255790 冒充")
    out: Dict[str, Any] = {
        "schema": "hsbg.comp_curriculum.resolved.v1",
        "state": str(st.state),
        "active_comp": active,
        "comp_name": str(comp.get("name", "")),
        "candidate_status": str(comp.get("candidate_status", "")),
        "order": list(st.order),
        "progress": float(progress),
        "budget": dict(st.budget or DEFAULT_BUDGET),
        "upgrade_bias": {
            "w": float(w),
            "b_max": 1.5,
            "bias_cap": 2.0,
            "tempo_curve": tempo,
            "note": "w=0.5->0.25->0，最后>=25% decisions 必须 free",
        },
        "replay": {
            "manifest": os.path.abspath(os.path.join(base, "manifest.json")),
            "replay_file": replay,
            "bc_coef": 0.001,
            "bc_coef_max": 0.004,
            "aux_coef": 0.0,
        },
        "version_lock": {
            "runtime_baseline": str(ver.get("runtime_baseline", "")),
            "agents_baseline": str(ver.get("agents_baseline", "")),
            "actual_game_version": str(ver.get("actual_game_version", "")),
            "conflict": bool(ver.get("conflict", False)),
        },
        "free_protocol": {
            "forced_upgrade": 0,
            "comp_buy_bias": 0,
            "comp_plan_mode": "soft",
            "comp_plan_w_max": 0.5,
            "comp_plan_keep_w_max": 0.2,
            "comp_plan_roll_w": 0.0,
            "move_guard": 0,
            "require_ban": ban,
        },
        "gate_preview": _gate_preview(comp),
        "replay_data": {
            "mode": "auto",
            "samples": str(comp.get("samples_path") or ""),
            "shard": str(comp.get("samples_shard") or ""),
            "n_samples_total": comp.get("samples_n_total"),
            "n_offer_take": comp.get("samples_n_offer_take"),
            "n_preference": comp.get("samples_n_preference"),
            "n_lineup_frame": comp.get("samples_n_lineup_frame"),
        },
        "notes": [
            "本文件只声明 resolved 配置，不启动训练。",
            "只有 Lead 明确批准才可 --execute / 启动长训练。",
            "失败不自动切 comp；data_repair 下 active_comp 为空。",
        ],
    }
    # 真实状态：数据门 v2 必须 pass 且 active 是 feasible_seed/replay_ready
    _d = (out.get("gate_preview") or {}).get("data") or {}
    out["status"] = ("ready" if (
        str(out.get("candidate_status", "")) in ("feasible_seed", "replay_ready")
        and str(_d.get("status", "")) == "pass") else "insufficient")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="B15 replay 课程 plan/gate")
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--state", default="",
                    help="课程状态 JSON（默认取 manifest.curriculum）")
    ap.add_argument("--plan-only", action="store_true")
    ap.add_argument("--gate", action="store_true",
                    help="读取 --gate-input 并推进/回退状态机")
    ap.add_argument("--gate-input", default="")
    ap.add_argument("--dry-run", action="store_true",
                    help="输出 resolved 配置（不训练）")
    ap.add_argument("--progress", type=float, default=0.0,
                    help="本套课程进度 0..1（决定 upgrade bias w）")
    ap.add_argument("--allow-next", action="store_true",
                    help="gate 通过后允许把下一套设为 active（仍需 Lead 启动）")
    ap.add_argument("--out", default="",
                    help="resolved/updated state 输出路径前缀目录")
    ap.add_argument("--require-ready", action="store_true",
                    help="没有任何 replay_ready/feasible_seed 时返回非零")
    ap.add_argument("--gates-version", default="v2", choices=["v1", "v2"],
                    help="gate 版本；B15 V2 默认 v2（coverage+target match）")
    args = ap.parse_args()
    m = load_manifest(args.manifest)
    st = _state_from(m, args.state)
    comps = dict(m.get("comps") or {})
    if st.state == "inventory" and st.order:
        st.plan(comps, allow_feasible_seed=True)
    # B15 V2：active 被真实 coverage 降级时重新 plan（不是跳过未完成 comp）。
    _st_status = str((comps.get(str(st.active_comp or "")) or {}).get(
        "candidate_status", "") or "")
    if str(st.active_comp or "") and _st_status not in (
            "feasible_seed", "replay_ready"):
        st.plan(comps, allow_feasible_seed=True)
    eligible = {"replay_ready", "feasible_seed"}
    ready = [cid for cid, c in comps.items()
             if str(c.get("candidate_status", "")) in eligible]
    replay_ready = [cid for cid, c in comps.items()
                    if str(c.get("candidate_status", "")) == "replay_ready"]
    feasible_seed = [cid for cid, c in comps.items()
                     if str(c.get("candidate_status", "")) == "feasible_seed"]
    if args.require_ready and not ready:
        print("[curriculum][error] 没有任何 replay_ready/feasible_seed comp"
              "（数据不足是合法结论）", file=sys.stderr)
        return 3
    if args.plan_only:
        print(json.dumps({
            "schema": CURRICULUM_SCHEMA,
            "gates_version": "v2",
            "state": st.state,
            "active_comp": st.active_comp,
            "order": st.order,
            "budget": st.budget,
            "replay_ready": replay_ready,
            "feasible_seed": feasible_seed,
            "ready": ready,
            "statuses": {cid: str(c.get("candidate_status", ""))
                         for cid, c in comps.items()},
        }, ensure_ascii=False, indent=2, sort_keys=True))
        if args.out:
            os.makedirs(os.path.abspath(args.out), exist_ok=True)
            st.save(os.path.join(os.path.abspath(args.out),
                                 "curriculum_state.json"))
        return 0
    if args.gate:
        if not args.gate_input or not os.path.isfile(args.gate_input):
            print("[curriculum][error] --gate 需要 --gate-input JSON", file=sys.stderr)
            return 2
        gi = _read_json(args.gate_input)
        cid = str(gi.get("comp", st.active_comp) or "")
        comp = comps.get(cid)
        if comp is None:
            print(f"[curriculum][error] gate-input.comp={cid!r} 不在 manifest",
                  file=sys.stderr)
            return 2
        binding = dict(gi.get("binding") or {})
        # gate 输入必须绑定到 active；不允许把别的 comp/seed/checkpoint 结果记到 active
        if str(binding.get("comp", "") or "") not in ("", st.active_comp):
            print(f"[curriculum][error] gate-input.binding.comp="
                  f"{binding.get('comp')!r} != active={st.active_comp!r}",
                  file=sys.stderr)
            return 2
        binding.setdefault("comp", st.active_comp)
        gate = evaluate_gates(
            comp=comp, binding=binding, active_comp=st.active_comp,
            expect_spec_sha=str(st.active_spec_sha or ""),
            expect_checkpoint_sha=str(st.active_checkpoint or ""),
            learning=gi.get("learning"),
            behavior=gi.get("behavior"), stability=gi.get("stability"),
            forgetting=gi.get("forgetting"),
            mastered=list(st.mastered),
            first_comp=bool(gi.get("first_comp", not st.mastered)),
            upgrade_baseline=gi.get("upgrade_baseline"),
            upgrade_arm=gi.get("upgrade_arm"),
            gates_version=str(args.gates_version or "v2"))
        before = st.state
        st.record_gate(gate, comps=comps,
                       allow_next=bool(args.allow_next),
                       allow_feasible_seed=True,
                       expect={"checkpoint_sha256": str(st.active_checkpoint or ""),
                               "spec_sha256": str(st.active_spec_sha or "")})
        payload = {"schema": "hsbg.comp_curriculum.gate_run.v1",
                   "comp": cid, "before_state": before, "after_state": st.state,
                   "gate": gate, "curriculum": st.to_dict()}
        text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
        print(text)
        if args.out:
            os.makedirs(os.path.abspath(args.out), exist_ok=True)
            p = os.path.join(os.path.abspath(args.out), "gate_result.json")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(text)
            st.save(os.path.join(os.path.abspath(args.out),
                                 "curriculum_state.json"))
            print(f"[curriculum] -> {p}")
        return 0 if gate.get("all_pass") else 4
    if args.dry_run:
        resolved = _resolve(m, st, float(args.progress), str(args.out))
        text = json.dumps(resolved, ensure_ascii=False, indent=2, sort_keys=True)
        print(text)
        if args.out:
            os.makedirs(os.path.abspath(args.out), exist_ok=True)
            p = os.path.join(os.path.abspath(args.out), "resolved.json")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(text)
            print(f"[curriculum] -> {p}")
        return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
