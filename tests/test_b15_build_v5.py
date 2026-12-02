"""build v2 集成：coverage → feasible_seed → curriculum → samples.jsonl（不跑引擎）。"""

from __future__ import annotations

import json
import os

import numpy as np
import pytest

from hsbg.az.train.version_lock import RUNTIME_BASELINE, layout_hash
from hsbg.env.action_space_std import A_BUY, A_END, N_ACTIONS
from hsbg.az.train.version_lock import version_lock_report
from hsbg.env.obs_std import (
    GLOBAL_FIELD_INDEX,
    ITEM_COST,
    ITEM_F,
    ITEM_PRESENT,
    OBS_CARDS,
    OBS_FLOATS,
    SLICE_CARD_SHOP,
    SLICE_SHOP,
)

def _require_engine_372() -> None:
    actual = version_lock_report()["actual_game_version"]
    if actual != RUNTIME_BASELINE:
        pytest.skip(
            f"引擎侧尚未到 {RUNTIME_BASELINE}（当前 {actual or '不可用'}）："
            f"build_version_block fail-closed 属预期中间态")


SPEC = {
    "version": "test",
    "cards": {
        101: {"id": "A_1", "name": "甲", "kind": "minion", "tier": 2,
              "races": ["BEAST"], "mech": []},
        102: {"id": "A_2", "name": "乙", "kind": "minion", "tier": 3,
              "races": ["BEAST"], "mech": []},
    },
    "comps": {
        "01": {"name": "测试-甲", "grade": "S", "keep": [101, 102],
               "econ": [], "amplifiers": [], "loops": [{"buy": [101, 102]}],
               "beneficiary": {"kind": "race", "value": "BEAST",
                               "min_count": 2}},
        "02": {"name": "测试-缺卡", "grade": "B", "keep": [101, 999],
               "econ": [], "amplifiers": [], "loops": [{"buy": [101, 999]}],
               "beneficiary": {"kind": "race", "value": "BEAST",
                               "min_count": 2}},
    },
}


def _step(*, action=A_END, turn=1, gold=10.0, step_id=0, shop=None,
          mask_extra=()):
    f = np.zeros(OBS_FLOATS, np.float32)
    f[GLOBAL_FIELD_INDEX["turn"]] = turn / 20.0
    f[GLOBAL_FIELD_INDEX["gold"]] = gold / 10.0
    f[GLOBAL_FIELD_INDEX["tier"]] = 3.0 / 6.0
    f[GLOBAL_FIELD_INDEX["health"]] = 30.0 / 40.0
    c = np.zeros(OBS_CARDS, np.int64)
    m = np.zeros(N_ACTIONS, bool)
    m[0] = True
    vis = {"board": [], "shop": [], "shop_cost": [], "gold": gold,
           "health": 30.0, "tier": 3.0, "turn": turn}
    for slot, code, cost, present, legal in (shop or []):
        off = int(SLICE_SHOP.start) + slot * int(ITEM_F)
        if present:
            f[off + int(ITEM_PRESENT)] = 1.0
        f[off + int(ITEM_COST)] = float(cost)
        c[int(SLICE_CARD_SHOP.start) + slot] = int(code)
        m[int(A_BUY) + slot] = bool(legal)
        if present and code > 0:
            vis["shop"].append(int(code))
            vis["shop_cost"].append(float(cost))
    for a in mask_extra:
        m[int(a)] = True
    gp = 10.0
    return {"features": f.tolist(), "cards": c.tolist(), "mask": m.tolist(),
            "action": int(action), "executed": True, "accepted": True,
            "step_id": int(step_id), "turn": int(turn),
            "phase": "recruit", "pre_state_hash": f"h{step_id}",
            "post_state_hash": f"p{step_id}", "state_json": "{}",
            "gold_before": gp, "gold_after": gp, "gold": gp, "cost": 0.0,
            "health": 30.0, "tier": 3.0, "visible": vis, "pre_visible": vis,
            "post_visible": dict(vis)}


def _episode():
    steps = [
        _step(action=A_BUY, step_id=0, turn=1, gold=10.0,
              shop=[(0, 101, 3.0, True, True)], mask_extra=[A_BUY]),
        _step(action=A_END, step_id=1, turn=2),
    ]
    # 第一步买 101：gold 10 -> 7, cost 3
    steps[0]["gold_after"] = 7.0
    steps[0]["gold"] = 7.0
    steps[0]["cost"] = 3.0
    return {
        "schema": "hsbg.comp_replay.v1",
        "episode_id": "ep-test-1", "run_id": "test",
        "original_game_id": "g1", "group_id": "test:g1",
        "seat": 0, "worker": 0, "split": "train",
        "quality_level": "executed_verified", "clean_verified": False,
        "card_encoding": "spec_code", "build_number": RUNTIME_BASELINE,
        "source": {"path": "", "sha256": "", "row": 0,
                   "extractor_version": "test",
                   "build_number": RUNTIME_BASELINE,
                   "layout_hash": layout_hash(),
                   "ban_ids": ["BG36_MagicItem_414"],
                   "original_split": "train"},
        "steps": steps,
        "terminated": True, "truncated": False, "rank": 3,
    }


