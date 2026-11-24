"""注入前先清掉席位待定的选择（``inject_turn(resolve_pending=…)``，D-20261124-13）。

t6 与 t9 回合一开始席位有待定的饰品选择（4 选 1），引擎以 ``pending_choice`` 拒绝注入，这两天 100% 注入不进去。
开着这个选项时先让引擎 bot 替席位走**一个**动作（``bot_action`` + ``step``），再注入。需要引擎与本机的人类盘面库。
"""

from __future__ import annotations

import json
import os
import random
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from hsbg.az.train.human_board_pool import HumanBoardStats, inject_turn, load_pool  # noqa: E402

LIB = os.path.join(ROOT, "data", "real_library", "library_real_quasi_full.jsonl")


def _advance(g) -> None:
    """所有席位由引擎 bot 打完当前回合（战斗后进入下一回合）。"""
    t0 = int(g.turn)
    guard = 0
    while int(g.turn) == t0 and not g.is_over() and guard < 200000:
        done = True
        for p in range(8):
            if g.needs_action(p):
                done = False
                g.bot_play(p)
                guard += 1
        if done:
            break


def _game_at_turn(seed: int, turn: int):
    E = pytest.importorskip("hsbg_engine")
    g = E.Game(seed=seed)
    while int(g.turn) < turn and not g.is_over():
        _advance(g)
    return g


@pytest.mark.skipif(not os.path.isfile(LIB), reason="人类盘面库不在这台机器上")
def test_resolve_pending_lets_the_turn6_injection_through():
    pool = load_pool(LIB, sample="p75")

    def run(resolve: int):
        g = _game_at_turn(961, 6)
        assert not g.is_over() and int(g.turn) == 6
        st = HumanBoardStats(fidelity="full")
        inject_turn(g, pool, 6, seats=[1], p=1.0, rng=random.Random(1), learner_seat=0,
                    fidelity="full", stats=st, resolve_pending=resolve)
        return g, st

    # 默认：回合一开始席位 1 有待定的饰品选择，注入被拒（旧行为，逐位不变）
    g0, st0 = run(0)
    assert st0.attempt == 1 and st0.applied == 0 and st0.rejected == 1 and st0.errors == 0
    assert st0.rejected_by_reason == {"pending_choice": 1} and st0.pending_resolved == 0
    assert "human_board_pending_resolved" not in st0.to_meta()          # 默认路径的 meta 键不变
    assert len(json.loads(g0.player_json(1)).get("pending") or []) == 1  # 没有动这个席位
    # 开了：先走掉待定的选择，再注入
    g1, st1 = run(3)
    assert st1.attempt == 1 and st1.applied == 1 and st1.rejected == 0 and st1.errors == 0
    assert 1 <= st1.pending_resolved <= 3 and st1.to_meta()["human_board_pending_resolved"] == st1.pending_resolved
    pj = json.loads(g1.player_json(1))
    assert not pj.get("pending") and not pj.get("ended_turn") and g1.needs_action(1)
    # 不是让 bot 把整个回合打完：注入之后战团就是注入的那一份（席位自己还没买东西）
    # 下一回合开始时所有席位照常行动（没有卡在 ended）
    _advance(g1)
    assert int(g1.turn) == 7
    assert all(not json.loads(g1.player_json(s)).get("ended_turn") for s in range(8))
    # 计数相加
    a = HumanBoardStats(fidelity="full")
    a.add(st1)
    a.add(st1)
    assert a.pending_resolved == 2 * st1.pending_resolved and a.applied == 2


def test_resolve_pending_is_off_by_default_and_counted_only_when_used():
    st = HumanBoardStats()
    assert st.pending_resolved == 0 and "human_board_pending_resolved" not in st.to_meta()
    st.pending_resolved = 2
    assert st.to_meta()["human_board_pending_resolved"] == 2
    other = HumanBoardStats()
    other.add(st)
    assert other.pending_resolved == 2
