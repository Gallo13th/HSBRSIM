"""回合末强度项的测试（D-20261124-16 的 level 口径、D-20261124-17 的 residual 口径）。

- residual（默认）：同一回合上回归掉回合开始时的战团，残差 × λ 平均记给该回合的每一条决策、直接加到优势上，
  回报不动；
- level：只在回合的最后一条决策上加 λ ×（对数强度 − 同回合的同批局均值），进回报与 GAE；
- 默认（λ = 0）时建批逐位不变；引擎上的 lockstep 采集 → 建批的端到端核对；强制升本的计数进采集 meta。
"""
from __future__ import annotations

import math
import os

import numpy as np
import pytest

from hsbg.az.train.common import OBS_CARDS, OBS_FLOATS, N_ACTIONS, utility_from_rank
from hsbg.az.train.ppo import (CollectConfig, apply_turn_strength, build_batch_from_arrays,
                               build_batch_from_records, compute_gae,
                               pack_records_arrays, turn_strength_terms)
from hsbg.env.obs_std import (MINION_ATK, MINION_F, MINION_HP, MINION_PRESENT, N_BOARD,
                              SLICE_BOARD)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _feats(stats):
    """战团上依次放 (atk, hp) 的随从。"""
    f = np.zeros(OBS_FLOATS, dtype=np.float32)
    for i, (a, h) in enumerate(stats[:N_BOARD]):
        b = SLICE_BOARD.start + i * MINION_F
        f[b + MINION_PRESENT] = 1.0
        f[b + MINION_ATK] = a / 10.0
        f[b + MINION_HP] = h / 10.0
    return f


def _rec(gid, turn, stats, rank=4, action=1, value=0.0):
    mask = np.zeros(N_ACTIONS, dtype=np.float32)
    mask[action] = 1.0
    return {"features": _feats(stats), "cards": np.zeros(OBS_CARDS, dtype=np.int32), "mask": mask,
            "action": action, "old_logprob": -0.1, "value": value, "target_pi": None,
            "rank": rank, "seat": 0, "game_id": gid, "turn": turn}


# 两局：局 0 的回合 1 两条决策（开始 5、回合末 20）、回合 2 三条（20 → 60）；
#       局 1 的回合 1 两条（2 → 8）、回合 2 两条（8 → 12，局末 rank 2）
RECS = [
    _rec(0, 1, [(2, 3)]), _rec(0, 1, [(10, 10)]),
    _rec(0, 2, [(10, 10)]), _rec(0, 2, [(20, 20)]), _rec(0, 2, [(30, 30)]),
    _rec(1, 1, [(1, 1)]), _rec(1, 1, [(4, 4)]),
    _rec(1, 2, [(4, 4)]), _rec(1, 2, [(6, 6)], rank=2),
]
END_IDX = [1, 4, 6, 8]                  # 各局各回合的最后一条
END_STRENGTH = [20, 60, 8, 12]


def _arrays(recs):
    f = np.stack([r["features"] for r in recs])
    gid = np.array([r["game_id"] for r in recs])
    seat = np.zeros(len(recs), dtype=np.int64)
    turns = np.array([r["turn"] for r in recs])
    return f, gid, seat, turns


# ── level 口径（D-20261124-16 的第一次启动）────────────────────────────────
def test_level_terms_only_at_turn_end_and_centered():
    f, gid, seat, turns = _arrays(RECS)
    add, st = turn_strength_terms(f, gid, seat, turns, coef=0.5, mode="level", shrink=0.0)
    assert sorted(np.flatnonzero(add).tolist()) == END_IDX
    x = [math.log1p(s) for s in END_STRENGTH]
    assert add[1] == pytest.approx(0.5 * (x[0] - (x[0] + x[2]) / 2))
    assert add[6] == pytest.approx(-add[1])                 # 同一回合里两局之和为 0
    assert add[4] == pytest.approx(0.5 * (x[1] - (x[1] + x[3]) / 2))
    assert add[8] == pytest.approx(-add[4])
    assert st["mode"] == "level" and st["n"] == 4 and st["strength_median"] == 16
    assert st["by_turn"]["1"][0] == 2
    add2, _ = turn_strength_terms(f, gid, seat, turns, coef=0.5, mode="level", shrink=20.0)
    assert add2[1] == pytest.approx(add[1] / 11.0)          # n = 2、shrink = 20 → 1/11
    add0, st0 = turn_strength_terms(f, gid, seat, turns, coef=0.0)
    assert not add0.any() and st0 == {}
    with pytest.raises(ValueError):
        turn_strength_terms(f, gid, seat, turns, coef=0.5, mode="nonsense")


