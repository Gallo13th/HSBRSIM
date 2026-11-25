"""回合末强度奖励（D-20261124-16）的测试。

只加在每局每个回合的最后一条决策上、按同回合的同批局中心化、log 尺度、进回报与 GAE；
默认（λ = 0）时建批逐位不变；引擎上的 lockstep 采集 → 建批的端到端核对。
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


# 两局：局 0 的回合 1 两条决策（回合末 20）、回合 2 三条（回合末 60）；局 1 的回合 1 两条（8）、回合 2 两条（12）
RECS = [
    _rec(0, 1, [(2, 3)]), _rec(0, 1, [(10, 10)]),
    _rec(0, 2, [(10, 10)]), _rec(0, 2, [(20, 20)]), _rec(0, 2, [(30, 30)]),
    _rec(1, 1, [(1, 1)]), _rec(1, 1, [(4, 4)]),
    _rec(1, 2, [(4, 4)]), _rec(1, 2, [(6, 6)], rank=2),
]
END_IDX = [1, 4, 6, 8]                  # 各局各回合的最后一条
END_STRENGTH = [20, 60, 8, 12]


def test_turn_strength_terms_only_at_turn_end_and_centered():
    f = np.stack([r["features"] for r in RECS])
    gid = np.array([r["game_id"] for r in RECS])
    seat = np.zeros(len(RECS), dtype=np.int64)
    turns = np.array([r["turn"] for r in RECS])
    add, st = turn_strength_terms(f, gid, seat, turns, coef=0.5, shrink=0.0)
    nz = np.flatnonzero(add)
    assert sorted(nz.tolist()) == END_IDX
    x = [math.log1p(s) for s in END_STRENGTH]
    assert add[1] == pytest.approx(0.5 * (x[0] - (x[0] + x[2]) / 2))
    assert add[6] == pytest.approx(-add[1])                 # 同一回合里两局之和为 0
    assert add[4] == pytest.approx(0.5 * (x[1] - (x[1] + x[3]) / 2))
    assert add[8] == pytest.approx(-add[4])
    assert st["n"] == 4 and st["strength_median"] == 16 and st["by_turn"]["1"][0] == 2
    # 收缩：局数少的回合按 n/(n+shrink) 缩小（这里 n = 2、shrink = 20 → 1/11）
    add2, _ = turn_strength_terms(f, gid, seat, turns, coef=0.5, shrink=20.0)
    assert add2[1] == pytest.approx(add[1] / 11.0)
    # λ = 0：全零、空统计
    add0, st0 = turn_strength_terms(f, gid, seat, turns, coef=0.0)
    assert not add0.any() and st0 == {}


def test_build_batch_adds_turn_strength_into_rewards():
    coef = 0.5
    u4, u2 = float(utility_from_rank([4])[0]), float(utility_from_rank([2])[0])
    b0 = build_batch_from_records(RECS)                       # 默认：λ = 0，只有两局各自的局末名次项
    assert not np.delete(b0.rewards, [4, 8]).any()
    assert b0.rewards[4] == pytest.approx(u4) and b0.rewards[8] == pytest.approx(u2)
    assert "turn_strength" not in b0.meta
    b1 = build_batch_from_records(RECS, turn_strength_coef=coef)
    f = np.stack([r["features"] for r in RECS])
    add, _ = turn_strength_terms(f, np.zeros(len(RECS), dtype=np.int64), np.zeros(len(RECS), dtype=np.int64),
                                 np.array([r["turn"] for r in RECS]), coef=coef)
    expect = np.zeros(len(RECS), dtype=np.float32)
    expect[END_IDX] = add[END_IDX]
    expect[4] += u4
    expect[8] += u2                                           # 局末那条：名次 + 回合末强度项
    assert np.allclose(b1.rewards, expect, atol=1e-6)
    assert b1.meta["turn_strength"]["coef"] == coef and b1.meta["turn_strength"]["n"] == 4
    # 进了 GAE：局 0 回合 2 的三条决策都拿到了之后回合的强度差（不是只加在最后一条上）
    gae_only, _ = compute_gae(expect, b1.values, b1.dones, gamma=1.0, lam=0.95)
    assert np.allclose(b1.advantages, gae_only, atol=1e-6)
    assert abs(b1.advantages[2]) > 0 and b1.rewards[2] == 0
    assert b1.validate() == []
    # 数组路径（lockstep + 进程池）与记录路径等价
    packed = pack_records_arrays(RECS)
    b2 = build_batch_from_arrays(packed, turn_strength_coef=coef)
    assert np.array_equal(b2.rewards, b1.rewards)
    assert np.allclose(b2.advantages, b1.advantages, atol=1e-6) and b2.meta["turn_strength"]["n"] == 4


def test_apply_turn_strength_on_a_built_batch_matches_the_builder():
    """进程池的路径：先按普通方式建批（不加强度项），再在整批上加、重算优势——必须与建批时直接加逐项相同。"""
    coef = 0.5
    b = build_batch_from_records(RECS, turn_strength_coef=coef)
    plain = build_batch_from_records(RECS)
    rew, adv, ret, st = apply_turn_strength(
        plain.rewards, plain.values, plain.dones, plain.features, plain.game_ids, plain.seats, plain.turns, coef=coef)
    assert np.array_equal(rew, b.rewards)
    assert np.allclose(adv, b.advantages, atol=1e-9) and np.allclose(ret, b.returns, atol=1e-9)
    assert st == b.meta["turn_strength"]
    assert rew.dtype == np.float32


def test_forced_upgrade_counters_reach_the_lockstep_meta(monkeypatch):
    """强制升本的计数要进采集 meta（D-20261124-16 的接线核对靠它）；总开关关着时不新增键。"""
    torch = pytest.importorskip("torch")
    pytest.importorskip("hsbg_engine")
    from hsbg.az.train.batch_eval import BatchLeafServer, BatchPPOEvaluator
    from hsbg.az.train.model import build_net
    from hsbg.az.train.parallel_collect import collect_ppo_lockstep

    for k in ("HSBRSIM_FORCE_UPGRADE", "HSBRSIM_FORCE_UPGRADE_CURVE", "HSBRSIM_FORCE_UPGRADE_MAX_TIER"):
        monkeypatch.delenv(k, raising=False)
    torch.manual_seed(5)
    model = build_net(arch="tiny")
    model.eval()
    server = BatchLeafServer(model, device="cpu", batch_size=32, max_wait_ms=1.0)
    try:
        base = dict(games=2, seed=3, opponent="bot", behavior="net", fast_act=True, lockstep=True, max_steps=8000)
        _r, m0 = collect_ppo_lockstep(model, CollectConfig(**base), eval_fn=BatchPPOEvaluator(server),
                                      device="cpu", seed=3, games=2)
        _r, m1 = collect_ppo_lockstep(model, CollectConfig(**base, forced_upgrade=True), eval_fn=BatchPPOEvaluator(server),
                                      device="cpu", seed=3, games=2)
        monkeypatch.setenv("HSBRSIM_FORCE_UPGRADE", "1")
        monkeypatch.setenv("HSBRSIM_FORCE_UPGRADE_CURVE", "5:3,7:4")
        _r, m2 = collect_ppo_lockstep(model, CollectConfig(**base), eval_fn=BatchPPOEvaluator(server),
                                      device="cpu", seed=3, games=2)
    finally:
        server.close()
    assert "forced_upgrade" not in m0
    assert int(m1["forced_upgrade"]) > 0 and m1["forced_upgrade_max_tier"] == 5 and "forced_upgrade_curve" not in m1
    assert int(m2["forced_upgrade"]) > 0 and m2["forced_upgrade_curve"] == "5:3,7:4" and m2["forced_upgrade_max_tier"] == 4
    assert m2["forced_upgrade_saves"] >= 0


def test_lockstep_end_to_end_marks_every_turn_end():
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
        cfg = CollectConfig(games=2, seed=11, opponent="bot", behavior="net", fast_act=True,
                            lockstep=True, max_steps=3000)
        records, _meta = collect_ppo_lockstep(model, cfg, eval_fn=BatchPPOEvaluator(server),
                                              device="cpu", seed=11, games=2)
    finally:
        server.close()
    coef = 0.5
    b = build_batch_from_records(records, turn_strength_coef=coef)
    st = b.meta["turn_strength"]
    # 「最后一条」的个数 = (局, 回合) 的组合数
    pairs = {(int(g), int(t)) for g, t in zip(b.game_ids, b.turns)}
    assert st["n"] == len(pairs) >= 4
    assert sum(v[0] for v in st["by_turn"].values()) == len(pairs)
    # 回报 = 名次（只在局末）+ 回合末的强度项；在批次的顺序上重算一遍逐项相同
    add, _ = turn_strength_terms(b.features, b.game_ids, b.seats, b.turns, coef=coef)
    done = np.asarray(b.dones) > 0.5
    rank_only = np.zeros(len(b.rewards), dtype=np.float32)
    rank_only[done] = np.asarray(utility_from_rank(np.asarray(b.ranks)[done].astype(np.int64)),
                                 dtype=np.float32)
    assert np.allclose(b.rewards, rank_only + add, atol=1e-6)
    assert int((add != 0).sum()) + int(((add == 0) & (np.abs(rank_only) > 0)).sum()) <= len(pairs)
    # 同一回合里各局的强度项之和为 0（中心化）；至少有一个回合两局都有回合末记录
    shared = [t for t, v in st["by_turn"].items() if v[0] >= 2]
    assert shared, st["by_turn"]
    for t in shared:
        sel = (np.asarray(b.turns) == int(t)) & (add != 0)
        assert sel.sum() <= 2 and abs(float(add[sel].sum())) < 1e-4
    assert b.validate() == []
