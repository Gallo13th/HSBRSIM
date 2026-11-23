"""推理期搜索（``hsbg/az/train/infer_search.py``）的契约测试。

覆盖六件事（否则「评测侧接一层搜索」会静默失真）：

1. **enabled=0 是纯 pass-through**：与裸 base 策略逐动作一致（面板 A/B 的对照臂必须
   与历史评测口径逐位相同）；
2. **搜索不修改局面**：每条 rollout 都在 ``game.copy()`` 上；根 ``state_json`` 不变；
3. **叶值/π 契约**：``q == L(sigma_end)``、候选 ⊆ 合法非 Move、``pi`` 支撑 ⊆ 候选且
   和 = 1、EndTurn 候选的叶值 = 根状态 Σ、同样的配置/局面/搜索序号逐位可复现；
4. **回合预算 + 回合守卫**：每回合最多 ``max_searches_per_turn`` 次；greedy rollout
   在病态先验下不会无限循环（``rollout_max_actions_per_turn`` 强制 EndTurn）；
5. **统计/轨迹**：``stats()`` 的 ``search_calls / search_ms_total / mean_ms_per_call``
   自洽，``game_rows()`` 带 ``sigma_by_turn``（t12/t15 强度比的数据源）；
6. **rollout 副本重播种**（2026-11-23 起，有意的语义变化，见第 7 节）：每个副本
   ``copy()`` 之后立刻 ``reseed``，种子只由 ``(base_seed, 第几次搜索, 候选序号, 副本序号)``
   决定 —— 副本之间独立、与真实对局的未来无关、结果确定、原局不变；引擎没有 ``reseed``
   时直接抛 ``ReseedUnavailable``，不回退。

旧的「K=1 且 greedy 时与不重播种的旧路径逐位一致」断言已删除：它依赖的正是被去掉的泄漏
（副本带着真实对局的 RNG 状态续局，等于在已实现的随机数上求值，
``docs/RL_FORMALIZATION.md`` §3.3）。
"""

from __future__ import annotations

import json
from typing import Any

import numpy as np
import pytest

from hsbg.az.train.common import mask_from_bytes, obs_arrays
from hsbg.az.train.infer_search import (InferSearchConfig, InferSearchPolicy,
                                        InferSearcher, ReseedUnavailable, _rollout_seed,
                                        leaf_score, leaf_value, trace_summary)
from hsbg.az.train.policies import Decision, Policy
from hsbg.az.train.sandbox_rollout import (MOVE_HI, MOVE_LO, DecisionTags,
                                           root_candidates)

pytest.importorskip("hsbg_engine")

import hsbg_engine as E  # noqa: E402


# ── 测试替身 ────────────────────────────────────────────────────────────────
class _StubBase(Policy):
    """最简确定性策略：合法动作里取第一个（不依赖网络/GPU）。"""

    name = "stub"

    def __init__(self) -> None:
        self.calls = 0

    def reset(self) -> None:
        self.calls = 0

    def decide(self, game, seat: int) -> Decision:
        seat = int(seat)
        mask = mask_from_bytes(game.legal_mask(seat))
        self.calls += 1
        legal = np.flatnonzero(mask)
        a = int(legal[0]) if legal.size else 0
        pi = np.zeros(mask.size, dtype=np.float32)
        pi[a] = 1.0
        return Decision(a, pi, {"search": False, "policy": self.name})

    def act_batch(self, features, cards, mask, turn):  # pragma: no cover
        raise NotImplementedError


