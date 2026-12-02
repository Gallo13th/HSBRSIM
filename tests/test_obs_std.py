"""标准观测（``hsbg.env.obs_std``）：layout v2（3317 floats + 124 cards）契约回归。

37.2.0.258741 起 RESILIENT 追加为第 13 个关键词位，``MINION_F 31→32``、
``ITEM_F 40→41``、``OBS_FLOATS 3227→3317``；``OBS_CARDS``/``N_ACTIONS`` 不变。
引擎侧 M1 落地前，与 ``hsbg_engine`` 对拍的用例会 **skip 并说明原因**（不是失败）。
"""

from __future__ import annotations

import numpy as np
import pytest

engine = pytest.importorskip("hsbg_engine")

from hsbg.env import obs_std as o  # noqa: E402

#: 引擎侧 layout v2 的期望值（M1 engine-372 落地后应满足）。
EXPECTED_OBS_FLOATS = 3317
EXPECTED_MINION_F = 32
EXPECTED_ITEM_F = 41
EXPECTED_PRIV_FLOATS = 4559
EXPECTED_PRIV_CARDS = 231
EXPECTED_N_CARDS = 4294


def test_layout_v2_python_constants():
    """Python 侧常量先于引擎落地；不依赖引擎版本。"""
    assert o.OBS_FLOATS == EXPECTED_OBS_FLOATS
    assert o.MINION_F == EXPECTED_MINION_F
    assert o.ITEM_F == EXPECTED_ITEM_F
    assert o.OBS_CARDS == 124
    assert o.N_ACTIONS == 245
    assert o.LAYOUT_VERSION == "hsbg.obs.layout.v2"
    assert o.PRIV_FLOATS_REFERENCE == EXPECTED_PRIV_FLOATS
    assert o.PRIV_CARDS_REFERENCE == EXPECTED_PRIV_CARDS
    assert len(o.KEYWORD_NAMES) == 13
    assert o.KEYWORD_NAMES[-1] == "RESILIENT"
    assert o.MINION_KEYWORDS == 8
    assert o.MINION_RACES == 8 + 13
    assert o.N_CARDS_REFERENCE == EXPECTED_N_CARDS
    # 32 = 8 头字段 + 13 关键词 + 11 种族；41 = 9 头字段 + 32
    assert o.MINION_F == 8 + len(o.KEYWORD_NAMES) + len(o.RACE_NAMES)
    assert o.ITEM_F == 9 + o.MINION_F


def test_layout_matches_engine():
    theirs = tuple(tuple(x) for x in engine.layout())
    engine_floats = int(dict(theirs)["OBS_FLOATS"])
    if engine_floats != EXPECTED_OBS_FLOATS:
        pytest.skip(
            f"引擎侧 layout v2 尚未落地（engine OBS_FLOATS={engine_floats}，"
            f"Python 期望 {EXPECTED_OBS_FLOATS}）；M1 engine-372 进行中，"
            f"落地后本用例会逐项对拍")
    ours = tuple(o.layout())
    assert ours == theirs
    assert o.OBS_FLOATS == engine.OBS_FLOATS == EXPECTED_OBS_FLOATS
    assert o.MINION_F == EXPECTED_MINION_F
    assert o.ITEM_F == EXPECTED_ITEM_F
    assert o.OBS_CARDS == engine.OBS_CARDS == 124
    assert engine.N_ACTIONS == 245
    assert engine.PRIV_FLOATS == EXPECTED_PRIV_FLOATS
    assert engine.PRIV_CARDS == EXPECTED_PRIV_CARDS


def test_n_cards_reference_matches_engine_when_available():
    """N_CARDS_REFERENCE 是文档基线；引擎升到 37.2 后必须与它一致。"""
    n_cards = int(getattr(engine, "N_CARDS", 0) or 0)
    if n_cards != EXPECTED_N_CARDS:
        pytest.skip(
            f"引擎侧 N_CARDS={n_cards} != {EXPECTED_N_CARDS}（37.2 数据/引擎未落地）")
    assert o.N_CARDS_REFERENCE == n_cards


def test_decode_blocks_shapes():
    features = np.zeros(o.OBS_FLOATS, dtype=np.float32)
    cards = np.zeros(o.OBS_CARDS, dtype=np.int32)
    blocks = o.decode_blocks(features, cards)
    assert blocks["global"].shape == (o.GLOBAL_F,)
    assert blocks["board_minions"].shape == (o.N_BOARD, o.MINION_F) == (7, 32)
    assert blocks["hand_items"].shape == (o.N_HAND, o.ITEM_F) == (10, 41)
    assert blocks["shop_items"].shape == (o.N_SHOP, o.ITEM_F) == (8, 41)
    assert blocks["choice_items"].shape == (o.N_CHOICE, o.ITEM_F) == (16, 41)
    assert blocks["opponent_boards"].shape == (o.N_OPP, o.N_BOARD, o.MINION_F)
    with pytest.raises(ValueError):
        o.decode_blocks(np.zeros(3, dtype=np.float32), cards)
    # 旧 3227 维必须被拒绝（不能静默接受 layout v1）
    with pytest.raises(ValueError):
        o.decode_blocks(np.zeros(3227, dtype=np.float32), cards)


def test_obs_std_declares_auto_tavern_contract():
    names = [name for name, _ in o.layout()]
    assert len(names) == 32
    assert names[0] == "MINION_F"
    assert "N_BOARD" in names and "N_HAND" in names and "N_SHOP" in names
    layout = dict(o.layout())
    assert layout["OBS_FLOATS"] == EXPECTED_OBS_FLOATS
    assert layout["MINION_F"] == EXPECTED_MINION_F
    assert layout["ITEM_F"] == EXPECTED_ITEM_F
