"""``hsbg.az.train.priv_features``（特权 critic 的紧凑特征）单测：CPU、合成数据；需要新引擎的用例在引擎
没有 ``Game.observe_privileged`` 时 skip 并写明原因。

覆盖：
1. 布局常量与引擎一致；特征维度固定、有限；列名唯一；
2. 随从块汇总（数量、Σatk、Σhp、嘲讽/圣盾/剧毒、等级分布）与手算一致；
3. 观测侧：自己的战团与全局标量、对手「上次见到的」强度的 min/mean/max、下个对手的公开量；
4. 特权侧：每个对手的真实汇总、下个对手的真实强度、自己相对下个对手的比值、卡池余量；
5. **下个对手的真实强度随对手战团变化而观测不变**（真引擎：给下个对手注入一个战团，``observe`` 逐字节不变，
   ``observe_privileged`` 变化，紧凑特征按预期变化）；
6. DeepSets 输入的形状与存在掩码；fp16 存盘往返不影响特征。
"""

from __future__ import annotations

import numpy as np
import pytest

from hsbg.env import obs_std as O
from hsbg.az.train import priv_features as PF


def _engine_with_priv():
    E = pytest.importorskip("hsbg_engine")
    if not hasattr(E.Game, "observe_privileged"):
        pytest.skip("当前 hsbg_engine 没有 Game.observe_privileged：需要引擎接口扩展的构建"
                    "（把 /tmp/hsbrsim_p2_site 放到 PYTHONPATH 最前面，或在 rust/ 下重建）")
    actual = int(getattr(E, "PRIV_FLOATS", 0) or 0)
    if actual and actual != PF.PRIV_FLOATS:
        pytest.skip(
            f"引擎侧 PRIV 仍是旧布局（engine PRIV_FLOATS={actual}，"
            f"Python layout v2 期望 {PF.PRIV_FLOATS}）；engine-372 落地后转正")
    return E


def _minion(present=True, atk=0, hp=0, tier=0, golden=False, kw=(), races=()):
    m = np.zeros(O.MINION_F, dtype=np.float64)
    if not present:
        return m
    m[O.MINION_PRESENT] = 1.0
    m[O.MINION_ATK] = atk / 10.0
    m[O.MINION_HP] = hp / 10.0
    m[O.MINION_MAX_HP] = hp / 10.0
    m[O.MINION_TIER] = tier / 6.0
    m[O.MINION_GOLDEN] = float(golden)
    for k in kw:
        m[O.MINION_KEYWORDS + k] = 1.0
    for r in races:
        m[O.MINION_RACES + r] = 1.0
    return m


def _obs(n=1):
    return np.zeros((n, O.OBS_FLOATS), dtype=np.float64)


def _priv(n=1):
    return np.zeros((n, PF.PRIV_FLOATS), dtype=np.float64)


# ── 1. 布局与维度 ─────────────────────────────────────────────────────────
def test_layout_constants_match_engine_docs():
    assert PF.PRIV_GLOBAL_F == 9 and PF.PRIV_OPP_HEAD_F == 16
    assert PF.PRIV_OPP_F == 650 and PF.PRIV_FLOATS == 4559 and PF.PRIV_CARDS == 231
    assert PF.PRIV_OPP_F == 16 + O.N_BOARD * O.MINION_F + O.N_HAND * O.ITEM_F


def test_check_priv_layout_against_engine():
    E = pytest.importorskip("hsbg_engine")
    actual = int(getattr(E, "PRIV_FLOATS", 0) or 0)
    if actual and actual != PF.PRIV_FLOATS:
        pytest.skip(
            f"引擎侧 PRIV 仍是旧布局（engine PRIV_FLOATS={actual}，"
            f"Python layout v2 期望 {PF.PRIV_FLOATS}）；engine-372 落地后转正")
    PF.check_priv_layout()          # 引擎没有这两个名字时什么都不核对，也不该抛
    if hasattr(E, "PRIV_FLOATS"):
        assert E.PRIV_FLOATS == PF.PRIV_FLOATS and E.PRIV_CARDS == PF.PRIV_CARDS
        with pytest.raises(ValueError):
            PF.check_priv_layout(priv_floats=PF.PRIV_FLOATS + 1)