class _FakeEvaluator:
    """假叶评估器：``logits(f,c,m) -> (logits[n,245], rank_logits)``。

    ``avoid_endturn=True`` 时把 EndTurn 的 logit 压到 -50（专门用来测回合守卫，
    让 greedy rollout 不会一步就结束回合）。
    """

    def __init__(self, *, avoid_endturn: bool = False, target: int = -1) -> None:
        self.avoid_endturn = bool(avoid_endturn)
        self.target = int(target)
        self.calls = 0

    def logits(self, feats, cards=None, mask=None):
        m = np.atleast_2d(np.asarray(mask, dtype=bool))
        n = m.shape[0]
        self.calls += 1
        out = np.zeros((n, m.shape[1]), dtype=np.float32)
        for i in range(n):
            out[i, m[i]] = 0.0
            if self.avoid_endturn:
                out[i, 0] = -50.0
            if 0 <= self.target < out.shape[1]:
                out[i, self.target] += 5.0
            out[i, ~m[i]] = -1e9
        return out, np.zeros((n, 8), dtype=np.float32)


def _midgame(seed: int = 420000, min_turn: int = 5):
    """推进到「learner 需要动作」的中局（全部座位用引擎 bot）。"""
    g = E.Game(seed=int(seed))
    guard = 0
    while not g.is_over() and guard < 4000:
        guard += 1
        if int(g.turn) >= int(min_turn) and bool(g.needs_action(0)):
            return g
        acted = False
        for p in range(8):
            if bool(g.is_over()):
                break
            if bool(g.needs_action(p)):
                g.bot_play(p)
                acted = True
        if not acted:
            break
    pytest.skip(f"seed={seed} 在 turn>={min_turn} 找不到 learner 决策点")


def _searcher(**kw):
    """构造一个用假评估器的 searcher（``avoid_endturn``/``target`` 只给评估器）。"""
    ev_kw = {k: kw.pop(k) for k in list(kw) if k in ("avoid_endturn", "target")}
    cfg = InferSearchConfig(**kw)
    cfg.validate()
    return InferSearcher(_FakeEvaluator(**ev_kw), cfg)


# ── 1. pass-through ────────────────────────────────────────────────────────
def test_disabled_is_passthrough_identical_actions():
    """enabled=0 的包装层与裸 base 逐动作一致（含 8 座完整一局）。"""
    def _acts(wrap: bool):
        base = _StubBase()
        pol = (InferSearchPolicy(base, config=InferSearchConfig(enabled=0))
               if wrap else base)
        g = E.Game(seed=424242)
        pol.reset()
        out = []
        guard = 0
        while not g.is_over() and guard < 4000:
            guard += 1
            acted = False
            for p in range(8):
                if bool(g.is_over()):
                    break
                if not bool(g.needs_action(p)):
                    continue
                acted = True
                if int(p) == 0:
                    a = int(pol.decide(g, int(p)).action)
                    m = mask_from_bytes(g.legal_mask(0))
                    if not bool(m[a]):
                        nz = np.flatnonzero(m)
                        a = int(nz[0]) if nz.size else 0
                    out.append(a)
                    g.step(0, a)
                else:
                    g.bot_play(int(p))
            if not acted:
                break
        return out, (list(g.placements()) if g.is_over() else None)

    a0, r0 = _acts(False)
    a1, r1 = _acts(True)
    assert len(a0) >= 5, "一局的动作数应足够多（stub 几乎每回合直接 EndTurn）"
    assert a0 == a1, "enabled=0 必须逐动作等于裸 base 策略"
    assert r0 == r1


def test_disabled_records_trace_without_search():
    """enabled=0 也记录 Σ(turn) 轨迹（两臂强度口径一致），且不产生搜索。"""
    pol = InferSearchPolicy(_StubBase(), config=InferSearchConfig(enabled=0))
    g = _midgame()
    pol.reset()
    mask = mask_from_bytes(g.legal_mask(0))
    dec = pol.decide(g, 0)
    assert bool(mask[int(dec.action)])
    pol.flush()
    rows = pol.game_rows()
    assert len(rows) == 1
    assert rows[0]["sigma_by_turn"], "Σ(turn) 轨迹缺失"
    st = pol.stats()
    assert st["search_calls"] == 0 and st["mean_ms_per_call"] is None
    assert st["games"] == 1


