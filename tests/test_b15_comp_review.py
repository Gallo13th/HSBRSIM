from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT, os.path.join(ROOT, "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

from b15_comp_review import (  # noqa: E402
    board_codes, score_board, aggregate, select_target,
)
from hsbg.az.train.comp_plan_bias import CompPlanSpec  # noqa: E402


def _spec() -> CompPlanSpec:
    return CompPlanSpec(os.path.join(ROOT, "data", "comp_bias_current.json"))


def _raw(code: int) -> str:
    # score_board 的 quality_monitor 语义：card 串 +1
    return str(int(code) - 1)


def test_board_codes_variants():
    assert board_codes(["1641", 5, {"card": 7}]) == [1642, 6, 8]
    assert board_codes(["bad", "", None]) == []


def test_comp02_true_with_keep3_benefit_amp():
    sp = _spec()
    c = sp.comps["02"]
    keep = sorted(c["keep"])[:3]
    amp = sorted(c["amplifiers"])[0]
    raw = [_raw(x) for x in keep + [amp]]
    r = score_board(sp, raw, strength=3000, death_turn=15, tier=5)
    row = next(x for x in r["rows"] if x["comp"] == "02")
    assert row["keep_hits"] >= 3
    assert row["benefit_ok"] is True
    assert row["amp"] is True
    assert row["payoff"] is True
    assert row["kind"] == "true"


def test_high_strength_without_keep_not_true():
    sp = _spec()
    # 只放一个非 02 keep 的通用卡，强度再高也不能 true
    r = score_board(sp, ["1", "2", "3"], strength=20000, death_turn=15, tier=5)
    for row in r["rows"]:
        assert row["kind"] != "true"


def test_aggregate_and_target_selection():
    sp = _spec()
    c = sp.comps["02"]
    keep = sorted(c["keep"])[:3]
    amp = sorted(c["amplifiers"])[0]
    good = score_board(sp, [_raw(x) for x in keep + [amp]],
                       strength=3000, death_turn=15, tier=5)
    generic = score_board(sp, ["1", "2"], strength=5000, death_turn=8, tier=2)
    agg = aggregate([good, generic], sp)
    assert agg["02"]["max_keep"] >= 3
    assert agg["02"]["true_rate"] > 0
    # 已掌握 02 后不能选它
    t = select_target(agg, mastered=["02"], last_trained={})
    assert t is not None and t["comp"] != "02"
    # 未掌握时，02 的 near/true 应让 utility 高于全空 comp
    t2 = select_target(agg, mastered=[], last_trained={})
    assert t2 is not None and t2["utility"] >= 0.0
