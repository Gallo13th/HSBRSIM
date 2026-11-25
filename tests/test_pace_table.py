"""人类节奏第一阶段的两张强度表（``scripts/build_pace_table.py``，D-20261124-20）。"""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_stage1_table_follows_the_profile_with_two_factors():
    from scripts import build_pace_table as B
    t = B.stage1_table()
    assert t[0] == B.FLOOR and t[1] == B.FLOOR                       # 下限 5
    assert t[9] == pytest.approx(round(B.PROFILE[9] * B.EARLY_FACTOR, 1))
    assert t[10] == pytest.approx(round(B.PROFILE[10] * B.LATE_FACTOR, 1))
    assert t[16] == pytest.approx(round(B.PROFILE[16] * B.LATE_FACTOR, 1))
    assert t[17] == t[20] == t[16]                                   # t17 起沿用 t16
    assert sorted(t) == list(range(0, B.LAST_TURN + 1))


def test_late_reference_switches_to_human_at_turn_ten():
    from hsbg.az.train.learner_strength import load_table
    from scripts import build_pace_table as B
    human, _ = load_table(os.path.join(ROOT, B.HUMAN_TABLE))
    base = B.stage1_table()
    late = B.late_reference(B.HUMAN_TABLE)
    for k in range(0, B.SPLIT_TURN):
        assert late[k] == float(base[k])
    for k in range(B.SPLIT_TURN, max(human) + 1):
        assert late[k] == float(human[k])
    for k in range(max(human) + 1, B.LAST_TURN + 1):                 # 人类表里没有的回合沿用第一阶段的表
        assert late[k] == float(base[k])
    assert late[10] == float(human[10]) and late[9] == float(base[9])


@pytest.mark.skipif(not os.path.isfile(os.path.join(ROOT, "data", B_OUT := "pace_stage1_base.json")),
                    reason="表还没有生成")
def test_generated_tables_match_the_builder():
    from scripts import build_pace_table as B
    base = json.load(open(os.path.join(ROOT, "data/pace_stage1_base.json"), encoding="utf-8"))
    assert {int(k): float(v) for k, v in base["turns"].items()} == B.stage1_table()
    late = json.load(open(os.path.join(ROOT, "data/human_late_from10.json"), encoding="utf-8"))
    assert late["schema"] == "hsbg.human_board_reference"
    assert {int(k): float(v) for k, v in late["p90"].items()} == B.late_reference(B.HUMAN_TABLE)
    rc = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "build_pace_table.py"), "--check"],
                        capture_output=True, text=True)
    assert rc.returncode == 0, rc.stdout + rc.stderr