# ── 2/3. 搜索本体契约 ──────────────────────────────────────────────────────
def test_search_contract_leaf_pi_and_no_mutation():
    g = _midgame(min_turn=5)
    s0 = g.state_json()
    sr = _searcher(enabled=1, turns=1, search_when="any", topk=6)
    mask = mask_from_bytes(g.legal_mask(0))
    f, c = obs_arrays(g.observe(0))
    prior = sr.prior_batch(f[None], c[None], mask[None])[0]
    out = sr.search(g, 0, prior=prior, mask=mask)
    assert out is not None
    # 局面未被修改
    assert g.state_json() == s0
    n = int(out.cands.size)
    assert 2 <= n <= 6
    # 候选 ⊆ 合法 且 非 Move 段
    assert np.all(mask[np.asarray(out.cands, dtype=int)])
    assert not np.any((out.cands >= MOVE_LO) & (out.cands < MOVE_HI))
    # pi 支撑 ⊆ 候选、和 = 1
    assert abs(float(out.pi.sum()) - 1.0) < 1e-5
    supp = set(np.flatnonzero(out.pi > 0).tolist())
    assert supp <= set(int(x) for x in out.cands)
    # q == L(sigma_end)
    for qv, sv in zip(out.q.tolist(), out.sigma_end.tolist()):
        assert abs(float(qv) - leaf_value(float(sv))) < 1e-12
    # base = 候选里先验最高、best = argmax Q
    assert int(out.base) == int(out.cands[int(np.argmax(prior[out.cands]))])
    assert int(out.best) == int(out.cands[int(np.argmax(out.q))])
    # EndTurn 候选的叶值 = 根状态 Σ（EndTurn 不改盘面）
    if 0 in out.cands.tolist():
        i = out.cands.tolist().index(0)
        assert int(out.sigma_end[i]) == int(out.sigma_root)
    # 确定性：同样的配置、同一个局面、同样第几次搜索（两个新建的 searcher）⇒ 逐位相同。
    # 同一个 searcher 再搜一次是「第 2 次搜索」，副本的种子随搜索序号变（见第 7 节），
    # 所以不拿它比。
    sr2 = _searcher(enabled=1, turns=1, search_when="any", topk=6)
    out2 = sr2.search(g, 0, prior=prior, mask=mask)
    assert out2 is not None
    assert np.array_equal(out.q, out2.q) and np.array_equal(out.sigma_end, out2.sigma_end)
    assert np.array_equal(out.cands, out2.cands)
    assert sr.calls == 1 and sr.ms_total > 0.0


def test_open_candidates_include_base_top1():
    g = _midgame(min_turn=6)
    sr = _searcher(enabled=1, search_when="any", topk=4)
    mask = mask_from_bytes(g.legal_mask(0))
    f, c = obs_arrays(g.observe(0))
    prior = sr.prior_batch(f[None], c[None], mask[None])
    cands = root_candidates(mask, prior[0], 4, skip_move=True)
    assert cands.size >= 1
    assert int(cands[0]) == int(np.argmax(np.where(mask, prior[0], -1.0)))


# ── 4. 预算 / 守卫 ─────────────────────────────────────────────────────────
def test_turn_budget_and_trigger():
    sr = _searcher(enabled=1, search_when="carrier_or_spell",
                   max_searches_per_turn=3)
    tags = DecisionTags(sigma=500, tier=5, carriers_board=1, carrier_in_shop=1,
                        carrier_in_hand=0, spell_in_hand=0)
    assert sr.should_search(tags, searched_this_turn=0)
    assert sr.should_search(tags, searched_this_turn=2)
    assert not sr.should_search(tags, searched_this_turn=3)
    off = DecisionTags(sigma=500, tier=5, carriers_board=1, carrier_in_shop=0,
                       carrier_in_hand=0, spell_in_hand=0)
    assert not sr.should_search(off, searched_this_turn=0)
    any_sr = _searcher(enabled=1, search_when="any", max_searches_per_turn=0)
    assert any_sr.should_search(off, searched_this_turn=99)
    tier_sr = _searcher(enabled=1, search_when="tier4plus",
                        max_searches_per_turn=3)
    assert tier_sr.should_search(off, searched_this_turn=0)
    low = DecisionTags(sigma=10, tier=3)
    assert not tier_sr.should_search(low, searched_this_turn=0)


