"""target_reward 纯函数单测：M/S/G/F、早死/截断/堆卡/hand/跨 comp/重归一。"""

from __future__ import annotations

import inspect
import math

import pytest

from hsbg.az.train.target_reward import (
    DEFAULT_CAP,
    DEFAULT_LAMBDA,
    MatchReward,
    TargetRewardConfig,
    apply_target_reward,
    growth_factor,
    lineup_match,
    match_reward,
    offline_recompute,
    strength_floor,
    survival_factor,
    validate_config,
)

COMP = {
    "name": "测试-野兽", "grade": "A",
    "keep": [101, 102, 103, 104, 105],
    "econ": [],
    "amplifiers": [101, 102],
    "loops": [{"buy": [101, 102, 103]}],
    "beneficiary": {"kind": "race", "value": "BEAST", "min_count": 2},
}
COMP_NO_LOOP = dict(COMP, loops=[], amplifiers=[])
COMP_OTHER = {
    "name": "另一套", "grade": "S",
    "keep": [301, 302], "econ": [], "amplifiers": [],
    "loops": [], "beneficiary": {"kind": "race", "value": "DRAGON", "min_count": 2},
}


class Spec:
    def __init__(self, races=None, mech=None, names=None):
        self.races = dict(races or {})
        self.mech = dict(mech or {})
        self.name_codes = dict(names or {})

    def races_of(self, code):
        return list(self.races.get(int(code), []))

    def mech_of(self, code):
        return list(self.mech.get(int(code), []))


SPEC = Spec(races={101: ["BEAST"], 102: ["BEAST"], 103: ["BEAST"],
                   104: ["BEAST"], 105: ["BEAST"], 301: ["DRAGON"],
                   302: ["DRAGON"]},
            names={"甲": [101]})


def test_lineup_match_full_core_and_amp():
    m = lineup_match([101, 102, 103, 104, 105], COMP, spec=SPEC)
    assert m.h == 5 and m.a == 2 and m.b == 5
    assert m.c_core == 1.0 and m.c_amp == 1.0 and m.c_ben == 1.0
    assert m.engage == 1.0
    assert m.weights == {"core": 0.50, "ben": 0.20, "amp": 0.15, "loop": 0.15}
    assert abs(m.M - 1.0) < 1e-12


def test_lineup_match_engage_zero_without_core():
    m = lineup_match([103], COMP, spec=SPEC)   # 103 是 keep 但不在 board? 在 keep -> h=1
    assert m.h == 1 and m.M > 0.0
    m2 = lineup_match([301], COMP, spec=SPEC)  # 完全无关的卡
    assert m2.h == 0 and m2.M == 0.0


def test_loop_empty_renormalized_weights_sum_one():
    m = lineup_match([101, 102, 103], COMP_NO_LOOP, spec=SPEC)
    assert m.c_loop_denom == 0 and m.c_loop == 0.0
    assert m.weights == {"core": 0.60, "ben": 0.25, "amp": 0.15, "loop": 0.0}
    assert abs(sum(m.weights.values()) - 1.0) < 1e-12


def test_hand_is_never_counted():
    # API 只接受 board_codes；hand 参数刻意不存在
    params = set(inspect.signature(lineup_match).parameters)
    assert "hand_codes" not in params and "hand" not in params
    m_board = lineup_match([101, 102, 103], COMP, spec=SPEC)
    m_hand_only = lineup_match([], COMP, spec=SPEC)
    assert m_hand_only.M == 0.0 and m_board.M > 0.0


def test_survival_factor_early_death_and_truncated():
    assert survival_factor(health=10, turn_terminal=15, truncated=False) == 1.0
    s5 = survival_factor(health=30, turn_terminal=5, truncated=False)
    assert abs(s5 - (5 / 15) ** 1.5) < 1e-12
    assert survival_factor(health=10, turn_terminal=15, truncated=True) == 0.0
    assert survival_factor(health=0, turn_terminal=3, truncated=False) < 0.1


def test_growth_and_strength_floor():
    g, missing = growth_factor(100.0, 400.0)
    assert not missing and g > 1.0 and g <= 1.5
    g2, missing2 = growth_factor(None, 100.0)
    assert missing2 and g2 == 1.0
    f, miss = strength_floor(1000.0, 100.0)
    assert f == 1.0 and not miss
    f2, miss2 = strength_floor(50.0, 100.0)
    assert f2 == 0.5 and not miss2
    f3, miss3 = strength_floor(50.0, None)
    assert f3 == 1.0 and miss3


def test_match_reward_cap_and_lambda():
    r = match_reward(board_codes=[101, 102, 103, 104, 105], comp=COMP, spec=SPEC,
                     health=30, turn_terminal=15, truncated=False,
                     s8=100.0, s15=400.0, baseline_q10=10.0,
                     coef=0.4, cap=0.6)
    assert r["M"] == 1.0 and r["S"] == 1.0
    assert r["r_match"] <= DEFAULT_CAP
    r_hi = match_reward(board_codes=[101, 102, 103, 104, 105], comp=COMP, spec=SPEC,
                        health=30, turn_terminal=15, truncated=False,
                        s8=100.0, s15=400.0, baseline_q10=10.0,
                        coef=0.8, cap=0.6)
    assert abs(r_hi["r_match"] - 0.6) < 1e-12


