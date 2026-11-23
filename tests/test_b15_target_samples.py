"""目标条件 replay 单测：五类样本 / 不伪造 / preference 隔离 / 权重 / 装载。"""

from __future__ import annotations

import json
import os

import numpy as np
import pytest

from hsbg.az.train.observed_offers import CardCatalog
from hsbg.az.train.target_samples import (
    EXECUTED_KINDS,
    KIND_ECON_GENERAL,
    KIND_LINEUP_FRAME,
    KIND_OFFER_PREFER,
    KIND_OFFER_TAKE,
    KIND_OWNED_HOLD,
    SAMPLE_SCHEMA,
    TargetSampleDataset,
    array_sha256,
    assert_no_preference,
    build_comp_samples,
    build_episode_samples,
    build_step_digest,
    episode_balanced_weights,
    pack_samples,
    preference_loss,
    sample_weight,
)
from hsbg.env.action_space_std import (
    A_BUY,
    A_CHOOSE,
    A_END,
    A_REFRESH,
    N_ACTIONS,
)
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

CATALOG = CardCatalog({
    101: {"id": "A_1", "name": "甲", "kind": "minion", "tier": 2,
          "races": ["BEAST"], "mech": []},
    102: {"id": "A_2", "name": "乙", "kind": "minion", "tier": 3,
          "races": ["BEAST"], "mech": []},
    301: {"id": "B_1", "name": "丁", "kind": "minion", "tier": 5,
          "races": ["DRAGON"], "mech": []},
})
COMP = {"name": "测试套", "grade": "A", "keep": [101, 102], "econ": [],
        "amplifiers": [], "loops": [{"buy": [101, 102]}],
        "beneficiary": {"kind": "race", "value": "BEAST", "min_count": 2}}
PROV = {"build_number": "37.0.2.256589", "rules_hash": "r", "catalog_hash": "c",
        "layout_hash": "l", "ban_ids": ["BG36_MagicItem_414"],
        "extractor_version": "test/v1"}
EP = {"episode_id": "ep:1", "group_id": "g:1", "split": "train",
      "source_path": "x.jsonl", "source_sha256": "s",
      "engine_verified": True, "clean_verified": True, "ban_clean": True}


def make_step(*, shop=(), board=(), gold=10.0, turn=6, action=A_END,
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
            "gold_before": float(gold), "gold_after": float(gold), "cost": 0.0}


def run(steps, **kw):
    return build_episode_samples(steps, COMP, CATALOG, comp_id="01",
                                 episode_meta=EP, provenance=PROV, **kw)


def test_offer_take_executed_label_is_recorded_action():
    st = make_step(shop=[(0, 101, 3.0, True, True)], action=A_BUY,
                   mask_extra=[A_BUY])
    res = run([st])
    s = res["samples"][0]
    assert s["kind"] == KIND_OFFER_TAKE
    assert s["label_kind"] == "executed"
    assert s["label_action"] == A_BUY          # 绝不改成「应该买的动作」
    assert s["target_code"] == 101
    assert s["channel"] == "shop"
    # 观测复制而不改写：features/cards/mask 与源 step 逐位相同
    assert np.array_equal(s["_features"], np.asarray(st["features"], np.float32))
    assert np.array_equal(s["_cards"].astype(np.int64),
                          np.asarray(st["cards"], np.int64))
    assert np.array_equal(np.asarray(s["_mask"], bool),
                          np.asarray(st["mask"], bool))


def test_offer_prefer_pair_and_only_with_affordable_legal_action():
    st = make_step(shop=[(0, 101, 3.0, True, True)], action=A_REFRESH,
                   mask_extra=[A_REFRESH, A_BUY])
    res = run([st])
    s = res["samples"][0]
    assert s["kind"] == KIND_OFFER_PREFER
    assert s["label_kind"] == "preference"
    assert s["preferred_action"] == A_BUY
    assert s["dispreferred_action"] == A_REFRESH
    assert s["margin"] == 0.5
    # 记录动作在真实 mask 内
    assert bool(np.asarray(st["mask"], bool)[A_REFRESH])


