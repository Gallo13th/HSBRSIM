"""多局并行 PPO 采集（P0 训练 actor 组件）。

与 `collect_ppo_batch` 的串行逐局不同：每个线程一个独立 Game + PPOSelfPlayPolicy，
共享只读模型；若传入 `BatchPPOEvaluator`，多个线程的叶/决策请求会由 BatchLeafServer
聚批。它不改变单局逻辑，只改采集调度。

限制：
- 每个 policy 独立 records，线程安全；
- 引擎 Game 独立；模型只读；
- 这是采集并行；Rust MCTS 仍逐叶回调，但多个搜索线程可共享 batch eval；
- 截断/非法仍按单局汇总。

对外两个入口：

- `collect_ppo_records_parallel(...)`：只返回 `records` 与 meta（进程级 actor pool
  用它把轨迹落盘回传，避免在 worker 里白建 batch）；
- `collect_ppo_batch_parallel(...)`：records -> `PPOBatch`（GAE 在这里算）的包装。
"""

from __future__ import annotations

from hsbg.az.train.game_rules import game_config_json as _game_cfg

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

from .common import (N_ACTIONS, N_PLAYERS, load_engine, mask_from_bytes,
                     to_jsonable)
from .ppo import (CollectConfig, PPOBatch, PPOSelfPlayPolicy, _attach_rank,
                  build_batch_from_records, _weak_bot_action)
from .library_pool import board_signature
from .human_board_pool import HumanBoardStats, SOURCE as HUMAN_BOARD_SOURCE
from .human_board_pool import inject_turn as inject_human_boards
from .mirror_snapshots import (MirrorStats, inject_turn, mirror_seats,
                               mirror_seats_random)
from .move_guard import aggregate_move_guard
from .archetype_bias import aggregate_archetype_bias
from .comp_plan_bias import aggregate_comp_plan
from .reward_shaping import RewardShaper, aggregate_shaping
from .tier_target import TierTargetTracker, aggregate_tier_target
from .curriculum import apply_turn_gold
from .scaling_teacher import ScalingTeacher, in_scaling_window


def _attach_comp_final_bonus(policy: Any, cfg: Any, pj: Dict[str, Any],
                             recs: List[Dict[str, Any]]) -> None:
    """B15：终局阵容目标（aux）+ 可选延迟 bonus（GAE 反向传播）。"""
    try:
        cf = float(getattr(cfg, "comp_final_coef", 0.0) or 0.0)
        ca = float(getattr(cfg, "comp_aux_coef", 0.0) or 0.0)
        cp = getattr(policy, "_cplan", None)
        if (cf <= 0.0 and ca <= 0.0) or not recs or cp is None:
            return
        board = [int(m.get("card") or 0) + 1 for m in (pj.get("board") or [])
                 if int(m.get("card") or 0) > 0]
        met = cp.final_metrics(board)
        if not met:
            return
        keep3 = 1.0 if int(met.get("keep_hits", 0)) >= 3 else 0.0
        bok = 1.0 if bool(met.get("benefit_ok")) else 0.0
        amp = 1.0 if bool(met.get("amp")) else 0.0
        # 只要进入本函数（cf 或 ca>0），就写 aux 目标；aux/cf 任一开启都可消费。
        for r in recs:
            r["final_keep3"] = keep3
            r["final_benefit_ok"] = bok
            if "final_has_amp" not in r:
                r["final_has_amp"] = amp
        try:
            cp.n_aux_targets += 1
        except BaseException:  # noqa: BLE001
            pass
        if cf > 0.0:
            # B15：显式 payoff 代理（keep3 & benefit_ok & amp）也占一部分，
            # 避免只学“三个分项各自出现”却没有组合兑现。
            payoff = 1.0 if (keep3 > 0 and bok > 0 and amp > 0) else 0.0
            bonus = cf * (0.35 * keep3 + 0.35 * bok + 0.15 * amp + 0.15 * payoff)
            if bonus > 0.0:
                recs[-1]["reward"] = float(recs[-1].get("reward", 0.0)) + bonus
                try:
                    cp.n_final_bonus += 1
                except BaseException:  # noqa: BLE001
                    pass
    except BaseException:  # noqa: BLE001 - 目标/reward 不可得不挂
        pass


_COMP_MATCH_SPEC_CACHE: Dict[str, Any] = {}
_COMP_PROGRESS_CACHE: Dict[Any, Any] = {}


def _comp_progress_score(cfg: Any, board: Sequence[int]) -> float:
    """A-lite: single target comp weighted cover score (0..1)."""
    key = (str(getattr(cfg, "comp_progress_spec", "") or ""),
           str(getattr(cfg, "comp_progress_comp", "") or ""),
           float(getattr(cfg, "comp_progress_alpha", 0.7) or 0.7))
    from .comp_match_reward import card_weights, load_spec, match_comp  # noqa: PLC0415
    hit = _COMP_PROGRESS_CACHE.get(key)
    if hit is None:
        spec = _COMP_MATCH_SPEC_CACHE.get(key[0])
        if spec is None:
            spec = load_spec(key[0])
            _COMP_MATCH_SPEC_CACHE[key[0]] = spec
        comps = spec.get("comps") or {}
        comp = comps.get(key[1])
        if comp is None:
            for c in comps.values():
                if str(c.get("name", "")) == key[1]:
                    comp = c
                    break
        if comp is None:
            raise ValueError(f"comp_progress_comp={key[1]!r} 不在 spec")
        w = card_weights(spec, alpha=key[2])
        hit = (spec, comp, w)
        _COMP_PROGRESS_CACHE[key] = hit
    spec, comp, w = hit
    return float(match_comp(board, comp, spec, w)["score"])



def _attach_comp_match_reward(policy: Any, cfg: Any, pj: Dict[str, Any],
                              recs: List[Dict[str, Any]], *,
                              turn_terminal: int = 0,
                              truncated: bool = False) -> Optional[Dict[str, Any]]:
    """B15 V3：全套路终局阵容匹配奖励（默认 coef=0 -> 立即返回 None）。"""
    coef = float(getattr(cfg, "comp_match_coef", 0.0) or 0.0)
    if coef <= 0.0 or not recs:
        return None
    from .comp_match_reward import apply_to_records, load_spec  # noqa: PLC0415

    path = str(getattr(cfg, "comp_match_spec", "") or "")
    if not path:
        raise ValueError("comp_match_coef>0 但 comp_match_spec 为空")
    spec = _COMP_MATCH_SPEC_CACHE.get(path)
    if spec is None:
        spec = load_spec(path)
        _COMP_MATCH_SPEC_CACHE[path] = spec
    board = [int(m.get("card") or 0) + 1 for m in (pj.get("board") or [])
             if int(m.get("card") or 0) > 0]
    meta = apply_to_records(
        recs, board=board, spec=spec, coef=coef,
        threshold=float(getattr(cfg, "comp_match_threshold", 0.35)),
        cap=float(getattr(cfg, "comp_match_cap", 0.40)),
        turn=int(turn_terminal or 0),
        survival_turn=15,
        truncated=bool(truncated),
        alpha=float(getattr(cfg, "comp_match_alpha", 0.7)))
    if meta is not None:
        recs[-1]["comp_match"] = dict(meta)
    return meta


def _attach_target_match_reward(policy: Any, cfg: Any, pj: Dict[str, Any],
                                recs: List[Dict[str, Any]], *,
                                turn_terminal: int = 0,
                                s8: Optional[float] = None,
                                s15: Optional[float] = None,
                                truncated: bool = False) -> Optional[Dict[str, Any]]:
    """B15 V2：final-lineup match reward（默认关闭 -> 立即返回 None、逐位等价）。

    失败必须**抛错**（r_match 非有限 / comp 不在 spec）：不允许静默把 NaN 变 0。
    """
    coef = float(getattr(cfg, "target_reward_coef", 0.0) or 0.0)
    if coef <= 0.0 or not recs:
        return None
    from .target_reward import apply_target_reward  # 惰性：默认关闭零开销

    cp = getattr(policy, "_cplan", None)
    spec = getattr(cp, "spec", None)
    comp_id = str(getattr(cfg, "target_reward_comp", "") or "")
    if spec is None:
        # W=0 时 CompPlanBias 不构造 spec；target reward 仍需要 comp 定义。
        from .comp_plan_bias import CompPlanSpec
        spec = CompPlanSpec(str(getattr(cfg, "comp_plan_spec", "") or ""))
    comp = (getattr(spec, "comps", {}) or {}).get(comp_id)
    if comp is None:
        raise ValueError(f"target_reward_comp={comp_id!r} 不在 comp plan spec")
    board = [int(m.get("card") or 0) + 1 for m in (pj.get("board") or [])
             if int(m.get("card") or 0) > 0]
    return apply_target_reward(
        recs, board_codes=board, comp=comp, spec=spec,
        health=pj.get("health"), turn_terminal=int(turn_terminal),
        truncated=bool(truncated), s8=s8, s15=s15,
        baseline_q10=getattr(cfg, "target_reward_baseline_q10", None),
        baseline_sha=str(getattr(cfg, "target_reward_baseline_sha", "") or ""),
        coef=coef,
        cap=float(getattr(cfg, "target_reward_cap", 0.6) or 0.6))


from .process_value import consume_count, process_target
from hsbg.env import obs_std as _OBS


_COMP_REVIEW_TURNS = (5, 8, 12, 15)


def _comp_review_enabled() -> bool:
    """Phase B：默认关闭；仅 HSBRSIM_COMP_REVIEW=1 时采集复盘数据。"""
    return str(os.environ.get("HSBRSIM_COMP_REVIEW", "0")).strip().lower() in (
        "1", "true", "yes", "on")


def _comp_step_coef() -> float:
    try:
        return float(os.environ.get("HSBRSIM_COMP_STEP_REWARD", "0") or 0.0)
    except ValueError:
        return 0.0