def test_feature_shapes_and_finiteness():
    rng = np.random.default_rng(0)
    n = 64
    f = rng.random((n, O.OBS_FLOATS)) * 0.3
    pf = rng.random((n, PF.PRIV_FLOATS)) * 0.5
    Xa = PF.obs_compact(f)
    Xp = PF.priv_compact(pf, f)
    assert Xa.shape == (n, len(PF.OBS_COMPACT_NAMES)) and len(PF.OBS_COMPACT_NAMES) > 40
    assert Xp.shape == (n, len(PF.PRIV_COMPACT_NAMES)) and len(PF.PRIV_COMPACT_NAMES) > 100
    assert np.isfinite(Xa).all() and np.isfinite(Xp).all()
    assert len(set(PF.OBS_COMPACT_NAMES)) == len(PF.OBS_COMPACT_NAMES)
    assert len(set(PF.PRIV_COMPACT_NAMES)) == len(PF.PRIV_COMPACT_NAMES)
    # 全零输入（不存在的对手、空战团）也是有限的
    assert np.isfinite(PF.obs_compact(_obs(3))).all()
    assert np.isfinite(PF.priv_compact(_priv(3), _obs(3))).all()
    assert (PF.obs_compact(_obs(3)) == 0).all()
    with pytest.raises(ValueError):
        PF.priv_compact(np.zeros((2, PF.PRIV_FLOATS - 1)), _obs(2))


# ── 2. 随从块汇总 ─────────────────────────────────────────────────────────
def test_minion_summary_matches_hand_computation():
    taunt, ds, venomous, poisonous = 0, 1, 4, 5
    board = np.stack([
        _minion(atk=3, hp=7, tier=1, kw=(taunt,)),
        _minion(atk=10, hp=2, tier=3, kw=(ds, poisonous), golden=True),
        _minion(atk=1, hp=1, tier=6, kw=(venomous,)),
        _minion(present=False), _minion(present=False), _minion(present=False),
        _minion(present=False),
    ])
    s = PF.minion_summary(board)
    assert s["n"] == 3 and s["sum_atk"] == 14 and s["sum_hp"] == 10
    assert s["max_atk"] == 10 and s["max_hp"] == 7
    assert s["taunt"] == 1 and s["divine_shield"] == 1 and s["venom"] == 2 and s["golden"] == 1
    assert s["tier1"] == 1 and s["tier3"] == 1 and s["tier6"] == 1 and s["tier2"] == 0
    assert s["tier_sum"] == 10


# ── 3. 观测侧 ─────────────────────────────────────────────────────────────
def test_obs_compact_self_globals_and_seen_opponents():
    f = _obs(1)
    b = f[0, O.SLICE_BOARD].reshape(O.N_BOARD, O.MINION_F)
    b[0] = _minion(atk=4, hp=5, kw=(0,))
    b[1] = _minion(atk=6, hp=7)
    gi = O.GLOBAL_FIELD_INDEX
    f[0, gi["gold"]] = 7 / 10.0
    f[0, gi["health"]] = 30 / 40.0
    f[0, gi["turn"]] = 9 / 20.0
    f[0, gi["alive"]] = 5 / 8.0
    f[0, gi["hand_len"]] = 3 / 10.0
    opp = f[0, O.SLICE_OPPONENTS].reshape(O.N_OPP, O.OPP_F)
    ob = f[0, O.SLICE_OPP_BOARDS].reshape(O.N_OPP, O.N_BOARD, O.MINION_F)
    # 对手 0、1、2 存活且见过战团（各两个随从，强度 22 / 42 / 62），对手 3 存活但没见过，对手 4 已淘汰
    for k, (a, h) in enumerate([(10, 10), (20, 20), (30, 30)]):
        opp[k, O.OPP_PRESENT] = 1.0
        opp[k, O.OPP_ALIVE] = 1.0
        opp[k, O.OPP_HEALTH] = 20 / 40.0
        ob[k, 0] = _minion(atk=a, hp=h)
        ob[k, 1] = _minion(atk=1, hp=1, kw=(0,))
    opp[3, O.OPP_PRESENT] = 1.0
    opp[3, O.OPP_ALIVE] = 1.0
    opp[3, O.OPP_HEALTH] = 40 / 40.0
    opp[4, O.OPP_PRESENT] = 1.0
    opp[2, O.OPP_IS_NEXT] = 1.0                    # 下个对手 = 对手 2（见过的强度 62）
    names = PF.OBS_COMPACT_NAMES
    x = PF.obs_compact(f)[0]
    col = {n: i for i, n in enumerate(names)}
    assert x[col["self_n"]] == 2 and x[col["self_taunt"]] == 1
    assert x[col["self_sum_atk"]] == pytest.approx(np.log1p(10))
    assert x[col["self_strength"]] == pytest.approx(np.log1p(22))
    assert x[col["gold"]] == pytest.approx(7) and x[col["health"]] == pytest.approx(30)
    assert x[col["turn"]] == pytest.approx(9) and x[col["alive"]] == pytest.approx(5)
    assert x[col["hand_len"]] == pytest.approx(3)
    assert x[col["opp_alive_n"]] == 4 and x[col["opp_dead_n"]] == 1
    assert x[col["opp_alive_without_seen_n"]] == 1 and x[col["opp_seen_any"]] == 1
    assert x[col["opp_seen_strength_min"]] == pytest.approx(np.log1p(22))
    assert x[col["opp_seen_strength_max"]] == pytest.approx(np.log1p(62))
    assert x[col["opp_seen_strength_mean"]] == pytest.approx(np.log1p((22 + 42 + 62) / 3))
    assert x[col["opp_taunt_seen_sum"]] == 3          # 三个见过战团的对手各带一个嘲讽
    assert x[col["opp_health_min"]] == pytest.approx(20) and x[col["opp_health_max"]] == pytest.approx(40)
    assert x[col["has_next_opponent"]] == 1 and x[col["next_seen_strength"]] == pytest.approx(np.log1p(62))
    assert x[col["next_seen_taunt"]] == 1 and x[col["next_seen_n"]] == 2
    assert x[col["next_seen_no_board"]] == 0 and x[col["next_health"]] == pytest.approx(20)
    assert x[col["self_over_next_seen"]] == pytest.approx(np.log1p(22) - np.log1p(62))
    # 下个对手还没见过战团时：next_seen_strength = 0，并给出标记
    opp[2, O.OPP_IS_NEXT] = 0.0
    opp[3, O.OPP_IS_NEXT] = 1.0
    x = PF.obs_compact(f)[0]
    assert x[col["next_seen_strength"]] == 0 and x[col["next_seen_no_board"]] == 1


