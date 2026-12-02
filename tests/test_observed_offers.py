"""observed_offers 纯函数单测：槽位抽取 / 证据等级 / C1–C5 / coverage 判定。"""

from __future__ import annotations

import numpy as np
import pytest

from hsbg.az.train.observed_offers import (
    CHANNEL_CHOICE,
    CHANNEL_SHOP,
    LEVEL_AFFORDABLE,
    LEVEL_EXECUTED,
    LEVEL_OBSERVED,
    LEVEL_SELECTABLE,
    LEVEL_UNOBSERVED,
    CardCatalog,
    comp_coverage,
    comp_requirements,
    episode_offer_evidence,
    evidence_level,
    extract_slot_offers,
    parse_step,
    score_v2,
)
from hsbg.env.action_space_std import A_BUY, A_CHOOSE, A_END, A_SELL, N_ACTIONS
from hsbg.env.obs_std import (
    GLOBAL_FIELD_INDEX,
    ITEM_COST,
    ITEM_F,
    ITEM_PRESENT,
    OBS_CARDS,
    OBS_FLOATS,
    SLICE_CARD_CHOICES,
    SLICE_CARD_SHOP,
    SLICE_CHOICES,
    SLICE_SHOP,
)


def make_step(*, shop=(), choice=(), board=(), gold=10.0, turn=5, tier=3,
              health=30.0, action=A_END, mask_extra=(), accepted=True,
              pre_visible=None, state_hash="h0", step_id=0):
    """构造一步真实观测（features 3317 / cards 124 / mask 245）。"""
    f = np.zeros(OBS_FLOATS, np.float32)
    f[GLOBAL_FIELD_INDEX["turn"]] = float(turn) / 20.0
    f[GLOBAL_FIELD_INDEX["gold"]] = float(gold) / 10.0
    f[GLOBAL_FIELD_INDEX["tier"]] = float(tier) / 6.0
    f[GLOBAL_FIELD_INDEX["health"]] = float(health) / 40.0
    c = np.zeros(OBS_CARDS, np.int64)
    m = np.zeros(N_ACTIONS, bool)
    for slot, code, cost, present, legal in shop:
        off = int(SLICE_SHOP.start) + int(slot) * int(ITEM_F)
        if present:
            f[off + int(ITEM_PRESENT)] = 1.0
        f[off + int(ITEM_COST)] = float(cost)
        c[int(SLICE_CARD_SHOP.start) + int(slot)] = int(code)
        m[int(A_BUY) + int(slot)] = bool(legal)
    for slot, code, present, legal in choice:
        off = int(SLICE_CHOICES.start) + int(slot) * int(ITEM_F)
        if present:
            f[off + int(ITEM_PRESENT)] = 1.0
        c[int(SLICE_CARD_CHOICES.start) + int(slot)] = int(code)
        m[int(A_CHOOSE) + int(slot)] = bool(legal)
    for a in mask_extra:
        m[int(a)] = True
    if int(action) == int(A_BUY):
        m[int(A_BUY)] = True
    vis = {"board": list(board), "shop": [],
           "shop_cost": []}
    for slot, code, cost, present, legal in shop:
        if present and int(code) > 0:
            vis["shop"].append(int(code))
            vis["shop_cost"].append(float(cost))
    if pre_visible is not None:
        vis = dict(pre_visible)
    return {"features": f.tolist(), "cards": c.tolist(), "mask": m.tolist(),
            "action": int(action), "accepted": bool(accepted),
            "step_id": int(step_id), "pre_state_hash": state_hash,
            "pre_visible": vis,
            "gold_before": float(gold), "gold_after": float(gold),
            "cost": 0.0, "turn": int(turn), "phase": "recruit"}


CATALOG = CardCatalog({
    101: {"id": "A_1", "name": "甲", "kind": "minion", "tier": 2,
          "races": ["BEAST"], "mech": []},
    102: {"id": "A_2", "name": "乙", "kind": "minion", "tier": 3,
          "races": ["BEAST"], "mech": []},
    103: {"id": "A_3", "name": "丙", "kind": "minion", "tier": 4,
          "races": ["DEMON"], "mech": []},
    201: {"id": "A_1_G", "name": "甲(金)", "kind": "minion", "tier": 2,
          "races": ["BEAST"], "mech": []},
    301: {"id": "B_1", "name": "丁", "kind": "minion", "tier": 5,
          "races": ["DRAGON"], "mech": []},
})


