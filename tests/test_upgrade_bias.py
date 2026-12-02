"""B15 升本 soft bias 单测（设计 §11 的 w0 等价 / 公式 / guard / 配置优先级）。"""

from __future__ import annotations

import os
import sys
from types import SimpleNamespace

import numpy as np
from hsbg.az.train.common import OBS_CARDS, OBS_FLOATS  # noqa: E402
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from hsbg.az.train.upgrade_action_bias import (  # noqa: E402
    TempoCurve,
    UpgradeActionBias,
    UpgradeBiasConfig,
    aggregate_upgrade_bias,
    clamp_total_bias,
    resolve_upgrade_bias_config,
    upgrade_bias_value,
)
from hsbg.env.action_space_std import A_END, A_UPGRADE, N_ACTIONS  # noqa: E402
from hsbg.env.obs_std import (  # noqa: E402
    GLOBAL_FIELD_INDEX,
    GLOBAL_FIELD_SCALE,
    MINION_ATK,
    MINION_F,
    MINION_HP,
    MINION_PRESENT,
    SLICE_BOARD,
)


def _set_global(f: np.ndarray, name: str, value: float) -> None:
    f[int(GLOBAL_FIELD_INDEX[name])] = float(value) / float(
        GLOBAL_FIELD_SCALE.get(name, 1.0) or 1.0)


def _features(*, turn=6, tier=3, health=30, gold=20, upgrade_cost=7,
              board=((30, 30), (32, 32), (28, 28), (29, 29))) -> np.ndarray:
    f = np.zeros(OBS_FLOATS, dtype=np.float32)
    _set_global(f, "turn", turn)
    _set_global(f, "tier", tier)
    _set_global(f, "health", health)
    _set_global(f, "gold", gold)
    _set_global(f, "upgrade_price", upgrade_cost)
    base = int(SLICE_BOARD.start)
    for i, (atk, hp) in enumerate(list(board)[:7]):
        off = base + i * int(MINION_F)
        f[off + int(MINION_PRESENT)] = 1.0
        f[off + int(MINION_ATK)] = float(atk)
        f[off + int(MINION_HP)] = float(hp)
    return f


def _mask(upgrade=True, end=True) -> np.ndarray:
    m = np.zeros(N_ACTIONS, dtype=bool)
    m[int(A_END)] = bool(end)
    m[int(A_UPGRADE)] = bool(upgrade)
    return m


def _curve(n_games: int = 30, q50: float = 100.0) -> TempoCurve:
    return TempoCurve.fit([(f"g{i}", 6, 3, q50) for i in range(n_games)])


def _bias(**kw) -> UpgradeActionBias:
    cfg = UpgradeBiasConfig(w=0.5, **kw)
    return UpgradeActionBias(cfg, tempo_curve=_curve())


# ── 1. w=0 恒等 / 零 RNG ────────────────────────────────────────────────
def test_w0_identity_no_state_no_stats():
    b = UpgradeActionBias(UpgradeBiasConfig(w=0.0))
    assert b.enabled is False
    r = b.bias(_features(), np.zeros(124, np.int64), _mask())
    assert r.bias is None and r.reason == "disabled"
    assert b.stats() == {}
    # 不消耗 RNG、不碰 mask
    m = _mask()
    before = m.copy()
    b.bias(_features(), np.zeros(124, np.int64), m)
    assert np.array_equal(m, before)