def _comp_keep_count(pj: Dict[str, Any], keep: Any) -> int:
    out = 0
    for x in (pj.get("board") or []):
        try:
            c = int(x.get("card") or 0) + 1 if isinstance(x, dict) else int(x) + 1
        except (TypeError, ValueError):
            c = 0
        if c in keep:
            out += 1
    return out


def _comp_review_snapshot(pj: Dict[str, Any], turn: Optional[int] = None,
                          shop: Any = None) -> Dict[str, Any]:
    """把 player_json 压缩成复盘快照（不含对手信息）。"""
    def _cards(xs: Any) -> List[int]:
        out: List[int] = []
        for x in xs or []:
            if isinstance(x, dict):
                c = int(x.get("card") or 0)
            else:
                try:
                    c = int(x)
                except (TypeError, ValueError):
                    c = 0
            if c > 0:
                out.append(c)
        return out
    return {
        "turn": int(turn if turn is not None else (pj.get("turn") or 0)),
        "tier": int(pj.get("tier") or 0),
        "health": int(pj.get("health") or 0),
        "gold": int(pj.get("gold") or 0),
        "board": _cards(pj.get("board")),
        "hand": _cards(pj.get("hand")),
        "shop": _cards(shop if shop is not None else pj.get("shop")),
        "strength": float(__import__("math").log1p(sum(
            int(m.get("atk") or 0) + int(m.get("hp") or 0)
            for m in (pj.get("board") or []) if isinstance(m, dict)))),
    }


def _one_game(model: Any, cfg: CollectConfig, gi: int, *, search_fn: Any,
              search_config: Any, eval_fn: Any, engine_backend: str, device: str,
              seed: int, gamemode: str, gamma: float = 1.0,
              norm_mean: Any = None,
              norm_std: Any = None) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    policy = PPOSelfPlayPolicy(
        model, device=device, config=cfg, search_fn=search_fn,
        search_config=search_config, eval_fn=eval_fn,
        engine_backend=engine_backend, seed=int(seed) + gi,
        norm_mean=norm_mean, norm_std=norm_std, move_model=False)
    policy.game_id = int(cfg.game_id_offset) + gi
    records: List[Dict[str, Any]] = []
    shaper = RewardShaper(cfg, gamma=gamma)
    tracker = TierTargetTracker(cfg)
    illegal = 0
    truncated = 0
    decisions = 0
    review: Optional[Dict[str, Any]] = (
        {"snapshots": {}, "actions": []} if _comp_review_enabled() else None)
    if gamemode == "self":
        if shaper.enabled:
            raise ValueError(
                "奖励塑形只支持 opponent=bot|weak（单 learner seat）；"
                "self 模式（8 座都是 learner）请设 shaping_coef=0")
        if tracker.enabled:
            raise ValueError(
                "等级进度奖励只支持 opponent=bot|weak（单 learner seat）；"
                "self 模式（8 座都是 learner）请设 tier_target_coef=0")
        from .selfplay import play_selfplay_game
        _samples, meta = play_selfplay_game(
            policy, seed=int(cfg.seed) + gi, game_id=policy.game_id,
            sample_stride=1, max_steps=int(cfg.max_steps))
        decisions += int(meta["decisions"])
        illegal += int(meta["illegal_actions"])
        if bool(meta["truncated"]):
            truncated = 1
        else:
            placements = list(meta["placements"])
            for seat in range(len(placements)):
                seat_recs = [r for r in policy.records if int(r["seat"]) == seat]
                if seat_recs:
                    _attach_rank(seat_recs, int(placements[seat]))
            records.extend(policy.records)
        meta = dict(meta)
        meta["collected_records"] = len(policy.records)
    else:
        E = load_engine()
        policy.reset()
        weak_rng = np.random.default_rng(int(seed) + gi)
        game = E.Game(seed=int(cfg.seed) + gi, config_json=_game_cfg())
        # 塑形：上一决策的 Φ(s') 复用为本决策的 Φ(s)；局末/截断用 Φ(terminal)=0。
        rec_prev: Optional[int] = None
        phi_prev = 0.0
        steps = 0
        s_at_t15: Optional[float] = None   # B13：首次 turn>=15 时的盘面强度（成长斜率用）
        s_at_t8: Optional[float] = None    # B15 V2：首次 turn>=8 的盘面强度（G 因子用）
        while not game.is_over() and steps < int(cfg.max_steps):
            acted = False
            for p in range(N_PLAYERS):
                if not game.needs_action(p):
                    continue
                if int(p) == int(cfg.learner_seat):
                    # 等级进度奖励：本回合第一条 decision 前检查一次 tier
                    tier_delta = tracker.observe(game, int(p))
                    phi_now = 0.0
                    if shaper.enabled:
                        phi_now = shaper.potential(game, int(p))
                        if rec_prev is not None:
                            shaper.attach(policy.records, rec_prev, policy.game_id,
                                          phi_prev, phi_now)
                    _turn_pre = int(game.turn)
                    dec = policy.decide(game, int(p))
                    mask = mask_from_bytes(game.legal_mask(int(p)))
                    action = int(dec.action)
                    if not (0 <= action < N_ACTIONS and bool(mask[action])):
                        illegal += 1
                        action = int(np.flatnonzero(mask)[0]) if mask.any() else 0
                    _step_coef = _comp_step_coef()
                    _before_r = None
                    if _step_coef > 0.0:
                        try:
                            _before_r = json.loads(game.player_json(int(p)))
                        except BaseException:  # noqa: BLE001
                            _before_r = None
                    if review is not None:
                        try:
                            _pj_pre = json.loads(game.player_json(int(p)))
                            _shop_pre = None
                            try:
                                _view_pre = json.loads(game.view(int(p)))
                                _shop_pre = (_view_pre.get("me") or {}).get("shop")
                            except BaseException:  # noqa: BLE001
                                _shop_pre = None
                            _snap_pre = _comp_review_snapshot(
                                _pj_pre, turn=int(game.turn), shop=_shop_pre)
                            if _snap_pre.get("shop"):
                                review.setdefault("shops", [])
                                if len(review["shops"]) < 400:
                                    review["shops"].append({
                                        "turn": int(_snap_pre["turn"]),
                                        "shop": list(_snap_pre["shop"]),
                                        "gold": int(_snap_pre["gold"]),
                                    })
                            _t_pre = int(_snap_pre["turn"])
                            if (_t_pre in _COMP_REVIEW_TURNS
                                    and str(_t_pre) not in review["snapshots"]):
                                review["snapshots"][str(_t_pre)] = _snap_pre
                        except BaseException:  # noqa: BLE001
                            pass
                    game.step(int(p), action)
                    try:
                        _note = getattr(policy, "note_execution", None)
                        if _note is not None:
                            _note(action, seat=int(p), turn=_turn_pre,
                                  accepted=True, game=game,
                                  game_id=int(policy.game_id))
                    except BaseException:  # noqa: BLE001 - 诊断不影响采集
                        pass
                    if _before_r is not None and _step_coef > 0.0:
                        try:
                            _cp = getattr(policy, "_cplan", None)
                            _cid = str(getattr(_cp, "last_comp", "") or "")
                            if (not _cid and _cp is not None and _cp.spec is not None
                                    and len(_cp.spec.comps) == 1):
                                _cid = next(iter(_cp.spec.comps))
                            _comp = (_cp.spec.comps.get(_cid) if _cp is not None
                                     and _cp.spec is not None else None)
                            if _comp is not None and policy.records:
                                _keep = set(_comp.get("keep") or set()) - set(
                                    _comp.get("econ") or set())
                                _after_r = json.loads(game.player_json(int(p)))
                                _d_keep = (_comp_keep_count(_after_r, _keep)
                                           - _comp_keep_count(_before_r, _keep))
                                def _mb(pj):
                                    codes = [int(x.get("card") or 0) + 1
                                             for x in (pj.get("board") or [])
                                             if int(x.get("card") or 0) > 0]
                                    return _cp.final_metrics(codes) or {}
                                _bm, _am = _mb(_before_r), _mb(_after_r)
                                _same = str(_am.get("comp") or "") == _cid
                                _d_ben = (1 if (_same and _am.get("benefit_ok")) else 0) \
                                    - (1 if (_bm.get("benefit_ok") and
                                            str(_bm.get("comp") or "") == _cid) else 0)
                                _d_amp = (1 if (_same and _am.get("amp")) else 0) \
                                    - (1 if (_bm.get("amp") and
                                            str(_bm.get("comp") or "") == _cid) else 0)
                                _bonus = _step_coef * (float(_d_keep) + 2.0 * _d_ben
                                                       + 0.5 * _d_amp)
                                if _bonus:
                                    policy.records[-1]["reward"] = float(
                                        policy.records[-1].get("reward", 0.0)) + _bonus
                        except BaseException:  # noqa: BLE001
                            pass
                    if review is not None:
                        try:
                            _pj_r = json.loads(game.player_json(int(p)))
                            _snap = _comp_review_snapshot(_pj_r, turn=int(game.turn))
                            _t = int(_snap["turn"])
                            if len(review["actions"]) < 4000:
                                review["actions"].append({
                                    "turn": _t, "a": int(action),
                                    "tier": int(_snap["tier"]),
                                    "health": int(_snap["health"]),
                                    "gold": int(_snap["gold"]),
                                    "board": list(_snap["board"]),
                                })
                        except BaseException:  # noqa: BLE001
                            pass
                    if shaper.enabled:
                        rec_prev = len(policy.records) - 1
                        phi_prev = phi_now
                    if tier_delta:
                        tracker.queue(len(policy.records) - 1, policy.game_id, tier_delta)
                    decisions += 1
                    if s_at_t15 is None:
                        try:
                            if int(json.loads(game.player_json(int(p))).get("turn") or 0) >= 15:
                                _pj15 = json.loads(game.player_json(int(cfg.learner_seat)))
                                s_at_t15 = float(np.log1p(sum(
                                    int(m.get("atk") or 0) + int(m.get("hp") or 0)
                                    for m in (_pj15.get("board") or []))))
                        except BaseException:  # noqa: BLE001
                            pass
                    if (s_at_t8 is None
                            and float(getattr(cfg, "target_reward_coef", 0.0) or 0.0) > 0.0):
                        try:
                            if int(json.loads(game.player_json(int(p))).get("turn") or 0) >= 8:
                                _pj8 = json.loads(game.player_json(int(cfg.learner_seat)))
                                s_at_t8 = float(sum(
                                    int(m.get("atk") or 0) + int(m.get("hp") or 0)
                                    for m in (_pj8.get("board") or [])))
                        except BaseException:  # noqa: BLE001
                            pass
                elif gamemode == "weak":
                    game.step(int(p), _weak_bot_action(game, int(p), weak_rng))
                else:
                    game.bot_play(int(p))
                steps += 1
                acted = True
                if game.is_over():
                    break
            if not acted:
                break
        try:
            _fin = getattr(policy, "finalize_capture", None)
            if _fin is not None:
                _rank = (int(list(game.placements())[int(cfg.learner_seat)])
                         if game.is_over() else 0)
                _fin(game, int(cfg.learner_seat), rank=_rank,
                     terminated=bool(game.is_over()),
                     truncated=bool(not game.is_over()),
                     game_id=int(policy.game_id))
        except BaseException:  # noqa: BLE001 - capture 失败不影响训练
            pass
        if shaper.enabled and rec_prev is not None:
            # 局末/截断：Φ(terminal)=0（有限时域目标；保证 F 望远镜求和）。
            shaper.attach(policy.records, rec_prev, policy.game_id, phi_prev, 0.0)
        # tier-target 增量统一在势函数回填之后叠加（避免覆盖写互相踩）
        tracker.flush(policy.records)
        if game.is_over():
            rank = int(list(game.placements())[int(cfg.learner_seat)])
            _attach_rank(policy.records, rank)
            # B10：终局盘面强度 log1p(Σatk+hp)（同一局所有记录共享）
            _fs = None
            _ft = None
            try:
                _pj = json.loads(game.player_json(int(cfg.learner_seat)))
                _fs = float(np.log1p(sum(
                    int(m.get("atk") or 0) + int(m.get("hp") or 0)
                    for m in (_pj.get("board") or []))))
                _ft = float((_pj.get("tier") or 0)) / 6.0
            except BaseException:  # noqa: BLE001
                _fs = None
                _ft = None
            _fa = None
            _fg = None
            try:
                _am = 0
                for _m in (_pj.get("board") or []):
                    try:
                        if E.card_info(int(_m.get("card") or 0) + 1)[2] in (
                                "布莱恩·铜须", "达卡莱附魔师", "提图斯·瑞文戴尔"):
                            _am = 1
                    except BaseException:  # noqa: BLE001
                        pass
                _fa = float(_am)
                if _fs is not None and s_at_t15 is not None:
                    _fg = float(_fs) - float(s_at_t15)
            except BaseException:  # noqa: BLE001
                _fa = None
                _fg = None
            if _fs is not None:
                for _r in policy.records:
                    _r["final_strength"] = float(_fs)
                    if _ft is not None:
                        _r["final_tier"] = float(_ft)
                    if _fa is not None:
                        _r["final_has_amp"] = float(_fa)
                    if _fg is not None:
                        _r["final_growth"] = float(_fg)
            # 长强局加权（--game-weight-mode != none）：每局记录长度与对手最强盘面
            if str(getattr(cfg, "game_weight_mode", "none") or "none") != "none":
                _gt = max((int(r.get("turn", 0) or 0) for r in policy.records), default=0)
                _gs = _max_opp_strength(game, int(cfg.learner_seat), N_PLAYERS)
                for _r in policy.records:
                    _r["game_turns"] = int(_gt)
                    _r["game_bot_strength"] = float(_gs)
            _attach_comp_final_bonus(policy, cfg, _pj or {}, policy.records)
            _attach_target_match_reward(
                policy, cfg, _pj or {}, policy.records,
                turn_terminal=int(game.turn), s8=s_at_t8,
                s15=(float(np.expm1(s_at_t15)) if s_at_t15 is not None else None),
                truncated=False)
            records.extend(policy.records)
            meta = {"game_id": policy.game_id, "seed": int(cfg.seed) + gi,
                    "steps": int(steps), "decisions": int(decisions),
                    "truncated": 0, "records": len(policy.records), "rank": rank}
            try:
                _cpm = policy.comp_plan_meta()
                if _cpm:
                    meta["comp_plan"] = _cpm
            except BaseException:  # noqa: BLE001
                pass
        else:
            truncated = 1
            meta = {"game_id": policy.game_id, "seed": int(cfg.seed) + gi,
                    "steps": int(steps), "decisions": int(decisions),
                    "truncated": 1, "records": 0, "rank": None}
    global _GW_DBG_PRINTED
    if (str(getattr(cfg, "game_weight_mode", "none") or "none") != "none"
            and records and not _GW_DBG_PRINTED):
        _GW_DBG_PRINTED = True
        _gs = sorted(float(r.get("game_bot_strength") or 0.0) for r in records)
        _gt = sorted(float(r.get("game_turns") or 0) for r in records)
        _nz = sum(1 for x in _gs if x > 0.0)
        print(f"[game_weight] shard ok: records={len(records)} "
              f"bot_str_p50={_gs[len(_gs) // 2]:.0f} nonzero={_nz}/{len(_gs)} "
              f"turns_p50={_gt[len(_gt) // 2]:.0f}", flush=True)
    meta["illegal_actions"] = int(illegal)
    meta["truncated"] = int(truncated)
    if illegal:
        # 非法动作兜底会改写真实 action/logprob；该局整局丢弃，禁止进入 PPO。
        records = []
        meta["dropped_invalid"] = 1
    meta["search_calls"] = int(policy.search_calls)
    meta["search_failures"] = int(policy.search_failures)
    meta["forced_end_turns"] = int(policy.forced_actions)
    meta.update(shaper.stats())
    meta.update(tracker.stats())
    meta.update(policy.move_guard_meta())
    meta.update(policy.archetype_bias_meta())
    # 31 套攻略规格偏置统计（默认关闭 -> 空 dict，不新增键）。
    meta.update(policy.comp_plan_meta())
    # B15 升本 soft bias 统计（默认关闭 -> 空 dict，不新增键）。
    meta.update(policy.upgrade_bias_meta())
    _cm = policy.capture_meta()
    if _cm:
        meta["capture"] = {**_cm, "requested_games": 1}
    if review is not None and not truncated:
        try:
            review["final"] = _comp_review_snapshot(
                json.loads(game.player_json(int(cfg.learner_seat))), turn=int(game.turn))
            meta["comp_review"] = to_jsonable(review)
        except BaseException:  # noqa: BLE001
            pass
    return records, meta