def test_shop_and_choice_slots_extracted_with_cost():
    st = make_step(
        shop=[(0, 101, 3.0, True, True), (1, 0, 0.0, False, False)],
        choice=[(0, 102, True, True), (2, 0, False, False)])
    view = parse_step(st)
    assert view.ok, view.errors
    offers, stats = extract_slot_offers(view)
    shop = [o for o in offers if o.channel == CHANNEL_SHOP and o.present]
    choice = [o for o in offers if o.channel == CHANNEL_CHOICE and o.present]
    assert [(o.slot, o.code, o.cost, o.legal) for o in shop] == [(0, 101, 3.0, True)]
    assert [(o.slot, o.code, o.legal) for o in choice] == [(0, 102, True)]
    assert stats["shop_present"] == 1 and stats["choice_present"] == 1
    # present 但 code=0 不能当 offer（M3）
    st2 = make_step(shop=[(0, 0, 2.0, True, True)])
    _, stats2 = extract_slot_offers(parse_step(st2))
    assert stats2["shop_code_zero"] == 1


def test_evidence_levels():
    st = make_step(shop=[(0, 101, 3.0, True, True)])
    view = parse_step(st)
    off = [o for o in extract_slot_offers(view)[0] if o.present][0]
    assert evidence_level(off, gold=10.0) == LEVEL_AFFORDABLE
    assert evidence_level(off, gold=1.0) == LEVEL_SELECTABLE
    assert evidence_level(off, gold=10.0, action=A_BUY) == LEVEL_EXECUTED
    assert evidence_level(off, gold=10.0, action=A_END) == LEVEL_AFFORDABLE
    bad = make_step(shop=[(0, 101, 3.0, True, False)])
    off2 = [o for o in extract_slot_offers(parse_step(bad))[0] if o.present][0]
    assert evidence_level(off2, gold=10.0) == LEVEL_OBSERVED
    assert evidence_level(
        type(off)(channel=CHANNEL_SHOP, slot=0, code=0, present=False,
                  legal=False, cost=None, action=A_BUY),
        gold=10.0) == LEVEL_UNOBSERVED


def test_c1_violation_marks_shop_unverified():
    # 记录动作是 buy slot 0，但该槽 present=0 -> 通道映射不可信（fail-closed）
    st = make_step(shop=[(0, 0, 0.0, False, False)], action=A_BUY,
                   mask_extra=[A_BUY])
    ev = episode_offer_evidence([st])
    assert not ev["ok"]
    assert ev["flags"]["shop_unverified"] is True
    assert "shop_channel_unverified" in ev["errors"]


def test_c2_special_index_is_diagnostic_not_channel_failure():
    # Timewarp/Discover 的 reroll 选项：mask 合法但未打包进 SLICE_CHOICES
    st = make_step(choice=[(0, 101, True, True)], action=A_CHOOSE + 2,
                   mask_extra=[A_CHOOSE + 2])
    ev = episode_offer_evidence([st])
    assert ev["ok"], ev["errors"]
    assert ev["flags"]["choice_special_index_steps"] == 1
    assert ev["flags"]["choice_unverified"] is False
    # mask 不合法却记录成 executed -> 真实映射错误
    st2 = make_step(choice=[(0, 101, True, True)], action=A_CHOOSE,
                    mask_extra=[])
    st2["mask"][int(A_CHOOSE)] = 0
    ev2 = episode_offer_evidence([st2])
    assert not ev2["ok"]
    assert ev2["flags"]["choice_unverified"] is True


def test_c5_view_mismatch_rejects_episode():
    st = make_step(shop=[(0, 101, 3.0, True, True)])
    st["pre_visible"]["shop"] = []          # 同一观测两个视图不一致
    ev = episode_offer_evidence([st])
    assert not ev["ok"]
    assert "capture_view_mismatch" in ev["errors"]


def test_c3_gold_conservation_required_for_buy():
    st = make_step(shop=[(0, 101, 3.0, True, True)], action=A_BUY,
                   mask_extra=[A_BUY])
    st["gold_before"], st["gold_after"], st["cost"] = 10.0, 9.0, 3.0
    ev = episode_offer_evidence([st])
    assert not ev["ok"]
    assert ev["flags"]["gold_unverified"] is True


def test_empty_shop_is_legal_zero_offer():
    st = make_step(shop=[(0, 0, 0.0, False, False)])
    ev = episode_offer_evidence([st])
    assert ev["ok"]
    assert ev["n_offer_steps"] == 0


def test_require_provenance_flags_missing_hash():
    st = make_step(shop=[(0, 101, 3.0, True, True)], state_hash="")
    ev = episode_offer_evidence([st], require_provenance=True)
    assert ev["flags"]["missing_hash"] == 1


def _comp(**kw):
    base = {
        "name": "测试套", "grade": "A",
        "keep": [101, 102], "econ": [], "amplifiers": [101],
        "loops": [{"buy": [101, 102]}],
        "beneficiary": {"kind": "race", "value": "BEAST", "min_count": 2},
    }
    base.update(kw)
    return base