def test_unaffordable_offer_yields_no_positive_sample():
    st = make_step(shop=[(0, 101, 20.0, True, True)], gold=5.0,
                   action=A_REFRESH, mask_extra=[A_REFRESH, A_BUY])
    res = run([st])
    assert res["samples"] == []
    assert res["diag"]["offers_unaffordable"] == 1


def test_board_full_offer_yields_no_positive_sample():
    st = make_step(shop=[(0, 101, 3.0, True, False)], action=A_REFRESH,
                   mask_extra=[A_REFRESH])
    res = run([st])
    assert res["samples"] == []
    assert res["diag"]["offers_board_full"] == 1


def test_missed_endturn_is_negative_diagnostic():
    st = make_step(shop=[(0, 101, 3.0, True, True)], action=A_END,
                   mask_extra=[A_BUY])
    res = run([st])
    assert res["samples"] == []
    assert res["diag"]["offers_missed_endturn"] == 1


def test_sell_target_not_positive():
    st = make_step(board=[101], shop=[], action=16, mask_extra=[16], turn=8)
    res = run([st])
    assert res["samples"] == []
    assert res["diag"]["sell_target"] == 1


def test_owned_hold_and_lineup_frame():
    st = make_step(board=[101, 102], shop=[], action=A_END, turn=13)
    res = run([st])
    s = res["samples"][0]
    assert s["kind"] == KIND_LINEUP_FRAME
    st2 = make_step(board=[101], shop=[], action=A_END, turn=13)
    s2 = run([st2])["samples"][0]
    assert s2["kind"] == KIND_OWNED_HOLD


def test_missing_hash_and_low_quality_rejected():
    st = make_step(shop=[(0, 101, 3.0, True, True)], action=A_BUY,
                   mask_extra=[A_BUY], state_hash="")
    assert run([st])["samples"] == []
    ep_bad = dict(EP, engine_verified=False)
    res = build_episode_samples([st], COMP, CATALOG, comp_id="01",
                                episode_meta=ep_bad, provenance=PROV)
    assert res["samples"] == []
    assert res["diag"]["low_quality"] == 1


def test_weight_order_and_rarity_bounds():
    w_take = sample_weight(KIND_OFFER_TAKE, n_target_offer_steps=0, turn=8)
    w_frame = sample_weight(KIND_LINEUP_FRAME, n_target_offer_steps=0, turn=8)
    w_hold = sample_weight(KIND_OWNED_HOLD, n_target_offer_steps=0, turn=8)
    w_pref = sample_weight(KIND_OFFER_PREFER, n_target_offer_steps=0, turn=8)
    w_gen = sample_weight(KIND_ECON_GENERAL, n_target_offer_steps=0, turn=8)
    assert w_take > w_frame > w_hold > w_pref > w_gen
    w_many = sample_weight(KIND_OFFER_TAKE, n_target_offer_steps=500, turn=8)
    assert 0.45 <= w_many <= 1.0


def test_episode_balanced_weights_and_type_isolation(tmp_path):
    steps = [
        make_step(shop=[(0, 101, 3.0, True, True)], action=A_BUY,
                  mask_extra=[A_BUY], step_id=0),
        make_step(shop=[(0, 102, 3.0, True, True)], action=A_REFRESH,
                  mask_extra=[A_REFRESH, A_BUY], step_id=1),
    ]
    res = build_episode_samples(steps, COMP, CATALOG, comp_id="01",
                                episode_meta=EP, provenance=PROV)
    samples = res["samples"]
    assert len(samples) >= 2
    w = episode_balanced_weights(samples)
    assert abs(float(w.sum()) - 1.0) < 1e-9
    index, arrays = pack_samples(samples)
    sp = tmp_path / "samples.jsonl"
    with open(sp, "w", encoding="utf-8") as fh:
        for row in index:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    np.savez_compressed(tmp_path / "samples_shard.npz", **arrays)
    ds = TargetSampleDataset.from_files(str(sp), require_source=False)
    eb = ds.executed_batch()
    assert set(np.asarray(eb["label_kinds"], dtype=object)) == {"executed"}
    pb = ds.preference_batch()
    assert set(np.asarray(pb["label_kinds"], dtype=object)) == {"preference"}
    with pytest.raises(ValueError):
        assert_no_preference(pb)
    assert_no_preference(eb)          # executed 批次可以通过
    assert ds.summary()["n_executed"] >= 1