def collect_ppo_records_parallel(
        model: Any, config: Optional[CollectConfig] = None, *,
        workers: int = 16,
        search_fn: Optional[Callable[..., Any]] = None,
        search_config: Any = None,
        eval_fn: Optional[Callable[..., Any]] = None,
        engine_backend: str = "auto", device: str = "cpu",
        seed: int = 0,
        gamma: float = 1.0,
        norm_mean: Optional[np.ndarray] = None,
        norm_std: Optional[np.ndarray] = None,
        progress: bool = False) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """多线程采集轨迹，返回 ``(records, meta)``；不构建 PPOBatch。"""
    cfg = config or CollectConfig()
    mode = str(cfg.opponent).strip().lower()
    if mode not in ("self", "bot", "weak"):
        raise ValueError(f"opponent 只能是 self|bot|weak，得到 {cfg.opponent!r}")
    workers = max(1, int(workers))
    t0 = time.time()
    results: List[Any] = [None] * int(cfg.games)
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(_one_game, model, cfg, gi, search_fn=search_fn,
                          search_config=search_config, eval_fn=eval_fn,
                          engine_backend=engine_backend, device=device,
                          seed=int(seed), gamemode=mode, gamma=float(gamma),
                          norm_mean=norm_mean, norm_std=norm_std): gi
                for gi in range(int(cfg.games))}
        for f in as_completed(futs):
            gi = futs[f]
            results[gi] = f.result()
            if progress:
                meta = results[gi][1]
                print(f"[parallel] gid={gi} decisions={meta.get('decisions')} "
                      f"trunc={meta.get('truncated')}", flush=True)
    records: List[Dict[str, Any]] = []
    games_meta: List[Dict[str, Any]] = []
    decisions = illegal = truncated = search_calls = search_fail = forced = 0
    invalid_games = 0
    dropped_decisions = 0
    for recs, meta in results:
        records.extend(recs)
        games_meta.append(meta)
        decisions += int(meta.get("decisions", 0))
        if int(meta.get("dropped_invalid", 0)):
            invalid_games += 1
            dropped_decisions += int(meta.get("decisions", 0))
        illegal += int(meta.get("illegal_actions", 0))
        truncated += int(meta.get("truncated", 0))
        search_calls += int(meta.get("search_calls", 0))
        search_fail += int(meta.get("search_failures", 0))
        forced += int(meta.get("forced_end_turns", 0))
    if not records:
        raise RuntimeError(f"并行采集无有效轨迹（{truncated}/{len(games_meta)} 截断）")
    elapsed_s = time.time() - t0
    meta_out: Dict[str, Any] = {
        "mode": ("vs_bot" if mode == "bot" else ("vs_weak" if mode == "weak" else "selfplay")),
        "parallel_workers": workers,
        "requested_games": int(cfg.games),
        "games": len(games_meta) - truncated,
        "truncated_games": truncated,
        "decisions": decisions,
        "illegal_actions": illegal,
        "invalid_games": int(invalid_games),
        "dropped_decisions": int(dropped_decisions),
        "seed": int(seed),
        "behavior": str(cfg.behavior),
        "search_calls": search_calls,
        "search_failures": search_fail,
        "forced_end_turns": forced,
        "search_enabled": bool(search_fn is not None),
        "elapsed_s": elapsed_s,
        "samples_per_game": len(records) / max(len(games_meta) - truncated, 1),
        "games_meta": to_jsonable(games_meta),
    }
    # 势函数塑形统计（默认关闭 -> 空 dict，不新增键）
    meta_out.update(aggregate_shaping(games_meta, elapsed_s=elapsed_s))
    # 等级进度奖励统计（默认关闭 -> 空 dict，不新增键）
    meta_out.update(aggregate_tier_target(games_meta))
    # 换位去抖守卫统计（默认关闭 -> 空 dict，不新增键）
    meta_out.update(aggregate_move_guard(games_meta))
    # 流派软偏置统计（默认关闭 -> 空 dict，不新增键）
    meta_out.update(aggregate_archetype_bias(games_meta))
    # 31 套攻略规格偏置（self-play 逐局路径同样回传；默认关闭 -> 空 dict）
    meta_out.update(aggregate_comp_plan(games_meta))
    _caps = [dict(m.get("capture") or {}) for m in games_meta
             if m.get("capture")]
    if _caps:
        _cagg = {
            "requested_games": int(cfg.games),
            "n_episodes": int(sum(int(c.get("n_episodes", 0) or 0) for c in _caps)),
            "n_steps": int(sum(int(c.get("n_steps", 0) or 0) for c in _caps)),
            "n_finalize_missing": int(sum(
                int(c.get("n_finalize_missing", 0) or 0) for c in _caps)),
            "n_action_mismatch": int(sum(
                int(c.get("n_action_mismatch", 0) or 0) for c in _caps)),
            "events_hook": bool(any(bool(c.get("events_hook")) for c in _caps)),
        }
        _cagg["complete"] = bool(
            _cagg["n_episodes"] == int(cfg.games)
            and _cagg["n_finalize_missing"] == 0)
        meta_out["capture"] = _cagg
        if (str(getattr(cfg, "capture_replay_dir", "") or "").strip()
                and not _cagg["complete"]):
            raise RuntimeError(
                "replay capture 不完整（fail-closed）：requested="
                f"{int(cfg.games)} episodes={_cagg['n_episodes']} "
                f"finalize_missing={_cagg['n_finalize_missing']}；"
                "不能把少写/漏写的 capture 当成真实局数")
    return records, meta_out


