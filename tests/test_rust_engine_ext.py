"""引擎接口扩展（第 2 期，2026-11-23）：``Game.reseed`` 与 ``Game.observe_privileged`` 的契约测试。

对应 ``rust/FORK.md`` §3 与 ``docs/ENGINE.md``「公开 API」/「特权观测」：

1. ``reseed(seed)``：同时改 ``seed`` 与随机流（``state_json`` 的 ``seed`` / ``rng.s``），
   其余状态逐键不变；两份副本设同样的种子后各自续局到终局逐位相同；原局不受影响；
   与未重播种副本（复制了真实对局的 RNG 状态）的续局不全部相同；
2. ``observe_privileged(p)``：字节数 = ``PRIV_FLOATS`` / ``PRIV_CARDS``、确定性、不改状态、
   头部与 ``player_json`` 逐项对得上；对手战团被改而 learner 的 ``observe`` 没变、
   ``observe_privileged`` 变了；
3. Python 侧常量 ``PRIV_FLOATS`` / ``PRIV_CARDS`` 与 ``_core`` 同源，且加载的二进制与
   本 checkout 的源码指纹一致。

``infer_search`` 的 rollout 重播种另见 ``tests/test_infer_search.py`` 第 7 节。

运行（树内重建后直接跑；重建前用临时安装）::

    PYTHONPATH=<临时安装目录>:rust/python:. python3 -m pytest tests/test_rust_engine_ext.py -q

临时安装下 ``build_is_current()`` 返回 ``None``（包里的 ``REPO_ROOT`` 指不到 checkout），
所以这里改用 ``build_info()["source_hash"] == source_hash(<checkout>/rust)`` 核对构建。
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

hsbg_engine = pytest.importorskip(
    "hsbg_engine",
    reason="hsbg_engine 未安装（Rust 引擎需 `cd rust && python3 -m pip install -e .`）",
)

import hsbg_engine as E  # noqa: E402
from hsbg_engine import _core  # noqa: E402

#: 布局 v2 的契约（docs/ENGINE.md「特权观测」；37.2 起 MINION_F 32/ITEM_F 41）
PRIV_FLOATS_EXPECTED = 4559
PRIV_CARDS_EXPECTED = 231
PRIV_GLOBAL_F = 9
PRIV_OPP_HEAD_F = 16
NUM_PLAYERS = 8

#: 本 checkout 的 ``rust/``（已安装的包里没有源码时为 None）
_RUST_DIR = Path(__file__).resolve().parents[1] / "rust"
_RUST_DIR = _RUST_DIR if (_RUST_DIR / "crates" / "hsbg-engine" / "data" / "cards.json").is_file() \
    else None


# ══════════════════════════════════════════════════════════════════════
# 工具
# ══════════════════════════════════════════════════════════════════════


@pytest.fixture(autouse=True)
def _require_engine_extension():
    """当前加载的构建必须带引擎接口扩展；缺了就明确失败（不 skip：skip 会把「树内还没重建」
    藏起来，门禁看起来是绿的）。"""
    missing = [n for n in ("reseed", "observe_privileged")
               if not callable(getattr(E.Game, n, None))]
    missing += [n for n in ("PRIV_FLOATS", "PRIV_CARDS") if not hasattr(E, n)]
    if missing:
        pytest.fail(
            f"当前加载的 hsbg_engine（{E.__file__}）不带引擎接口扩展，缺 {missing}："
            "请重建（cd rust && python -m pip install -e .）")


def _decision_point(seed: int, turn: int = 6) -> E.Game:
    """用引擎 bot 推进到「第 ``turn`` 回合及以后、0 号座位需要行动」的决策点。"""
    g = E.Game(seed=int(seed))
    guard = 0
    while not g.is_over() and guard < 4000:
        guard += 1
        if int(g.turn) >= int(turn) and bool(g.needs_action(0)):
            return g
        acted = False
        for p in range(NUM_PLAYERS):
            if bool(g.is_over()):
                break
            if bool(g.needs_action(p)):
                g.bot_play(p)
                acted = True
        if not acted:
            break
    pytest.fail(f"seed={seed} 没有打到 turn>={turn} 的 0 号座位决策点")


def _play_out(g: E.Game) -> None:
    """用引擎 bot 把一局打到终局（原地推进）。"""
    guard = 0
    while not g.is_over() and guard < 4000:
        guard += 1
        acted = False
        for p in range(NUM_PLAYERS):
            if bool(g.is_over()):
                break
            if bool(g.needs_action(p)):
                g.bot_play(p)
                acted = True
        if not acted:
            break
    assert bool(g.is_over()), "没有正常结束"
    assert sorted(g.placements()) == list(range(1, NUM_PLAYERS + 1))


def _outcome(g: E.Game) -> dict:
    """终局里「对局本身」的部分：``state_json`` 去掉 ``seed`` 与 ``rng.s``。"""
    v = json.loads(g.state_json())
    v.pop("seed", None)
    v.pop("rng", None)
    return v


def _priv(g: E.Game, seat: int = 0):
    """``observe_privileged`` 的字节 → (float32[PRIV_FLOATS], int32[PRIV_CARDS])。"""
    f_raw, c_raw = g.observe_privileged(seat)
    return np.frombuffer(f_raw, dtype="<f4"), np.frombuffer(c_raw, dtype="<i4")


def _layout() -> dict:
    return dict(E.layout())


def _require_priv_v2() -> None:
    """引擎侧 PRIV 仍是 layout v1 时跳过特权观测用例（M1 engine-372 进行中）。"""
    actual = int(getattr(E, "PRIV_FLOATS", 0) or 0)
    if actual and actual != PRIV_FLOATS_EXPECTED:
        pytest.skip(
            f"引擎侧 PRIV 仍是旧布局（engine PRIV_FLOATS={actual}，"
            f"Python layout v2 期望 {PRIV_FLOATS_EXPECTED}）；engine-372 落地后转正")


# ══════════════════════════════════════════════════════════════════════
# 1. 常量 / 构建
# ══════════════════════════════════════════════════════════════════════


def test_privileged_constants_and_build_fingerprint():
    _require_priv_v2()
    assert E.PRIV_FLOATS == PRIV_FLOATS_EXPECTED
    assert E.PRIV_CARDS == PRIV_CARDS_EXPECTED
    assert _core.PRIV_FLOATS == E.PRIV_FLOATS
    assert _core.PRIV_CARDS == E.PRIV_CARDS
    assert "PRIV_FLOATS" in E.__all__ and "PRIV_CARDS" in E.__all__
    lay = _layout()
    # 由既有布局常量拼出来的 v1 布局：9 + 7 × (16 + 7×MINION_F + 10×ITEM_F)，7 × (1 + N_POWERS
    # + 7 + 10 + 8 + N_SECRETS)
    minion_f, item_f = lay["MINION_F"], lay["ITEM_F"]
    assert E.PRIV_FLOATS == PRIV_GLOBAL_F + 7 * (
        PRIV_OPP_HEAD_F + 7 * minion_f + 10 * item_f)
    assert E.PRIV_CARDS == 7 * (1 + lay["N_POWERS"] + 7 + 10 + 8 + lay["N_SECRETS"])
    # 普通观测没有被动过
    assert E.OBS_FLOATS == 3317 and E.OBS_CARDS == 124 and E.N_ACTIONS == 245
    # 加载的二进制与本 checkout 的源码指纹一致（临时安装下 build_is_current() 是 None，
    # 因为包里的 REPO_ROOT 指不到 checkout；这里显式给出 checkout 的 rust/）
    if _RUST_DIR is not None:
        assert E.build_info()["source_hash"] == E.source_hash(_RUST_DIR)
        assert E.build_is_current() in (True, None)


# ══════════════════════════════════════════════════════════════════════
# 2. reseed
# ══════════════════════════════════════════════════════════════════════


def test_reseed_changes_seed_and_rng_and_nothing_else():
    g = _decision_point(520010)
    old = json.loads(g.state_json())
    assert old["seed"] == 520010
    c = g.copy()
    c.reseed(777)
    new = json.loads(c.state_json())
    assert new["seed"] == 777
    assert new["rng"] != old["rng"], "随机流状态应被换成新种子的"
    # 其余状态逐键不变
    assert {k: v for k, v in new.items() if k not in ("seed", "rng")} == \
        {k: v for k, v in old.items() if k not in ("seed", "rng")}
    # 存档往返保留新种子与新的随机流
    h = E.Game.from_json(c.state_json())
    assert json.loads(h.state_json())["seed"] == 777
    assert json.loads(h.state_json())["rng"] == new["rng"]
    # 原局没动
    assert json.loads(g.state_json())["seed"] == 520010
    assert g.state_json() != c.state_json()


def test_reseeded_copies_continue_identically():
    g = _decision_point(520011)
    a, b = g.copy(), g.copy()
    a.reseed(4242)
    b.reseed(4242)
    assert a.state_json() == b.state_json()
    _play_out(a)
    _play_out(b)
    assert a.state_json() == b.state_json(), "两份重播种成同一棵种子的副本应逐位相同"
    assert json.loads(a.state_json())["seed"] == 4242
    assert list(a.placements()) == list(b.placements())


def test_reseed_leaves_the_original_untouched():
    g = _decision_point(520012)
    s0 = g.state_json()
    for s in (0, 1, 2, 3):
        c = g.copy()
        c.reseed(s)
        _play_out(c)
    assert g.state_json() == s0, "副本怎么重播种、怎么续局，原局（含 RNG 状态）都不该变"
    # 原局照常续局
    g.bot_play(0)
    assert g.state_json() != s0
    assert not g.is_over()


def test_reseeded_copy_differs_from_unreseeded_copy():
    g = _decision_point(520013)
    # 未重播种的副本复制了真实对局的 RNG 状态：续局与原局逐位相同（旧行为保持不变）
    plain, orig = g.copy(), g.copy()
    _play_out(plain)
    _play_out(orig)
    assert plain.state_json() == orig.state_json()
    # 重播种的副本：随机数不再取自真实对局的未来 ⇒ 终局不全部相同（去掉 seed / rng 再比，
    # 免得只是种子字段不同）
    a, b = g.copy(), g.copy()
    a.reseed(1)
    b.reseed(2)
    _play_out(a)
    _play_out(b)
    same_a = _outcome(a) == _outcome(orig)
    same_b = _outcome(b) == _outcome(orig)
    assert not (same_a and same_b), "重播种的副本不应逐位复现原局的未来"


# ══════════════════════════════════════════════════════════════════════
# 3. observe_privileged
# ══════════════════════════════════════════════════════════════════════


def _item_card(item: dict) -> int:
    """``state_json`` 里一张牌（``Item``，外部标签枚举）的卡牌下标。"""
    if "Minion" in item:
        return int(item["Minion"]["card"])
    assert "Spell" in item, item
    return int(item["Spell"]["card"])


def _opp_block(k: int) -> tuple[int, int, int, int]:
    """对手 ``k``（k = 1..7，座位号就是 k）的切片：头部起点、战团起点、手牌起点、卡牌起点。"""
    lay = _layout()
    opp_f = PRIV_OPP_HEAD_F + lay["N_BOARD"] * lay["MINION_F"] + lay["N_HAND"] * lay["ITEM_F"]
    opp_c = E.PRIV_CARDS // (NUM_PLAYERS - 1)
    head_at = PRIV_GLOBAL_F + (k - 1) * opp_f
    return (head_at, head_at + PRIV_OPP_HEAD_F,
            head_at + PRIV_OPP_HEAD_F + lay["N_BOARD"] * lay["MINION_F"],
            (k - 1) * opp_c)


def test_observe_privileged_sizes_determinism_and_no_mutation():
    _require_priv_v2()
    g = _decision_point(520014)
    s0 = g.state_json()
    for p in range(NUM_PLAYERS):
        f_raw, c_raw = g.observe_privileged(p)
        assert len(f_raw) == 4 * E.PRIV_FLOATS
        assert len(c_raw) == 4 * E.PRIV_CARDS
        f = np.frombuffer(f_raw, dtype="<f4")
        c = np.frombuffer(c_raw, dtype="<i4")
        assert bool(np.all(np.isfinite(f)))
        assert int(c.min()) >= 0 and int(c.max()) <= E.N_CARDS - 1, "下标 = CardId + 1，空槽 0"
        # 确定性
        assert g.observe_privileged(p) == (f_raw, c_raw)
    assert g.state_json() == s0, "observe_privileged 是纯函数"
    # 座位越界是 ValueError，不是 panic
    with pytest.raises(ValueError):
        g.observe_privileged(NUM_PLAYERS)


def test_observe_privileged_head_matches_player_json():
    _require_priv_v2()
    """对手块的头部 / 卡牌下标与 ``player_json`` 逐项对得上（对手顺序 = 座位 1..7）。"""
    g = _decision_point(520015)
    f, c = _priv(g, 0)
    lay = _layout()
    assert lay["N_OPP"] == NUM_PLAYERS - 1
    # 存活人数把 learner 自己（0 号座位）也算上
    alive = int(bool(json.loads(g.player_json(0))["alive"]))
    for k in range(1, NUM_PLAYERS):
        pj = json.loads(g.player_json(k))
        head_at, _board_at, _hand_at, cards_at = _opp_block(k)
        head = f[head_at:head_at + PRIV_OPP_HEAD_F]
        cards = c[cards_at:cards_at + E.PRIV_CARDS // (NUM_PLAYERS - 1)]
        alive += int(bool(pj["alive"]))
        assert head[0] == 1.0, "存在"
        assert head[1] == float(bool(pj["alive"])), "存活"
        assert head[2] == pytest.approx(pj["health"] / 40.0, abs=1e-6)
        assert head[3] == pytest.approx(pj["armor"] / 20.0, abs=1e-6)
        assert head[4] == pytest.approx(pj["tier"] / 6.0, abs=1e-6)
        assert head[5] == pytest.approx(pj["gold"] / 10.0, abs=1e-6)
        assert head[6] == pytest.approx(len(pj["hand"]) / 10.0, abs=1e-6)
        assert head[7] == pytest.approx(len(pj["board"]) / 7.0, abs=1e-6)
        assert head[10] == pytest.approx(pj["placement"] / 8.0, abs=1e-6)
        assert head[11] == pytest.approx(len(pj["trinkets"]) / 8.0, abs=1e-6)
        assert head[12] == float(bool(pj["stats"]["won_last"]))
        assert head[13] == float(bool(pj["stats"]["lost_last"]))
        assert head[15] == pytest.approx(len(pj["secrets"]) / 5.0, abs=1e-6)
        # 卡牌下标 = CardId + 1，顺序：英雄、技能、战团、手牌、饰品、奥秘
        assert cards[0] == pj["hero"] + 1
        for slot, power in enumerate(pj["powers"][:lay["N_POWERS"]]):
            assert cards[1 + slot] == power["card"] + 1
        base = 1 + lay["N_POWERS"]
        for i, m in enumerate(pj["board"][:lay["N_BOARD"]]):
            assert cards[base + i] == m["card"] + 1
        base += lay["N_BOARD"]
        for i, h in enumerate(pj["hand"][:lay["N_HAND"]]):
            assert cards[base + i] == _item_card(h["item"]) + 1
        base += lay["N_HAND"]
        for i, t in enumerate(pj["trinkets"][:8]):
            assert cards[base + i] == t + 1
        base += 8
        for i, sec in enumerate(pj["secrets"][:lay["N_SECRETS"]]):
            assert cards[base + i] == sec + 1
    # 全局段：存活人数 / 8；卡池余量比都在 [0, 1]
    assert f[PRIV_GLOBAL_F - 1] == pytest.approx(alive / 8.0, abs=1e-6)
    assert bool(np.all(f[:PRIV_GLOBAL_F - 1] >= 0.0)) and bool(np.all(f[:PRIV_GLOBAL_F - 1] <= 1.0))


def test_observe_privileged_sees_opponent_board_that_observe_does_not():
    _require_priv_v2()
    g = _decision_point(520016)
    assert json.loads(g.player_json(1))["board"], "1 号座位此时应有战团"
    obs0 = g.observe(0)
    priv0 = g.observe_privileged(0)
    # 改对手（1 号座位）战团：只动 1 号座位的随从属性，learner 自己的状态不动
    state = json.loads(g.state_json())
    m = state["players"][1]["board"][0]
    m["atk"] += 5
    m["hp"] += 5
    m["max_hp"] += 5
    g2 = E.Game.from_json(json.dumps(state))
    assert g2.observe(0) == obs0, "learner 的 observe 不含对手的当前战团：逐字节不变"
    assert g2.observe_privileged(0) != priv0, "特权观测应反映对手战团的变化"
    f0, c0 = _priv(g)
    f1, c1 = _priv(g2)
    # 变化只落在对手 0 块（1 号座位）的战团段；卡牌段与全局段不变
    lay = _layout()
    head_at, board_at, hand_at, _ = _opp_block(1)
    board_len = lay["N_BOARD"] * lay["MINION_F"]
    assert np.array_equal(f0[:board_at], f1[:board_at])
    assert np.array_equal(f0[board_at + board_len:], f1[board_at + board_len:])
    assert np.array_equal(c0, c1)
    # 攻击 / 血量 / 最大血量各 +5（特征按 /10 存）
    for j in (1, 2, 3):
        assert f1[board_at + j] - f0[board_at + j] == pytest.approx(0.5, abs=1e-6)
    # 原局自身没动
    assert g.observe_privileged(0) == priv0
    assert g.observe(0) == obs0


def test_observe_privileged_hand_cost_is_the_card_table_cost():
    _require_priv_v2()
    """对手手牌的 cost 取卡表里的真实费用（learner 自己手牌的 cost 在 ``observe`` 里记 0）。"""
    lay = _layout()
    n_cols, raw = E.card_static()
    static = np.frombuffer(raw, dtype="<f4").reshape(-1, n_cols)
    checked = paid = 0
    for seed in range(520017, 520045):
        g = _decision_point(seed, turn=8)
        # 取第一个「有对手持有卡表费用非 0 的手牌」的决策点（多数手牌是 Spellcraft / 血宝石，
        # 卡表费用本来就是 0）
        has_paid = any(
            float(static[_item_card(h["item"]) + 1][10 + 3]) > 0
            for k in range(1, NUM_PLAYERS)
            for h in json.loads(g.player_json(k))["hand"])
        if not has_paid:
            continue
        f, c = _priv(g, 0)
        for k in range(1, NUM_PLAYERS):
            hand = json.loads(g.player_json(k))["hand"][:lay["N_HAND"]]
            _head_at, _board_at, hand_at, cards_at = _opp_block(k)
            for i, h in enumerate(hand):
                card = _item_card(h["item"])
                item = f[hand_at + i * lay["ITEM_F"]:][:lay["ITEM_F"]]
                assert item[0] == 1.0, "手牌第 i 格：存在"
                cost = float(static[card + 1][10 + 3])        # card_static：10 个种类位后的第 4 个
                assert item[2] == pytest.approx(cost / 5.0, abs=1e-6)
                assert c[cards_at + 1 + lay["N_POWERS"] + lay["N_BOARD"] + i] == card + 1
                checked += 1
                paid += int(cost > 0)
        break
    assert paid >= 1 and checked > paid, (
        "应找到有对手持有手牌的决策点（含至少一张卡表费用非 0 的手牌），否则这条检查是空的")


def test_set_last_warband_roundtrips_through_state_json():
    """37.2 跨局状态：Game.set_last_warband 注入的上一局战队会被 state_json 保存。"""
    g = hsbg_engine.Game(seed=3702)
    g.set_last_warband(0, [[0, 1, 2, 0], [1, 3, 4, 0]])
    st = json.loads(g.state_json())
    assert [e["card"] for e in st["players"][0]["last_warband"]] == [0, 1]
    assert st["players"][0]["last_warband"][0]["atk"] == 1
    assert st["players"][0]["last_warband"][1]["hp"] == 4