# ── 2. 公式 / 输出形状 ──────────────────────────────────────────────────
def test_formula_and_output_shape():
    cfg = UpgradeBiasConfig(w=1.0, b_max=1.5, tempo_low=0.85, tempo_full=1.10)
    # tier=2 -> next=3, target=5；turn=5 -> D=0.5；H=E=T=1 -> b=0.5
    b, reason, comps = upgrade_bias_value(
        w=1.0, b_max=1.5, health=30, gold=20, cost=7, turn=5, tier=2,
        board_len=4, tempo_ratio=1.10, damage=0.0, cfg=cfg)
    assert reason == "applied"
    assert b == pytest.approx(0.5)
    assert comps["H"] == 1.0 and comps["E"] == 1.0 and comps["T"] == 1.0
    # b_max 封顶
    b2, _, _ = upgrade_bias_value(
        w=100.0, b_max=1.5, health=30, gold=20, cost=7, turn=5, tier=2,
        board_len=4, tempo_ratio=1.10, damage=0.0, cfg=cfg)
    assert b2 == pytest.approx(1.5)
    comp = _bias()
    r = comp.bias(_features(), np.zeros(124, np.int64), _mask(), game_id=1, seat=0,
                  damage=0.0)
    assert r.reason == "applied" and r.b == pytest.approx(0.125)
    assert r.bias.shape == (N_ACTIONS,)
    assert r.bias[int(A_UPGRADE)] == pytest.approx(0.125)
    assert np.count_nonzero(r.bias) == 1
    # 入参 mask 未被改写
    m = _mask()
    comp.bias(_features(), np.zeros(124, np.int64), m, game_id=2, seat=0)
    assert np.array_equal(m, _mask())


# ── 3. guard 逐项 ──────────────────────────────────────────────────────
def test_guards_each_reason():
    comp = _bias()
    c = np.zeros(124, np.int64)
    cases = [
        ("upgrade_illegal", _features(), _mask(upgrade=False)),
        ("tier_cap", _features(tier=5), _mask()),
        ("turn_window", _features(turn=1), _mask()),
        ("low_health", _features(health=18), _mask()),
        ("reserve_gold", _features(gold=9, upgrade_cost=7), _mask()),
        ("thin_board", _features(board=((1, 1),)), _mask()),
    ]
    for i, (want, f, m) in enumerate(cases):
        r = comp.bias(f, c, m, game_id=10 + i, seat=0)
        assert r.reason == want, (want, r.reason)


def test_zero_cost_upgrade_allowed():
    comp = _bias()
    r = comp.bias(_features(gold=5, upgrade_cost=0), np.zeros(124, np.int64),
                  _mask(), game_id=3, seat=0, damage=0.0)
    assert r.reason == "applied"
    assert r.b > 0.0


def test_nan_and_bad_shapes():
    comp = _bias()
    r = comp.bias(np.zeros(10, np.float32), np.zeros(124, np.int64), _mask(),
                  game_id=4, seat=0)
    assert r.reason == "bad_features"
    r = comp.bias(_features(), np.zeros(124, np.int64), np.zeros(10, bool),
                  game_id=5, seat=0)
    assert r.reason == "bad_mask"


def test_tempo_missing_and_damage_stop():
    cfg = UpgradeBiasConfig(w=0.5)
    comp = UpgradeActionBias(cfg, tempo_curve=None)
    r = comp.bias(_features(), np.zeros(124, np.int64), _mask(),
                  game_id=6, seat=0, damage=0.0)
    assert r.reason == "missing_tempo_curve"
    comp2 = _bias()
    r = comp2.bias(_features(), np.zeros(124, np.int64), _mask(),
                   game_id=7, seat=0, damage=8.0)
    assert r.reason == "damage_stop"
    # 曲线存在但当前 turn/tier 无 bin
    r = comp2.bias(_features(turn=9, tier=4), np.zeros(124, np.int64), _mask(),
                   game_id=8, seat=0, damage=0.0)
    assert r.reason == "missing_tempo_bin"


def test_missing_history_only_blocks_after_t2():
    comp = _bias()
    r = comp.bias(_features(turn=2, tier=2), np.zeros(124, np.int64), _mask(),
                  game_id=9, seat=0)
    # turn=2 无历史允许（damage=0），但 curve 只有 5:3 bin -> missing_tempo_bin
    assert r.reason == "missing_tempo_bin"
    r2 = comp.bias(_features(turn=6, tier=3), np.zeros(124, np.int64), _mask(),
                   game_id=9, seat=0)
    assert r2.reason == "applied"          # 同 key 有 turn=2 历史
    comp2 = _bias()
    r3 = comp2.bias(_features(turn=6, tier=3), np.zeros(124, np.int64),
                    _mask(), game_id=11, seat=0)
    assert r3.reason == "missing_history"


