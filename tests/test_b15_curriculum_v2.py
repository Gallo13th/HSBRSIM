"""B15 V2 课程 gate 单测：coverage 数据门 / target match 行为门 / 不跨套 / override。"""

from __future__ import annotations

import pytest

from hsbg.az.train.comp_curriculum import (
    CurriculumState,
    behavior_gate_v2,
    data_gate_v2,
    evaluate_gates,
    learning_gate_v2,
)


def comp_ok(**kw):
    c = {
        "candidate_status": "feasible_seed",
        "coverage_status": "feasible",
        "coverage_lineup": 1.0,
        "coverage_core": 1.0,
        "coverage_plan": 1.0,
        "coverage_lower_bound": True,
        "min_episodes_required_card": 3,
        "coverage_channels_verified": True,
        "coverage_gold_verified": True,
        "coverage_encoding_verified": True,
        "coverage_ban_clean": True,
        "beneficiary_observed": {"ok": True, "observed_count": 3, "need": 2},
        "n_episodes_with_target_offer": 136,
        "samples_n_total": 6000,
        "samples_n_offer_take": 455,
        "missing_required": [],
    }
    c.update(kw)
    return c


def test_data_gate_v2_passes_on_coverage_only():
    g = data_gate_v2(comp_ok())
    assert g["status"] == "pass" and g["ok"]
    assert g["preference_only"] is False
    assert g["stats"]["coverage_lower_bound"] is True


def test_data_gate_v2_coverage_incomplete_fails():
    g = data_gate_v2(comp_ok(coverage_lineup=0.833,
                             missing_required=[{"code": 2892}]))
    assert g["status"] == "fail"
    assert any(r.startswith("coverage_lineup==1") for r in g["reasons"])


def test_data_gate_v2_channel_or_encoding_unverified_fails():
    assert data_gate_v2(comp_ok(coverage_channels_verified=False))["status"] == "fail"
    assert data_gate_v2(comp_ok(coverage_encoding_verified=False))["status"] == "fail"
    assert data_gate_v2(comp_ok(coverage_ban_clean=False))["status"] == "fail"


def test_data_gate_v2_preference_only_marker_not_fail():
    g = data_gate_v2(comp_ok(samples_n_offer_take=3))
    assert g["status"] == "pass"
    assert g["preference_only"] is True


def test_data_gate_v2_sample_volume_insufficient():
    g = data_gate_v2(comp_ok(samples_n_total=100))
    assert g["status"] == "fail"
    g2 = data_gate_v2({k: v for k, v in comp_ok().items()
                       if k != "samples_n_total"})
    assert g2["status"] == "insufficient"


def test_data_gate_v2_rejects_old_status():
    g = data_gate_v2(comp_ok(candidate_status="needs_capture"))
    assert g["status"] == "fail"


def test_learning_gate_v2_target_subset():
    ok = learning_gate_v2({"target_ce_start": 1.0, "target_ce_end": 0.85,
                           "preference_accuracy": 0.75, "anchor_kl": 0.01,
                           "nan": False})
    assert ok["status"] == "pass"
    bad = learning_gate_v2({"target_ce_start": 1.0, "target_ce_end": 0.95,
                            "preference_accuracy": 0.6, "anchor_kl": 0.05,
                            "nan": False})
    assert bad["status"] == "fail"
    miss = learning_gate_v2({"anchor_kl": 0.01})
    assert miss["status"] == "insufficient"


def behavior_ok(**kw):
    b = {
        "games": 320, "eligible_n": 25, "panel_free": True,
        "bot_only": True, "clean": True, "evidence_verified": True,
        "continue_until_turn": 15, "max_turns": 15,
        "checkpoint_sha256": "abc", "seed_base": 730000,
        "match_rate": 0.30, "baseline_match_rate": 0.02,
        "mean_M": 0.20, "baseline_mean_M": 0.05,
        "early_death_rate": 0.10, "baseline_early_death_rate": 0.11,
    }
    b.update(kw)
    return b


def test_behavior_gate_v2_target_match_pass():
    g = behavior_gate_v2(behavior_ok())
    assert g["status"] == "pass", g["reasons"]
    assert g["stats"]["match_gain"] == pytest.approx(0.28)