def test_level_goes_into_rewards_and_gae():
    coef = 0.5
    u4, u2 = float(utility_from_rank([4])[0]), float(utility_from_rank([2])[0])
    b0 = build_batch_from_records(RECS)                       # 默认：λ = 0，只有两局各自的局末名次项
    assert not np.delete(b0.rewards, [4, 8]).any()
    assert b0.rewards[4] == pytest.approx(u4) and b0.rewards[8] == pytest.approx(u2)
    assert "turn_strength" not in b0.meta
    b1 = build_batch_from_records(RECS, turn_strength_coef=coef, turn_strength_mode="level")
    f, gid, seat, turns = _arrays(RECS)
    add, _ = turn_strength_terms(f, gid, seat, turns, coef=coef, mode="level")
    expect = np.zeros(len(RECS), dtype=np.float32)
    expect[END_IDX] = add[END_IDX]
    expect[4] += u4
    expect[8] += u2                                           # 局末那条：名次 + 回合末强度项
    assert np.allclose(b1.rewards, expect, atol=1e-6)
    assert b1.meta["turn_strength"]["coef"] == coef and b1.meta["turn_strength"]["n"] == 4
    gae_only, _ = compute_gae(expect, b1.values, b1.dones, gamma=1.0, lam=0.95)
    assert np.allclose(b1.advantages, gae_only, atol=1e-6)    # 进了 GAE
    assert b1.validate() == []
    packed = pack_records_arrays(RECS)
    b2 = build_batch_from_arrays(packed, turn_strength_coef=coef, turn_strength_mode="level")
    assert np.array_equal(b2.rewards, b1.rewards)
    assert np.allclose(b2.advantages, b1.advantages, atol=1e-6)


