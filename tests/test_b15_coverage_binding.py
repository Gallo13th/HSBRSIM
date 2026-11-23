"""B15 V2 第五轮 blocking：coverage split/sha 绑定 + resplit canonical 等价。"""

from __future__ import annotations

import json

import pytest

from scripts.b15_build_comp_replay import _merge_coverage
from scripts.b15_replay_validate import _canonical_episode


def _comps():
    return {
        "25": {"comp": "25", "candidate_status": "feasible_seed",
               "score": 0.66, "encoding_uncertain": False},
        "20": {"comp": "20", "candidate_status": "feasible_seed",
               "score": 0.40, "encoding_uncertain": False},
    }


def _cov(**kw):
    c = {
        "schema": "hsbg.observed_offer_coverage.v1",
        "replay_sha256": "a" * 64,
        "split": "train",
        "stats": {"n_train_episodes": 253},
        "summary": {"needs_offer_capture": ["25"], "spec_blocker": []},
        "comps": {
            "25": {"coverage_status": "needs_offer_capture",
                   "coverage_lineup": 0.833,
                   "missing_required": [{"code": 456}],
                   "n_train_episodes": 253, "channels_verified": True,
                   "encoding_verified": True, "ban_clean": True},
            "20": {"coverage_status": "feasible", "coverage_lineup": 1.0,
                   "missing_required": [], "n_train_episodes": 253,
                   "channels_verified": True, "encoding_verified": True,
                   "ban_clean": True, "score": 0.51},
        },
    }
    c.update(kw)
    return c


def test_merge_coverage_downgrades_missing_to_needs_offer_capture():
    comps = _comps()
    block = _merge_coverage(comps, _cov(), replay_sha256="a" * 64,
                            expected_split="train",
                            expected_train_episodes=253)
    assert comps["25"]["candidate_status"] == "needs_offer_capture"
    assert comps["25"]["score"] is None          # 旧 strict/seed 分不能冒充可行
    assert comps["20"]["candidate_status"] == "feasible_seed"
    assert comps["20"]["coverage_score"] == 0.51
    assert block["n_train_episodes"] == 253


def test_merge_coverage_rejects_old_replay_sha():
    with pytest.raises(ValueError, match="coverage.replay_sha256"):
        _merge_coverage(_comps(), _cov(), replay_sha256="b" * 64)


def test_merge_coverage_rejects_non_train_split():
    with pytest.raises(ValueError, match="coverage.split"):
        _merge_coverage(_comps(), _cov(split="val"), replay_sha256="a" * 64)


def test_merge_coverage_rejects_train_episode_mismatch():
    with pytest.raises(ValueError, match="n_train_episodes"):
        _merge_coverage(_comps(), _cov(), replay_sha256="a" * 64,
                        expected_train_episodes=320)


def test_canonical_episode_ignores_split_only():
    ep = {"episode_id": "x", "split": "train", "steps": [1, 2],
          "source": {"path": "p", "original_split": "train"}}
    ep2 = dict(ep, split="test")
    ep2["source"] = dict(ep["source"])
    assert _canonical_episode(ep) == _canonical_episode(ep2)
    ep3 = dict(ep, split="test")
    ep3["steps"] = [1, 3]
    assert _canonical_episode(ep) != _canonical_episode(ep3)


def test_replay_content_binding_streams_and_detects_diff(tmp_path):
    from scripts.b15_replay_validate import _replay_content_binding
    a = tmp_path / "v4.jsonl"
    b = tmp_path / "v5.jsonl"
    ep1 = {"episode_id": "e1", "split": "train", "steps": [{"a": 1}]}
    ep2 = {"episode_id": "e2", "split": "train", "steps": [{"a": 2}]}
    a.write_text(json.dumps(ep1) + "\n" + json.dumps(ep2) + "\n",
                 encoding="utf-8")
    b.write_text(json.dumps(dict(ep1, split="val")) + "\n"
                 + json.dumps(dict(ep2, split="test")) + "\n",
                 encoding="utf-8")
    r = _replay_content_binding(str(a), str(b))
    assert r["equal"] is True and r["n_episodes"] == 2
    assert r["steps_b"]["e1"] == 1
    b.write_text(json.dumps(dict(ep1, split="val")) + "\n"
                 + json.dumps(dict(ep2, split="test", steps=[{"a": 3}])) + "\n",
                 encoding="utf-8")
    r2 = _replay_content_binding(str(a), str(b))
    assert r2["equal"] is False and r2["mismatches"]
