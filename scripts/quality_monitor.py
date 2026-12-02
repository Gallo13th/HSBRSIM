#!/usr/bin/env python3
"""对局质量监控：逐回合记录我方战团强度/经济，并与真实 10k+ MMR 同 turn 分位对比。

指标（learner seat）：
- board_strength = Σ(atk+hp)，board_count，tier，gold，health，turn
- 死亡回合、死亡时战团强度、每 turn 的强度分位
对比基准：data/real_library/strength_calibration.json 的 real p50/p75/p90（分 turn）。

用法::

  PYTHONPATH=rust/python:. python scripts/quality_monitor.py \
    --checkpoint runs/b15_16m_dynamic_frozen_block2/model.pt --device cuda:2 --games 256 \
    --seed-base 520000 --out runs/quality/sota.json

SOTA 判定（协议 v2）用 scripts/eval_panel_sharded.py：留出集、每局重播种、与现任同 seed 配对，
见 docs/EVAL_PANELS.md。scripts/eval_sota_panel.sh 是旧口径（320 局、cap1.15、ban 饰品），它固定了环境变量，
并显式传 ``--policy-rng legacy``（SOTA 的 4.4875 是在采样随机数整进程一条流下得到的），只用于核对基线清单。

评测底座（2026-11-23，docs/RL_FORMALIZATION.md §17 S0）新增：

- ``--policy-rng {per_game,legacy}``（默认 per_game）：每局在 ``policy.reset()`` 之后把策略的采样
  RNG 重播种为 ``seed·1000003 + 5``，单局结果只由自己的 seed 决定 ⇒ 可以按 seed 分片多进程
  （scripts/eval_panel_sharded.py）；``legacy`` = 整进程一条流（现行基线口径）。
- ``--save-rows PATH``：逐局原始行按 JSON Lines 落盘；``aggregate(rows, ctx)`` 是纯函数，
  同一批行 + 同一份 ctx 逐键复现完整输出。
- ``--human-board-split a,b``：只用这些 split 的库行（评测盘面与训练盘面分离）。
- 目标强度模式（与 legacy 封顶互斥）：``--human-board-strength-table`` 或
  ``--human-board-level L``，人类战团**双向**缩放到目标总强度（见
  ``hsbg/az/train/human_board_pool.py`` 的 ``_scale_board_to_strength``）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sys
from typing import Any, Dict, Optional

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from hsbg.az.train.common import engine_available, mask_from_bytes  # noqa: E402
from hsbg.az.train.human_board_pool import (HumanBoardStats,  # noqa: E402
                                            _load_cap_table,
                                            inject_turn as inject_human_turn,
                                            load_pool as load_human_pool)
from hsbg.az.train.infer_search import (  # noqa: E402
    ACTION_MODES,
    InferSearchConfig,
    InferSearchPolicy,
)
from hsbg.az.train.model import load_checkpoint  # noqa: E402
from hsbg.az.train.ppo import PPOEvaluator, PPOSelfPlayPolicy
from hsbg.eval.metrics import long_strong_subset, weighted_eval_summary  # noqa: E402


#: per_game：每局策略采样 RNG 的种子 = ``seed · POLICY_RNG_MUL + POLICY_RNG_ADD``
#: （与人类盘面 RNG ``seed · 1000003 + 17`` 同构、常数不同，两条流不相关）。
POLICY_RNG_MUL = 1000003
POLICY_RNG_ADD = 5

#: 目标强度模式的参考表：``REF[turn] = max(STRENGTH_REF_FLOOR, STRENGTH_REF_FACTOR · p90[turn])``，
#: 即现行封顶（cap1.15、下限 5.0）的数值；``--human-board-level L`` 的目标 = ``L · REF[turn]``。
STRENGTH_REF_FACTOR = 1.15
STRENGTH_REF_FLOOR = 5.0
STRENGTH_REF_TABLE = "data/b13_model_p90.json"


#: action aliases for --action-logit-bias (see hsbg/env/action_space_std.py)
_ACTION_ALIASES = {"upgrade": 3, "end": 0, "refresh": 1, "freeze": 2}

#: Discover / 选一 的动作段（`choose 0..15`）
A_CHOOSE_ = 30
N_CHOICE_ = 16
try:  # 以引擎侧常量为准（保持与训练一致）
    from hsbg.env.action_space_std import (A_BUY as _A_BUY, A_CHOOSE as A_CHOOSE_,
                                           A_FREEZE as _A_FREEZE,
                                           N_CHOICE as N_CHOICE_)
except BaseException:  # noqa: BLE001
    _A_BUY, _A_FREEZE = 4, 2
A_BUY = int(_A_BUY)
A_FREEZE = int(_A_FREEZE)
#: Upgrade 动作固定为 3（与 AutoTavern 逐位一致）；B15 V2 A 项验收统计用
A_UPGRADE = 3
A_CHOOSE = int(A_CHOOSE_)
N_CHOICE = int(N_CHOICE_)

#: 三连奖励 / Discover 目标卡（放大器 + 引擎卡，见 docs/_history/CHAIN_FUNNEL.md §7）
DISCOVER_TARGETS = {
    # 放大器（Titus / Drakkari / Gatekeeper，含金色版）
    "BG25_354", "BG25_354_G", "BG26_ICC_901", "BG26_ICC_901_G",
    "BG36_640", "BG36_640_G",
    # 引擎卡（用户指定：恶魔干扰者 / 邪能野猪人 / 巴琳达 / 铜须）
    "BG36_762", "BG36_762_G", "BG28_633", "BG28_633_G",
    "BG36_704", "BG36_704_G", "BG_LOE_077", "BG_LOE_077_G",
}


def _shop_card_id(raw, cid2id: dict) -> Optional[str]:
    """商店 slot → 卡牌 id（Minion / Spell 两种 item 形态）。"""
    item = (raw or {}).get("item") if isinstance(raw, dict) else None
    if not isinstance(item, dict):
        return None
    m = item.get("Minion") if "Minion" in item else (item.get("Spell") if "Spell" in item else None)
    if not isinstance(m, dict):
        return None
    return cid2id.get(int(m.get("card") or -1), "")


def _triple_bias_map(pj_now: dict, cid2id: dict, w: float) -> dict:
    """三连/对子先验：给「能凑成三连/对子」的商店 buy 位加 bias（只加不减、只对合法项）。

    计数口径：board + hand 里**同名非金色**张数：``cnt>=2`` ⇒ 买第三张成三连（+2w）；
    ``cnt==1`` ⇒ 凑对子（+w）。
    """
    if w <= 0.0:
        return {}
    from collections import Counter
    own = Counter()
    for key in ("board", "hand"):
        for m in (pj_now.get(key) or []):
            cid = cid2id.get(int(m.get("card") or -1), "")
            if cid and not str(cid).endswith("_G"):
                own[cid] += 1
    out = {}
    for slot, raw in enumerate(pj_now.get("shop") or []):
        cid = _shop_card_id(raw, cid2id)
        if not cid:
            continue
        cnt = own.get(cid, 0)
        if cnt >= 2:
            out[A_BUY + slot] = float(w) * 2.0
        elif cnt == 1:
            out[A_BUY + slot] = float(w)
    return out


def _card_of(x) -> Optional[str]:
    """从 pending option（dict/nested dict/str）里尽力提取卡牌 id。"""
    if isinstance(x, str):
        return x
    if isinstance(x, dict):
        for k in ("card", "id", "card_id"):
            if k in x and isinstance(x[k], str):
                return x[k]
        for v in x.values():
            got = _card_of(v)
            if got:
                return got
    return None


def _parse_action_logit_bias(spec: str) -> dict:
    """``"upgrade:0.25,3:0.5"`` -> ``{3: 0.25}`` (later wins). Empty -> {}."""
    out: dict = {}
    for part in str(spec or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        key, _, val = part.partition(":")
        idx = _ACTION_ALIASES.get(key.strip().lower())
        if idx is None:
            try:
                idx = int(key.strip())
            except ValueError as exc:
                raise ValueError(f"--action-logit-bias bad action: {part!r}") from exc
        out[int(idx)] = float(val)
    return out


class _LogitBiasEvaluator:
    """Wrap a leaf evaluator with a **bounded logit bias** (eval only, legal actions only).

    Equivalent to adding a constant to the masked logits before softmax:
    ``prior' = softmax(log(prior) + b)`` (prior is already a masked softmax, so log inverts it).
    ``act()`` forwards a ``bias=`` vector to the inner evaluator (same temperature/seed
    semantics). Not wrapping this class = bit-identical to the old path.
    """

    def __init__(self, inner, bias_map: dict) -> None:
        self._inner = inner
        self._map = {int(k): float(v) for k, v in dict(bias_map).items()}
        #: 动态偏置（逐决策设置；例如「Discover 选项里含目标卡」时只偏置那几个 choose 位）
        self._dynamic: dict = {}

    def set_dynamic_bias(self, bias_map: Optional[dict]) -> None:
        """每次决策前由评测循环设置；``None``/空 = 清空。"""
        self._dynamic = {} if not bias_map else {int(k): float(v)
                                                 for k, v in dict(bias_map).items()}

    def _vec(self, mask) -> np.ndarray:
        m = np.asarray(mask, dtype=bool).reshape(-1)
        v = np.zeros(m.size, dtype=np.float32)
        for a, w in list(self._map.items()) + list(self._dynamic.items()):
            if 0 <= a < m.size and bool(m[a]):
                v[a] += float(w)
        return v

    def __call__(self, features, cards, mask, seat: int = 0):
        prior, value = self._inner(features, cards, mask, seat)
        m = np.asarray(mask, dtype=bool).reshape(-1)
        if not (self._map or self._dynamic) or not m.any():
            return prior, value
        z = np.log(np.maximum(np.asarray(prior, dtype=np.float64).reshape(-1), 1e-12))
        z = z + self._vec(m)
        z = np.where(m, z, -np.inf)
        z -= float(np.max(z[m]))
        e = np.where(m, np.exp(z), 0.0)
        s = float(e.sum())
        return ((e / s) if s > 0 else np.asarray(prior, np.float32)), value

    def __getattr__(self, name):
        return getattr(self._inner, name)


_CARD_BASE: dict = {}


def _card_base() -> dict:
    global _CARD_BASE
    if not _CARD_BASE:
        import json as _j
        cards = _j.load(open(os.path.join(ROOT, "data/p2/cards_37.json"), encoding="utf-8"))
        if isinstance(cards, dict):
            cards = cards.get("cards") or cards.get("data") or list(cards.values())
        _CARD_BASE = {str(c["id"]): (int(c.get("atk") or 0), int(c.get("hp") or 0))
                      for c in cards if isinstance(c, dict) and c.get("id")}
    return _CARD_BASE


def _board_stats(pj: dict) -> dict:
    board = pj.get("board") or []
    strength = 0
    for m in board:
        strength += int(m.get("atk") or 0) + int(m.get("hp") or 0)
    return {"strength": strength, "count": len(board)}


def _board_detail(pj: dict) -> list[dict]:
    """盘面卡片明细；名称/种族由离线 viz 补。"""
    out = []
    for m in (pj.get("board") or []):
        out.append({
            "card": int(m.get("card") or 0),
            "atk": int(m.get("atk") or 0),
            "hp": int(m.get("hp") or 0),
            "tier": int(m.get("tier") or 0),
            "golden": bool(m.get("golden", False)),
            "id": str(m.get("id") or ""),
        })
    return out


def _board_sig(game, seat: int = 0) -> list[str]:
    """棋盘卡牌序列（**顺序敏感**）：换位的净效果就看这个签名是否变化。"""
    pj = json.loads(game.player_json(int(seat)))
    return [str(m.get("card")) for m in (pj.get("board") or [])]


def _carrier_panel(rows: list, carrier_ids) -> dict:
    """质量面板的载体三指标（docs/_history/CARRIER_SCALING.md §4）。

    - ``carrier_encounter_rate``：局级载体率（曾有主集合载体上场）；
    - ``casts_on_carrier_mean``：每局「目标选择命中载体」的施法次数；
    - ``r_carrier_turns_str12``：r(载体在场回合数 ≤12, Σ₁₂)（Pearson + bootstrap CI）。

    注：本面板只走「目标选择」口径（不解析引擎日志），所以是**严格下界**；
    完整的「触发载体施法」口径见 ``scripts/carrier_audit.py`` / ``carrier_metrics.py``。
    """
    carrier_ids = set(carrier_ids or [])
    if not carrier_ids:
        return {"carrier_audit": False}
    ok = [r for r in rows if r and r.get("turns")]

    def _ct12(r):
        return sum(1 for t in r["turns"]
                   if int(t.get("turn") or 0) <= 12 and t.get("board_carriers"))

    def _s12(r):
        for t in r["turns"]:
            if int(t.get("turn") or 0) == 12:
                return int(t.get("strength") or 0)
        return None

    ever = [r for r in ok if any(t.get("board_carriers") for t in r["turns"])]
    t9 = [r for r in ok if any(int(t.get("turn") or 0) == 9 and t.get("board_carriers")
                               for t in r["turns"])]
    t12 = [r for r in ok if any(int(t.get("turn") or 0) == 12 and t.get("board_carriers")
                                for t in r["turns"])]
    shop = [r for r in ok if r.get("carrier_shop_seen")]
    casts = [int(r.get("casts_on_carrier") or 0) for r in ok]
    corr_rows = [r for r in ok if _s12(r) is not None]
    ct = [_ct12(r) for r in corr_rows]
    sv = [_s12(r) for r in corr_rows]
    r_p = r_s = None
    ci = None
    try:
        from scripts.carrier_common import _boot_corr_ci, _pearson, _spearman
        r_p = _pearson(ct, sv)
        r_s = _spearman(ct, sv)
        ci = _boot_corr_ci(ct, sv)
    except BaseException:  # noqa: BLE001
        pass
    return {
        "carrier_audit": True,
        "carrier_ids": len(carrier_ids),
        "carrier_encounter_rate": (len(ever) / len(ok)) if ok else None,
        "carrier_t9_rate": (len(t9) / len(ok)) if ok else None,
        "carrier_t12_rate": (len(t12) / len(ok)) if ok else None,
        "carrier_shop_offer_rate": (len(shop) / len(ok)) if ok else None,
        "carrier_turns_mean": (sum(ct) / len(ct)) if ct else 0.0,
        "casts_on_carrier_mean": (sum(casts) / len(casts)) if casts else 0.0,
        "casts_on_carrier_mean_given_carrier": (
            sum(int(r.get("casts_on_carrier") or 0) for r in ever) / len(ever)
            if ever else 0.0),
        "r_carrier_turns_str12": r_p,
        "r_carrier_turns_str12_ci95": ci,
        "r_carrier_turns_str12_spearman": r_s,
        "n_t12": len(corr_rows),
        "str12_p50": (float(np.percentile(sv, 50)) if sv else None),
    }


def _pending_target_eids(pend: dict) -> list | None:
    """从 ``view(seat)["me"]["pending"]`` 取目标候选 eid（与动作 30..45 下标一一对应）。

    **引擎契约**：``Pending::Target`` 序列化出来的键是 **``targets``**
    （``Vec<EntityId>`` = int 列表；``rust/crates/hsbg-engine/src/debug.rs``：

    ```text
    Pending::Target { options, .. } => json!({"kind": "target", "targets": options}),
    ```
    ）。

    历史 bug：本脚本读的是 ``pending["options"]`` ⇒ 永远拿不到 Target 的候选
    ⇒ ``casts_on_carrier`` 恒为 0（``docs/_history/ECONOMY_SANDBOX.md`` §9.7）。这里先读
    ``targets``，再回退 ``options``（旧数据 / 旧序列化里出现过元素为 ``{"eid": ..}``
    dict 的形态），两种都归一化成 eid 列表。

    返回 ``None`` 表示「当前不是目标选择」（或结构不可用），空列表表示「是目标选择
    但没有候选」。元素无法转 int 时留 ``None``（不会被误判命中）。
    """
    if not isinstance(pend, dict) or str(pend.get("kind")) != "target":
        return None
    raw = pend.get("targets")
    if raw is None:                      # 兼容旧数据：options 形态
        raw = pend.get("options")
    if raw is None:
        return None
    out: list = []
    for x in raw:
        val = x.get("eid") if isinstance(x, dict) else x
        try:
            out.append(int(val))
        except (TypeError, ValueError):
            out.append(None)
    return out


def _reseed_policy(policy, game_seed: int) -> bool:
    """per_game：每局把策略的采样 RNG 重播种为 ``seed·1000003 + 5``。

    返回 ``False`` 表示该策略没有 ``reseed``（arena 策略、推理期搜索包装等），不能按局重播种。
    """
    fn = getattr(policy, "reseed", None)
    if not callable(fn):
        return False
    fn(int(game_seed) * POLICY_RNG_MUL + POLICY_RNG_ADD)
    return True


def _play(seed: int, policy, q: dict) -> dict | None:
    """跑一局；返回 {'seed','placement','death_turn','death_strength','turns':[{...}]}.

    每个 turn 行额外记录 ``moves``（本回合 learner 选择的换位次数）、
    ``board_start``/``board_end``（回合内 learner **最后一次行动后**的棋盘卡牌序列），
    用于统计「每回合换位次数」与「净盘面不变回合比例」。

    ``q["human_board_pool"]`` 非空且 ``human_board_p > 0`` 时，在每个**新回合开始、
    任何座位行动前**，从全部非 learner 座位随机抽 ``human_board_seats`` 个座位、各按
    ``human_board_p`` 注入该 turn 的人类战团（与训练采集 ``human_board_pool.inject_turn``
    同一条代码路径；默认关闭 -> 行为与旧版逐位一致）。

    ``q["policy_rng"]``：``"per_game"`` = 每局在 ``policy.reset()`` 之后重播种策略采样 RNG
    （单局只由 ``seed`` 决定）；``"legacy"`` / 缺省 = 整进程一条流（旧版行为，直接调用
    ``_play`` 的其它脚本不受默认值变化影响）。
    ``q["human_board_strength_table"]`` 非空 = 目标强度模式（双向缩放，见
    ``human_board_pool.inject_turn``）；缺省 = legacy 封顶。
    """
    import hsbg_engine as E
    from hsbg.az.train.game_rules import game_config_json as _game_cfg

    game = E.Game(seed=int(seed), config_json=_game_cfg())
    policy.reset()
    if str((q or {}).get("policy_rng", "legacy") or "legacy") == "per_game":
        if not _reseed_policy(policy, int(seed)):
            raise RuntimeError(
                f"{type(policy).__name__} 没有 reseed()：--policy-rng per_game 不可用，"
                "请改用 --policy-rng legacy")
    turns = []
    last_turn = -1
    steps = 0
    max_steps = int((q or {}).get("max_steps", 20000) or 20000)
    # ── 对手强度（人类战团注入；默认关闭）──────────────────────────────
    hpool = (q or {}).get("human_board_pool")
    hb_seats = int((q or {}).get("human_board_seats", 2) or 2)
    hb_p = float((q or {}).get("human_board_p", 0.0) or 0.0)
    hb_stats = HumanBoardStats(
        fidelity=str((q or {}).get("human_board_fidelity", "board") or "board"))
    hb_rng = random.Random(int(seed) * 1000003 + 17)
    injected_turn = -1
    _strength_table = (q or {}).get("human_board_strength_table")
    _seat_mults = (q or {}).get("human_board_seat_multipliers")

    def _maybe_inject(turn_now: int) -> None:
        nonlocal injected_turn
        if hpool is None or hb_p <= 0.0 or int(turn_now) == injected_turn:
            return
        injected_turn = int(turn_now)
        if int(turn_now) < 1:
            # 引擎 turn=0 是开局准备帧（人类数据从 turn=1 起；该帧注入会被拒绝）。
            return
        inject_human_turn(
            game, hpool, int(turn_now), seats_count=hb_seats, p=hb_p,
            rng=hb_rng, learner_seat=0, stats=hb_stats,
            set_tier=bool((q or {}).get("human_board_set_tier", True)),
            fidelity=str((q or {}).get("human_board_fidelity", "board") or "board"),
            fast_inject=bool((q or {}).get("human_board_fast_inject", False)),
            strength_table=_strength_table, seat_multipliers=_seat_mults,
            resolve_pending=int((q or {}).get("human_board_resolve_pending", 0) or 0))

    # ── 载体审计（docs/_history/CARRIER_SCALING.md）：局级载体率 + 对载体施法 ──
    carrier_ids = set((q or {}).get("carrier_ids") or [])
    #: Discover 选牌先验（--discover-bias）：只对选项里含目标卡的 choose 位加常数
    q_discover_w = float((q or {}).get("discover_bias", 0.0) or 0.0)
    q_discover_targets = set((q or {}).get("discover_targets") or ())
    #: 三连/对子先验
    q_triple_w = float((q or {}).get("triple_bias", 0.0) or 0.0)
    q_buy_core_w = float((q or {}).get("buy_core_bias", 0.0) or 0.0)
    q_tgt_w = float((q or {}).get("carrier_target_bias", 0.0) or 0.0)
    q_core_ids = set((q or {}).get("core_ids") or ())
    q_bias_carriers = set((q or {}).get("bias_carrier_ids") or ())
    q_pair_freeze = bool(int((q or {}).get("pair_freeze", 0) or 0))
    q_cid2id = dict((q or {}).get("cid2id") or {})
    _froze_turn = -1
    cid2id = dict((q or {}).get("cid2id") or {})
    casts_on_carrier = 0
    carrier_shop_seen = False
    carrier_turns = 0
    upgrades = 0
    # 与 official eval（hsbg/az/train/evaluate.py）一致：**每个 pass 每个座位只走一步**。
    # 不能用 `while needs_action(p)`：引擎可能在一次 EndTurn 后立刻推进到下一回合，
    # 会把两个回合的 learner 动作记进同一行（历史 quality_monitor 的 turn 行会错位）。
    while not game.is_over() and steps < max_steps:
        _maybe_inject(int(game.turn))
        t = int(game.turn)
        if t != last_turn:
            last_turn = t
            pj = json.loads(game.player_json(0))
            bs = _board_stats(pj)
            board_ids = [cid2id.get(int(m.get("card")), "")
                         for m in (pj.get("board") or [])]
            board_carriers = [x for x in board_ids if x in carrier_ids]
            shop_carriers = []
            for slot in (pj.get("shop") or []):
                item = (slot or {}).get("item") if isinstance(slot, dict) else None
                m = item.get("Minion") if isinstance(item, dict) else None
                if isinstance(m, dict):
                    cid = cid2id.get(int(m.get("card")), "")
                    if cid in carrier_ids:
                        shop_carriers.append(cid)
            if shop_carriers:
                carrier_shop_seen = True
            if board_carriers:
                carrier_turns += 1
            turns.append({"turn": t, "strength": bs["strength"], "count": bs["count"],
                          "tier": int(pj.get("tier") or 0), "gold": int(pj.get("gold") or 0),
                          "health": int(pj.get("health") or 0),
                          "alive": bool(pj.get("alive", True)),
                          "moves": 0, "move_legal": False,
                          "board_carriers": board_carriers,
                          "shop_carrier_ids": shop_carriers,
                          "casts_on_carrier_turn": 0,
                          "board_start": [str(m.get("card")) for m in (pj.get("board") or [])],
                          "board_detail": _board_detail(pj),
                          "trinkets": pj.get("trinkets") or [],
                          "board_end": None})
        acted = False
        for p in range(8):
            if game.is_over():
                break
            # 引擎可能在 for 中途推进 turn：新回合必须在任何座位行动前注入
            _maybe_inject(int(game.turn))
            if not game.needs_action(p):
                continue
            acted = True
            steps += 1
            if p == 0:
                m = mask_from_bytes(game.legal_mask(0))
                if bool(m[196:245].any()):
                    turns[-1]["move_legal"] = True
                # ── Discover 选牌先验（--discover-bias；默认关）──────────────────
                # 只有出现 choose 合法位时才取一次 view，按选项卡 id 给对应 choose 位加 bias。
                if q_discover_w and bool(m[A_CHOOSE:A_CHOOSE + N_CHOICE].any()):
                    try:
                        _view = json.loads(game.view(0))
                        _pend = (_view.get("me") or {}).get("pending")
                        _ents = _pend if isinstance(_pend, list) else ([_pend] if _pend else [])
                        _bias = {}
                        for _e in _ents:
                            if not (isinstance(_e, dict) and str(_e.get("kind")) == "discover"):
                                continue
                            for _i, _opt in enumerate(_e.get("options") or []):
                                _cid = _card_of(_opt)
                                if _cid in q_discover_targets:
                                    _bias[A_CHOOSE + _i] = float(q_discover_w)
                            break
                        _ev = getattr(policy, "eval_fn", None)
                        if hasattr(_ev, "set_dynamic_bias"):
                            _ev.set_dynamic_bias(_bias or None)
                    except BaseException:  # noqa: BLE001 - 采集失败不影响对局
                        pass
                # ── 三连/对子先验（--triple-bias；默认关）──────────────────────
                # 必须在 decide 之前设置；与 Discover bias 合并到同一个动态向量。
                _triple_bias = {}
                if (q_triple_w > 0.0) and q_cid2id and bool(m[A_BUY:A_BUY + 8].any()):
                    try:
                        _pj_now = json.loads(game.player_json(0))
                        _triple_bias = _triple_bias_map(_pj_now, q_cid2id, q_triple_w)
                        _ev_t = getattr(policy, "eval_fn", None)
                        if _triple_bias and hasattr(_ev_t, "set_dynamic_bias"):
                            _ev_t.set_dynamic_bias(_triple_bias)
                    except BaseException:  # noqa: BLE001
                        _triple_bias = {}
                # 待选目标（施法打谁）：只有出现选择时才多取一次 view（约 0.17ms）
                pend_eids = None
                pend_carrier_eids = set()
                if carrier_ids and bool(m[30:46].any()):
                    try:
                        view = json.loads(game.view(0))
                        me_v = view.get("me") or {}
                        # 引擎 Pending::Target 的键是 targets（见 _pending_target_eids）
                        pend_eids = _pending_target_eids(me_v.get("pending") or {})
                        pend_carrier_eids = {
                            int(x.get("eid")) for x in (me_v.get("board") or [])
                            if str(x.get("id")) in carrier_ids}
                    except BaseException:  # noqa: BLE001
                        pend_eids = None
                # ── 模型+定向层（评测侧；默认 0 = 无偏置、逐位等价）──────────
                _dyn = dict(_triple_bias)
                if q_buy_core_w > 0.0:
                    try:
                        _pj3 = json.loads(game.player_json(0))
                        for _slot, _raw in enumerate((_pj3.get("shop") or [])[:8]):
                            _cid3 = _shop_card_id(_raw, q_cid2id)
                            if _cid3 in q_core_ids and bool(m[A_BUY + _slot]):
                                _dyn[A_BUY + _slot] = _dyn.get(A_BUY + _slot, 0.0) + q_buy_core_w
                    except BaseException:  # noqa: BLE001
                        pass
                if q_tgt_w > 0.0 and bool(m[A_CHOOSE:A_CHOOSE + N_CHOICE].any()):
                    try:
                        _v3 = json.loads(game.view(0))
                        _me3 = _v3.get("me") or {}
                        _o3 = _pending_target_eids(_me3.get("pending") or {})
                        _car3 = {int(x.get("eid")) for x in (_me3.get("board") or [])
                                 if str(x.get("id")) in q_bias_carriers}
                        if _o3 and _car3:
                            for _i, _tg in enumerate(_o3):
                                if (isinstance(_tg, int) and _tg in _car3
                                        and bool(m[A_CHOOSE + _i])):
                                    _dyn[A_CHOOSE + _i] = (_dyn.get(A_CHOOSE + _i, 0.0)
                                                           + q_tgt_w)
                    except BaseException:  # noqa: BLE001
                        pass
                if _dyn:
                    _evp = getattr(policy, "eval_fn", None)
                    if hasattr(_evp, "set_dynamic_bias"):
                        _evp.set_dynamic_bias(_dyn)
                _turn_pre = int(game.turn)
                a = int(policy.decide(game, 0).action)
                _ev = getattr(policy, "eval_fn", None)
                if hasattr(_ev, "set_dynamic_bias"):
                    _ev.set_dynamic_bias(None)   # 用完即清，避免污染下一决策
                # ── 三连/对子先验（--triple-bias）+ 差一张时冻结（--pair-freeze）──
                if (q_triple_w > 0.0 or q_pair_freeze) and q_cid2id:
                    try:
                        _pj = json.loads(game.player_json(0))
                        _tb = _triple_bias_map(_pj, q_cid2id, q_triple_w) if q_triple_w > 0.0 else {}
                        if _tb and hasattr(_ev, "set_dynamic_bias"):
                            pass  # 已过决策点：本轮 bias 需在 decide 前设置（见下）
                        if q_pair_freeze and int(game.turn) != _froze_turn:
                            _gold = int(_pj.get("gold") or 0)
                            _need = False
                            for _slot, _raw in enumerate(_pj.get("shop") or []):
                                _cid = _shop_card_id(_raw, q_cid2id)
                                if not _cid:
                                    continue
                                _own = sum(1 for k in ("board", "hand")
                                           for m in (_pj.get(k) or [])
                                           if q_cid2id.get(int(m.get("card") or -1), "") == _cid
                                           and not str(_cid).endswith("_G"))
                                if _own >= 2:
                                    _need = True
                                    break
                            if _need and _gold < 3 and bool(m[A_FREEZE]):
                                _froze_turn = int(game.turn)
                                a = int(A_FREEZE)          # 本回合只冻一次
                    except BaseException:  # noqa: BLE001
                        pass
                if not (0 <= a < 245 and bool(m[a])):
                    nz = np.flatnonzero(m)
                    a = int(nz[0]) if nz.size else 0
                if 196 <= a < 245:      # Move 段：196..244
                    turns[-1]["moves"] = int(turns[-1].get("moves", 0)) + 1
                if int(a) == int(A_UPGRADE):
                    # B15 V2 A3/A4：真实升级次数（每局/每回合），不依赖 policy 自报
                    upgrades += 1
                    turns[-1]["upgrade"] = int(turns[-1].get("upgrade", 0) or 0) + 1
                if pend_eids is not None and 30 <= a < 46:
                    idx = a - 30
                    if (idx < len(pend_eids) and isinstance(pend_eids[idx], int)
                            and pend_eids[idx] in pend_carrier_eids):
                        casts_on_carrier += 1
                        turns[-1]["casts_on_carrier_turn"] = int(
                            turns[-1].get("casts_on_carrier_turn", 0)) + 1
                game.step(0, a)
                # B3：按**引擎真实接受/执行**的动作计数（不是 decide 计数）
                try:
                    _note = getattr(policy, "note_execution", None)
                    if _note is not None:
                        _note(a, seat=0, turn=_turn_pre, accepted=True,
                              game=game)
                except BaseException:  # noqa: BLE001 - 诊断不影响评测
                    pass
                # 只取「learner 行动后、战斗前」的盘面，避免战斗死亡污染净盘面判定
                turns[-1]["board_end"] = _board_sig(game)
                turns[-1]["board_end_detail"] = _board_detail(
                    json.loads(game.player_json(0)))
            else:
                game.bot_play(p)
        if not acted and not game.is_over():
            break
    if not game.is_over():
        return None
    placements = list(game.placements())
    death_turn = None
    death_strength = None
    alive_rows = [row for row in turns if row["alive"]]
    if alive_rows:
        # 取死亡前最后一个「非空战团」回合；若最后一行恰好被清空（终局/战斗后），回退一格
        pick = alive_rows[-1]
        for row in reversed(alive_rows):
            if row["strength"] > 0:
                pick = row
                break
        death_turn, death_strength = pick["turn"], pick["strength"]
    _cb = _tb = 0.0
    try:
        _v4 = json.loads(game.view(0))
        _fb = (_v4.get("me") or {}).get("board") or []
        _base4 = _card_base()
        for _m4 in _fb:
            _cid4 = str(_m4.get("id") or "")
            _b4 = _base4.get(_cid4)
            if _b4 is None:
                continue
            _mult = 2 if _m4.get("golden") else 1
            _buf = max(0.0, (int(_m4.get("atk") or 0) - _mult * _b4[0])
                       + (int(_m4.get("hp") or 0) - _mult * _b4[1]))
            _tb += _buf
            if _cid4 in q_bias_carriers or _cid4 in carrier_ids:
                _cb += _buf
    except BaseException:  # noqa: BLE001
        pass
    try:
        _fb_all = [json.loads(game.player_json(p)) for p in range(8)]
        _final_max = max(
            sum(int(m.get("atk") or 0) + int(m.get("hp") or 0)
                for m in (pj.get("board") or [])) for pj in _fb_all)
        # 对局强度只认 bot 席（seat 1..7），排除 learner —— 这是「面对 bot」加权口径。
        _final_max_bot = max(
            sum(int(m.get("atk") or 0) + int(m.get("hp") or 0)
                for m in (pj.get("board") or [])) for pj in _fb_all[1:])
    except BaseException:  # noqa: BLE001
        _final_max = None
        _final_max_bot = None
    _game_turns = max((int(x["turn"]) for x in turns), default=0)
    return {"seed": int(seed),
            "placement": int(placements[0]), "death_turn": death_turn,
            "death_strength": death_strength, "turns": turns,
            "upgrades": int(upgrades),
            "game_turns": int(_game_turns),
            "final_max_strength": _final_max,
            "final_max_bot_strength": _final_max_bot,
            "carrier_buff": float(_cb), "total_buff": float(_tb),
            "carrier_buff_share": (float(_cb / _tb) if _tb > 0 else None),
            "carrier_turns": int(carrier_turns),
            "carrier_ever_on_board": bool(carrier_turns > 0),
            "carrier_shop_seen": bool(carrier_shop_seen),
            "casts_on_carrier": int(casts_on_carrier),
            "human_board": hb_stats.to_meta(),
            # 缩放诊断（目标强度 / legacy 封顶）逐局一份：aggregate 求和、求按回合中位数
            "human_scale": hb_stats.to_scale_meta()}


class _ArenaPolicy:
    """把 ``scripts/arena_agent.act`` 包成 quality_monitor 的口径（部署路径离线复现）。

    观测直接喂本地引擎当前布局的字节（layout v2：features 3317 / cards 124 / mask 245），所以必须
    ``ARENA_CARD_MAP=off``：本地 cards 已经是 37.0 下标，再走竞技场 36.6→37.0 映射
    会整体错位。守卫开关由 ``--move-guard/--move-cap/--move-repeat-limit`` 写进同名
    环境变量 —— 与线上部署**同一条代码路径**（见 docs/ARENA_GUARD.md）。

    每回合动作上限由**驱动侧**模拟竞技场的 ``context.action_limit``（默认 40，与训练
    评测路径 ``max_actions_per_turn`` 同口径）：达到上限后只允许 EndTurn。这是环境
    约束、不是 agent 逻辑；不加它，本地引擎不会像服务器那样强制结束回合，无守卫的
    策略会把 20,000 步预算刷满（truncation），短跑跑不完。
    """

    name = "arena_agent"

    def __init__(self, args) -> None:  # noqa: ANN001 - argparse.Namespace
        import scripts.arena_agent as AA
        self._AA = AA
        self._match = 0
        self._max_actions_per_turn = 40        # 竞技场 action_limit / 训练同口径
        self._turn_actions: dict = {}
        os.environ["ARENA_MODEL"] = os.path.abspath(args.checkpoint)
        os.environ["ARENA_DEVICE"] = str(args.device)
        os.environ["ARENA_CARD_MAP"] = "off"     # 本地观测已是 37.0 下标，不能映射
        os.environ["ARENA_MOVE_GUARD"] = "1" if int(args.move_guard) else "0"
        os.environ["ARENA_MOVE_CAP"] = str(int(args.move_cap))
        os.environ["ARENA_MOVE_REPEAT_LIMIT"] = str(int(args.move_repeat_limit))

    def reset(self) -> None:
        self._match += 1
        self._turn_actions = {}
        self._AA.reset_state()

    def move_guard_meta(self) -> dict:
        return self._AA.guard_meta()

    def decide(self, game, seat: int = 0):  # noqa: ANN001
        from types import SimpleNamespace
        raw = game.observe(int(seat))
        mask = mask_from_bytes(game.legal_mask(int(seat)))
        key = (int(self._match), int(seat), int(game.turn))
        n_used = int(self._turn_actions.get(key, 0)) + 1
        self._turn_actions[key] = n_used
        if n_used > self._max_actions_per_turn and bool(mask[0]):
            return SimpleNamespace(action=0, info={"forced": True})
        obs = {"features": np.frombuffer(raw[0], dtype=np.float32).copy(),
               "cards": np.frombuffer(raw[1], dtype=np.int32).copy(),
               "action_mask": mask.astype(np.uint8)}
        ctx = {"match_id": int(self._match), "seat": int(seat),
               "turn": int(game.turn)}
        return SimpleNamespace(action=int(self._AA.act(obs, ctx)), info={})


# ═══════════════════════ 评测底座：参数解析 / 逐局行 / 聚合（纯函数） ═══════════════════════


def _json_default(o: Any) -> Any:
    """JSON 兜底：numpy 标量 / 数组 -> Python 标量 / 列表；其它类型报错（不静默丢信息）。"""
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.floating):
        return float(o)
    if isinstance(o, np.bool_):
        return bool(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    raise TypeError(f"不可 JSON 序列化: {type(o).__name__}")


def save_rows(path: str, rows: list) -> int:
    """逐局原始行按 JSON Lines 落盘（先写临时文件再原子替换，不会留下半截文件）。返回行数。"""
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    tmp = f"{path}.tmp"
    n = 0
    with open(tmp, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False, default=_json_default))
            f.write("\n")
            n += 1
    os.replace(tmp, path)
    return n


def load_rows(path) -> list:
    """读回 ``--save-rows`` 的 JSON Lines（空行跳过；保持文件顺序）。"""
    out = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def _parse_split_list(args) -> list:
    """``--human-board-split``：逗号分隔 -> 小写非空列表；空串 = 不筛选（旧行为）。"""
    raw = str(getattr(args, "human_board_split", "") or "").strip()
    if not raw:
        return []
    out = [x.strip().lower() for x in raw.split(",") if x.strip()]
    if not out:
        raise ValueError("--human-board-split 为空列表（不筛选请留空）")
    return out


def _parse_float_list(raw: str, name: str) -> list:
    """逗号分隔的非负数列表。"""
    out = []
    for tok in str(raw or "").split(","):
        tok = tok.strip()
        if not tok:
            continue
        try:
            v = float(tok)
        except ValueError as exc:
            raise ValueError(f"{name} 不是数值: {tok!r}") from exc
        if not np.isfinite(v) or v < 0.0:
            raise ValueError(f"{name} 非法（需要有限且 ≥ 0）: {tok!r}")
        out.append(v)
    if not out:
        raise ValueError(f"{name} 为空")
    return out


def _load_strength_table_json(path: str) -> dict:
    """目标强度表 JSON ``{"turn": 强度}``（键可以是字符串）-> ``{int turn: float}``。"""
    if not os.path.isfile(path):
        raise ValueError(f"--human-board-strength-table 不存在: {path}")
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    if not isinstance(raw, dict):
        raise ValueError(f"--human-board-strength-table 需要 {{turn: 强度}} 的 JSON 对象: {path}")
    out: Dict[int, float] = {}
    for k, v in raw.items():
        try:
            fv = float(v)          # type: ignore[arg-type]
            fk = int(k)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"strength_table[{k!r}] 非法（需要 turn -> 数值）: {v!r}") from exc
        if not np.isfinite(fv) or fv < 0.0:
            raise ValueError(f"strength_table[{k!r}] 非法（需要有限且 ≥ 0）: {v!r}")
        out[fk] = fv
    if not out:
        raise ValueError(f"--human-board-strength-table 是空表: {path}")
    return out


def resolve_strength_mode(args) -> dict:
    """目标强度模式的参数校验与最终目标表（非法 / 与 legacy 封顶冲突 -> ``ValueError``）。

    返回 ``{"mode": none|table|level, "table", "reference_table", "level", "factor",
    "seat_multipliers", "targets": {turn: 目标强度} | None}``。``targets`` 已经乘过
    ``--human-board-strength-factor``（与 ``--human-board-level``），``_play`` 直接把它交给
    ``inject_turn(strength_table=...)``。
    """
    tbl_path = str(getattr(args, "human_board_strength_table", "") or "").strip()
    level = getattr(args, "human_board_level", None)
    factor = float(getattr(args, "human_board_strength_factor", 1.0))
    mults = _parse_float_list(
        str(getattr(args, "human_board_strength_multipliers", "1.0") or "1.0"),
        "--human-board-strength-multipliers")
    info: Dict[str, Any] = {"mode": "none", "table": None, "reference_table": None,
                            "reference_factor": None, "level": None, "factor": factor,
                            "seat_multipliers": mults, "targets": None}
    if not (tbl_path or level is not None):
        return info
    if not (np.isfinite(factor) and factor >= 0.0):
        raise ValueError(f"--human-board-strength-factor 非法: {factor!r}")
    if tbl_path and level is not None:
        raise ValueError("--human-board-strength-table 与 --human-board-level 只能给一个")
    cap_json = str(os.environ.get("HSBRSIM_HUMAN_BOARD_CAP_JSON", "") or "").strip()
    if cap_json:
        raise ValueError(
            "目标强度模式与 legacy 封顶互斥：HSBRSIM_HUMAN_BOARD_CAP_JSON="
            f"{cap_json!r} 还在生效，先 unset 它（分片评测用 --cap none）")
    if not str(getattr(args, "human_boards", "") or "") or float(args.human_board_p) <= 0.0:
        raise ValueError("目标强度模式需要 --human-boards 与 --human-board-p > 0")
    if tbl_path:
        base = _load_strength_table_json(tbl_path)
        info.update(mode="table", table=tbl_path,
                    targets={t: v * factor for t, v in sorted(base.items())})
    else:
        ref_path = str(getattr(args, "human_board_reference_table", "") or STRENGTH_REF_TABLE)
        if not os.path.isfile(ref_path):
            raise ValueError(f"--human-board-reference-table 不存在: {ref_path}")
        p90 = _load_cap_table(ref_path)
        lv = float(level)            # type: ignore[arg-type]
        if not (np.isfinite(lv) and lv >= 0.0):
            raise ValueError(f"--human-board-level 非法: {level!r}")
        # REF[turn] = max(下限, ref_factor × 表[turn])；目标 = L × REF × factor。
        # ref_factor 默认 1.15（参考表是 B13 的 p90，即现行封顶的数值）；以人类强度为参照的阶梯
        # （参考表 data/human_reference_p50.json = 10k+ MMR 玩家回合末战团强度的中位数）用 1.0。
        _rf_raw = getattr(args, "human_board_reference_factor", None)
        ref_factor = STRENGTH_REF_FACTOR if _rf_raw is None else float(_rf_raw)
        if not (np.isfinite(ref_factor) and ref_factor > 0.0):
            raise ValueError(f"--human-board-reference-factor 非法: {ref_factor!r}")
        info.update(mode="level", reference_table=ref_path, reference_factor=ref_factor, level=lv,
                    targets={t: max(STRENGTH_REF_FLOOR, ref_factor * v) * lv * factor
                             for t, v in sorted(p90.items())})
    return info


def _cap_env() -> dict:
    """legacy 封顶的环境变量与实际生效值（面板 JSON 落盘用；取值逻辑同 ``_cap_human_board``）。"""
    path = str(os.environ.get("HSBRSIM_HUMAN_BOARD_CAP_JSON", "") or "").strip()
    try:
        factor = float(os.environ.get("HSBRSIM_HUMAN_BOARD_CAP_FACTOR", "1.15") or 1.15)
    except (TypeError, ValueError):
        factor = 1.15
    try:
        floor = float(os.environ.get("HSBRSIM_HUMAN_BOARD_CAP_FLOOR", "5.0") or 5.0)
    except (TypeError, ValueError):
        floor = 5.0
    return {"on": bool(path), "json": path or None, "factor": factor, "floor": floor}


def engine_provenance() -> dict:
    """引擎二进制的来源：路径、sha256、构建指纹、数据版本（写进面板 JSON，评测证据可追溯）。"""
    try:
        import hsbg_engine as E
        core = getattr(E, "_core", None)
        path = str(getattr(core, "__file__", "") or "")
        sha = ""
        if path and os.path.isfile(path):
            h = hashlib.sha256()
            with open(path, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
            sha = h.hexdigest()
        out: Dict[str, Any] = {"module": str(E.__file__), "core": path,
                               "core_sha256": sha, "data_info": dict(E.data_info())}
        try:
            bi = E.build_info()
            out["build_source_hash"] = bi.get("source_hash")
            out["build_profile"] = bi.get("profile")
        except BaseException:  # noqa: BLE001
            pass
        for name in ("source_hash", "build_is_current"):
            try:
                out[name] = getattr(E, name)()
            except BaseException:  # noqa: BLE001
                out[name] = None
        return out
    except BaseException as exc:  # noqa: BLE001
        return {"error": repr(exc)[:200]}


def _env_off(name: str) -> bool:
    raw = (os.environ.get(name, "") or "").strip().lower()
    if raw in ("", "0", "false", "no", "off"):
        return True
    try:
        return float(raw) == 0.0
    except ValueError:
        return False


#: 硬行为改写相关的环境变量（全部关闭才叫 panel_free；upgrade soft bias 不在其列）。
_HARD_REWRITE_ENV = (
    "HSBRSIM_FORCE_UPGRADE", "HSBRSIM_FORCE_UPGRADE_MAX_TIER", "HSBRSIM_FORCE_UPGRADE_CURVE",
    "HSBRSIM_COMP_BUY_BIAS", "HSBRSIM_COMP_BUY_PARTNER",
    "HSBRSIM_COMP_PLAN_W", "HSBRSIM_COMP_PLAN_KEEP_W",
    "HSBRSIM_COMP_PLAN_ROLL_W", "HSBRSIM_COMP_RERANK_K",
    "HSBRSIM_COMP_STEP_REWARD")


def _ban_ids_from_env() -> list:
    _ban_raw = ",".join(str(x) for x in
                        (os.environ.get("HSBRSIM_BAN_TRINKETS", "") or "").split(",")
                        if str(x).strip())
    return [x.strip() for x in _ban_raw.split(",") if x.strip()]


def _count_ban_hits(rows: list, ban_ids: list) -> int:
    _ban_set = set(ban_ids)
    hits = 0
    for r in rows:
        for t in r.get("turns") or []:
            for tid in t.get("trinkets") or []:
                if isinstance(tid, dict):
                    tid = tid.get("id", tid.get("card", tid.get("cid")))
                if tid is None:
                    continue
                if str(tid) in _ban_set:
                    hits += 1
    return hits


def _scaling_panel(rows: list) -> dict:
    """缩放诊断：模式、缩放次数、落到下限的次数、逐回合「缩放前 / 目标 / 缩放后」的中位数与 p90。

    数据来自每行的 ``human_scale``（``HumanBoardStats.to_scale_meta``）；旧行文件没有这个键时
    各计数为 0、``by_turn`` 为空。目标强度模式的事件带第 4 项 ``floored``（0/1）。
    """
    keys = ("human_scale_count", "human_scale_changed", "human_scale_floored",
            "human_scale_nearest_table", "human_cap_evaluated")
    sums = {k: 0 for k in keys}
    mode = ""
    by_turn: Dict[int, list] = {}
    for r in rows:
        hs = r.get("human_scale") if isinstance(r, dict) else None
        if not isinstance(hs, dict):
            continue
        for k in keys:
            sums[k] += int(hs.get(k, 0) or 0)
        if hs.get("human_scale_mode"):
            mode = str(hs["human_scale_mode"])
        for t, ev in (hs.get("human_scale_by_turn") or {}).items():
            by_turn.setdefault(int(t), []).extend(ev)
    per_turn = []
    for t in sorted(by_turn):
        ev = by_turn[t]
        b = np.asarray([float(e[0]) for e in ev], dtype=np.float64)
        g = np.asarray([float(e[1]) for e in ev], dtype=np.float64)
        a = np.asarray([float(e[2]) for e in ev], dtype=np.float64)
        per_turn.append({
            "turn": int(t), "n": int(len(ev)),
            "changed": int(np.sum(a != b)),
            "floored": int(sum(1 for e in ev if len(e) > 3 and e[3])),
            "before_p50": float(np.percentile(b, 50)),
            "before_p90": float(np.percentile(b, 90)),
            "target_p50": float(np.percentile(g, 50)),
            "target_p90": float(np.percentile(g, 90)),
            "after_p50": float(np.percentile(a, 50)),
            "after_p90": float(np.percentile(a, 90)),
            # 缩放幅度：after / before 的中位数（< 1 缩小、> 1 放大）
            "ratio_p50": float(np.percentile(a / b, 50)),
        })
    out: Dict[str, Any] = {"mode": mode}
    out.update(sums)
    out["by_turn"] = per_turn
    return out


def _rejects_panel(rows: list) -> dict:
    """注入拒绝原因的计数（跨行求和）、拒绝占比与若干样本（以前聚合时被丢弃）。"""
    reasons: Dict[str, int] = {}
    attempt = rejected = 0
    samples: list = []
    for r in rows:
        hb = r.get("human_board") if isinstance(r, dict) else None
        if not isinstance(hb, dict):
            continue
        attempt += int(hb.get("human_board_attempt", 0) or 0)
        rejected += int(hb.get("human_board_rejected", 0) or 0)
        for k, v in (hb.get("human_board_rejected_by_reason") or {}).items():
            reasons[str(k)] = reasons.get(str(k), 0) + int(v)
        for x in (hb.get("human_board_last_rejected") or []):
            if len(samples) < 16:
                samples.append(list(x))
    return {"attempt": int(attempt), "rejected": int(rejected),
            "rejected_share": (float(rejected) / attempt if attempt else None),
            "by_reason": {str(k): int(v) for k, v in
                          sorted(reasons.items(), key=lambda kv: (-int(kv[1]), kv[0]))},
            "last_rejected": samples}


def build_context(args, *, policy, hb_on: bool, carrier_ids, hb_pool=None,
                  strength: Optional[dict] = None, hb_splits: Optional[list] = None) -> dict:
    """聚合所需的全部标量与来源信息（可 JSON 序列化；``aggregate`` 只读它，不再碰环境/策略）。

    - 阈值/口径：来自 ``args``（move guard、加权、长强子集、human-board 面板参数……）；
    - 校准表：``--calibration`` 的内容；
    - 载体清单：``carrier_ids``；
    - 环境变量派生的开关（``panel_free``、ban、``free_config``、cap）：**在这里读一次**；
    - 策略级统计（换位守卫 meta、推理期搜索 stats）：进程内累计，不属于逐局行；
    - 来源：库 ``stats()``（含 ``splits``）、目标强度模式、引擎二进制、命令行。
    """
    calib = {}
    if os.path.isfile(str(getattr(args, "calibration", "") or "")):
        with open(args.calibration, "r", encoding="utf-8") as f:
            calib = json.load(f)
    move_guard = bool(int(args.move_guard))
    has_stats = hasattr(policy, "stats")
    ctx: Dict[str, Any] = {
        "checkpoint": args.checkpoint,
        "policy": args.policy,
        "seed_base": int(args.seed_base),
        "policy_rng": str(getattr(args, "policy_rng", "legacy") or "legacy"),
        "move_guard": move_guard,
        "move_cap": int(args.move_cap),
        "move_repeat_limit": int(args.move_repeat_limit),
        "upgrade_bias_w": getattr(args, "upgrade_bias_w", None),
        "weight_alpha": float(getattr(args, "weight_alpha", 0.5) or 0.5),
        "weight_beta": float(getattr(args, "weight_beta", 0.5) or 0.5),
        "longstrong_quantile": float(getattr(args, "longstrong_quantile", 0.75) or 0.75),
        "dump_boards": bool(int(getattr(args, "dump_boards", 0) or 0)),
        "buy_core_bias": float(getattr(args, "buy_core_bias", 0.0) or 0.0),
        "carrier_target_bias": float(getattr(args, "carrier_target_bias", 0.0) or 0.0),
        "human_board_on": bool(hb_on),
        "human_board_seats": int(args.human_board_seats),
        "human_board_p": float(args.human_board_p),
        "human_board_sample": str(args.human_board_sample),
        "human_board_fidelity": str(args.human_board_fidelity),
        "human_board_split": list(hb_splits or []),
        "human_board_fast_inject": bool(int(getattr(args, "human_board_fast_inject", 0) or 0)),
        "human_board_resolve_pending": int(getattr(args, "human_board_resolve_pending", 0) or 0),
        "carrier_ids": sorted(carrier_ids or []),
        "calibration": calib,
        # ── 环境变量派生（aggregate 是纯函数：这里读一次，之后不再碰环境）──
        "panel_free": bool(all(_env_off(k) for k in _HARD_REWRITE_ENV)
                           and int(args.move_guard) == 0),
        "ban_ids": _ban_ids_from_env(),
        "free_config": {
            "upgrade_bias_w": getattr(args, "upgrade_bias_w", None),
            "comp_plan_w": (os.environ.get("HSBRSIM_COMP_PLAN_W", "") or ""),
            "comp_plan_keep_w": (os.environ.get(
                "HSBRSIM_COMP_PLAN_KEEP_W", "") or ""),
            "force_upgrade": (os.environ.get(
                "HSBRSIM_FORCE_UPGRADE", "") or ""),
            # 按曲线强制升本（D-20261124-16）：训练与评测同源，面板里记下用的是哪条曲线
            "force_upgrade_curve": (os.environ.get("HSBRSIM_FORCE_UPGRADE_CURVE", "") or ""),
        },
        "cap": _cap_env(),
        # ── 策略级统计（进程内累计，不属于逐局行）──
        "move_guard_meta": policy.move_guard_meta(),
        "infer_search_stats": (dict(policy.stats()) if has_stats
                               else {"search_enabled": 0, "search_calls": 0,
                                     "mean_ms_per_call": None}),
        # ── 来源信息 ──
        "human_board_pool": (hb_pool.stats() if hb_pool is not None else None),
        "strength": dict(strength or {}),
        "engine": engine_provenance(),
        "argv": [str(x) for x in sys.argv[1:]],
        "python": sys.executable,
    }
    # 统一成 JSON 形态（int 键 -> str 键、numpy 标量 -> Python 标量）：落盘再读回后逐键相同
    return json.loads(json.dumps(ctx, ensure_ascii=False, default=_json_default))


def aggregate(rows: list, ctx: dict) -> dict:
    """把逐局原始行聚合成完整的面板输出（**纯函数**）。

    ``rows``：``_play`` 返回的逐局行（内存里的，或 ``--save-rows`` 落盘再读回的）；
    ``ctx``：聚合所需的全部标量与来源信息（见 :func:`build_context`）——载体清单、阈值、
    校准表、环境变量派生的开关、注入统计的口径、策略级统计。本函数不读环境变量、不碰策略
    对象，因此同一批行 + 同一份 ctx ⇒ 输出逐键相同；分片评测把各分片的行按 seed 排序后
    调用它，就得到与单进程同构的面板（``scripts/eval_panel_sharded.py``）。

    改动前的 91 个旧键取值与键序都不变（注入计数改为逐行携带、在这里求和）；
    新增键（``seeds`` / ``human_board_scaling`` / ``human_board_rejects`` / 来源信息）追加在末尾。
    """
    args_policy = str(ctx.get("policy") or "")
    move_guard = bool(ctx.get("move_guard"))
    hb_on = bool(ctx.get("human_board_on"))
    hb_p = float(ctx.get("human_board_p", 0.0))
    carrier_ids = list(ctx.get("carrier_ids") or [])
    calib = dict(ctx.get("calibration") or {})
    # 聚合：每 turn 的强度分位
    by_turn: dict[int, list[int]] = {}
    deaths: dict[int, list[int]] = {}
    tiers: dict[int, list[int]] = {}
    golds: dict[int, list[int]] = {}
    turn_moves: dict[int, list[int]] = {}
    all_turn_moves: list[int] = []
    net_unchanged = 0
    net_measured = 0
    move_legal_turns = 0
    move_turns = 0
    net_unchanged_move_turns = 0
    for r in rows:
        for row in r["turns"]:
            by_turn.setdefault(row["turn"], []).append(row["strength"])
            tiers.setdefault(row["turn"], []).append(row["tier"])
            golds.setdefault(row["turn"], []).append(row["gold"])
            n_mv = int(row.get("moves", 0) or 0)
            all_turn_moves.append(n_mv)
            turn_moves.setdefault(row["turn"], []).append(n_mv)
            if bool(row.get("move_legal")):
                move_legal_turns += 1
            if n_mv > 0:
                move_turns += 1
            be, bs = row.get("board_end"), row.get("board_start")
            if be is not None and bs is not None:
                net_measured += 1
                same = list(be) == list(bs)
                if same:
                    net_unchanged += 1
                if n_mv > 0 and same:
                    net_unchanged_move_turns += 1
        dt = r["death_turn"] or 0
        if r["placement"] > 1 and r["death_strength"] is not None:
            deaths.setdefault(dt, []).append(r["death_strength"])
    summary = []
    for t in sorted(by_turn):
        v = np.asarray(by_turn[t])
        tv = np.asarray(tiers[t], dtype=np.int64)
        real = (calib.get(str(t)) or {}).get("real") or {}
        summary.append({
            "turn": t, "n": int(v.size),
            "ours_p50": float(np.percentile(v, 50)), "ours_p90": float(np.percentile(v, 90)),
            "ours_max": float(v.max()),
            "real_p50": real.get("p50"), "real_p75": real.get("p75"), "real_p90": real.get("p90"),
            "ratio_p50": (float(np.percentile(v, 50)) / real["p50"]) if real.get("p50") else None,
            "tier_p50": float(np.percentile(tiers[t], 50)),
            # tier≥5 / ≥6 比例（本 turn 全部局）：DPO A/B 的主判据之一
            "tier_ge5_ratio": float(np.mean(tv >= 5)),
            "tier_ge6_ratio": float(np.mean(tv >= 6)),
            "gold_p50": float(np.percentile(golds[t], 50)),
            "moves_mean": float(np.mean(turn_moves[t])),
            "moves_max": int(np.max(turn_moves[t])),
        })
    if deaths:
        all_deaths = [s for v in deaths.values() for s in v]
        death_turns = [t for t, v in deaths.items() for _ in v]
    else:
        all_deaths, death_turns = [], []
    # ── 对手强度对照指标（docs/_history/BOARD_RAMP.md §4）───────────────────────────
    # 「存活到 t12」= **learner 还活着的最大回合** >= 12。注意不能用「局的最大回合」：
    # learner 死后 bot 之间会继续打，局可以到 t15 —— 那样存活率恒 ~1，测不出强度差。
    # 「tier>=4」给两种口径：
    #   tier_ge4_ratio      = 局级（该局 learner 最大 tier >= 4，ramp 门控用）
    #   tier_ge4_turn_ratio = 回合级（tier>=4 的 learner 回合占比，对齐「t1..t6 回合数」
    #                         口径的 s15 证据；分母只算 learner 存活回合）
    alive_turns = [max((int(x["turn"]) for x in r["turns"] if bool(x.get("alive", True))),
                       default=0) for r in rows]
    game_turns = [max((int(x["turn"]) for x in r["turns"]), default=0) for r in rows]
    # ── 加权对局指标（长度 + **bot 强度**；只对纯 bot 对局生效）─────────────
    # 用户口径：加权只用于「面对 bot」的长且强对局；human-board 面板不加权。
    weighted_out = None
    if rows and not hb_on:
        try:
            weighted_out = weighted_eval_summary(
                [int(r["placement"]) for r in rows],
                [float(r.get("game_turns") or 0) for r in rows],
                [float(r.get("final_max_bot_strength") or 0) for r in rows],
                alpha=float(ctx.get("weight_alpha", 0.5) or 0.5),
                beta=float(ctx.get("weight_beta", 0.5) or 0.5),
                num_players=8)
        except BaseException:  # noqa: BLE001 - 加权指标不阻塞主评测
            weighted_out = None
    # ── 长且强子集（长度 + bot 强度都进前 25%）─────────────────────────────
    longstrong_out = None
    if rows and not hb_on:
        try:
            longstrong_out = long_strong_subset(
                [int(r["placement"]) for r in rows],
                [float(r.get("game_turns") or 0) for r in rows],
                [float(r.get("final_max_bot_strength") or 0) for r in rows],
                quantile=float(ctx.get("longstrong_quantile", 0.75) or 0.75))
        except BaseException:  # noqa: BLE001 - 子集指标不阻塞主评测
            longstrong_out = None
    max_tiers = [max((int(x["tier"]) for x in r["turns"]), default=0) for r in rows]
    tier_turn_hist: dict[int, int] = {}
    for r in rows:
        for x in r["turns"]:
            if not bool(x.get("alive", True)):
                continue          # learner 已死：这些回合不反映「活到后期」
            k = int(x["tier"])
            tier_turn_hist[k] = tier_turn_hist.get(k, 0) + 1
    n_turns = int(sum(tier_turn_hist.values()))
    tier_ge4_turns = int(sum(v for k, v in tier_turn_hist.items() if k >= 4))
    # 注入计数：每行带一份（HumanBoardStats.to_meta），这里按 human_board_ 前缀求和
    hb_sum: dict = {}
    for r in rows:
        for k, v in (r.get("human_board") or {}).items():
            if isinstance(v, int) and not isinstance(v, bool) and k.startswith("human_board_"):
                hb_sum[k] = int(hb_sum.get(k, 0)) + int(v)
    human_board_out = dict(hb_sum, seats=int(ctx.get("human_board_seats", 2) or 2),
                           p=hb_p,
                           sample=str(ctx.get("human_board_sample", "auto")),
                           fidelity=str(ctx.get("human_board_fidelity", "board")),
                           on=hb_on)
    # ── B15 V2 A 项面板证据：free / bot-only / clean 三个显式字段 ──────────
    # panel_free = 所有**硬行为改写**关闭（upgrade soft bias 允许 >0；它不是硬规则）
    panel_free = bool(ctx.get("panel_free")) and not move_guard
    bot_only = bool(not hb_on and hb_p <= 0.0 and args_policy == "selfplay")
    _ban_ids = [str(x) for x in (ctx.get("ban_ids") or [])]
    _ban_hits = _count_ban_hits(rows, _ban_ids)
    clean = bool("BG36_MagicItem_414" in _ban_ids and _ban_hits == 0)
    _fc = dict(ctx.get("free_config") or {})
    out = {"checkpoint": ctx.get("checkpoint"), "games": len(rows),
           "policy": args_policy,
           "panel_free": bool(panel_free),
           "bot_only": bool(bot_only),
           "clean": bool(clean),
           "ban_ids": list(_ban_ids),
           "ban_hits": int(_ban_hits),
           "free_config": {
               "upgrade_bias_w": _fc.get("upgrade_bias_w", None),
               "comp_plan_w": _fc.get("comp_plan_w", ""),
               "comp_plan_keep_w": _fc.get("comp_plan_keep_w", ""),
               "force_upgrade": _fc.get("force_upgrade", ""),
               # 按曲线强制升本时记下曲线（D-20261124-16）；旧规则 / 关着时是空串
               "force_upgrade_curve": _fc.get("force_upgrade_curve", ""),
           },
           "seed_base": int(ctx.get("seed_base", 0)),
           "weighted": weighted_out,
           "longstrong": longstrong_out,
           "placements": [r["placement"] for r in rows],
           "mean_rank": float(np.mean([r["placement"] for r in rows])) if rows else None,
           "top4": float(np.mean([r["placement"] <= 4 for r in rows])) if rows else None,
           "win": float(np.mean([r["placement"] == 1 for r in rows])) if rows else None,
           # B15 V2 A 项（soft upgrade bias）free 验收：升级次数 / 0 升级局 / t12 tier
           "upgrades_total": int(sum(int(r.get("upgrades", 0) or 0) for r in rows)),
           "upgrades_per_game_mean": (float(np.mean(
               [int(r.get("upgrades", 0) or 0) for r in rows])) if rows else None),
           "games_zero_upgrade_ratio": (float(np.mean(
               [int(r.get("upgrades", 0) or 0) == 0 for r in rows]))
               if rows else None),
           "tier_ge3_t12_ratio": (float(np.mean(
               [any(int(x.get("turn", 0)) == 12 and int(x.get("tier", 0)) >= 3
                    and bool(x.get("alive", True)) for x in r["turns"]) for r in rows]))
               if rows else None),
           "tier_ge3_t15_ratio": (float(np.mean(
               [any(int(x.get("turn", 0)) == 15 and int(x.get("tier", 0)) >= 3
                    and bool(x.get("alive", True)) for x in r["turns"]) for r in rows]))
               if rows else None),
           "tier_ge4_t15_ratio": (float(np.mean(
               [any(int(x.get("turn", 0)) == 15 and int(x.get("tier", 0)) >= 4
                    and bool(x.get("alive", True)) for x in r["turns"]) for r in rows]))
               if rows else None),
           "health_p50_t8": (float(np.percentile(
               [int(x.get("health", 0)) for r in rows for x in r["turns"]
                if int(x.get("turn", 0)) == 8], 50))
               if any(int(x.get("turn", 0)) == 8 for r in rows for x in r["turns"])
               else None),
           "health_p50_t12": (float(np.percentile(
               [int(x.get("health", 0)) for r in rows for x in r["turns"]
                if int(x.get("turn", 0)) == 12], 50))
               if any(int(x.get("turn", 0)) == 12 for r in rows for x in r["turns"])
               else None),
           "death_turn_hist": {str(t): len(v) for t, v in sorted(deaths.items())},
           "death_strength_p50": float(np.percentile(all_deaths, 50)) if all_deaths else None,
           "death_strength_mean": float(np.mean(all_deaths)) if all_deaths else None,
           "by_turn": summary,
           "death_turn_p50": float(np.percentile(death_turns, 50)) if death_turns else None,
           # ── 换位去抖（guard）指标 ──
           "move_guard": move_guard,
           "move_cap": int(ctx.get("move_cap", 3)),
           "move_repeat_limit": int(ctx.get("move_repeat_limit", 2)),
           "turns_total": int(len(all_turn_moves)),
           "move_actions_total": int(sum(all_turn_moves)),
           "moves_per_turn_mean": (float(np.mean(all_turn_moves))
                                   if all_turn_moves else 0.0),
           "moves_per_turn_p50": (float(np.percentile(all_turn_moves, 50))
                                  if all_turn_moves else 0.0),
           "moves_per_turn_p90": (float(np.percentile(all_turn_moves, 90))
                                  if all_turn_moves else 0.0),
           "moves_per_turn_max": int(np.max(all_turn_moves)) if all_turn_moves else 0,
           "turns_with_move": int(sum(1 for v in all_turn_moves if v > 0)),
           "turns_with_move_ratio": (float(np.mean([1.0 if v > 0 else 0.0
                                                    for v in all_turn_moves]))
                                     if all_turn_moves else 0.0),
           "move_legal_turns": int(move_legal_turns),
           "moves_per_move_legal_turn_mean": (float(sum(all_turn_moves))
                                              / move_legal_turns
                                              if move_legal_turns else 0.0),
           "move_turns": int(move_turns),
           "moves_per_move_turn_mean": (float(sum(all_turn_moves)) / move_turns
                                       if move_turns else 0.0),
           "net_board_unchanged_turns": int(net_unchanged),
           "net_board_unchanged_measured": int(net_measured),
           "net_board_unchanged_ratio": (float(net_unchanged) / net_measured
                                         if net_measured else 0.0),
           "net_board_unchanged_move_turns": int(net_unchanged_move_turns),
           "net_board_unchanged_move_ratio": (float(net_unchanged_move_turns)
                                              / move_turns if move_turns else 0.0),
           "tier_p50_t9": (next((row["tier_p50"] for row in summary
                                 if row["turn"] == 9), None)),
           "tier_p50_t12": (next((row["tier_p50"] for row in summary
                                  if row["turn"] == 12), None)),
           "tier_p50_t15": (next((row["tier_p50"] for row in summary
                                  if row["turn"] == 15), None)),
           # tier≥5 比例（turn 9/12/15）：upgrade DPO 的主判据（docs/_history/DPO_UPGRADE.md）
           "tier_ge5_t9": (next((row["tier_ge5_ratio"] for row in summary
                                 if row["turn"] == 9), None)),
           "tier_ge5_t12": (next((row["tier_ge5_ratio"] for row in summary
                                  if row["turn"] == 12), None)),
           "tier_ge5_t15": (next((row["tier_ge5_ratio"] for row in summary
                                  if row["turn"] == 15), None)),
           # 战团强度比（ours_p50 / real_p50，turn 9/12/15）
           "strength_ratio_t9": (next((row["ratio_p50"] for row in summary
                                       if row["turn"] == 9), None)),
           "strength_ratio_t12": (next((row["ratio_p50"] for row in summary
                                        if row["turn"] == 12), None)),
           "strength_ratio_t15": (next((row["ratio_p50"] for row in summary
                                        if row["turn"] == 15), None)),
           "move_guard_meta": dict(ctx.get("move_guard_meta") or {}),
           # ── 推理期搜索（--infer-search；关闭时保留同名字段便于 A/B 对齐）──
           "infer_search": (dict(ctx.get("infer_search_stats") or
                                 {"search_enabled": 0, "search_calls": 0,
                                  "mean_ms_per_call": None})) | {
               "strength_t12_p50": next((row["ours_p50"] for row in summary
                                         if row["turn"] == 12), None),
               "strength_t15_p50": next((row["ours_p50"] for row in summary
                                         if row["turn"] == 15), None)},
           # ── 对手强度对照（docs/_history/BOARD_RAMP.md §4；human_board_p=0 时指标为空）──
           "survive_t12_ratio": (float(np.mean([t >= 12 for t in alive_turns]))
                                 if alive_turns else None),
           "survive_t15_ratio": (float(np.mean([t >= 15 for t in alive_turns]))
                                 if alive_turns else None),
           # 逐局数组：upgrade accept 的配对 bootstrap 用（同 seed 面板可比）
           "upgrades_per_game": [int(r.get("upgrades", 0) or 0) for r in rows],
           "alive_turns": [int(t) for t in alive_turns],
           "tier_ge4_ratio": (float(np.mean([t >= 4 for t in max_tiers]))
                              if max_tiers else None),
           "tier_ge4_turn_ratio": (float(tier_ge4_turns) / n_turns
                                   if n_turns else None),
           "tier_turn_hist": {str(k): int(v) for k, v in sorted(tier_turn_hist.items())},
           "max_tier_p50": (float(np.percentile(max_tiers, 50)) if max_tiers else None),
           "learner_turn_p50": (float(np.percentile(alive_turns, 50))
                                if alive_turns else None),
           "game_turn_p50": (float(np.percentile(game_turns, 50))
                             if game_turns else None),
           "turns_alive_total": n_turns,
           "human_board": human_board_out}
    _cbs = [r.get("carrier_buff_share") for r in rows
            if r.get("carrier_buff_share") is not None]
    out["carrier_buff_share_mean"] = float(np.mean(_cbs)) if _cbs else None
    out["carrier_buff_share_p50"] = float(np.percentile(_cbs, 50)) if _cbs else None
    out["carrier_buff_p50"] = (float(np.percentile([r.get("carrier_buff") or 0
                                                    for r in rows], 50)) if rows else None)
    out["buy_core_bias"] = float(ctx.get("buy_core_bias", 0.0) or 0.0)
    out["carrier_target_bias"] = float(ctx.get("carrier_target_bias", 0.0) or 0.0)
    out.update(_carrier_panel(rows, carrier_ids))
    # 可选：每局最后盘面（默认关闭 -> 不新增键，旧输出逐字节兼容）
    if bool(ctx.get("dump_boards")):
        _boards = []
        for r in rows:
            _tr = [t for t in (r.get("turns") or []) if t.get("board_end")]
            _last = _tr[-1] if _tr else {}
            _boards.append({
                "placement": int(r["placement"]),
                "death_turn": r.get("death_turn"),
                "turn": _last.get("turn"),
                "tier": _last.get("tier"),
                "strength": _last.get("strength"),
                "board": list(_last.get("board_end") or []),
                "board_detail": list(_last.get("board_end_detail") or []),
                "trinkets": _last.get("trinkets") or [],
            })
        out["boards"] = _boards
    # ── 评测底座新增键（旧键到此为止，一律不变）────────────────────────────
    out["seeds"] = ([int(r["seed"]) for r in rows]
                    if rows and all("seed" in r for r in rows) else None)
    out["policy_rng"] = str(ctx.get("policy_rng") or "legacy")
    out["human_board_split"] = list(ctx.get("human_board_split") or [])
    out["human_board_fast_inject"] = bool(ctx.get("human_board_fast_inject"))
    out["strength"] = dict(ctx.get("strength") or {})
    out["cap"] = dict(ctx.get("cap") or {})
    out["human_board_rng"] = {
        "human_board_scheme": "random.Random(seed*1000003+17)",
        "policy_scheme": ("reseed(seed*1000003+5)" if out["policy_rng"] == "per_game"
                          else "process stream: default_rng(seed_base)")}
    out["human_board_pool"] = (dict(ctx["human_board_pool"])
                               if isinstance(ctx.get("human_board_pool"), dict) else None)
    out["human_board_scaling"] = _scaling_panel(rows)
    out["human_board_rejects"] = _rejects_panel(rows)
    out["engine"] = dict(ctx.get("engine") or {})
    out["argv"] = [str(x) for x in (ctx.get("argv") or [])]
    out["python"] = str(ctx.get("python") or "")
    # 注入前先清掉席位待定选择的次数上限（0 = 不做；D-20261124-13）。口径的一部分：与没开的面板不可比
    out["human_board_resolve_pending"] = int(ctx.get("human_board_resolve_pending") or 0)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--checkpoint", default="runs/b15_16m_dynamic_frozen_block2/model.pt")
    ap.add_argument("--arch", default="entity")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--games", type=int, default=256)
    ap.add_argument("--seed-base", type=int, default=520000)
    ap.add_argument("--max-steps", type=int, default=20000)
    ap.add_argument("--calibration", default="data/real_library/strength_calibration.json")
    ap.add_argument("--policy", default="selfplay", choices=("selfplay", "arena"),
                    help="selfplay=训练侧策略（默认）；arena=走 scripts/arena_agent.act "
                         "的部署路径（换位守卫默认开，见 docs/ARENA_GUARD.md）")
    ap.add_argument("--move-guard", type=int, default=0, choices=[0, 1],
                    help="1=评测时也启用换位去抖守卫（默认 0=纯模型行为）")
    ap.add_argument("--move-cap", type=int, default=3,
                    help="每回合换位次数上限（仅 --move-guard 1 时生效；默认 3）")
    ap.add_argument("--move-repeat-limit", type=int, default=2,
                    help="同一 (from,to) 本回合出现 >=N 次后屏蔽（默认 2）")
    ap.add_argument("--upgrade-bias-w", type=float, default=None,
                    help="B15 升本 soft bias 强度（None=由 env/默认解析；0=关闭）")
    ap.add_argument("--upgrade-bias-tempo-curve", default=None,
                    help="turn/tier q50 参考曲线 JSON（缺失 -> 组件保守返回 missing）")
    ap.add_argument("--out", default="runs/quality/quality.json")
    ap.add_argument("--dump-boards", type=int, default=0, choices=[0, 1],
                    help="1=在输出 JSON 里附加每局最后盘面（boards），供 comp_match / "
                         "阵容一致性分析；默认 0=输出 schema 与旧版完全一致。")
    ap.add_argument("--action-logit-bias", default="",
                    help="eval-only bounded logit bias, format `action:weight[,...]` "
                         "(e.g. `upgrade:0.25` or `3:0.5`); alias: upgrade=3, "
                         "end=0, refresh=1, freeze=2. Empty = no wrapper (bit-identical).")
    ap.add_argument("--discover-bias", type=float, default=0.0,
                    help="Discover 选牌先验（默认 0=关闭）：选项里含目标卡（放大器/引擎卡）时，"
                         "给对应 choose 位加该常数（只加不减、只对合法项）")
    ap.add_argument("--discover-targets", default="amp,engine",
                    help="Discover 目标卡集合：amp / engine / all / 逗号分隔卡 id（默认 amp,engine）")
    ap.add_argument("--triple-bias", type=float, default=0.0,
                    help="三连/对子先验（默认 0=关闭）：商店里有能凑三连(+2W)/对子(+W)的同名牌时，"
                         "给对应 buy 位加常数（只加不减、只对合法项）")
    ap.add_argument("--pair-freeze", type=int, default=0, choices=[0, 1],
                    help="1=有对子/差一张三连且买不起第三张时，本回合执行一次 freeze")
    ap.add_argument("--carriers", default="data/scaling/carriers.json",
                    help="载体清单（docs/_history/CARRIER_SCALING.md）；缺失时自动构建")
    ap.add_argument("--carrier-audit", type=int, default=1, choices=[0, 1],
                    help="1=面板里带 carrier_encounter_rate / casts_on_carrier_mean / "
                         "r(载体回合数, Σ12)")
    # ── 加权对局指标（长度 + 终局强度）：0.5/0.5 = 各占一半 ──
    ap.add_argument("--weight-alpha", type=float, default=0.5,
                    help="对局长度在权重中的占比（默认 0.5）")
    ap.add_argument("--weight-beta", type=float, default=0.5,
                    help="对局强度（终局最强盘面 Σ）在权重中的占比（默认 0.5）")
    ap.add_argument("--longstrong-quantile", type=float, default=0.75,
                    help="长且强子集的分位阈值（默认 0.75 = turns 与强度都进前 25%%；"
                         "输出 longstrong.n/mean_rank/top4/win）")
    # ── 对手强度（人类战团注入）：默认关闭 -> 与旧版逐位一致 ──
    #    与训练采集同一条注入路径（human_board_pool.inject_turn），用于对照
    #    「1 席 vs 2 席」「不同分位」下的存活率 / tier 分布（docs/_history/BOARD_RAMP.md §4）。
    ap.add_argument("--human-boards", default="",
                    help="人类战团 JSONL（空=不用；建议 "
                         "data/real_library/library_real_quasi_full.jsonl）")
    ap.add_argument("--human-board-p", type=float, default=0.0,
                    help="每个候选座位每回合注入概率（默认 0=关闭）")
    ap.add_argument("--human-board-seats", type=int, default=2,
                    help="每回合随机抽几个非 learner 座位注入（默认 2）")
    ap.add_argument("--human-board-sample", default="auto",
                    choices=["auto", "p50", "p75", "p90", "max"],
                    help="桶内分位（默认 auto=按 turn 走难度曲线）")
    ap.add_argument("--human-board-set-tier", type=int, default=1, choices=[0, 1],
                    help="1=同时写入按 turn 派生的酒馆等级（默认 1）")
    ap.add_argument("--human-board-fidelity", default="board",
                    choices=["board", "hand", "full"],
                    help="board=board-only（默认）；full=board+hand+可推断 counters"
                         "（需要准完整库）")
    ap.add_argument("--human-board-fast-inject", type=int, default=0, choices=[0, 1],
                    help="1=快速注入路径（与默认路径逐位等价，默认 0）")
    ap.add_argument("--human-board-resolve-pending", type=int, default=0, choices=[0, 1, 2, 3],
                    help="注入因为席位回合一开始有待定的选择（t6、t9 的饰品 4 选 1）被拒时，先让引擎 bot 替它"
                         "走掉一个动作再注入，最多这么多次。默认 0 = 不做（这两天 100%% 注入不进去，对手带着"
                         "上一回合的战团打）。开了之后面板与没开的面板不可比（口径里带这一项）")
    # ── 模型+定向层（评测侧；默认 0 = 无偏置）──────────────────────────────
    ap.add_argument("--buy-core-bias", type=float, default=0.0,
                    help="商店出现核心卡时对应 buy 位 +W（默认 0=关；只对合法位生效）")
    ap.add_argument("--carrier-target-bias", type=float, default=0.0,
                    help="目标选择里选中载体时对应 choose 位 +W（默认 0=关）")
    ap.add_argument("--core-cards", default="BG35_883,BG36_640,BG36_762,BG28_633,BG32_873",
                    help="核心卡 id 逗号分隔（默认 巴琳达/守门/干扰者/野猪人/灰烬腐蚀者）")
    ap.add_argument("--bias-carrier-cards", default="BG36_640,BG36_762,BG28_633",
                    help="载体卡 id 逗号分隔（默认 守门/干扰者/野猪人）")
    # ── 推理期搜索（rollout 叶值 + π_search；默认关，只包评测策略）──────────
    ap.add_argument("--handover-spec", default="",
                    help="混合策略：t0-8:model,t9-15:script（默认空=纯模型）")
    ap.add_argument("--infer-search", type=int, default=0, choices=[0, 1],
                    help="1=关键决策上用推理期搜索覆盖动作（默认 0 = 纯 π_base）")
    ap.add_argument("--infer-search-turns", type=int, default=1, choices=[1, 3],
                    help="叶值 horizon：1=到本回合末，3=到第 3 个回合末")
    ap.add_argument("--infer-search-max-per-turn", type=int, default=3,
                    help="每回合最多搜索几次（默认 3）")
    ap.add_argument("--infer-search-when", default="carrier_or_spell",
                    help="关键决策口径（默认 carrier_or_spell = 沙盒实测口径）")
    ap.add_argument("--infer-search-action", default="pi_argmax",
                    choices=list(ACTION_MODES),
                    help="覆盖动作规则：pi_argmax（默认）/argmax_q/sample")
    ap.add_argument("--infer-search-topk", type=int, default=8,
                    help="根候选数 = π_base top-k 非 Move 合法动作")
    ap.add_argument("--infer-search-adv-clip", type=float, default=30.0,
                    help="π 构造的优势裁剪（nats）")
    ap.add_argument("--infer-search-max-ms", type=float, default=0.0,
                    help="单次搜索墙钟上限（ms；0=不限）：超时退回 π_base 动作")
    ap.add_argument("--infer-search-tier-bonus", type=float, default=0.0,
                    help="叶值 tier 项权重：+w·(tier/6)（默认 0 = 纯 log1p(Σ)）")
    ap.add_argument("--infer-search-health-bonus", type=float, default=0.0,
                    help="叶值血量项权重：+w·(health/30)（默认 0）")
    # ── 评测底座（docs/RL_FORMALIZATION.md §17 S0）──────────────────────────
    ap.add_argument("--policy-rng", default="per_game", choices=("per_game", "legacy"),
                    help="策略采样随机数：per_game（默认）= 每局在 reset() 后重播种为 "
                         "seed·1000003+5，单局只由自己的 seed 决定（可按 seed 分片）；"
                         "legacy = 整进程一条流（现行基线面板的口径，逐局复现 4.4875 必须用它）")
    ap.add_argument("--save-rows", default="",
                    help="逐局原始行按 JSON Lines 落盘到该路径（含 seed、名次、逐回合强度/等级/"
                         "金币/血量/换位、升本次数、注入与缩放计数）；空=不落盘")
    ap.add_argument("--human-board-split", default="",
                    help="只用这些 split 的库行（逗号分隔，如 evaluation）；空=不筛选（旧行为）。"
                         "给了但筛完为空会直接报错，不会静默退回纯 bot")
    ap.add_argument("--human-board-strength-table", default="",
                    help="目标强度模式：JSON {turn: 强度}；目标 = 表值 × "
                         "--human-board-strength-factor。与 legacy 封顶（环境变量 "
                         "HSBRSIM_HUMAN_BOARD_CAP_JSON）互斥，同时开报错退出")
    ap.add_argument("--human-board-strength-factor", type=float, default=1.0,
                    help="目标强度表与参考表的乘数（默认 1.0）")
    ap.add_argument("--human-board-level", type=float, default=None,
                    help="目标强度模式：目标 = L × REF[turn]，REF[turn] = 1.15 × p90[turn]"
                         "（下限 5.0，即现行封顶的数值；p90 取自参考表）")
    ap.add_argument("--human-board-reference-table", default=STRENGTH_REF_TABLE,
                    help="--human-board-level 的参考表（默认 data/b13_model_p90.json，字段 p90）")
    ap.add_argument("--human-board-reference-factor", type=float, default=STRENGTH_REF_FACTOR,
                    help="参考表的乘数（默认 1.15，即现行封顶的数值）。以人类强度为参照的阶梯用 1.0："
                         "参考表 data/human_reference_p50.json，level 就是「人类高手（10k+ MMR 中位数）"
                         "战团强度的几倍」")
    ap.add_argument("--human-board-strength-multipliers", default="1.0",
                    help="目标强度的座位乘数，逗号分隔，按本次调用里被注入座位的顺序循环取（默认 1.0）")
    args = ap.parse_args()
    if not engine_available():
        print("[error] hsbg_engine 不可用", file=sys.stderr)
        return 2
    # ── 评测底座参数：早失败（加载模型之前）────────────────────────────────
    try:
        strength = resolve_strength_mode(args)
        hb_splits = _parse_split_list(args)
    except ValueError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2

    # ── 载体清单（与 scripts/carrier_audit.py 同源）──────────────────────
    carrier_ids: list = []
    cid2id: dict = {}
    if int(args.carrier_audit):
        try:
            from scripts.carrier_common import (CATALOG_OUT,
                                                ids_from_catalog,
                                                load_or_build_catalog)
            import json as _json
            import hsbg_engine as _E
            _cat = load_or_build_catalog(args.carriers)
            carrier_ids = sorted(ids_from_catalog(_cat, "primary"))
            cid2id = {int(c["cid"]): str(c["id"])
                      for c in _json.loads(_E.catalog_json())}
        except BaseException as exc:  # noqa: BLE001
            print(f"[warn] 载体清单不可用（{exc}）；跳过载体指标", file=sys.stderr)
            carrier_ids, cid2id = [], {}

    if args.policy == "arena":
        # 部署路径：checkpoint/设备/守卫全部由 arena_agent 的环境变量在 act 内消费。
        policy = _ArenaPolicy(args)
        cfg_dict = {"max_steps": int(args.max_steps)}
    else:
        model, meta = load_checkpoint(args.checkpoint, device=args.device)
        ev = PPOEvaluator(model, device=args.device,
                          norm_mean=meta.get("norm_mean"), norm_std=meta.get("norm_std"))
        # bounded logit bias (eval only; empty -> no wrapper -> bit-identical to old path)
        _bias_map = _parse_action_logit_bias(str(getattr(args, "action_logit_bias", "") or ""))
        _disc_w = float(getattr(args, "discover_bias", 0.0) or 0.0)
        _buy_w = float(getattr(args, "buy_core_bias", 0.0) or 0.0)
        _tgt_w = float(getattr(args, "carrier_target_bias", 0.0) or 0.0)
        if _bias_map or _disc_w or _buy_w > 0.0 or _tgt_w > 0.0:
            ev = _LogitBiasEvaluator(ev, _bias_map)
            print(f"[quality] action_logit_bias={_bias_map} discover_bias={_disc_w} "
                  f"buy_core_bias={_buy_w} carrier_target_bias={_tgt_w}", flush=True)
        from hsbg.az.train.ppo import CollectConfig
        # B15：ONLY 只用于训练采集；评测必须看全量 25 套评分，不能继承。
        os.environ.pop("HSBRSIM_COMP_PLAN_ONLY", None)
        # B15：让 eval/quality_monitor 也显式继承 comp_plan 配置；默认 W=0（W-off）。
        _cp_w = float(os.environ.get("HSBRSIM_COMP_PLAN_W", "0") or 0.0)
        _cp_mode = str(os.environ.get("HSBRSIM_COMP_PLAN_MODE", "soft") or "soft")
        _cp_spec = str(os.environ.get("HSBRSIM_COMP_PLAN_SPEC", "data/comp_bias.json")
                       or "data/comp_bias.json")
        _cp_keep = float(os.environ.get("HSBRSIM_COMP_PLAN_KEEP_W", "0") or 0.0)
        cfg = CollectConfig(games=1, seed=int(args.seed_base), opponent="bot", behavior="net",
                            max_steps=int(args.max_steps),
                            move_guard=bool(int(args.move_guard)),
                            move_cap=int(args.move_cap),
                            move_repeat_limit=int(args.move_repeat_limit),
                            comp_plan_w=_cp_w, comp_plan_mode=_cp_mode,
                            comp_plan_spec=_cp_spec, comp_plan_keep_w=_cp_keep,
                            upgrade_bias_w=getattr(args, "upgrade_bias_w", None),
                            upgrade_bias_tempo_curve=getattr(
                                args, "upgrade_bias_tempo_curve", None))
        policy = PPOSelfPlayPolicy(model, device=args.device, config=cfg, eval_fn=ev,
                                   seed=int(args.seed_base), move_model=False)
        cfg_dict = cfg.__dict__

    # ── 推理期搜索包装（默认关 = 纯 pass-through；不改训练路径）─────────────
    search_cfg = InferSearchConfig(
        enabled=int(args.infer_search), turns=int(args.infer_search_turns),
        max_searches_per_turn=int(args.infer_search_max_per_turn),
        search_when=str(args.infer_search_when),
        action=str(args.infer_search_action), topk=int(args.infer_search_topk),
        adv_clip=float(args.infer_search_adv_clip),
        tier_bonus=float(args.infer_search_tier_bonus),
        health_bonus=float(args.infer_search_health_bonus),
        max_ms_per_search=float(args.infer_search_max_ms),
        seed=int(args.seed_base),
        # PPOSelfPlayPolicy 的 pi 不是 π_base（可能是均匀/one-hot）⇒ 自己重算先验
        use_base_prior=0).validate()
    if int(search_cfg.enabled):
        if args.policy == "arena":
            # 竞技场策略没有暴露 leaf evaluator：单独加载同一 checkpoint 当搜索先验
            _m, _meta = load_checkpoint(args.checkpoint, device=args.device)
            search_ev = PPOEvaluator(_m, device=args.device,
                                     norm_mean=_meta.get("norm_mean"),
                                     norm_std=_meta.get("norm_std"))
        else:
            search_ev = ev
        policy = InferSearchPolicy(policy, evaluator=search_ev, config=search_cfg,
                                   device=str(args.device))
        print(f"[quality] infer_search=1 turns={search_cfg.turns} "
              f"when={search_cfg.search_when} action={search_cfg.action} "
              f"max/turn={search_cfg.max_searches_per_turn}", flush=True)

    if str(getattr(args, "handover_spec", "") or ""):
        from policy_hybrid import HybridPolicy, ScriptAdapter
        policy = HybridPolicy(policy, ScriptAdapter("auto", seed=int(args.seed_base)),
                              str(args.handover_spec))
        print(f"[quality] handover_spec={args.handover_spec}", flush=True)

    # per_game 需要策略对象自己支持重播种（arena 策略 / 推理期搜索包装都没有 reseed）
    if str(args.policy_rng) == "per_game" and not callable(getattr(policy, "reseed", None)):
        print(f"[error] --policy-rng per_game 需要 reseed()：{type(policy).__name__} 没有；"
              "请改用 --policy-rng legacy", file=sys.stderr)
        return 2
    rows = []
    # Discover 选牌先验：把目标卡集合与 bias 写进 q（_play 逐决策使用）
    _disc_w = float(getattr(args, "discover_bias", 0.0) or 0.0)
    if _disc_w > 0.0:
        cfg_dict = dict(cfg_dict or {})
        _tg = str(getattr(args, "discover_targets", "") or "")
        _set = set()
        for _tok in [x.strip() for x in _tg.split(",") if x.strip()]:
            if _tok == "amp":
                _set |= {c for c in DISCOVER_TARGETS
                         if c.startswith(("BG25_354", "BG26_ICC_901", "BG36_640"))}
            elif _tok in ("engine", "engines"):
                _set |= {c for c in DISCOVER_TARGETS
                         if c.startswith(("BG36_762", "BG28_633", "BG36_704", "BG_LOE_077"))}
            elif _tok == "all":
                _set |= set(DISCOVER_TARGETS)
            else:
                _set.add(_tok)
        cfg_dict["discover_bias"] = _disc_w
        cfg_dict["discover_targets"] = sorted(_set)
        print(f"[quality] discover_bias={_disc_w} targets={len(_set)}", flush=True)
    _core_ids = [x.strip() for x in str(getattr(args, "core_cards", "") or "").split(",")
                 if x.strip()]
    _bias_carriers = [x.strip() for x in
                      str(getattr(args, "bias_carrier_cards", "") or "").split(",") if x.strip()]
    cfg_dict = dict(cfg_dict or {})
    cfg_dict.update({"buy_core_bias": float(getattr(args, "buy_core_bias", 0.0) or 0.0),
                     "carrier_target_bias": float(getattr(args, "carrier_target_bias", 0.0) or 0.0),
                     "core_ids": _core_ids, "bias_carrier_ids": _bias_carriers})
    if carrier_ids:
        cfg_dict = dict(cfg_dict or {})
        cfg_dict["carrier_ids"] = sorted(carrier_ids)
        cfg_dict["cid2id"] = dict(cid2id)
    # 三连/对子先验：把参数与 cid2id 写进 q
    if float(getattr(args, "triple_bias", 0.0) or 0.0) > 0.0 or int(getattr(args, "pair_freeze", 0) or 0):
        cfg_dict = dict(cfg_dict or {})
        cfg_dict["triple_bias"] = float(args.triple_bias)
        cfg_dict["pair_freeze"] = int(args.pair_freeze)
        try:
            import hsbg_engine as _E
            cfg_dict["cid2id"] = {int(c["cid"]): str(c["id"])
                                  for c in json.loads(_E.catalog_json())}
        except BaseException:  # noqa: BLE001
            pass
        print(f"[quality] triple_bias={args.triple_bias} pair_freeze={args.pair_freeze}",
              flush=True)
    # 每局重播种（_play 读 q["policy_rng"]；缺省 = legacy，所以直接调用 _play 的脚本不变）
    cfg_dict = dict(cfg_dict or {})
    cfg_dict["policy_rng"] = str(args.policy_rng)
    # ── 人类战团注入（默认 --human-board-p 0 -> 旧行为不变）──────────────
    hb_pool = None
    if str(args.human_boards) and float(args.human_board_p) > 0.0:
        hb_pool = load_human_pool(str(args.human_boards),
                                  sample=str(args.human_board_sample),
                                  splits=(hb_splits or None))
        if hb_pool is None:
            if hb_splits:
                print(f"[error] --human-board-split {','.join(hb_splits)} 筛完为空："
                      f"{args.human_boards}", file=sys.stderr)
                return 2
            print(f"[warn] 人类战团库为空/不存在: {args.human_boards}；退回纯 bot",
                  file=sys.stderr)
        cfg_dict = dict(cfg_dict or {})
        cfg_dict.update({
            "human_board_pool": hb_pool,
            "human_board_p": float(args.human_board_p),
            "human_board_seats": int(args.human_board_seats),
            "human_board_sample": str(args.human_board_sample),
            "human_board_set_tier": bool(int(args.human_board_set_tier)),
            "human_board_fidelity": str(args.human_board_fidelity),
            "human_board_fast_inject": bool(int(args.human_board_fast_inject)),
            "human_board_resolve_pending": int(args.human_board_resolve_pending),
            # 目标强度模式（None = legacy 封顶路径）
            "human_board_strength_table": strength["targets"],
            "human_board_seat_multipliers": list(strength["seat_multipliers"]),
        })
    if strength["mode"] != "none" or hb_splits:
        print(f"[quality] human_board: split={hb_splits or 'all'} strength_mode="
              f"{strength['mode']} policy_rng={args.policy_rng}", flush=True)
    hb_on = bool(hb_pool is not None and float(args.human_board_p) > 0.0)
    for g in range(int(args.games)):
        r = _play(int(args.seed_base) + g, policy, cfg_dict)
        if r:
            rows.append(r)
    if hasattr(policy, "flush"):     # 推理期搜索：先把最后一局收进轨迹
        policy.flush()
    # 逐局原始行先落盘（聚合之前）：即使聚合出错，行还在，可以离线重新聚合
    if str(getattr(args, "save_rows", "") or "").strip():
        _n = save_rows(str(args.save_rows), rows)
        print(f"[quality] 逐局行已落盘: {args.save_rows}（{_n} 行）", flush=True)
    ctx = build_context(args, policy=policy, hb_on=hb_on, carrier_ids=carrier_ids,
                        hb_pool=hb_pool, strength=strength, hb_splits=hb_splits)
    out = aggregate(rows, ctx)
    out["aggregate_context"] = ctx
    if not out["clean"]:
        print("[quality][warn] panel clean=false："
              f"required_ban={'BG36_MagicItem_414' in out['ban_ids']} "
              f"ban_hits={out['ban_hits']}", file=sys.stderr)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
    json.dump(out, open(args.out, "w"), ensure_ascii=False, indent=2)
    _show = {k: out.get(k) for k in (
        "games", "policy", "move_guard", "mean_rank", "top4", "win", "death_turn_p50",
        "panel_free", "bot_only", "clean", "ban_hits",
        "death_strength_p50",
        "moves_per_turn_mean", "moves_per_turn_p90", "moves_per_turn_max",
        "moves_per_turn_p50", "turns_with_move",
        "net_board_unchanged_ratio",
        "moves_per_move_legal_turn_mean", "moves_per_move_turn_mean",
        "net_board_unchanged_turns",
        "net_board_unchanged_move_turns", "net_board_unchanged_move_ratio",
        "tier_p50_t9", "tier_p50_t12", "tier_p50_t15",
        "tier_ge5_t9", "tier_ge5_t12", "tier_ge5_t15",
        "strength_ratio_t9", "strength_ratio_t12", "strength_ratio_t15",
        "infer_search",
        "carrier_encounter_rate", "carrier_t9_rate", "casts_on_carrier_mean",
        "r_carrier_turns_str12", "r_carrier_turns_str12_ci95",
        "survive_t12_ratio", "tier_ge4_ratio", "tier_ge4_turn_ratio",
        "max_tier_p50", "learner_turn_p50", "game_turn_p50",
        "tier_turn_hist", "human_board",
        # 评测底座新增（stdout 精简版）
        "seed_base", "policy_rng", "human_board_split", "strength", "cap",
        "human_board_rejects", "human_board_scaling")}
    if out.get("weighted") is not None:
        _show["weighted"] = out["weighted"]["weighted"]
        _show["weight_n_eff"] = out["weighted"]["n_eff"]
        _show["weight_stats"] = out["weighted"]["weight_stats"]
    if out.get("longstrong") is not None:
        _show["longstrong"] = out["longstrong"]
    # eval_panel.sh 用 stdout 落盘（不传 --out）：boards 必须进 _show，否则丢失。
    if "boards" in out:
        _show["boards"] = out["boards"]
    print(json.dumps(_show, ensure_ascii=False, default=_json_default))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
