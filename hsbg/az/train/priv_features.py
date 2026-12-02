"""特权 critic 离线检验用的紧凑特征（``docs/RL_FORMALIZATION.md`` §17 的 S3）。

把 3317 维观测与 4559 维特权观测压成几十到一百多个可解释的量，喂给 ``特征 → MLP(3×512) → 8 类名次``
的 critic，用来回答「critic 用全量信息能把 ``Var(u − V)`` 降多少」。

- :func:`obs_compact`：**观测侧**（actor 也看得到的量）：自己的战团汇总、手牌数、金币、等级、血量、
  回合、存活人数，以及按 ``observe`` 里对手块得到的最小/平均/最大「上次见到的」对手强度、下个对手的公开量。
- :func:`priv_compact`：**特权侧**（``Game.observe_privileged``，只给 critic）：每个对手**真实**战团的同样
  汇总、手牌数、等级、血量、是否下个对手；全部对手的最小/平均/最大真实强度、下个对手的真实强度、
  自己相对下个对手的比值；共享卡池的余量。
- :func:`priv_minions` / :func:`priv_hands`：DeepSets critic (c) 的原始输入（对手真实随从 32 维、手牌 41 维）。

切片只用 ``hsbg.env.obs_std`` 的 ``MINION_F`` / ``ITEM_F`` / ``N_BOARD`` / ``N_HAND`` / ``N_OPP`` 加上
``docs/ENGINE.md``「特权观测」一节的固定头部长度（全局 9、对手头部 16），不抄别的数字。
所有函数都是纯 numpy、按批向量化；输入可以是 fp16 存盘后转回的数组（幅度 < 1e-3 的舍入误差不影响
这里的求和与计数）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

import numpy as np

from hsbg.env import obs_std as O
from hsbg.env.action_space_std import N_POWERS

__all__ = [
    "PRIV_GLOBAL_F", "PRIV_OPP_HEAD_F", "PRIV_OPP_F", "PRIV_OPP_CARDS", "PRIV_FLOATS", "PRIV_CARDS",
    "PH", "OBS_COMPACT_NAMES", "PRIV_COMPACT_NAMES", "minion_summary", "obs_compact",
    "priv_compact", "priv_minions", "priv_hands", "opponent_seen_strength", "opponent_real_strength",
    "check_priv_layout",
]

#: 特权观测的固定头部长度（docs/ENGINE.md「特权观测」）
PRIV_GLOBAL_F = 9
PRIV_OPP_HEAD_F = 16
#: 每个对手的浮点段：头部 + 当前战团 + 当前手牌
PRIV_OPP_F = PRIV_OPP_HEAD_F + O.N_BOARD * O.MINION_F + O.N_HAND * O.ITEM_F
PRIV_OPP_CARDS = 1 + N_POWERS + O.N_BOARD + O.N_HAND + 8 + O.N_SECRETS
PRIV_FLOATS = PRIV_GLOBAL_F + O.N_OPP * PRIV_OPP_F
PRIV_CARDS = O.N_OPP * PRIV_OPP_CARDS

#: 对手头部 16 维的下标（docs/ENGINE.md）
PH = {"exists": 0, "alive": 1, "health": 2, "armor": 3, "tier": 4, "gold": 5, "hand_len": 6,
      "board_len": 7, "is_next": 8, "is_last": 9, "placement": 10, "trinkets": 11,
      "won_last": 12, "lost_last": 13, "pending_kind": 14, "secrets": 15}

# 归一化除数（obs_std.GLOBAL_FIELD_SCALE 的子集）
_S = O.GLOBAL_FIELD_SCALE


def check_priv_layout(priv_floats: Optional[int] = None, priv_cards: Optional[int] = None) -> None:
    """与运行时引擎的常量核对布局（引擎没有这两个名字时跳过）。"""
    import hsbg_engine as E  # noqa: PLC0415

    pf = getattr(E, "PRIV_FLOATS", None)
    pc = getattr(E, "PRIV_CARDS", None)
    if priv_floats is None:
        priv_floats = pf
    if priv_cards is None:
        priv_cards = pc
    if priv_floats is not None and int(priv_floats) != PRIV_FLOATS:
        raise ValueError(f"特权浮点维数不符: 引擎 {int(priv_floats)} vs 本模块 {PRIV_FLOATS}")
    if priv_cards is not None and int(priv_cards) != PRIV_CARDS:
        raise ValueError(f"特权卡牌维数不符: 引擎 {int(priv_cards)} vs 本模块 {PRIV_CARDS}")


# ── 随从块汇总 ────────────────────────────────────────────────────────────
def minion_summary(minions: Any) -> Dict[str, np.ndarray]:
    """随从块 ``[..., N_BOARD, MINION_F]``（观测里的归一化值）→ 沿随从轴的汇总（实数，未取对数）。

    ``n / sum_atk / sum_hp / max_atk / max_hp / taunt / divine_shield / venom / reborn / windfury /
    golden / tier_sum / tier1..tier6``；不存在的槽位按 0 计。
    """
    m = np.asarray(minions, dtype=np.float64)
    present = m[..., O.MINION_PRESENT] > 0.5
    atk = np.where(present, m[..., O.MINION_ATK] * 10.0, 0.0)
    hp = np.where(present, m[..., O.MINION_HP] * 10.0, 0.0)
    tier = np.where(present, m[..., O.MINION_TIER] * 6.0, 0.0)

    def kw(i: int) -> np.ndarray:
        return np.where(present, m[..., O.MINION_KEYWORDS + i] > 0.5, False).astype(np.float64)

    out: Dict[str, np.ndarray] = {
        "n": present.sum(axis=-1).astype(np.float64),
        "sum_atk": atk.sum(axis=-1), "sum_hp": hp.sum(axis=-1),
        "max_atk": atk.max(axis=-1), "max_hp": hp.max(axis=-1),
        "taunt": kw(0).sum(axis=-1), "divine_shield": kw(1).sum(axis=-1),
        "windfury": kw(2).sum(axis=-1), "reborn": kw(3).sum(axis=-1),
        "venom": np.maximum(kw(4), kw(5)).sum(axis=-1),
        "golden": np.where(present, m[..., O.MINION_GOLDEN] > 0.5, False).astype(np.float64).sum(axis=-1),
        "tier_sum": tier.sum(axis=-1),
    }
    for t in range(1, 7):
        out[f"tier{t}"] = (present & (np.abs(tier - t) < 0.5)).sum(axis=-1).astype(np.float64)
    return out


def _log(x: np.ndarray) -> np.ndarray:
    return np.log1p(np.maximum(np.asarray(x, dtype=np.float64), 0.0))


def _masked_min_mean_max(x: np.ndarray, mask: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """沿最后一轴、只在 ``mask`` 为真的位置上取 min / mean / max；一个都没有时记 0，``any`` 给 0/1。"""
    x = np.asarray(x, dtype=np.float64)
    mask = np.asarray(mask, dtype=bool)
    cnt = mask.sum(axis=-1)
    any_ = (cnt > 0).astype(np.float64)
    big = np.where(np.isfinite(x), np.abs(x), 0.0).max() + 1.0
    mn = np.where(mask, x, big).min(axis=-1)
    mx = np.where(mask, x, -big).max(axis=-1)
    mean = np.where(mask, x, 0.0).sum(axis=-1) / np.maximum(cnt, 1)
    return (mn * any_, mean * any_, mx * any_, any_)


# ── 观测侧 ────────────────────────────────────────────────────────────────
def opponent_seen_strength(features: Any) -> np.ndarray:
    """``observe`` 里每个对手「上次见到的战团」的强度 Σ(atk+hp)，``[n, N_OPP]``（没见过 = 0）。"""
    f = np.asarray(features, dtype=np.float64)
    ob = f[:, O.SLICE_OPP_BOARDS].reshape(f.shape[0], O.N_OPP, O.N_BOARD, O.MINION_F)
    s = minion_summary(ob)
    return s["sum_atk"] + s["sum_hp"]


def obs_compact(features: Any) -> np.ndarray:
    """观测侧紧凑特征 ``[n, len(OBS_COMPACT_NAMES)]``（float64）。"""
    f = np.asarray(features, dtype=np.float64)
    n = f.shape[0]
    gi = O.GLOBAL_FIELD_INDEX
    own = minion_summary(f[:, O.SLICE_BOARD].reshape(n, O.N_BOARD, O.MINION_F))
    opp = f[:, O.SLICE_OPPONENTS].reshape(n, O.N_OPP, O.OPP_F)
    oppb = f[:, O.SLICE_OPP_BOARDS].reshape(n, O.N_OPP, O.N_BOARD, O.MINION_F)
    seen = minion_summary(oppb)
    cols: List[np.ndarray] = []
    names: List[str] = []

    def add(name: str, x: Any) -> None:
        names.append(name)
        cols.append(np.asarray(x, dtype=np.float64).reshape(n))

    # ── 自己的战团 ──
    for k in ("n", "sum_atk", "sum_hp", "max_atk", "max_hp", "taunt", "divine_shield", "venom",
              "golden", "tier_sum"):
        add(f"self_{k}", _log(own[k]) if k.startswith(("sum", "max")) else own[k])
    for t in range(1, 7):
        add(f"self_tier{t}", own[f"tier{t}"])
    add("self_strength", _log(own["sum_atk"] + own["sum_hp"]))
    # ── 全局标量 ──
    for k in ("hand_len", "gold", "tier", "health", "armor", "turn", "alive", "won_last", "lost_last",
              "board_len", "frozen", "hero_select", "game_over", "me_alive", "next_is_ghost",
              "free_refreshes", "upgrade_price", "trinket_count", "power0_usable", "power1_usable"):
        scale = _S.get(k)
        add(k, f[:, gi[k]] * (scale if scale else 1.0))
    # ── 对手的公开量 ──
    present = opp[..., O.OPP_PRESENT] > 0.5
    alive = (opp[..., O.OPP_ALIVE] > 0.5) & present
    health = opp[..., O.OPP_HEALTH] * 40.0
    armor = opp[..., O.OPP_ARMOR] * 20.0
    tier = opp[..., O.OPP_TIER] * 6.0
    seen_len = opp[..., O.OPP_SEEN_BOARD_LEN] * 7.0
    is_next = opp[..., O.OPP_IS_NEXT] > 0.5
    is_last = opp[..., O.OPP_IS_LAST] > 0.5
    placement = opp[..., O.OPP_PLACEMENT] * 8.0
    seen_strength = seen["sum_atk"] + seen["sum_hp"]
    has_seen = seen["n"] > 0.5
    add("opp_present_n", present.sum(axis=-1))
    add("opp_alive_n", alive.sum(axis=-1))
    add("opp_dead_n", (present & ~alive).sum(axis=-1))
    m_alive_seen = alive & has_seen
    mn, mean, mx, any_ = _masked_min_mean_max(seen_strength, m_alive_seen)
    add("opp_seen_strength_min", _log(mn))
    add("opp_seen_strength_mean", _log(mean))
    add("opp_seen_strength_max", _log(mx))
    add("opp_seen_any", any_)
    add("opp_alive_without_seen_n", (alive & ~has_seen).sum(axis=-1))
    mn, mean, mx, _ = _masked_min_mean_max(health, alive)
    add("opp_health_min", mn)
    add("opp_health_mean", mean)
    add("opp_health_max", mx)
    add("opp_armor_mean", np.where(alive, armor, 0.0).sum(axis=-1) / np.maximum(alive.sum(axis=-1), 1))
    mn, mean, mx, _ = _masked_min_mean_max(tier, alive)
    add("opp_tier_mean", mean)
    add("opp_tier_max", mx)
    add("opp_seen_len_mean", np.where(m_alive_seen, seen_len, 0.0).sum(axis=-1)
        / np.maximum(m_alive_seen.sum(axis=-1), 1))
    add("opp_taunt_seen_sum", np.where(alive, seen["taunt"], 0.0).sum(axis=-1))
    # ── 下个对手的公开量 ──
    has_next = is_next.any(axis=-1)
    add("has_next_opponent", has_next.astype(np.float64))

    def _next(x: np.ndarray) -> np.ndarray:
        return (np.where(is_next, x, 0.0)).sum(axis=-1)

    add("next_alive", _next(alive.astype(np.float64)))
    add("next_health", _next(health))
    add("next_armor", _next(armor))
    add("next_tier", _next(tier))
    add("next_seen_len", _next(seen_len))
    add("next_is_last", _next((is_last & is_next).astype(np.float64)))
    add("next_placement", _next(placement))
    nxt_seen = _next(seen_strength)
    add("next_seen_strength", _log(nxt_seen))
    add("next_seen_no_board", (_next((~has_seen).astype(np.float64))))
    add("next_seen_taunt", _next(seen["taunt"]))
    add("next_seen_ds", _next(seen["divine_shield"]))
    add("next_seen_n", _next(seen["n"]))
    self_strength = own["sum_atk"] + own["sum_hp"]
    add("self_over_next_seen", _log(self_strength) - _log(nxt_seen))
    out = np.stack(cols, axis=1)
    assert out.shape == (n, len(names)) and np.isfinite(out).all()
    OBS_COMPACT_NAMES[:] = names      # 名字表与列顺序在这里固定（模块级可读；导入时已用零输入填好）
    return out


#: 观测侧紧凑特征的列名（与 :func:`obs_compact` 的输出列一一对应；导入时用零输入确定）
OBS_COMPACT_NAMES: List[str] = []


# ── 特权侧 ────────────────────────────────────────────────────────────────
def _split_priv(priv_f: Any) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """``[n, PRIV_FLOATS]`` → ``(global[n,9], head[n,N_OPP,16], board[n,N_OPP,N_BOARD,32], hand[n,N_OPP,N_HAND,41])``。"""
    pf = np.asarray(priv_f, dtype=np.float64)
    n = pf.shape[0]
    if pf.shape[1] != PRIV_FLOATS:
        raise ValueError(f"特权浮点维数 {pf.shape[1]} != {PRIV_FLOATS}")
    g = pf[:, :PRIV_GLOBAL_F]
    opp = pf[:, PRIV_GLOBAL_F:].reshape(n, O.N_OPP, PRIV_OPP_F)
    head = opp[..., :PRIV_OPP_HEAD_F]
    b0 = PRIV_OPP_HEAD_F
    b1 = b0 + O.N_BOARD * O.MINION_F
    board = opp[..., b0:b1].reshape(n, O.N_OPP, O.N_BOARD, O.MINION_F)
    hand = opp[..., b1:b1 + O.N_HAND * O.ITEM_F].reshape(n, O.N_OPP, O.N_HAND, O.ITEM_F)
    return g, head, board, hand


def opponent_real_strength(priv_f: Any) -> np.ndarray:
    """每个对手**真实**战团的强度 Σ(atk+hp)，``[n, N_OPP]``（对手不存在 = 0）。"""
    _g, _h, board, _hand = _split_priv(priv_f)
    s = minion_summary(board)
    return s["sum_atk"] + s["sum_hp"]


def priv_minions(priv_f: Any) -> Tuple[np.ndarray, np.ndarray]:
    """DeepSets 输入：对手真实随从 ``[n, N_OPP, N_BOARD, 32]`` 与存在掩码 ``[n, N_OPP, N_BOARD]``。"""
    _g, _h, board, _hand = _split_priv(priv_f)
    return board, board[..., O.MINION_PRESENT] > 0.5


def priv_hands(priv_f: Any) -> Tuple[np.ndarray, np.ndarray]:
    """DeepSets 输入：对手手牌 ``[n, N_OPP, N_HAND, 40]`` 与存在掩码 ``[n, N_OPP, N_HAND]``。"""
    _g, _h, _board, hand = _split_priv(priv_f)
    return hand, hand[..., O.ITEM_PRESENT] > 0.5


def priv_compact(priv_f: Any, features: Any) -> np.ndarray:
    """特权侧紧凑特征 ``[n, len(PRIV_COMPACT_NAMES)]``（float64）。

    含「自己相对下个对手的比值」，所以也要传观测 ``features``（只读自己的战团）。
    每个对手的顺序与 ``observe`` 相同（``(p + k) % n``，k = 1..），下标与观测里的对手块对齐。
    """
    g, head, board, hand = _split_priv(priv_f)
    f = np.asarray(features, dtype=np.float64)
    n = f.shape[0]
    own = minion_summary(f[:, O.SLICE_BOARD].reshape(n, O.N_BOARD, O.MINION_F))
    real = minion_summary(board)
    exists = head[..., PH["exists"]] > 0.5
    alive = (head[..., PH["alive"]] > 0.5) & exists
    is_next = head[..., PH["is_next"]] > 0.5
    strength = real["sum_atk"] + real["sum_hp"]
    hand_n = head[..., PH["hand_len"]] * 10.0
    cols: List[np.ndarray] = []
    names: List[str] = []

    def add(name: str, x: Any) -> None:
        names.append(name)
        cols.append(np.asarray(x, dtype=np.float64).reshape(n))

    # ── 每个对手的真实战团 / 手牌 / 等级 / 血量 ──
    for k in range(O.N_OPP):
        add(f"opp{k}_alive", alive[:, k])
        for key in ("sum_atk", "sum_hp", "n", "taunt", "divine_shield", "venom", "max_atk"):
            x = real[key][:, k]
            add(f"opp{k}_{key}", _log(x) if key in ("sum_atk", "sum_hp", "max_atk") else x)
        add(f"opp{k}_strength", _log(strength[:, k]))
        add(f"opp{k}_hand_len", np.where(exists[:, k], hand_n[:, k], 0.0))
        add(f"opp{k}_tier", np.where(exists[:, k], head[:, k, PH["tier"]] * 6.0, 0.0))
        add(f"opp{k}_health", np.where(exists[:, k], head[:, k, PH["health"]] * 40.0, 0.0))
        add(f"opp{k}_armor", np.where(exists[:, k], head[:, k, PH["armor"]] * 20.0, 0.0))
        add(f"opp{k}_is_next", is_next[:, k])
        add(f"opp{k}_trinkets", np.where(exists[:, k], head[:, k, PH["trinkets"]] * 8.0, 0.0))
        add(f"opp{k}_secrets", np.where(exists[:, k], head[:, k, PH["secrets"]] * 5.0, 0.0))
        add(f"opp{k}_gold", np.where(exists[:, k], head[:, k, PH["gold"]] * 10.0, 0.0))
        add(f"opp{k}_won_last", head[:, k, PH["won_last"]])
    # ── 全部对手的真实强度 ──
    add("opp_alive_real_n", alive.sum(axis=-1))
    mn, mean, mx, any_ = _masked_min_mean_max(strength, alive)
    add("real_strength_min", _log(mn))
    add("real_strength_mean", _log(mean))
    add("real_strength_max", _log(mx))
    add("real_strength_total", _log(np.where(alive, strength, 0.0).sum(axis=-1)))
    add("real_any", any_)
    add("real_taunt_total", np.where(alive, real["taunt"], 0.0).sum(axis=-1))
    add("real_ds_total", np.where(alive, real["divine_shield"], 0.0).sum(axis=-1))
    add("real_venom_total", np.where(alive, real["venom"], 0.0).sum(axis=-1))
    add("real_minion_total", np.where(alive, real["n"], 0.0).sum(axis=-1))
    add("real_hand_total", np.where(alive, hand_n, 0.0).sum(axis=-1))
    # ── 下个对手的真实量 ──
    has_next = is_next.any(axis=-1).astype(np.float64)

    def _next(x: np.ndarray) -> np.ndarray:
        return np.where(is_next, x, 0.0).sum(axis=-1)

    nxt = _next(strength)
    add("next_real_strength", _log(nxt))
    add("next_real_atk", _log(_next(real["sum_atk"])))
    add("next_real_hp", _log(_next(real["sum_hp"])))
    add("next_real_n", _next(real["n"]))
    add("next_real_taunt", _next(real["taunt"]))
    add("next_real_ds", _next(real["divine_shield"]))
    add("next_real_venom", _next(real["venom"]))
    add("next_real_hand_len", _next(hand_n))
    add("next_real_tier", _next(head[..., PH["tier"]] * 6.0))
    add("next_real_health", _next(head[..., PH["health"]] * 40.0))
    add("next_has_board", has_next * ((nxt > 0.5).astype(np.float64)))
    self_strength = own["sum_atk"] + own["sum_hp"]
    add("self_over_next_real", _log(self_strength) - _log(nxt))
    add("self_atk_over_next_real_atk", _log(own["sum_atk"]) - _log(_next(real["sum_atk"])))
    add("self_hp_over_next_real_hp", _log(own["sum_hp"]) - _log(_next(real["sum_hp"])))
    # ── 共享卡池余量与存活人数 ──
    for t in range(7):
        add(f"pool_tier{t + 1}_ratio", g[:, t])
    add("pool_spell_ratio", g[:, 7])
    add("priv_alive_ratio", g[:, 8])
    out = np.stack(cols, axis=1)
    assert out.shape == (n, len(names)) and np.isfinite(out).all()
    PRIV_COMPACT_NAMES[:] = names
    return out


#: 特权侧紧凑特征的列名（与 :func:`priv_compact` 的输出列一一对应；导入时用零输入确定）
PRIV_COMPACT_NAMES: List[str] = []

# 导入期用零输入把两张列名表填好（纯 numpy，毫秒级）
obs_compact(np.zeros((1, O.OBS_FLOATS)))
priv_compact(np.zeros((1, PRIV_FLOATS)), np.zeros((1, O.OBS_FLOATS)))
assert len(set(OBS_COMPACT_NAMES)) == len(OBS_COMPACT_NAMES)
assert len(set(PRIV_COMPACT_NAMES)) == len(PRIV_COMPACT_NAMES)