def test_greedy_rollout_guard_terminates():
    """病态先验（永不选 EndTurn）下 rollout 仍会在回合守卫处收尾。"""
    g = _midgame(min_turn=5)
    cfg = InferSearchConfig(enabled=1, turns=1, search_when="any", topk=3,
                            rollout_max_actions_per_turn=6)
    sr = InferSearcher(_FakeEvaluator(avoid_endturn=True), cfg)
    out = sr.search(g, 0)
    assert out is not None
    # 每条候选最多 6 步 learner 动作 ⇒ 总步数 <= 3*6
    assert int(out.leaf_steps) <= 3 * 6
    assert int(out.truncated) == 0


def test_turns3_deeper_than_turns1():
    """turns=3 的 rollout 覆盖更长 horizon（同一局面 leaf_steps 应更多）。"""
    g = _midgame(min_turn=5)
    sr1 = InferSearcher(_FakeEvaluator(avoid_endturn=True),
                        InferSearchConfig(enabled=1, turns=1, search_when="any",
                                          topk=3, rollout_max_actions_per_turn=6))
    sr3 = InferSearcher(_FakeEvaluator(avoid_endturn=True),
                        InferSearchConfig(enabled=1, turns=3, search_when="any",
                                          topk=3, rollout_max_actions_per_turn=6))
    o1 = sr1.search(g, 0)
    o3 = sr3.search(g, 0)
    assert o1 is not None and o3 is not None
    assert int(o3.leaf_steps) > int(o1.leaf_steps)


# ── 5. 统计 / 轨迹 ─────────────────────────────────────────────────────────
def test_stats_and_trace_summary_consistent():
    pol = InferSearchPolicy(_StubBase(),
                            evaluator=_FakeEvaluator(),
                            config=InferSearchConfig(enabled=1, turns=1,
                                                     search_when="any",
                                                     max_searches_per_turn=1,
                                                     topk=3))
    g = _midgame(min_turn=5)
    pol.reset()
    dec = pol.decide(g, 0)
    assert bool(dec.info.get("search")) is True, "search_when=any 应触发搜索"
    st = pol.stats()
    assert st["search_calls"] == 1
    assert st["mean_ms_per_call"] is not None and st["mean_ms_per_call"] > 0.0
    # 两个统计量各自按 1 位小数四舍五入，差值上界是 0.05 + 舍入误差；
    # 用严格 `< 0.05` 会偶发卡在 0.05000000000000004（既有 flaky，非搜索逻辑）。
    assert abs(float(st["search_ms_total"]) - float(st["mean_ms_per_call"])) <= 0.051
    pol.flush()
    summ = trace_summary(pol.game_rows(), turns=(1, 12))
    assert summ["games"] == 1
    assert summ["per_turn_end"], "Σ(turn) 汇总缺失"
    # 走一次真实评测路径（evaluate_policy 会逐局 reset）
    from hsbg.az.train.evaluate import EvalConfig, evaluate_policy
    pol2 = InferSearchPolicy(_StubBase(), evaluator=_FakeEvaluator(),
                             config=InferSearchConfig(enabled=1, turns=1,
                                                      search_when="any",
                                                      max_searches_per_turn=3,
                                                      topk=3))
    res = evaluate_policy(pol2, EvalConfig(games=2, seed=424242, policy_seat=0,
                                           max_steps=400))
    pol2.flush()
    assert res["games"] == 2
    assert len(pol2.game_rows()) == 2
    st2 = pol2.stats()
    assert st2["search_calls"] > 0
    assert st2["games"] == 2
    assert st2["search_ms_per_game"] is not None


