"""换位去抖守卫在主训练路径（lockstep 采集）里真的生效（D-20261124-23 的冒烟里查出来的缺口）。

守卫靠「引擎真正执行了哪个动作」维护每回合的换位历史。串行采集与 quality_monitor 在 ``game.step`` 之后调
``note_execution``；lockstep 这条主路径之前没有报，``--move-guard 1`` 在训练里等于没开——采集 meta 里
``move_guard_decisions`` 等于全部决策，其余计数全是 0。
"""

from __future__ import annotations

import collections
import os

import numpy as np
import pytest

from hsbg.az.train.common import N_ACTIONS
from hsbg.az.train.ppo import CollectConfig
from hsbg.env.action_space_std import A_MOVE, N_BOARD, decode

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
N_MOVES = int(N_BOARD) * int(N_BOARD)


class MoveHeavy:
    """把换位段的 logits 抬高：策略几乎每次都换位——不守卫的话一个回合几十次。"""

    def __init__(self, inner, lift: float = 6.0):
        self.inner, self.lift = inner, float(lift)

    def act_batch(self, features, cards, mask, temperature=1.0, seed=None, bias=None, timeout=60.0):
        b = np.zeros((len(np.atleast_2d(features)), N_ACTIONS), dtype=np.float32)
        b[:, A_MOVE:A_MOVE + N_MOVES] = self.lift
        if bias is not None:
            b += np.asarray(bias, dtype=np.float32)
        return self.inner.act_batch(features, cards, mask, temperature, seed, bias=b)

    def __getattr__(self, name):          # .act 等其余接口原样转给内层（_can_fast_act 要看 eval_fn.act）
        return getattr(self.inner, name)


def _lockstep(cfg_extra=None, seed=11, move_heavy=False, games=3):
    torch = pytest.importorskip("torch")
    pytest.importorskip("hsbg_engine")
    from hsbg.az.train.batch_eval import BatchLeafServer, BatchPPOEvaluator
    from hsbg.az.train.model import build_net
    from hsbg.az.train.parallel_collect import collect_ppo_lockstep

    torch.manual_seed(123)
    model = build_net(arch="tiny")
    model.eval()
    server = BatchLeafServer(model, device="cpu", batch_size=32, max_wait_ms=1.0)
    try:
        ev = BatchPPOEvaluator(server)
        cfg = CollectConfig(games=games, seed=seed, opponent="bot", behavior="net", fast_act=True,
                            lockstep=True, max_steps=8000, max_actions_per_turn=200, **(cfg_extra or {}))
        records, meta = collect_ppo_lockstep(model, cfg, eval_fn=MoveHeavy(ev) if move_heavy else ev,
                                             device="cpu", seed=seed, games=games)
    finally:
        server.close()
    return records, meta


def _moves_per_turn(records):
    out = collections.Counter()
    for r in records:
        if int(r["action"]) >= A_MOVE:                      # 换位段（本局没有别的 ≥ 196 的合法动作）
            out[(int(r["game_id"]), int(r["turn"]))] += 1
    return out


def test_guard_off_is_untouched_and_move_heavy_policy_spams_moves():
    _records, meta = _lockstep(move_heavy=False)
    assert "move_guard" not in meta and "move_guard_decisions" not in meta     # 默认路径不新增键
    records, meta = _lockstep(move_heavy=True)
    assert "move_guard" not in meta
    per = _moves_per_turn(records)
    assert per and max(per.values()) > 20                                     # 不守卫：一回合几十次换位


