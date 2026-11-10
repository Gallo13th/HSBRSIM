"""``scripts/comp_run2.py``（规格驱动沙盒执行器）的单元测试。

覆盖任务要求的四点：
1. 动作编码：`A_PLAY + hand*N_POS + pos`（hand=2,pos=3 → 46+2*8+3；法术 pos=0），
   以及 buy/sell/magnetize/move 的编码与 actions.rs 一致；
2. 回合记录：以 `state_json().turn` 推进，逐回合只记一次盘面；
3. 单套有上限不跑飞：每回合买 ≤12、循环 ≤8、动作 ≤500；
4. 三态判定：OK / WEAK / IMPL_ERR / POOL_MISSING 都有明确触发条件。

只跑 1–2 回合的小样本，CPU、无训练、无 checkpoint。
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

E = pytest.importorskip("hsbg_engine")

ROOT = Path(__file__).resolve().parent.parent
_MOD_NAME = "_comp_run2_under_test"


def _load_module():
    """以 importlib 加载 scripts/comp_run2.py，并注册到 sys.modules。

    Python 3.14 的 dataclass 需要 `sys.modules[cls.__module__]` 存在，
    所以必须先注册再 exec_module。
    """
    if _MOD_NAME in sys.modules:
        return sys.modules[_MOD_NAME]
    spec = importlib.util.spec_from_file_location(_MOD_NAME, ROOT / "scripts" / "comp_run2.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[_MOD_NAME] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def m():
    return _load_module()


def _spec(m, sid: str) -> dict:
    for s in m.SPECS:
        if str(s.get("id")) == sid:
            return s
    raise AssertionError(f"spec {sid} missing")


def _fresh_game(m, seed: int = 1000):
    """英雄选择 → 解待选 → 6 本/999 金/999 血 → 清空手牌与盘面。"""
    g = E.Game(int(seed), m.CFG)
    for _ in range(200):
        st = json.loads(g.state_json())
        if st.get("phase") != "HeroSelect":
            break
        for q in range(8):
            if not g.needs_action(q):
                continue
            if q == 0:
                legal = [i for i, v in enumerate(g.legal_mask(0)) if v]
                if legal:
                    g.step(0, min(legal))
            else:
                g.bot_play(q)
    while json.loads(g.player_json(0)).get("pending"):
        legal = [i for i, v in enumerate(g.legal_mask(0)) if v]
        if not legal:
            break
        g.step(0, min(legal))
    g.debug(json.dumps({"cmd": "set_player", "p": 0, "tier": 6, "gold": 999,
                        "health": 999, "free_refreshes": 99}))
    g.debug(json.dumps({"cmd": "clear_zone", "p": 0, "zone": "hand"}))
    g.debug(json.dumps({"cmd": "clear_zone", "p": 0, "zone": "board"}))
    return g


def _legal(g, p: int = 0) -> set[int]:
    return {i for i, v in enumerate(g.legal_mask(p)) if v}


def _hand_names(m, g) -> list[str]:
    out = []
    for h in json.loads(g.player_json(0)).get("hand") or []:
        item = h.get("item") or {}
        mi = item.get("Minion") or item.get("Spell") or {}
        out.append(m.name_of(int(mi.get("card") or 0)))
    return out


# ---------------------------------------------------------------------------
# 1. 动作编码
# ---------------------------------------------------------------------------
def test_action_space_matches_engine(m):
    assert E.N_ACTIONS == 245
    assert m.N_ACTIONS == 245
    assert (m.A_END, m.A_BUY, m.A_SELL, m.A_ACTIVATE, m.A_CHOOSE,
            m.A_PLAY, m.A_MAGNETIZE, m.A_MOVE) == (0, 8, 16, 23, 30, 46, 126, 196)


def test_play_action_encoding(m):
    # 任务里点名的例子：hand=2, pos=3 → 46 + 2*8 + 3 = 65
    assert m.play_action(2, 3) == 46 + 2 * 8 + 3 == 65
    # 法术 pos 固定 0
    assert m.spell_action(4) == 46 + 4 * 8 == 78
    assert m.play_action(0, 0) == 46
    assert m.play_action(9, 7) == 46 + 9 * 8 + 7
    # 旧版 `A_PLAY + hand` 只在 hand=0 时偶然正确，hand=2 时完全不是同一动作
    assert m.play_action(2, 0) == 62 != 46 + 2
    # 越界要报错，避免静默打错位置
    with pytest.raises(AssertionError):
        m.play_action(10, 0)
    with pytest.raises(AssertionError):
        m.play_action(0, 8)


def test_buy_sell_magnetize_move_encoding(m):
    assert m.buy_action(0) == 8
    assert m.buy_action(7) == 15
    assert m.sell_action(0) == 16
    assert m.sell_action(6) == 22
    assert m.magnetize_action(0, 0) == 126
    assert m.magnetize_action(1, 4) == 126 + 1 * 7 + 4
    assert m.magnetize_action(3, 6) == 126 + 3 * 7 + 6
    assert m.move_action(2, 5) == 196 + 2 * 7 + 5
    assert m.choose_action(3) == 33


def test_play_action_plays_the_right_hand_card(m):
    """编码必须真的落到 hand[2] 上，而不是 hand[0] 的别的位置。"""
    g = _fresh_game(m)
    # 三张不同的 1 本小兵，按顺序进手牌（同名牌会合并成三连，所以用三种）
    for card_id in ("BG31_330", "BG23_357", "BG25_010"):
        r = json.loads(g.debug(json.dumps(
            {"cmd": "add_minion", "p": 0, "zone": "hand", "card": card_id})))
        assert r.get("ok") is True, card_id
    hand_before = _hand_names(m, g)
    assert len(hand_before) == 3
    target = hand_before[2]
    a = m.play_action(2, 0)
    assert a in _legal(g), "hand[2] 的打出动作应当合法"
    g.step(0, a)
    hand_after = _hand_names(m, g)
    board = [m.name_of(int(x.get("card") or 0))
             for x in json.loads(g.player_json(0)).get("board") or []]
    assert target in board, f"hand[2]={target} 应该被摆上场，实际 board={board}"
    assert target not in hand_after


# ---------------------------------------------------------------------------
# 2. 回合记录 + 3. 上限
# ---------------------------------------------------------------------------
def test_turn_by_turn_recording_and_caps(m):
    rec = m.run_comp(_spec(m, "04"), turns=2)
    turns = rec["turns"]
    assert len(turns) == 2, f"应记录 2 个回合，实际 {len(turns)}"
    assert [t["turn"] for t in turns] == [1, 2], "回合号应以 state_json.turn 为准连续递增"
    for t in turns:
        assert t["strength"] >= 0
        assert isinstance(t["board"], list)
        assert t["board"], "每回合盘面不应为空"
        assert 0 <= t["benef"] <= 7
        assert t["buys"] <= m.MAX_BUYS_PER_TURN
        assert t["cycles"] <= m.MAX_CYCLES_PER_TURN
        assert t["actions"] <= m.MAX_ACTIONS_PER_TURN
        assert t["spells"] <= m.MAX_SPELL_CASTS_PER_TURN
    # 两回合的盘面记录必须是不同回合（旧版用 needs_action 判回合会重复记同一盘面）
    assert turns[0]["turn"] != turns[1]["turn"]


def test_run_comp_is_bounded_and_reproducible(m):
    r1 = m.run_comp(_spec(m, "01"), turns=2)
    r2 = m.run_comp(_spec(m, "01"), turns=2)
    for rec in (r1, r2):
        assert len(rec["turns"]) == 2
        total_buys = sum(t["buys"] for t in rec["turns"])
        assert total_buys <= 2 * m.MAX_BUYS_PER_TURN
        assert all(t["actions"] <= m.MAX_ACTIONS_PER_TURN for t in rec["turns"])
        assert rec["inject_fail"] == 0, rec["step_errors"][:3]
    # 同 seed + 同动作序列应逐位一致
    assert [t["strength"] for t in r1["turns"]] == [t["strength"] for t in r2["turns"]]


# ---------------------------------------------------------------------------
# 4. 三态判定
# ---------------------------------------------------------------------------
def _rec(turns, benef_need=3, missing=None, structural=None):
    return {
        "turns": turns,
        "min_count": benef_need,
        "missing": missing or [],
        "structural": structural or [],
    }


def _turn(strength, benef, n=1):
    return {"turn": n, "strength": strength, "benef": benef}


def test_judge_ok(m):
    verdict, reason = m.judge(_rec([_turn(10, 1), _turn(100, 3)], benef_need=3))
    assert verdict == "OK", reason


def test_judge_weak_growth(m):
    verdict, reason = m.judge(_rec([_turn(100, 4), _turn(150, 4)], benef_need=3))
    assert verdict == "WEAK"
    assert "成长" in reason and "2×" in reason.replace("2x", "2×")


def test_judge_weak_beneficiary(m):
    verdict, reason = m.judge(_rec([_turn(10, 1), _turn(100, 2)], benef_need=3))
    assert verdict == "WEAK"
    assert "受益" in reason


def test_judge_impl_err(m):
    verdict, reason = m.judge(_rec([_turn(10, 3), _turn(100, 3)],
                                   structural=["注入失败 1 次"]))
    assert verdict == "IMPL_ERR"
    assert "注入失败" in reason


def test_judge_pool_missing(m):
    verdict, reason = m.judge(_rec([], missing=["极性B-Box拳手"]))
    assert verdict == "POOL_MISSING"
    assert "极性B-Box拳手" in reason


# ---------------------------------------------------------------------------
# 规格编译 / 种子池
# ---------------------------------------------------------------------------
def test_compile_spec_01(m):
    comp = m.compile_spec(_spec(m, "01"))
    names = lambda cids: {m.name_of(c) for c in cids}  # noqa: E731
    assert "自动起床号" in names(comp.keep_order)
    assert "复映无人机" in names(comp.keep_order)
    assert "上进的逃兵" in names(comp.cycle)
    assert "财富悬赏令" in names(comp.spells)
    # 优先级：放大器(100) > 纯经济件(40)
    assert comp.keep_all[m._pick_card("复映无人机")["cid"]] == 100
    assert comp.keep_all[m._pick_card("空军上将罗杰斯")["cid"]] == 40


def test_find_seed_covers_required_cards(m):
    comp = m.compile_spec(_spec(m, "04"))
    seed, missing, _ = m.find_seed(comp)
    assert seed is not None and not missing
    st = json.loads(E.Game(int(seed), m.CFG).state_json())
    uni = set(int(x) for x in st["universe"])
    spells = set(int(x) for x in st["spell_universe"])
    for cid in comp.required:
        if m.is_minion(cid):
            assert cid in uni, m.name_of(cid)
        elif m.is_spell(cid):
            assert cid in spells, m.name_of(cid)


def test_pool_missing_for_unavailable_card(m):
    """把当前卡池不可得的 7 本卡写进必需卡 → 应判 POOL_MISSING。"""
    fake = {
        "id": "T1", "name": "fake-pool",
        "beneficiary": {"kind": "race", "value": "MECHANICAL", "min_count": 1},
        "loops": [{"name": "x", "phase": [1, 99], "buy": ["极性B-Box拳手"],
                   "keep": [], "play_then_sell": True}],
        "econ": [], "amplifiers": [],
    }
    comp = m.compile_spec(fake)
    seed, missing, _ = m.find_seed(comp)
    assert seed is None
    assert any("极性B-Box" in x for x in missing)
    rec = m.run_comp(fake, turns=1)
    assert rec["verdict"] == "POOL_MISSING"


def test_beneficiary_count_race_and_card(m):
    comp = m.compile_spec(_spec(m, "01"))
    mech = [c["cid"] for c in m.CAT.values()
            if c.get("kind") == "minion" and "MECHANICAL" in (c.get("races") or [])]
    assert comp.beneficiary_count(mech[:3] + [m._pick_card("布莱恩·铜须")["cid"]]) == 3

    comp3 = m.compile_spec(_spec(m, "03"))
    gate = m._pick_card("守门融合怪")["cid"]
    assert comp3.beneficiary_count([gate, gate]) == 2
    assert comp3.beneficiary_count([]) == 0
