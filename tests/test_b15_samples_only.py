"""B15 V6 F1：`--samples-only` 用现有 replay 重建 active comp 的 samples。

不重写 29 GB replay；只测小 fixture 的接线、manifest 绑定与 loader 可装载。
"""

from __future__ import annotations

import hashlib
import json
import os

import numpy as np
import pytest

from hsbg.az.train.target_samples import TargetSampleDataset
from hsbg.env.action_space_std import A_BUY, A_END, N_ACTIONS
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
from scripts.b15_build_comp_replay import write_samples_only

SPEC = {
    "version": 1,
    "source": "test",
    "amp_mech": {},
    "unresolved": {},
    "cards": {
        "101": {"id": "A_1", "name": "甲", "kind": "minion", "tier": 2,
                "races": ["BEAST"], "mech": [], "roles": ["keep"]},
    },
    "comps": {
        "01": {"name": "测试套", "grade": "A", "keep": [101], "econ": [],
               "amplifiers": [], "loops": [{"buy": [101]}],
               "beneficiary": {"kind": "race", "value": "BEAST",
                               "min_count": 1}},
    },
}


def _step(*, shop=(), board=(), gold=10.0, turn=6, action=A_END,
          mask_extra=(), state_hash="h0", step_id=0):
    f = np.zeros(OBS_FLOATS, np.float32)
    f[GLOBAL_FIELD_INDEX["turn"]] = float(turn) / 20.0
    f[GLOBAL_FIELD_INDEX["gold"]] = float(gold) / 10.0
    f[GLOBAL_FIELD_INDEX["tier"]] = 3.0 / 6.0
    f[GLOBAL_FIELD_INDEX["health"]] = 30.0 / 40.0
    c = np.zeros(OBS_CARDS, np.int64)
    m = np.zeros(N_ACTIONS, bool)
    for slot, code, cost, present, legal in shop:
        off = int(SLICE_SHOP.start) + slot * int(ITEM_F)
        if present:
            f[off + int(ITEM_PRESENT)] = 1.0
        f[off + int(ITEM_COST)] = float(cost)
        c[int(SLICE_CARD_SHOP.start) + slot] = int(code)
        m[int(A_BUY) + slot] = bool(legal)
    for a in mask_extra:
        m[int(a)] = True
    return {"features": f.tolist(), "cards": c.tolist(), "mask": m.tolist(),
            "action": int(action), "accepted": True, "step_id": int(step_id),
            "pre_state_hash": state_hash, "turn": int(turn),
            "phase": "recruit", "pre_visible": {"board": list(board)},
            "gold_before": float(gold), "gold_after": float(gold),
            "cost": 0.0}


def test_samples_only_rebuild_binds_manifest_and_loads(tmp_path):
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(SPEC), encoding="utf-8")
    step = _step(shop=[(0, 101, 3.0, True, True)], action=A_BUY,
                 mask_extra=[A_BUY])
    ep = {
        "episode_id": "ep:1", "group_id": "g:1", "split": "train",
        "engine_verified": True, "clean_verified": True, "ban_clean": True,
        "source": {"path": "captures.jsonl", "sha256": "s" * 64},
        "steps": [step],
    }
    replay = tmp_path / "replays.jsonl"
    replay.write_text(json.dumps(ep) + "\n", encoding="utf-8")
    replay_sha = hashlib.sha256(replay.read_bytes()).hexdigest()
    manifest = {
        "schema": "hsbg.comp_replay.v1",
        "replay_file": "replays.jsonl", "replay_sha256": replay_sha,
        "spec_path": str(spec_path), "spec_sha256": "x",
        "build_number": "37.0.2.256589",
        "ban_ids": ["BG36_MagicItem_414"],
        "version": {"rules_hash": "r", "catalog_hash": "c",
                    "layout_hash": "l", "runtime_baseline": "37.0.2.256589"},
        "comps": {"01": {"candidate_status": "feasible_seed",
                         "coverage_lineup": 1.0, "coverage_status": "feasible"}},
        "samples": {},
        "curriculum": {"state": "replay_ready", "active_comp": "01",
                       "order": ["01"]},
    }
    mp = tmp_path / "manifest.json"
    mp.write_text(json.dumps(manifest), encoding="utf-8")
    res = write_samples_only(str(mp), comp="01", out_dir=str(tmp_path),
                             spec_path=str(spec_path), quiet=True)
    sb = res["samples_block"]
    assert sb["comp"] == "01"
    assert sb["stats"]["n_samples_total"] >= 1
    assert res["replay_sha256"] == replay_sha
    m = json.loads(mp.read_text(encoding="utf-8"))
    assert m["samples"]["comp"] == "01"
    assert m["samples"]["file"] == sb["file"]
    assert m["samples"]["steps_file"] == sb["steps_file"]
    assert m["comps"]["01"]["samples_n_total"] == sb["stats"]["n_samples_total"]
    assert m["stats"]["samples_comp"] == "01"
    ds = TargetSampleDataset.from_manifest(str(mp))
    assert len(ds) >= 1
    assert ds.meta["provenance_verified"] is True
    # digest 必须真的带源 action / mask sha（F3 接线）
    dig = os.path.join(str(tmp_path), m["samples"]["steps_file"])
    first = json.loads(open(dig, encoding="utf-8").readline())
    for key in ("source_action", "mask_sha256", "features_sha256",
                "cards_sha256", "replay_sha256"):
        assert key in first


def test_samples_only_rejects_replay_sha_mismatch(tmp_path):
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(SPEC), encoding="utf-8")
    replay = tmp_path / "replays.jsonl"
    replay.write_text("{}\n", encoding="utf-8")
    manifest = {
        "replay_file": "replays.jsonl", "replay_sha256": "0" * 64,
        "spec_path": str(spec_path), "build_number": "37.0.2.256589",
        "ban_ids": ["BG36_MagicItem_414"],
        "version": {"rules_hash": "r", "catalog_hash": "c", "layout_hash": "l"},
        "comps": {"01": {"candidate_status": "feasible_seed",
                         "coverage_lineup": 1.0}},
        "samples": {},
    }
    mp = tmp_path / "manifest.json"
    mp.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="拒绝为被替换的 replay 生成样本"):
        write_samples_only(str(mp), comp="01", out_dir=str(tmp_path),
                           spec_path=str(spec_path), quiet=True)