def test_preference_never_enters_hard_ce_via_replay_bc_loss():
    try:
        import torch  # noqa: F401
    except BaseException:  # noqa: BLE001 - 本机 CUDA 库缺失时跳过（Lead 机器上跑）
        pytest.skip("torch 不可用")
    from hsbg.az.train.comp_replay import replay_bc_loss
    batch = {"features": np.zeros((1, OBS_FLOATS), np.float32),
             "cards": np.zeros((1, OBS_CARDS), np.int64),
             "masks": np.ones((1, N_ACTIONS), bool),
             "actions": np.zeros(1, np.int64),
             "label_kinds": np.asarray(["preference"], dtype=object)}
    with pytest.raises(ValueError):
        replay_bc_loss(object(), batch)


def test_preference_loss_zero_when_margin_satisfied():
    logp = np.asarray([10.0, 11.0], np.float64)
    dis = np.asarray([0.0, 0.0], np.float64)
    loss = preference_loss(logp, dis, margin=0.5)
    assert float(loss) < 0.05
    loss_bad = preference_loss(np.asarray([0.0]), np.asarray([5.0]), margin=0.5)
    assert float(loss_bad) > 3.0


def test_dataset_rejects_tampered_pair(tmp_path):
    st = make_step(shop=[(0, 101, 3.0, True, True)], action=A_REFRESH,
                   mask_extra=[A_REFRESH, A_BUY])
    res = build_episode_samples([st], COMP, CATALOG, comp_id="01",
                                episode_meta=EP, provenance=PROV)
    index, arrays = pack_samples(res["samples"])
    for row in index:
        row["dispreferred_action"] = row["preferred_action"]   # 伪造偏好对
    sp = tmp_path / "samples.jsonl"
    with open(sp, "w", encoding="utf-8") as fh:
        for row in index:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    np.savez_compressed(tmp_path / "samples_shard.npz", **arrays)
    with pytest.raises(ValueError):
        TargetSampleDataset.from_files(str(sp), require_source=False)


def test_dataset_rejects_missing_provenance(tmp_path):
    st = make_step(shop=[(0, 101, 3.0, True, True)], action=A_BUY,
                   mask_extra=[A_BUY])
    res = build_episode_samples([st], COMP, CATALOG, comp_id="01",
                                episode_meta=EP, provenance=PROV)
    index, arrays = pack_samples(res["samples"])
    for row in index:
        row["step_sha256"] = ""
    sp = tmp_path / "samples.jsonl"
    with open(sp, "w", encoding="utf-8") as fh:
        for row in index:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    np.savez_compressed(tmp_path / "samples_shard.npz", **arrays)
    with pytest.raises(ValueError):
        TargetSampleDataset.from_files(str(sp), require_source=False)


def test_build_comp_samples_only_train_and_stats():
    ep = dict(EP, steps=[
        make_step(shop=[(0, 101, 3.0, True, True)], action=A_BUY,
                  mask_extra=[A_BUY])])
    ep_val = dict(ep, episode_id="ep:2", group_id="g:2", split="val")
    res = build_comp_samples([ep, ep_val], COMP, CATALOG, comp_id="01",
                             provenance=PROV, split="train")
    assert res["stats"]["n_offer_take"] == 1
    assert res["stats"]["n_episodes_with_target_offer"] == 1
    assert res["diag"]["episodes"] == 1
    assert all(s["split"] == "train" for s in res["samples"])


# ══════════════════════════════════════════════════════════════════════
# B15 V2 第五轮 blocking：provenance fail-closed + 50/30/20 配额
# ══════════════════════════════════════════════════════════════════════
def _write_pack(tmp_path, samples, name="samples"):
    index, arrays = pack_samples(samples)
    sp = tmp_path / f"{name}.jsonl"
    with open(sp, "w", encoding="utf-8") as fh:
        for row in index:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    np.savez_compressed(tmp_path / f"{name}_shard.npz", **arrays)
    return sp, index, arrays