def _coverage(path):
    cov = {
        "schema": "hsbg.observed_offer_coverage.v1",
        "replay": "capture.jsonl", "split": "train",
        "stats": {"n_train_episodes": 1},
        "channels": {"shop": {"verified": True}, "choice": {"verified": True},
                     "gold": {"verified": True}, "verified": True},
        "encoding": {"verified": True, "uncertain": False},
        "ban_clean": True, "coverage_lower_bound": True,
        "summary": {"feasible": ["01"], "needs_offer_capture": ["02"],
                    "spec_blocker": [], "missing_distinct_cards": 1},
        "comps": {
            "01": {"coverage_status": "feasible", "coverage_core": 1.0,
                   "coverage_lineup": 1.0, "coverage_plan": 1.0,
                   "coverage_lower_bound": True, "channels_verified": True,
                   "gold_verified": True, "encoding_verified": True,
                   "ban_clean": True,
                   "beneficiary": {"ok": True, "observed_count": 2,
                                   "need": 2},
                   "min_episodes_required_card": 1,
                   "n_episodes_with_target_offer": 1,
                   "n_episodes_with_owned": 0, "n_offer_take": 1,
                   "missing_required": [], "missing_plan_codes": [],
                   "score": 0.5, "n_train_episodes": 1,
                   "mean_core_tier": 2.5},
            "02": {"coverage_status": "needs_offer_capture",
                   "coverage_core": 0.5, "coverage_lineup": 0.5,
                   "coverage_plan": 0.5, "coverage_lower_bound": True,
                   "channels_verified": True, "gold_verified": True,
                   "encoding_verified": True, "ban_clean": True,
                   "beneficiary": {"ok": True, "observed_count": 1,
                                   "need": 2},
                   "min_episodes_required_card": 1,
                   "n_episodes_with_target_offer": 1,
                   "n_episodes_with_owned": 0, "n_offer_take": 1,
                   "missing_required": [{"code": 999, "tier": 5,
                                         "name": "缺卡", "id": "X_1",
                                         "channels": []}],
                   "missing_plan_codes": [999], "score": None,
                   "n_train_episodes": 1, "mean_core_tier": 4.0},
        },
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(cov, fh, ensure_ascii=False)


def test_build_v5_feasible_seed_curriculum_and_samples(tmp_path):
    _require_engine_372()
    from scripts.b15_build_comp_replay import build

    cap = tmp_path / "capture.jsonl"
    with open(cap, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(_episode(), ensure_ascii=False) + "\n")
    spec = tmp_path / "spec.json"
    with open(spec, "w", encoding="utf-8") as fh:
        json.dump(SPEC, fh, ensure_ascii=False)
    cov = tmp_path / "coverage.json"
    _coverage(str(cov))
    inv = tmp_path / "inventory.json"
    with open(inv, "w", encoding="utf-8") as fh:
        json.dump({"episodes": []}, fh)

    def _verify(ep, **_kw):
        n = len(ep.get("steps") or [])
        return {"ok": True, "verified_steps": n, "skipped_no_state": 0,
                "errors": []}

    out = tmp_path / "v5"
    res = build({"episodes": []}, str(spec), out_dir=str(out),
                ban_ids=["BG36_MagicItem_414"], strict_clean=True,
                no_synthetic=True, captures=[str(cap)],
                engine_verify=_verify, coverage_path=str(cov),
                samples_comp="01")
    m = res["manifest"]
    assert m["stats"]["episodes_captured"] == 1
    assert m["stats"]["engine_verified_episodes"] == 1
    comps = m["comps"]
    assert comps["01"]["candidate_status"] == "feasible_seed"
    assert comps["02"]["candidate_status"] == "needs_offer_capture"
    assert comps["01"]["coverage_status"] == "feasible"
    assert comps["02"]["missing_required"][0]["code"] == 999
    assert m["curriculum"]["active_comp"] == "01"
    assert m["curriculum"]["state"] in ("replay_ready", "active_bootstrap")
    assert m["stats"]["samples_total"] >= 1
    sm = m["samples"]
    assert sm["comp"] == "01"
    assert os.path.isfile(os.path.join(out, sm["file"]))
    assert os.path.isfile(os.path.join(out, sm["shard"]))
    # 样本：executed 标签必须等于记录动作（buy）
    rows = [json.loads(x) for x in open(os.path.join(out, sm["file"]),
                                        encoding="utf-8")]
    assert rows and all(r["label_kind"] == "executed" for r in rows)
    assert any(r["kind"] == "offer_take" and r["label_action"] == int(A_BUY)
               for r in rows)
    assert all(r["step_sha256"] for r in rows)


def test_build_v5_requires_ban_and_rejects_unverified(tmp_path):
    _require_engine_372()
    from scripts.b15_build_comp_replay import build
    with pytest.raises(ValueError):
        build({"episodes": []}, "data/comp_bias_current_25.json",
              out_dir=str(tmp_path / "x"), ban_ids=[], strict_clean=True,
              no_synthetic=True, captures=[])
    # 引擎验证失败 -> 整局拒绝（不把 invalid 静默放进 replays）
    cap = tmp_path / "capture.jsonl"
    with open(cap, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(_episode(), ensure_ascii=False) + "\n")
    spec = tmp_path / "spec.json"
    with open(spec, "w", encoding="utf-8") as fh:
        json.dump(SPEC, fh, ensure_ascii=False)

    def _bad(ep, **_kw):
        return {"ok": False, "verified_steps": 0, "skipped_no_state": 0,
                "errors": ["state_mismatch"]}

    res = build({"episodes": []}, str(spec), out_dir=str(tmp_path / "y"),
                ban_ids=["BG36_MagicItem_414"], strict_clean=True,
                no_synthetic=True, captures=[str(cap)], engine_verify=_bad)
    assert res["manifest"]["stats"]["episodes_captured"] == 0
    assert res["manifest"]["stats"]["rejected_capture"]