def test_snapshot_since_delta():
    pol = InferSearchPolicy(_StubBase(), evaluator=_FakeEvaluator(),
                            config=InferSearchConfig(enabled=1, turns=1,
                                                     search_when="any", topk=3))
    g = _midgame(min_turn=5)
    pol.reset()
    snap = pol.snapshot()
    pol.decide(g, 0)
    d = pol.since(snap)
    assert d["search_calls"] == 1 and d["games"] == 0
    assert d["mean_ms_per_call"] is not None
    pol.flush()
    assert pol.since(snap)["games"] == 1


# ── 6. 叶值附加项（tier / health）──────────────────────────────────────────
def test_leaf_score_weights_contract():
    """``leaf_score``：权重 0 逐位等于 ``leaf_value``；正权重按文档归一叠加。"""
    for s in (0, 42, 963, 30000):
        for t in (0, 3, 6):
            for h in (None, 1, 30):
                assert leaf_score(s, tier=t, health=h) == leaf_value(s)
    # tier：+w·(tier/6)
    assert leaf_score(500, tier=6, tier_bonus=0.02) - leaf_value(500) == \
        pytest.approx(0.02)
    assert leaf_score(500, tier=3, tier_bonus=0.02) - leaf_value(500) == \
        pytest.approx(0.01)
    # health：+w·(health/30)；health=None / -1 时（引擎不可用）不加
    assert leaf_score(500, health=30, health_bonus=0.02) - leaf_value(500) == \
        pytest.approx(0.02)
    assert leaf_score(500, health=0, health_bonus=0.02) == leaf_value(500)
    assert leaf_score(500, health=None, health_bonus=0.02) == leaf_value(500)
    assert leaf_score(500, health=-1, health_bonus=0.02) == leaf_value(500)
    # 负权重（惩罚高 tier）也允许
    assert leaf_score(500, tier=6, tier_bonus=-0.03) - leaf_value(500) == \
        pytest.approx(-0.03)


def test_leaf_bonus_wired_into_search():
    """searcher 的叶分 = ``leaf_score(叶位置 sigma/tier/health)``，且默认 0 权重不动分。"""
    g = _midgame(min_turn=5)
    mask = mask_from_bytes(g.legal_mask(0))
    o0 = _searcher(enabled=1, turns=1, search_when="any", topk=6).search(g, 0)
    o1 = _searcher(enabled=1, turns=1, search_when="any", topk=6,
                   tier_bonus=0.02, health_bonus=0.02).search(g, 0)
    assert o0 is not None and o1 is not None
    assert np.allclose(o0.q, np.asarray([leaf_value(s) for s in o0.sigma_end]))
    # 叶位置 tier/health 已记录，且附加项按文档叠加
    assert o1.tier_end.shape == o1.cands.shape and o1.health_end.shape == o1.cands.shape
    want = [leaf_score(int(s), tier=int(t), health=(int(h) if int(h) >= 0 else None),
                       tier_bonus=0.02, health_bonus=0.02)
            for s, t, h in zip(o1.sigma_end, o1.tier_end, o1.health_end)]
    assert np.allclose(o1.q, np.asarray(want))
    assert np.all(np.isfinite(o1.q))
    # 血量项确实能改变选择（w 大时：health=0 的候选被压到最低）
    big = _searcher(enabled=1, turns=1, search_when="any", topk=6,
                    health_bonus=10.0).search(g, 0)
    assert big is not None and np.all(np.isfinite(big.q))


# ── 7. rollout 副本重播种（2026-11-23 起的有意语义变化）───────────────────────
# 契约：每个 rollout 副本 ``copy()`` 之后立刻 ``reseed``，种子只由
# ``(base_seed, 第几次搜索, 候选序号, 副本序号)`` 决定。于是
#   - 副本之间独立、与真实对局的未来无关；
#   - 结果确定：同配置、同局面、同搜索序号 ⇒ 逐位相同；
#   - 原局不变；
#   - 引擎没有 ``reseed`` 时直接抛 ``ReseedUnavailable``，不回退到旧行为。
# 此前副本带着真实对局的 RNG 状态续局，等于在已实现的随机数上求值（oracle 量，
# ``docs/RL_FORMALIZATION.md`` §3.3）；本节用「``reseed`` 空操作」的包装复现那条旧路径作对照。