def test_truncated_and_early_death_get_no_or_little_reward():
    r = match_reward(board_codes=[101, 102, 103, 104, 105], comp=COMP, spec=SPEC,
                     health=20, turn_terminal=15, truncated=True,
                     s8=1.0, s15=2.0, baseline_q10=1.0)
    assert r["r_match"] == 0.0 and r["S"] == 0.0
    r2 = match_reward(board_codes=[101, 102, 103, 104, 105], comp=COMP, spec=SPEC,
                      health=0, turn_terminal=5, truncated=False,
                      s8=1.0, s15=2.0, baseline_q10=1.0)
    assert r2["r_match"] < 0.1


def test_strength_floor_penalizes_low_stats():
    high = match_reward(board_codes=[101, 102, 103, 104, 105], comp=COMP, spec=SPEC,
                        health=30, turn_terminal=15, truncated=False,
                        s8=10.0, s15=500.0, baseline_q10=100.0)
    low = match_reward(board_codes=[101, 102, 103, 104, 105], comp=COMP, spec=SPEC,
                       health=30, turn_terminal=15, truncated=False,
                       s8=10.0, s15=50.0, baseline_q10=100.0)
    assert high["F"] == 1.0 and low["F"] == 0.5
    assert low["r_match"] < high["r_match"]


def test_non_finite_inputs_raise():
    with pytest.raises(ValueError):
        survival_factor(health=float("nan"), turn_terminal=12, truncated=False)
    with pytest.raises(ValueError):
        match_reward(board_codes=[101], comp=COMP, spec=SPEC,
                     health=30, turn_terminal=15, truncated=False,
                     s8=1.0, s15=float("inf"), baseline_q10=None)


def test_config_validation_limits():
    with pytest.raises(ValueError):
        validate_config(0.9, 0.6)
    with pytest.raises(ValueError):
        validate_config(0.4, 0.7)
    with pytest.raises(ValueError):
        validate_config(float("nan"), 0.6)
    with pytest.raises(ValueError):
        TargetRewardConfig(coef=0.4, comp="").validate()
    assert TargetRewardConfig(coef=0.0).validate().enabled is False
    assert TargetRewardConfig(coef=0.4, comp="25").validate().enabled is True


def test_cross_comp_is_not_best_of_25():
    a = match_reward(board_codes=[301, 302], comp=COMP, spec=SPEC,
                     health=30, turn_terminal=15, truncated=False,
                     s8=10.0, s15=20.0, baseline_q10=1.0)
    b = match_reward(board_codes=[301, 302], comp=COMP_OTHER, spec=SPEC,
                     health=30, turn_terminal=15, truncated=False,
                     s8=10.0, s15=20.0, baseline_q10=1.0)
    assert a["M"] == 0.0 and b["M"] > 0.0
    # 用另一套的 board 复算 active comp 的 r_match：必须对不上
    rep = offline_recompute(b, board_codes=[301, 302], comp=COMP, spec=SPEC,
                            health=30, turn_terminal=15, truncated=False,
                            s8=10.0, s15=20.0, baseline_q10=1.0)
    assert rep["ok"] is False


def test_offline_recompute_identical_components():
    comps = match_reward(board_codes=[101, 102, 103], comp=COMP, spec=SPEC,
                         health=30, turn_terminal=15, truncated=False,
                         s8=10.0, s15=200.0, baseline_q10=100.0)
    rep = offline_recompute(comps, board_codes=[101, 102, 103], comp=COMP,
                            spec=SPEC, health=30, turn_terminal=15,
                            truncated=False, s8=10.0, s15=200.0,
                            baseline_q10=100.0)
    assert rep["ok"] is True
    assert max(rep["diffs"].values()) < 1e-12


def test_apply_reward_only_last_frame():
    recs = [{"reward": 0.0}, {"reward": 0.5}]
    res = apply_target_reward(recs, board_codes=[101, 102, 103], comp=COMP,
                              spec=SPEC, health=30, turn_terminal=15,
                              truncated=False, s8=10.0, s15=200.0,
                              baseline_q10=1.0, coef=0.4)
    assert res is not None and res["r_match"] > 0.0
    assert recs[0]["reward"] == 0.0
    assert abs(recs[-1]["reward"] - (0.5 + res["r_match"])) < 1e-12
    assert recs[-1]["reward_components"]["r_match"] == res["r_match"]
    # 默认关闭：不改任何 record、不构造对象
    recs2 = [{"reward": 0.0}]
    assert apply_target_reward(recs2, board_codes=[101], comp=COMP, spec=SPEC,
                               health=30, turn_terminal=15, truncated=False,
                               coef=0.0) is None
    assert recs2[0]["reward"] == 0.0


def test_duplicate_codes_do_not_inflate_core_or_amp():
    """B15 第五轮 blocking：h/a/l 必须是 code 集合，不能按重复张数计分。"""
    dup = lineup_match([101, 101, 101, 101, 101], COMP, spec=SPEC)
    one = lineup_match([101], COMP, spec=SPEC)
    assert dup.h == 1 == one.h
    assert dup.pool == 1
    assert dup.c_core == one.c_core == pytest.approx(0.2)
    # 放大器同理：两张同卡只算 1
    dup_amp = lineup_match([101, 102, 101, 102], COMP, spec=SPEC)
    assert dup_amp.a == 2 and dup_amp.c_amp == pytest.approx(1.0)
    single_amp = lineup_match([101, 101], COMP, spec=SPEC)
    assert single_amp.a == 1 and single_amp.c_amp == pytest.approx(0.5)
