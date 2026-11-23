"""B15 V2：final-lineup match reward（``M/S/G/F/r_match`` 纯函数）。

设计依据：docs/_history/B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM_V2.md §6。要点：

- 只在**终局帧**、只对**active comp** 给分（禁止 best-of-25 跨套漂移）；
- ``M`` 只看**已上场** board（hand 不计，防囤卡）；没碰到任何目标核心 -> ``engage=0``；
- ``S`` 存活乘子：``truncated`` 直接 0；中途死亡 ``(t/15)^1.5``（防早死刷阵容）；
- ``G`` 晚成长乘子（缺帧 = 1，并记 growth_missing）；``F`` 强度下限（低于 q10 只给 0.5，
  防「只堆 5 张 1 星核心」）；
- ``r_match = clip(λ·M·S·G·F, 0, 0.6)``，``λ<=0.8``、``cap=0.6``；NaN 即抛，不静默变 0；
- 无 torch / 无 I/O：可离线用引擎终局盘面 + 冻结基线复算。

本模块不启动训练；``apply_target_reward`` 由 PPO 采集侧在最后一帧调用（默认关闭）。
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from hsbg.az.train.observed_offers import comp_requirements

__all__ = [
    "DEFAULT_CAP",
    "DEFAULT_LAMBDA",
    "MAX_CAP",
    "MAX_LAMBDA",
    "MatchReward",
    "TARGET_REWARD_SCHEMA",
    "TargetRewardConfig",
    "apply_target_reward",
    "growth_factor",
    "lineup_match",
    "match_reward",
    "offline_recompute",
    "strength_floor",
    "survival_factor",
    "validate_config",
]

TARGET_REWARD_SCHEMA = "hsbg.target_reward.v1"
DEFAULT_LAMBDA = 0.40
DEFAULT_CAP = 0.60
MAX_LAMBDA = 0.80
MAX_CAP = 0.60


def _finite(x: Any) -> bool:
    try:
        return bool(math.isfinite(float(x)))
    except (TypeError, ValueError):
        return False


def _clip(x: float, lo: float, hi: float) -> float:
    return max(float(lo), min(float(hi), float(x)))


def _strength(value: Any) -> Optional[float]:
    """强度 = Σ(atk+hp)；``None`` = 缺帧，非有限/负值 = 输入错误（直接抛）。"""
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"strength 非数值: {value!r}") from exc
    if not math.isfinite(f) or f < 0.0:
        raise ValueError(f"strength 非有限/负: {value!r}")
    return float(f)


@dataclass
class TargetRewardConfig:
    """``r_match`` 配置；``coef=0``（默认）时链路完全不构造、逐位等价旧路径。"""

    coef: float = 0.0
    cap: float = DEFAULT_CAP
    comp: str = ""
    #: 复算用：冻结 clean 基线 t15 强度的 q10（None = 不启用 F，记 baseline_missing）
    baseline_q10: Optional[float] = None
    baseline_sha: str = ""
    survival_turn: int = 15

    @property
    def enabled(self) -> bool:
        return float(self.coef) > 0.0

    def validate(self) -> "TargetRewardConfig":
        validate_config(self.coef, self.cap)
        if self.coef > 0.0 and not str(self.comp or "").strip():
            raise ValueError("target_reward_coef>0 时必须给 target_reward_comp（active comp）")
        if self.baseline_q10 is not None and not _finite(self.baseline_q10):
            raise ValueError(f"baseline_q10 必须有限，得到 {self.baseline_q10!r}")
        return self

    def to_dict(self) -> Dict[str, Any]:
        return {"coef": float(self.coef), "cap": float(self.cap),
                "comp": str(self.comp), "baseline_q10": (
                    None if self.baseline_q10 is None else float(self.baseline_q10)),
                "baseline_sha": str(self.baseline_sha),
                "survival_turn": int(self.survival_turn)}


def validate_config(coef: Any, cap: Any) -> Tuple[float, float]:
    """λ<=0.8、cap<=0.6；NaN/负值一律拒绝（fail-fast，不给 ``max(0,·)`` 兜底）。"""
    if not _finite(coef):
        raise ValueError(f"target_reward_coef 必须有限，得到 {coef!r}")
    lam = float(coef)
    if lam < 0.0:
        raise ValueError(f"target_reward_coef 必须 >= 0，得到 {lam}")
    if lam > MAX_LAMBDA + 1e-12:
        raise ValueError(f"target_reward_coef({lam}) 超过上限 {MAX_LAMBDA}")
    if not _finite(cap):
        raise ValueError(f"target_reward_cap 必须有限，得到 {cap!r}")
    capf = float(cap)
    if capf <= 0.0:
        raise ValueError(f"target_reward_cap 必须 > 0，得到 {capf}")
    if capf > MAX_CAP + 1e-12:
        raise ValueError(f"target_reward_cap({capf}) 超过上限 {MAX_CAP}")
    return lam, capf


def _races_of(spec: Any, code: int) -> Sequence[str]:
    fn = getattr(spec, "races_of", None)
    if callable(fn):
        try:
            return list(fn(int(code)))
        except Exception:  # noqa: BLE001 - 元数据缺失按无种族
            return []
    return []


def _mech_of(spec: Any, code: int) -> Sequence[str]:
    fn = getattr(spec, "mech_of", None)
    if callable(fn):
        try:
            return list(fn(int(code)))
        except Exception:  # noqa: BLE001
            return []
    return []


def _name_codes(spec: Any, name: str) -> Sequence[int]:
    nc = getattr(spec, "name_codes", None)
    if isinstance(nc, Mapping):
        return [int(x) for x in (nc.get(str(name)) or [])]
    return []


def _beneficiary_count(comp: Mapping[str, Any], board: Sequence[int],
                       spec: Any) -> Tuple[int, int, str, str]:
    ben = dict(comp.get("beneficiary") or {})
    kind = str(ben.get("kind", "") or "")
    val = str(ben.get("value", "") or "")
    need = int(ben.get("min_count", 0) or 0)
    if kind == "race":
        n = sum(1 for c in board if val in _races_of(spec, c))
    elif kind == "mechanic":
        n = sum(1 for c in board if val in _mech_of(spec, c))
    elif kind == "card":
        codes = set(int(x) for x in _name_codes(spec, val))
        n = sum(1 for c in board if int(c) in codes)
    else:
        n = 0
    return int(n), int(need), kind, val


@dataclass
class MatchReward:
    """终局匹配度分量（全部可离线复算；见 :func:`offline_recompute`）。"""

    M: float = 0.0
    c_core: float = 0.0
    c_ben: float = 0.0
    c_amp: float = 0.0
    c_loop: float = 0.0
    engage: float = 0.0
    h: int = 0
    a: int = 0
    l: int = 0
    b: int = 0
    c_core_denom: int = 0
    c_amp_denom: int = 2
    c_loop_denom: int = 0
    weights: Dict[str, float] = field(default_factory=dict)
    pool: int = 0

    def as_dict(self) -> Dict[str, Any]:
        return {
            "M": float(self.M), "c_core": float(self.c_core),
            "c_ben": float(self.c_ben), "c_amp": float(self.c_amp),
            "c_loop": float(self.c_loop), "engage": float(self.engage),
            "h": int(self.h), "a": int(self.a), "l": int(self.l),
            "b": int(self.b), "c_core_denom": int(self.c_core_denom),
            "c_amp_denom": int(self.c_amp_denom),
            "c_loop_denom": int(self.c_loop_denom),
            "weights": {str(k): float(v) for k, v in self.weights.items()},
            "pool": int(self.pool),
        }


def lineup_match(board_codes: Sequence[int], comp: Mapping[str, Any],
                 *, spec: Any = None) -> MatchReward:
    """``M``：active comp 的终局阵容匹配度（design §6.1）。

    ``board_codes`` 只允许**已上场**随从（comp spec 编码 cid+1）；hand 参数刻意不存在。
    """
    req = comp_requirements(comp)
    keep_core = set(int(x) for x in req["keep_core"])
    amps = set(int(x) for x in req["amps"])
    loop_buy = set(int(x) for x in req["loop_buy"])
    board = [int(c) for c in (board_codes or []) if int(c) > 0]
    # design §6.1：B 是**终局盘面 code 集合**，h/a/l 按去重后的集合计数。
    # 同一张核心卡买 5 份只能算 1 张（防止“堆同卡”刷 c_core）。
    board_set = set(board)
    pool = len(board_set)
    h = len(board_set & keep_core)
    a = len(board_set & amps)
    # design §6.1：l = |B ∩ Rl|（Rl = loops[].buy，可含 keep/amp 卡，按公式计）
    l = len(board_set & loop_buy)
    b, m_need, _kind, _val = _beneficiary_count(comp, board, spec)
    core_denom = min(len(keep_core), 5) if keep_core else 0
    core_denom = max(1, core_denom)
    amp_denom = 2
    loop_denom = min(len(loop_buy), 2)
    engage = 1.0 if h >= 1 else 0.0
    c_core = min(float(h) / float(core_denom), 1.0)
    c_ben = min(float(b) / float(max(1, m_need)), 1.0) if m_need > 0 else 0.0
    c_amp = min(float(a) / float(amp_denom), 1.0)
    c_loop = min(float(l) / float(max(1, loop_denom)), 1.0) if loop_denom > 0 else 0.0
    if loop_denom > 0:
        w = {"core": 0.50, "ben": 0.20, "amp": 0.15, "loop": 0.15}
    else:
        # Rl 为空：0.60/0.25/0.15 重归一（构建期写死；单测断言和=1）
        w = {"core": 0.60, "ben": 0.25, "amp": 0.15, "loop": 0.0}
    M = engage * (w["core"] * c_core + w["ben"] * c_ben
                  + w["amp"] * c_amp + w["loop"] * c_loop)
    if not _finite(M) or M < 0.0:
        raise ValueError(f"非有限/负 M: {M!r}（board={board[:10]} comp={comp.get('name')}）")
    return MatchReward(M=float(M), c_core=float(c_core), c_ben=float(c_ben),
                       c_amp=float(c_amp), c_loop=float(c_loop),
                       engage=float(engage), h=int(h), a=int(a), l=int(l),
                       b=int(b), c_core_denom=int(core_denom),
                       c_amp_denom=int(amp_denom),
                       c_loop_denom=int(loop_denom), weights=w, pool=int(pool))


def survival_factor(*, health: Any, turn_terminal: Any, truncated: bool,
                    survival_turn: int = 15) -> float:
    """``S``：存活乘子；``truncated`` -> 0（截断不给分，防「不结束就白拿」）。"""
    if bool(truncated):
        return 0.0
    try:
        t = int(turn_terminal)
    except (TypeError, ValueError):
        raise ValueError(f"turn_terminal 非法: {turn_terminal!r}")
    if t < 0:
        raise ValueError(f"turn_terminal<0: {t}")
    try:
        hp = float(health) if health is not None else 0.0
    except (TypeError, ValueError):
        raise ValueError(f"health 非法: {health!r}")
    if not math.isfinite(hp):
        raise ValueError(f"health 非有限: {health!r}")
    target = int(survival_turn)
    if hp > 0.0 and t >= target:
        return 1.0
    frac = _clip(float(t) / float(max(1, target)), 0.0, 1.0)
    return float(frac ** 1.5)


def growth_factor(s8: Any, s15: Any, *,
                  missing_default: float = 1.0) -> Tuple[float, bool]:
    """``G``：晚成长；两帧都存在才启用，缺帧 -> 1.0 且 ``growth_missing=True``。"""
    v8 = _strength(s8)
    v15 = _strength(s15)
    if v8 is None or v15 is None:
        return float(missing_default), True
    delta = (math.log1p(float(max(0.0, v15)))
             - math.log1p(float(max(0.0, v8)))) / 3.0
    return float(1.0 + 0.5 * _clip(delta, 0.0, 1.0)), False


def strength_floor(s15: Any, baseline_q10: Any, *,
                   missing_default: float = 1.0) -> Tuple[float, bool]:
    """``F``：t15 强度低于 clean 基线 q10 -> 0.5；缺基线 -> 1.0 并告警。"""
    v15 = _strength(s15)
    if baseline_q10 is None or v15 is None:
        return float(missing_default), True
    try:
        q10 = float(baseline_q10)
    except (TypeError, ValueError):
        return float(missing_default), True
    if not math.isfinite(q10) or q10 < 0.0:
        raise ValueError(f"baseline_q10 非法: {baseline_q10!r}")
    ok = (math.log1p(v15) >= math.log1p(q10))
    return (1.0 if ok else 0.5), False


def match_reward(
        *, board_codes: Sequence[int], comp: Mapping[str, Any], spec: Any = None,
        health: Any, turn_terminal: Any, truncated: bool,
        s8: Any = None, s15: Any = None, baseline_q10: Any = None,
        baseline_sha: str = "", coef: float = DEFAULT_LAMBDA,
        cap: float = DEFAULT_CAP, survival_turn: int = 15) -> Dict[str, Any]:
    """完整 ``r_match`` 与全部分量；任何非有限值直接抛错（fail-closed）。"""
    lam, capf = validate_config(coef, cap)
    m = lineup_match(board_codes, comp, spec=spec)
    S = survival_factor(health=health, turn_terminal=turn_terminal,
                        truncated=truncated, survival_turn=survival_turn)
    G, growth_missing = growth_factor(s8, s15)
    F, baseline_missing = strength_floor(s15, baseline_q10)
    raw = lam * m.M * S * G * F
    if not _finite(raw) or raw < 0.0:
        raise ValueError(f"r_match 非有限/负: {raw!r}")
    r = _clip(raw, 0.0, capf)
    return {
        "schema": TARGET_REWARD_SCHEMA,
        "comp": str(comp.get("name", "") or ""), "lambda": float(lam),
        "cap": float(capf), "M": float(m.M), "S": float(S), "G": float(G),
        "F": float(F), "r_match": float(r), "engage": float(m.engage),
        "c_core": float(m.c_core), "c_ben": float(m.c_ben),
        "c_amp": float(m.c_amp), "c_loop": float(m.c_loop),
        "h": int(m.h), "a": int(m.a), "l": int(m.l), "b": int(m.b),
        "c_core_denom": int(m.c_core_denom),
        "c_amp_denom": int(m.c_amp_denom),
        "c_loop_denom": int(m.c_loop_denom),
        "weights": dict(m.weights), "board_pool": int(m.pool),
        "s8_strength": (None if _strength(s8) is None else float(s8)),
        "s15_strength": (None if _strength(s15) is None else float(s15)),
        "baseline_q10": (None if baseline_q10 is None else float(baseline_q10)),
        "baseline_sha": str(baseline_sha or ""),
        "growth_missing": bool(growth_missing),
        "baseline_missing": bool(baseline_missing),
        "truncated": bool(truncated),
    }


def apply_target_reward(records: List[Dict[str, Any]], *,
                        board_codes: Sequence[int], comp: Mapping[str, Any],
                        spec: Any = None, health: Any, turn_terminal: Any,
                        truncated: bool, s8: Any = None, s15: Any = None,
                        baseline_q10: Any = None, baseline_sha: str = "",
                        coef: float = DEFAULT_LAMBDA,
                        cap: float = DEFAULT_CAP) -> Optional[Dict[str, Any]]:
    """把 ``r_match`` 注入**最后一帧**（GAE 反传），并落 ``reward_components``。

    ``coef<=0`` 或没有 records 时立即返回 ``None``（不构造任何对象/不耗 RNG）。
    """
    if float(coef) <= 0.0 or not records:
        return None
    comps = match_reward(
        board_codes=board_codes, comp=comp, spec=spec, health=health,
        turn_terminal=turn_terminal, truncated=truncated, s8=s8, s15=s15,
        baseline_q10=baseline_q10, baseline_sha=baseline_sha,
        coef=coef, cap=cap)
    last = records[-1]
    last["reward"] = float(last.get("reward", 0.0)) + float(comps["r_match"])
    last["reward_components"] = comps
    return comps


def _comp_by_id(comps: Mapping[str, Mapping[str, Any]], comp_id: str
                ) -> Mapping[str, Any]:
    c = comps.get(str(comp_id))
    if c is None:
        raise KeyError(f"comp {comp_id!r} 不在 spec（拒绝跨 comp 复算）")
    return c


def offline_recompute(components: Mapping[str, Any], *,
                      board_codes: Sequence[int],
                      comp: Mapping[str, Any], spec: Any = None,
                      health: Any, turn_terminal: Any, truncated: bool,
                      s8: Any = None, s15: Any = None,
                      baseline_q10: Any = None, tol: float = 1e-9) -> Dict[str, Any]:
    """用引擎终局盘面 + 基线重算 ``r_match``，与落盘分量逐项比对（可审计）。"""
    got = match_reward(
        board_codes=board_codes, comp=comp, spec=spec, health=health,
        turn_terminal=turn_terminal, truncated=truncated, s8=s8, s15=s15,
        baseline_q10=baseline_q10,
        coef=float(components.get("lambda", DEFAULT_LAMBDA)),
        cap=float(components.get("cap", DEFAULT_CAP)))
    keys = ("M", "S", "G", "F", "r_match", "c_core", "c_ben", "c_amp", "c_loop")
    diffs = {}
    ok = True
    for k in keys:
        want = components.get(k)
        if want is None:
            continue
        d = abs(float(want) - float(got[k]))
        diffs[k] = float(d)
        if d > float(tol):
            ok = False
    return {"ok": bool(ok), "diffs": diffs, "recomputed": got,
            "schema": "hsbg.target_reward.recompute.v1"}


def baseline_sha256(payload: Any) -> str:
    """冻结基线产物的稳定 sha（用于 ``reward_components.baseline_sha``）。"""
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()