def _write_digest(tmp_path, index, arrays, *, name="samples_steps.jsonl",
                  replay_sha="deadbeef" * 8):
    dig = tmp_path / name
    rows = build_step_digest(index, arrays, replay_sha256=replay_sha)
    with open(dig, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    return dig, rows


def test_dataset_rejects_executed_label_outside_mask(tmp_path):
    st = make_step(shop=[(0, 101, 3.0, True, True)], action=A_BUY,
                   mask_extra=[A_BUY])
    res = build_episode_samples([st], COMP, CATALOG, comp_id="01",
                                episode_meta=EP, provenance=PROV)
    sp, index, _arrays = _write_pack(tmp_path, res["samples"])
    # 把 executed 标签改成真实 mask 不允许的 EndTurn（保留原 sha/hash）
    index[0]["label_action"] = A_END
    with open(sp, "w", encoding="utf-8") as fh:
        for row in index:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    with pytest.raises(ValueError, match="不在 shard mask"):
        TargetSampleDataset.from_files(str(sp), require_source=False)


def test_dataset_rejects_preference_action_outside_mask(tmp_path):
    st = make_step(shop=[(0, 101, 3.0, True, True)], action=A_REFRESH,
                   mask_extra=[A_REFRESH, A_BUY])
    res = build_episode_samples([st], COMP, CATALOG, comp_id="01",
                                episode_meta=EP, provenance=PROV)
    sp, index, _arrays = _write_pack(tmp_path, res["samples"])
    index[0]["preferred_action"] = 200          # 不在 mask 内
    with open(sp, "w", encoding="utf-8") as fh:
        for row in index:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    with pytest.raises(ValueError, match="不在 shard mask"):
        TargetSampleDataset.from_files(str(sp), require_source=False)


def test_source_replay_recompute_positive_and_tamper_negative(tmp_path):
    step = make_step(shop=[(0, 101, 3.0, True, True)], action=A_BUY,
                     mask_extra=[A_BUY])
    res = build_episode_samples([step], COMP, CATALOG, comp_id="01",
                                episode_meta=EP, provenance=PROV)
    sp, _idx, _arr = _write_pack(tmp_path, res["samples"])
    replay = tmp_path / "replays.jsonl"
    ep = {"episode_id": "ep:1", "steps": [step]}
    replay.write_text(json.dumps(ep) + "\n", encoding="utf-8")
    ds = TargetSampleDataset.from_files(str(sp), source_replay=str(replay))
    assert ds.meta["provenance_verified"] is True
    # 篡改源 step -> step_sha256 不匹配，必须拒绝
    ep2 = {"episode_id": "ep:1",
           "steps": [dict(step, gold_before=999.0)]}
    replay.write_text(json.dumps(ep2) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="step_sha256 不匹配"):
        TargetSampleDataset.from_files(str(sp), source_replay=str(replay))


def test_step_digest_sidecar_and_missing_source_fail_closed(tmp_path):
    step = make_step(shop=[(0, 101, 3.0, True, True)], action=A_BUY,
                     mask_extra=[A_BUY])
    res = build_episode_samples([step], COMP, CATALOG, comp_id="01",
                                episode_meta=EP, provenance=PROV)
    sp, index, arrays = _write_pack(tmp_path, res["samples"])
    dig, _rows = _write_digest(tmp_path, index, arrays)
    ds = TargetSampleDataset.from_files(str(sp))    # 默认找 sidecar
    assert ds.meta["provenance_verified"] is True
    # 删除 sidecar 且未给源 replay -> fail-closed
    dig.unlink()
    with pytest.raises(ValueError, match="fail-closed"):
        TargetSampleDataset.from_files(str(sp))


def test_target_sampler_quotas_and_frame_auto_off():
    from hsbg.az.train.target_samples import TargetSampleSampler
    rows = ([{"comp": "01", "kind": KIND_OFFER_TAKE}] * 60
            + [{"comp": "01", "kind": KIND_OWNED_HOLD}] * 40
            + [{"comp": "01", "kind": KIND_OFFER_PREFER}] * 40
            + [{"comp": "01", "kind": KIND_ECON_GENERAL}] * 60)
    samp = TargetSampleSampler()
    q = samp.quotas(rows, 100, active_comp="01")
    assert q["n"] == 100
    assert q["by_kind"].get(KIND_LINEUP_FRAME, 0) == 0   # frame=0 自动关闭
    assert q["preference_frac"] <= 0.15 + 1e-9
    assert q["general_frac"] <= 0.30 + 1e-9
    assert q["frame_enabled"] is False
    # 全类都有的情况：prefer/general 仍受硬上限
    rows2 = rows + [{"comp": "01", "kind": KIND_LINEUP_FRAME}] * 50
    q2 = samp.quotas(rows2, 100, active_comp="01")
    assert q2["by_kind"].get(KIND_LINEUP_FRAME, 0) > 0
    assert q2["preference_frac"] <= 0.15 + 1e-9
    assert q2["general_frac"] <= 0.30 + 1e-9
    assert sum(q2["by_kind"].values()) == 100
    # sample() 分开返回 executed / preference
    out = samp.sample(rows2, np.random.default_rng(0), 64, active_comp="01")
    assert len(out["executed"]) + len(out["preference"]) == 64
    assert len(out["preference"]) <= int(64 * 0.15)


def test_target_dataset_from_manifest_binds_shas(tmp_path):
    import hashlib
    replay_sha = "deadbeef" * 8
    meta = dict(EP, source_sha256=replay_sha)
    step = make_step(shop=[(0, 101, 3.0, True, True)], action=A_BUY,
                     mask_extra=[A_BUY])
    res = build_episode_samples([step], COMP, CATALOG, comp_id="01",
                                episode_meta=meta, provenance=PROV)
    sp, index, arrays = _write_pack(tmp_path, res["samples"])
    dig, _rows = _write_digest(tmp_path, index, arrays,
                               replay_sha=replay_sha)
    shard = tmp_path / "samples_shard.npz"

    def _sha(p):
        return hashlib.sha256(open(p, "rb").read()).hexdigest()

    man = {
        "replay_sha256": replay_sha,
        "samples": {"file": sp.name, "shard": shard.name,
                    "sha256": _sha(sp), "shard_sha256": _sha(shard),
                    "steps_file": dig.name,
                    "steps_sha256": _sha(dig), "comp": "01"},
        "comps": {"01": {"candidate_status": "feasible_seed",
                         "coverage_lineup": 1.0}},
    }
    mp = tmp_path / "manifest.json"
    mp.write_text(json.dumps(man), encoding="utf-8")
    ds = TargetSampleDataset.from_manifest(str(mp))
    assert ds.meta["provenance_verified"] is True
    # 篡改 samples.jsonl -> sha 不匹配
    with open(sp, "a", encoding="utf-8") as fh:
        fh.write("\n")
    with pytest.raises(ValueError, match="sha256"):
        TargetSampleDataset.from_manifest(str(mp))


# ══════════════════════════════════════════════════════════════════════
# B15 V6 F3：digest 绑定源 action / mask sha，拒绝「同 mask 内换合法动作」
# ══════════════════════════════════════════════════════════════════════
def test_digest_rejects_legal_action_swap_same_mask(tmp_path):
    # 两个动作都在 mask 内：30 -> 31 仍是合法动作，但不是源 action
    step = make_step(action=30, mask_extra=[30, 31])
    res = build_episode_samples([step], COMP, CATALOG, comp_id="01",
                                episode_meta=EP, provenance=PROV)
    sp, index, arrays = _write_pack(tmp_path, res["samples"])
    dig, _rows = _write_digest(tmp_path, index, arrays)
    assert bool(arrays["masks"][0][31]) and bool(arrays["masks"][0][30])
    index[0]["label_action"] = 31          # 合法错标（仍在 mask 内）
    with open(sp, "w", encoding="utf-8") as fh:
        for row in index:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    with pytest.raises(ValueError, match="拒绝同 mask 内换动作"):
        TargetSampleDataset.from_files(str(sp))


def test_digest_rejects_source_sha_tamper(tmp_path):
    step = make_step(shop=[(0, 101, 3.0, True, True)], action=A_BUY,
                     mask_extra=[A_BUY])
    res = build_episode_samples([step], COMP, CATALOG, comp_id="01",
                                episode_meta=EP, provenance=PROV)
    sp, index, arrays = _write_pack(tmp_path, res["samples"])
    _write_digest(tmp_path, index, arrays)
    index[0]["source_sha256"] = "f" * 64   # 只改样本 source sha，不改 digest
    with open(sp, "w", encoding="utf-8") as fh:
        for row in index:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    with pytest.raises(ValueError, match="source_sha256"):
        TargetSampleDataset.from_files(str(sp))


def test_digest_rejects_tampered_shard_mask(tmp_path):
    step = make_step(shop=[(0, 101, 3.0, True, True)], action=A_BUY,
                     mask_extra=[A_BUY])
    res = build_episode_samples([step], COMP, CATALOG, comp_id="01",
                                episode_meta=EP, provenance=PROV)
    sp, index, arrays = _write_pack(tmp_path, res["samples"])
    _write_digest(tmp_path, index, arrays)
    arrays["masks"][0][200] = True         # 改 shard mask，digest 必须发现
    np.savez_compressed(tmp_path / "samples_shard.npz", **arrays)
    with pytest.raises(ValueError, match="mask 与 digest"):
        TargetSampleDataset.from_files(str(sp))


def test_digest_rejects_preference_swap_same_mask(tmp_path):
    # preference：记录动作 A_REFRESH=1，preferred 必须是目标槽的 Buy=8
    step = make_step(shop=[(0, 101, 3.0, True, True)], action=A_REFRESH,
                     mask_extra=[A_REFRESH, A_BUY])
    res = build_episode_samples([step], COMP, CATALOG, comp_id="01",
                                episode_meta=EP, provenance=PROV)
    sp, index, arrays = _write_pack(tmp_path, res["samples"])
    _write_digest(tmp_path, index, arrays)
    # 换成另一个仍合法、但不是 target 的动作（同一 mask 内）
    index[0]["preferred_action"] = 30
    arrays["masks"][0][30] = True
    with open(sp, "w", encoding="utf-8") as fh:
        for row in index:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    np.savez_compressed(tmp_path / "samples_shard.npz", **arrays)
    with pytest.raises(ValueError, match="preferred_action 与 digest"):
        TargetSampleDataset.from_files(str(sp))


def test_digest_rejects_manifest_replay_sha_mismatch(tmp_path):
    import hashlib
    replay_sha = "cafe" * 16
    meta = dict(EP, source_sha256=replay_sha)
    step = make_step(shop=[(0, 101, 3.0, True, True)], action=A_BUY,
                     mask_extra=[A_BUY])
    res = build_episode_samples([step], COMP, CATALOG, comp_id="01",
                                episode_meta=meta, provenance=PROV)
    sp, index, arrays = _write_pack(tmp_path, res["samples"])
    dig, _rows = _write_digest(tmp_path, index, arrays,
                               replay_sha="deadbeef" * 8)  # 与 manifest 不一致
    shard = tmp_path / "samples_shard.npz"

    def _sha(p):
        return hashlib.sha256(open(p, "rb").read()).hexdigest()

    man = {
        "replay_sha256": replay_sha,
        "samples": {"file": sp.name, "shard": shard.name,
                    "sha256": _sha(sp), "shard_sha256": _sha(shard),
                    "steps_file": dig.name, "steps_sha256": _sha(dig),
                    "comp": "01"},
        "comps": {"01": {"candidate_status": "feasible_seed",
                         "coverage_lineup": 1.0}},
    }
    mp = tmp_path / "manifest.json"
    mp.write_text(json.dumps(man), encoding="utf-8")
    with pytest.raises(ValueError, match="锁定 replay sha"):
        TargetSampleDataset.from_manifest(str(mp))