def collect_ppo_batch_parallel(model: Any, config: Optional[CollectConfig] = None, *,
                               workers: int = 16,
                               search_fn: Optional[Callable[..., Any]] = None,
                               search_config: Any = None,
                               eval_fn: Optional[Callable[..., Any]] = None,
                               engine_backend: str = "auto", device: str = "cpu",
                               seed: int = 0, gamma: float = 1.0, lam: float = 0.95,
                               step_penalty: float = 0.0,
                               norm_mean: Optional[np.ndarray] = None,
                               norm_std: Optional[np.ndarray] = None,
                               progress: bool = False,
                               adv_estimator: str = "gae",
                               power_alpha: float = 0.5,
                               power_kappa: float = 3.0,
                               power_normalize: bool = True,
                               power_cutoff: int = 0,
                               credit_timebase: str = "decision",
                               rank_utility_coef: float = 1.0,
                               terminal_strength_coef: float = 0.0,
                               game_weight_mode: str = "none",
                               game_weight_alpha: float = 0.5,
                               game_weight_beta: float = 0.5,
                               game_weight_floor: float = 0.5,
                               game_weight_cap: float = 2.0) -> Tuple[PPOBatch, Dict[str, Any]]:
    t0 = time.time()
    records, meta_out = collect_ppo_records_parallel(
        model, config, workers=workers, search_fn=search_fn,
        search_config=search_config, eval_fn=eval_fn,
        engine_backend=engine_backend, device=device, seed=seed, gamma=gamma,
        norm_mean=norm_mean, norm_std=norm_std, progress=progress)
    batch = build_batch_from_records(records, gamma=gamma, lam=lam,
                                     step_penalty=step_penalty, meta=meta_out,
                                     seq_aux=bool(getattr(config, "seq_aux", False)),
                                     adv_estimator=adv_estimator,
                                     power_alpha=power_alpha,
                                     power_kappa=power_kappa,
                                     power_normalize=power_normalize,
                                     power_cutoff=power_cutoff,
                                     credit_timebase=credit_timebase,
                                     rank_utility_coef=rank_utility_coef,
                                     terminal_strength_coef=terminal_strength_coef,
                                     game_weight_mode=str(
                                         game_weight_mode if str(game_weight_mode) != "none"
                                         else getattr(config, "game_weight_mode", "none")),
                                     game_weight_alpha=float(game_weight_alpha),
                                     game_weight_beta=float(game_weight_beta),
                                     game_weight_floor=float(game_weight_floor),
                                     game_weight_cap=float(game_weight_cap))
    batch.meta.update({"collect_seconds": time.time() - t0,
                       "collect": {k: v for k, v in meta_out.items()
                                   if k != "games_meta"}})
    # Phase B：comp_review 数据默认只存在 meta 里，训练日志会 strip；需要显式落盘。
    _dump = os.environ.get("HSBRSIM_COMP_REVIEW_DUMP", "").strip()
    if _dump and meta_out.get("games_meta"):
        try:
            os.makedirs(_dump, exist_ok=True)
            _p = os.path.join(_dump, f"games_meta_{int(time.time() * 1000)}.jsonl")
            with open(_p, "w", encoding="utf-8") as _f:
                for _m in meta_out["games_meta"]:
                    _f.write(json.dumps(_m, ensure_ascii=False, default=str) + "\n")
        except BaseException:  # noqa: BLE001
            pass
    return batch, batch.meta


__all__ = ["collect_ppo_records_parallel", "collect_ppo_batch_parallel"]


_GW_DBG_PRINTED = False


def _max_opp_strength(game: Any, learner_seat: int, n_players: int) -> float:
    """对手（非 learner 座位）终局最强盘面 Σ(atk+hp)，用于 --game-weight-mode 的长强加权。"""
    best = 0.0
    for s in range(int(n_players)):
        if int(s) == int(learner_seat):
            continue
        try:
            pj = json.loads(game.player_json(int(s)))
        except BaseException:  # noqa: BLE001
            continue
        tot = 0.0
        for m in (pj.get("board") or []):
            try:
                tot += float(m.get("atk", 0) or 0) + float(m.get("hp", 0) or 0)
            except BaseException:  # noqa: BLE001
                continue
        if tot > best:
            best = tot
    return best


