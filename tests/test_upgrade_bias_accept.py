"""A 项（soft 升本 bias）验收单测：A1/A2/A7/A8 纯函数 + A3–A6 报告逻辑。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from hsbg.az.train.upgrade_action_bias import (
    TempoCurve,
    UpgradeActionBias,
    UpgradeBiasConfig,
    clamp_total_bias,
    upgrade_bias_value,
)
from scripts.b15_upgrade_accept import (
    accept_report,
    bootstrap_mean_ci,
    paired_delta_ci,
    wilson_interval,
)


def _features(*, turn=8, tier=2, health=30.0, gold=10.0, upgrade_cost=6.0,
              board=(12, 12, 12, 12), board_len=4):
    from hsbg.env.obs_std import (
        GLOBAL_FIELD_INDEX,
        MINION_ATK,
        MINION_F,
        MINION_HP,
        MINION_PRESENT,
        OBS_FLOATS,
        SLICE_BOARD,
    )
    f = np.zeros(OBS_FLOATS, np.float32)
    f[int(GLOBAL_FIELD_INDEX["turn"])] = float(turn) / 20.0
    f[int(GLOBAL_FIELD_INDEX["tier"])] = float(tier) / 6.0
    f[int(GLOBAL_FIELD_INDEX["health"])] = float(health) / 40.0
    f[int(GLOBAL_FIELD_INDEX["gold"])] = float(gold) / 10.0
    f[int(GLOBAL_FIELD_INDEX["upgrade_price"])] = float(upgrade_cost) / 10.0
    for i in range(min(int(board_len), len(board))):
        off = int(SLICE_BOARD.start) + i * int(MINION_F)
        f[off + int(MINION_PRESENT)] = 1.0
        f[off + int(MINION_ATK)] = float(board[i])
        f[off + int(MINION_HP)] = float(board[i])
    return f


def _mask(upgrade_legal=True):
    from hsbg.env.action_space_std import A_UPGRADE, N_ACTIONS
    m = np.zeros(N_ACTIONS, bool)
    m[0] = True
    m[int(A_UPGRADE)] = bool(upgrade_legal)
    return m


def _curve():
    bins = {}
    for t in range(1, 16):
        for tier in range(1, 7):
            bins[f"{t}:{tier}"] = {"q50": 100.0, "n": 40}
    return TempoCurve(bins=bins, n_games=40, min_games=30, split="train")


def test_a1_w0_is_bitwise_identity_and_no_side_effects():
    cfg = UpgradeBiasConfig(w=0.0, tempo_curve="x.json").validate()
    bias = UpgradeActionBias(cfg, tempo_curve=_curve())
    assert bias.enabled is False
    f = _features()
    m = _mask()
    res = bias.bias(f, np.zeros(124, np.int64), m, game_id=1, seat=0,
                    turn=8, health=30.0, gold=10.0, upgrade_cost=6.0,
                    damage=0.0)
    assert res.bias is None and res.reason == "disabled"
    assert bias.calls == 0
    np.testing.assert_array_equal(m, _mask())      # mask 一位未改


def test_a2_bias_changes_prior_not_mask():
    cfg = UpgradeBiasConfig(w=0.5, tempo_curve="x.json").validate()
    bias = UpgradeActionBias(cfg, tempo_curve=_curve())
    assert bias.enabled is True
    f = _features()
    m = _mask()
    m_before = m.copy()
    res = bias.bias(f, np.zeros(124, np.int64), m, game_id=1, seat=0,
                    turn=8, health=30.0, gold=10.0, upgrade_cost=6.0,
                    damage=0.0)
    np.testing.assert_array_equal(m, m_before)
    assert res.bias is not None
    assert float(res.bias[3]) > 0.0
    # 只有 Upgrade 位非零（bias 只改先验，不屏蔽任何动作）
    nz = np.flatnonzero(res.bias)
    assert list(nz) == [3]


def test_a7_guard_failure_zero_bias():
    cfg = UpgradeBiasConfig(w=0.5, tempo_curve="x.json").validate()
    # 血量低于 floor -> H=0 -> b=0
    b, reason, comps = upgrade_bias_value(
        w=0.5, b_max=cfg.b_max, health=10.0, gold=20.0, cost=5.0,
        turn=8, tier=2, board_len=4, tempo_ratio=1.0, damage=0.0, cfg=cfg)
    assert b == 0.0 and reason == "zero_factor"
    assert comps["H"] == 0.0
    # guard 不通过时组件整体返回 0（不是负 bias / 不是 NaN）
    bias = UpgradeActionBias(cfg, tempo_curve=_curve())
    res = bias.bias(_features(health=5.0), np.zeros(124, np.int64), _mask(),
                    game_id=2, seat=0, turn=8, health=5.0, gold=10.0,
                    upgrade_cost=6.0, damage=0.0)
    assert res.b == 0.0
    assert float(np.abs(np.asarray(res.bias)).max()) == 0.0


def test_a7_cap_and_single_action():
    bias = UpgradeActionBias(
        UpgradeBiasConfig(w=0.5, tempo_curve="x.json").validate(),
        tempo_curve=_curve())
    res = bias.bias(_features(), np.zeros(124, np.int64), _mask(),
                    game_id=3, seat=0, turn=8, health=30.0, gold=20.0,
                    upgrade_cost=6.0, damage=0.0)
    assert res.bias is not None and res.b > 0.0, res.reason
    capped = clamp_total_bias(res.bias, cap=2.0)
    assert float(np.abs(capped).max()) <= 2.0 + 1e-6
    # 每回合真实升级 <=1 由执行侧保证；这里断言组件不会返回两次动作位
    assert int((res.bias > 0).sum()) == 1


def test_a8_env_w0_and_no_synthetic_upgrade():
    from hsbg.az.train.upgrade_action_bias import resolve_upgrade_bias_config
    cfg = resolve_upgrade_bias_config(env={"HSBRSIM_UPGRADE_BIAS_W": "0"})
    assert float(cfg.w) == 0.0
    assert UpgradeActionBias(cfg, tempo_curve=_curve()).enabled is False


def test_wilson_and_bootstrap_helpers():
    ci = wilson_interval(3, 10)
    assert ci is not None and 0.0 <= ci[0] <= ci[1] <= 1.0
    assert wilson_interval(0, 0) is None
    a = [0.0, 1.0, 2.0, 3.0]
    b = [1.0, 2.0, 3.0, 4.0]
    d = paired_delta_ci(a, b)
    assert d is not None and d["mean"] == pytest.approx(1.0)
    assert d["ci95"][0] <= d["mean"] <= d["ci95"][1]
    m = bootstrap_mean_ci([1, 2, 3, 4, 5])
    assert m is not None and m[0] <= 3.0 <= m[1]


def _panel(**kw):
    p = {
        "games": 320, "bot_only": True, "panel_free": True, "clean": True,
        "ban_hits": 0,
        "upgrades_per_game_mean": 0.93, "games_zero_upgrade_ratio": 0.20,
        "upgrades_per_game": [1] * 100 + [0] * 100 + [2] * 120,
        "tier_ge3_t12_ratio": 0.087, "tier_ge4_ratio": 0.05,
        "health_p50_t12": 25.0, "survive_t15_ratio": 0.55,
        "mean_rank": 4.2, "top4": 0.50,
    }
    p.update(kw)
    return p


def test_accept_report_pass_and_fail():
    base = _panel()
    arm = _panel(upgrades_per_game_mean=1.35, games_zero_upgrade_ratio=0.05,
                 upgrades_per_game=[2] * 200 + [1] * 120,
                 tier_ge3_t12_ratio=0.22, tier_ge4_ratio=0.10,
                 health_p50_t12=24.0, survive_t15_ratio=0.53,
                 mean_rank=4.4, top4=0.47)
    rep = accept_report(base, arm)
    assert rep["all_pass"], rep["failed"]
    bad = _panel(upgrades_per_game_mean=0.95, tier_ge3_t12_ratio=0.09,
                 mean_rank=5.0, top4=0.40)
    rep2 = accept_report(base, bad)
    assert not rep2["all_pass"]
    assert "A3_upgrade_gain" in rep2["failed"]
    assert "A6_mean_rank_diff" in rep2["failed"]


def test_accept_report_insufficient_when_panel_missing():
    base = {"games": 100}
    arm = {"games": 100}
    rep = accept_report(base, arm)
    assert rep["all_pass"] is False
    assert rep["insufficient"]
    assert "panel_evidence" in rep["insufficient"]


def test_accept_report_reads_ban_hits():
    base = _panel()
    arm = _panel(upgrades_per_game_mean=1.35, games_zero_upgrade_ratio=0.05,
                 upgrades_per_game=[2] * 200 + [1] * 120,
                 tier_ge3_t12_ratio=0.22, tier_ge4_ratio=0.10,
                 health_p50_t12=24.0, survive_t15_ratio=0.53,
                 mean_rank=4.4, top4=0.47)
    arm["ban_hits"] = 3
    rep = accept_report(base, arm)
    assert rep["checks"]["panel_evidence"]["detail"]["arm:ban_hits==0"] is False
    assert rep["checks"]["panel_evidence"]["status"] == "fail"
    assert "panel_evidence" in rep["failed"]