def test_seen_strength_per_opponent():
    f = _obs(2)
    ob = f[0, O.SLICE_OPP_BOARDS].reshape(O.N_OPP, O.N_BOARD, O.MINION_F)
    ob[3, 0] = _minion(atk=9, hp=9)
    ob[3, 1] = _minion(atk=1, hp=1)
    s = PF.opponent_seen_strength(f)
    assert s.shape == (2, O.N_OPP) and s[0, 3] == 20 and s.sum() == 20


# ── 4. 特权侧 ─────────────────────────────────────────────────────────────
def test_priv_compact_per_opponent_next_and_pool():
    pf = _priv(1)
    f = _obs(1)
    b = f[0, O.SLICE_BOARD].reshape(O.N_BOARD, O.MINION_F)
    b[0] = _minion(atk=5, hp=5)                     # 自己的强度 10
    opp = pf[0, PF.PRIV_GLOBAL_F:].reshape(O.N_OPP, PF.PRIV_OPP_F)
    for k, (a, h, alive) in enumerate([(10, 10, 1), (20, 20, 1), (30, 30, 0), (40, 40, 1)]):
        opp[k, PF.PH["exists"]] = 1.0
        opp[k, PF.PH["alive"]] = float(alive)
        opp[k, PF.PH["health"]] = 15 / 40.0
        opp[k, PF.PH["tier"]] = 4 / 6.0
        opp[k, PF.PH["hand_len"]] = 6 / 10.0
        opp[k, PF.PH["trinkets"]] = 2 / 8.0
        pb = opp[k, PF.PRIV_OPP_HEAD_F:PF.PRIV_OPP_HEAD_F + O.N_BOARD * O.MINION_F].reshape(
            O.N_BOARD, O.MINION_F)
        pb[0] = _minion(atk=a, hp=h, kw=(0,))
        pb[1] = _minion(atk=1, hp=1, kw=(1,))
    opp[2, PF.PH["is_next"]] = 1.0                 # 下个对手 = 对手 2（已淘汰？引擎不会这样；这里测聚合逻辑）
    opp[1, PF.PH["is_next"]] = 1.0                 # 改成对手 1：真实强度 40 + 2 = 42
    opp[2, PF.PH["is_next"]] = 0.0
    pf[0, 3] = 0.25                                # 卡池 tier 4 余量比
    pf[0, 7] = 0.5
    names = PF.PRIV_COMPACT_NAMES
    x = PF.priv_compact(pf, f)[0]
    col = {n: i for i, n in enumerate(names)}
    assert x[col["opp1_alive"]] == 1 and x[col["opp2_alive"]] == 0
    assert x[col["opp1_sum_atk"]] == pytest.approx(np.log1p(21)) and x[col["opp1_n"]] == 2
    assert x[col["opp1_taunt"]] == 1 and x[col["opp1_divine_shield"]] == 1
    assert x[col["opp1_hand_len"]] == pytest.approx(6) and x[col["opp1_tier"]] == pytest.approx(4)
    assert x[col["opp1_health"]] == pytest.approx(15) and x[col["opp1_trinkets"]] == pytest.approx(2)
    assert x[col["opp_alive_real_n"]] == 3
    assert x[col["real_strength_min"]] == pytest.approx(np.log1p(22))
    assert x[col["real_strength_max"]] == pytest.approx(np.log1p(82))
    assert x[col["real_strength_mean"]] == pytest.approx(np.log1p((22 + 42 + 82) / 3))
    assert x[col["real_strength_total"]] == pytest.approx(np.log1p(22 + 42 + 82))
    assert x[col["next_real_strength"]] == pytest.approx(np.log1p(42))
    assert x[col["next_real_atk"]] == pytest.approx(np.log1p(21)) and x[col["next_real_hp"]] == pytest.approx(np.log1p(21))
    assert x[col["next_real_taunt"]] == 1 and x[col["next_real_hand_len"]] == pytest.approx(6)
    assert x[col["self_over_next_real"]] == pytest.approx(np.log1p(10) - np.log1p(42))
    assert x[col["pool_tier4_ratio"]] == pytest.approx(0.25) and x[col["pool_spell_ratio"]] == pytest.approx(0.5)
    strength = PF.opponent_real_strength(pf)
    assert strength.shape == (1, O.N_OPP)
    assert strength[0].tolist()[:4] == [22, 42, 62, 82]


