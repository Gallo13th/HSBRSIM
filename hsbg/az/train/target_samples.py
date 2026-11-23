"""B15 V2：目标条件 replay 样本（target-conditioned，不伪造 action/mask/state）。

设计依据：docs/_history/B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM_V2.md §5。用户 2026-11-17
口径：**没有完整成功局也可以做 replay** —— 只要求目标卡在历史观测里出现过，
然后用真实决策点构造两类监督：

- ``executed``：标签就是**记录动作**（``step.action``），绝不改成「应该买的动作」；
- ``preference``：同一真实状态下的成对偏好（目标动作 ≻ 记录动作），单独损失、
  单独限额（batch ≤15%），**不得**混进 ``replay_bc_loss``。

五类样本（全部来自真实 step，不新增状态）::

    offer_take   目标卡可选且记录动作正是该槽位 Buy/Choose  -> executed（直接 BC）
    offer_prefer 目标卡可选且可负担，记录动作是别的合法动作 -> preference（成对）
    owned_hold   目标卡在 board 上且本步没卖它             -> executed（低权重）
    lineup_frame turn>=12 且 board 目标核心 >=2            -> executed（中权重+aux）
    econ_general 其余 clean/accepted step                  -> executed（低权重防漂移）

不可伪造边界（实现逐条断言）：

- features/cards/mask 只复制真实 step 的引用，任何一位都不改；
- ``pre_state_hash`` 必须存在；``step_sha256`` 由原始 step JSON 计算，装载时可比对；
- preference 两侧动作都必须在同一真实 mask 内、且互不相同；
- 缺证据（无 hash / 质量不全 / 非法维度）的 step 直接丢弃并计入诊断。
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from hsbg.env.action_space_std import (
    A_BUY,
    A_CHOOSE,
    A_END,
    A_SELL,
    N_ACTIONS,
    N_SHOP,
)
from hsbg.env.obs_std import OBS_CARDS, OBS_FLOATS
from hsbg.az.train.observed_offers import (
    CHANNEL_CHOICE,
    CHANNEL_SHOP,
    LEVEL_AFFORDABLE,
    LEVEL_EXECUTED,
    LEVEL_SELECTABLE,
    CardCatalog,
    comp_requirements,
    evidence_level,
    extract_slot_offers,
    parse_step,
)

__all__ = [
    "DEFAULT_MAX_GENERAL",
    "DEFAULT_MAX_PREFER",
    "DIGEST_FIELDS",
    "EXECUTED_KINDS",
    "KIND_ECON_GENERAL",
    "KIND_LINEUP_FRAME",
    "KIND_OFFER_PREFER",
    "KIND_OFFER_TAKE",
    "KIND_OWNED_HOLD",
    "SAMPLE_KINDS",
    "SAMPLE_SCHEMA",
    "TARGET_PROVENANCE_FIELDS",
    "TargetSampleDataset",
    "TargetSampleSampler",
    "array_sha256",
    "build_comp_samples",
    "build_episode_samples",
    "build_step_digest",
    "episode_balanced_weights",
    "pack_samples",
    "preference_loss",
    "sample_id",
    "sample_weight",
    "step_sha256",
]

SAMPLE_SCHEMA = "hsbg.comp_target_sample.v1"
TARGET_PROVENANCE_FIELDS = ("build_number", "rules_hash", "catalog_hash",
                            "layout_hash", "ban_ids", "extractor_version")

KIND_OFFER_TAKE = "offer_take"
KIND_OFFER_PREFER = "offer_prefer"
KIND_OWNED_HOLD = "owned_hold"
KIND_LINEUP_FRAME = "lineup_frame"
KIND_ECON_GENERAL = "econ_general"
SAMPLE_KINDS = (KIND_OFFER_TAKE, KIND_OFFER_PREFER, KIND_OWNED_HOLD,
                KIND_LINEUP_FRAME, KIND_ECON_GENERAL)
EXECUTED_KINDS = (KIND_OFFER_TAKE, KIND_OWNED_HOLD, KIND_LINEUP_FRAME,
                  KIND_ECON_GENERAL)
LABEL_EXECUTED = "executed"
LABEL_PREFERENCE = "preference"

#: design §5.5：kind 权重
W_KIND = {KIND_OFFER_TAKE: 1.0, KIND_LINEUP_FRAME: 0.9,
          KIND_OWNED_HOLD: 0.4, KIND_OFFER_PREFER: 0.25,
          KIND_ECON_GENERAL: 0.15}
#: batch 混合硬约束（design §5.5）：preference <=15%、general <=30%
MAX_PREFERENCE_FRAC = 0.15
MAX_GENERAL_FRAC = 0.30

DEFAULT_MAX_PREFER = 32
DEFAULT_MAX_GENERAL = 8


def step_sha256(step: Mapping[str, Any]) -> str:
    """原始 step JSON 的稳定 sha（装载/审计时比对，防篡改）。"""
    raw = json.dumps(step, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


#: 构建期 digest 侧车必须携带的溯源字段（B15 V6 F3：源 action / mask / step sha）。
#: 缺任意一项即视为旧侧车，loader fail-closed 拒绝，不做兼容放宽。
DIGEST_FIELDS = (
    "episode_id", "step_id", "step_sha256", "pre_state_hash",
    "source_sha256", "replay_sha256", "source_action",
    "mask_sha256", "features_sha256", "cards_sha256",
)


def array_sha256(arr: Any) -> str:
    """数组内容的稳定 sha（C 顺序、无 pickle、跨进程一致）。"""
    a = np.ascontiguousarray(np.asarray(arr))
    return hashlib.sha256(a.tobytes(order="C")).hexdigest()


def sample_id(*, episode_id: Any, step_id: Any, kind: str, comp: str) -> str:
    raw = f"{episode_id}|{step_id}|{kind}|{comp}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def sample_weight(kind: str, *, n_target_offer_steps: int, turn: int) -> float:
    """``w = w_kind × w_rarity × w_turn``（design §5.5；episode 均衡在外部做）。"""
    if kind not in W_KIND:
        raise ValueError(f"未知样本类型 {kind!r}")
    rarity = 1.0 / math.sqrt(1.0 + max(0, int(n_target_offer_steps)))
    rarity = max(0.45, min(1.0, float(rarity)))
    turn_w = max(0.6, min(1.0, float(int(turn)) / 8.0))
    return float(W_KIND[kind] * rarity * turn_w)


def _board_codes(view: Any) -> List[int]:
    vals = (view.pre_visible or {}).get("board") or []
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


def _sell_slot_code(view: Any) -> Optional[int]:
    a = int(view.action)
    if int(A_SELL) <= a < int(A_SELL) + 7:
        board = _board_codes(view)
        idx = a - int(A_SELL)
        if 0 <= idx < len(board):
            return int(board[idx])
    return None


def _quality(episode_meta: Mapping[str, Any]) -> Dict[str, bool]:
    return {
        "engine_verified": bool(episode_meta.get("engine_verified", False)),
        "clean": bool(episode_meta.get("clean_verified", False)),
        "ban_clean": bool(episode_meta.get("ban_clean", True)),
    }


def build_episode_samples(
        steps: Sequence[Any], comp: Mapping[str, Any], catalog: CardCatalog, *,
        comp_id: str, episode_meta: Mapping[str, Any],
        provenance: Mapping[str, Any], require_hash: bool = True,
        require_quality: bool = True, max_prefer: int = DEFAULT_MAX_PREFER,
        max_general: int = DEFAULT_MAX_GENERAL) -> Dict[str, Any]:
    """把一条真实 episode 切成目标条件样本（一 step 至多一个正样本）。"""
    req = comp_requirements(comp)
    lineup_keys = {catalog.canonical_key(int(c)) for c in req["lineup"]}
    core_keys = {catalog.canonical_key(int(c)) for c in req["keep_core"]}
    lineup_codes = set(int(x) for x in req["lineup"])
    quality = _quality(episode_meta)
    quality_ok = bool(all(quality.values())) if require_quality else True
    source_path = str(episode_meta.get("source_path", "") or "")
    source_sha = str(episode_meta.get("source_sha256", "") or "")
    ep_id = str(episode_meta.get("episode_id", "") or "")
    group_id = str(episode_meta.get("group_id", "") or "")
    split = str(episode_meta.get("split", "train") or "train")
    diag = {"steps": 0, "bad_step": 0, "missing_hash": 0,
            "low_quality": 0, "offers_unaffordable": 0, "offers_board_full": 0,
            "offers_missed_endturn": 0, "sell_target": 0, "by_kind": {},
            "n_target_offer_steps": 0}
    if not quality_ok:
        diag["low_quality"] = 1
        return {"samples": [], "diag": diag}

    # ── pass 1：目标机会步数（rarity 权重需要）──────────────────────
    parsed: List[Any] = []
    for i, raw in enumerate(steps or []):
        view = parse_step(raw, index=i)
        diag["steps"] += 1
        if not view.ok:
            diag["bad_step"] += 1
            continue
        if require_hash and not view.pre_state_hash:
            diag["missing_hash"] += 1
            continue
        parsed.append((raw, view))
        offers, _ = extract_slot_offers(view)
        if _target_offers(offers, lineup_keys, catalog, view.gold):
            diag["n_target_offer_steps"] += 1

    samples: List[Dict[str, Any]] = []
    n_prefer = 0
    n_general = 0
    for raw, view in parsed:
        offers, _ = extract_slot_offers(view)
        target_any = [o for o in offers if o.present and int(o.code) > 0
                      and catalog.canonical_key(o.code) in lineup_keys]
        target_offers = _target_offers(offers, lineup_keys, catalog, view.gold)
        unaffordable_offers = [
            o for o in target_any
            if o.legal and o.channel == CHANNEL_SHOP
            and not _affordable(o, view.gold)]
        board_full_offers = [o for o in target_any if not o.legal]
        board = _board_codes(view)
        board_hits = [c for c in board if catalog.canonical_key(c) in lineup_keys]
        core_hits = [c for c in board if catalog.canonical_key(c) in core_keys]
        action = int(view.action)
        sell_code = _sell_slot_code(view)
        sell_target = bool(sell_code is not None
                           and catalog.canonical_key(sell_code) in lineup_keys)
        target_exec = [o for o in target_offers
                       if int(action) == int(o.action)
                       and bool(view.mask[int(action)])]
        affordable = [o for o in target_offers
                      if _affordable(o, view.gold)]
        # ── 诊断（负集合，不进任何正向损失）────────────────────────────
        if unaffordable_offers:
            diag["offers_unaffordable"] += 1
        if board_full_offers:
            diag["offers_board_full"] += 1
        if sell_target:
            diag["sell_target"] += 1
        if target_any and action == int(A_END):
            diag["offers_missed_endturn"] += 1
            continue
        if sell_target:
            continue
        # 目标卡 present 但不可选/买不起：只做诊断，不产出任何正样本
        if target_any and not target_offers:
            continue
        if target_any and not affordable and not target_exec:
            continue
        kind: Optional[str] = None
        chosen = None
        if target_exec:
            kind = KIND_OFFER_TAKE
            chosen = target_exec[0]
        elif affordable and action != int(A_END) and bool(view.mask[action]):
            # 记录动作必须是另一条**真实合法**动作（同一步、同一 mask）
            if all(action != int(o.action) for o in affordable):
                kind = KIND_OFFER_PREFER
                chosen = affordable[0]
        elif int(view.turn) >= 12 and len(core_hits) >= 2:
            # frame 比 hold 更有信息量（0.9 vs 0.4），优先分类
            kind = KIND_LINEUP_FRAME
        elif board_hits:
            kind = KIND_OWNED_HOLD
        else:
            kind = KIND_ECON_GENERAL
        if kind == KIND_OFFER_PREFER and n_prefer >= int(max_prefer):
            kind = KIND_OWNED_HOLD if board_hits else KIND_ECON_GENERAL
        if kind == KIND_ECON_GENERAL and n_general >= int(max_general):
            continue
        target_hits = sorted({int(o.code) for o in target_offers}
                             | {int(c) for c in board_hits})
        base = {
            "sample_id": sample_id(episode_id=ep_id, step_id=view.step_id,
                                   kind=kind, comp=str(comp_id)),
            "schema": SAMPLE_SCHEMA,
            "comp": str(comp_id),
            "kind": kind,
            "episode_id": ep_id,
            "step_id": view.step_id,
            "group_id": group_id,
            "split": split,
            "source_path": source_path,
            "source_sha256": source_sha,
            "step_sha256": step_sha256(raw),
            "pre_state_hash": str(view.pre_state_hash),
            "label_action": int(action),
            "label_kind": (LABEL_PREFERENCE if kind == KIND_OFFER_PREFER
                           else LABEL_EXECUTED),
            "target_hits": target_hits,
            "turn": int(view.turn),
            "phase": str(raw.get("phase", "") or ""),
            "weight": float(sample_weight(
                kind, n_target_offer_steps=diag["n_target_offer_steps"],
                turn=int(view.turn))),
            "quality": dict(quality),
            "provenance": {k: provenance.get(k) for k in TARGET_PROVENANCE_FIELDS},
        }
        if kind == KIND_OFFER_PREFER:
            base.update({
                "preferred_action": int(chosen.action),
                "dispreferred_action": int(action),
                "margin": 0.5,
                "target_code": int(chosen.code),
                "target_slot": int(chosen.slot),
                "channel": str(chosen.channel),
                "cost": (None if chosen.cost is None else float(chosen.cost)),
                "gold": (None if view.gold is None else float(view.gold)),
            })
            n_prefer += 1
        elif kind == KIND_OFFER_TAKE:
            base.update({
                "target_code": int(chosen.code),
                "target_slot": int(chosen.slot),
                "channel": str(chosen.channel),
                "cost": (None if chosen.cost is None else float(chosen.cost)),
                "gold": (None if view.gold is None else float(view.gold)),
            })
        if kind == KIND_ECON_GENERAL:
            n_general += 1
        diag["by_kind"][kind] = int(diag["by_kind"].get(kind, 0)) + 1
        base["_features"] = view.features
        base["_cards"] = view.cards.astype(np.int16)
        base["_mask"] = view.mask.astype(np.uint8)
        samples.append(base)
    return {"samples": samples, "diag": diag}


def _target_offers(offers: Sequence[Any], lineup_keys: set,
                   catalog: CardCatalog, gold: Optional[float]) -> List[Any]:
    out: List[Any] = []
    for o in offers:
        if not o.present or int(o.code) <= 0:
            continue
        if catalog.canonical_key(o.code) not in lineup_keys:
            continue
        if evidence_level(o, gold=gold) < LEVEL_SELECTABLE:
            continue
        out.append(o)
    return out


def _affordable(offer: Any, gold: Optional[float]) -> bool:
    if offer.channel == CHANNEL_CHOICE:
        return True
    if gold is None or offer.cost is None:
        return False
    return float(offer.cost) <= float(gold) + 1e-9


def build_comp_samples(
        episodes: Iterable[Mapping[str, Any]], comp: Mapping[str, Any],
        catalog: CardCatalog, *, comp_id: str,
        provenance: Mapping[str, Any],
        max_prefer: int = DEFAULT_MAX_PREFER,
        max_general: int = DEFAULT_MAX_GENERAL,
        require_hash: bool = True, require_quality: bool = True,
        split: str = "train", quiet: bool = False) -> Dict[str, Any]:
    """跨 episode 汇总某个 comp 的目标条件样本（只读真实 step）。"""
    samples: List[Dict[str, Any]] = []
    diag = {"episodes": 0, "episodes_with_samples": 0, "by_kind": {},
            "offers_unaffordable": 0, "offers_board_full": 0,
            "offers_missed_endturn": 0, "sell_target": 0,
            "missing_hash": 0, "bad_step": 0, "low_quality": 0}
    for ep in episodes:
        ep_split = str(ep.get("split", "train") or "train")
        if split and ep_split != str(split):
            continue
        diag["episodes"] += 1
        meta = {
            "episode_id": str(ep.get("episode_id", "") or ""),
            "group_id": str(ep.get("group_id", "") or ""),
            "split": ep_split,
            "source_path": str((ep.get("source") or {}).get("path", "") or ""),
            "source_sha256": str((ep.get("source") or {}).get("sha256", "") or ""),
            "engine_verified": bool(ep.get("engine_verified", False)),
            "clean_verified": bool(ep.get("clean_verified", False)),
            "ban_clean": bool(ep.get("ban_clean", True)),
        }
        res = build_episode_samples(
            ep.get("steps") or [], comp, catalog, comp_id=str(comp_id),
            episode_meta=meta, provenance=provenance,
            require_hash=require_hash, require_quality=require_quality,
            max_prefer=max_prefer, max_general=max_general)
        if res["samples"]:
            diag["episodes_with_samples"] += 1
        samples.extend(res["samples"])
        for k in ("missing_hash", "bad_step", "low_quality",
                  "offers_unaffordable", "offers_board_full",
                  "offers_missed_endturn", "sell_target"):
            diag[k] = int(diag.get(k, 0)) + int(res["diag"].get(k, 0) or 0)
        for k, v in (res["diag"].get("by_kind") or {}).items():
            diag["by_kind"][k] = int(diag["by_kind"].get(k, 0)) + int(v)
        if not quiet and diag["episodes"] % 50 == 0:
            print(f"[samples] comp={comp_id} episodes={diag['episodes']} "
                  f"samples={len(samples)}", flush=True)
    stats = sample_stats(samples)
    return {"samples": samples, "diag": diag, "stats": stats}


def sample_stats(samples: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    by_kind: Dict[str, int] = {}
    by_episode: Dict[str, int] = {}
    for s in samples:
        by_kind[str(s["kind"])] = by_kind.get(str(s["kind"]), 0) + 1
        eid = str(s.get("episode_id", ""))
        by_episode[eid] = by_episode.get(eid, 0) + 1
    n_pref = by_kind.get(KIND_OFFER_PREFER, 0)
    n_total = len(samples)
    return {
        "n_samples_total": int(n_total),
        "n_executed": int(n_total - n_pref),
        "n_preference": int(n_pref),
        "n_offer_take": int(by_kind.get(KIND_OFFER_TAKE, 0)),
        "n_lineup_frame": int(by_kind.get(KIND_LINEUP_FRAME, 0)),
        "n_owned_hold": int(by_kind.get(KIND_OWNED_HOLD, 0)),
        "n_econ_general": int(by_kind.get(KIND_ECON_GENERAL, 0)),
        "n_episodes_with_target_offer": int(len(by_episode)),
        "by_kind": dict(sorted(by_kind.items())),
    }


def episode_balanced_weights(samples: Sequence[Mapping[str, Any]]) -> np.ndarray:
    """每局总权重相等（沿用 comp_replay.sample_weights 的 episode 均衡语义）。"""
    n = len(samples)
    if n == 0:
        return np.zeros(0, dtype=np.float64)
    per_ep: Dict[str, float] = {}
    for s in samples:
        per_ep[str(s.get("episode_id", ""))] = 0.0
    base = np.asarray([float(s.get("weight", 0.0) or 0.0) for s in samples],
                      dtype=np.float64)
    for i, s in enumerate(samples):
        per_ep[str(s.get("episode_id", ""))] += base[i]
    out = np.zeros(n, dtype=np.float64)
    for i, s in enumerate(samples):
        tot = per_ep[str(s.get("episode_id", ""))]
        out[i] = (base[i] / tot) if tot > 0 else 0.0
    out = out / max(1, len(per_ep))
    ssum = float(out.sum())
    return out / ssum if ssum > 0 else np.ones(n) / n


def pack_samples(samples: Sequence[Mapping[str, Any]]) -> Tuple[List[Dict[str, Any]],
                                                                 Dict[str, np.ndarray]]:
    """拆成 (索引, 压缩数组)；索引保留全部标签与溯源，数组只存观测。"""
    if not samples:
        return [], {"features": np.zeros((0, OBS_FLOATS), np.float16),
                    "cards": np.zeros((0, OBS_CARDS), np.int16),
                    "masks": np.zeros((0, N_ACTIONS), np.uint8)}
    feats: List[np.ndarray] = []
    cards: List[np.ndarray] = []
    masks: List[np.ndarray] = []
    index: List[Dict[str, Any]] = []
    for row, s in enumerate(samples):
        feats.append(np.asarray(s["_features"], dtype=np.float16).reshape(-1))
        cards.append(np.asarray(s["_cards"], dtype=np.int16).reshape(-1))
        masks.append(np.asarray(s["_mask"], dtype=np.uint8).reshape(-1))
        idx = {k: v for k, v in s.items() if not str(k).startswith("_")}
        idx["shard_row"] = int(row)
        index.append(idx)
    return index, {"features": np.stack(feats).astype(np.float16),
                   "cards": np.stack(cards).astype(np.int16),
                   "masks": np.stack(masks).astype(np.uint8)}


def build_step_digest(index: Sequence[Mapping[str, Any]],
                      arrays: Mapping[str, np.ndarray], *,
                      replay_sha256: str = "") -> List[Dict[str, Any]]:
    """构建 ``samples_steps.jsonl`` 侧车：每 step 写入**源 action + 数组 sha**。

    B15 V6 F3：只写 step_sha/pre_state_hash 无法证明 executed 标签等于源 action。
    这里把构建期真实 action、源 replay sha、mask/features/cards sha 一并写入；
    loader 会逐条重算比对，拒绝「同 mask 内换成另一个合法动作」的错标。
    """
    masks = np.asarray(arrays["masks"])
    feats = np.asarray(arrays["features"])
    cards = np.asarray(arrays["cards"])
    out: List[Dict[str, Any]] = []
    for row in index:
        idx = int(row["shard_row"])
        label = str(row.get("label_kind", ""))
        source_action = (int(row.get("dispreferred_action", -1))
                         if label == LABEL_PREFERENCE
                         else int(row.get("label_action", -1)))
        d: Dict[str, Any] = {
            "episode_id": row.get("episode_id"),
            "step_id": row.get("step_id"),
            "step_sha256": str(row.get("step_sha256", "") or ""),
            "pre_state_hash": str(row.get("pre_state_hash", "") or ""),
            "source_sha256": str(row.get("source_sha256", "") or ""),
            "replay_sha256": str(replay_sha256 or ""),
            "source_action": int(source_action),
            "mask_sha256": array_sha256(np.asarray(masks[idx], dtype=bool)),
            "features_sha256": array_sha256(
                np.asarray(feats[idx], dtype=np.float32)),
            "cards_sha256": array_sha256(
                np.asarray(cards[idx], dtype=np.int64)),
        }
        if label == LABEL_PREFERENCE:
            d["preferred_action"] = int(row.get("preferred_action", -1))
        for k in ("target_code", "target_slot", "channel"):
            if k in row:
                d[k] = row[k]
        out.append(d)
    return out


# ══════════════════════════════════════════════════════════════════════
# 采样器：active 50% / mastered 30% / general 20%；preference ≤15%、general ≤30%
# ══════════════════════════════════════════════════════════════════════
class TargetSampleSampler:
    """按设计 §5.5 做 batch 混合与硬配额。

    - 桶：active comp 50% / mastered 30% / 通用 20%；缺桶的配额按既有规则给
      general（general 也缺则全给 active），**不拿别的 comp 冒充 active**。
    - active 桶内：take 20% / frame 10% / hold 5% / prefer 10% / general 5%；
      某类为 0（例如 ``lineup_frame``）时自动把该配额并入 general，并受
      general ≤30% 硬约束（超出部分回填 executed 类）。
    - 硬约束：整个 batch 的 preference ≤15%、``econ_general`` ≤30%。

    ``plan()`` 只算配额（确定性，纯函数），``sample()`` 才用 RNG 抽行。
    ``executed`` 与 ``preference`` 分开返回，preference 永不进硬 CE。
    """

    def __init__(self, *, active_frac: float = 0.50, mastered_frac: float = 0.30,
                 general_frac: float = 0.20,
                 max_preference_frac: float = MAX_PREFERENCE_FRAC,
                 max_general_frac: float = MAX_GENERAL_FRAC,
                 kind_fracs: Optional[Mapping[str, float]] = None) -> None:
        s = float(active_frac) + float(mastered_frac) + float(general_frac)
        if not (0.999 < s < 1.001):
            raise ValueError("active/mastered/general 比例之和必须为 1")
        self.active_frac = float(active_frac)
        self.mastered_frac = float(mastered_frac)
        self.general_frac = float(general_frac)
        kf = {KIND_OFFER_TAKE: 0.20, KIND_LINEUP_FRAME: 0.10,
              KIND_OWNED_HOLD: 0.05, KIND_OFFER_PREFER: 0.10,
              KIND_ECON_GENERAL: 0.05}
        if kind_fracs is not None:
            kf = {str(k): float(v) for k, v in kind_fracs.items()}
        if abs(sum(kf.values()) - float(active_frac)) > 1e-6:
            raise ValueError("active 桶内 kind 份额之和必须等于 active_frac")
        self.kind_fracs = kf
        self.max_preference_frac = float(max_preference_frac)
        self.max_general_frac = float(max_general_frac)

    # ── 桶 ────────────────────────────────────────────────────────────
    def bucket_of(self, row: Mapping[str, Any], active_comp: str,
                  mastered: Sequence[str]) -> str:
        comp = str(row.get("comp", "") or "")
        if active_comp and comp == str(active_comp):
            return "active"
        if comp and comp in {str(x) for x in mastered}:
            return "mastered"
        return "general"

    def _bucket_alloc(self, n: int, counts: Mapping[str, int]) -> Dict[str, int]:
        quotas = {"active": self.active_frac, "mastered": self.mastered_frac,
                  "general": self.general_frac}
        avail = dict(quotas)
        moved = 0.0
        for k in ("active", "mastered"):
            if int(counts.get(k, 0)) <= 0:
                moved += avail[k]
                avail[k] = 0.0
        if int(counts.get("general", 0)) <= 0:
            moved += avail["general"]
            avail["general"] = 0.0
        if moved > 0.0:
            if int(counts.get("general", 0)) > 0:
                avail["general"] += moved
            elif avail.get("active", 0.0) > 0.0:
                avail["active"] += moved
        avail = {k: v for k, v in avail.items() if v > 0.0}
        if not avail:
            return {}
        total = sum(avail.values())
        alloc = {k: int(round(n * v / total)) for k, v in avail.items()}
        while sum(alloc.values()) < n:
            k = max(avail, key=lambda x: counts.get(x, 0))
            alloc[k] += 1
        while sum(alloc.values()) > n:
            k = max(alloc, key=lambda x: alloc[x])
            alloc[k] = max(0, alloc[k] - 1)
        return {k: v for k, v in alloc.items() if v > 0}

    @staticmethod
    def _kind_counts(rows: Sequence[Mapping[str, Any]]) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for r in rows:
            k = str(r.get("kind", ""))
            out[k] = out.get(k, 0) + 1
        return out

    def plan(self, rows: Sequence[Mapping[str, Any]], batch_size: int, *,
             active_comp: str = "", mastered: Sequence[str] = ()
             ) -> Dict[str, int]:
        """返回**每类样本的目标条数**（确定性；总和不超 batch_size）。"""
        n = min(int(batch_size), len(rows))
        if n <= 0:
            return {}
        by_bucket: Dict[str, List[Mapping[str, Any]]] = {
            "active": [], "mastered": [], "general": []}
        for r in rows:
            by_bucket[self.bucket_of(r, active_comp, mastered)].append(r)
        counts = {k: len(v) for k, v in by_bucket.items()}
        balloc = self._bucket_alloc(n, counts)
        # 每桶按 kind 期望值分配
        desired: Dict[str, float] = {}
        for bucket, bn in balloc.items():
            pool = self._kind_counts(by_bucket[bucket])
            if bucket == "active":
                for k, f in self.kind_fracs.items():
                    desired[k] = desired.get(k, 0.0) + float(n) * float(f)
            else:
                # mastered / general：按 w_kind × 可用条数分配
                weights = {k: float(W_KIND.get(k, 0.1)) * float(c)
                           for k, c in pool.items()}
                tot = sum(weights.values())
                if tot <= 0.0:
                    continue
                for k, w in weights.items():
                    desired[k] = desired.get(k, 0.0) + float(bn) * w / tot
        alloc = {k: int(round(v)) for k, v in desired.items() if v > 0.0}
        if not alloc:
            return {}
        # 缺失 kind 的配额 -> econ_general（受 30% 上限）
        present = self._kind_counts(rows)
        for k in list(alloc):
            if int(present.get(k, 0)) <= 0:
                alloc[KIND_ECON_GENERAL] = (alloc.get(KIND_ECON_GENERAL, 0)
                                            + alloc.pop(k))
        cap_pref = int(math.floor(float(n) * float(self.max_preference_frac)))
        cap_gen = int(math.floor(float(n) * float(self.max_general_frac)))
        overflow = 0
        for k, cap in ((KIND_OFFER_PREFER, cap_pref),
                       (KIND_ECON_GENERAL, cap_gen)):
            if alloc.get(k, 0) > cap:
                overflow += int(alloc[k]) - int(cap)
                alloc[k] = int(cap)
        # 配额取整误差 / 溢出：优先补 executed 类（take>hold>frame），再补任意可用
        order = [KIND_OFFER_TAKE, KIND_OWNED_HOLD, KIND_LINEUP_FRAME,
                 KIND_ECON_GENERAL, KIND_OFFER_PREFER]
        def _fill(delta: int) -> None:
            nonlocal overflow
            while delta > 0:
                added = 0
                for k in order:
                    if int(present.get(k, 0)) <= 0:
                        continue
                    cap = (cap_pref if k == KIND_OFFER_PREFER
                           else cap_gen if k == KIND_ECON_GENERAL else n)
                    if alloc.get(k, 0) < cap:
                        alloc[k] = int(alloc.get(k, 0)) + 1
                        delta -= 1
                        added += 1
                        if delta <= 0:
                            break
                if added == 0:
                    break
            overflow = 0
        _fill(int(n) - int(sum(alloc.values())))
        if int(sum(alloc.values())) > n:
            drop = int(sum(alloc.values())) - n
            for k in reversed(order):
                take = min(drop, int(alloc.get(k, 0)))
                alloc[k] = int(alloc.get(k, 0)) - take
                drop -= take
                if drop <= 0:
                    break
        return {k: int(v) for k, v in alloc.items() if v > 0}

    def sample(self, rows: Sequence[Mapping[str, Any]],
               rng: np.random.Generator, batch_size: int, *,
               active_comp: str = "", mastered: Sequence[str] = ()
               ) -> Dict[str, np.ndarray]:
        """抽一个 batch：``executed`` / ``preference`` 分开返回（行下标）。"""
        alloc = self.plan(rows, batch_size, active_comp=active_comp,
                          mastered=mastered)
        if not alloc:
            return {"executed": np.zeros(0, dtype=np.int64),
                    "preference": np.zeros(0, dtype=np.int64)}
        by_kind: Dict[str, List[int]] = {}
        for i, r in enumerate(rows):
            by_kind.setdefault(str(r.get("kind", "")), []).append(i)
        ex: List[np.ndarray] = []
        pref: List[np.ndarray] = []
        for kind, count in sorted(alloc.items()):
            if count <= 0:
                continue
            pool = np.asarray(by_kind.get(kind, []), dtype=np.int64)
            if pool.size == 0:
                continue
            idx = rng.choice(pool, size=int(count),
                             replace=bool(pool.size < int(count)))
            (pref if kind == KIND_OFFER_PREFER else ex).append(
                np.asarray(idx, dtype=np.int64))
        e = np.concatenate(ex) if ex else np.zeros(0, dtype=np.int64)
        p = np.concatenate(pref) if pref else np.zeros(0, dtype=np.int64)
        return {"executed": e, "preference": p}

    def quotas(self, rows: Sequence[Mapping[str, Any]], batch_size: int, *,
               active_comp: str = "", mastered: Sequence[str] = ()
               ) -> Dict[str, Any]:
        """报告配额与硬约束（训练日志/单测用）。"""
        alloc = self.plan(rows, batch_size, active_comp=active_comp,
                          mastered=mastered)
        n = int(sum(alloc.values()))
        pref = int(alloc.get(KIND_OFFER_PREFER, 0))
        gen = int(alloc.get(KIND_ECON_GENERAL, 0))
        return {"n": n, "by_kind": alloc,
                "preference_frac": (pref / n if n else 0.0),
                "general_frac": (gen / n if n else 0.0),
                "frame_enabled": bool(alloc.get(KIND_LINEUP_FRAME, 0) > 0),
                "caps": {"preference": float(self.max_preference_frac),
                         "general": float(self.max_general_frac)}}



# ══════════════════════════════════════════════════════════════════════
# 偏好损失（torch 惰性；与硬 CE 类型隔离）
# ══════════════════════════════════════════════════════════════════════
def preference_loss(logp_preferred: Any, logp_dispreferred: Any, *,
                    margin: float = 0.5, weights: Any = None,
                    softplus: Any = None) -> Any:
    """``softplus(margin - (logπ(a_pref) - logπ(a_dispref)))``。"""
    x = float(margin) - (logp_preferred - logp_dispreferred)
    if softplus is not None:
        loss = softplus(x)
    elif type(x).__module__.startswith("torch"):
        import torch  # noqa: PLC0415
        loss = torch.nn.functional.softplus(x)
    else:
        arr = np.asarray(x, dtype=np.float64)
        loss = np.logaddexp(0.0, arr)
    if weights is None:
        return loss.mean() if hasattr(loss, "mean") else float(np.mean(loss))
    w = np.asarray(weights, dtype=np.float64)
    if type(loss).__module__.startswith("torch"):
        import torch  # noqa: PLC0415
        wt = torch.as_tensor(w, dtype=loss.dtype, device=loss.device)
        return (loss * wt).sum() / wt.sum().clamp_min(1e-12)
    return float((np.asarray(loss) * w).sum() / max(1e-12, float(w.sum())))


# ══════════════════════════════════════════════════════════════════════
# 装载器：只读 samples.jsonl + 压缩 shard；类型/溯源 fail-closed
# ══════════════════════════════════════════════════════════════════════
@dataclass
class TargetSampleDataset:
    """目标条件样本数据集（executed 与 preference **分开**取用）。"""

    samples: List[Dict[str, Any]]
    features: np.ndarray
    cards: np.ndarray
    masks: np.ndarray
    meta: Dict[str, Any] = field(default_factory=dict)

    def __len__(self) -> int:
        return len(self.samples)

    @classmethod
    def from_files(cls, samples_path: str, shard_path: str = "", *,
                   comp: str = "", split: str = "train",
                   require_provenance: bool = True,
                   require_quality: bool = True,
                   steps_path: str = "", source_replay: str = "",
                   expected_source_sha: str = "",
                   expected_replay_sha: str = "",
                   require_source: bool = True,
                   verify_arrays: bool = True) -> "TargetSampleDataset":
        """装载 ``samples.jsonl`` + shard，并做 fail-closed 溯源校验。

        除字段完整性外，本方法还会：

        1. 检查 ``mask[label_action]``（executed）与
           ``mask[preferred]/mask[dispreferred]``（preference）——伪造标签直接拒绝；
        2. 重算/比对 ``step_sha256`` 与 ``pre_state_hash``：
           - 给了 ``source_replay``：**流式**重新解析源 step 并逐条重算 sha；
           - 否则读 ``steps_path``（构建期从源 replay 生成的 digest 侧车）；
           - 两者都没有且 ``require_source=True`` -> 拒绝装载（fail-closed）。
        3. digest 逐条比对**源 action / mask sha / features / cards**，拒绝
           「同 mask 内换成另一个合法动作」的错标（B15 V6 F3）；
        4. 校验 ``source_sha256`` 与 digest/锁定 replay sha 一致。
        """
        rows = list(_read_sample_rows(samples_path))
        if not rows:
            raise ValueError(f"samples.jsonl 为空: {samples_path}")
        rows = [r for r in rows if _accept_row(
            r, comp=comp, split=split, require_provenance=require_provenance,
            require_quality=require_quality)]
        if not rows:
            raise ValueError(
                f"没有满足 comp={comp!r} split={split!r} 的样本（fail-closed）")
        sp = shard_path or _default_shard(samples_path)
        if not sp or not _is_file(sp):
            raise FileNotFoundError(f"samples shard 不存在: {sp!r}")
        z = np.load(sp, allow_pickle=False)
        feats = np.asarray(z["features"], dtype=np.float32)
        cards = np.asarray(z["cards"], dtype=np.int64)
        masks = np.asarray(z["masks"], dtype=bool)
        n_shard = int(feats.shape[0])
        if n_shard < max(int(r.get("shard_row", 0)) for r in rows) + 1:
            raise ValueError("samples shard 行数不足（索引被改写）")
        if masks.shape[0] != n_shard or cards.shape[0] != n_shard:
            raise ValueError("samples shard 的 features/cards/masks 行数不一致")
        # ── mask 合法性：伪造 executed/preference 标签直接拒绝 ─────────
        for r in rows:
            idx = int(r["shard_row"])
            m = masks[idx]
            if r["label_kind"] == LABEL_EXECUTED:
                a = int(r["label_action"])
                if not bool(m[a]):
                    raise ValueError(
                        f"executed label_action={a} 不在 shard mask 内"
                        f"（sample_id={r.get('sample_id')}；拒绝伪造标签）")
            else:
                pa = int(r["preferred_action"])
                da = int(r["dispreferred_action"])
                if pa == da:
                    raise ValueError("preference 两侧动作相同")
                if not (bool(m[pa]) and bool(m[da])):
                    raise ValueError(
                        f"preference 动作 {pa}/{da} 不在 shard mask 内"
                        f"（sample_id={r.get('sample_id')}）")
        # ── 源 step 的 sha / pre_state_hash 校验 ─────────────────────
        prov_verified = False
        if str(source_replay or ""):
            _verify_against_replay(
                rows, source_replay=source_replay,
                expected_source_sha=expected_source_sha,
                features=feats, cards=cards, masks=masks,
                verify_arrays=bool(verify_arrays))
            prov_verified = True
        else:
            side = str(steps_path or _default_steps(samples_path) or "")
            if side and _is_file(side):
                _verify_against_digest(
                    rows, steps_path=side, features=feats, cards=cards,
                    masks=masks,
                    expected_replay_sha=str(expected_replay_sha or ""))
                prov_verified = True
            elif bool(require_source):
                raise ValueError(
                    "缺源 replay / step digest，无法重算比 step_sha256"
                    "（fail-closed；构建期需生成 samples_steps.jsonl）")
        if str(expected_source_sha or ""):
            bad = sorted({str(r.get("source_sha256", "") or "") for r in rows
                          if str(r.get("source_sha256", "") or "")
                          != str(expected_source_sha)})
            if bad:
                raise ValueError(
                    f"样本 source_sha256 与锁定 replay sha 不一致: {bad[:3]}")
        return cls(samples=rows, features=feats, cards=cards, masks=masks,
                   meta={"samples": samples_path, "shard": sp,
                         "comp": str(comp), "split": str(split),
                         "schema": SAMPLE_SCHEMA,
                         "steps": str(steps_path or ""),
                         "provenance_verified": bool(prov_verified),
                         "source_replay": str(source_replay or "")})

    @classmethod
    def from_manifest(cls, manifest_path: str, *, comp: str = "",
                      split: str = "train",
                      require_admissible: bool = True,
                      verify_arrays: bool = True,
                      require_source: bool = True) -> "TargetSampleDataset":
        """从 comp replay manifest 装载目标样本（只读 samples + shard + digest）。

        fail-closed：manifest 的 samples/shard/steps sha 必须与文件一致；
        comp 必须是 ``feasible_seed``/``replay_ready`` 且 coverage_lineup=1。
        """
        import os as _os  # noqa: PLC0415
        from hsbg.az.train.comp_replay import load_manifest, sha256_file

        m = load_manifest(manifest_path)
        sb = dict(m.get("samples") or {})
        if not sb:
            raise ValueError(f"manifest 没有 samples 块: {manifest_path}")
        cid = str(comp or sb.get("comp", "") or "")
        if not cid:
            raise ValueError("无法确定 target comp（manifest.samples.comp 为空）")
        if comp and str(sb.get("comp", "") or "") not in ("", str(comp)):
            raise ValueError(
                f"manifest.samples.comp={sb.get('comp')!r} != 请求 comp={comp!r}"
                "（拒绝错 comp 样本）")
        c = dict((m.get("comps") or {}).get(cid) or {})
        if not c:
            raise ValueError(f"comp {cid!r} 不在 manifest")
        if bool(require_admissible):
            if str(c.get("candidate_status", "")) not in (
                    "feasible_seed", "replay_ready"):
                raise ValueError(
                    f"comp {cid} status={c.get('candidate_status')!r} 不可训练")
            if float(c.get("coverage_lineup", 0.0) or 0.0) < 0.999999:
                raise ValueError(
                    f"comp {cid} coverage_lineup={c.get('coverage_lineup')} "
                    "!= 1（拒绝把缺卡 comp 的样本送进训练）")
        base = str(m.get("_dir", "") or _os.path.dirname(
            _os.path.abspath(manifest_path)))
        sp = _os.path.join(base, str(sb.get("file", "") or "samples.jsonl"))
        shard = _os.path.join(base, str(sb.get("shard", "") or ""))
        if str(sb.get("sha256", "") or "") and sha256_file(sp) != str(sb["sha256"]):
            raise ValueError("samples.jsonl sha256 与 manifest 不一致")
        if str(sb.get("shard_sha256", "") or "") and \
                sha256_file(shard) != str(sb["shard_sha256"]):
            raise ValueError("samples shard sha256 与 manifest 不一致")
        steps = _os.path.join(base, str(sb.get("steps_file", "") or ""))
        if str(sb.get("steps_file", "") or ""):
            if not _is_file(steps):
                raise FileNotFoundError(f"step digest 侧车不存在: {steps}")
            if str(sb.get("steps_sha256", "") or "") and \
                    sha256_file(steps) != str(sb["steps_sha256"]):
                raise ValueError("step digest sha256 与 manifest 不一致")
        else:
            steps = ""
        return cls.from_files(
            sp, shard, comp=cid, split=str(split),
            require_provenance=True, require_quality=True,
            steps_path=steps,
            expected_replay_sha=str(m.get("replay_sha256", "") or ""),
            expected_source_sha="",
            require_source=bool(require_source),
            verify_arrays=bool(verify_arrays))

    # ── 类型隔离：preference 不得进硬 CE ────────────────────────────
    def executed(self) -> List[Dict[str, Any]]:
        return [r for r in self.samples if r["label_kind"] == LABEL_EXECUTED]

    def preferences(self) -> List[Dict[str, Any]]:
        return [r for r in self.samples if r["label_kind"] == LABEL_PREFERENCE]

    def _rows(self, rows: Sequence[Mapping[str, Any]]) -> Dict[str, np.ndarray]:
        idx = np.asarray([int(r["shard_row"]) for r in rows], dtype=np.int64)
        return {"features": self.features[idx], "cards": self.cards[idx],
                "masks": self.masks[idx], "rows": idx}

    def executed_batch(self) -> Dict[str, np.ndarray]:
        rows = self.executed()
        if not rows:
            raise ValueError("没有 executed 样本（preference 不能冒充 BC）")
        b = self._rows(rows)
        b["actions"] = np.asarray([int(r["label_action"]) for r in rows], dtype=np.int64)
        b["weights"] = episode_balanced_weights(rows)
        b["groups"] = np.asarray([str(r.get("group_id", "")) for r in rows], dtype=object)
        b["sample_ids"] = np.asarray([str(r["sample_id"]) for r in rows], dtype=object)
        b["label_kinds"] = np.asarray([LABEL_EXECUTED] * len(rows), dtype=object)
        return b

    def preference_batch(self) -> Dict[str, np.ndarray]:
        rows = self.preferences()
        if not rows:
            raise ValueError("没有 preference 样本")
        b = self._rows(rows)
        b["preferred_actions"] = np.asarray(
            [int(r["preferred_action"]) for r in rows], dtype=np.int64)
        b["dispreferred_actions"] = np.asarray(
            [int(r["dispreferred_action"]) for r in rows], dtype=np.int64)
        b["margins"] = np.asarray([float(r.get("margin", 0.5)) for r in rows],
                                  dtype=np.float32)
        b["weights"] = episode_balanced_weights(rows)
        b["groups"] = np.asarray([str(r.get("group_id", "")) for r in rows], dtype=object)
        b["sample_ids"] = np.asarray([str(r["sample_id"]) for r in rows], dtype=object)
        b["label_kinds"] = np.asarray([LABEL_PREFERENCE] * len(rows), dtype=object)
        return b

    def summary(self) -> Dict[str, Any]:
        st = sample_stats(self.samples)
        st.update({"meta": dict(self.meta),
                   "n_executed": len(self.executed()),
                   "n_preference": len(self.preferences())})
        return st


def _default_shard(samples_path: str) -> str:
    base, _ = __import__("os").path.splitext(samples_path)
    return base + "_shard.npz"


def _default_steps(samples_path: str) -> str:
    base, _ = __import__("os").path.splitext(samples_path)
    return base + "_steps.jsonl"


def _is_file(p: str) -> bool:
    import os
    return bool(p) and os.path.isfile(p)


def _read_sample_rows(samples_path: str) -> Iterable[Dict[str, Any]]:
    with open(samples_path, encoding="utf-8") as fh:
        for ln, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"第 {ln} 行 samples.jsonl 解析失败: {exc}") from exc


def _step_key(episode_id: Any, step_id: Any) -> Tuple[str, str]:
    return (str(episode_id), str(step_id))


def _verify_against_digest(rows: Sequence[Mapping[str, Any]], *,
                           steps_path: str, features: np.ndarray,
                           cards: np.ndarray, masks: np.ndarray,
                           expected_replay_sha: str = "") -> None:
    """用构建期从**源 replay** 生成的 digest 侧车校验每条样本。

    B15 V6 F3：digest 必须含源 ``action`` 与 mask/features/cards sha；只改
    samples 里的 ``label_action``（即使仍是 mask 内合法动作）也会被拒绝。
    """
    need = {_step_key(r.get("episode_id"), r.get("step_id")) for r in rows}
    found: Dict[Tuple[str, str], Mapping[str, Any]] = {}
    with open(steps_path, encoding="utf-8") as fh:
        for ln, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{steps_path}:{ln} 解析失败: {exc}") from exc
            k = _step_key(d.get("episode_id"), d.get("step_id"))
            if k in need:
                found[k] = d
    for r in rows:
        k = _step_key(r.get("episode_id"), r.get("step_id"))
        if k not in found:
            raise ValueError(
                f"step digest 缺 {k}（样本引用了源 replay 里不存在/未导出的 step）")
        d = found[k]
        missing = [f for f in DIGEST_FIELDS if f not in d]
        if missing:
            raise ValueError(
                f"step digest 缺字段 {missing}（旧侧车不含源 action/mask sha，"
                "fail-closed 拒绝）")
        sha = str(d.get("step_sha256", "") or "")
        pre = str(d.get("pre_state_hash", "") or "")
        if sha != str(r.get("step_sha256", "") or ""):
            raise ValueError(
                f"step_sha256 不匹配 {k}：样本={r.get('step_sha256')} 源={sha}")
        if pre and pre != str(r.get("pre_state_hash", "") or ""):
            raise ValueError(f"pre_state_hash 不匹配 {k}")
        # 源 capture sha / 全局 replay sha：任一被改写都拒绝
        if str(d.get("source_sha256", "") or "") != str(
                r.get("source_sha256", "") or ""):
            raise ValueError(
                f"source_sha256 与 digest 不一致 {k}："
                f"样本={r.get('source_sha256')} digest={d.get('source_sha256')}")
        if expected_replay_sha and str(d.get("replay_sha256", "") or "") != str(
                expected_replay_sha):
            raise ValueError(
                f"digest replay_sha256 与 manifest 锁定 replay sha 不一致 "
                f"{k}（源 replay 被替换）")
        # 源 action：executed 必须等于真实执行动作；preference 的 dispreferred
        # 也必须等于真实动作，preferred 是另一条合法动作。
        label = str(r.get("label_kind", ""))
        src_action = int(d.get("source_action", -1))
        if label == LABEL_EXECUTED:
            if src_action != int(r.get("label_action", -2)):
                raise ValueError(
                    f"executed label_action={r.get('label_action')} != 源 action="
                    f"{src_action}（拒绝同 mask 内换动作的错标）{k}")
        else:
            if src_action != int(r.get("dispreferred_action", -2)):
                raise ValueError(
                    f"preference dispreferred_action={r.get('dispreferred_action')}"
                    f" != 源 action={src_action} {k}")
            if "preferred_action" not in d or int(d["preferred_action"]) != int(
                    r.get("preferred_action", -2)):
                raise ValueError(
                    f"preference preferred_action 与 digest 不一致 {k}")
        for key in ("target_code", "target_slot", "channel"):
            if key in r and key in d:
                if str(r.get(key)) != str(d.get(key)):
                    raise ValueError(
                        f"{key} 与 digest 不一致 {k}："
                        f"样本={r.get(key)!r} digest={d.get(key)!r}")
        idx = int(r["shard_row"])
        if str(d.get("mask_sha256", "") or "") != array_sha256(masks[idx]):
            raise ValueError(f"mask 与 digest mask_sha256 不一致 {k}（篡改 shard）")
        if str(d.get("features_sha256", "") or "") != array_sha256(features[idx]):
            raise ValueError(f"features 与 digest sha 不一致 {k}（篡改 shard）")
        if str(d.get("cards_sha256", "") or "") != array_sha256(cards[idx]):
            raise ValueError(f"cards 与 digest sha 不一致 {k}（篡改 shard）")


def _verify_against_replay(rows: Sequence[Mapping[str, Any]], *,
                           source_replay: str, expected_source_sha: str,
                           features: np.ndarray, cards: np.ndarray,
                           masks: np.ndarray, verify_arrays: bool) -> None:
    """**流式**重放源 replay，逐条重算 ``step_sha256``（不整文件入内存）。"""
    import os as _os  # noqa: PLC0415
    from hsbg.az.train.comp_replay import iter_replay_jsonl

    if not _os.path.isfile(source_replay):
        raise FileNotFoundError(f"源 replay 不存在: {source_replay}")
    need: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
    for r in rows:
        need.setdefault(str(r.get("episode_id", "")), {}).setdefault(
            str(r.get("step_id", "")), []).append(dict(r))
    got: Dict[Tuple[str, str], int] = {}
    for ep in iter_replay_jsonl(source_replay):
        eid = str(ep.get("episode_id", "") or "")
        wanted = need.get(eid)
        if not wanted:
            continue
        src_sha = str((ep.get("source") or {}).get("sha256", "") or "")
        for i, raw in enumerate(ep.get("steps") or []):
            view = parse_step(raw, index=i)
            sid = str(view.step_id)
            if sid not in wanted:
                continue
            sha = step_sha256(raw)
            for r in wanted[sid]:
                if sha != str(r.get("step_sha256", "") or ""):
                    raise ValueError(
                        f"step_sha256 不匹配 episode={eid} step={sid}："
                        f"样本={r.get('step_sha256')} 源={sha}")
                if str(view.pre_state_hash or "") and str(
                        view.pre_state_hash) != str(r.get("pre_state_hash", "") or ""):
                    raise ValueError(
                        f"pre_state_hash 不匹配 episode={eid} step={sid}")
                # 源 action 必须与标签一致（B15 V6 F3）
                src_action = int(view.action)
                if str(r.get("label_kind", "")) == LABEL_EXECUTED:
                    if src_action != int(r.get("label_action", -2)):
                        raise ValueError(
                            f"executed label_action={r.get('label_action')} != "
                            f"源 action={src_action} episode={eid} step={sid}")
                else:
                    if src_action != int(r.get("dispreferred_action", -2)):
                        raise ValueError(
                            f"preference dispreferred_action="
                            f"{r.get('dispreferred_action')} != 源 action="
                            f"{src_action} episode={eid} step={sid}")
                    if int(r.get("preferred_action", -1)) == src_action:
                        raise ValueError(
                            f"preference 两侧动作相同 episode={eid} step={sid}")
                row_src = str(r.get("source_sha256", "") or "")
                if src_sha and row_src and src_sha != row_src:
                    raise ValueError(
                        f"source_sha256 不匹配 episode={eid}："
                        f"样本={row_src} 源={src_sha}")
                if verify_arrays:
                    idx = int(r["shard_row"])
                    if not np.allclose(
                            features[idx], np.asarray(view.features,
                                                      dtype=np.float32),
                            atol=2e-3, rtol=0.0):
                        raise ValueError(
                            f"features 与源 step 不一致 episode={eid} step={sid}")
                    if not np.array_equal(cards[idx],
                                          np.asarray(view.cards, dtype=np.int64)):
                        raise ValueError(
                            f"cards 与源 step 不一致 episode={eid} step={sid}")
                    if not np.array_equal(masks[idx],
                                          np.asarray(view.mask, dtype=bool)):
                        raise ValueError(
                            f"mask 与源 step 不一致 episode={eid} step={sid}")
            got[_step_key(eid, sid)] = got.get(_step_key(eid, sid), 0) + 1
        if all(got.get(_step_key(eid, k), 0) > 0 for k in wanted):
            need.pop(eid, None)
        if not need:
            break
    miss = [(eid, sid) for eid, d in need.items() for sid in d]
    if miss:
        raise ValueError(f"源 replay 缺样本引用的 step: {miss[:5]}")


def _accept_row(row: Mapping[str, Any], *, comp: str, split: str,
                require_provenance: bool, require_quality: bool) -> bool:
    if str(row.get("schema", "")) != SAMPLE_SCHEMA:
        raise ValueError(f"样本 schema 非法: {row.get('schema')!r}")
    if comp and str(row.get("comp", "")) != str(comp):
        return False
    if str(row.get("split", "")) != str(split):
        return False
    kind = str(row.get("kind", ""))
    if kind not in SAMPLE_KINDS:
        raise ValueError(f"未知样本类型: {kind!r}")
    label = str(row.get("label_kind", ""))
    if kind == KIND_OFFER_PREFER:
        if label != LABEL_PREFERENCE:
            raise ValueError("offer_prefer 必须是 preference 标签")
        if int(row.get("preferred_action", -1)) == int(row.get("dispreferred_action", -1)):
            raise ValueError("preference 两侧动作相同（伪造偏好对）")
        for key in ("preferred_action", "dispreferred_action"):
            a = row.get(key)
            if a is None or not (0 <= int(a) < N_ACTIONS):
                raise ValueError(f"preference {key} 非法: {a!r}")
        if float(row.get("margin", 0.0)) <= 0.0:
            raise ValueError("preference margin 必须 > 0")
    else:
        if label != LABEL_EXECUTED:
            raise ValueError(f"{kind} 必须是 executed 标签")
        if "preferred_action" in row:
            raise ValueError("executed 样本不得携带 preferred_action")
        a = row.get("label_action")
        if a is None or not (0 <= int(a) < N_ACTIONS):
            raise ValueError(f"executed label_action 非法: {a!r}")
    if require_provenance:
        if not str(row.get("step_sha256", "") or ""):
            raise ValueError("样本缺 step_sha256（不可审计）")
        if not str(row.get("pre_state_hash", "") or ""):
            raise ValueError("样本缺 pre_state_hash（不可溯源）")
        if not str(row.get("source_sha256", "") or ""):
            raise ValueError("样本缺 source_sha256（不可溯源）")
        prov = dict(row.get("provenance") or {})
        missing = [k for k in TARGET_PROVENANCE_FIELDS if not prov.get(k)]
        if missing:
            raise ValueError(f"样本 provenance 缺字段: {missing}")
    if require_quality:
        q = dict(row.get("quality") or {})
        if not all(bool(q.get(k)) for k in ("engine_verified", "clean", "ban_clean")):
            raise ValueError(f"样本质量不全: {q}")
    return True


def assert_no_preference(batch: Mapping[str, Any]) -> None:
    """硬 CE 入口守卫：`batch.label_kinds` 里出现 preference 立即报错。"""
    kinds = batch.get("label_kinds")
    if kinds is None:
        return
    vals = {str(x) for x in np.asarray(kinds).reshape(-1).tolist()}
    if LABEL_PREFERENCE in vals:
        raise ValueError("preference 样本不得进入 replay_bc_loss（类型隔离）")