def _evidence(level=LEVEL_SELECTABLE, episodes=3):
    return {"A_1": {"level": level, "episodes": episodes, "executed": 1},
            "A_2": {"level": level, "episodes": episodes, "executed": 0}}


def test_comp_requirements_split_lineup_and_plan():
    comp = _comp(keep=[101, 102, 103], econ=[103],
                 loops=[{"buy": [101, 102, 301]}])
    req = comp_requirements(comp)
    assert req["keep_core"] == {101, 102}
    assert req["amps"] == {101}
    assert req["lineup"] == {101, 102}
    assert req["plan"] == {101, 102, 301}


def test_comp_coverage_feasible_and_missing():
    comp = _comp()
    cov = comp_coverage(comp, _evidence(), comp_id="01", catalog=CATALOG,
                        observed_codes=[101, 102],
                        channels_verified=True, encoding_verified=True,
                        ban_clean=True, gold_verified=True, tier_of={101: 2, 102: 3},
                        pool_ok={101: True, 102: True})
    assert cov["coverage_lineup"] == 1.0
    assert cov["coverage_status"] == "feasible"
    assert cov["candidate_status"] == "feasible_seed"
    assert cov["coverage_lower_bound"] is True
    assert cov["missing_required"] == []
    assert cov["beneficiary"]["ok"] is True

    cov2 = comp_coverage(comp, {"A_1": {"level": 2, "episodes": 2}},
                         comp_id="01", catalog=CATALOG,
                         observed_codes=[101],
                         channels_verified=True, encoding_verified=True,
                         ban_clean=True, gold_verified=True,
                         pool_ok={101: True, 102: True})
    assert cov2["coverage_lineup"] == 0.5
    assert cov2["coverage_status"] == "needs_offer_capture"
    assert [m["code"] for m in cov2["missing_required"]] == [102]


def test_coverage_needs_channels_verified():
    comp = _comp()
    cov = comp_coverage(comp, _evidence(), comp_id="01", catalog=CATALOG,
                        observed_codes=[101, 102], channels_verified=False,
                        encoding_verified=True, ban_clean=True,
                        pool_ok={101: True, 102: True})
    assert cov["coverage_status"] == "needs_offer_capture"


def test_spec_blocker_for_pool_or_ban():
    comp = _comp()
    cov = comp_coverage(comp, _evidence(), comp_id="01", catalog=CATALOG,
                        observed_codes=[101, 102], channels_verified=True,
                        encoding_verified=True, ban_clean=True,
                        pool_ok={101: True, 102: False})
    assert cov["coverage_status"] == "spec_blocker"
    assert any(b["reason"] == "not_in_pool" for b in cov["spec_blockers"])
    cov2 = comp_coverage(comp, _evidence(), comp_id="01", catalog=CATALOG,
                         observed_codes=[101, 102], channels_verified=True,
                         encoding_verified=True, ban_clean=True,
                         banned_ids=["A_1"], pool_ok={101: True, 102: True})
    assert cov2["coverage_status"] == "spec_blocker"
    assert any(b["reason"] == "banned" for b in cov2["spec_blockers"])


def test_canonical_golden_dedup():
    comp = _comp(keep=[101, 201], amplifiers=[], loops=[],
                 beneficiary={"kind": "card", "value": "甲", "min_count": 1})
    cov = comp_coverage(comp, {"A_1": {"level": 2, "episodes": 4}},
                        comp_id="01", catalog=CATALOG,
                        observed_codes=[201], channels_verified=True,
                        encoding_verified=True, ban_clean=True,
                        pool_ok={101: True, 201: True})
    assert cov["coverage_lineup"] == 1.0   # golden/base 同实体只算一张
    assert cov["beneficiary"]["ok"] is True


def test_score_v2_bounds_and_monotone():
    s1, parts = score_v2(n_executed_target=0, n_episodes_with_offer=0, n_train=320,
                         n_episodes_with_owned=0, mean_core_tier=6.0, n_core=7,
                         grade="B")
    s2, _ = score_v2(n_executed_target=50, n_episodes_with_offer=320, n_train=320,
                    n_episodes_with_owned=40, mean_core_tier=1.0, n_core=3,
                    grade="S")
    assert 0.0 <= s1 < s2 <= 1.0
    assert parts["A"] == 0.0 and parts["B"] == 0.0


def test_parse_step_rejects_bad_dimensions_and_mask():
    st = make_step()
    st["features"] = [0.0] * 10
    assert not parse_step(st).ok
    st2 = make_step()
    st2["mask"] = ["1"] * N_ACTIONS           # 字符串 mask 不能做真值转换
    view = parse_step(st2)
    assert not view.ok
