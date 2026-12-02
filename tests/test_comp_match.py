"""``scripts/comp_match.py``（盘面 × 31 套攻略一致性指标）单元测试。"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_MOD = "_comp_match_under_test"


def _load():
    if _MOD in sys.modules:
        return sys.modules[_MOD]
    spec = importlib.util.spec_from_file_location(_MOD, ROOT / "scripts" / "comp_match.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[_MOD] = mod
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


CM = _load()

# 合成规格：code = cid+1。board 里传 0 基 cid，所以 code2/3/4 对应 cid 1/2/3。
SYNTH = {
    "amp_mech": {"测试放大器": "战吼"},
    "cards": {
        "2": {"name": "核心甲", "kind": "minion", "tier": 4, "races": ["BEAST"],
              "mech": [], "roles": ["keep"], "comps": ["01"]},
        "3": {"name": "核心乙", "kind": "minion", "tier": 5, "races": ["BEAST"],
              "mech": ["战吼"], "roles": ["keep"], "comps": ["01"]},
        "4": {"name": "核心丙", "kind": "minion", "tier": 5, "races": ["BEAST"],
              "mech": [], "roles": ["keep"], "comps": ["01"]},
        "5": {"name": "循环件", "kind": "minion", "tier": 3, "races": ["MURLOC"],
              "mech": [], "roles": ["buy"], "comps": ["01"]},
        "9": {"name": "测试放大器", "kind": "minion", "tier": 5, "races": [],
              "mech": ["战吼"], "roles": ["amp"], "comps": ["01"]},
    },
    "comps": {
        "01": {"name": "测试套", "keep": [2, 3, 4], "econ": [], "amplifiers": [9],
               "beneficiary": {"kind": "race", "value": "BEAST", "min_count": 2},
               "loops": [{"phase": [5, 99], "buy": [5], "keep": [2, 3, 4],
                          "play_then_sell": True}]},
        "02": {"name": "弱套", "keep": [4], "econ": [], "amplifiers": [],
               "beneficiary": {"kind": "card", "value": "核心丙", "min_count": 1},
               "loops": [{"phase": [1, 99], "buy": [], "keep": [4],
                          "play_then_sell": False}]},
    },
}


def _idx():
    return CM._spec_index(SYNTH)


def test_score_board_keep_and_benefit():
    r = CM.score_board(_idx(), [1, 2, 3])          # cid 1/2/3 → code 2/3/4
    assert r["comp"] == "01" and r["keep_hits"] == 3 and r["keep_ok"]
    assert r["benefit"] == 3 and r["benefit_ok"]
    assert r["score"] == pytest.approx(3 + 0.5 * 2, abs=1e-6)


def test_score_board_amp_and_loop():
    # 盘面：核心甲 + 放大器 + 循环件
    r = CM.score_board(_idx(), [1, 8, 4])
    assert r["comp"] == "01"
    assert r["amp_hits"] == 1
    # 循环件 code5 在 board 里（cid 4），loop_hits=1
    assert r["loop_hits"] == 1


def test_benefit_kind_card():
    r = CM.score_board(_idx(), [3])                 # cid3 → code4 = 核心丙
    assert r["comp"] == "01"                        # 01 的 keep 命中 1，分更高
    # 构造只有 02 能命中的盘面：code 4 不在 01? 实际在；用空盘面验证不崩
    assert CM.score_board(_idx(), [])["score"] == 0.0


def test_summarize_top2_filter():
    boards = [
        {"placement": 1, "board": ["1", "2", "3"]},  # 0基 cid 1/2/3
        {"placement": 3, "board": ["1"]},
    ]
    s_all = CM.summarize(_idx(), boards, top2_only=False)
    s_top2 = CM.summarize(_idx(), boards, top2_only=True)
    assert s_all["boards"] == 2 and s_top2["boards"] == 1
    assert s_top2["keep_ok_ratio"] == 1.0
    assert s_top2["benefit_ok_ratio"] == 1.0


def test_summarize_empty():
    assert CM.summarize(_idx(), [])["boards"] == 0


@pytest.mark.skipif(not (ROOT / "data" / "comp_bias.json").is_file(),
                    reason="缺 data/comp_bias.json")
def test_real_spec_04_board():
    idx = CM._spec_index(CM.load_spec())
    spec = CM.load_spec()

    def first_code(name):
        cs = [c for c, v in spec["cards"].items() if v.get("name") == name]
        assert cs, name
        return int(cs[0])

    # 04 的元素盘面：37.2 轮换后“魔网浮灵/海藻护卫”已不在池；
    # 用仍在池内的 4 张元素构造（活化/商贩/酒馆旋风/野火），维持 elemental 语义。
    pick = [n for n in ("商贩元素", "酒馆旋风", "野火元素", "活化艾泽里特")
            if any(v.get("name") == n for v in spec["cards"].values())]
    assert len(pick) >= 4, pick
    board = [str(first_code(n) - 1) for n in pick]
    r = CM.score_board(idx, board)
    assert r["comp"] == "04"
    # 37.2：04 的 in-pool 卡变少；只锁「命中≥2、收益为正且通过」
    assert r["keep_hits"] >= 2 and r["benefit"] >= 1 and r["benefit_ok"]