def collect_ppo_lockstep(model: Any, cfg: CollectConfig, *, eval_fn: Any,
                         device: str = "cpu", seed: int = 0,
                         games: Optional[int] = None, gamemode: str = "bot",
                         engine_backend: str = "auto",
                         norm_mean: Any = None, norm_std: Any = None,
                         library_pool: Any = None, library_p: float = 0.0,
                         library_rng: Any = None,
                         trajectory_pool: Any = None, trajectory_p: float = 0.0,
                         opponent_policy: Any = None,
                         mirror_pool: Any = None, mirror_seats_count: int = 0,
                         mirror_p: float = 0.0, mirror_p_ramp: str = "",
                         mirror_seat_random: bool = False,
                         human_board_pool: Any = None,
                         human_board_p: float = 0.0,
                         human_board_seats: int = 2,
                         human_board_sample: str = "auto",
                         human_board_set_tier: bool = True,
                         human_board_fidelity: str = "board",
                         human_board_fast_inject: bool = False,
                         gamma: float = 1.0,
                         behavior_mix: Any = None,
                         ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """lock-step 采集：N 局同步推进，每轮把所有待决策局拼成一个 batch 前向一次。

    与 ``_one_game`` 的逐局循环等价（同样的对手推进、守卫、截断与名次回填），
    区别只在调度：决策请求摊薄成「每轮一次批量前向」，batch fill 从 ~0.1 提到 ~1.0。

    只支持 ``gamemode in {"bot", "weak"}``（自对弈 8 座仍走逐局路径）。

    回合末场面快照镜像（``mirror_pool`` 非空且 ``mirror_p>0``）：在每个**新回合**开始、
    任何座位行动前，按概率给 seat ``1..mirror_seats_count`` 注入该 turn 的快照
    （缺帧跳过；引擎拒绝的座位保持原 bot 状态）。默认关闭（``mirror_p=0``）。

    **人类战团注入**（``human_board_pool`` 非空且 ``human_board_p>0``）：同样在**新回合**
    开始、任何座位行动前，从全部非 learner 座位里随机抽 ``human_board_seats`` 个，按
    ``human_board_p`` 逐个注入该 turn 的人类战团（board-only；见
    ``docs/HUMAN_BOARD_OPPONENT.md``）。与镜像快照可同时开，但**同座位同回合只允许一个**：
    镜像快照优先（镜像注过 / 被它置 ``ended_turn`` 的座位记 ``skipped_by_mirror``）。
    被注入了人类战团的座位**本回合照常行动**（bot 在人类战团之上继续打），这与镜像
    「整场面 = 回合末 → ended_turn」的语义不同。

    **保真度**（``human_board_fidelity``，默认 ``board``）：``board`` 走
    ``Game.inject_board``（board-only，逐位等价旧行为）；``hand`` / ``full`` 走
    ``Game.apply_turn_snapshots``（Python 侧封装，Rust 零改动）把手牌 / 可推断
    counters 一起注入，注入后仍把 ``ended_turn`` 复位，让座位照常行动（同上语义）。
    见 ``docs/FIDELITY_INJECTION.md``。

    课程模式（``mirror_seat_random=True``）：每回合用 :func:`mirror_seats_random` 从全部
    非 learner 座位重抽 ``mirror_seats_count`` 个（learner 一定不在其中）；默认 False 时
    仍用固定 ``seat 1..N``，行为与旧版一致。``mirror_p_ramp`` 只用于 meta 记录（有效 p 由
    训练入口按 iteration 求值后写入 ``mirror_p``）。

    **势函数奖励塑形**（``cfg.shaping_coef != 0``；默认 0 = 零影响）：每个 learner 决策
    前读一次 Φ(s)（``observe`` 快路径，约 1.5–2 µs），它同时是上一决策的 Φ(s')；把
    ``F = λ(γΦ(s') - Φ(s))`` 写到该决策 record 的 ``reward`` 字段（局末 Φ=0）。
    见 ``docs/REWARD_SHAPING.md``。

    **等级进度奖励**（``cfg.tier_target_coef != 0``；默认 0 = 零影响）：每局一个
    :class:`~hsbg.az.train.tier_target.TierTargetTracker`；learner 每个新回合起点读一次
    ``tier``，未达 ``tier_target_table[turn]`` 时给该回合第一条 decision 扣
    ``coef*tier_penalty``，首次达标一次性加 ``coef*tier_bonus``（每档一次）。增量在
    势函数终局回填之后统一叠加到 ``record["reward"]``。见 ``docs/TIER_TARGET.md``。
    """
    if str(gamemode) not in ("bot", "weak"):
        raise ValueError(f"lockstep 只支持 bot/weak，收到 {gamemode!r}")
    E = load_engine()
    t_start = time.time()
    shaper = RewardShaper(cfg, gamma=gamma)
    n = int(games if games is not None else cfg.games)
    policy = PPOSelfPlayPolicy(
        model, device=device, config=cfg, search_fn=None, search_config=None,
        eval_fn=eval_fn, engine_backend=engine_backend, seed=int(seed),
        norm_mean=norm_mean, norm_std=norm_std, move_model=False,
        behavior_mix=behavior_mix)
    policy.reset()
    seat = int(cfg.learner_seat)
    max_steps = int(cfg.max_steps)
    _curr_mult = float(getattr(cfg, "curriculum_gold_mult", 1.0) or 1.0)
    _teacher_on = bool(getattr(cfg, "teacher_bc", False))
    _process_on = bool(getattr(cfg, "process_value", False))
    _teacher = ScalingTeacher() if _teacher_on else None
    states: List[Dict[str, Any]] = []
    for gi in range(n):
        g0 = E.Game(seed=int(cfg.seed) + gi, config_json=_game_cfg())
        states.append({
            "gi": gi, "gid": int(cfg.game_id_offset) + gi,
            "game": g0,
            "rng": np.random.default_rng(int(seed) + gi),
            "steps": 0, "decisions": 0, "illegal": 0, "done": False, "truncated": 0,
            "rec_start": 0,
            # B13/B14：首次 turn>=15 的盘面强度（final_growth 的基线）
            "s_at_t15": None,
            "s_at_t8": None,
            # 回合末快照镜像：当前 turn 记作「已处理」→ 只在**新**回合注入
            "mirror_turn": int(g0.turn),
            "mirror_rng": __import__("random").Random(int(cfg.seed) + int(seed) + gi * 31),
            "mirror_stats": MirrorStats(),
            # 本回合镜像快照实际注入的座位（人类战团据此让路 → skipped_by_mirror）
            "mirror_applied_seats": [],
            # 人类战团（board-only）注入：独立的 turn 游标 / RNG / 计数
            "human_turn": int(g0.turn),
            "human_rng": __import__("random").Random(
                int(cfg.seed) + int(seed) + gi * 53 + 11),
            "human_stats": HumanBoardStats(),
            # 等级进度奖励状态机（每局独立；coef=0 时 disabled = 零开销）
            "tier_target": TierTargetTracker(cfg),
            # A-lite：单目标 comp 的每回合稠密进度
            "comp_progress_last": None,
            "comp_progress_turn": -1,
            "comp_progress_sum": 0.0,
            "comp_progress_n": 0,
            # 经济课程：当前已应用金币倍数的回合 / 上一回合结束时的金币结余
            "curr_turn": -1,
            "curr_carry": 0,
            "curr_turns": 0,
            "curr_extra": 0,
            # 缩放教师 / 过程价值标签计数
            "teacher_labels": 0,
            "process_labels": 0,
            # 过程价值：consume 日志增量缓存 / 每回合首个决策的目标
            "consume_seen": 0,
            "consume_turn": -1,
            "process_turn": -1,
            "process_turn_target": None,
        })
    if _process_on:
        if not hasattr(states[0]["game"], "set_record_log"):
            raise RuntimeError(
                "process_value=True 需要 hsbg_engine.Game.set_record_log/log："
                "当前 import 的引擎太旧")
        for st in states:
            st["game"].set_record_log(True)
    rounds = 0
    tier_on = any(bool(st["tier_target"].enabled) for st in states)
    _comp_progress_coef = float(getattr(cfg, "comp_progress_coef", 0.0) or 0.0)
    _comp_progress_on = _comp_progress_coef > 0.0
    trajectory_p = max(0.0, min(1.0, float(trajectory_p)))
    lib_traj_used = 0
    if trajectory_pool is not None and trajectory_p > 0.0:
        import random as _random
        trng = _random.Random(int(cfg.seed) + int(seed) + 17)
        from .trajectory_pool import ReplayScript
        for st in states:
            if trng.random() >= trajectory_p:
                continue
            new_game = None
            traj = None
            for _try in range(4):                  # 重采样：恢复点必须让 learner 活着
                cand = trajectory_pool.sample(trng)
                if cand is None:
                    break
                try:
                    g2 = E.Game.from_json(cand.frames[0]["state"])
                except BaseException:  # noqa: BLE001
                    continue
                if int(list(g2.placements())[seat]) != 0:
                    st["traj_skipped"] = st.get("traj_skipped", 0) + 1
                    continue
                traj, new_game = cand, g2
                break
            if traj is None or new_game is None:
                continue
            st["game"] = new_game
            if _process_on and hasattr(new_game, "set_record_log"):
                new_game.set_record_log(True)
            st["traj"] = ReplayScript(traj, learner_seat=seat)
            st["traj_turn"] = int(traj.frames[0]["turn"])
            st["steps"] = 0
            st["rng"] = np.random.default_rng(int(seed) + st["gi"] + 7919)
            st["mirror_turn"] = int(new_game.turn)
            lib_traj_used += 1
    n_frozen = max(0, min(7, int(getattr(cfg, "frozen_seats", 0))))
    frozen_set = tuple(range(1, 1 + n_frozen)) if opponent_policy is not None else ()
    for st in states:
        st["frozen_set"] = frozen_set
    # ── 回合末场面快照镜像（默认关闭） ──────────────────────────────────────
    mirror_p = max(0.0, min(1.0, float(mirror_p)))
    mirror_on = mirror_pool is not None and mirror_p > 0.0 and int(mirror_seats_count) > 0
    mirror_targets = (mirror_seats(int(mirror_seats_count), N_PLAYERS, seat)
                      if mirror_on else [])
    # 脚本席必须是纯脚本阵容：镜像快照/人类战团注入都不得占用这些座位，
    # 否则脚本席会被快照替换（A/B 不再干净）。见 docs/COMP_SCRIPT_SEATS.md。
    if mirror_on and frozen_set:
        mirror_targets = [s for s in mirror_targets if s not in frozen_set]
    # ── 人类战团（board-only）注入（默认关闭） ──────────────────────────────
    human_p = max(0.0, min(1.0, float(human_board_p)))
    human_on = (human_board_pool is not None and human_p > 0.0
                and int(human_board_seats) > 0)
    human_targets = int(human_board_seats) if human_on else 0
    human_set_tier = bool(human_board_set_tier)
    # 引擎能力校验：注入 API 只在较新的 hsbg_engine 构建里；缺失时**必须显式失败**，
    # 否则每回合都会静默计 errors、注入实际上完全没生效（历史上曾因此白跑）。
    _probe = states[0]["game"]
    if mirror_on and not hasattr(_probe, "apply_turn_snapshots"):
        raise RuntimeError(
            "hsbg_engine.Game 缺少 apply_turn_snapshots：当前 import 的引擎是旧构建"
            f"（{getattr(__import__('hsbg_engine'), '__file__', '?')}）。"
            "请用 `PYTHONPATH=rust/python:.` 或 `pip install -e rust/python` 后重跑。")
    if human_on and not hasattr(_probe, "inject_board"):
        raise RuntimeError(
            "hsbg_engine.Game 缺少 inject_board：当前 import 的引擎是旧构建"
            f"（{getattr(__import__('hsbg_engine'), '__file__', '?')}）。"
            "请用 `PYTHONPATH=rust/python:.` 或 `pip install -e rust/python` 后重跑。")
    human_fidelity = str(human_board_fidelity or "board").strip().lower()
    if human_fidelity not in ("board", "hand", "full"):
        raise ValueError(f"human_board_fidelity 非法: {human_board_fidelity!r}"
                         "（只支持 board/hand/full）")
    human_fast_inject = bool(human_board_fast_inject) and human_fidelity != "board"
    if human_on and human_fidelity != "board":
        _pk = int(getattr(human_board_pool, "payload_kept", 0) or 0)
        if _pk <= 0:
            raise RuntimeError(
                f"--human-board-fidelity={human_fidelity} 需要准完整库"
                '（"data/real_library/library_real_quasi_full.jsonl"，'
                "由 scripts/build_fidelity_library.py 生成）；当前人类战团库没有任何"
                " board_detail payload，注入会 100% 退化成 board-only。")
        need = "apply_turn_snapshots"
        if not hasattr(_probe, need):
            raise RuntimeError(f"hsbg_engine.Game 缺少 {need}：旧构建无法做 hand/full 注入")

    def _maybe_mirror(st: Dict[str, Any]) -> None:
        """新回合开始、任何座位行动前注入该 turn 的快照（每 turn 只尝试一次）。"""
        if not mirror_on:
            return
        g = st["game"]
        t = int(g.turn)
        if t == int(st.get("mirror_turn", t)):
            return
        st["mirror_turn"] = t
        st["mirror_applied_seats"] = []
        # 课程模式：每回合从全部非 learner 座位重抽；默认仍用固定 1..N。
        targets = (mirror_seats_random(int(mirror_seats_count), st["mirror_rng"],
                                       N_PLAYERS, seat)
                   if mirror_seat_random else mirror_targets)
        if frozen_set:
            targets = [s for s in targets if s not in frozen_set]
        inject_turn(g, mirror_pool, t, seats=targets, p=mirror_p,
                    rng=st["mirror_rng"], learner_seat=seat,
                    stats=st["mirror_stats"],
                    applied_out=st["mirror_applied_seats"])

    def _maybe_human_board(st: Dict[str, Any]) -> None:
        """新回合开始、任何座位行动前注入人类战团（每 turn 只尝试一次）。

        必须在 :func:`_maybe_mirror` **之后**调用：镜像快照占用过的座位（本回合已
        ``ended_turn``）一律让路，并记 ``skipped_by_mirror``。
        """
        if not human_on:
            return
        g = st["game"]
        t = int(g.turn)
        if t == int(st.get("human_turn", t)):
            return
        st["human_turn"] = t
        # 脚本席（frozen_set）必须保持纯脚本阵容：显式排座，从非 learner、非脚本席里
        # 抽 human_targets 个（为空则不注入）。
        seats_arg = None
        if frozen_set:
            _pool = [s for s in range(N_PLAYERS)
                     if s != int(seat) and s not in frozen_set]
            _k = max(0, min(int(human_targets), len(_pool)))
            seats_arg = (sorted(st["human_rng"].sample(_pool, _k))
                         if _k > 0 else [])
        inject_human_boards(
            g, human_board_pool, t, seats_count=human_targets, p=human_p,
            rng=st["human_rng"], learner_seat=seat, stats=st["human_stats"],
            mirror_seats=st.get("mirror_applied_seats") or (),
            num_players=N_PLAYERS, set_tier=human_set_tier,
            fidelity=human_fidelity, fast_inject=human_fast_inject,
            seats=seats_arg)

    def _maybe_inject(st: Dict[str, Any]) -> None:
        """新回合注入总入口（顺序固定：镜像快照 → 人类战团）。"""
        _maybe_mirror(st)
        _maybe_human_board(st)

    library_p = max(0.0, min(1.0, float(library_p)))
    if library_pool is not None and library_p > 0.0:
        raise RuntimeError(
            "v1 单座位镜像注入未通过终审，禁止在训练中使用；请改用 "
            "--trajectory-pool/--trajectory-p（整局状态轨迹库）")
        import random as _random
        library_rng = library_rng or _random.Random(int(cfg.seed) + int(seed))
        for st in states:
            st["lib_done"] = set()
            st["lib_attempt"] = 0
            st["lib_injected"] = 0
            st["lib_mismatch"] = 0
            st["lib_error"] = 0
    while True:
        pending = []
        for st in states:
            if st["done"]:
                continue
            # 新回合（上一轮 learner 的 EndTurn 可能已推进）：任何座位行动前注入
            # （镜像快照 → 人类战团）。
            _maybe_inject(st)
            g = st["game"]
            guard = 0
            while (not g.is_over()) and (not g.needs_action(seat)) and guard < 10 ** 6:
                # 回合可能在 bot 推进中切换（最后一个座位结束后立刻战斗 + 进入下一回合）。
                _maybe_inject(st)
                q = next((p for p in range(N_PLAYERS) if g.needs_action(p)), None)
                if q is None:
                    break
                # 镜像库注入：在该 bot 座位**本回合第一次行动之前**注入（严格 turn 起点）
                if library_pool is not None and float(library_p) > 0.0 and int(q) != seat:
                    key = (int(q), int(g.turn))
                    if key not in st["lib_done"]:
                        st["lib_done"].add(key)
                        st["lib_attempt"] += 1
                        try:
                            placements = list(g.placements())
                            alive_q = int(placements[int(q)]) == 0
                            if alive_q and library_rng.random() < float(library_p):
                                entry = library_pool.sample(int(g.turn), rng=library_rng)
                                if entry is not None:
                                    before = g.player_json(int(q))
                                    g.set_player_from_json(int(q), json.dumps(entry.player),
                                                           True, True)
                                    after = json.loads(g.player_json(int(q)))
                                    want = dict(entry.player)
                                    # 只校验「我们想替换的内容」，大厅簿记字段按当前局保留
                                    ok = all(after.get(k) == want.get(k) for k in
                                             ("board", "hand", "tier", "health", "gold",
                                              "trinkets", "quests", "hero"))
                                    if ok:
                                        st["lib_injected"] += 1
                                    else:
                                        st["lib_mismatch"] += 1
                                        g.set_player_from_json(int(q), before, True, True)
                        except BaseException as exc:  # noqa: BLE001
                            st["lib_error"] += 1
                            st.setdefault("lib_error_last", repr(exc))
                replayed = False
                # 脚本席（frozen_set）保持纯脚本阵容：不允许轨迹回放抢占其动作。
                if (st.get("traj") is not None and int(q) != seat
                        and int(q) not in st.get("frozen_set", ())):
                    a_rec = st["traj"].next_action(int(q), int(g.turn))
                    if a_rec is not None:
                        st["traj_attempt"] = st.get("traj_attempt", 0) + 1
                        mq = mask_from_bytes(g.legal_mask(int(q)))
                        if 0 <= a_rec < N_ACTIONS and bool(mq[a_rec]):
                            g.step(int(q), int(a_rec))
                            replayed = True
                            st["traj_replayed"] = st.get("traj_replayed", 0) + 1
                        else:
                            st["traj_illegal"] = st.get("traj_illegal", 0) + 1
                if (not replayed and st.get("traj") is not None and int(q) != seat
                        and int(q) not in st.get("frozen_set", ())):
                    st["traj_fallback"] = st.get("traj_fallback", 0) + 1
                if replayed:
                    pass
                elif opponent_policy is not None and int(q) in st.get("frozen_set", ()):
                    # 冻结对手模型：由它替这个座位决策（分裂模型/自对弈）
                    try:
                        dec = opponent_policy.decide(g, int(q))
                        game_action = int(dec.action)
                        mq = mask_from_bytes(g.legal_mask(int(q)))
                        if not (0 <= game_action < N_ACTIONS and bool(mq[game_action])):
                            game_action = int(np.flatnonzero(mq)[0]) if mq.any() else 0
                        g.step(int(q), game_action)
                        st["frozen_decisions"] = int(
                            st.get("frozen_decisions", 0)) + 1
                    except BaseException:  # noqa: BLE001 - 失败退回 bot，保证对局继续
                        g.bot_play(int(q))
                elif str(gamemode) == "weak":
                    g.step(int(q), _weak_bot_action(g, int(q), st["rng"]))
                else:
                    g.bot_play(int(q))
                st["steps"] += 1
                guard += 1
            if g.is_over() or st["steps"] >= max_steps:
                st["done"] = True
                st["truncated"] = int(not g.is_over())
                continue
            # 缺口：最后一个 bot 动作可能已推进到新回合，while 条件随即让 learner 变为可行动而退出，
            # 于是 learner 会在"注入之前"做出新回合的第一个决策。这里在交给 learner 前无条件再注入一次
            # （_maybe_inject 按 turn 幂等），并重新判断座位状态。
            _maybe_inject(st)
            if g.is_over() or st["steps"] >= max_steps:
                st["done"] = True
                st["truncated"] = int(not g.is_over())
                continue
            if not g.needs_action(seat):
                st["done"] = True
                st["truncated"] = int(not g.is_over())
                continue
            pending.append(st)
        if not pending:
            break
        # ── 经济课程 / 在线缩放教师 / 过程价值（默认关闭 -> 全空操作）─────────
        _process_targets: List[Any] = []
        for st in pending:
            g = st["game"]
            if _curr_mult != 1.0 and int(g.turn) != int(st.get("curr_turn", -1)):
                st["curr_turn"] = int(g.turn)
                _gstat = apply_turn_gold(g, seat, carry=int(st.get("curr_carry", 0)),
                                         mult=_curr_mult)
                st["curr_turns"] = int(st.get("curr_turns", 0)) + int(
                    _gstat.get("applied", 0))
                st["curr_extra"] = int(st.get("curr_extra", 0)) + int(
                    _gstat.get("extra", 0))
            pt = None
            if _process_on:
                if int(g.turn) != int(st.get("process_turn", -1)):
                    # 过程目标只在**每回合第一个 learner 决策**上标注（回合起点口径）：
                    # 目标里的施法数/酒馆永久 buff 在回合内会继续变，逐决策解析
                    # player_json 成本不可接受（65k 决策/iter）。
                    st["process_turn"] = int(g.turn)
                    _pj = json.loads(g.player_json(seat))
                    if isinstance(_pj.get("stats"), dict):
                        st["consume_turn"] = int(g.turn)
                        st["consume_seen"] = consume_count(
                            g.log(), int(st.get("consume_seen", 0)))
                        st["process_turn_target"] = process_target(
                            _pj, consume=int(st["consume_seen"]))
                    else:
                        st["process_turn_target"] = None
                    st["_process_first"] = True
                else:
                    st["_process_first"] = False
                if bool(st.get("_process_first", False)) \
                        and st.get("process_turn_target") is not None:
                    pt = st["process_turn_target"]
                    st["process_labels"] = int(st.get("process_labels", 0)) + 1
            _process_targets.append(pt)
        _rec_base = len(policy.records)
        for k, st in enumerate(pending):
            st["rec_start"] = _rec_base + k
        # 势函数塑形：本决策的 Φ(s) 同时是上一决策的 Φ(s')（learner MDP 一步 =
        # 本决策动作 + 对手回应到下一次 learner 决策）。每决策只读一次状态。
        phi_now = ([shaper.potential(st["game"], seat) for st in pending]
                   if shaper.enabled else [])
        # 等级进度奖励：本回合第一条 learner decision 前检查一次 tier（同 turn 幂等）
        if tier_on:
            # spread 模式：回合切换时把上一回合的 miss 惩罚均分到它的每条 decision
            for st in pending:
                _t_now = int(st["game"].turn)
                _t_prev = st.get("tt_turn")
                if _t_prev is not None and _t_now != _t_prev:
                    st["tier_target"].close_turn(_t_prev, int(st["gid"]))
                st["tt_turn"] = _t_now
        tier_deltas = ([st["tier_target"].observe(st["game"], seat) for st in pending]
                       if tier_on else [])
        try:
            decisions = policy.decide_batch(
                [(st["game"], seat, st["gid"]) for st in pending])
        except ValueError as _exc:
            # 引擎空 mask 是潜在 bug（B02/B05/B06 多次撞到）：把 pending 各局的
            # state_json 落盘，事后可用 Game.from_json 精确复现（见 docs/EMPTY_MASK.md）。
            if "无合法动作" in str(_exc) or "mask" in str(_exc).lower():
                try:
                    import os as _os
                    _d = "/tmp/emptymask_dumps"
                    _os.makedirs(_d, exist_ok=True)
                    _ts = int(time.time())
                    for _k, _st in enumerate(pending):
                        _g = _st["game"]
                        _p = _os.path.join(_d, f"state_{_ts}_{_k}.json")
                        with open(_p, "w", encoding="utf-8") as _f:
                            _f.write(_g.state_json())
                    print(f"[empty_mask] dumped {len(pending)} states -> {_d} "
                          f"(ts={_ts}, err={_exc})", flush=True)
                except BaseException as _e2:  # noqa: BLE001
                    print(f"[empty_mask] dump failed: {_e2!r}", flush=True)
            raise
        for k, (st, dec) in enumerate(zip(pending, decisions)):
            g = st["game"]
            if _teacher_on:
                # 决策已生成（状态未变）：用 record 里已有的观测特征判定窗口，
                # 避免额外 observe；只有进入窗口才解析 view 交给教师。
                _rec = policy.records[int(st["rec_start"])]
                if getattr(policy, "norm_mean", None) is None:
                    _f = np.asarray(_rec["features"], dtype=np.float32).reshape(-1)
                    _gi = _OBS.SLICE_GLOBAL.start + _OBS.GLOBAL_FIELD_INDEX["gold"]
                    _ti = _OBS.SLICE_GLOBAL.start + _OBS.GLOBAL_FIELD_INDEX["tier"]
                    _gold = int(round(float(_f[_gi]) * 10.0))
                    _tier = int(round(float(_f[_ti]) * 6.0))
                else:  # CE checkpoint 的归一化特征不能用：退回 player_json
                    _pj = json.loads(g.player_json(seat))
                    _gold = int(_pj.get("gold") or 0)
                    _tier = int(_pj.get("tier") or 0)
                ta = -1
                if int(g.turn) >= 6 and in_scaling_window(_gold, _tier):
                    # 教师只读 me/mask/phase。非 pending 决策用 player_json 构造
                    # 最小 view（避免 Game.view() 的全量 opponents，人类战团注入后
                    # 可达 MB 级）；pending（target/discover/...）直接用完整 view，
                    # 因为 player_json 的 pending 是原始 list，未归一化。
                    _pjv = json.loads(g.player_json(seat))
                    if _pjv.get("pending"):
                        ta = int(_teacher.act_view(json.loads(g.view(seat))))
                    else:
                        _mask = np.frombuffer(g.legal_mask(seat),
                                              dtype=np.uint8).astype(bool)
                        ta = int(_teacher.act_view(
                            {"me": _pjv, "phase": "recruit", "mask": _mask.tolist()}))
                    st["teacher_labels"] = int(st.get("teacher_labels", 0)) + 1
                _rec["teacher_action"] = int(ta)
            if _process_on:
                policy.records[int(st["rec_start"])]["process_target"] = \
                    _process_targets[k]
            if shaper.enabled:
                prev = st.get("shape_rec")
                if prev is not None:
                    shaper.attach(policy.records, prev, st["gid"],
                                  float(st.get("shape_phi", 0.0)), phi_now[k])
                st["shape_phi"] = phi_now[k]
                st["shape_rec"] = int(st["rec_start"])
            if tier_on:
                if tier_deltas[k]:
                    st["tier_target"].queue(int(st["rec_start"]), int(st["gid"]),
                                            tier_deltas[k])
                # spread 模式：登记本条 decision，供回合结束时均分惩罚
                st["tier_target"].note_decision(int(st["rec_start"]), st.get("tt_turn"))
            if _comp_progress_on:
                try:
                    _t = int(g.turn)
                    if _t != int(st.get("comp_progress_turn", -1)):
                        _pj = json.loads(g.player_json(seat))
                        _bd = [int(m.get("card") or 0) + 1
                               for m in (_pj.get("board") or [])
                               if int(m.get("card") or 0) > 0]
                        _sc = _comp_progress_score(cfg, _bd)
                        if st.get("comp_progress_last") is not None:
                            _d = float(_comp_progress_coef) * (
                                float(_sc) - float(st["comp_progress_last"]))
                            policy.records[int(st["rec_start"])]["reward"] = (
                                float(policy.records[int(st["rec_start"])].get(
                                    "reward", 0.0)) + _d)
                            st["comp_progress_sum"] = (
                                float(st.get("comp_progress_sum", 0.0)) + _d)
                            st["comp_progress_n"] = int(
                                st.get("comp_progress_n", 0)) + 1
                        st["comp_progress_last"] = float(_sc)
                        st["comp_progress_turn"] = int(_t)
                except BaseException as _exc:  # noqa: BLE001
                    raise RuntimeError(f"comp_progress 失败: {_exc!r}") from _exc
            _turn_pre = int(g.turn)
            mask = mask_from_bytes(g.legal_mask(seat))
            a = int(dec.action)
            if not (0 <= a < N_ACTIONS and bool(mask[a])):
                st["illegal"] += 1
                a = int(np.flatnonzero(mask)[0]) if mask.any() else 0
            g.step(seat, a)
            try:
                _note = getattr(policy, "note_execution", None)
                if _note is not None:
                    # B4：必须传本行 gid；decide_batch 后 policy.game_id 是批次最后一行
                    _note(a, seat=int(seat), turn=_turn_pre, accepted=True,
                          game=g, game_id=int(st["gid"]))
            except BaseException:  # noqa: BLE001 - 诊断不影响采集
                pass
            # B15 V2：记录首次 turn>=8 的盘面强度（G 因子；每局一次）
            if (st.get("s_at_t8") is None
                    and float(getattr(cfg, "target_reward_coef", 0.0) or 0.0) > 0.0):
                try:
                    if int(_turn_pre) >= 8:
                        _pj8 = json.loads(g.player_json(seat))
                        st["s_at_t8"] = float(sum(
                            int(m.get("atk") or 0) + int(m.get("hp") or 0)
                            for m in (_pj8.get("board") or [])))
                except BaseException:  # noqa: BLE001
                    pass
            # B14：记录首次 turn>=15 的盘面强度（final_growth 用；每局一次）
            if st.get("s_at_t15") is None:
                try:
                    _pj15 = json.loads(g.player_json(seat))
                    if int(_pj15.get("turn") or 0) >= 15:
                        st["s_at_t15"] = float(np.log1p(sum(
                            int(m.get("atk") or 0) + int(m.get("hp") or 0)
                            for m in (_pj15.get("board") or []))))
                except BaseException:  # noqa: BLE001
                    pass
            st["steps"] += 1
            st["decisions"] += 1
            if _curr_mult != 1.0:
                st["curr_carry"] = int(json.loads(g.player_json(seat)).get(
                    "gold") or 0)
        rounds += 1
        if rounds > 10 * max_steps:
            break

    # 局末/截断：最后一决策的 Φ(s') 按 Φ(terminal)=0（有限时域；保证 F 望远镜求和）。
    if shaper.enabled:
        for st in states:
            prev = st.get("shape_rec")
            if prev is not None:
                shaper.attach(policy.records, prev, st["gid"],
                              float(st.get("shape_phi", 0.0)), 0.0)
    # tier-target 增量统一在势函数回填之后叠加（避免覆盖写互相踩）。
    if tier_on:
        for st in states:
            # 局末：最后一个回合也要 close（否则它的 miss 惩罚会丢）
            _t = st.get("tt_turn")
            if _t is not None:
                st["tier_target"].close_turn(_t, int(st["gid"]))
            st["tier_target"].flush(policy.records)

    records: List[Dict[str, Any]] = []
    metas = []
    illegal = truncated = decisions_total = 0
    by_game: Dict[int, List[Dict[str, Any]]] = {}
    for r in policy.records:
        by_game.setdefault(int(r["game_id"]), []).append(r)
    for st in states:
        g = st["game"]
        recs = by_game.get(int(st["gid"]), [])
        n_rec = len(recs)
        rank = int(list(g.placements())[seat]) if g.is_over() else 0
        # B10：终局盘面强度 log1p(Σatk+hp)，与 rank 同点挂到本局所有记录上
        _fs = None
        _ft = None
        _fa = None
        _fg = None
        _pj = None
        try:
            _pj = json.loads(g.player_json(seat))
            _fs = float(np.log1p(sum(int(m.get("atk") or 0) + int(m.get("hp") or 0)
                                     for m in (_pj.get("board") or []))))
            _ft = float((_pj.get("tier") or 0)) / 6.0
        except BaseException:  # noqa: BLE001 - 目标不可得就不挂（消费端有默认 0）
            _fs = None
            _ft = None
        # B14：ceiling 头第 3/4 维目标（是否持有放大器 / 成长斜率）
        try:
            _am = 0
            for _m in ((_pj or {}).get("board") or []):
                try:
                    if E.card_info(int(_m.get("card") or 0) + 1)[2] in (
                            "布莱恩·铜须", "达卡莱附魔师", "提图斯·瑞文戴尔"):
                        _am = 1
                except BaseException:  # noqa: BLE001
                    pass
            _fa = float(_am)
            if _fs is not None and st.get("s_at_t15") is not None:
                _fg = float(_fs) - float(st["s_at_t15"])
        except BaseException:  # noqa: BLE001
            _fa = None
            _fg = None
        if recs and rank:
            _attach_rank(recs, rank)
        if recs and _fs is not None:
            for _r in recs:
                _r["final_strength"] = float(_fs)
                if _ft is not None:
                    _r["final_tier"] = float(_ft)
                if _fa is not None:
                    _r["final_has_amp"] = float(_fa)
                if _fg is not None:
                    _r["final_growth"] = float(_fg)
        # 长强局加权：每局记录长度与对手最强盘面（仅 mode != none）
        if recs and str(getattr(cfg, "game_weight_mode", "none") or "none") != "none":
            _gt = max((int(r.get("turn", 0) or 0) for r in recs), default=0)
            _gs = _max_opp_strength(g, seat, N_PLAYERS)
            for _r in recs:
                _r["game_turns"] = int(_gt)
                _r["game_bot_strength"] = float(_gs)
        _attach_comp_final_bonus(policy, cfg, _pj or {}, recs)
        _attach_target_match_reward(
            policy, cfg, _pj or {}, recs,
            turn_terminal=int(g.turn), s8=st.get("s_at_t8"),
            s15=(float(np.expm1(_fs)) if _fs is not None else None),
            truncated=bool(not g.is_over()))
        _attach_comp_match_reward(
            policy, cfg, _pj or {}, recs,
            turn_terminal=int(g.turn), truncated=bool(not g.is_over()))
        try:
            _fin = getattr(policy, "finalize_capture", None)
            if _fin is not None:
                _fin(g, int(seat), rank=int(rank or 0),
                     terminated=bool(g.is_over()),
                     truncated=bool(not g.is_over()),
                     game_id=int(st["gid"]))
        except BaseException:  # noqa: BLE001
            pass
        records.extend(recs)
        illegal += int(st["illegal"])
        truncated += int(st["truncated"])
        decisions_total += int(st["decisions"])
        metas.append({"game_id": st["gid"], "seed": int(cfg.seed) + st["gi"],
                      "steps": int(st["steps"]), "decisions": int(st["decisions"]),
                      "truncated": int(st["truncated"]), "records": int(n_rec),
                      "rank": rank, "illegal_actions": int(st["illegal"])})
        if tier_on:
            metas[-1].update(st["tier_target"].stats())
    meta = {"mode": "lockstep", "games": n, "pool_games": n,
            "rounds": int(rounds), "decisions": int(decisions_total),
            "curriculum_stage": str(getattr(cfg, "curriculum_stage", "none")),
            "curriculum_gold_mult": float(getattr(cfg, "curriculum_gold_mult", 1.0)),
            "curriculum_gold_turns": int(sum(
                int(st.get("curr_turns", 0) or 0) for st in states)),
            "curriculum_gold_extra": int(sum(
                int(st.get("curr_extra", 0) or 0) for st in states)),
            "teacher_bc": bool(getattr(cfg, "teacher_bc", False)),
            "teacher_labels": int(sum(
                int(st.get("teacher_labels", 0) or 0) for st in states)),
            "process_value": bool(getattr(cfg, "process_value", False)),
            "process_labels": int(sum(
                int(st.get("process_labels", 0) or 0) for st in states)),
            "comp_progress_on": bool(_comp_progress_on),
            "comp_progress_coef": float(_comp_progress_coef),
            "comp_progress_sum": float(sum(
                float(st.get("comp_progress_sum", 0.0) or 0.0) for st in states)),
            "comp_progress_steps": int(sum(
                int(st.get("comp_progress_n", 0) or 0) for st in states)),
            "library_attempt": int(sum(st.get("lib_attempt", 0) for st in states)),
            "library_injected": int(sum(st.get("lib_injected", 0) for st in states)),
            "library_mismatch": int(sum(st.get("lib_mismatch", 0) for st in states)),
            "library_error": int(sum(st.get("lib_error", 0) for st in states)),
            "library_p": float(library_p),
            "trajectory_p": float(trajectory_p),
            "trajectory_games": int(lib_traj_used),
            "trajectory_skipped": int(sum(st.get("traj_skipped", 0) for st in states)),
            "trajectory_replay_attempt": int(sum(st.get("traj_attempt", 0) for st in states)),
            "trajectory_replayed": int(sum(st.get("traj_replayed", 0) for st in states)),
            "trajectory_replay_illegal": int(sum(st.get("traj_illegal", 0) for st in states)),
            "trajectory_fallback": int(sum(st.get("traj_fallback", 0) for st in states)),
            "frozen_opponent": bool(opponent_policy is not None),
            "frozen_seats": int(len(frozen_set)),
            "frozen_decisions": int(sum(st.get("frozen_decisions", 0)
                                        for st in states)),
            "mirror_on": bool(mirror_on), "mirror_p": float(mirror_p),
            "mirror_seats": int(len(mirror_targets)),
            "mirror_targets": list(mirror_targets),
            "mirror_seat_random": bool(mirror_seat_random),
            "mirror_sample": (str(getattr(mirror_pool, "sample_mode", ""))
                              if mirror_pool is not None else ""),
            "mirror_p_ramp": str(mirror_p_ramp),
            "mirror_frames": int(getattr(mirror_pool, "frames", 0)) if mirror_on else 0,
            # 人类战团（board-only）注入：开关 / 参数 / 数据源
            "human_board_on": bool(human_on), "human_board_p": float(human_p),
            "human_board_seats": int(human_targets),
            "human_board_sample": (str(getattr(human_board_pool, "sample_mode", ""))
                                   if human_board_pool is not None else ""),
            "human_board_set_tier": bool(human_set_tier),
            "human_board_boards": (int(getattr(human_board_pool, "kept", 0))
                                   if human_on else 0),
            "human_board_source": HUMAN_BOARD_SOURCE,
            "human_board_fidelity": str(human_fidelity),
            "human_board_fast_inject": bool(human_fast_inject),
            "human_board_payload_rows": int(
                getattr(human_board_pool, "payload_kept", 0) or 0) if human_on else 0,
            "records": int(len(records)), "illegal_actions": int(illegal),
            "truncated_games": int(truncated),
            "games_meta": metas, "forced_end_turns": int(policy.forced_actions)}
    # 回合末快照镜像是「每座位每回合」事件：逐局计数后汇总写入 meta。
    mstats = MirrorStats()
    for st in states:
        mstats.add(st.get("mirror_stats") or MirrorStats())
    meta.update(mstats.to_meta())
    # 人类战团注入同样按「每座位每回合」计数（source=human_board_approx）。
    hstats = HumanBoardStats()
    for st in states:
        hstats.add(st.get("human_stats") or HumanBoardStats())
    hmeta = hstats.to_meta()
    meta.update(hmeta)
    # 势函数塑形统计（默认关闭 -> 空 dict，不新增键）。
    meta.update(shaper.stats(elapsed_s=time.time() - t_start))
    # 等级进度奖励统计（默认关闭 -> 空 dict，不新增键）。
    meta.update(aggregate_tier_target(metas))
    # 换位去抖守卫统计（默认关闭 -> 空 dict，不新增键；policy 服务全部 N 局）。
    meta.update(policy.move_guard_meta())
    # 流派软偏置统计（默认关闭 -> 空 dict，不新增键）。
    meta.update(policy.archetype_bias_meta())
    # 31 套攻略规格偏置统计（默认关闭 -> 空 dict，不新增键）。
    meta.update(policy.comp_plan_meta())
    # B15 升本 soft bias 统计（默认关闭 -> 空 dict，不新增键）。
    meta.update(policy.upgrade_bias_meta())
    _cm = policy.capture_meta()
    if _cm:
        _cagg = {**_cm, "requested_games": int(n)}
        _cagg["complete"] = bool(
            int(_cagg.get("n_episodes", 0)) == int(n)
            and int(_cagg.get("n_finalize_missing", 0)) == 0)
        meta["capture"] = _cagg
        if (str(getattr(cfg, "capture_replay_dir", "") or "").strip()
                and not _cagg["complete"]):
            raise RuntimeError(
                "replay capture 不完整（fail-closed）：requested="
                f"{int(n)} episodes={int(_cagg.get('n_episodes', 0))} "
                f"finalize_missing={int(_cagg.get('n_finalize_missing', 0))}")
    # 搜索行为混合统计（默认关闭 -> 空 dict，不新增键；见 docs/BEHAVIOR_MIX_PPO.md）。
    _bm = policy.behavior_mix_meta()
    if _bm:
        meta["behavior_mix"] = _bm
    # 长强局加权：一次性打印每 shard 的采集侧统计（确认 game_turns/game_bot_strength 已挂上）
    global _GW_DBG_PRINTED
    if (str(getattr(cfg, "game_weight_mode", "none") or "none") != "none"
            and records and not _GW_DBG_PRINTED):
        _GW_DBG_PRINTED = True
        _gs = sorted(float(r.get("game_bot_strength") or 0.0) for r in records)
        _gt = sorted(float(r.get("game_turns") or 0) for r in records)
        _nz = sum(1 for x in _gs if x > 0.0)
        print(f"[game_weight] lockstep shard ok: records={len(records)} "
              f"games={meta.get('games')} bot_str_p50={_gs[len(_gs) // 2]:.0f} "
              f"nonzero={_nz}/{len(_gs)} turns_p50={_gt[len(_gt) // 2]:.0f}", flush=True)
    return records, meta
