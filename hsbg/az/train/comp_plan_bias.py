"""31 套阵容规格驱动的**采集期条件偏置**（B14）。

数据来源：``data/comp_bias.json``（由 ``tools/gen_comp_bias.py`` 从
``data/comp_exec.json`` + 引擎 catalog 编译；卡编码统一为 ``cid+1``）。

与 B11/B13 的 ``CompBuyBias`` 的分工
------------------------------------
- ``CompBuyBias``：只看 ``data/comp_cards.json`` 的 MULT/GROW/ENGINE 目标卡，
  做"已承诺 → 必须买核心 / 开局放大器必须买 / 禁止卖放大器"。
- 本模块：看**整套攻略规格**（keep / 活动 loop.buy / 受益者 / 放大器机制），
  做**更完整的条件偏置**：

  1. **放大器 → 同机制协同**（B13 的"配套"太窄：6 局 1420 决策 0 次触发）。
     场上已有布莱恩（战吼）/ 达卡莱（回合结束）/ 提图斯（亡语）时，商店里
     **任何具备该机制**的卡都获得权重，而不再是人工列出的 30 张配套。
  2. **已承诺阵容 → 活动 loop 买卡**：按 ``loops[].phase``（起止回合）判断当前
     阶段；只在该窗口内对 ``loop.buy`` 卡加权/强制，避免"见卡就买"。
  3. **受益者补位**：受益者是种族/机制且场上数量 < ``min_count`` 时，商店里
     同种族/同机制的卡获得权重（补足协同张数）。
  4. **循环件优先打出**：``play_then_sell=true`` 的 loop.buy 卡在手牌时，
     其 Play 动作获得权重。
  5. **keep 保护**：已承诺阵容的 keep 卡（经济件除外）与放大器禁止卖出。

闸门（任一不满足 → 立刻交回模型，不改写）
----------------------------------------
| 闸门 | 默认 | 参数 |
|---|---:|---|
| 血量 > health_floor | 12 | ``comp_plan_health_floor`` |
| 回合 ≤ late_turn | 17 | ``comp_plan_late_turn`` |
| 等级 ≥ tier_min（loop 偏置） | 3 | ``comp_plan_tier_min`` |
| 同卡已持有 < max_copies | 2 | ``comp_plan_max_copies`` |
| 已承诺阵容 < 2 条线 | 2 | 内置 |
| 每回合最多偏置决策数 | 4 | ``comp_plan_max_per_turn`` |

两种模式
--------
- ``soft``（默认）：``bias()`` 返回 245/274 维**加性 logit**（只加不减、不屏蔽
  任何合法动作），与 ``_ReplicationBias`` / ``ArchetypeBias`` 同一条链。
- ``must``：``rewrite()`` 把 mask 改成只留目标买卡（+ 可选 EndTurn），并做
  keep 保护；用于"强行制造复利盘面"的对照臂。

默认 ``comp_plan_w=0`` → 不构造对象、不碰 logits/mask、不新增 meta 键，旧路径
逐位等价（与 B11 的 ``comp_buy_bias=0`` 同一约定）。
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional, Set, Tuple

import numpy as np

from hsbg.env.action_space_std import (
    A_BUY, A_END, A_PLAY, A_REFRESH, A_SELL, A_MAGNETIZE, N_ACTIONS, N_BOARD, N_HAND, N_POS, N_SHOP,
)
from hsbg.env.obs_std import (
    GLOBAL_FIELD_INDEX, GLOBAL_FIELD_SCALE, SLICE_CARD_BOARD, SLICE_CARD_HAND,
    SLICE_CARD_SHOP,
)

_DEFAULT_SPEC = "data/comp_bias.json"
_HEALTH = int(GLOBAL_FIELD_INDEX["health"])
_TURN = int(GLOBAL_FIELD_INDEX["turn"])
_TIER = int(GLOBAL_FIELD_INDEX["tier"])


# ── 路径 / 环境变量 ────────────────────────────────────────────────────
def _root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))))


def _abs(p: str) -> str:
    if not p:
        return ""
    return p if os.path.isabs(p) else os.path.join(_root(), p)


def _env_f(name: str, default: float) -> float:
    raw = (os.environ.get(name, "") or "").strip()
    if not raw:
        return float(default)
    try:
        return float(raw)
    except ValueError:
        return float(default)


def _env_i(name: str, default: int) -> int:
    return int(round(_env_f(name, float(default))))


def _env_s(name: str, default: str) -> str:
    raw = (os.environ.get(name, "") or "").strip()
    return raw or default


class CompPlanSpec:
    """``data/comp_bias.json`` 的运行时视图（全部卡编码 = cid+1）。"""

    def __init__(self, path: str = "") -> None:
        p = _abs(path or _env_s("HSBRSIM_COMP_PLAN_SPEC", "") or _DEFAULT_SPEC)
        raw = json.load(open(p, encoding="utf-8"))
        #: code → 卡元数据（name/id/kind/tier/races/mech/roles/comps）
        self.cards: Dict[int, Dict[str, Any]] = {
            int(k): dict(v) for k, v in (raw.get("cards") or {}).items()
        }
        #: name → [code]（同名多形态时全都保留）
        self.name_codes: Dict[str, List[int]] = {}
        for code, c in self.cards.items():
            self.name_codes.setdefault(str(c.get("name") or ""), []).append(code)
        #: 放大器 code → 需要协同的机制（亡语/战吼/回合结束）
        self.amp_mech_raw: Dict[str, str] = {
            str(k): str(v) for k, v in (raw.get("amp_mech") or {}).items()
        }
        #: 便于外部读取的别名（与 JSON 字段同名）
        self.amp_mech: Dict[str, str] = self.amp_mech_raw
        self.amp_code_mech: Dict[int, str] = {}
        for name, mech in self.amp_mech_raw.items():
            for code in self.name_codes.get(name, []):
                self.amp_code_mech[int(code)] = str(mech)
        #: 全部放大器 code（含未来新增）
        self.amp_codes: Set[int] = {
            int(c) for c, meta in self.cards.items() if "amp" in (meta.get("roles") or [])
        }
        self.amp_codes |= set(self.amp_code_mech)
        #: 每套阵容的编译视图
        self.comps: Dict[str, Dict[str, Any]] = {}
        self._by_raw: Dict[str, Dict[str, Any]] = {
            str(k): dict(v) for k, v in (raw.get("comps") or {}).items()
        }
        for cid, c in self._by_raw.items():
            self.comps[cid] = {
                "id": cid,
                "name": str(c.get("name") or ""),
                "grade": str(c.get("grade") or ""),
                "keep": {int(x) for x in (c.get("keep") or [])},
                "econ": {int(x) for x in (c.get("econ") or [])},
                "amplifiers": {int(x) for x in (c.get("amplifiers") or [])},
                "beneficiary": dict(c.get("beneficiary") or {}),
                "keep_max_slots": int(c.get("keep_max_slots") or 7),
                "start_window": c.get("start_window"),
                "loops": [self._compile_loop(lp) for lp in (c.get("loops") or [])],
            }
        #: 受益者 value → 候选 code（race/mechanic 用集合；card 用名字反查）
        self.race_codes: Dict[str, Set[int]] = {}
        self.mech_codes: Dict[str, Set[int]] = {}
        for code, meta in self.cards.items():
            for r in meta.get("races") or []:
                self.race_codes.setdefault(str(r), set()).add(int(code))
            for m in meta.get("mech") or []:
                self.mech_codes.setdefault(str(m), set()).add(int(code))

    @staticmethod
    def _compile_loop(lp: Dict[str, Any]) -> Dict[str, Any]:
        ph = lp.get("phase") or [1, 99]
        try:
            phase = (int(ph[0]), int(ph[1]))
        except (TypeError, ValueError, IndexError):
            phase = (1, 99)
        return {
            "name": str(lp.get("name") or ""),
            "phase": phase,
            "buy": {int(x) for x in (lp.get("buy") or [])},
            "keep": {int(x) for x in (lp.get("keep") or [])},
            "play_then_sell": bool(lp.get("play_then_sell")),
        }

    def card(self, code: int) -> Dict[str, Any]:
        return self.cards.get(int(code)) or {}

    def meta_name(self, code: int) -> str:
        return str(self.card(code).get("name") or f"#{code}")

    def is_minion(self, code: int) -> bool:
        return str(self.card(code).get("kind") or "") == "minion"

    def races_of(self, code: int) -> Set[str]:
        return {str(x) for x in (self.card(code).get("races") or [])}

    def mech_of(self, code: int) -> Set[str]:
        return {str(x) for x in (self.card(code).get("mech") or [])}


class CompPlanBias:
    """条件式阵容偏置：soft=加性 logit，must=mask 改写；默认关闭。"""

    def __init__(self, cfg: Any = None, *, spec_path: str = "") -> None:
        _w = float(getattr(cfg, "comp_plan_w", 0.0) or 0.0) if cfg is not None else 0.0
        if _w <= 0.0:
            _w = _env_f("HSBRSIM_COMP_PLAN_W", 0.0)
        self.w = float(_w)
        _mode = ""
        if cfg is not None:
            _mode = str(getattr(cfg, "comp_plan_mode", "") or "").strip()
        self.mode = (_mode or _env_s("HSBRSIM_COMP_PLAN_MODE", "soft")).strip().lower()
        if self.mode not in ("soft", "must"):
            self.mode = "soft"
        self.enabled = bool(self.w > 0.0)
        # 闸门参数（cfg 优先，其次 env，最后默认值）
        def _conf(name: str, default: float) -> float:
            v = float(getattr(cfg, name, 0.0) or 0.0) if cfg is not None else 0.0
            if v:
                return v
            return _env_f("HSBRSIM_" + name.upper(), default)

        self.health_floor = _conf("comp_plan_health_floor", 12.0)
        self.late_turn = int(_conf("comp_plan_late_turn", 17.0))
        self.tier_min = int(_conf("comp_plan_tier_min", 3.0))
        self.max_copies = int(_conf("comp_plan_max_copies", 2.0))
        self.commit_min = int(_conf("comp_plan_commit_min", 1.0))
        self.max_per_turn = int(_conf("comp_plan_max_per_turn", 4.0))
        # 分项权重（乘 comp_plan_w）
        self.w_loop = _conf("comp_plan_loop_w", 1.0)
        self.w_syn = _conf("comp_plan_syn_w", 0.6)
        self.w_ben = _conf("comp_plan_ben_w", 0.5)
        self.w_amp = _conf("comp_plan_amp_w", 0.5)
        self.w_cycle = _conf("comp_plan_cycle_w", 0.8)
        #: soft 模式 keep 保护权重（负 logit 加在卖出动作上；0=关闭，must 路径不受影响）
        self.w_keep = _conf("comp_plan_keep_w", 0.0)
        self.amp_force_health = _conf("comp_plan_amp_health", 15.0)
        self.amp_force_turn = int(_conf("comp_plan_amp_turn", 12.0))
        self.spec: Optional[CompPlanSpec] = None
        if self.enabled:
            try:
                self.spec = CompPlanSpec(
                    spec_path or str(getattr(cfg, "comp_plan_spec", "") or ""))
                # Phase C：单套课程只保留目标 comp，其它 30 套不进 soft bias。
                _only = os.environ.get("HSBRSIM_COMP_PLAN_ONLY", "").strip()
                if _only and self.spec is not None:
                    if _only in self.spec.comps:
                        self.spec.comps = {_only: self.spec.comps[_only]}
                    else:
                        self.enabled = False
                        self.spec = None
            except Exception:  # noqa: BLE001 - 规格缺失就整体关闭（不中断训练）
                self.enabled = False
                self.spec = None
        # 统计
        self.n_calls = 0
        self.n_commit = 0
        self.n_loop = 0
        self.n_syn = 0
        self.n_ben = 0
        self.n_amp = 0
        self.n_cycle = 0
        self.n_must = 0
        self.n_protect = 0
        self.n_soft_keep = 0
        self.n_final_bonus = 0
        self.n_aux_targets = 0
        self.n_release = 0
        self.n_by_comp: Dict[str, int] = {}
        self.last_comp = ""
        self._turn_key: Optional[Tuple[Any, Any, int]] = None
        self._turn_decisions = 0

    def final_metrics(self, board_codes: Any) -> Dict[str, Any]:
        """终局阵容完成度（供 B15 延迟 reward 使用，不改动作）。

        ``board_codes`` 使用 comp spec 编码（cid+1）。返回本局最匹配的一套：
        keep_hits(非 econ) / benefit / benefit_min / benefit_ok / amp / comp。
        """
        if not self.enabled or self.spec is None:
            return {}
        board = {int(c) for c in (board_codes or []) if int(c) > 0}
        if not board:
            return {}
        best: Optional[Tuple[int, int, str, bool, bool]] = None
        for cid, comp in self.spec.comps.items():
            keep_hits = sum(1 for c in board
                            if c in comp["keep"] and c not in comp["econ"])
            ben = comp["beneficiary"]
            kind = str(ben.get("kind") or "")
            val = str(ben.get("value") or "")
            if kind == "race":
                cnt = sum(1 for c in board if val in self.spec.races_of(c))
            elif kind == "mechanic":
                cnt = sum(1 for c in board if val in self.spec.mech_of(c))
            elif kind == "card":
                codes = set(self.spec.name_codes.get(val, []))
                cnt = sum(1 for c in board if c in codes)
            else:
                cnt = 0
            mn = int(comp["beneficiary"].get("min_count") or 0)
            amp = any(c in self.spec.amp_codes for c in board)
            cand = (keep_hits, cnt, cid, cnt >= max(1, mn), amp)
            if best is None or (cand[0], cand[1]) > (best[0], best[1]):
                best = cand
        if best is None:
            return {}
        keep_hits, cnt, cid, ben_ok, amp = best
        comp = self.spec.comps[cid]
        return {
            "comp": cid, "name": comp["name"],
            "keep_hits": int(keep_hits), "benefit": int(cnt),
            "benefit_min": int(comp["beneficiary"].get("min_count") or 0),
            "benefit_ok": bool(ben_ok), "amp": bool(amp),
        }

    # ── 观测解析 ────────────────────────────────────────────────────
    @staticmethod
    def _slice(cards: Any, sl: Any, n: int) -> List[int]:
        c = np.asarray(cards).reshape(-1)
        base = int(sl.start)
        if base + n > c.size:
            return []
        return [int(c[base + i]) for i in range(int(n))]

    def _state(self, features: Any, cards: Any) -> Tuple[int, int, int, List[int], List[int], List[int]]:
        f = np.asarray(features, dtype=np.float32).reshape(-1)
        health = int(round(float(f[_HEALTH]) * GLOBAL_FIELD_SCALE["health"]))
        turn = int(round(float(f[_TURN]) * GLOBAL_FIELD_SCALE["turn"]))
        tier = int(round(float(f[_TIER]) * GLOBAL_FIELD_SCALE["tier"]))
        board = [c for c in self._slice(cards, SLICE_CARD_BOARD, N_BOARD) if c > 0]
        hand = [c for c in self._slice(cards, SLICE_CARD_HAND, N_HAND) if c > 0]
        shop = self._slice(cards, SLICE_CARD_SHOP, N_SHOP)
        return health, turn, tier, board, hand, shop

    def _own_counts(self, board: List[int], hand: List[int]) -> Dict[int, int]:
        own: Dict[int, int] = {}
        for c in list(board) + list(hand):
            if c > 0:
                own[int(c)] = own.get(int(c), 0) + 1
        return own

    # ── 回合内限流（soft/must 共用）────────────────────────────────
    def _cap_ok(self, game_id: Any, seat: Any, turn: int) -> bool:
        key = (game_id, seat, int(turn))
        if key != self._turn_key:
            self._turn_key = key
            self._turn_decisions = 0
        return self._turn_decisions < max(1, self.max_per_turn)

    def _cap_note(self) -> None:
        self._turn_decisions += 1

    # ── 承诺检测 ────────────────────────────────────────────────────
    def _beneficiary_board_count(self, cid: str, board: List[int]) -> int:
        assert self.spec is not None
        ben = self.spec.comps[cid]["beneficiary"]
        kind = str(ben.get("kind") or "")
        val = str(ben.get("value") or "")
        if kind == "race":
            return sum(1 for c in board if val in self.spec.races_of(c))
        if kind == "mechanic":
            return sum(1 for c in board if val in self.spec.mech_of(c))
        if kind == "card":
            codes = set(self.spec.name_codes.get(val, []))
            return sum(1 for c in board if c in codes)
        return 0

    def _committed(self, board: List[int], hand: List[int]) -> Dict[str, Tuple[int, int]]:
        """返回 {comp: (非经济核心张数, 场上受益者数)}。

        **经济件不计入承诺**：罗杰斯/私掠者/逃兵等经济组件同时出现在十几套攻略里，
        只买它们只说明"在滚经济"，不说明已经选了哪套。承诺必须由"非 econ 的
        keep 卡"（真正的核心/引擎）触发——包括被标成 amplifier 的引擎件
        （例：01 的自动起床号/火花破坏机、11 的疑之影）。
        """
        assert self.spec is not None
        own = list(board) + list(hand)
        out: Dict[str, Tuple[int, int]] = {}
        for cid, comp in self.spec.comps.items():
            keep = comp["keep"]
            econ = comp["econ"]
            n = sum(1 for c in own if c in keep and c not in econ)
            if n < max(1, self.commit_min):
                continue
            out[cid] = (n, self._beneficiary_board_count(cid, board))
        return out

    def _pick_comp(self, committed: Dict[str, Tuple[int, int]]) -> str:
        # 先看 keep 张数，再看受益者数量；同分按 comp id 稳定排序
        return sorted(committed, key=lambda k: (-committed[k][0], -committed[k][1], k))[0]

    # ── 目标集合 ────────────────────────────────────────────────────
    def _active_loops(self, cid: str, turn: int) -> List[Dict[str, Any]]:
        assert self.spec is not None
        return [lp for lp in self.spec.comps[cid]["loops"]
                if int(lp["phase"][0]) <= int(turn) <= int(lp["phase"][1])]

    def _loop_buy_targets(self, cid: str, turn: int, own: Dict[int, int]) -> Set[int]:
        out: Set[int] = set()
        for lp in self._active_loops(cid, turn):
            for code in lp["buy"]:
                if own.get(int(code), 0) < max(1, self.max_copies):
                    out.add(int(code))
        return out

    def _amp_synergy_mechs(self, board: List[int]) -> Set[str]:
        """场上**真正的乘算放大器**（布莱恩/达卡莱/提图斯）需要的协同机制。

        注意：``comp_exec`` 的 ``amplifiers`` 字段很宽（引擎件也算），不能拿来当
        协同目标——否则会变成"见到任意战吼就加权"。这里只用 ``amp_mech`` 表里的
        三张真放大器。
        """
        assert self.spec is not None
        mechs: Set[str] = set()
        for c in board:
            m = self.spec.amp_code_mech.get(int(c))
            if m:
                mechs.add(m)
        return mechs

    def _synergy_targets(self, board: List[int], shop: List[int], own: Dict[int, int]) -> Set[int]:
        assert self.spec is not None
        mechs = self._amp_synergy_mechs(board)
        if not mechs:
            return set()
        out: Set[int] = set()
        for code in shop:
            c = int(code)
            if c <= 0 or own.get(c, 0) >= max(1, self.max_copies):
                continue
            if c in self.spec.amp_codes:
                continue
            if self.spec.mech_of(c) & mechs:
                out.add(c)
        return out

    def _beneficiary_targets(self, cid: str, board: List[int], shop: List[int],
                             own: Dict[int, int]) -> Set[int]:
        assert self.spec is not None
        comp = self.spec.comps[cid]
        ben = comp["beneficiary"]
        kind = str(ben.get("kind") or "")
        val = str(ben.get("value") or "")
        need = int(ben.get("min_count") or 0)
        if kind not in ("race", "mechanic", "card") or need <= 0:
            return set()
        have = self._beneficiary_board_count(cid, board)
        if have >= need:
            return set()
        out: Set[int] = set()
        for code in shop:
            c = int(code)
            if c <= 0 or own.get(c, 0) >= max(1, self.max_copies):
                continue
            if kind == "race" and val in self.spec.races_of(c):
                out.add(c)
            elif kind == "mechanic" and val in self.spec.mech_of(c):
                out.add(c)
            elif kind == "card" and c in set(self.spec.name_codes.get(val, [])):
                out.add(c)
        return out

    def _amp_targets(self, shop: List[int], own: Dict[int, int], board: List[int]) -> Set[int]:
        """开局软偏好：只针对三张真放大器（与 B11/B13 的 MULT 口径一致）。"""
        assert self.spec is not None
        have = sum(1 for c in board if int(c) in self.spec.amp_code_mech)
        if have >= 2:
            return set()
        return {int(c) for c in shop if int(c) in self.spec.amp_code_mech
                and own.get(int(c), 0) < max(1, self.max_copies)}

    # ── soft：加性 logit ────────────────────────────────────────────
    def bias(self, features: Any, cards: Any, mask: Any, *,
             game_id: Any = None, seat: Any = None) -> Optional[np.ndarray]:
        if not self.enabled or self.spec is None or self.mode != "soft":
            return None
        m = np.asarray(mask, dtype=bool).reshape(-1)
        if m.size != N_ACTIONS:
            return None
        health, turn, tier, board, hand, shop = self._state(features, cards)
        if turn < 1:
            return None
        own = self._own_counts(board, hand)
        v: Optional[np.ndarray] = None

        def add(a: int, w: float) -> None:
            nonlocal v
            if 0 <= a < N_ACTIONS and w != 0.0:
                if v is None:
                    v = np.zeros(N_ACTIONS, dtype=np.float32)
                v[a] += float(w)

        # ① 放大器：早期软偏好（不依赖承诺；等价 B11 的 MULT 开局强制，但不硬卡）
        if health > self.amp_force_health and turn <= self.amp_force_turn:
            for code in self._amp_targets(shop, own, board):
                for slot in range(N_SHOP):
                    if shop[slot] == code and m[A_BUY + slot]:
                        add(A_BUY + slot, self.w * self.w_amp)
            if v is not None:
                self.n_amp += 1

        committed = self._committed(board, hand)
        if not committed:
            # ②' 没有承诺阵容时，**放大器 → 同机制协同**仍然有效（B13 的核心缺口：
            # 放大器在场但后续不再买任何协同卡）。这是本偏置最重要的分项。
            if (health > self.health_floor and turn <= self.late_turn
                    and tier >= self.tier_min and self._amp_synergy_mechs(board)
                    and self._cap_ok(game_id, seat, turn)):
                syn_targets = self._synergy_targets(board, shop, own)
                _syn_hit = False
                for slot in range(N_SHOP):
                    if not m[A_BUY + slot]:
                        continue
                    code = int(shop[slot])
                    if code and code in syn_targets:
                        add(A_BUY + slot, self.w * self.w_syn)
                        self.n_syn += 1
                        _syn_hit = True
                if _syn_hit:
                    self._cap_note()
            return v
        self.n_calls += 1
        self.n_commit += 1
        multi = [k for k, (n, _b) in committed.items() if n >= 2]
        if health <= self.health_floor or turn > self.late_turn or len(multi) >= 2:
            self.n_release += 1
            return v
        cid = self._pick_comp(committed)
        self.last_comp = cid
        comp = self.spec.comps[cid]
        # ③.5 soft keep 保护：对已承诺阵容的非 econ keep 与真放大器卖出加负 bias。
        # 这里不是 mask（模型仍可在低血/后期/需要腾格时卖出），默认 keep_w=0 完全关闭。
        if self.w_keep > 0.0:
            protect = (set(comp["keep"]) - set(comp["econ"])) | set(comp["amplifiers"])
            for slot, code in enumerate(board):
                if int(code) in protect and m[A_SELL + slot]:
                    add(A_SELL + slot, -self.w * self.w_keep)
                    self.n_soft_keep += 1
        self.n_by_comp[cid] = self.n_by_comp.get(cid, 0) + 1
        if not self._cap_ok(game_id, seat, turn):
            self.n_release += 1
            return v
        # ②a 目标 keep 不足 3 张时，鼓励刷新找核心/载体（不改 mask，只加 logit）。
        _keep_codes = set(comp["keep"]) - set(comp["econ"])
        _keep_now = sum(1 for code in list(board) + list(hand) if int(code) in _keep_codes)
        _roll_w = _env_f("HSBRSIM_COMP_PLAN_ROLL_W", 0.0)
        if _roll_w > 0.0 and _keep_now < 3 and m[A_REFRESH]:
            add(A_REFRESH, self.w * _roll_w)
            self.n_cycle += 1
        # ② 活动 loop.buy（tier 闸门只作用于 loop）
        loop_targets: Set[int] = set()
        if tier >= self.tier_min:
            loop_targets = self._loop_buy_targets(cid, turn, own)
        syn_targets = self._synergy_targets(board, shop, own)
        ben_targets = self._beneficiary_targets(cid, board, shop, own)
        hit = False
        for slot in range(N_SHOP):
            if not m[A_BUY + slot]:
                continue
            code = int(shop[slot])
            if not code:
                continue
            if code in loop_targets:
                add(A_BUY + slot, self.w * self.w_loop)
                self.n_loop += 1
                hit = True
            elif code in syn_targets:
                add(A_BUY + slot, self.w * self.w_syn)
                self.n_syn += 1
                hit = True
            elif code in ben_targets:
                add(A_BUY + slot, self.w * self.w_ben)
                self.n_ben += 1
                hit = True
        # ③ 手牌循环件：优先打出（Play{hand,pos}）
        if tier >= self.tier_min:
            cyc_codes = set()
            for lp in self._active_loops(cid, turn):
                if lp["play_then_sell"]:
                    cyc_codes |= lp["buy"]
            for h, code in enumerate(hand):
                if int(code) not in cyc_codes:
                    continue
                _n_pos = 0
                for pos in range(N_POS):
                    a = A_PLAY + h * N_POS + pos
                    if a < N_ACTIONS and m[a]:
                        add(a, self.w * self.w_cycle)
                        _n_pos += 1
                if _n_pos:
                    self.n_cycle += 1
                    hit = True
        if hit:
            self._cap_note()
        return v

    # ── must：mask 改写 ─────────────────────────────────────────────
    def rewrite(self, features: Any, cards: Any, mask: Any, *,
                game_id: Any = None, seat: Any = None) -> Tuple[Any, bool]:
        if not self.enabled or self.spec is None or self.mode != "must":
            return mask, False
        m = np.asarray(mask)
        if m.ndim != 1 or m.size != N_ACTIONS:
            return mask, False
        health, turn, tier, board, hand, shop = self._state(features, cards)
        if turn < 1:
            return mask, False
        own = self._own_counts(board, hand)
        out: Optional[np.ndarray] = None
        # 始终保护：放大器不卖
        for i, code in enumerate(self._slice(cards, SLICE_CARD_BOARD, N_BOARD)):
            if code <= 0 or int(code) not in self.spec.amp_codes:
                continue
            a = A_SELL + i
            if a < m.size and bool(m[a]):
                if out is None:
                    out = np.array(m, copy=True)
                out[a] = False
                self.n_protect += 1
        committed = self._committed(board, hand)
        if not committed:
            # B15 must bootstrap：没有承诺时不能直接 identity（否则永远没有第一张核心）。
            # 在健康/回合闸门内，强制买真放大器 + 各套当前 phase 的 loop.buy，先制造承诺。
            if health > self.health_floor and turn <= self.late_turn:
                targets: Set[int] = set(self.spec.amp_codes)
                for _cid, _comp in self.spec.comps.items():
                    targets |= set(_comp["keep"]) - set(_comp["econ"])
                    for lp in _comp["loops"]:
                        ph = lp["phase"]
                        if ph[0] <= turn <= ph[1]:
                            targets |= set(lp["buy"])
                slots = [i for i in range(N_SHOP)
                         if m[A_BUY + i] and int(shop[i]) in targets and int(shop[i]) > 0]
                if slots:
                    forced = np.zeros_like(m, dtype=bool)
                    for i in slots:
                        forced[A_BUY + i] = True
                    # 允许卖出未保护的随从（经济件），但保留放大器不可卖的保护
                    for i in range(N_BOARD):
                        a = A_SELL + i
                        if a < forced.size and bool(m[a]):
                            forced[a] = True
                    if out is not None:
                        for i in range(N_BOARD):
                            a = A_SELL + i
                            if a < forced.size and bool(out[a]) is False and bool(m[a]):
                                forced[a] = False
                    self.n_must += 1
                    self._cap_note()
                    return forced, True
            return (out, True) if out is not None else (mask, False)
        multi = [k for k, (n, _b) in committed.items() if n >= 2]
        if health <= self.health_floor or turn > self.late_turn or len(multi) >= 2:
            self.n_release += 1
            return (out, True) if out is not None else (mask, False)
        cid = self._pick_comp(committed)
        self.last_comp = cid
        self.n_by_comp[cid] = self.n_by_comp.get(cid, 0) + 1
        # keep 保护（经济件除外：攻略明确"成型后撤掉罗杰斯/私掠者"）
        comp = self.spec.comps[cid]
        protect = set(comp["keep"]) - set(comp["econ"]) | set(comp["amplifiers"])
        for i, code in enumerate(self._slice(cards, SLICE_CARD_BOARD, N_BOARD)):
            if code <= 0 or int(code) not in protect:
                continue
            a = A_SELL + i
            if a < m.size and bool(m[a]):
                if out is None:
                    out = np.array(m, copy=True)
                out[a] = False
                self.n_protect += 1
        if tier < self.tier_min or not self._cap_ok(game_id, seat, turn):
            return (out, True) if out is not None else (mask, False)
        targets = self._loop_buy_targets(cid, turn, own)
        targets |= (set(comp["keep"]) - set(comp["econ"]))
        if not targets:
            self.n_release += 1
            return (out, True) if out is not None else (mask, False)
        slots = [i for i in range(N_SHOP) if m[A_BUY + i] and int(shop[i]) in targets]
        if not slots:
            return (out, True) if out is not None else (mask, False)
        forced = np.zeros_like(m, dtype=bool)
        for i in slots:
            forced[A_BUY + i] = True
        # soft 变体：允许结束回合，模型可拒绝
        if _env_s("HSBRSIM_COMP_PLAN_MUST_SOFT", "0") in ("1", "true", "yes"):
            forced[A_END] = True
        # 保护 keep（在强制 mask 上也要保留）
        for i, code in enumerate(self._slice(cards, SLICE_CARD_BOARD, N_BOARD)):
            if code > 0 and int(code) in protect:
                a = A_SELL + i
                if a < forced.size:
                    forced[a] = False
        self.n_must += 1
        self._cap_note()
        return forced, True

    # ── 统计 ────────────────────────────────────────────────────────
    def stats(self) -> Dict[str, Any]:
        if not self.enabled:
            return {}
        out: Dict[str, Any] = {
            "comp_plan_mode": self.mode,
            "comp_plan_w": float(self.w),
            "comp_plan_calls": float(self.n_calls),
            "comp_plan_commit": float(self.n_commit),
            "comp_plan_loop": float(self.n_loop),
            "comp_plan_syn": float(self.n_syn),
            "comp_plan_ben": float(self.n_ben),
            "comp_plan_amp": float(self.n_amp),
            "comp_plan_cycle": float(self.n_cycle),
            "comp_plan_must": float(self.n_must),
            "comp_plan_protect": float(self.n_protect),
            "comp_plan_soft_keep": float(self.n_soft_keep),
            "comp_plan_final_bonus": float(self.n_final_bonus),
            "comp_plan_aux_targets": float(self.n_aux_targets),
            "comp_plan_release": float(self.n_release),
        }
        for cid, n in sorted(self.n_by_comp.items()):
            out["comp_plan_c" + str(cid)] = float(n)
        return out


__all__ = ["CompPlanBias", "CompPlanSpec", "aggregate_comp_plan"]


def aggregate_comp_plan(metas: Any) -> Dict[str, Any]:
    """把 worker 的 ``comp_plan_*`` 统计按 shard 汇总（默认关闭 -> ``{}``）。

    口径：计数类字段求和；``comp_plan_mode``/``comp_plan_w`` 取首个非空行；
    没有任何一条带 ``comp_plan_calls`` 时返回空 dict（不新增 meta 键）。
    """
    rows = [m for m in (metas or [])
            if isinstance(m, dict) and m.get("comp_plan_calls") is not None]
    if not rows:
        return {}
    first = rows[0]
    out: Dict[str, Any] = {
        "comp_plan_mode": str(first.get("comp_plan_mode") or ""),
        "comp_plan_w": float(first.get("comp_plan_w") or 0.0),
    }
    keys = set()
    for m in rows:
        keys.update(k for k in m if str(k).startswith("comp_plan_"))
    for k in sorted(keys):
        if k in ("comp_plan_mode", "comp_plan_w"):
            continue
        total = 0.0
        for m in rows:
            try:
                total += float(m.get(k) or 0.0)
            except (TypeError, ValueError):
                continue
        out[k] = float(total)
    return out