# ── 5. 真引擎：下个对手的真实强度变、观测不变 ───────────────────────────────
def _state_with_next_opponent(E, seed: int):
    """用引擎 bot 推进到「learner 有下个对手」的第一个决策点；返回 (game, 下个对手的座位)。"""
    from hsbg.az.train.common import N_PLAYERS
    from hsbg.az.train.game_rules import game_config_json

    g = E.Game(seed=int(seed), config_json=game_config_json())
    for _ in range(20000):
        q = next((p for p in range(N_PLAYERS) if g.needs_action(p)), None)
        if q is None or g.is_over():
            break
        if q == 0:
            head = _head(E, g)
            if (head[:, PF.PH["is_next"]] > 0.5).any():
                # 对手顺序 (p + k) % n，p = 0：第 j 块 = 座位 j + 1
                return g, int(np.flatnonzero(head[:, PF.PH["is_next"]] > 0.5)[0]) + 1
        g.bot_play(q)
    pytest.skip(f"seed {seed} 的对局里没有出现带下个对手的 learner 决策点")


def _head(E, g):
    pf = np.frombuffer(g.observe_privileged(0)[0], dtype="<f4").reshape(E.PRIV_FLOATS)
    return pf[PF.PRIV_GLOBAL_F:].reshape(O.N_OPP, PF.PRIV_OPP_F)[:, :PF.PRIV_OPP_HEAD_F]


@pytest.mark.parametrize("seed", [11, 23, 37])
def test_next_opponent_real_strength_changes_while_observation_is_constant(seed):
    E = _engine_with_priv()
    g, seat = _state_with_next_opponent(E, seed)
    obs_f, obs_c = g.observe(0)
    priv_f = np.frombuffer(g.observe_privileged(0)[0], dtype="<f4").copy()
    f0 = np.frombuffer(obs_f, dtype="<f4")[None]
    before_real = PF.opponent_real_strength(priv_f[None])[0, seat - 1]
    before_seen = PF.opponent_seen_strength(f0)[0, seat - 1]
    x_obs0 = PF.obs_compact(f0)
    x_priv0 = PF.priv_compact(priv_f[None], f0)
    # 给下个对手注入一个战团：Σ(atk+hp) = 30 + 40 + 5 + 5 = 80
    rep = g.inject_board(seat, [[10, 30, 40], [11, 5, 5]], None)
    assert rep.get("applied"), rep
    obs_f1, obs_c1 = g.observe(0)
    assert obs_f1 == obs_f and obs_c1 == obs_c, "learner 的普通观测不应随对手真实战团改变"
    priv_f1 = np.frombuffer(g.observe_privileged(0)[0], dtype="<f4").copy()
    assert not np.array_equal(priv_f, priv_f1), "特权观测应随对手真实战团改变"
    after_real = PF.opponent_real_strength(priv_f1[None])[0, seat - 1]
    assert after_real == pytest.approx(before_real + 80, abs=1.0)
    # 紧凑特征：观测侧逐位不变；特权侧的「下个对手真实强度」按 log1p 变化
    assert np.array_equal(PF.obs_compact(f0), x_obs0)
    x_priv1 = PF.priv_compact(priv_f1[None], f0)
    col = {n: i for i, n in enumerate(PF.PRIV_COMPACT_NAMES)}
    assert x_priv1[0, col["next_real_strength"]] == pytest.approx(np.log1p(after_real), abs=1e-3)
    assert x_priv0[0, col["next_real_strength"]] == pytest.approx(np.log1p(before_real), abs=1e-3)
    assert x_priv1[0, col["next_real_n"]] == pytest.approx(x_priv0[0, col["next_real_n"]] + 2)
    assert x_priv1[0, col["next_real_taunt"]] == x_priv0[0, col["next_real_taunt"]]
    # 观测里「上次见到的」强度不变
    assert PF.opponent_seen_strength(f0)[0, seat - 1] == before_seen