def test_pending_choice_blocks():
    comp = _bias()
    c = np.zeros(124, np.int64)
    from hsbg.env.obs_std import SLICE_CARD_CHOICES
    c[SLICE_CARD_CHOICES.start] = 42
    r = comp.bias(_features(), c, _mask(), game_id=12, seat=0)
    assert r.reason == "pending_choice"


def test_max_tier_does_not_touch_mask_or_natural_six():
    comp = _bias(max_tier=5)
    m = _mask()
    before = m.copy()
    r = comp.bias(_features(tier=5), np.zeros(124, np.int64), m,
                  game_id=13, seat=0)
    assert r.reason == "tier_cap" and np.array_equal(m, before)
    assert np.count_nonzero(r.bias) == 0


# ── 4. 每回合真实执行限流 / 按座隔离 ────────────────────────────────────
def test_turn_quota_counts_executed_only_and_seat_isolation():
    comp = _bias()
    f = _features()
    c = np.zeros(124, np.int64)
    # 第一次 bias 调用不消耗配额
    assert comp.bias(f, c, _mask(), game_id=20, seat=0,
                     damage=0.0).reason == "applied"
    assert comp.bias(f, c, _mask(), game_id=20, seat=0,
                     damage=0.0).reason == "applied"
    # 真实执行一次升级后，本回合 quota 生效
    comp.note_action(int(A_UPGRADE), game_id=20, seat=0, turn=6)
    assert comp.bias(f, c, _mask(), game_id=20, seat=0,
                     damage=0.0).reason == "turn_quota"
    # 另一座不受影响
    assert comp.bias(f, c, _mask(), game_id=20, seat=1,
                     damage=0.0).reason == "applied"


# ── 5. 配置优先级：CLI 显式 0 > env；env 生效；非法值 fail-fast ─────────
def test_config_precedence():
    env = {"HSBRSIM_UPGRADE_BIAS_W": "0.25",
           "HSBRSIM_UPGRADE_BIAS_LATE_TURN": "14"}
    cfg = resolve_upgrade_bias_config(None, env=env)
    assert cfg.w == pytest.approx(0.25) and cfg.late_turn == 14
    # 显式 0 压过 env
    cfg0 = resolve_upgrade_bias_config(
        SimpleNamespace(upgrade_bias_w=0.0), env=env)
    assert cfg0.w == 0.0
    # 配置对象 None 字段不压 env
    cfg2 = resolve_upgrade_bias_config(
        SimpleNamespace(upgrade_bias_w=None), env=env)
    assert cfg2.w == pytest.approx(0.25)
    with pytest.raises(ValueError):
        resolve_upgrade_bias_config(
            None, env={"HSBRSIM_UPGRADE_BIAS_W": "not-a-number"})
    with pytest.raises(ValueError):
        UpgradeBiasConfig(w=0.5, b_max=3.0, bias_cap=2.0).validate()


def test_bad_target_turns_rejected():
    with pytest.raises(ValueError):
        UpgradeBiasConfig(target_turns={7: 3.0}).validate()


# ── 6. tempo 曲线 ───────────────────────────────────────────────────────
def test_tempo_curve_min_games():
    few = TempoCurve.fit([(f"g{i}", 5, 3, 10.0) for i in range(29)])
    assert few.known is False and few.ratio(5, 3, 10.0) is None
    ok = TempoCurve.fit([(f"g{i}", 5, 3, 10.0) for i in range(30)])
    assert ok.known is True
    assert ok.ratio(5, 3, 11.0) == pytest.approx(1.1)
    assert ok.ratio(5, 4, 11.0) is None