def test_lockstep_guard_caps_moves_and_reports_them():
    records, meta = _lockstep({"move_guard": True}, move_heavy=True)
    assert meta["move_guard"] is True and meta["move_cap"] == 3 and meta["move_repeat_limit"] == 2
    assert int(meta["illegal_actions"]) == 0
    assert int(meta["move_guard_decisions"]) == len(records)
    n_moves = sum(1 for r in records if int(r["action"]) >= A_MOVE)
    assert n_moves > 0
    assert int(meta["move_guard_moves"]) == n_moves                           # 守卫知道引擎执行了哪些换位
    per = _moves_per_turn(records)
    assert max(per.values()) <= 3                                             # 每回合最多 3 次：上限真的生效
    assert int(meta["move_guard_blocked_cap"]) > 0
    # 同一 (from, to) 在一回合里最多 2 次；紧接着上一步的撤销被挡（中间隔了别的动作就不算）
    for (gid, turn), _n in per.items():
        acts = [int(r["action"]) for r in records if int(r["game_id"]) == gid and int(r["turn"]) == turn]
        moves = [a for a in acts if a >= A_MOVE]
        assert collections.Counter(moves).most_common(1)[0][1] <= 2
        for prev, cur in zip(acts, acts[1:]):
            if prev >= A_MOVE and cur >= A_MOVE:
                dp, dc = decode(prev), decode(cur)
                assert not (dp.src == dc.to and dp.to == dc.src)
    assert int(meta["move_guard_blocked_inverse"]) >= 0 and int(meta["move_guard_blocked_repeat"]) >= 0


def test_note_guard_execution_only_touches_the_guard():
    """守卫的执行记录：换位计数、逆换位、同一换位的次数、每回合上限；守卫关着时是 no-op。"""
    torch = pytest.importorskip("torch")
    pytest.importorskip("hsbg_engine")
    from hsbg.az.train.model import build_net
    from hsbg.az.train.ppo import PPOSelfPlayPolicy

    model = build_net(arch="tiny")
    off = PPOSelfPlayPolicy(model, device="cpu", config=CollectConfig(games=1, seed=1, opponent="bot"),
                            seed=1)
    assert off._guard is None
    off.note_guard_execution(A_MOVE, seat=0, turn=3, game_id=7)               # 守卫关着：no-op
    assert off.move_guard_meta() == {}
    on = PPOSelfPlayPolicy(model, device="cpu",
                           config=CollectConfig(games=1, seed=1, opponent="bot", move_guard=True),
                           seed=1)
    assert on._guard is not None and on.move_guard_meta()["move_guard_moves"] == 0
    a01 = int(A_MOVE) + 1                             # Move(0, 1)；它的逆 Move(1, 0) 是 A_MOVE + 7
    a10 = int(A_MOVE) + int(N_BOARD)
    assert decode(a01).src == 0 and decode(a01).to == 1 and decode(a10).src == 1 and decode(a10).to == 0
    m = np.ones(N_ACTIONS, dtype=bool)
    on.note_guard_execution(a01, seat=0, turn=3, game_id=7)
    guarded, forced = on._guard.guarded_mask(m, game_id=7, seat=0, turn=3)
    assert not guarded[a10] and guarded[a01] and not forced       # 撤销上一步被挡
    on.note_guard_execution(4, seat=0, turn=3, game_id=7)          # 非换位：只更新「上一步」
    guarded, _forced = on._guard.guarded_mask(m, game_id=7, seat=0, turn=3)
    assert guarded[a10] and guarded[a01]                           # 逆换位规则不再适用；同一换位才 1 次
    on.note_guard_execution(a01, seat=0, turn=3, game_id=7)        # 第 2 次
    guarded, _forced = on._guard.guarded_mask(m, game_id=7, seat=0, turn=3)
    assert not guarded[a01]                                       # 同一换位到 2 次：被挡（它的逆同时被挡）
    on.note_guard_execution(4, seat=0, turn=3, game_id=7)
    on.note_guard_execution(a10, seat=0, turn=3, game_id=7)        # 本回合第 3 次换位
    guarded, forced = on._guard.guarded_mask(m, game_id=7, seat=0, turn=3)
    assert not guarded[A_MOVE:A_MOVE + N_MOVES].any() and not forced   # 每回合上限：全部换位被挡
    assert on.move_guard_meta()["move_guard_moves"] == 3
    guarded, _forced = on._guard.guarded_mask(m, game_id=7, seat=0, turn=4)
    assert guarded[A_MOVE:A_MOVE + N_MOVES].all() and not _forced  # 新回合：历史清零