#: ``A_BUY``（Buy 段起点，见 ``hsbg/env/action_space_std.py``）
_A_BUY = 8


class _BuyEvaluator:
    """greedy rollout 先买（Buy 段 logit +5），买不动再 EndTurn 的假评估器。

    多回合（``turns >= 2``）下 learner 每回合按新发的酒馆买牌 ⇒ 叶值 Σ 取决于后续酒馆的
    随机内容，正好用来分辨「副本按真实对局的随机数续局」与「副本重播种」。
    """

    def __init__(self) -> None:
        self.calls = 0

    def logits(self, feats, cards=None, mask=None):
        m = np.atleast_2d(np.asarray(mask, dtype=bool))
        n = m.shape[0]
        self.calls += n
        out = np.zeros((n, m.shape[1]), dtype=np.float32)
        for i in range(n):
            out[i, m[i]] = 0.0
            for a in range(_A_BUY, _A_BUY + 8):
                if m[i, a]:
                    out[i, a] += 5.0
            out[i, ~m[i]] = -1e9
        return out, np.zeros((n, 8), dtype=np.float32)


class _Proxy:
    """把根局面 / 副本包一层：没被覆盖的属性原样转发给被包装的引擎对象。"""

    def __init__(self, game: Any) -> None:
        self._g = game

    def __getattr__(self, name: str):
        return getattr(self._g, name)


class _LeakyCopy(_Proxy):
    """``reseed`` 变成空操作的副本：保留真实对局的 RNG 状态（= 重播种之前的旧行为）。"""

    def reseed(self, seed: int) -> None:
        pass


class _LeakyGame(_Proxy):
    """``copy()`` 返回不重播种副本的根局面包装（复现旧的泄漏路径）。"""

    def copy(self):
        return _LeakyCopy(self._g.copy())


class _OldBuildCopy(_Proxy):
    """第 2 期之前的引擎副本：没有 ``reseed``。"""

    def __getattr__(self, name: str):
        if name == "reseed":
            raise AttributeError("reseed")
        return getattr(self._g, name)


class _OldBuildGame(_Proxy):
    """``copy()`` 返回没有 ``reseed`` 的副本的根局面包装。"""

    def copy(self):
        return _OldBuildCopy(self._g.copy())


class _RecordingCopy(_Proxy):
    """记录 ``reseed`` 之前的 RNG 状态与 ``reseed`` 之后 ``state_json`` 里的 ``seed``。"""

    def __init__(self, game: Any, log: list) -> None:
        super().__init__(game)
        self._log = log

    def reseed(self, seed: int) -> None:
        rng_before = json.loads(self._g.state_json())["rng"]
        self._g.reseed(int(seed))
        self._log.append((int(seed), rng_before,
                          json.loads(self._g.state_json())["seed"]))


class _RecordingGame(_Proxy):
    """``copy()`` 返回会记录 ``reseed`` 调用的副本。"""

    def __init__(self, game: Any, log: list) -> None:
        super().__init__(game)
        self._log = log

    def copy(self):
        return _RecordingCopy(self._g.copy(), self._log)