def test_tempo_curve_roundtrip(tmp_path):
    curve = _curve()
    p = tmp_path / "curve.json"
    curve.save(str(p))
    got = TempoCurve.load(str(p))
    assert got.known and got.q50(6, 3) == pytest.approx(100.0)


# ── 7. clamp / stats / aggregate ────────────────────────────────────────
def test_clamp_total_bias():
    v = np.zeros(N_ACTIONS, np.float32)
    v[int(A_UPGRADE)] = 5.0
    out = clamp_total_bias(v, cap=2.0)
    assert out[int(A_UPGRADE)] == pytest.approx(2.0)
    assert out is not v


def test_stats_and_aggregate():
    comp = _bias()
    comp.bias(_features(), np.zeros(124, np.int64), _mask(), game_id=30, seat=0,
              damage=0.0)
    comp.note_action(int(A_UPGRADE), game_id=30, seat=0, turn=5)
    comp.note_probabilities(0.01, 0.04)
    s = comp.stats()
    assert s["upgrade_bias_active"] == 1.0
    assert s["upgrade_bias_executed"] == 1.0
    assert s["upgrade_bias_reason_applied"] == 1.0
    assert s["upgrade_bias_pi0_mean"] == pytest.approx(0.01)
    agg = aggregate_upgrade_bias([s, s])
    assert agg["upgrade_bias_calls"] == 2.0
    assert agg["upgrade_bias_pi0_mean"] == pytest.approx(0.01)
    assert aggregate_upgrade_bias([{}]) == {}


# ── 8. PPO batch 冻结 bias 往返（无 torch 依赖）────────────────────────────
def _record(i: int, *, bias_vec=None, raw_lp=-0.7, mu_lp=-0.5):
    f = np.zeros(OBS_FLOATS, np.float32)
    c = np.zeros(124, np.int64)
    m = np.zeros(N_ACTIONS, bool)
    m[int(A_END)] = True
    return {
        "features": f, "cards": c, "mask": m, "action": int(A_END),
        "old_logprob": float(mu_lp), "value": 0.0, "rank": 1,
        "seat": 0, "game_id": int(i), "turn": 5, "forced": False,
        "target_pi": None,
        "logp_mu": float(mu_lp), "logp_pi": float(raw_lp),
        **({"bias_total": np.asarray(bias_vec, np.float32)}
           if bias_vec is not None else {}),
    }


def test_build_batch_and_pack_behavior_bias():
    from hsbg.az.train.ppo import build_batch_from_records, pack_records_arrays
    b = np.zeros(N_ACTIONS, np.float32)
    b[int(A_UPGRADE)] = 0.5
    recs = [_record(1, bias_vec=b), _record(2, bias_vec=b)]
    batch = build_batch_from_records(recs, step_penalty=0.0)
    assert batch.behavior_bias is not None
    assert batch.behavior_bias.shape == (2, N_ACTIONS)
    assert batch.behavior_bias[0, int(A_UPGRADE)] == pytest.approx(0.5)
    assert batch.behavior_logprobs is not None
    assert batch.pi_logprobs is not None
    arrays = pack_records_arrays(recs)
    assert "behavior_bias" in arrays and arrays["behavior_bias"].shape == (2, N_ACTIONS)
    # 默认关闭：不出现字段
    plain = build_batch_from_records([_record(3), _record(4)], step_penalty=0.0)
    assert plain.behavior_bias is None
    assert "behavior_bias" not in pack_records_arrays([_record(5), _record(6)])


def test_batch_roundtrip_behavior_bias(tmp_path):
    from hsbg.az.train.ppo import build_batch_from_records, PPOBatch
    b = np.zeros(N_ACTIONS, np.float32)
    b[int(A_UPGRADE)] = 0.5
    batch = build_batch_from_records([_record(1, bias_vec=b)], step_penalty=0.0)
    p = tmp_path / "batch.npz"
    batch.save(str(p))
    got = PPOBatch.load(str(p))
    assert got.behavior_bias is not None
    assert np.allclose(got.behavior_bias, batch.behavior_bias)
