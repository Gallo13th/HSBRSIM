"""B15 V2：observed-offer coverage（从 capture 观测抽取 shop/choice 可选卡）。

本模块只做**纯函数**：无 I/O、无随机、无 torch。输入是 ``replay_capture`` 落盘的
单步观测 ``(features 3227, cards 124, mask 245)`` 与可选的 spec 元数据，输出
「这些卡当时是否**可选**」的证据等级，供 ``scripts/b15_offer_coverage.py``
与 ``scripts/b15_build_comp_replay.py`` 共用。

口径（docs/_history/B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM_V2.md §3）：

- 只认**观察到的可选**：shop 槽 present + ``mask[A_BUY+i]``；choice 槽 present +
  ``mask[A_CHOOSE+j]``。board/hand 只作 ``owned`` 次级证据，**永不**计入分子。
- 不要求同局完成、不要求 payoff/strict_success（用户 2026-11-17 口径）。
- coverage 只是**下界**：没观察到 ≠ 不可能，任何结果都带 ``coverage_lower_bound``。
- 证据等级 0..4：unobserved / observed_present / selectable_verified /
  affordable_verified / executed。
- 通道 calibration（C1/C2/C3/C5/C6）fail-closed：任一 episode 违反 -> 通道
  整体 unverified，**不允许**「大部分对就放行」。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from hsbg.env.action_space_std import (
    A_BUY,
    A_CHOOSE,
    A_UPGRADE,
    N_ACTIONS,
    N_CHOICE,
    N_SHOP,
)
from hsbg.env.obs_std import (
    GLOBAL_FIELD_INDEX,
    GLOBAL_FIELD_SCALE,
    ITEM_COST,
    ITEM_F,
    ITEM_PRESENT,
    MINION_PRESENT,
    OBS_CARDS,
    OBS_FLOATS,
    SLICE_CARD_BOARD,
    SLICE_CARD_CHOICES,
    SLICE_CARD_SHOP,
    SLICE_CHOICES,
    SLICE_SHOP,
)
from hsbg.env.action_space_std import N_HAND

__all__ = [
    "CHANNEL_CHOICE",
    "CHANNEL_SHOP",
    "COVERAGE_SCHEMA",
    "CardCatalog",
    "LEVEL_AFFORDABLE",
    "LEVEL_EXECUTED",
    "LEVEL_OBSERVED",
    "LEVEL_SELECTABLE",
    "LEVEL_UNOBSERVED",
    "Offer",
    "StepView",
    "comp_coverage",
    "comp_requirements",
    "empty_evidence",
    "episode_offer_evidence",
    "evidence_level",
    "extract_slot_offers",
    "normalize_code_map",
    "parse_step",
    "score_v2",
]

COVERAGE_SCHEMA = "hsbg.observed_offer_coverage.v1"

CHANNEL_SHOP = "shop"
CHANNEL_CHOICE = "choice"

LEVEL_UNOBSERVED = 0
LEVEL_OBSERVED = 1
LEVEL_SELECTABLE = 2
LEVEL_AFFORDABLE = 3
LEVEL_EXECUTED = 4

#: 准入下限：至少「可选中」才算覆盖（design §3.3）
MIN_COVERAGE_LEVEL = LEVEL_SELECTABLE


def _finite(x: Any) -> bool:
    try:
        return bool(math.isfinite(float(x)))
    except (TypeError, ValueError):
        return False


def _as_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def parse_mask(mask: Any, *, n_actions: int = N_ACTIONS) -> Tuple[Optional[np.ndarray], str]:
    """fail-closed mask 解析（与 comp_replay._strict_mask 同规则，去掉私有依赖）。

    只接受 bool 或 0/1 数值；字符串/对象/NaN/维度错一律拒绝。
    """
    try:
        arr = np.asarray(mask)
    except (TypeError, ValueError) as exc:  # pragma: no cover - numpy 极端输入
        return None, f"mask 无法解析: {exc}"
    if arr.dtype.kind in ("U", "S", "O"):
        return None, f"mask dtype={arr.dtype} 非法（字符串不做真值转换）"
    arr = arr.reshape(-1)
    if arr.size != int(n_actions):
        return None, f"mask 维度 {arr.size} != {int(n_actions)}"
    if arr.dtype.kind == "b":
        return arr.astype(bool, copy=False), ""
    if arr.dtype.kind in ("i", "u"):
        if not np.isin(arr, (0, 1)).all():
            return None, "mask 含非 0/1 整数值"
        return arr.astype(bool), ""
    if arr.dtype.kind == "f":
        if not np.isfinite(arr).all():
            return None, "mask 含 NaN/Inf"
        if not np.isin(arr, (0.0, 1.0)).all():
            return None, "mask 含非 0/1 浮点值"
        return arr.astype(bool), ""
    return None, f"mask dtype={arr.dtype} 非法"


def _raw_field(features: np.ndarray, name: str) -> Optional[float]:
    try:
        i = int(GLOBAL_FIELD_INDEX[name])
        v = float(features[i]) * float(GLOBAL_FIELD_SCALE.get(name, 1.0) or 1.0)
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


@dataclass(frozen=True)
class Offer:
    """单个观察到的选项槽（shop 或 choice）。"""

    channel: str
    slot: int
    code: int
    present: bool
    legal: bool
    cost: Optional[float]
    action: int

    def as_dict(self) -> Dict[str, Any]:
        return {
            "channel": self.channel,
            "slot": int(self.slot),
            "code": int(self.code),
            "present": bool(self.present),
            "legal": bool(self.legal),
            "cost": (None if self.cost is None else float(self.cost)),
            "action": int(self.action),
        }


@dataclass
class StepView:
    """一步观测的解析结果（只读；不复制/不改写源数组）。"""

    index: int
    step_id: Any
    turn: int
    gold: Optional[float]
    tier: Optional[int]
    action: int
    accepted: bool
    pre_state_hash: str
    features: np.ndarray
    cards: np.ndarray
    mask: np.ndarray
    errors: List[str] = field(default_factory=list)
    pre_visible: Dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors


def parse_step(step: Any, *, index: int = 0) -> StepView:
    """解析并校验单步观测；维度/NaN mask/非法 action 都进 ``errors``。"""
    errs: List[str] = []
    if not isinstance(step, Mapping):
        return StepView(index=index, step_id=None, turn=0, gold=None, tier=None,
                        action=-1, accepted=False, pre_state_hash="",
                        features=np.zeros(0, np.float32),
                        cards=np.zeros(0, np.int64), mask=np.zeros(0, bool),
                        errors=["step_not_object"])
    f = np.asarray(step.get("features"), dtype=np.float32).reshape(-1) \
        if step.get("features") is not None else np.zeros(0, np.float32)
    if f.size != OBS_FLOATS:
        errs.append(f"features_dim={f.size}!={OBS_FLOATS}")
    elif not np.isfinite(f.astype(np.float64)).all():
        errs.append("features_not_finite")
    c = np.asarray(step.get("cards")).reshape(-1) \
        if step.get("cards") is not None else np.zeros(0, np.int64)
    if c.size != OBS_CARDS:
        errs.append(f"cards_dim={c.size}!={OBS_CARDS}")
    else:
        try:
            c = c.astype(np.int64)
        except (TypeError, ValueError):
            errs.append("cards_not_int")
            c = np.zeros(0, np.int64)
    ma, merr = parse_mask(step.get("mask"), n_actions=N_ACTIONS)
    if ma is None:
        errs.append(f"mask:{merr}")
        ma = np.zeros(N_ACTIONS, dtype=bool)
    try:
        a = int(step.get("action"))
    except (TypeError, ValueError):
        errs.append("action_missing")
        a = -1
    if a < 0 or a >= N_ACTIONS:
        if a >= 0:
            errs.append(f"action_out_of_range={a}")
    if step.get("accepted") is not True:
        errs.append("accepted_not_true")
    turn = 0
    if f.size == OBS_FLOATS:
        tv = _raw_field(f, "turn")
        turn = int(round(tv)) if tv is not None else 0
    vis = step.get("pre_visible") or step.get("visible") or {}
    if not isinstance(vis, Mapping):
        vis = {}
    return StepView(index=int(index), step_id=step.get("step_id", index),
                    turn=int(turn), gold=_raw_field(f, "gold") if f.size == OBS_FLOATS else None,
                    tier=(int(round(_raw_field(f, "tier")))
                          if f.size == OBS_FLOATS and _raw_field(f, "tier") is not None
                          else None),
                    action=int(a), accepted=(step.get("accepted") is True),
                    pre_state_hash=str(step.get("pre_state_hash", "") or ""),
                    features=f, cards=c, mask=ma, errors=errs,
                    pre_visible={str(k): v for k, v in vis.items()})


def extract_slot_offers(view: StepView) -> Tuple[List[Offer], Dict[str, int]]:
    """按 pre 观测抽取 shop/choice 槽位（present 才返回；保留 slot 原下标）。"""
    f, c, m = view.features, view.cards, view.mask
    out: List[Offer] = []
    stats = {"shop_present": 0, "choice_present": 0,
             "shop_code_zero": 0, "choice_code_zero": 0,
             "shop_cost_missing": 0}
    if f.size != OBS_FLOATS or c.size != OBS_CARDS:
        return out, stats
    for i in range(int(N_SHOP)):
        off = int(SLICE_SHOP.start) + i * int(ITEM_F)
        if off + int(ITEM_PRESENT) >= f.size:
            break
        present = bool(float(f[off + int(ITEM_PRESENT)]) > 0.0)
        ci = int(SLICE_CARD_SHOP.start) + i
        code = int(c[ci]) if 0 <= ci < c.size else 0
        cost_off = off + int(ITEM_COST)
        cost = (float(f[cost_off])
                if cost_off < f.size and math.isfinite(float(f[cost_off])) else None)
        if present:
            stats["shop_present"] += 1
            if code <= 0:
                stats["shop_code_zero"] += 1
                continue
            if cost is None or cost < 0.0:
                stats["shop_cost_missing"] += 1
                cost = None
        out.append(Offer(channel=CHANNEL_SHOP, slot=i, code=code,
                         present=present, legal=bool(m[int(A_BUY) + i]),
                         cost=cost, action=int(A_BUY) + i))
    for j in range(int(N_CHOICE)):
        off = int(SLICE_CHOICES.start) + j * int(ITEM_F)
        if off + int(ITEM_PRESENT) >= f.size:
            break
        present = bool(float(f[off + int(ITEM_PRESENT)]) > 0.0)
        ci = int(SLICE_CARD_CHOICES.start) + j
        code = int(c[ci]) if 0 <= ci < c.size else 0
        if present:
            stats["choice_present"] += 1
            if code <= 0:
                stats["choice_code_zero"] += 1
                continue
        out.append(Offer(channel=CHANNEL_CHOICE, slot=j, code=code,
                         present=present, legal=bool(m[int(A_CHOOSE) + j]),
                         cost=None, action=int(A_CHOOSE) + j))
    return out, stats


def evidence_level(offer: Offer, *, gold: Optional[float],
                   action: Optional[int] = None) -> int:
    """证据等级 0..4（design §3.3）。``board/hand`` 不在此函数内。"""
    if not offer.present or int(offer.code) <= 0:
        return LEVEL_UNOBSERVED
    if action is not None and int(action) == int(offer.action) and offer.legal:
        return LEVEL_EXECUTED
    if not offer.legal:
        return LEVEL_OBSERVED
    if (offer.channel == CHANNEL_SHOP and gold is not None
            and offer.cost is not None and float(offer.cost) <= float(gold) + 1e-9):
        return LEVEL_AFFORDABLE
    return LEVEL_SELECTABLE


def _shop_slot_offers(view: StepView) -> List[Offer]:
    offers, _ = extract_slot_offers(view)
    return [o for o in offers if o.channel == CHANNEL_SHOP]


def _choice_slot_offers(view: StepView) -> List[Offer]:
    offers, _ = extract_slot_offers(view)
    return [o for o in offers if o.channel == CHANNEL_CHOICE]


def _view_shop_codes(view: StepView) -> List[int]:
    return [int(o.code) for o in _shop_slot_offers(view) if o.present and o.code > 0]


def _pre_visible_shop(view: StepView) -> Optional[List[int]]:
    vis = view.pre_visible or {}
    vals = vis.get("shop")
    if not isinstance(vals, (list, tuple)):
        return None
    out: List[int] = []
    for x in vals:
        if isinstance(x, Mapping):
            x = x.get("code", x.get("card"))
        try:
            out.append(int(x))
        except (TypeError, ValueError):
            return None
    return out


def _reason_code(err: Any) -> str:
    """``step[3]:shop_channel_unverified:slot=1`` -> ``shop_channel_unverified``。"""
    text = str(err)
    if text.startswith("step[") and ":" in text:
        text = text.split(":", 1)[1]
    return text.split(":", 1)[0]


def _board_codes(view: StepView) -> List[int]:
    vis = view.pre_visible or {}
    vals = vis.get("board")
    if not isinstance(vals, (list, tuple)):
        return []
    out: List[int] = []
    for x in vals:
        if isinstance(x, Mapping):
            x = x.get("code", x.get("card"))
        try:
            v = int(x)
        except (TypeError, ValueError):
            continue
        if v > 0:
            out.append(v)
    return out


def empty_evidence() -> Dict[int, Dict[str, Any]]:
    """空证据容器（``{code: {level, n_steps, first_turn, channels, executed, ...}}``）。"""
    return {}


def _bump_code(ev: Dict[int, Dict[str, Any]], code: int, *, level: int,
               turn: int, channel: str, executed: bool) -> None:
    item = ev.get(int(code))
    if item is None:
        item = {"level": LEVEL_UNOBSERVED, "n_steps": 0, "first_turn": int(turn),
                "channels": [], "executed": 0}
        ev[int(code)] = item
    if int(level) > int(item["level"]):
        item["level"] = int(level)
    item["n_steps"] = int(item["n_steps"]) + 1
    if int(turn) < int(item["first_turn"]):
        item["first_turn"] = int(turn)
    if channel not in item["channels"]:
        item["channels"].append(str(channel))
    if executed:
        item["executed"] = int(item["executed"]) + 1


def episode_offer_evidence(
        steps: Sequence[Any], *, ban_ids: Sequence[str] = (),
        code_to_id: Optional[Mapping[int, str]] = None,
        validate_gold: bool = True, check_view: bool = True,
        require_provenance: bool = False,
        require_choice_present: bool = False) -> Dict[str, Any]:
    """逐 step 抽取单个 episode 的证据。

    返回 ``{ok, errors, codes, owned_codes, flags, n_steps, n_offer_steps,
    choice_present_steps, ...}``。``ok=False`` 时该 episode 不进 admission，
    但 ``flags`` 仍保留诊断（不静默丢）。
    """
    codes = empty_evidence()
    errors: List[str] = []
    flags = {
        "shop_unverified": False, "choice_unverified": False,
        "gold_unverified": False, "view_mismatch": 0,
        "slot_inconsistent_steps": 0, "missing_hash": 0,
        "ban_offer": [], "unknown_codes": sorted(set()),
        "shop_present_steps": 0, "choice_present_steps": 0,
        "shop_present_total": 0, "choice_present_total": 0,
        # 引擎的 choose 动作在「未打包进 SLICE_CHOICES 的特殊选项」上也可能合法
        # （例如 Timewarp/Discover 的 reroll/skip）。这类 step 不是通道映射错误：
        # mask 合法 -> 只作诊断，不降级通道、不产出覆盖率证据。
        "choice_special_index_steps": 0,
    }
    owned: set = set()
    n_steps = 0
    n_offer_steps = 0
    unknown: set = set()
    banned: set = set()
    ban_set = {str(b) for b in ban_ids if str(b).strip()}
    id_map = {int(k): str(v) for k, v in (code_to_id or {}).items()}
    for i, raw in enumerate(steps or []):
        n_steps += 1
        view = parse_step(raw, index=i)
        if not view.ok:
            errors.extend(f"step[{i}]:{e}" for e in view.errors)
            # 维度错无法解释该步；继续但整局最终拒绝
            continue
        if require_provenance and not view.pre_state_hash:
            flags["missing_hash"] += 1
        offers, ostats = extract_slot_offers(view)
        flags["shop_present_total"] += int(ostats["shop_present"])
        flags["choice_present_total"] += int(ostats["choice_present"])
        if ostats["shop_present"] > 0:
            flags["shop_present_steps"] += 1
        if ostats["choice_present"] > 0:
            flags["choice_present_steps"] += 1
        inconsistent = bool(ostats["shop_code_zero"] or ostats["choice_code_zero"])
        if inconsistent:
            flags["slot_inconsistent_steps"] += 1
        if check_view:
            derived = [int(o.code) for o in offers
                       if o.channel == CHANNEL_SHOP and o.present and o.code > 0]
            seen = _pre_visible_shop(view)
            if seen is not None and seen != derived:
                flags["view_mismatch"] += 1
        gold = view.gold if view.accepted else None
        a = int(view.action)
        hit = False
        for off in offers:
            if not off.present or off.code <= 0:
                continue
            lvl = evidence_level(off, gold=gold, action=a)
            executed = (lvl == LEVEL_EXECUTED)
            _bump_code(codes, off.code, level=lvl, turn=view.turn,
                       channel=off.channel, executed=executed)
            if lvl >= MIN_COVERAGE_LEVEL:
                hit = True
            cid = id_map.get(int(off.code))
            if not cid:
                unknown.add(int(off.code))
            elif ban_set and cid in ban_set:
                banned.add(cid)
        if hit:
            n_offer_steps += 1
        # ── 通道 calibration（C1/C2）────────────────────────────────
        if int(A_BUY) <= a < int(A_BUY) + int(N_SHOP):
            slot = a - int(A_BUY)
            sel = next((o for o in offers
                        if o.channel == CHANNEL_SHOP and o.slot == slot), None)
            if (sel is None or not sel.present or sel.code <= 0
                    or sel.cost is None or not sel.legal):
                flags["shop_unverified"] = True
                errors.append(f"step[{i}]:shop_channel_unverified:slot={slot}")
        elif int(A_CHOOSE) <= a < int(A_CHOOSE) + int(N_CHOICE):
            slot = a - int(A_CHOOSE)
            sel = next((o for o in offers
                        if o.channel == CHANNEL_CHOICE and o.slot == slot), None)
            if not bool(view.mask[a]):
                # accepted 动作却不在 mask：真实映射错误
                flags["choice_unverified"] = True
                errors.append(f"step[{i}]:choice_channel_unverified:slot={slot}")
            elif sel is None or not sel.present or sel.code <= 0:
                # mask 合法但该选项未打包（引擎特殊选项）：诊断，不产出证据
                flags["choice_special_index_steps"] += 1
        # ── 资源守恒（C3）────────────────────────────────────────────
        if validate_gold and (int(A_BUY) <= a < int(A_BUY) + int(N_SHOP)
                              or a == int(A_UPGRADE)):
            gb = _as_float(raw.get("gold_before"))
            ga = _as_float(raw.get("gold_after"))
            cost = _as_float(raw.get("cost"))
            if gb is None or ga is None or cost is None:
                flags["gold_unverified"] = True
                errors.append(f"step[{i}]:gold_fields_missing")
            elif abs((gb - cost) - ga) > 1e-6:
                flags["gold_unverified"] = True
                errors.append(f"step[{i}]:gold_not_conserved:{gb}-{cost}!={ga}")
        owned |= set(_board_codes(view))
    total_steps = max(1, n_steps)
    partial = (float(flags["slot_inconsistent_steps"]) / float(total_steps)) > 0.01
    if partial:
        errors.append("partial:slot_inconsistent>1%")
    if flags["view_mismatch"]:
        errors.append("capture_view_mismatch")
    if flags["shop_unverified"]:
        errors.append("shop_channel_unverified")
    if flags["choice_unverified"]:
        errors.append("choice_channel_unverified")
    if flags["gold_unverified"]:
        errors.append("gold_unverified")
    if require_choice_present and flags["choice_present_steps"] <= 0:
        errors.append("choice_channel_unverified:no_choice_present")
    flags["unknown_codes"] = sorted(unknown)
    flags["ban_offer"] = sorted(banned)
    return {
        "ok": not errors,
        "errors": sorted(set(_reason_code(e) for e in errors)),
        "detail_errors": errors[:200],
        "codes": codes,
        "owned_codes": sorted(owned),
        "flags": flags,
        "n_steps": int(n_steps),
        "n_offer_steps": int(n_offer_steps),
        "partial": bool(partial),
    }


# ══════════════════════════════════════════════════════════════════════
# canonical / comp 结构 / 覆盖判定
# ══════════════════════════════════════════════════════════════════════
def _strip_golden(sid: str) -> str:
    low = sid.lower()
    for suf in ("_golden", "_gold", "_g"):
        if low.endswith(suf):
            return sid[: -len(suf)]
    if low.startswith("golden_"):
        return sid[len("golden_"):]
    return sid


class CardCatalog:
    """spec ``cards`` 映射（code -> 元数据）。纯内存，不做 I/O。"""

    def __init__(self, cards: Mapping[Any, Mapping[str, Any]]) -> None:
        self.cards: Dict[int, Dict[str, Any]] = {}
        for k, v in (cards or {}).items():
            try:
                code = int(k)
            except (TypeError, ValueError):
                continue
            self.cards[code] = dict(v or {})
        self.id_to_codes: Dict[str, List[int]] = {}
        for code, meta in self.cards.items():
            sid = str(meta.get("id", "") or "")
            if sid:
                self.id_to_codes.setdefault(sid, []).append(int(code))

    def id_of(self, code: Any) -> str:
        try:
            return str((self.cards.get(int(code)) or {}).get("id", "") or "")
        except (TypeError, ValueError):
            return ""

    def code_to_id(self) -> Dict[int, str]:
        return {int(c): str(m.get("id", "") or "")
                for c, m in self.cards.items() if str(m.get("id", "") or "")}

    def meta(self, code: Any) -> Dict[str, Any]:
        try:
            return dict(self.cards.get(int(code)) or {})
        except (TypeError, ValueError):
            return {}

    def canonical(self, code: Any) -> Tuple[str, int]:
        """golden/base 同实体去重键；未知 code 用 ``code:<n>``。"""
        try:
            c = int(code)
        except (TypeError, ValueError):
            return ("", 0)
        sid = self.id_of(c)
        if not sid:
            return (f"code:{c}", c)
        return (_strip_golden(sid), c)

    def canonical_key(self, code: Any) -> str:
        return self.canonical(code)[0]

    def canonical_rep(self, code: Any) -> int:
        return self.canonical(code)[1]

    def races_of(self, code: Any) -> List[str]:
        meta = self.meta(code)
        return [str(x) for x in (meta.get("races") or [])]

    def mech_of(self, code: Any) -> List[str]:
        meta = self.meta(code)
        return [str(x) for x in (meta.get("mech") or [])]


def normalize_code_map(evidence: Mapping[Any, Mapping[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """把 ``{code: evidence}`` 聚合成 ``{canonical_key: merged}``（跨 golden/base）。"""
    out: Dict[str, Dict[str, Any]] = {}
    for k, v in (evidence or {}).items():
        try:
            code = int(k)
        except (TypeError, ValueError):
            continue
        key = str(v.get("canonical", "") or f"code:{code}")
        item = out.get(key)
        if item is None:
            out[key] = {"level": int(v.get("level", 0)), "codes": [code],
                        "episodes": int(v.get("episodes", 0) or 0),
                        "executed": int(v.get("executed", 0) or 0),
                        "channels": list(v.get("channels") or [])}
            continue
        item["level"] = max(int(item["level"]), int(v.get("level", 0)))
        item["codes"].append(code)
        item["episodes"] = max(int(item["episodes"]),
                               int(v.get("episodes", 0) or 0))
        item["executed"] += int(v.get("executed", 0) or 0)
        for ch in (v.get("channels") or []):
            if ch not in item["channels"]:
                item["channels"].append(ch)
    return out


def comp_requirements(comp: Mapping[str, Any]) -> Dict[str, Any]:
    """Rk（keep−econ）/ Ra（amplifiers）/ Rl（loops.buy）/ lineup / plan。"""
    keep = set(int(x) for x in (comp.get("keep") or []))
    econ = set(int(x) for x in (comp.get("econ") or []))
    keep_core = keep - econ
    amps = set(int(x) for x in (comp.get("amplifiers") or []))
    loop_buy: set = set()
    for lp in comp.get("loops") or []:
        loop_buy |= set(int(x) for x in (lp.get("buy") or []))
    lineup = set(keep_core) | set(amps)
    plan = set(lineup) | set(loop_buy)
    return {"keep_core": keep_core, "amps": amps, "loop_buy": loop_buy,
            "lineup": lineup, "plan": plan,
            "beneficiary": dict(comp.get("beneficiary") or {})}


def _canon_set(codes: Iterable[int], catalog: Optional[CardCatalog]) -> Dict[str, int]:
    """canonical key -> 代表 code（同实体只留一个）。"""
    out: Dict[str, int] = {}
    for c in codes:
        if catalog is not None:
            key = catalog.canonical_key(c)
            rep = catalog.canonical_rep(c)
        else:
            key, rep = f"code:{int(c)}", int(c)
        if key and key not in out:
            out[key] = rep
    return out


def _beneficiary_state(req: Mapping[str, Any], observed_keys: set,
                       observed_codes: Sequence[int],
                       catalog: Optional[CardCatalog]) -> Dict[str, Any]:
    ben = dict(req.get("beneficiary") or {})
    kind = str(ben.get("kind", "") or "")
    val = str(ben.get("value", "") or "")
    need = int(ben.get("min_count", 0) or 0)
    hits: List[int] = []
    if kind == "race":
        for c in observed_codes:
            if catalog is not None and val in catalog.races_of(c):
                hits.append(int(c))
    elif kind == "mechanic":
        for c in observed_codes:
            if catalog is not None and val in catalog.mech_of(c):
                hits.append(int(c))
    elif kind == "card":
        if catalog is not None:
            target_codes = {c for c, m in catalog.cards.items()
                            if str(m.get("name", "")) == val}
            # spec 里 card 类 beneficiary 的 value 是**名字**；用元数据反查 code
            keep = set(int(x) for x in (req.get("keep_core") or []))
            named = {c for c in target_codes if c in keep}
            if not named:
                named = target_codes
            hits = [c for c in named if f"card:{c}" in observed_keys
                    or (catalog.canonical_key(c) in observed_keys)]
    n = len(set(hits))
    return {"kind": kind, "value": val, "min_count": int(need),
            "observed_count": int(n), "need": int(need),
            "ok": bool(need > 0 and n >= need), "codes": sorted(set(hits))}


def comp_coverage(
        comp: Mapping[str, Any], evidence: Mapping[Any, Mapping[str, Any]], *,
        comp_id: str = "",
        catalog: Optional[CardCatalog] = None,
        observed_codes: Sequence[int] = (),
        channels_verified: bool = True, encoding_verified: bool = True,
        ban_clean: bool = True, gold_verified: bool = True,
        tier_of: Optional[Mapping[int, int]] = None,
        pool_ok: Optional[Mapping[int, bool]] = None,
        banned_ids: Sequence[str] = (),
        min_episodes_required: int = 1,
        override: bool = False, override_reason: str = "") -> Dict[str, Any]:
    """单套 comp 的 coverage 判定（design §4.2；用户口径：必需卡都出现过即 feasible）。

    ``evidence`` 是**跨 episode 的并集**：``{code: {level, episodes, executed,
    channels}}``（``episodes`` = 该卡 level>=2 的独立局数）。
    """
    req = comp_requirements(comp)
    lineup = _canon_set(req["lineup"], catalog)
    core = _canon_set(req["keep_core"], catalog)
    plan = _canon_set(req["plan"], catalog)
    obs_keys = set((evidence or {}).keys())
    obs_codes = [int(c) for c in (observed_codes or [])]
    # 只要 level>=2 才算覆盖（evidence 里由脚本预过滤；这里再兜一层）
    covered_keys = {k for k, v in (evidence or {}).items()
                    if int(v.get("level", 0)) >= MIN_COVERAGE_LEVEL}
    ben = _beneficiary_state(req, covered_keys, obs_codes, catalog)

    def _episodes_of(key: str) -> int:
        v = (evidence or {}).get(key) or {}
        return int(v.get("episodes", 0) or 0)

    core_hit = [k for k in core if k in covered_keys]
    lineup_hit = [k for k in lineup if k in covered_keys]
    plan_hit = [k for k in plan if k in covered_keys]
    missing = [{"code": int(lineup[k]),
                "id": (catalog.id_of(lineup[k]) if catalog else ""),
                "name": str(((catalog.meta(lineup[k]) if catalog else {}) or {}).get("name", "")),
                "tier": (int(tier_of.get(int(lineup[k]), 0) or 0)
                         if tier_of is not None else None),
                "channels": list(((evidence or {}).get(k) or {}).get("channels") or []),
                "reason": "never_observed_selectable"}
               for k in sorted(lineup) if k not in covered_keys]
    missing_plan = [int(plan[k]) for k in sorted(plan) if k not in covered_keys]
    min_ep = (min(_episodes_of(k) for k in lineup_hit)
              if lineup_hit else 0)
    core_cov = (float(len(core_hit)) / float(len(core))) if core else 1.0
    lineup_cov = (float(len(lineup_hit)) / float(len(lineup))) if lineup else 1.0
    plan_cov = (float(len(plan_hit)) / float(len(plan))) if plan else 1.0

    # ── spec_blocker：池里没有 / 被 ban / catalog 缺失 ──────────────
    blockers: List[Dict[str, Any]] = []
    ban_set = {str(b) for b in banned_ids if str(b).strip()}
    for c in sorted(req["lineup"]):
        if catalog is not None and int(c) not in catalog.cards:
            blockers.append({"code": int(c), "reason": "not_in_catalog"})
            continue
        cid = catalog.id_of(c) if catalog is not None else ""
        if ban_set and cid and cid in ban_set:
            blockers.append({"code": int(c), "reason": "banned", "id": cid})
        if pool_ok is not None and not bool(pool_ok.get(int(c), True)):
            blockers.append({"code": int(c), "reason": "not_in_pool"})
    spec_blocker = bool(blockers)
    spans_verified = bool(channels_verified and gold_verified and encoding_verified)
    reason = ""
    if spec_blocker:
        status = "spec_blocker"
    elif (lineup_cov >= 1.0 and min_ep >= int(min_episodes_required)
          and ben["ok"] and spans_verified and bool(ban_clean)):
        status = "feasible"
    elif (lineup_cov >= 1.0 and min_ep >= int(min_episodes_required)
          and spans_verified and bool(ban_clean)):
        # 卡齐但 beneficiary 候选不足：仍不进训练，如实标注（不用池里存在替代）
        status = "needs_offer_capture"
        reason = "beneficiary_candidates_not_observed"
    else:
        status = "needs_offer_capture"
    if override and status == "needs_offer_capture":
        status = "feasible_override"
    return {
        "comp": str(comp_id or comp.get("id", "") or ""),
        "name": str(comp.get("name", "") or ""),
        "grade": str(comp.get("grade", "") or ""),
        "required": {
            "keep_core": sorted(int(x) for x in req["keep_core"]),
            "amplifiers": sorted(int(x) for x in req["amps"]),
            "loop_buy": sorted(int(x) for x in req["loop_buy"]),
            "lineup": sorted(int(x) for x in req["lineup"]),
            "plan": sorted(int(x) for x in req["plan"]),
            "beneficiary": req["beneficiary"],
        },
        "coverage_core": round(float(core_cov), 6),
        "coverage_lineup": round(float(lineup_cov), 6),
        "coverage_plan": round(float(plan_cov), 6),
        "coverage_lower_bound": True,
        "missing_required": missing,
        "missing_plan_codes": [int(x) for x in missing_plan],
        "min_episodes_required_card": int(min_ep),
        "beneficiary": ben,
        "channels_verified": bool(channels_verified),
        "gold_verified": bool(gold_verified),
        "encoding_verified": bool(encoding_verified),
        "ban_clean": bool(ban_clean),
        "spec_blocker": bool(spec_blocker),
        "spec_blockers": blockers,
        "coverage_status": status,
        "needs_offer_capture_reason": reason,
        "override": bool(override),
        "override_reason": str(override_reason or ""),
        # 与既有状态机对接（旧字符串只认 replay_ready / feasible_seed / needs_capture）
        "candidate_status": ("feasible_seed" if status.startswith("feasible")
                             else "needs_capture"),
    }


def score_v2(*, n_executed_target: int, n_episodes_with_offer: int,
             n_train: int, n_episodes_with_owned: int, mean_core_tier: float,
             n_core: int, grade: str) -> Tuple[float, Dict[str, float]]:
    """design §4.5 的 ``score_v2``（只对 feasible 排序；同分另用 tier/id 破）。"""
    a = min(1.0, float(max(0, n_executed_target)) / 50.0)
    b = (min(1.0, float(max(0, n_episodes_with_offer)) / float(max(1, n_train)))
         if n_train else 0.0)
    c = min(1.0, float(max(0, n_episodes_with_owned)) / 40.0)
    d = 1.0 - (float(mean_core_tier) / 6.0 if n_core else 0.0)
    e = 1.0 - min(1.0, float(n_core) / 7.0)
    f = {"S": 1.0, "A": 0.7, "B": 0.4}.get(str(grade or "").upper(), 0.2)
    parts = {"A": a, "B": b, "C": c, "D": d, "E": e, "F": f}
    score = (0.30 * a + 0.20 * b + 0.20 * c + 0.15 * d + 0.10 * e + 0.05 * f)
    return round(float(score), 6), parts