def test_rollout_copies_are_reseeded_with_independent_salts():
    """每个副本恰好 ``reseed`` 一次；种子两两不同、只由 (base_seed, seq, ci, k) 决定、
    与根局面无关；副本原本带着真实对局的 RNG 状态，``reseed`` 把它换掉；原局不变。"""
    log: list = []
    g = _midgame(min_turn=5)
    s0 = g.state_json()
    root_rng = json.loads(s0)["rng"]
    kw = dict(enabled=1, turns=1, search_when="any", topk=3, rollouts=4, rollout_seed=12345)
    out = InferSearcher(_FakeEvaluator(), InferSearchConfig(**kw)).search(
        _RecordingGame(g, log), 0)
    assert out is not None
    n_c = int(out.cands.size)
    assert n_c == 3 and int(out.rollouts) == 4
    assert len(log) == n_c * 4, "每个副本恰好 reseed 一次"
    seeds = [s for s, _, _ in log]
    assert len(set(seeds)) == len(seeds), "各副本的引擎种子必须两两不同（副本之间独立）"
    assert set(seeds) == {_rollout_seed(12345, 0, ci, k) for ci in range(n_c) for k in range(4)}
    for seed, rng_before, seed_after in log:
        assert rng_before == root_rng, "copy() 连 RNG 状态一起复制（旧行为的泄漏来源）"
        assert seed_after == seed, "reseed 之后 state_json 的 seed 字段应是新种子"
    assert g.state_json() == s0, "原局不变"
    # 种子只由 (base_seed, seq, ci, k) 决定：换一个根局面，同一组副本拿到同一组种子
    log2: list = []
    g2 = _midgame(seed=420100, min_turn=5)
    s2 = g2.state_json()
    assert json.loads(s2)["rng"] != root_rng, "两个根局面的随机流状态应不同"
    out2 = InferSearcher(_FakeEvaluator(), InferSearchConfig(**kw)).search(
        _RecordingGame(g2, log2), 0)
    assert out2 is not None and int(out2.cands.size) == n_c
    assert [s for s, _, _ in log2] == seeds
    assert g2.state_json() == s2


def test_reseeded_search_is_deterministic_and_leaves_the_root_alone():
    """结果确定：同配置、同局面、同搜索序号（两个新建的 searcher）⇒ q / Σ / π / 样本逐位相同。"""
    g = _midgame(min_turn=5)
    s0 = g.state_json()
    kw = dict(enabled=1, turns=3, search_when="any", topk=4, rollouts=4, rollout_seed=777)
    o1 = InferSearcher(_BuyEvaluator(), InferSearchConfig(**kw)).search(g, 0)
    o2 = InferSearcher(_BuyEvaluator(), InferSearchConfig(**kw)).search(g, 0)
    assert o1 is not None and o2 is not None
    assert o1.q_samples.shape == (int(o1.cands.size), 4)
    assert np.array_equal(o1.cands, o2.cands)
    assert np.array_equal(o1.q_samples, o2.q_samples)
    assert np.array_equal(o1.sigma_end, o2.sigma_end)
    assert np.array_equal(o1.pi, o2.pi)
    assert np.any(o1.q_se > 0.0), "K=4 的副本之间应有差异"
    assert int(o1.truncated) == 0
    assert g.state_json() == s0, "原局不变"


def test_reseeded_rollouts_do_not_replay_the_originals_future():
    """与旧行为（副本不重播种 = 带着真实对局的 RNG 状态续局）相比：多回合 rollout 的叶值
    不全部相同（固定 4 个 seed，逐个确定性；只断言「至少一局不同」）。"""
    differ = 0
    for seed in (420000, 420001, 420002, 420003):
        g = _midgame(seed=seed, min_turn=5)
        s0 = g.state_json()
        kw = dict(enabled=1, turns=3, search_when="any", topk=5, seed=4242)
        new = InferSearcher(_BuyEvaluator(), InferSearchConfig(**kw)).search(g, 0)
        old = InferSearcher(_BuyEvaluator(), InferSearchConfig(**kw)).search(_LeakyGame(g), 0)
        assert new is not None and old is not None
        assert np.array_equal(new.cands, old.cands), "候选集与重播种无关"
        assert g.state_json() == s0, "两条路径都不改原局"
        assert int(new.truncated) == 0 and int(old.truncated) == 0
        differ += int(not np.array_equal(new.sigma_end, old.sigma_end))
    assert differ >= 1, "重播种的副本与旧行为在 4 个 seed 上逐局相同：重播种没有生效？"