def test_behavior_gate_v2_requires_target_match_gain():
    g = behavior_gate_v2(behavior_ok(match_rate=0.05, baseline_match_rate=0.02))
    assert g["status"] == "fail"
    assert "target_match_rate=fail" in g["reasons"] or \
        "target_match_abs=fail" in g["reasons"]
    # 基线≈0 时绝对值 >=0.25 也可通过
    g2 = behavior_gate_v2(behavior_ok(match_rate=0.26, baseline_match_rate=0.0))
    assert g2["status"] == "pass"


def test_behavior_gate_v2_early_death_not_worse():
    g = behavior_gate_v2(behavior_ok(early_death_rate=0.20,
                                     baseline_early_death_rate=0.10))
    assert g["status"] == "fail"
    assert "early_death_not_worse=fail" in g["reasons"]


def test_behavior_gate_v2_insufficient_without_match_fields():
    b = behavior_ok()
    for k in ("match_rate", "baseline_match_rate", "mean_M",
              "baseline_mean_M", "early_death_rate",
              "baseline_early_death_rate"):
        b.pop(k)
    assert behavior_gate_v2(b)["status"] == "insufficient"


def test_evaluate_gates_v2_uses_new_gates():
    comps = {"01": comp_ok()}
    gate = {
        "binding": {"comp": "01", "spec_sha256": "s", "checkpoint_sha256": "c",
                    "seed_bases": [730000, 731000], "manifest_sha256": "m",
                    "evidence_source": "panel"},
    }
    rep = evaluate_gates(
        comp=comps["01"], binding=gate["binding"], active_comp="01",
        expect_spec_sha="s", expect_checkpoint_sha="c",
        learning={"target_ce_start": 1.0, "target_ce_end": 0.8,
                  "preference_accuracy": 0.8, "anchor_kl": 0.01,
                  "checkpoint_sha256": "c", "spec_sha256": "s"},
        behavior=dict(behavior_ok(), checkpoint_sha256="c", spec_sha256="s"),
        stability={"panels": [{}, {}]},  # 证据不足 -> insufficient
        forgetting=[], mastered=[], first_comp=True,
        upgrade_baseline={}, upgrade_arm={}, gates_version="v2")
    assert rep["schema"] == "hsbg.comp_curriculum.gate.v2"
    assert rep["gates"]["data"]["status"] == "pass"
    assert rep["gates"]["behavior"]["status"] == "pass"
    assert "data" not in rep["failed"]


def test_plan_and_activate_feasible_seed():
    comps = {"01": comp_ok(), "25": comp_ok(),
             "24": {"candidate_status": "needs_capture"}}
    st = CurriculumState()
    st.plan(comps, allow_feasible_seed=True)
    assert st.state.startswith("active") or st.state == "replay_ready"
    assert st.active_comp in ("01", "25")
    assert "01" in st.order and "25" in st.order

    st2 = CurriculumState()
    st2.plan(comps)                      # 默认不认 feasible_seed
    assert st2.state == "data_repair" and st2.active_comp == ""

    st3 = CurriculumState()
    st3.plan(comps, allow_feasible_seed=True)
    with pytest.raises(ValueError):
        st3.activate("24", comps=comps, allow_feasible_seed=True)


def test_no_auto_cross_comp_until_mastered():
    comps = {"01": comp_ok(), "25": comp_ok()}
    st = CurriculumState()
    st.plan(comps, allow_feasible_seed=True)
    active = st.active_comp
    other = "25" if active == "01" else "01"
    with pytest.raises(ValueError):
        st.activate(other, comps=comps, allow_feasible_seed=True)
    # 记一次失败 gate：回本套，不自动跨套
    st.record_gate({"all_pass": False, "failed": ["behavior"],
                    "binding": {"comp": active}}, comps=comps,
                   allow_feasible_seed=True)
    assert st.active_comp == active
    assert st.state == "active_mixed"


