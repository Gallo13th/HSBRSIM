"""AT (TavernGym) 数据/动作布局契约测试（layout v2）。

HSBRSIM 从 37.2.0.258741 起使用 layout v2：观测 **3317/124**（RESILIENT 追加为
第 13 个关键词位，MINION_F 31→32 / ITEM_F 40→41），动作仍是 **245**（0..244 与
AutoTavern 逐位一致，扩展段 245..273 只在 Python 声明）。

引擎侧 M1 落地前，与 ``hsbg_engine.layout()`` 对拍的用例会 skip 并说明原因；
Python 侧常量用例现在就应通过。
"""

from __future__ import annotations

import pytest

EXPECTED_OBS_FLOATS = 3317
EXPECTED_MINION_F = 32
EXPECTED_ITEM_F = 41
EXPECTED_PRIV_FLOATS = 4559
EXPECTED_PRIV_CARDS = 231


def test_at_action_layout_matches_engine():
    E = pytest.importorskip("hsbg_engine")
    layout = dict(E.layout())
    if layout.get("OBS_FLOATS") != EXPECTED_OBS_FLOATS:
        pytest.skip(
            f"引擎侧 layout v2 尚未落地（engine OBS_FLOATS={layout.get('OBS_FLOATS')}，"
            f"Python 期望 {EXPECTED_OBS_FLOATS}）；M1 engine-372 进行中")
    expected = {
        "N_SHOP": 8, "N_BOARD": 7, "N_HAND": 10, "N_CHOICE": 16, "N_POS": 8,
        "N_POWERS": 2, "N_OPP": 7, "PENDING_KINDS": 9,
        "A_END": 0, "A_REFRESH": 1, "A_FREEZE": 2, "A_UPGRADE": 3,
        "A_HERO_POWER": 4, "A_DARK_GIFT": 6, "A_CANCEL": 7,
        "A_BUY": 8, "A_SELL": 16, "A_ACTIVATE": 23, "A_CHOOSE": 30,
        "A_PLAY": 46, "A_MAGNETIZE": 126, "A_MOVE": 196,
        "N_ACTIONS": 245, "OBS_FLOATS": EXPECTED_OBS_FLOATS, "OBS_CARDS": 124,
        "MINION_F": EXPECTED_MINION_F, "ITEM_F": EXPECTED_ITEM_F,
    }
    for k, v in expected.items():
        assert layout[k] == v, (k, layout.get(k), v)
    assert E.PRIV_FLOATS == EXPECTED_PRIV_FLOATS
    assert E.PRIV_CARDS == EXPECTED_PRIV_CARDS

    assert E.action_name(0) == "EndTurn"
    assert E.action_name(1) == "Refresh"
    assert E.action_name(7) == "Cancel"
    assert E.action_name(8) == "Buy(0)"
    assert E.action_name(16) == "Sell(0)"
    assert E.action_name(23) == "Activate(0)"
    assert E.action_name(30) == "Choose(0)"
    assert E.action_name(46) == "Play { hand: 0, pos: 0 }"
    assert E.action_name(126) == "Magnetize { hand: 0, board: 0 }"
    assert E.action_name(196) == "Move { from: 0, to: 0 }"
    assert E.action_name(244) == "Move { from: 6, to: 6 }"


def test_at_obs_layout_matches_common():
    """Python 侧两处常量必须同源（不依赖引擎版本）。"""
    from hsbg.az.train.common import N_ACTIONS, OBS_CARDS, OBS_FLOATS
    from hsbg.env import obs_std as O
    assert N_ACTIONS == 245
    assert OBS_FLOATS == EXPECTED_OBS_FLOATS
    assert OBS_CARDS == 124
    assert O.MINION_F == EXPECTED_MINION_F
    assert O.ITEM_F == EXPECTED_ITEM_F
    assert O.OBS_FLOATS == EXPECTED_OBS_FLOATS
    assert O.N_CHOICE == 16
    assert O.N_POS == 8
    assert O.N_ACTIONS == 245
    assert len(O.KEYWORD_NAMES) == 13 and O.KEYWORD_NAMES[-1] == "RESILIENT"
    # 37.2 不改变动作空间：扩展段仍在 245..273
    assert O.N_ACTIONS + 29 == 274
