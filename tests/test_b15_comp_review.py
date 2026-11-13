from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT, os.path.join(ROOT, "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

from b15_comp_review import (  # noqa: E402
    board_codes, review_game, score_board, aggregate, select_target,
)
from hsbg.az.train.comp_plan_bias import CompPlanSpec  # noqa: E402
from hsbg.az.train.parallel_collect import _comp_review_snapshot  # noqa: E402


def _spec() -> CompPlanSpec:
    return CompPlanSpec(os.path.join(ROOT, "data", "comp_bias_current.json"))


def _raw(code: int) -> str:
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
    t = select_target(agg, mastered=["02"], last_trained={})
    assert t is not None and t["comp"] != "02"


def test_review_requires_midgame_sustain():
    sp = _spec()
    c = sp.comps["02"]
    keep = sorted(c["keep"])[:3]
    amp = sorted(c["amplifiers"])[0]
    final = {"board": [_raw(x) for x in keep + [amp]], "tier": 5, "turn": 15}
    # 没有中局快照：true 降为 near
    g = {"comp_review": {"final": final, "snapshots": {}, "actions": []},
         "death_turn": 15}
    r = review_game(sp, g)
    assert r is not None
    assert r["best"]["kind"] in ("near", "generic")
    # t8/t12 都 keep>=2：保留 true
    snap = {"board": [_raw(x) for x in keep[:2]], "tier": 5, "turn": 8}
    g2 = {"comp_review": {"final": final,
                          "snapshots": {"8": snap, "12": {**snap, "turn": 12}},
                          "actions": []},
          "death_turn": 15}
    r2 = review_game(sp, g2)
    assert r2 is not None
    assert r2["best"]["kind"] == "true"
    assert r2["best"]["sustained"] is True


def test_selector_shrinks_single_sample():
    agg = {
        "a": {"comp": "a", "name": "a", "n": 1, "near_rate": 1.0,
              "mean_score": 0.9, "max_keep": 2, "benefit_gap": 1.0},
        "b": {"comp": "b", "name": "b", "n": 20, "near_rate": 0.1,
              "mean_score": 0.4, "max_keep": 2, "benefit_gap": 1.0},
    }
    t = select_target(agg)
    assert t is not None and t["comp"] == "b"


def test_snapshot_schema():
    s = _comp_review_snapshot({
        "turn": 8, "tier": 5, "health": 20, "gold": 6,
        "board": [{"card": 896}], "hand": [{"card": 2598}],
        "shop": [{"card": 3427}],
    })
    assert s["turn"] == 8 and s["tier"] == 5
    assert s["board"] == [896] and s["hand"] == [2598] and s["shop"] == [3427]


def test_target_only_filter(monkeypatch):
    from hsbg.az.train.ppo import CollectConfig
    from hsbg.az.train.comp_plan_bias import CompPlanBias
    monkeypatch.setenv("HSBRSIM_COMP_PLAN_ONLY", "24")
    cp = CompPlanBias(CollectConfig(comp_plan_w=1.0,
                                    comp_plan_spec=os.path.join(
                                        ROOT, "data", "comp_bias_current.json")))
    assert cp.spec is not None
    assert list(cp.spec.comps) == ["24"]