# ── residual 口径（默认，D-20261124-17）────────────────────────────────────
def _many_games(n_games=12):
    """n 局 × 2 个回合：回合开始的强度与回合末的强度都不同，便于回归。"""
    recs = []
    for g in range(n_games):
        s0 = 4 + 3 * g                      # 回合 1 开始
        s1 = 2 * s0 + (g % 3) * 5           # 回合 1 末
        s2 = s1 + 10 + g                    # 回合 2 末
        recs += [_rec(g, 1, [(s0 // 2, s0 - s0 // 2)]), _rec(g, 1, [(s1 // 2, s1 - s1 // 2)]),
                 _rec(g, 2, [(s1 // 2, s1 - s1 // 2)]), _rec(g, 2, [(0, 0)]), _rec(g, 2, [(s2 // 2, s2 - s2 // 2)])]
    return recs


def test_residual_regresses_out_start_and_is_shared_by_the_turn():
    recs = _many_games(12)
    f, gid, seat, turns = _arrays(recs)
    coef = 0.5
    add, st = turn_strength_terms(f, gid, seat, turns, coef=coef, shrink=0.0)
    assert st["mode"] == "residual" and st["n"] == 24
    for t in (1, 2):
        firsts = [i for i in range(0, len(recs), 5)] if t == 1 else [i + 2 for i in range(0, len(recs), 5)]
        lasts = [i + 1 for i in firsts] if t == 1 else [i + 2 for i in firsts]
        x0 = np.array([math.log1p(_strength(recs[i])) for i in firsts])
        x1 = np.array([math.log1p(_strength(recs[i])) for i in lasts])
        b, a = np.polyfit(x0, x1, 1)
        e = x1 - (a + b * x0)
        assert abs(float(e.sum())) < 1e-9                    # 最小二乘的残差和为 0
        for k, i in enumerate(firsts):
            want = coef * e[k]
            seg = range(i, lasts[k] + 1)
            assert all(add[j] == pytest.approx(want, abs=1e-6) for j in seg)   # 该回合的每条决策同一个值
        row = st["by_turn"][str(t)]
        assert row[0] == 12 and row[3] == pytest.approx(b, abs=1e-3) and row[4] == pytest.approx(e.std(), abs=1e-3)
    seg_vals = [add[i] for i in range(len(recs)) if i % 5 in (0, 2)]      # 每个 (局, 回合) 段的值
    assert st["reward_std"] == pytest.approx(float(np.std(seg_vals)), abs=1e-6)


def _strength(rec):
    f = rec["features"]
    board = f[SLICE_BOARD].reshape(N_BOARD, MINION_F)
    return int(round(float((board[:, MINION_ATK] + board[:, MINION_HP])[board[:, MINION_PRESENT] > 0.5].sum()) * 10))


def test_residual_shrinks_small_turns_and_falls_back_below_eight():
    recs = _many_games(3)
    f, gid, seat, turns = _arrays(recs)
    add, st = turn_strength_terms(f, gid, seat, turns, coef=0.5, shrink=0.0)
    add_w, _ = turn_strength_terms(f, gid, seat, turns, coef=0.5, shrink=3.0)
    assert add_w[0] == pytest.approx(add[0] * 0.5)             # 3 段、shrink 3 → 3/(3+3) = 1/2
    # 少于 8 段：退回按均值中心化（b = 0）
    firsts = [0, 5, 10]
    x1 = np.array([math.log1p(_strength(recs[i + 1])) for i in firsts])
    assert add[1] == pytest.approx(0.5 * (x1[0] - x1.mean()))
    assert st["by_turn"]["1"][3] == 0.0


def test_residual_standardizes_each_turn_to_target_std():
    """拉平：每个回合的强度项标准差都是 λ × target_std（段数够、原标准差够大的回合）；0 = 不拉平。"""
    recs = _many_games(40)
    f, gid, seat, turns = _arrays(recs)
    raw, _ = turn_strength_terms(f, gid, seat, turns, coef=1.0, shrink=0.0)
    std, st = turn_strength_terms(f, gid, seat, turns, coef=1.0, shrink=0.0, target_std=0.25, std_floor=0.02)
    assert st["target_std"] == 0.25 and turn_strength_terms(f, gid, seat, turns, coef=1.0)[1]["target_std"] == 0.0
    seg = [i for i in range(len(recs)) if i % 5 in (0, 2)]
    for t in (1, 2):
        idx = [i for i in seg if recs[i]["turn"] == t]
        raw_sd = float(np.std([raw[i] for i in idx]))
        assert 0.02 < raw_sd < 0.25                      # 这一组合成数据的原标准差（大于调用时给的 std_floor）
        assert float(np.std([std[i] for i in idx])) == pytest.approx(0.25, abs=1e-6)
        assert st["by_turn"][str(t)][4] == pytest.approx(raw_sd, abs=1e-4)   # 记的是拉平之前的残差标准差
        # 拉平只是整体缩放：符号与排序不变
        assert all(np.sign(std[i]) == np.sign(raw[i]) for i in idx)
    # 段数不够（少于 32）或原标准差太小：不拉平
    small = _many_games(10)
    f2, gid2, seat2, turns2 = _arrays(small)
    a0, _ = turn_strength_terms(f2, gid2, seat2, turns2, coef=1.0, shrink=0.0)
    a1, _ = turn_strength_terms(f2, gid2, seat2, turns2, coef=1.0, shrink=0.0, target_std=0.25)
    assert np.allclose(a0, a1)
    # 默认的 std_floor 是 0.05：原标准差不大于它的回合不拉平（这组数据 t2 是 0.046），大于它的拉平（t1 是 0.072）
    a2, st2 = turn_strength_terms(f, gid, seat, turns, coef=1.0, shrink=0.0, target_std=0.25)
    for t in (1, 2):
        idx = [i for i in seg if recs[i]["turn"] == t]
        same = np.allclose([a2[i] for i in idx], [raw[i] for i in idx])
        assert same == (st2["by_turn"][str(t)][4] <= 0.05)


def test_residual_leaves_rewards_alone_and_adds_to_advantage():
    coef = 0.5
    plain = build_batch_from_records(RECS)
    b = build_batch_from_records(RECS, turn_strength_coef=coef)            # 默认口径是 residual
    f, gid, seat, turns = _arrays(RECS)
    add, st = turn_strength_terms(f, gid, seat, turns, coef=coef, shrink=20.0)
    assert np.array_equal(b.rewards, plain.rewards)                        # 回报不动
    assert np.allclose(b.advantages, plain.advantages + add, atol=1e-9)     # 直接加到优势上
    assert b.meta["turn_strength"]["mode"] == "residual" and b.meta["turn_strength"]["n"] == 4
    # 局末那条的名次项照旧在回报里
    assert b.rewards[8] == pytest.approx(float(utility_from_rank([2])[0]))
    packed = pack_records_arrays(RECS)
    b2 = build_batch_from_arrays(packed, turn_strength_coef=coef)
    assert np.allclose(b2.advantages, b.advantages, atol=1e-9) and np.array_equal(b2.rewards, b.rewards)
    # apply_turn_strength 两条口径都与建批函数逐项相同（进程池的父进程走它）
    rew, adv, _ret, st2 = apply_turn_strength(plain.rewards, plain.values, plain.dones, plain.features,
                                              plain.game_ids, plain.seats, plain.turns, coef=coef)
    assert np.array_equal(rew, plain.rewards) and np.allclose(adv, b.advantages, atol=1e-9) and st2 == b.meta["turn_strength"]
    lv = build_batch_from_records(RECS, turn_strength_coef=coef, turn_strength_mode="level")
    rew, adv, _ret, _ = apply_turn_strength(plain.rewards, plain.values, plain.dones, plain.features,
                                            plain.game_ids, plain.seats, plain.turns, coef=coef, mode="level")
    assert np.array_equal(rew, lv.rewards) and np.allclose(adv, lv.advantages, atol=1e-9)


# ── 引擎上的端到端 ────────────────────────────────────────────────────────
def _lockstep(cfg_extra=None, seed=11):
    torch = pytest.importorskip("torch")
    pytest.importorskip("hsbg_engine")
    from hsbg.az.train.batch_eval import BatchLeafServer, BatchPPOEvaluator
    from hsbg.az.train.model import build_net
    from hsbg.az.train.parallel_collect import collect_ppo_lockstep

    torch.manual_seed(123)
    model = build_net(arch="tiny")
    model.eval()
    server = BatchLeafServer(model, device="cpu", batch_size=32, max_wait_ms=1.0)
    try:
        cfg = CollectConfig(games=2, seed=seed, opponent="bot", behavior="net", fast_act=True,
                            lockstep=True, max_steps=8000, **(cfg_extra or {}))
        records, meta = collect_ppo_lockstep(model, cfg, eval_fn=BatchPPOEvaluator(server),
                                             device="cpu", seed=seed, games=2)
    finally:
        server.close()
    return records, meta


def test_lockstep_end_to_end_residual_marks_every_turn():
    records, _meta = _lockstep()
    coef = 0.5
    b = build_batch_from_records(records, turn_strength_coef=coef)
    plain = build_batch_from_records(records)
    st = b.meta["turn_strength"]
    pairs = {(int(g), int(t)) for g, t in zip(b.game_ids, b.turns)}
    assert st["n"] == len(pairs) >= 4
    assert sum(v[0] for v in st["by_turn"].values()) == len(pairs)
    # 回报与不加时逐位相同；优势的差在每个 (局, 回合) 段内是常数
    assert np.array_equal(b.rewards, plain.rewards)
    diff = np.asarray(b.advantages) - np.asarray(plain.advantages)
    gid, tn = np.asarray(b.game_ids), np.asarray(b.turns)
    start = 0
    for i in range(1, len(diff) + 1):
        if i == len(diff) or gid[i] != gid[start] or tn[i] != tn[start]:
            assert np.allclose(diff[start:i], diff[start], atol=1e-9)
            assert abs(float(diff[start])) <= coef * 8.0        # 残差有界（log 尺度）
            start = i
    assert b.validate() == []


def test_forced_upgrade_counters_reach_the_lockstep_meta(monkeypatch):
    """强制升本的计数要进采集 meta（D-20261124-16 的接线核对靠它）；总开关关着时不新增键。"""
    for k in ("HSBRSIM_FORCE_UPGRADE", "HSBRSIM_FORCE_UPGRADE_CURVE", "HSBRSIM_FORCE_UPGRADE_MAX_TIER"):
        monkeypatch.delenv(k, raising=False)
    _r, m0 = _lockstep()
    _r, m1 = _lockstep({"forced_upgrade": True})
    monkeypatch.setenv("HSBRSIM_FORCE_UPGRADE", "1")
    monkeypatch.setenv("HSBRSIM_FORCE_UPGRADE_CURVE", "5:3,7:4")
    _r, m2 = _lockstep()
    assert "forced_upgrade" not in m0
    assert int(m1["forced_upgrade"]) > 0 and m1["forced_upgrade_max_tier"] == 5 and "forced_upgrade_curve" not in m1
    assert int(m2["forced_upgrade"]) > 0 and m2["forced_upgrade_curve"] == "5:3,7:4" and m2["forced_upgrade_max_tier"] == 4
    assert m2["forced_upgrade_saves"] >= 0
