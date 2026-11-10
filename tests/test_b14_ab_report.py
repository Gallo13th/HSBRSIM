"""``scripts/b14_ab_report.py`` 的单元测试（合成 history/panel，不跑训练）。"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_MOD = "_b14_ab_report_under_test"


def _load():
    if _MOD in sys.modules:
        return sys.modules[_MOD]
    spec = importlib.util.spec_from_file_location(_MOD, ROOT / "scripts" / "b14_ab_report.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[_MOD] = mod
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


R = _load()


def _hist(run_dir: Path, base: int, plan_loop: int, plan_calls: int) -> None:
    run_dir.mkdir(parents=True)
    rows = []
    for i in range(2):
        rows.append({
            "iter": base + i,
            "collect": {"decisions": 1000 + i, "games": 10, "illegal_actions": 0,
                        "truncated_games": 0, "decisions_per_s": 4000.0,
                        "comp_plan_calls": plan_calls, "comp_plan_loop": plan_loop,
                        "comp_plan_syn": 2.0, "comp_plan_c04": 7.0, "comp_plan_c07": 3.0},
            "ppo": {"epochs": [{"entropy": 0.37, "approx_kl": 0.001,
                                "value_loss": 1.4, "ceiling_aux_loss": 0.12}]},
        })
    with open(run_dir / "history.jsonl", "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


def test_read_history_aggregates(tmp_path):
    _hist(tmp_path / "ctl", 0, plan_loop=1, plan_calls=10)
    a = R.read_history(str(tmp_path / "ctl"))
    assert a["iters"] == 2 and a["decisions"] == 2001 and a["games"] == 20
    assert a["comp_plan"]["comp_plan_loop"] == 2.0
    assert a["comp_plan"]["comp_plan_calls"] == 20.0
    assert a["comp_plan_per_1k"]["comp_plan_loop"] > 0
    assert a["comp_plan_by_comp"]["04"] == 14.0
    assert a["entropy_mean"] == 0.37


def test_read_panel(tmp_path):
    p = tmp_path / "panel.json"
    p.write_text(json.dumps({
        "games": 96, "mean_rank": 1.6, "top4": 0.99, "win": 0.5,
        "death_strength_p50": 700, "tier_ge5_t15": 1.0, "survive_t12_ratio": 0.99,
        "tier_ge4_ratio": 1.0, "longstrong": {"n": 10, "win": 0.1},
    }), encoding="utf-8")
    d = R.read_panel(str(p))
    assert d["mean_rank"] == 1.6 and d["longstrong_n"] == 10


def test_render_and_boards(tmp_path):
    _hist(tmp_path / "ctl", 0, 1, 10)
    _hist(tmp_path / "trt", 0, 3, 12)
    a = R.read_history(str(tmp_path / "ctl"))
    b = R.read_history(str(tmp_path / "trt"))
    spec = {
        "amp_mech": {"测试放大器": "战吼"},
        "cards": {
            "2": {"name": "核心甲", "kind": "minion", "tier": 4, "races": ["BEAST"],
                  "mech": [], "roles": ["keep"], "comps": ["01"]},
            "3": {"name": "核心乙", "kind": "minion", "tier": 5, "races": ["BEAST"],
                  "mech": [], "roles": ["keep"], "comps": ["01"]},
        },
        "comps": {"01": {"name": "测试套", "keep": [2, 3], "econ": [], "amplifiers": [],
                         "beneficiary": {"kind": "race", "value": "BEAST", "min_count": 2},
                         "loops": [{"phase": [1, 99], "buy": [], "keep": [2, 3],
                                    "play_then_sell": False}]}},
    }
    sp = tmp_path / "spec.json"
    sp.write_text(json.dumps(spec), encoding="utf-8")
    ba = tmp_path / "boards_a.json"
    bb = tmp_path / "boards_b.json"
    ba.write_text(json.dumps({"boards": [{"placement": 1, "board": ["1"]}]}), encoding="utf-8")
    bb.write_text(json.dumps({"boards": [{"placement": 1, "board": ["1", "2"]}]}), encoding="utf-8")
    boards = R.boards_compare([str(ba), str(bb)], str(sp))
    assert boards["b"]["mean_best_score"] > boards["a"]["mean_best_score"]
    md = R.render(a, b, {}, {}, boards)
    assert "B14 A/B report" in md and "comp_plan_loop" in md
    assert "盘面 × 31 套一致性" in md