# ── 6. DeepSets 输入 / fp16 ────────────────────────────────────────────────
def test_deepsets_inputs_shapes_and_masks():
    rng = np.random.default_rng(1)
    n = 5
    pf = np.zeros((n, PF.PRIV_FLOATS))
    for i in range(n):
        opp = pf[i, PF.PRIV_GLOBAL_F:].reshape(O.N_OPP, PF.PRIV_OPP_F)
        opp[i % O.N_OPP, PF.PRIV_OPP_HEAD_F + O.MINION_PRESENT] = 1.0
        h0 = PF.PRIV_OPP_HEAD_F + O.N_BOARD * O.MINION_F
        opp[i % O.N_OPP, h0 + 2 * O.ITEM_F + O.ITEM_PRESENT] = 1.0
    minions, mpresent = PF.priv_minions(pf)
    hands, hpresent = PF.priv_hands(pf)
    assert minions.shape == (n, O.N_OPP, O.N_BOARD, O.MINION_F) and mpresent.shape == minions.shape[:-1]
    assert hands.shape == (n, O.N_OPP, O.N_HAND, O.ITEM_F) and hpresent.shape == hands.shape[:-1]
    assert mpresent.sum() == n and hpresent.sum() == n
    assert (mpresent == (minions[..., O.MINION_PRESENT] > 0.5)).all()
    assert (hpresent == (hands[..., O.ITEM_PRESENT] > 0.5)).all()


def test_fp16_roundtrip_barely_changes_features():
    """日志以 fp16 存盘：标志位在 fp16 里精确，求和类特征只有 ~1e-3 的相对舍入。"""
    rng = np.random.default_rng(2)
    n = 32
    f = _obs(n)
    pf = _priv(n)
    for i in range(n):
        b = f[i, O.SLICE_BOARD].reshape(O.N_BOARD, O.MINION_F)
        for j in range(int(rng.integers(0, O.N_BOARD + 1))):
            b[j] = _minion(atk=int(rng.integers(1, 60)), hp=int(rng.integers(1, 60)),
                           tier=int(rng.integers(1, 7)), kw=tuple(int(k) for k in rng.integers(0, len(O.KEYWORD_NAMES), 2)))
        f[i, O.GLOBAL_FIELD_INDEX["gold"]] = int(rng.integers(0, 11)) / 10.0
        opp = pf[i, PF.PRIV_GLOBAL_F:].reshape(O.N_OPP, PF.PRIV_OPP_F)
        for k in range(O.N_OPP):
            opp[k, PF.PH["exists"]] = 1.0
            opp[k, PF.PH["alive"]] = float(rng.integers(0, 2))
            opp[k, PF.PH["is_next"]] = float(k == i % O.N_OPP)
            opp[k, PF.PH["hand_len"]] = int(rng.integers(0, 11)) / 10.0
            pb = opp[k, PF.PRIV_OPP_HEAD_F:PF.PRIV_OPP_HEAD_F + O.N_BOARD * O.MINION_F].reshape(
                O.N_BOARD, O.MINION_F)
            for j in range(int(rng.integers(0, O.N_BOARD + 1))):
                pb[j] = _minion(atk=int(rng.integers(1, 80)), hp=int(rng.integers(1, 80)),
                                tier=int(rng.integers(1, 7)), kw=(int(rng.integers(0, 2)),))
        pf[i, :9] = rng.integers(0, 2, 9).astype(float)
    f16 = f.astype(np.float16).astype(np.float64)
    pf16 = pf.astype(np.float16).astype(np.float64)
    assert np.allclose(PF.obs_compact(f), PF.obs_compact(f16), atol=0.01)   # 单个攻击/血量 ≤ 0.03 的舍入，7 个随从求和
    assert np.allclose(PF.priv_compact(pf, f), PF.priv_compact(pf16, f16), atol=0.01)