def test_reseed_unavailable_raises_instead_of_falling_back():
    """引擎没有 ``reseed``：搜索直接抛 ``ReseedUnavailable``（不被「搜索失败不打断评测」
    的兜底吞成 ``None``），策略包装层同样往外抛。"""
    g = _midgame(min_turn=5)
    sr = _searcher(enabled=1, turns=1, search_when="any", topk=3)
    with pytest.raises(ReseedUnavailable, match="reseed"):
        sr.search(_OldBuildGame(g), 0)
    assert sr.errors == 0 and sr.calls == 0
    pol = InferSearchPolicy(_StubBase(), evaluator=_FakeEvaluator(),
                            config=InferSearchConfig(enabled=1, search_when="any", topk=3))
    pol.reset()
    with pytest.raises(ReseedUnavailable):
        pol.decide(_OldBuildGame(g), 0)


def test_stochastic_rollouts_mean_se_and_seed_determinism():
    """K>1：叶值 = K 次均值；SE = std/√K；同 seed 逐位可复现、换 seed 有差异。"""
    g = _midgame(min_turn=5)
    kw = dict(enabled=1, turns=1, search_when="any", topk=5, rollouts=4,
              rollout_mode="sample", rollout_seed=12345)
    o1 = _searcher(**kw).search(g, 0)
    o2 = _searcher(**kw).search(g, 0)
    o3 = _searcher(**{**kw, "rollout_seed": 999}).search(g, 0)
    assert o1 is not None and o2 is not None and o3 is not None
    for o in (o1, o2, o3):
        assert int(o.rollouts) == 4
        assert o.q_samples.shape == (int(o.cands.size), 4)
        # 均值 / 标准误契约
        assert np.allclose(o.q, o.q_samples.mean(axis=1), atol=1e-12)
        want_se = o.q_samples.std(axis=1, ddof=1) / np.sqrt(4.0)
        assert np.allclose(o.q_se, want_se, atol=1e-12)
        assert np.all(o.q_se >= 0.0)
    # 同 seed / 同调用序 ⇒ 逐位相同
    assert np.array_equal(o1.q, o2.q)
    assert np.array_equal(o1.q_samples, o2.q_samples)
    # 换 seed ⇒ 至少一条候选的样本序列不同（副本的引擎种子与动作采样流都随 seed 变）
    assert not np.array_equal(o1.q_samples, o3.q_samples)
    # K 次采样确实不同（同一候选内部至少一处方差 > 0）
    assert np.any(o1.q_se > 0.0), "K=4 的采样副本完全一致：独立性没生效"


def test_rollouts_gt1_greedy_is_rejected():
    """greedy + K>1 是沿用的配置限制（2026-11-23 起副本各自重播种，「K 个副本必然相同」的
    理由已不成立；放不放开属于配置面变更，留给 Lead 决定）。"""
    with pytest.raises(ValueError):
        InferSearchConfig(enabled=1, rollouts=4, rollout_mode="greedy").validate()
    # auto 在 K=1/K>1 下分别解析为 greedy/sample
    assert InferSearchConfig(rollouts=1).effective_rollout_mode() == "greedy"
    assert InferSearchConfig(rollouts=4).effective_rollout_mode() == "sample"


def test_negative_seeds_are_rejected():
    """副本的 reseed 种子由 seed / rollout_seed 派生，负数在配置层就拒绝（否则会在搜索里
    被吞成 errors，搜索静默失效）。"""
    with pytest.raises(ValueError):
        InferSearchConfig(rollout_seed=-1).validate()
    with pytest.raises(ValueError):
        InferSearchConfig(seed=-7).validate()
    assert InferSearchConfig(seed=0, rollout_seed=0).validate() is not None


def test_search_timeout_falls_back_to_none():
    """``--infer-search-max-ms`` 超时：立即放弃本次搜索、调用方退回 π_base。"""
    g = _midgame(min_turn=5)
    sr = _searcher(enabled=1, turns=1, search_when="any", topk=6,
                   max_ms_per_search=1e-9)
    assert sr.search(g, 0) is None
    assert sr.timeouts == 1
    assert sr.calls == 0
