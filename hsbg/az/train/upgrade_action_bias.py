"""升本 soft bias（B15）：把「早升本」从**硬 mask 投影**改成**有限加性 logit 先验**。

设计见 ``docs/_history/B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM.md`` §3。核心契约：

- 输入：**原始观测** ``features``（未标准化也可）、``cards``、**引擎 mask**、
  可见历史 context；输出：与 mask 等长的**加性向量**与 ``reason``；
- **不修改** mask / 状态 / 金币，**不选择**动作，不消耗任何 RNG；
- 默认 ``w=0``：不构造组件、不产生 bias、不新增 meta 键 —— 旧路径逐位等价；
- 只对 ``A_UPGRADE`` 一个动作加偏置，``b_up = min(b_max, w * G * H * E * T * D)``；
- guard 失败只把**额外 bias 清零**，绝不禁止升级（禁止用 bias 模拟 hard force）；
- 所有因子来自**可见**信息；tempo 参考曲线缺失时 ``reason`` 为
  ``missing_tempo_curve``，保守返回零。

参数来源与优先级（CLI 显式值 > env > 默认；``0`` 是显式值，不是缺省）：

    --upgrade-bias-w / HSBRSIM_UPGRADE_BIAS_W
    --upgrade-bias-b-max / HSBRSIM_UPGRADE_BIAS_B_MAX
    ...

``resolve_upgrade_bias_config`` 只做纯配置合并；``UpgradeActionBias`` 是纯函数式
组件（内部只保留**按座**的可见历史计数，用于 max_success_per_turn 与失血判断）。
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field, fields
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from hsbg.env.action_space_std import (
    A_END,
    A_UPGRADE,
    N_ACTIONS,
    N_BOARD,
    N_HAND,
    N_SHOP,
)
from hsbg.az.train.common import OBS_FLOATS
from hsbg.env.obs_std import (
    GLOBAL_FIELD_INDEX,
    GLOBAL_FIELD_SCALE,
    ITEM_F,
    ITEM_PRESENT,
    MINION_ATK,
    MINION_F,
    MINION_HP,
    MINION_PRESENT,
    N_CHOICE,
    SLICE_BOARD,
    SLICE_CARD_CHOICES,
    SLICE_CHOICES,
    SLICE_SHOP,
)

__all__ = [
    "UPGRADE_BIAS_ENV_PREFIX",
    "UPGRADE_BIAS_REASONS",
    "UpgradeBiasConfig",
    "UpgradeBiasResult",
    "TempoCurve",
    "UpgradeActionBias",
    "aggregate_upgrade_bias",
    "clamp_total_bias",
    "fit_tempo_curve",
    "resolve_upgrade_bias_config",
    "upgrade_bias_value",
]

#: 统一 env 前缀（CLI 参数为 ``--upgrade-bias-*``）
UPGRADE_BIAS_ENV_PREFIX = "HSBRSIM_UPGRADE_BIAS_"

#: guard / 关闭原因（写入 metrics；新增原因必须同步这里，便于离线审计）
UPGRADE_BIAS_REASONS: Tuple[str, ...] = (
    "disabled",            # w<=0：恒等，逐位等价旧路径
    "bad_features",        # 观测长度/dtype 不合法
    "bad_mask",            # mask 不是 245 维
    "upgrade_illegal",     # 引擎 mask 不允许升级
    "bad_resources",       # gold/cost 非有限或为负
    "tier_cap",            # tier >= max_tier（只停 bias，不屏蔽自然升 6）
    "turn_window",         # 不在 [turn_min, late_turn]
    "low_health",          # health <= health_floor
    "reserve_gold",        # gold - cost < reserve_gold
    "thin_board",          # 回合内盘面实体数不足
    "pending_choice",      # 有未解决的发现/选择
    "missing_history",     # 首局历史缺失且 turn>=3（无法判断失血）
    "missing_tempo_curve", # 没有可用的 turn/tier q50 参考
    "missing_tempo_bin",   # 曲线存在但当前 turn/tier 无样本
    "damage_stop",         # 上次可见受伤 >= damage_stop
    "turn_quota",          # 本回合真实升级次数已达上限
    "zero_factor",         # 公式因子为 0（合法但当前不鼓励）
    "applied",             # 实际加上 b_up
)

#: 配置字段 → env 后缀
_ENV_SUFFIX: Dict[str, str] = {
    "w": "W",
    "b_max": "B_MAX",
    "bias_cap": "BIAS_CAP",
    "health_floor": "HEALTH_FLOOR",
    "health_full": "HEALTH_FULL",
    "reserve_gold": "RESERVE_GOLD",
    "turn_min": "TURN_MIN",
    "late_turn": "LATE_TURN",
    "max_tier": "MAX_TIER",
    "min_board_early": "MIN_BOARD_EARLY",
    "min_board_late": "MIN_BOARD_LATE",
    "damage_stop": "DAMAGE_STOP",
    "tempo_low": "TEMPO_LOW",
    "tempo_full": "TEMPO_FULL",
    "max_success_per_turn": "MAX_SUCCESS_PER_TURN",
}

#: 设计 §3 的默认值（不是实验结果）
DEFAULT_TARGET_TURNS: Dict[int, float] = {2: 2.0, 3: 5.0, 4: 7.0, 5: 9.0}


def _root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))))


def _abs(p: str) -> str:
    if not p:
        return ""
    return p if os.path.isabs(p) else os.path.join(_root(), p)


def _clip01(x: float) -> float:
    return 0.0 if not math.isfinite(float(x)) else max(0.0, min(1.0, float(x)))


def _finite_num(x: Any) -> bool:
    """NaN/Inf/非数值 -> False；用于先验证再 int(round(...))。"""
    try:
        return bool(math.isfinite(float(x)))
    except (TypeError, ValueError):
        return False


def _safe_int(x: Any, default: int = 0) -> int:
    if not _finite_num(x):
        return int(default)
    try:
        return int(round(float(x)))
    except (TypeError, ValueError, OverflowError):
        return int(default)


def _safe_float(x: Any, default: float = 0.0) -> float:
    if not _finite_num(x):
        return float(default)
    return float(x)


def _raw(features: Any, name: str) -> float:
    """按 ``GLOBAL_FIELD_SCALE`` 把归一化字段还原成游戏内整数/浮点。"""
    i = int(GLOBAL_FIELD_INDEX[name])
    v = float(np.asarray(features, dtype=np.float32).reshape(-1)[i])
    scale = float(GLOBAL_FIELD_SCALE.get(name, 1.0) or 1.0)
    return v * scale


@dataclass
class UpgradeBiasConfig:
    """soft 升本 bias 的全部可调参数（默认 ``w=0`` = 关闭）。"""

    #: 总强度；0 = 关闭（不构造组件、不消耗 RNG、逐位等价）
    w: float = 0.0
    #: 单项绝对封顶（设计 §3：1.5）
    b_max: float = 1.5
    #: 与其它 soft bias 合成后的同动作绝对封顶（设计 §3：2.0）
    bias_cap: float = 2.0
    health_floor: float = 18.0
    health_full: float = 30.0
    reserve_gold: int = 3
    turn_min: int = 2
    late_turn: int = 12
    #: 只限制**额外 bias**；模型自然升 6 本不受影响
    max_tier: int = 5
    #: 到 tier2/3/4/5 的软参考回合
    target_turns: Dict[int, float] = field(
        default_factory=lambda: dict(DEFAULT_TARGET_TURNS))
    min_board_early: int = 2
    min_board_late: int = 4
    damage_stop: float = 8.0
    tempo_low: float = 0.85
    tempo_full: float = 1.10
    max_success_per_turn: int = 1
    #: turn/tier q50 参考曲线 JSON（至少 30 独立局；缺失 -> 保守关闭）
    tempo_curve: str = ""

    # ── 校验 / 序列化 ────────────────────────────────────────────────
    def validate(self) -> "UpgradeBiasConfig":
        if not math.isfinite(float(self.w)) or float(self.w) < 0.0:
            raise ValueError(f"upgrade_bias_w 必须有限且 >= 0，得到 {self.w!r}")
        if not math.isfinite(float(self.b_max)) or float(self.b_max) <= 0.0:
            raise ValueError(f"upgrade_bias_b_max 必须有限且 > 0，得到 {self.b_max!r}")
        if not math.isfinite(float(self.bias_cap)) or float(self.bias_cap) <= 0.0:
            raise ValueError(
                f"upgrade_bias_bias_cap 必须有限且 > 0，得到 {self.bias_cap!r}")
        if float(self.b_max) > float(self.bias_cap):
            raise ValueError(
                f"b_max({self.b_max}) 不能大于 bias_cap({self.bias_cap})")
        if self.health_full <= self.health_floor:
            raise ValueError(
                f"health_full({self.health_full}) 必须 > health_floor({self.health_floor})")
        if int(self.turn_min) < 1:
            raise ValueError(f"turn_min 必须 >= 1，得到 {self.turn_min!r}")
        if int(self.late_turn) < int(self.turn_min):
            raise ValueError(
                f"late_turn({self.late_turn}) 不能小于 turn_min({self.turn_min})")
        if int(self.max_tier) < 2:
            raise ValueError(f"max_tier 必须 >= 2，得到 {self.max_tier!r}")
        if int(self.reserve_gold) < 0:
            raise ValueError(f"reserve_gold 必须 >= 0，得到 {self.reserve_gold!r}")
        if int(self.max_success_per_turn) < 0:
            raise ValueError(
                f"max_success_per_turn 必须 >= 0，得到 {self.max_success_per_turn!r}")
        if self.tempo_full <= self.tempo_low:
            raise ValueError(
                f"tempo_full({self.tempo_full}) 必须 > tempo_low({self.tempo_low})")
        if int(self.min_board_early) < 0 or int(self.min_board_late) < 0:
            raise ValueError("min_board_* 必须 >= 0")
        norm: Dict[int, float] = {}
        for k, v in dict(self.target_turns or {}).items():
            ki = int(k)
            fv = float(v)
            if ki < 2 or ki > 6 or not math.isfinite(fv) or fv < 0.0:
                raise ValueError(f"target_turns 非法键值: {k!r}->{v!r}")
            norm[ki] = fv
        for t in range(2, 7):
            norm.setdefault(t, DEFAULT_TARGET_TURNS.get(t, float(t) + 4.0))
        self.target_turns = norm
        return self

    def to_dict(self) -> Dict[str, Any]:
        out = {f.name: getattr(self, f.name) for f in fields(self)}
        out["target_turns"] = {int(k): float(v)
                               for k, v in dict(self.target_turns).items()}
        return out

    def self_check(self) -> Dict[str, Any]:
        """结构自检（不依赖引擎）；返回 ``{"ok": bool, "problems": [...]}``。"""
        problems: List[str] = []
        try:
            self.validate()
        except ValueError as exc:
            problems.append(str(exc))
        if float(self.w) > 0.0 and not str(self.tempo_curve or "").strip():
            problems.append("w>0 但未提供 tempo_curve：组件会保守返回 missing_tempo_curve")
        return {"ok": not problems, "problems": problems}


def _env_f(env: Mapping[str, str], name: str) -> Optional[float]:
    raw = (env.get(name, "") or "").strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} 必须是数字，得到 {raw!r}") from exc


def resolve_upgrade_bias_config(
    config: Any = None,
    *,
    explicit: Optional[Mapping[str, Any]] = None,
    env: Optional[Mapping[str, str]] = None,
) -> UpgradeBiasConfig:
    """合并三层配置：默认 < env < 配置对象（非 None）< 显式 CLI（非 None）。

    ``config`` 通常是 ``CollectConfig``（字段名相同）；``None`` 字段表示
    **未显式设置**，因此 env 可以生效。显式 ``0`` 是有效值，会压过 env。
    """
    envm: Mapping[str, str] = os.environ if env is None else env
    base = UpgradeBiasConfig()
    # ① env
    for name, suffix in _ENV_SUFFIX.items():
        v = _env_f(envm, UPGRADE_BIAS_ENV_PREFIX + suffix)
        if v is not None:
            setattr(base, name, v)
    curve_env = (envm.get(UPGRADE_BIAS_ENV_PREFIX + "TEMPO_CURVE", "") or "").strip()
    if curve_env:
        base.tempo_curve = curve_env
    tt_env = (envm.get(UPGRADE_BIAS_ENV_PREFIX + "TARGET_TURNS", "") or "").strip()
    if tt_env:
        try:
            raw = json.loads(tt_env)
            base.target_turns = {int(k): float(v) for k, v in dict(raw).items()}
        except (ValueError, TypeError) as exc:
            raise ValueError(
                f"{UPGRADE_BIAS_ENV_PREFIX}TARGET_TURNS 必须是 JSON 对象: {tt_env!r}"
            ) from exc
    # ② 配置对象（CLI 已解析；None = 未设置）
    if config is not None:
        for name in _ENV_SUFFIX:
            v = getattr(config, "upgrade_bias_" + name,
                        getattr(config, name, None))
            if v is not None:
                setattr(base, name, v)
        v = getattr(config, "upgrade_bias_tempo_curve",
                    getattr(config, "tempo_curve", None))
        if v is not None:
            base.tempo_curve = v
        v = getattr(config, "upgrade_bias_target_turns", None)
        if v is not None:
            base.target_turns = dict(v)
    # ③ 显式 dict（调用方自己的 CLI；优先级最高）
    if explicit:
        for name, v in explicit.items():
            key = (name[len("upgrade_bias_"):]
                   if str(name).startswith("upgrade_bias_") else str(name))
            if v is not None and hasattr(base, key):
                setattr(base, key, v)
    return base.validate()


# ══════════════════════════════════════════════════════════════════════
# tempo 参考曲线（turn/tier q50）
# ══════════════════════════════════════════════════════════════════════
@dataclass
class TempoCurve:
    """按 ``(turn, tier)`` 的 q50 盘面强度参考；样本不足时整体 unknown。"""

    bins: Dict[str, Dict[str, float]] = field(default_factory=dict)
    n_games: int = 0
    min_games: int = 30
    split: str = "train"
    source: str = ""

    SCHEMA = "hsbg.tempo_curve.v1"

    @property
    def known(self) -> bool:
        return int(self.n_games) >= int(self.min_games) and bool(self.bins)

    @staticmethod
    def _key(turn: int, tier: int) -> str:
        return f"{int(turn)}:{int(tier)}"

    def q50(self, turn: int, tier: int) -> Optional[float]:
        rec = self.bins.get(self._key(turn, tier))
        if not rec:
            return None
        try:
            v = float(rec.get("q50", 0.0))
        except (TypeError, ValueError):
            return None
        return v if math.isfinite(v) and v > 0.0 else None

    def ratio(self, turn: int, tier: int, strength: float) -> Optional[float]:
        """``S / q50(turn,tier)``；曲线 unknown/该 bin 缺失 -> ``None``（保守）。"""
        if not self.known:
            return None
        base = self.q50(turn, tier)
        if base is None:
            return None
        return float(strength) / float(base)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema": self.SCHEMA,
            "split": str(self.split),
            "source": str(self.source),
            "min_games": int(self.min_games),
            "n_games": int(self.n_games),
            "bins": {str(k): {"q50": float(v.get("q50", 0.0)),
                             "n": int(v.get("n", 0))}
                     for k, v in self.bins.items()},
        }

    def save(self, path: str) -> str:
        p = _abs(path)
        os.makedirs(os.path.dirname(os.path.abspath(p)) or ".", exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, ensure_ascii=False, indent=2, sort_keys=True)
        return p

    @classmethod
    def load(cls, path: str, *, min_games: Optional[int] = None) -> "TempoCurve":
        p = _abs(path)
        with open(p, encoding="utf-8") as fh:
            raw = json.load(fh)
        bins = {str(k): {"q50": float(v.get("q50", 0.0)),
                         "n": int(v.get("n", 0))}
                for k, v in dict(raw.get("bins") or {}).items()}
        curve = cls(
            bins=bins,
            n_games=int(raw.get("n_games", 0) or 0),
            min_games=int(raw.get("min_games", 30) if min_games is None
                          else min_games),
            split=str(raw.get("split", "train") or "train"),
            source=str(raw.get("source", p) or p),
        )
        return curve

    @classmethod
    def fit(cls, samples: Iterable[Any], *, min_games: int = 30,
            split: str = "train", source: str = "") -> "TempoCurve":
        """从 ``(game_key, turn, tier, strength)`` 样本拟合 q50。

        设计 §3：至少 **30 独立局**，否则整条曲线 unknown（``bins`` 仍可保留
        供诊断，但 ``known=False`` 时组件不会使用）。
        """
        by_bin: Dict[str, List[float]] = {}
        games: set = set()
        for s in samples:
            if isinstance(s, Mapping):
                g = s.get("game_id", s.get("episode_id", s.get("game")))
                turn = int(s.get("turn", 0) or 0)
                tier = int(s.get("tier", 0) or 0)
                val = float(s.get("strength", s.get("S", 0.0)) or 0.0)
            else:
                g, turn, tier, val = s[0], int(s[1]), int(s[2]), float(s[3])
            if not math.isfinite(val) or val < 0.0 or turn < 1 or tier < 1:
                continue
            games.add(str(g))
            by_bin.setdefault(cls._key(turn, tier), []).append(val)
        bins: Dict[str, Dict[str, float]] = {}
        for k, vals in by_bin.items():
            if not vals:
                continue
            bins[k] = {"q50": float(np.median(np.asarray(vals, np.float64))),
                       "n": int(len(vals))}
        return cls(bins=bins, n_games=int(len(games)), min_games=int(min_games),
                   split=str(split), source=str(source))


def fit_tempo_curve(samples: Iterable[Any], *, min_games: int = 30,
                    split: str = "train", source: str = "") -> TempoCurve:
    """``TempoCurve.fit`` 的函数式别名（脚本/测试用）。"""
    return TempoCurve.fit(samples, min_games=min_games, split=split, source=source)


# ══════════════════════════════════════════════════════════════════════
# 纯公式
# ══════════════════════════════════════════════════════════════════════
def upgrade_bias_value(
    *, w: float, b_max: float, health: float, gold: float, cost: float,
    turn: int, tier: int, board_len: int, tempo_ratio: float,
    damage: float, cfg: UpgradeBiasConfig,
) -> Tuple[float, str, Dict[str, float]]:
    """不含 I/O 的公式实现（guard 已由调用方判定）；返回 ``(b, reason, 因子)``。"""
    next_tier = int(tier) + 1
    target = float(dict(cfg.target_turns).get(next_tier, 0.0))
    H = _clip01((float(health) - float(cfg.health_floor))
                / max(1e-9, float(cfg.health_full) - float(cfg.health_floor)))
    E = _clip01((float(gold) - float(cost) - float(cfg.reserve_gold) + 1.0) / 3.0)
    T = _clip01((float(tempo_ratio) - float(cfg.tempo_low))
                / max(1e-9, float(cfg.tempo_full) - float(cfg.tempo_low)))
    D = _clip01(0.5 + 0.25 * (float(turn) - target)) if target > 0.0 else 0.0
    comps = {"G": 1.0, "H": float(H), "E": float(E), "T": float(T),
             "D": float(D), "target_turn": float(target),
             "w": float(w), "b_max": float(b_max),
             "board_len": float(board_len), "damage": float(damage)}
    b = min(float(b_max), float(w) * H * E * T * D)
    if not math.isfinite(b) or b <= 1e-9:
        return 0.0, "zero_factor", comps
    return float(b), "applied", comps


def clamp_total_bias(bias: Any, cap: float = 2.0) -> np.ndarray:
    """所有 soft bias 合成后的同动作绝对封顶（设计 §3：2.0）。"""
    out = np.array(bias, dtype=np.float32, copy=True).reshape(-1)
    if out.size:
        np.clip(out, -float(cap), float(cap), out=out)
    return out


@dataclass
class UpgradeBiasResult:
    """``UpgradeActionBias.bias`` 的返回值（不可变语义，调用方只读）。"""

    bias: Optional[np.ndarray]
    reason: str
    b: float = 0.0
    components: Dict[str, float] = field(default_factory=dict)
    turn: int = 0
    tier: int = 0
    health: float = 0.0
    gold: float = 0.0
    cost: float = 0.0
    damage: float = 0.0
    tempo_ratio: float = 0.0

    def as_dict(self) -> Dict[str, Any]:
        return {
            "reason": str(self.reason), "b": float(self.b),
            "turn": int(self.turn), "tier": int(self.tier),
            "health": float(self.health), "gold": float(self.gold),
            "cost": float(self.cost), "damage": float(self.damage),
            "tempo_ratio": float(self.tempo_ratio),
            "components": {str(k): float(v) for k, v in self.components.items()},
        }


class UpgradeActionBias:
    """soft 升本 bias 组件；``w=0`` 时 ``bias()`` 恒等且零开销。"""

    def __init__(self, config: Optional[UpgradeBiasConfig] = None, *,
                 tempo_curve: Optional[TempoCurve] = None,
                 curve_path: str = "") -> None:
        self.config = (config or UpgradeBiasConfig()).validate()
        self.enabled = float(self.config.w) > 0.0
        self.tempo_curve: Optional[TempoCurve] = tempo_curve
        self.curve_error: str = ""
        if self.enabled and self.tempo_curve is None:
            path = str(curve_path or self.config.tempo_curve or "").strip()
            if path:
                try:
                    # min_games 以文件记录的为准（fit 时写入 30）
                    self.tempo_curve = TempoCurve.load(path)
                except (OSError, ValueError, json.JSONDecodeError) as exc:
                    self.curve_error = f"{type(exc).__name__}: {exc}"
                    self.tempo_curve = None
            else:
                self.curve_error = "empty tempo_curve"
        # ── 统计（默认关闭时 stats() 返回 {}，不新增 meta 键）──
        self.reason_counts: Dict[str, int] = {r: 0 for r in UPGRADE_BIAS_REASONS}
        self.calls = 0
        self.legal_opportunities = 0
        self.active = 0
        self.executed = 0
        self.executed_in_bias_window = 0
        self.b_sum = 0.0
        self.b_max_seen = 0.0
        self.pi0_sum = 0.0
        self.mu_sum = 0.0
        self.prob_n = 0
        self.tier_counts: Dict[int, int] = {}
        self.gold_before: List[float] = []
        #: 每座可见历史：key -> (turn, health)；**不跨 seat 共享**
        #: 在 `bias()` 最前面独立观察（早于任何升级合法性 guard），因此 t1/t2 也会写。
        self._last: Dict[Tuple[Any, ...], Tuple[int, float]] = {}
        #: 每座每回合**独立观察**到的失血（(key, turn) -> damage）；同回合保持
        self._damage: Dict[Tuple[Any, ...], float] = {}
        #: 每座每回合**真实执行**的升级次数
        self._success: Dict[Tuple[Any, ...], int] = {}
        #: 独立观察计数（诊断：即使升级非法/guard 失败也递增）
        self.observed = 0

    # ── 生命周期 ─────────────────────────────────────────────────────
    @staticmethod
    def _key(game_id: Any, seat: Any, worker: Any, episode: Any,
             run: Any = "") -> Tuple[Any, ...]:
        return (str(run), int(worker or 0), str(episode), int(game_id or 0),
                int(seat or 0))

    def reset(self, *, game_id: Any = None, seat: Any = None,
              worker: Any = None, episode: Any = None, run: Any = "") -> None:
        """清该座本局历史；全空则清全部（每局开始时调用）。"""
        if game_id is None and seat is None and worker is None and episode is None:
            self._last.clear()
            self._damage.clear()
            self._success.clear()
            return
        key = self._key(game_id, seat if seat is not None else 0,
                        worker if worker is not None else 0, episode)
        for d in (self._last, self._damage, self._success):
            for k in [kk for kk in d if kk[:4] == key[:4]]:
                d.pop(k, None)

    # ── 独立生命观察（早于升级合法性 guard）────────────────────────────
    def observe_health(self, key: Tuple[Any, ...], turn: Any,
                       health: Any) -> None:
        """每座每回合独立记录生命；**无论升级是否合法/guard 是否放行**。

        B3 语义（与设计一致）：
        - ``_last`` 保存**该回合最后可见生命**（同回合后续观测会更新）；
        - 跨回合失血 = 上一已观测回合的最后生命 − 本回合**首次**可见生命，只在
          进入新回合的第一次观测时写一次并缓存到 ``(key, turn)``；
        - 同回合重复观测**绝不**建立 damage=0：未知历史保持 unknown，不能第二次
          调用就自愈成 applied；
        - 输入非有限 -> 不写入（unknown 保持 unknown）。
        """
        if not (_finite_num(turn) and _finite_num(health)):
            return
        t = int(round(float(turn)))
        h = float(health)
        if t < 1:
            return
        self.observed += 1
        prev = self._last.get(key)
        if prev is None:
            # 首次观察：只记“本回合最后可见生命”，不伪造 damage（unknown）
            self._last[key] = (t, h)
            return
        pt, ph = int(prev[0]), float(prev[1])
        if t > pt:
            # 进入新回合：只在第一次观测时计算跨回合失血，之后同回合不再改
            self._damage.setdefault((key, t), max(0.0, float(ph) - h))
            self._last[key] = (t, h)
        elif t == pt:
            # 同回合：更新“最后可见生命”，但**不**创建/重置 damage
            self._last[key] = (t, h)
        else:
            # 回合回退（分叉/重放）：用旧值作新回合基准；不制造 0
            self._damage.setdefault((key, t), max(0.0, float(ph) - h))
            self._last[key] = (t, h)

    def observed_damage(self, key: Tuple[Any, ...],
                        turn: Any) -> Optional[float]:
        """本回合已确认失血；没有**跨回合**历史 -> None（unknown，不能假定 0）。"""
        if not _finite_num(turn):
            return None
        t = int(round(float(turn)))
        if (key, t) in self._damage:
            return float(self._damage[(key, t)])
        prev = self._last.get(key)
        if prev is None or int(prev[0]) >= t:
            # 只有本回合自己的首次观测：上一回合未知，仍是 unknown
            return None
        return max(0.0, float(prev[1]))

    # ── 主入口 ───────────────────────────────────────────────────────
    def bias(self, features: Any, cards: Any, mask: Any, *,
             game_id: Any = None, seat: int = 0, worker: int = 0,
             episode: Any = None, run: str = "",
             turn: Optional[int] = None, health: Optional[float] = None,
             gold: Optional[float] = None, upgrade_cost: Optional[float] = None,
             damage: Optional[float] = None,
             tempo_ratio: Optional[float] = None) -> UpgradeBiasResult:
        """计算加性 bias；``w=0`` 时返回 ``bias=None``（调用方完全不变）。"""
        if not self.enabled:
            return UpgradeBiasResult(None, "disabled")
        cfg = self.config
        self.calls += 1
        try:
            f = np.asarray(features, dtype=np.float32).reshape(-1)
            m = np.asarray(mask, dtype=bool).reshape(-1)
            c = np.asarray(cards).reshape(-1)
        except (TypeError, ValueError):
            return self._fail("bad_features")
        if f.size != int(OBS_FLOATS):
            return self._fail("bad_features")
        if m.size != N_ACTIONS:
            return self._fail("bad_mask")
        key = self._key(game_id, seat, worker, episode, run)
        # ── B3：独立生命观察放在**所有升级合法性/经济/盘面 guard 之前** ──
        # 即使 upgrade_illegal / turn_window / reserve_gold 提前返回，也会写历史，
        # 从而 t3+ 能自愈；同回合重复调用保持本回合已确认 damage。
        _turn_f = _raw(f, "turn") if turn is None else float(turn)
        _tier_f = _raw(f, "tier")
        _health_f = _raw(f, "health") if health is None else float(health)
        _gold_f = _raw(f, "gold") if gold is None else float(gold)
        _cost_f = (_raw(f, "upgrade_price")
                   if upgrade_cost is None else float(upgrade_cost))
        if not all(_finite_num(x) for x in (
                _turn_f, _tier_f, _health_f, _gold_f, _cost_f)):
            return self._fail("bad_features")
        self.observe_health(key, _turn_f, _health_f)
        if not bool(m[int(A_UPGRADE)]):
            return self._fail("upgrade_illegal")
        self.legal_opportunities += 1

        _turn = int(round(float(_turn_f)))
        _tier = int(round(float(_tier_f)))
        _health = float(np.round(_health_f, 2))
        _gold = float(np.round(_gold_f, 2))
        _cost = float(np.round(_cost_f, 2))
        self.tier_counts[int(_tier)] = self.tier_counts.get(int(_tier), 0) + 1

        if _turn < 1:
            return self._fail("turn_window")
        if _gold < 0.0 or _cost < 0.0:
            return self._fail("bad_resources", turn=_turn, tier=_tier,
                              health=_health, gold=_gold, cost=_cost)
        if int(_tier) >= int(cfg.max_tier):
            return self._fail("tier_cap", turn=_turn, tier=_tier, health=_health,
                              gold=_gold, cost=_cost)
        if _turn < int(cfg.turn_min) or _turn > int(cfg.late_turn):
            return self._fail("turn_window", turn=_turn, tier=_tier, health=_health,
                              gold=_gold, cost=_cost)
        if _health <= float(cfg.health_floor):
            return self._fail("low_health", turn=_turn, tier=_tier, health=_health,
                              gold=_gold, cost=_cost)
        if _gold - _cost < float(cfg.reserve_gold):
            return self._fail("reserve_gold", turn=_turn, tier=_tier, health=_health,
                              gold=_gold, cost=_cost)

        # 盘面实体数 + 可见强度 S（只读己方可见 board）
        board_len = 0
        S = 0.0
        base = int(SLICE_BOARD.start)
        for i in range(int(N_BOARD)):
            off = base + i * int(MINION_F)
            if off + int(MINION_F) > f.size:
                break
            if float(f[off + int(MINION_PRESENT)]) <= 0.0:
                continue
            board_len += 1
            atk = float(f[off + int(MINION_ATK)])
            hp = float(f[off + int(MINION_HP)])
            S += max(0.0, atk) + max(0.0, hp)
        need_board = int(cfg.min_board_early) if _turn <= 4 else int(cfg.min_board_late)
        if board_len < need_board:
            return self._fail("thin_board", turn=_turn, tier=_tier, health=_health,
                              gold=_gold, cost=_cost)
        if self._has_pending_choice(f, c):
            return self._fail("pending_choice", turn=_turn, tier=_tier, health=_health,
                              gold=_gold, cost=_cost)

        # 失血：使用上面的**独立观察缓存**（同回合保持；未知 -> missing_history）
        if damage is not None:
            dm = float(damage)
            self._damage.setdefault((key, _turn), max(0.0, dm))
        else:
            dm_obs = self.observed_damage(key, _turn)
            if dm_obs is None:
                # 没有上一回合观察：t1/t2 允许（首局 t2 基于已观测 t1），t3+ 关闭；
                # 但本回合生命已记录，下回合可自愈。
                if _turn >= 3:
                    return self._fail("missing_history", turn=_turn, tier=_tier,
                                      health=_health, gold=_gold, cost=_cost)
                dm = 0.0
            else:
                dm = float(dm_obs)
        dm = float(dm)
        if not _finite_num(dm):
            return self._fail("bad_features", turn=_turn, tier=_tier,
                              health=_health, gold=_gold, cost=_cost)
        if dm >= float(cfg.damage_stop):
            # damage_stop 在本回合**每次**决策都保持（缓存不会因同回合再次调用归零）
            return self._fail("damage_stop", turn=_turn, tier=_tier, health=_health,
                              gold=_gold, cost=_cost, damage=dm)

        # 本回合真实执行升级限流（按实际动作，不按 bias 调用次数；按座隔离）
        quota_key = (key, int(_turn))
        if int(self._success.get(quota_key, 0)) >= int(cfg.max_success_per_turn):
            return self._fail("turn_quota", turn=_turn, tier=_tier, health=_health,
                              gold=_gold, cost=_cost, damage=dm)

        # tempo：优先调用方显式值；否则查曲线
        tr = tempo_ratio
        if tr is None:
            if self.tempo_curve is None or not self.tempo_curve.known:
                return self._fail("missing_tempo_curve", turn=_turn, tier=_tier,
                                  health=_health, gold=_gold, cost=_cost, damage=dm)
            tr = self.tempo_curve.ratio(_turn, _tier, S)
            if tr is None:
                return self._fail("missing_tempo_bin", turn=_turn, tier=_tier,
                                  health=_health, gold=_gold, cost=_cost, damage=dm)
        tr = float(tr)
        if not math.isfinite(tr):
            return self._fail("missing_tempo_curve", turn=_turn, tier=_tier,
                              health=_health, gold=_gold, cost=_cost, damage=dm)

        b, reason, comps = upgrade_bias_value(
            w=float(cfg.w), b_max=float(cfg.b_max), health=_health, gold=_gold,
            cost=_cost, turn=_turn, tier=_tier, board_len=board_len,
            tempo_ratio=tr, damage=dm, cfg=cfg)
        self.reason_counts[reason] = self.reason_counts.get(reason, 0) + 1
        if b <= 0.0:
            return UpgradeBiasResult(
                np.zeros(N_ACTIONS, dtype=np.float32), reason, 0.0, comps,
                turn=_turn, tier=_tier, health=_health, gold=_gold, cost=_cost,
                damage=dm, tempo_ratio=tr)
        out = np.zeros(N_ACTIONS, dtype=np.float32)
        out[int(A_UPGRADE)] = float(b)
        self.active += 1
        self.b_sum += float(b)
        self.b_max_seen = max(self.b_max_seen, float(b))
        self.gold_before.append(float(_gold))
        if len(self.gold_before) > 4096:
            self.gold_before = self.gold_before[-2048:]
        return UpgradeBiasResult(out, "applied", float(b), comps,
                                 turn=_turn, tier=_tier, health=_health,
                                 gold=_gold, cost=_cost, damage=dm, tempo_ratio=tr)

    # ── 实际动作 / 概率观测 ──────────────────────────────────────────
    def note_execution(self, action: Any, *, game_id: Any = None, seat: int = 0,
                       worker: int = 0, episode: Any = None, run: str = "",
                       turn: Optional[int] = None, accepted: bool = True) -> None:
        """记录**引擎真正接受并执行**的升级（apply 后 hook；按座/回合计数）。

        调用点必须在 ``game.step(...)`` 成功返回之后；不能按“决定动作”计数。
        """
        if not self.enabled or not bool(accepted):
            return
        try:
            a = int(action)
        except (TypeError, ValueError):
            return
        if a != int(A_UPGRADE):
            return
        self.executed += 1
        if turn is None:
            return
        key = self._key(game_id, seat, worker, episode, run)
        qk = (key, _safe_int(turn))
        self._success[qk] = int(self._success.get(qk, 0)) + 1
        self.executed_in_bias_window += 1

    def note_action(self, action: Any, *, game_id: Any = None, seat: int = 0,
                    worker: int = 0, episode: Any = None, run: str = "",
                    turn: Optional[int] = None) -> None:
        """兼容旧签名；语义已改为 **accepted 执行** 计数（等价 note_execution）。"""
        self.note_execution(action, game_id=game_id, seat=seat, worker=worker,
                            episode=episode, run=run, turn=turn, accepted=True)

    def note_probabilities(self, pi0_upgrade: float, mu_upgrade: float) -> None:
        """记录同一决策点升级动作在裸 π0 与偏置后 μ 下的概率（诊断指标）。"""
        if not self.enabled:
            return
        try:
            a, b = float(pi0_upgrade), float(mu_upgrade)
        except (TypeError, ValueError):
            return
        if not (math.isfinite(a) and math.isfinite(b)):
            return
        self.pi0_sum += a
        self.mu_sum += b
        self.prob_n += 1

    # ── 内部 ─────────────────────────────────────────────────────────
    @staticmethod
    def _has_pending_choice(f: np.ndarray, c: np.ndarray) -> bool:
        # 选择卡非零，或 choice 槽位 present（有未解决的发现/选择）
        try:
            cc = c[SLICE_CARD_CHOICES]
            if np.any(np.asarray(cc) > 0):
                return True
        except (IndexError, TypeError):
            pass
        base = int(SLICE_CHOICES.start)
        for i in range(int(N_CHOICE)):
            off = base + i * int(ITEM_F)
            if off + int(ITEM_F) > f.size:
                break
            if float(f[off + int(ITEM_PRESENT)]) > 0.0:
                return True
        return False

    def _fail(self, reason: str, **kw: Any) -> UpgradeBiasResult:
        self.reason_counts[reason] = self.reason_counts.get(reason, 0) + 1
        return UpgradeBiasResult(
            np.zeros(N_ACTIONS, dtype=np.float32), reason, 0.0, {},
            turn=_safe_int(kw.get("turn", 0)), tier=_safe_int(kw.get("tier", 0)),
            health=_safe_float(kw.get("health", 0.0)),
            gold=_safe_float(kw.get("gold", 0.0)),
            cost=_safe_float(kw.get("cost", 0.0)),
            damage=_safe_float(kw.get("damage", 0.0)))

    # ── 统计 ─────────────────────────────────────────────────────────
    def stats(self) -> Dict[str, Any]:
        if not self.enabled:
            return {}
        out: Dict[str, Any] = {
            "upgrade_bias_enabled": 1.0,
            "upgrade_bias_w": float(self.config.w),
            "upgrade_bias_b_max": float(self.config.b_max),
            "upgrade_bias_calls": float(self.calls),
            "upgrade_bias_observed": float(self.observed),
            "upgrade_bias_legal": float(self.legal_opportunities),
            "upgrade_bias_active": float(self.active),
            "upgrade_bias_executed": float(self.executed),
            "upgrade_bias_b_sum": float(self.b_sum),
            "upgrade_bias_b_max_seen": float(self.b_max_seen),
            "upgrade_bias_pi0_sum": float(self.pi0_sum),
            "upgrade_bias_mu_sum": float(self.mu_sum),
            "upgrade_bias_prob_n": float(self.prob_n),
            "upgrade_bias_curve_known": 1.0 if (
                self.tempo_curve is not None and self.tempo_curve.known) else 0.0,
        }
        if self.curve_error:
            out["upgrade_bias_curve_error"] = self.curve_error
        for r in UPGRADE_BIAS_REASONS:
            n = int(self.reason_counts.get(r, 0))
            if n:
                out["upgrade_bias_reason_" + r] = float(n)
        for t, n in sorted(self.tier_counts.items()):
            out["upgrade_bias_tier_" + str(int(t))] = float(n)
        if self.prob_n > 0:
            out["upgrade_bias_pi0_mean"] = float(self.pi0_sum / self.prob_n)
            out["upgrade_bias_mu_mean"] = float(self.mu_sum / self.prob_n)
        if self.gold_before:
            out["upgrade_bias_gold_mean"] = float(np.mean(self.gold_before))
        return out

    def to_meta(self) -> Dict[str, Any]:
        return self.stats()


#: 计数类统计（sum）；均值/开关类取首行或重新计算
_MEAN_KEYS = ("upgrade_bias_w", "upgrade_bias_b_max", "upgrade_bias_curve_known",
              "upgrade_bias_curve_error", "upgrade_bias_pi0_mean",
              "upgrade_bias_mu_mean", "upgrade_bias_gold_mean")
#: 取 max 的统计
_MAX_KEYS = ("upgrade_bias_b_max_seen",)


def aggregate_upgrade_bias(metas: Any) -> Dict[str, Any]:
    """把 worker 的 ``upgrade_bias_*`` 统计按 shard 汇总；默认关闭 -> ``{}``。"""
    rows = [m for m in (metas or [])
            if isinstance(m, dict) and m.get("upgrade_bias_calls") is not None]
    if not rows:
        return {}
    first = rows[0]
    out: Dict[str, Any] = {
        "upgrade_bias_enabled": 1.0,
        "upgrade_bias_w": float(first.get("upgrade_bias_w") or 0.0),
        "upgrade_bias_b_max": float(first.get("upgrade_bias_b_max") or 0.0),
        "upgrade_bias_curve_known": float(
            first.get("upgrade_bias_curve_known") or 0.0),
    }
    if first.get("upgrade_bias_curve_error"):
        out["upgrade_bias_curve_error"] = str(first["upgrade_bias_curve_error"])
    keys = set()
    for m in rows:
        keys.update(k for k in m if str(k).startswith("upgrade_bias_")
                    and k not in _MEAN_KEYS and k not in _MAX_KEYS)
    for k in sorted(keys):
        total = 0.0
        for m in rows:
            try:
                total += float(m.get(k) or 0.0)
            except (TypeError, ValueError):
                continue
        out[k] = float(total)
    for k in _MAX_KEYS:
        vals = []
        for m in rows:
            try:
                vals.append(float(m.get(k) or 0.0))
            except (TypeError, ValueError):
                continue
        if vals:
            out[k] = float(max(vals))
    golds = [float(m.get("upgrade_bias_gold_mean"))
             for m in rows if m.get("upgrade_bias_gold_mean") is not None]
    if golds:
        out["upgrade_bias_gold_mean"] = float(sum(golds) / len(golds))
    if out.get("upgrade_bias_prob_n", 0.0) > 0.0:
        out["upgrade_bias_pi0_mean"] = float(
            out.get("upgrade_bias_pi0_sum", 0.0) / out["upgrade_bias_prob_n"])
        out["upgrade_bias_mu_mean"] = float(
            out.get("upgrade_bias_mu_sum", 0.0) / out["upgrade_bias_prob_n"])
    return out