def test_override_is_traced_in_manifest_row():
    from hsbg.az.train.observed_offers import CardCatalog, comp_coverage
    catalog = CardCatalog({
        2892: {"id": "X_1", "name": "希望信使", "kind": "minion", "tier": 5,
               "races": ["DRAGON"], "mech": []},
        101: {"id": "A_1", "name": "甲", "kind": "minion", "tier": 2,
              "races": ["BEAST"], "mech": []},
    })
    comp = {"name": "override 套", "grade": "B", "keep": [101, 2892],
            "econ": [], "amplifiers": [], "loops": [],
            "beneficiary": {"kind": "race", "value": "BEAST", "min_count": 1}}
    cov = comp_coverage(comp, {"A_1": {"level": 2, "episodes": 5}},
                        comp_id="24", catalog=catalog, observed_codes=[101],
                        channels_verified=True, encoding_verified=True,
                        ban_clean=True, pool_ok={101: True, 2892: True},
                        override=True, override_reason="Lead 书面批准")
    assert cov["coverage_status"] == "feasible_override"
    assert cov["candidate_status"] == "feasible_seed"
    assert cov["override"] is True
    assert cov["override_reason"] == "Lead 书面批准"
    assert [m["code"] for m in cov["missing_required"]] == [2892]


def test_plan_allows_replan_when_active_invalidated_by_coverage():
    """coverage 重算把 active 降级后，plan 必须能切到真实 feasible_seed。"""
    comps = {"25": {"candidate_status": "needs_offer_capture",
                    "coverage_status": "needs_offer_capture",
                    "coverage_lineup": 0.833},
             "20": comp_ok()}
    st = CurriculumState(state="active_mixed", active_comp="25",
                         order=["25", "20"], comp_decisions=1000.0)
    st.plan(comps, allow_feasible_seed=True)
    assert st.active_comp == "20"
    assert st.state == "replay_ready"
    assert st.comp_decisions == 0.0
    assert any(h.get("event") == "active_invalidated" for h in st.history)


# ══════════════════════════════════════════════════════════════════════
# B15 V6 F2：run_comp_curriculum 在数据门 pass 时 activate，失败不激活
# ══════════════════════════════════════════════════════════════════════
def _load_run_comp_module():
    import importlib.util
    import os
    import sys
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(root, "scripts", "run_comp_curriculum.py")
    spec = importlib.util.spec_from_file_location("b15_run_comp_mod", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _ready_state():
    comps = {"20": comp_ok()}
    st = CurriculumState(state="replay_ready", active_comp="20",
                         order=["20"])
    st.active_checkpoint = "ck_sha"
    st.active_spec_sha = "spec_sha"
    st.active_seed_base = 730000
    resolved = {"status": "ready", "active_comp": "20",
                "gate_preview": {"data": {"status": "pass"}}}
    return st, comps, resolved


def test_run_comp_activates_when_data_gate_passes():
    mod = _load_run_comp_module()
    st, comps, resolved = _ready_state()
    ok, why = mod._activate_ready(st, resolved, comps)
    assert ok, why
    assert st.state == "active_bootstrap"
    assert st.active_comp == "20"
    assert st.active_checkpoint == "ck_sha"
    assert st.active_spec_sha == "spec_sha"
    assert st.active_seed_base == 730000
    assert resolved["state"] == "active_bootstrap"
    assert resolved["activation"]["checkpoint"] == "ck_sha"
    # 训练入口接受的状态集合必须包含它
    assert st.state in ("active_bootstrap", "active_mixed",
                        "active_free_consolidate")


def test_run_comp_does_not_activate_when_gate_fails():
    mod = _load_run_comp_module()
    st, comps, resolved = _ready_state()
    resolved["gate_preview"]["data"]["status"] = "insufficient"
    ok, why = mod._activate_ready(st, resolved, comps)
    assert not ok and "data_gate" in why
    assert st.state == "replay_ready"        # 失败不得 activate
    assert resolved.get("activated") is not True


def test_run_comp_does_not_activate_ineligible_comp():
    mod = _load_run_comp_module()
    st, comps, resolved = _ready_state()
    comps["20"] = dict(comps["20"], candidate_status="needs_capture")
    ok, why = mod._activate_ready(st, resolved, comps)
    assert not ok and "ValueError" in why
    assert st.state == "replay_ready"
    assert st.active_comp == "20"
