#!/usr/bin/env python3
"""规格驱动的套路沙盒执行器（v3）。

把 ``data/comp_exec.json`` 里 31 套人工形式化的规格，放到 6 本 / 无限金币 / 999 血的
沙盒里逐回合执行，输出每回合盘面强度、三态判定（OK / WEAK / IMPL_ERR / POOL_MISSING）
和逐套原因。

与旧版（v2）的关键区别
----------------------
1. **动作编码修正**：引擎（``rust/crates/hsbg-engine/src/actions.rs``）的打出动作是
   ``A_PLAY + hand*N_POS + pos``（A_PLAY=46, N_POS=8；法术 pos 固定 0）。旧版用
   ``A_PLAY + hand``，一直打的是 hand[0] 的其它位置，循环/成长指标全错。
   磁力动作是 ``A_MAGNETIZE + hand*N_BOARD + board``（126+hand*7+board）。
2. **真实购买**：把需要的卡 ``add_minion``/``add_spell`` 注入**商店**，再用 ``A_BUY``
   购买，从而触发“购买”类效果（自动起床号每买 3 张牌吸附扩音机、魔鳍真菌学家买酒馆
   法术造 1/1 学徒…）；法术买到手后用 ``A_PLAY + hand*8 + 0`` 施放并处理指向选择。
3. **回合推进**：以 ``state_json()["turn"]`` 变化为准；每回合在招募动作做完后、
   ``A_END`` 之前记录一次盘面；其它座位用 ``bot_play`` 推进，战斗由引擎自动跑。
4. **循环限流**：只在 ``loops[].phase`` 窗口内执行，每回合买 ≤12、循环 ≤8、
   动作 ≤500、施法 ≤48，杜绝无限刷循环。
5. **注入排序**：先补齐 keep/amplifier（成长载体），再注入 beneficiary 种族候选让法术
   把酒馆养大，最后执行活动 loop 的 buy 循环；场满时先卖非 keep（优先 cycle / 临时件）。
6. **卡表编码修正**：``player_json`` 里的 ``card`` 就是 ``catalog_json()["cid"]``，
   旧版给它 +1 是另一个 off-by-one。本版统一用 cid 直接索引。

沙盒前提（任务给定，不代表真实对局）：6 本、金币 999、血量 999、free_refreshes=99、
禁用饰品 BG36_MagicItem_414、所需卡直接注入商店（不考虑商店运气）。

用法::

    PYTHONPATH=rust/python:. python scripts/comp_run2.py --plan 30 --turns 12 --trace
    PYTHONPATH=rust/python:. python scripts/comp_run2.py --all --turns 12
    # 产出 runs/comp_sim.json 与 runs/comp_sim_report.md
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
from dataclasses import dataclass, field
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 注意：以脚本方式运行时 sys.path[0] 是 scripts/，其中有一份**过时的** hsbg 快照，
# 会把 `import hsbg.az.train.game_rules` 抢过去（那份没有 banned_trinkets，导致 CFG=None）。
# 因此这里无条件把 ROOT 和 rust/python 提到最前面，保证用的是仓库根的 hsbg 与引擎。
for _p in (ROOT, os.path.join(ROOT, "rust", "python")):
    while _p in sys.path:
        sys.path.remove(_p)
sys.path.insert(0, os.path.join(ROOT, "rust", "python"))
sys.path.insert(0, ROOT)
os.environ.setdefault("HSBRSIM_BAN_TRINKETS", "BG36_MagicItem_414")

import hsbg_engine as E  # noqa: E402
from hsbg.az.train.game_rules import game_config_json  # noqa: E402

# ---------------------------------------------------------------------------
# 动作编码（必须与 rust/crates/hsbg-engine/src/actions.rs 逐位一致）
# ---------------------------------------------------------------------------
N_SHOP = 8
N_BOARD = 7
N_HAND = 10
N_POS = 8
N_CHOICE = 16

A_END = 0
A_REFRESH = 1
A_FREEZE = 2
A_UPGRADE = 3
A_CANCEL = 7
A_BUY = 8
A_SELL = 16
A_ACTIVATE = 23
A_CHOOSE = 30
A_PLAY = 46
A_MAGNETIZE = 126
A_MOVE = 196
N_ACTIONS = 245

# 每回合预算（任务要求的上限）
MAX_BUYS_PER_TURN = 12
MAX_CYCLES_PER_TURN = 8
MAX_ACTIONS_PER_TURN = 500
MAX_SPELL_CASTS_PER_TURN = 48
MAX_LOOP_ITERS = 10

# 找种子的范围（step=1000；每套取第一个“必需卡全覆盖”的种子，保证可复现）
SEED_START = 1000
SEED_END = 150000
SEED_STEP = 1000


def buy_action(slot: int) -> int:
    """A_BUY + shop_slot。"""
    return A_BUY + int(slot)


def sell_action(board_idx: int) -> int:
    """A_SELL + board_slot。"""
    return A_SELL + int(board_idx)


def choose_action(option: int) -> int:
    """A_CHOOSE + option（待选/发现/指向都走这一段）。"""
    return A_CHOOSE + int(option)


def play_action(hand: int, pos: int = 0) -> int:
    """打出随从/法术：A_PLAY + hand*N_POS + pos；法术 pos 必须为 0。"""
    h, p = int(hand), int(pos)
    assert 0 <= h < N_HAND, f"hand index out of range: {h}"
    assert 0 <= p < N_POS, f"pos out of range: {p}"
    return A_PLAY + h * N_POS + p


def spell_action(hand: int) -> int:
    """施放法术：pos 固定 0。"""
    return play_action(hand, 0)


def magnetize_action(hand: int, board: int) -> int:
    """磁力吸附：A_MAGNETIZE + hand*N_BOARD + board。"""
    return A_MAGNETIZE + int(hand) * N_BOARD + int(board)


def move_action(frm: int, to: int) -> int:
    """调整站位：A_MOVE + from*N_BOARD + to。"""
    return A_MOVE + int(frm) * N_BOARD + int(to)


# ---------------------------------------------------------------------------
# 卡表 & 规格编译
# ---------------------------------------------------------------------------
CFG = game_config_json()
CAT = {int(c["cid"]): c for c in json.loads(E.catalog_json())}
BY_NAME: dict[str, list[dict]] = {}
BY_ID: dict[str, dict] = {}
for _c in CAT.values():
    BY_NAME.setdefault(_c.get("name_zh") or "", []).append(_c)
    BY_ID[_c.get("id") or ""] = _c


def card_kind(cid: int) -> str:
    return (CAT.get(int(cid)) or {}).get("kind") or ""


def is_minion(cid: int) -> bool:
    return card_kind(cid) == "minion"


def is_spell(cid: int) -> bool:
    return card_kind(cid) in ("spell", "tavern_spell")


def races_of(cid: int) -> list:
    return list((CAT.get(int(cid)) or {}).get("races") or [])


def name_of(cid: int) -> str:
    return (CAT.get(int(cid)) or {}).get("name_zh") or f"cid{int(cid)}"


def card_id_of(cid: int) -> str:
    return (CAT.get(int(cid)) or {}).get("id") or ""


def is_magnetic(cid: int) -> bool:
    text = (CAT.get(int(cid)) or {}).get("text_zh") or ""
    return "磁力" in text


def _pick_card(name: str) -> dict | None:
    """按中文名挑唯一一张卡：优先 in_pool 的普通（非金色）版本。"""
    hits = BY_NAME.get(name) or []
    if not hits:
        return None
    normal = [c for c in hits if c.get("in_pool") and c.get("normal_id") is None]
    cands = normal or [c for c in hits if c.get("in_pool")] or hits
    # 同优先级时按 cid 稳定排序，保证跨运行可复现
    cands = sorted(cands, key=lambda c: int(c["cid"]))
    return cands[0]


def _resolve_names(names) -> tuple[list[int], list[str]]:
    cids: list[int] = []
    missing: list[str] = []
    for n in names or []:
        c = _pick_card(n)
        if c is None:
            missing.append(n)
        else:
            cids.append(int(c["cid"]))
    return cids, missing


@dataclass
class Loop:
    name: str
    phase: tuple[int, int]
    buy: list[int]
    keep: list[int]
    play_then_sell: bool
    note: str

    def active(self, turn: int) -> bool:
        a, b = self.phase
        return a <= turn <= b


@dataclass
class Comp:
    spec: dict
    loops: list[Loop]
    keep_all: dict[int, int] = field(default_factory=dict)  # cid -> 优先级分
    keep_order: list[int] = field(default_factory=list)
    cycle: set[int] = field(default_factory=set)
    hold: set[int] = field(default_factory=set)
    spells: set[int] = field(default_factory=set)
    keep_loop: dict[int, list[str]] = field(default_factory=dict)
    buy_loop: dict[int, list[str]] = field(default_factory=dict)
    econ: set[int] = field(default_factory=set)
    amps: set[int] = field(default_factory=set)
    ben: dict = field(default_factory=dict)
    ben_card: set[int] = field(default_factory=set)
    min_count: int = 1
    required: set[int] = field(default_factory=set)
    position: list[tuple[int, list[int], str]] = field(default_factory=list)
    keep_max_slots: int = 7
    unresolved: list[str] = field(default_factory=list)
    start_window: dict | None = None

    # ---- 便捷属性 ----
    @property
    def payoff_race(self) -> str | None:
        if (self.ben or {}).get("kind") == "race":
            return str(self.ben.get("value"))
        return None

    def score(self, cid: int | None) -> int:
        """盘面保留优先级：放大器 > 受益者卡 > 活动 loop keep > econ > 受益种族 > 其它。"""
        if cid is None:
            return 0
        cid = int(cid)
        if cid in self.amps:
            return 100
        if cid in self.ben_card:
            return 95
        if cid in self.keep_all:
            return int(self.keep_all[cid])
        race = self.payoff_race
        if race and race in races_of(cid):
            return 30
        return 10

    def keepable(self, cid: int) -> bool:
        """是否值得留在场上（keep/放大器/受益者卡/受益种族）。"""
        if cid in self.keep_all or cid in self.amps or cid in self.ben_card:
            return True
        race = self.payoff_race
        return bool(race and race in races_of(cid))

    def beneficiary_count(self, board_cids: list[int]) -> int:
        kind = (self.ben or {}).get("kind")
        value = (self.ben or {}).get("value")
        if kind == "race":
            return sum(1 for c in board_cids if value in races_of(c))
        if kind == "card":
            return sum(1 for c in board_cids if int(c) in self.ben_card)
        if kind == "mechanic":
            return sum(1 for c in board_cids
                       if str(value) in ((CAT.get(int(c)) or {}).get("text_zh") or ""))
        return 0


def compile_spec(sp: dict) -> Comp:
    """把一条 comp_exec.json 规格编译成执行器可直接用的结构。"""
    loops: list[Loop] = []
    unresolved: list[str] = []
    buy_loop: dict[int, list[str]] = {}
    keep_loop: dict[int, list[str]] = {}

    for lp in sp.get("loops") or []:
        buy, m1 = _resolve_names(lp.get("buy"))
        keep, m2 = _resolve_names(lp.get("keep"))
        unresolved.extend(m1)
        unresolved.extend(m2)
        phase = lp.get("phase") or [1, 99]
        try:
            phase_t = (int(phase[0]), int(phase[1]))
        except (TypeError, ValueError, IndexError):
            phase_t = (1, 99)
        loops.append(Loop(str(lp.get("name") or ""), phase_t, buy, keep,
                          bool(lp.get("play_then_sell")), str(lp.get("note") or "")))
        for c in keep:
            keep_loop.setdefault(c, []).append(str(lp.get("name") or ""))
        for c in buy:
            buy_loop.setdefault(c, []).append(str(lp.get("name") or ""))

    econ, m = _resolve_names(sp.get("econ"))
    unresolved.extend(m)
    amps, m = _resolve_names(sp.get("amplifiers"))
    unresolved.extend(m)

    ben = dict(sp.get("beneficiary") or {})
    ben_card: set[int] = set()
    if ben.get("kind") == "card":
        got, m = _resolve_names([ben.get("value")])
        ben_card |= set(got)
        unresolved.extend(m)

    # keep 优先级：放大器 > 受益者卡 > loop keep > econ
    prio: dict[int, int] = {}
    for c in amps:
        prio.setdefault(c, 100)
    for c in sorted(ben_card):
        prio.setdefault(c, 95)
    for lp in loops:
        for c in lp.keep:
            prio.setdefault(c, 80)
    for c in econ:
        # 纯经济件（罗杰斯/私掠者/逃兵…）即使也出现在某条 loop.keep 里，也排到最后：
        # 规格本身写了“成型后撤经济组件”，腾格子时先撤它们。
        if c not in amps and c not in ben_card:
            prio[c] = 40
    # buy 里除去 keep 的：法术→施放；play_then_sell→循环件；否则→打出型（含磁力）
    loop_keep_union = {c for lp in loops for c in lp.keep}
    loop_cycle_buys = {c for lp in loops if lp.play_then_sell for c in lp.buy}
    # 纯循环件（play_then_sell 的 buy，且不在任何 keep/放大器/受益者卡里）不算 keep：
    # 即使它出现在 econ 列表（如 上进的逃兵），也只作为循环燃料。
    for c in loop_cycle_buys:
        if c not in amps and c not in ben_card and c not in loop_keep_union:
            prio.pop(c, None)
    keep_order = sorted(prio, key=lambda c: (-prio[c], c))

    cycle: set[int] = set()
    hold: set[int] = set()
    spells: set[int] = set()
    for lp in loops:
        for c in lp.buy:
            if c in prio:
                continue
            if is_spell(c):
                spells.add(c)
            elif lp.play_then_sell:
                cycle.add(c)
            else:
                hold.add(c)

    required: set[int] = set(prio)
    required |= {c for lp in loops for c in lp.buy}
    required |= set(econ) | set(amps) | set(ben_card)

    # 站位规则：{"card": C, "adjacent_to": [A...], "why": 文本}
    position: list[tuple[int, list[int], str]] = []
    for rule in sp.get("position") or []:
        if not isinstance(rule, dict):
            continue
        got, m = _resolve_names([rule.get("card")])
        unresolved.extend(m)
        adj, m = _resolve_names(rule.get("adjacent_to") or [])
        unresolved.extend(m)
        if got:
            position.append((got[0], adj, str(rule.get("why") or "")))

    keep_max = int(sp.get("keep_max_slots") or N_BOARD)
    return Comp(
        spec=sp, loops=loops, keep_all=prio, keep_order=keep_order,
        cycle=cycle, hold=hold, spells=spells,
        keep_loop=keep_loop, buy_loop=buy_loop,
        econ=set(econ), amps=set(amps), ben=ben, ben_card=ben_card,
        min_count=int(ben.get("min_count") or 1),
        required=required, position=position,
        keep_max_slots=max(1, min(N_BOARD, keep_max)),
        unresolved=unresolved, start_window=sp.get("start_window"),
    )


SPECS: list[dict] = json.load(open(os.path.join(ROOT, "data", "comp_exec.json"), encoding="utf-8"))

# ---------------------------------------------------------------------------
# POOL_MISSING：找一局 universe 覆盖全部必需卡的种子
# ---------------------------------------------------------------------------
_SEED_CACHE: dict[int, tuple[set[int], set[int]]] = {}


def _seed_universe(seed: int) -> tuple[set[int], set[int]]:
    if seed not in _SEED_CACHE:
        st = json.loads(E.Game(seed, CFG).state_json())
        _SEED_CACHE[seed] = (set(int(x) for x in st.get("universe") or []),
                             set(int(x) for x in st.get("spell_universe") or []))
    return _SEED_CACHE[seed]


def find_seed(comp: Comp) -> tuple[int | None, list[str], list[str]]:
    """返回 (seed, missing_names, notes)。

    必需卡 = loops.buy/keep + econ + amplifiers + beneficiary(card)。
    小兵查 ``universe``，法术查 ``spell_universe``；取第一个全覆盖的种子。
    若某张卡在所有种子里都不可得 → POOL_MISSING（列出卡名）。
    """
    req_minions = {c for c in comp.required if is_minion(c)}
    req_spells = {c for c in comp.required if is_spell(c)}
    # in_pool=False 的卡在真实酒馆里拿不到（例如 7 本卡只有 T7 才能刷到，本沙盒是 6 本）。
    # 注意：state_json 的 universe 偶尔仍会包含这类卡，所以必须同时看 in_pool。
    not_in_pool = sorted(c for c in comp.required
                         if not (CAT.get(c) or {}).get("in_pool"))
    if not_in_pool:
        missing = [f"{name_of(c)}(cid={c}, in_pool=False)" for c in not_in_pool]
        return None, missing, ["必需卡 in_pool=False，当前 6 本卡池不可得"]
    seeds = list(range(SEED_START, SEED_END + 1, SEED_STEP))

    for seed in seeds:
        u, su = _seed_universe(seed)
        if req_minions <= u and req_spells <= su:
            return seed, [], []

    # 没有任何一局覆盖全部：细分“完全不可得”和“凑不到同一局”
    all_u: set[int] = set()
    all_su: set[int] = set()
    for seed in seeds:
        u, su = _seed_universe(seed)
        all_u |= u
        all_su |= su
    never: list[str] = []
    split: list[str] = []
    for c in sorted(comp.required):
        pool = all_u if is_minion(c) else all_su
        if c not in pool:
            never.append(f"{name_of(c)}(cid={c}, in_pool={bool((CAT.get(c) or {}).get('in_pool'))})")
        else:
            split.append(name_of(c))
    notes = []
    if split:
        notes.append(f"{len(split)} 张必需卡分布在不同种子/种族的 lobby 里，无法同一局同时出现")
    missing = never or split
    return None, missing, notes


# ---------------------------------------------------------------------------
# 沙盒执行器
# ---------------------------------------------------------------------------
class Sandbox:
    """一局 8 座游戏；只精控 seat 0，其余座位交给引擎 bot。"""

    def __init__(self, comp: Comp, seed: int):
        self.comp = comp
        self.seed = int(seed)
        self.g = E.Game(self.seed, CFG)
        self.rng = random.Random(self.seed ^ 0x5EED)
        self.actions = 0
        self.buys = 0
        self.cycles = 0
        self.sells = 0
        self.spells = 0
        self.activations = 0
        self.magnetized = 0
        self.inject_fail = 0
        self.buy_fail = 0
        self.discarded = 0
        self.step_errors: list[str] = []
        # 本局 universe（用于“真实可得”的卡）
        u, su = _seed_universe(self.seed)
        self.universe = u
        self.spell_universe = su
        # 商店里可以预注入的 beneficiary 种族候选（先注入、再被法术养大、最后买走）
        self.payoff_cids = self._pick_payoff_cids()
        self.payoff_set = set(self.payoff_cids)
        # 供“吞噬/酒馆随从”类效果使用的随机酒馆小兵
        self.fodder_cids = sorted(
            c for c in self.universe
            if is_minion(c) and (CAT.get(c) or {}).get("in_pool")
        ) or sorted(c for c in CAT if is_minion(c) and (CAT.get(c) or {}).get("in_pool"))

    # ---- 基础读取 ----
    def state(self) -> dict:
        return json.loads(self.g.state_json())

    def player(self, p: int = 0) -> dict:
        return json.loads(self.g.player_json(p))

    def bits(self, p: int = 0) -> list[int]:
        return list(self.g.legal_mask(p))

    def legal(self, p: int = 0) -> set[int]:
        return {i for i, v in enumerate(self.bits(p)) if v}

    def dbg(self, **kw) -> dict:
        try:
            out = self.g.debug(json.dumps(kw, ensure_ascii=False))
            return json.loads(out)
        except Exception as exc:  # noqa: BLE001 - 调试命令失败要记账而不是中断
            self.step_errors.append(f"debug {kw.get('cmd')}: {exc}")
            return {"ok": False, "error": str(exc)}

    # ---- 卡表辅助 ----
    @staticmethod
    def _item(it: dict) -> dict:
        return it.get("item") or {}

    @classmethod
    def _card_of_item(cls, it: dict) -> int:
        item = cls._item(it)
        mi = item.get("Minion") or item.get("Spell") or {}
        try:
            return int(mi.get("card") or 0)
        except (TypeError, ValueError):
            return 0

    def board(self) -> list[dict]:
        return list(self.player().get("board") or [])

    def board_cids(self) -> list[int]:
        return [int(m.get("card") or 0) for m in self.board()]

    def hand(self) -> list[dict]:
        return list(self.player().get("hand") or [])

    def shop(self) -> list[dict]:
        return list(self.player().get("shop") or [])

    def board_has(self, cid: int) -> bool:
        return cid in self.board_cids()

    def owned_cids(self) -> set[int]:
        out = set(self.board_cids())
        for h in self.hand():
            c = self._card_of_item(h)
            if c:
                out.add(c)
        return out

    # ---- 动作包装 ----
    def _step(self, p: int, action: int) -> bool:
        if self.actions >= MAX_ACTIONS_PER_TURN:
            return False
        try:
            self.g.step(p, action)
        except Exception as exc:  # noqa: BLE001
            self.step_errors.append(f"step {p}:{action}: {exc}")
            return False
        self.actions += 1
        return True

    # ---- 待选/指向 ----
    def _target_scores(self, options: list) -> list[int]:
        board = {int(m.get("eid") or 0): int(m.get("card") or 0) for m in self.board()}
        out = []
        for e in options:
            cid = board.get(int(e)) if isinstance(e, (int, float)) else None
            out.append(self.comp.score(cid))
        return out

    def _pending_source_card(self, top: dict) -> int | None:
        """从 pending 里还原触发这次指向的源卡（用于判断“消灭/吞噬”类效果）。"""
        cont = (top.get("Target") or {}).get("cont") or {}
        hand_by_hid = {}
        for h in self.hand():
            hid = h.get("hid")
            if hid is not None:
                hand_by_hid[int(hid)] = self._card_of_item(h)
        for key in ("Battlecry", "Activate", "HeroPower", "EndOfTurn", "HandSpell",
                    "Spell", "Deathrattle", "Rally"):
            v = cont.get(key)
            if not isinstance(v, dict):
                continue
            # Battlecry/Activate 的真实卡 id 在 played.card；其余形态可能在 card/source_card
            for cand in (v.get("card"),
                         (v.get("played") or {}).get("card") if isinstance(v.get("played"), dict) else None,
                         v.get("source_card")):
                if isinstance(cand, (int, float)):
                    return int(cand)
            hid = v.get("hid")
            if hid is not None and int(hid) in hand_by_hid:
                return hand_by_hid[int(hid)]
        return None

    @staticmethod
    def _is_destroy_source(cid: int | None) -> bool:
        if cid is None:
            return False
        text = (CAT.get(int(cid)) or {}).get("text_zh") or ""
        return ("消灭" in text) or ("摧毁" in text)

    def _pending_action(self, p: dict) -> int | None:
        pend = (p.get("pending") or [])
        if not pend:
            return None
        top = pend[-1]
        legal = self.legal()
        choose = [i for i in legal if A_CHOOSE <= i < A_CHOOSE + N_CHOICE]
        if "Target" in top:
            opts = (top.get("Target") or {}).get("options") or []
            scores = self._target_scores(opts)
            if self._is_destroy_source(self._pending_source_card(top)):
                # “消灭/摧毁一个友方…”：优先牺牲最不值钱的目标，绝不主动吃掉核心
                order = sorted(range(len(opts)), key=lambda i: (scores[i], i))
            else:
                # 增益/指向强化：优先核心载体（放大器 > 受益者卡 > keep > 其它）
                order = sorted(range(len(opts)), key=lambda i: (-scores[i], i))
            for i in order:
                a = choose_action(i)
                if a in legal:
                    return a
        if "ChooseOne" in top:
            # 选项文本不落在 pending 里；取最后一个合法选项。
            # （无畏的食客：后一个选项是“获取 4 张鲜血宝石”，法术触发次数更多。）
            if choose:
                return max(choose)
        if choose:
            return choose[0]  # Discover / 其余：第一个合法选项
        if A_CANCEL in legal:
            return A_CANCEL
        return None

    def resolve_pending(self, limit: int = 64) -> int:
        n = 0
        while n < limit:
            p = self.player()
            if not p.get("pending"):
                return n
            a = self._pending_action(p)
            if a is None:
                return n
            if not self._step(0, a):
                legal = self.legal()
                if not legal:
                    return n
                if not self._step(0, min(legal)):
                    return n
            n += 1
        return n

    # ---- 局面设置 ----
    def setup(self) -> None:
        """英雄选择 → 解掉待选 → 设 6 本/999 金/999 血。"""
        for _ in range(200):
            st = self.state()
            if st.get("phase") != "HeroSelect":
                break
            for q in range(8):
                if not self.g.needs_action(q):
                    continue
                if q == 0:
                    legal = self.legal(0)
                    if legal:
                        self._step(0, min(legal))
                else:
                    try:
                        self.g.bot_play(q)
                    except Exception as exc:  # noqa: BLE001
                        self.step_errors.append(f"hero bot {q}: {exc}")
        self.resolve_pending()
        self.set_player()
        self.resolve_pending()

    def set_player(self) -> None:
        self.dbg(cmd="set_player", p=0, tier=6, gold=999, health=999, free_refreshes=99)

    # ---- 商店管理 ----
    def _make_shop_room(self) -> None:
        """商店满 8 格时腾一格：优先移除不是 beneficiary 候选的随从。"""
        p = self.player()
        shop = p.get("shop") or []
        cands = [i for i, it in enumerate(shop)
                 if "Minion" in self._item(it)
                 and self._card_of_item(it) not in self.payoff_set]
        idx = cands[0] if cands else 0
        self.dbg(cmd="remove", p=0, zone="shop", index=idx)

    def ensure_shop_slot(self, cid: int) -> int | None:
        """保证商店里有一张 cid（缺则注入），返回它的槽位。"""
        cid = int(cid)
        spell = is_spell(cid)
        p = self.player()
        for i, it in enumerate(p.get("shop") or []):
            item = self._item(it)
            if self._card_of_item(it) == cid and (("Spell" in item) == spell):
                return i
        if len(p.get("shop") or []) >= N_SHOP:
            self._make_shop_room()
        cid_str = card_id_of(cid)
        if not cid_str:
            self.inject_fail += 1
            return None
        r = self.dbg(cmd="add_spell" if spell else "add_minion",
                     p=0, zone="shop", card=cid_str)
        if not r.get("ok"):
            self.inject_fail += 1
            return None
        p = self.player()
        slots = [i for i, it in enumerate(p.get("shop") or [])
                 if self._card_of_item(it) == cid]
        if not slots:
            self.inject_fail += 1
            return None
        return slots[-1]

    def _random_universe_minion(self) -> int | None:
        if not self.fodder_cids:
            return None
        return int(self.rng.choice(self.fodder_cids))

    def ensure_fodder(self, min_minions: int = 3) -> None:
        """保证商店至少有若干随从（供“吞噬酒馆随从/酒馆强化”类效果使用）。"""
        for _ in range(10):
            p = self.player()
            shop = p.get("shop") or []
            have = sum(1 for it in shop if "Minion" in self._item(it))
            if have >= min_minions:
                return
            if len(shop) >= N_SHOP:
                self._make_shop_room()
            cid = self._random_universe_minion()
            if cid is None:
                return
            cid_str = card_id_of(cid)
            if not cid_str:
                return
            r = self.dbg(cmd="add_minion", p=0, zone="shop", card=cid_str)
            if not r.get("ok"):
                return

    def _pick_payoff_cids(self) -> list[int]:
        """选可预注入的高本受益种族小兵（先放酒馆，被法术养大后再买）。"""
        race = self.comp.payoff_race
        if not race:
            return []
        cands = [c for c in CAT.values()
                 if c.get("kind") == "minion" and c.get("in_pool")
                 and race in (c.get("races") or [])
                 and int(c["cid"]) in self.universe]
        cands.sort(key=lambda c: (0 if int(c["cid"]) not in self.comp.keep_all else 1,
                                  -int(c.get("tier") or 0),
                                  -(int(c.get("atk") or 0) + int(c.get("hp") or 0)),
                                  int(c["cid"])))
        return [int(c["cid"]) for c in cands[:6]]

    def inject_payoff_candidates(self, want: int = 3) -> None:
        """把 beneficiary 种族候选注入商店（不购买），等法术养大。"""
        if not self.payoff_cids:
            return
        p = self.player()
        present = {self._card_of_item(it) for it in (p.get("shop") or [])
                   if "Minion" in self._item(it)}
        added = 0
        for cid in self.payoff_cids:
            if cid in present:
                continue
            if self.ensure_shop_slot(cid) is None:
                break
            present.add(cid)
            added += 1
            if added >= want:
                break

    # ---- 手牌处理 ----
    def _hand_index(self, cid: int, spell: bool) -> int | None:
        for i, h in enumerate(self.hand()):
            item = self._item(h)
            if self._card_of_item(h) == cid and (("Spell" in item) == spell):
                return i
        return None

    def cast_all_spells(self) -> int:
        """把手里所有能施放的法术依次打掉（指向类会按优先级选目标）。"""
        n = 0
        while n < 64 and self.spells < MAX_SPELL_CASTS_PER_TURN:
            p = self.player()
            idxs = [i for i, h in enumerate(p.get("hand") or [])
                    if "Spell" in self._item(h)]
            if not idxs:
                break
            done = False
            for i in idxs:
                if self._play_spell(i):
                    done = True
                    n += 1
                    break
            if not done:
                break
        return n

    def _play_spell(self, hand_idx: int) -> bool:
        self.resolve_pending()
        if self.spells >= MAX_SPELL_CASTS_PER_TURN:
            return False
        a = spell_action(hand_idx)
        if a not in self.legal():
            return False
        if not self._step(0, a):
            return False
        self.spells += 1
        self.resolve_pending()
        return True

    def play_minion(self, hand_idx: int, pos: int | None = None) -> int | None:
        """打出手牌随从，返回它的 board eid（失败 None）。"""
        self.resolve_pending()
        p = self.player()
        n = len(p.get("board") or [])
        if n >= N_BOARD:
            if not self.free_slot():
                return None
            p = self.player()
            n = len(p.get("board") or [])
        if pos is None:
            pos = min(n, N_POS - 1)
        a = play_action(hand_idx, pos)
        if a not in self.legal():
            return None
        before = {int(m.get("eid") or 0) for m in p.get("board") or []}
        if not self._step(0, a):
            return None
        self.resolve_pending()
        after = {int(m.get("eid") or 0) for m in self.board()}
        new = after - before
        if not new:
            return None
        return min(new)

    def _magnetize_target(self) -> int | None:
        best, best_score = None, -1
        for i, m in enumerate(self.board()):
            cid = int(m.get("card") or 0)
            if "MECHANICAL" not in races_of(cid):
                continue
            sc = self.comp.score(cid)
            if sc > best_score:
                best, best_score = i, sc
        return best

    def magnetize_hand(self, hand_idx: int) -> bool:
        self.resolve_pending()
        target = self._magnetize_target()
        if target is None:
            return False
        a = magnetize_action(hand_idx, target)
        if a not in self.legal():
            return False
        if not self._step(0, a):
            return False
        self.magnetized += 1
        self.resolve_pending()
        return True

    def sell_eid(self, eid: int) -> bool:
        self.resolve_pending()
        for i, m in enumerate(self.board()):
            if int(m.get("eid") or 0) == int(eid):
                a = sell_action(i)
                if a in self.legal() and self._step(0, a):
                    self.sells += 1
                    self.resolve_pending()
                    return True
        return False

    def free_slot(self) -> bool:
        """腾一个格子：卖优先级最低的非核心随从（优先 cycle / 临时件 / 重复核心）。"""
        board = self.board()
        if not board:
            return False
        # 同一张核心卡出现第 2 份时，多出来的那份可以卖（保留一张即可）
        seen: set[int] = set()
        scored: list[tuple[int, int, int]] = []
        for i, m in enumerate(board):
            cid = int(m.get("card") or 0)
            sc = self.comp.score(cid)
            if cid in seen and sc >= 80:
                sc = 25
            seen.add(cid)
            scored.append((sc, int(m.get("atk") or 0) + int(m.get("hp") or 0), i))
        for sc, _, i in sorted(scored):
            if sc >= 80:
                continue  # keep/放大器/受益者卡的首份永不卖
            if self.sell_eid(int(board[i].get("eid") or 0)):
                return True
        return False

    def _play_keep(self, hand_idx: int) -> bool:
        return self.play_minion(hand_idx) is not None

    # ---- “消灭/摧毁友方”类效果的保护 ----
    def _has_sacrifice_target(self) -> bool:
        """场上是否有可以牺牲的非核心随从（score < 80）。"""
        return any(self.comp.score(int(m.get("card") or 0)) < 80 for m in self.board())

    def _ensure_sacrifice(self) -> bool:
        """需要牺牲目标时，先买一个受益种族“兑现件”放上场当祭品。"""
        if self._has_sacrifice_target():
            return True
        if len(self.board()) >= N_BOARD:
            return False
        for cid in self.payoff_cids:
            if self.buy_card(cid):
                self.use_card(cid)
                return self._has_sacrifice_target()
        return False

    def _discard_hand_card(self, idx: int) -> bool:
        """极少数情况（会消灭自己核心的战吼件且没有祭品）直接弃掉，避免堵手牌。"""
        p = self.player()
        if not (0 <= idx < len(p.get("hand") or [])):
            return False
        r = self.dbg(cmd="remove", p=0, zone="hand", index=idx)
        if r.get("ok"):
            self.discarded += 1
            return True
        return False

    def play_pending_keeps(self) -> None:
        for _ in range(8):
            p = self.player()
            moved = False
            for i, h in enumerate(p.get("hand") or []):
                item = self._item(h)
                if "Minion" not in item:
                    continue
                cid = self._card_of_item(h)
                if cid in self.comp.keep_all or cid in self.comp.amps:
                    if self._play_keep(i):
                        moved = True
                        break
            if not moved:
                return

    def play_keepable_tokens(self) -> None:
        """把受益种族/keep 类生成物摆上场（有空格才做，不抢核心位）。"""
        for _ in range(8):
            p = self.player()
            if len(p.get("board") or []) >= N_BOARD:
                return
            moved = False
            for i, h in enumerate(p.get("hand") or []):
                item = self._item(h)
                if "Minion" not in item:
                    continue
                cid = self._card_of_item(h)
                if self.comp.keepable(cid) or is_magnetic(cid):
                    if self._play_keep(i) or self.magnetize_hand(i):
                        moved = True
                        break
            if not moved:
                return

    def ensure_hand_room(self) -> bool:
        """手牌满 10 时先腾位置：施法 → 磁力 → 摆 keep/生成物 → 打出即卖。"""
        for _ in range(4):
            p = self.player()
            if len(p.get("hand") or []) < N_HAND:
                return True
            if self.cast_all_spells() > 0:
                continue
            done = False
            for i, h in enumerate(p.get("hand") or []):
                item = self._item(h)
                mi = item.get("Minion")
                if not mi:
                    continue
                cid = self._card_of_item(h)
                if is_magnetic(cid) and self.magnetize_hand(i):
                    done = True
                    break
            if done:
                continue
            for i, h in enumerate(p.get("hand") or []):
                item = self._item(h)
                mi = item.get("Minion")
                if not mi:
                    continue
                cid = self._card_of_item(h)
                if self.comp.keepable(cid) and self._play_keep(i):
                    done = True
                    break
            if done:
                continue
            for i, h in enumerate(p.get("hand") or []):
                item = self._item(h)
                if "Minion" not in item:
                    continue
                eid = self.play_minion(i)
                if eid is not None:
                    self.sell_eid(eid)
                    done = True
                    break
            if not done:
                break
        return len(self.hand()) < N_HAND

    # ---- 购买 ----
    def buy_card(self, cid: int) -> bool:
        cid = int(cid)
        if self.buys >= MAX_BUYS_PER_TURN:
            return False
        self.resolve_pending()
        if not self.ensure_hand_room():
            return False
        slot = self.ensure_shop_slot(cid)
        if slot is None:
            return False
        a = buy_action(slot)
        if a not in self.legal():
            self.buy_fail += 1
            return False
        if not self._step(0, a):
            self.buy_fail += 1
            return False
        self.buys += 1
        self.resolve_pending()
        return True

    def use_card(self, cid: int, cycle: bool = False) -> None:
        """买到的卡立刻处理：法术施放；随从打出/磁力/循环后卖。"""
        cid = int(cid)
        if is_spell(cid):
            idx = self._hand_index(cid, spell=True)
            if idx is not None:
                self._play_spell(idx)
            return
        idx = self._hand_index(cid, spell=False)
        if idx is None:
            return  # CAST_ON_BUY / 已被引擎消耗
        if cid in self.comp.keep_all or cid in self.comp.amps or cid in self.comp.ben_card:
            self._play_keep(idx)
            return
        if self._is_destroy_source(cid):
            # 会消灭友方的循环件：先备好祭品；没有祭品就不打，免得吃掉自己的核心
            if not self._ensure_sacrifice():
                self._discard_hand_card(idx)
                return
        if is_magnetic(cid) and self.magnetize_hand(idx):
            return
        eid = self.play_minion(idx)
        if eid is None:
            return
        # battlecry 生成的牌先处理掉
        self.cast_all_spells()
        self.play_keepable_tokens()
        if cycle or not self.comp.keepable(cid):
            self.sell_eid(eid)
            if cycle:
                self.cycles += 1

    def cleanup_hand(self) -> None:
        """收尾：施法 → 磁力 → 摆 keep/生成物 → 打出即卖。"""
        for _ in range(40):
            if self.actions >= MAX_ACTIONS_PER_TURN:
                return
            p = self.player()
            hand = p.get("hand") or []
            if not hand:
                return
            # 1) 法术
            for i, h in enumerate(hand):
                if "Spell" in self._item(h):
                    if self._play_spell(i):
                        break
                    else:
                        continue
            else:
                # 2) 随从
                progressed = False
                for i, h in enumerate(hand):
                    item = self._item(h)
                    mi = item.get("Minion")
                    if not mi:
                        continue
                    cid = self._card_of_item(h)
                    if self._is_destroy_source(cid):
                        if not self._ensure_sacrifice():
                            self._discard_hand_card(i)
                            progressed = True
                            break
                    if is_magnetic(cid) and self.magnetize_hand(i):
                        progressed = True
                        break
                    if self.comp.keepable(cid) or cid in self.comp.keep_all:
                        if self._play_keep(i):
                            progressed = True
                            break
                        continue
                    eid = self.play_minion(i)
                    if eid is None:
                        continue
                    self.cast_all_spells()
                    self.play_keepable_tokens()
                    self.sell_eid(eid)
                    progressed = True
                    break
                if not progressed:
                    return
                continue
            # 法术走了一个就继续外层循环

    # ---- 主动技能 / 发动 ----
    def activate_board(self) -> None:
        """点掉场上所有可用的“发动”效果（复映无人机/海藻护卫/地卜术师…）。"""
        for i in range(N_BOARD):
            if self.actions >= MAX_ACTIONS_PER_TURN:
                return
            self.resolve_pending()
            board = self.board()
            if i >= len(board):
                return
            a = A_ACTIVATE + i
            if a in self.legal():
                if self._step(0, a):
                    self.activations += 1
                    self.resolve_pending()

    # ---- 站位 ----
    def arrange_board(self) -> None:
        """按 position 规则（相邻/最左/最右）用 A_MOVE 调整站位。"""
        rules = self.comp.position
        if not rules:
            return
        cur = self.board_cids()
        if len(cur) < 2:
            return
        desired = list(cur)
        for cid, adjs, why in rules:
            if cid not in desired:
                continue
            anchor = None
            for a in adjs:
                if a in desired:
                    anchor = a
                    break
            if anchor is None:
                continue
            desired.pop(desired.index(cid))
            idx = desired.index(anchor)
            if "最右" in why:
                desired.insert(idx, cid)        # anchor 留在最右，cid 放它左边
            elif "最左" in why:
                desired.insert(idx + 1, cid)    # anchor 留在最左，cid 放它右边
            else:
                desired.insert(idx + 1, cid)
        for i in range(len(desired)):
            self.resolve_pending()
            cur = self.board_cids()
            if i >= len(cur) or cur[i] == desired[i]:
                continue
            try:
                j = cur.index(desired[i], i)
            except ValueError:
                continue
            a = move_action(j, i)
            if a in self.legal():
                self._step(0, a)
                self.resolve_pending()

    # ---- 单回合 ----
    def begin_turn(self) -> None:
        self.actions = 0
        self.buys = 0
        self.cycles = 0
        self.sells = 0
        self.spells = 0
        self.activations = 0
        self.magnetized = 0
        self.set_player()
        self.resolve_pending()
        self.ensure_fodder(3)

    def keep_cap(self, turn: int) -> int:
        """核心 keep 的摆场上限：给循环件/受益种族兑现件留 1 格。"""
        reserve = 0
        for lp in self.comp.loops:
            if not lp.active(turn):
                continue
            if lp.play_then_sell or any(c in self.comp.cycle for c in lp.buy):
                reserve = 1
                break
        if reserve == 0 and self.payoff_cids:
            reserve = 1
        return max(1, min(self.comp.keep_max_slots, N_BOARD - reserve))

    def place_keeps(self, turn: int) -> None:
        cap = self.keep_cap(turn)
        placed = sum(1 for cid in self.comp.keep_order if self.board_has(cid))
        owned = self.owned_cids()
        for cid in self.comp.keep_order:
            if placed >= cap:
                break
            if self.board_has(cid):
                continue
            if cid in owned:
                continue  # 已在手牌，交给 play_pending_keeps
            if not self.ensure_hand_room():
                break
            if self.buy_card(cid):
                self.use_card(cid)
                owned.add(cid)
                if self.board_has(cid):
                    placed += 1
        self.play_pending_keeps()

    def loop_pass(self, lp: Loop) -> bool:
        """一条循环完整走一遍 buy 列表；返回是否有买入。"""
        bought = False
        buy_cap = MAX_BUYS_PER_TURN - (1 if self.payoff_cids else 0)
        for cid in lp.buy:
            if self.buys >= buy_cap or self.actions >= MAX_ACTIONS_PER_TURN:
                return bought
            if cid in self.comp.keep_all and self.board_has(cid):
                continue
            if cid in self.comp.cycle and self.cycles >= MAX_CYCLES_PER_TURN:
                continue
            if is_spell(cid) and self.spells >= MAX_SPELL_CASTS_PER_TURN:
                continue
            if not self.buy_card(cid):
                continue
            bought = True
            self.use_card(cid, cycle=(cid in self.comp.cycle))
        return bought

    def run_loops(self, turn: int) -> None:
        """活动循环轮流推进（轮转分配每回合 12 次购买预算，避免第一条循环吃光）。"""
        active = [lp for lp in self.comp.loops if lp.active(turn)]
        if not active:
            return
        buy_cap = MAX_BUYS_PER_TURN - (1 if self.payoff_cids else 0)
        for _ in range(MAX_LOOP_ITERS * 2):
            if self.actions >= MAX_ACTIONS_PER_TURN or self.buys >= buy_cap:
                return
            progressed = False
            for lp in active:
                if self.loop_pass(lp):
                    progressed = True
                if self.buys >= buy_cap or self.actions >= MAX_ACTIONS_PER_TURN:
                    break
            if not progressed:
                return

    def buy_best_payoff(self) -> None:
        """把商店里被养大的 beneficiary 种族随从买下来兑现。"""
        for _ in range(N_BOARD):
            if self.buys >= MAX_BUYS_PER_TURN:
                return
            p = self.player()
            free = N_BOARD - len(p.get("board") or [])
            if free <= 0:
                return
            if not self.ensure_hand_room():
                return
            cands = []
            for it in p.get("shop") or []:
                item = self._item(it)
                mi = item.get("Minion")
                if not mi:
                    continue
                cid = self._card_of_item(it)
                if cid in self.payoff_set:
                    cands.append((int(mi.get("atk") or 0) + int(mi.get("hp") or 0), cid))
            if not cands and self.payoff_cids:
                # 商店里的兑现件可能已被“吞噬酒馆随从”类效果吃掉：补注一张再买，
                # 保证终局盘面有足够的受益种族数量（受益者计数按盘面算）。
                for cid in self.payoff_cids:
                    if self.ensure_shop_slot(cid) is not None:
                        cands.append((0, cid))
                        break
            if not cands:
                return
            cands.sort(reverse=True)
            bought = False
            for _, cid in cands:
                if self.buy_card(cid):
                    self.use_card(cid)
                    bought = True
                    break
            if not bought:
                return

    def recruit_turn(self, turn: int) -> None:
        self.place_keeps(turn)
        self.activate_board()
        self.inject_payoff_candidates(3)
        if any(lp.active(turn) for lp in self.comp.loops):
            self.run_loops(turn)
        # 收尾顺序：先清手牌里的临时件，再把酒馆里养大的受益种族兑现件买上来，
        # 这样记录时盘面上的受益者数量不会被临时 token 挤掉。
        self.cleanup_hand()
        self.buy_best_payoff()
        self.arrange_board()

    # ---- 结束回合 / 推进 ----
    def advance(self, turn: int) -> bool:
        """seat0 结束回合，bot 推完其它座位；返回是否成功进入下一回合。"""
        self.resolve_pending()
        if self.g.needs_action(0) and A_END in self.legal():
            if not self._step(0, A_END):
                return False
        for _ in range(8):
            acted = False
            for q in range(1, 8):
                if self.g.needs_action(q):
                    try:
                        self.g.bot_play(q)
                        acted = True
                    except Exception as exc:  # noqa: BLE001
                        self.step_errors.append(f"bot {q}: {exc}")
            st = self.state()
            if st.get("turn") != turn or st.get("phase") != "Recruit":
                return True
            if not acted:
                return True
        return False

    # ---- 快照 ----
    def snapshot(self, turn: int, active_loops: list[str]) -> dict:
        p = self.player()
        board = list(p.get("board") or [])
        cids = [int(m.get("card") or 0) for m in board]
        strength = sum(int(m.get("atk") or 0) + int(m.get("hp") or 0) for m in board)
        stats = p.get("stats") or {}
        return {
            "turn": int(turn),
            "strength": int(strength),
            "benef": int(self.comp.beneficiary_count(cids)),
            "actions": int(self.actions),
            "board": [name_of(c) for c in cids],
            "board_stats": [[name_of(int(m.get("card") or 0)),
                             int(m.get("atk") or 0), int(m.get("hp") or 0),
                             bool(m.get("golden"))] for m in board],
            "golden": sum(1 for m in board if m.get("golden")),
            "tier": int(p.get("tier") or 0),
            "buys": int(self.buys),
            "spells": int(self.spells),
            "cycles": int(self.cycles),
            "sells": int(self.sells),
            "activations": int(self.activations),
            "magnetized": int(self.magnetized),
            "hand": len(p.get("hand") or []),
            "shop": len(p.get("shop") or []),
            "active_loops": list(active_loops),
            "stats": {k: int(stats.get(k) or 0) for k in (
                "minions_bought", "cards_bought", "spells_cast", "tavern_spells_cast",
                "battlecries_triggered", "deathrattles_triggered", "magnetized",
                "cards_played", "golden_played", "minions_sold", "tavern_atk",
                "tavern_hp", "tavern_elemental_atk", "tavern_elemental_hp",
                "gem_atk", "gem_hp", "elem_give_atk", "elem_give_hp", "spell_atk",
                "spell_hp", "beetle_atk", "beetle_hp", "knight_bonus",
                "undead_atk", "undead_hp", "volumizer_atk", "volumizer_hp")},
        }


# ---------------------------------------------------------------------------
# 单套执行
# ---------------------------------------------------------------------------
def _structural_issues(sb: Sandbox, comp: Comp, turns: list[dict]) -> list[str]:
    out: list[str] = []
    if sb.inject_fail > 0:
        out.append(f"注入失败 {sb.inject_fail} 次")
    if sb.buy_fail > 3:
        out.append(f"购买失败 {sb.buy_fail} 次")
    if comp.keep_order and not any(
            any(nm in t["board"] for nm in [name_of(c) for c in comp.keep_order])
            for t in turns):
        out.append("规格 keep 从未上场")
    if not turns:
        out.append("没有记录到任何回合")
    if len(sb.step_errors) > 8:
        out.append(f"引擎动作异常 {len(sb.step_errors)} 次")
    return out


def run_comp(sp: dict, turns: int = 12) -> dict:
    """跑一套规格，返回完整记录（含逐回合强度曲线与判定）。"""
    comp = compile_spec(sp)
    rec: dict = {
        "id": str(sp.get("id") or ""),
        "name": str(sp.get("name") or ""),
        "beneficiary": comp.ben,
        "min_count": comp.min_count,
        "loops": [{"name": lp.name, "phase": list(lp.phase),
                   "play_then_sell": lp.play_then_sell,
                   "buy": [name_of(c) for c in lp.buy],
                   "keep": [name_of(c) for c in lp.keep]} for lp in comp.loops],
        "keep": [name_of(c) for c in comp.keep_order],
        "cycle": [name_of(c) for c in sorted(comp.cycle)],
        "hold": [name_of(c) for c in sorted(comp.hold)],
        "spells": [name_of(c) for c in sorted(comp.spells)],
        "econ": [name_of(c) for c in sorted(comp.econ)],
        "amplifiers": [name_of(c) for c in sorted(comp.amps)],
        "position": [{"card": name_of(c), "adjacent_to": [name_of(a) for a in adjs],
                      "why": why} for c, adjs, why in comp.position],
        "start_window": comp.start_window,
        "unresolved_names": sorted(set(comp.unresolved)),
        "spec_unavailable": [u.get("name") for u in (sp.get("unavailable") or [])
                             if isinstance(u, dict)],
        "turns": [],
        "seed": None,
        "missing": [],
        "structural": [],
        "step_errors": [],
    }
    if comp.unresolved:
        rec["missing"] = list(comp.unresolved)
        rec["verdict"] = "POOL_MISSING"
        rec["reason"] = "规格里有无法解析的卡名：" + "、".join(comp.unresolved)
        return rec

    seed, missing, notes = find_seed(comp)
    rec["missing"] = list(missing)
    rec["pool_notes"] = list(notes)
    if seed is None:
        rec["verdict"] = "POOL_MISSING"
        rec["reason"] = "必需卡不可得：" + "、".join(missing)
        return rec
    rec["seed"] = int(seed)

    sb = Sandbox(comp, seed)
    try:
        sb.setup()
        st = sb.state()
        base_turn = int(st.get("turn") or 1)
        target = base_turn + max(0, int(turns) - 1)
        while True:
            st = sb.state()
            turn = int(st.get("turn") or 0)
            if st.get("phase") != "Recruit" or turn > target:
                break
            sb.begin_turn()
            active = [lp.name for lp in comp.loops if lp.active(turn)]
            sb.recruit_turn(turn)
            rec["turns"].append(sb.snapshot(turn, active))
            if not sb.advance(turn):
                break
            if sb.g.is_over():
                break
    except Exception as exc:  # noqa: BLE001 - 单套失败不影响 31 套全跑
        import traceback
        rec["structural"].append(f"执行异常: {exc}")
        rec["step_errors"].append(traceback.format_exc(limit=6))
    finally:
        rec["step_errors"] = sb.step_errors[-20:]
        fb = sb.player()
        rec["final_board"] = [{"name": name_of(int(m.get("card") or 0)),
                               "atk": int(m.get("atk") or 0),
                               "hp": int(m.get("hp") or 0),
                               "golden": bool(m.get("golden"))}
                              for m in fb.get("board") or []]
        rec["final_stats"] = {k: int(v or 0) for k, v in (fb.get("stats") or {}).items()
                              if isinstance(v, (int, float))}
        rec["inject_fail"] = int(sb.inject_fail)
        rec["buy_fail"] = int(sb.buy_fail)
        rec["discarded"] = int(sb.discarded)
        rec["truncated_combats"] = int(getattr(sb.g, "truncated_combats", 0) or 0)
        rec["structural"] = list(rec.get("structural") or []) + _structural_issues(
            sb, comp, rec["turns"])

    rec["verdict"], rec["reason"] = judge(rec)
    return rec


# ---------------------------------------------------------------------------
# 三态判定
# ---------------------------------------------------------------------------
def judge(rec: dict) -> tuple[str, str]:
    """三态判定（POOL_MISSING / IMPL_ERR / OK / WEAK）。

    规则（任务给定）：
    - POOL_MISSING：必需卡不在本局 universe；
    - IMPL_ERR：实现层结构性问题（注入/购买失败、规格 keep 从未上场 …）；
    - OK：受益者 ≥ min_count 且 终局强度 ≥ 2× 首回合；
    - WEAK：其余（成长不足或受益不足，附原因）。
    """
    missing = rec.get("missing") or []
    if missing:
        return "POOL_MISSING", "必需卡不可得：" + "、".join(missing)
    structural = rec.get("structural") or []
    if structural:
        return "IMPL_ERR", "；".join(structural)
    turns = rec.get("turns") or []
    if not turns:
        return "IMPL_ERR", "没有记录到任何回合"
    first = max(1, int(turns[0].get("strength") or 0))
    final = int(turns[-1].get("strength") or 0)
    benef = int(turns[-1].get("benef") or 0)
    need = int(rec.get("min_count") or 1)
    ratio = final / first
    if benef >= need and final >= 2 * first:
        return "OK", f"受益 {benef}≥{need}，强度 {first}→{final}（{ratio:.1f}×）"
    reasons = []
    if benef < need:
        reasons.append(f"受益 {benef}<{need}")
    if final < 2 * first:
        reasons.append(f"成长 {first}→{final} 未达 2×（{ratio:.1f}×）")
    return "WEAK", "；".join(reasons)


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------
def _curve(strengths: list[int], limit: int = 8) -> str:
    if not strengths:
        return "-"
    if len(strengths) <= limit:
        return "→".join(str(s) for s in strengths)
    head = strengths[: limit - 2]
    return "→".join(str(s) for s in head) + f"→…→{strengths[-1]}"


def _growth(rec: dict) -> float:
    turns = rec.get("turns") or []
    if not turns:
        return 0.0
    return int(turns[-1]["strength"]) / max(1, int(turns[0]["strength"]))


def _totals(rec: dict) -> dict:
    turns = rec.get("turns") or []
    return {
        "buys": sum(int(t.get("buys") or 0) for t in turns),
        "spells": sum(int(t.get("spells") or 0) for t in turns),
        "cycles": sum(int(t.get("cycles") or 0) for t in turns),
        "sells": sum(int(t.get("sells") or 0) for t in turns),
        "activations": sum(int(t.get("activations") or 0) for t in turns),
        "magnetized": sum(int(t.get("magnetized") or 0) for t in turns),
        "turns": len(turns),
    }


def _spec_issues(results: list[dict]) -> list[str]:
    """从结果里归纳规格/执行器的已知问题（不改 data/comp_exec.json）。"""
    out: list[str] = []
    over = []
    under = []
    for rec in results:
        sid = rec["id"]
        keep_n = len(rec.get("keep") or [])
        if keep_n > 7:
            over.append(f"{sid}（keep {keep_n} 张 > 7 格）")
        ben = rec.get("beneficiary") or {}
        if ben.get("kind") == "race":
            keep_race = 0
            for nm in rec.get("keep") or []:
                c = _pick_card(nm)
                if c and ben.get("value") in (c.get("races") or []):
                    keep_race += 1
            if keep_race < int(rec.get("min_count") or 1):
                under.append(f"{sid}（keep 里 {ben.get('value')} 仅 {keep_race} < {rec.get('min_count')}，需靠酒馆兑现件补）")
    if over:
        out.append("- keep 总数超过 7 格、必须靠“成型后撤经济组件”取舍的套："
                   + "；".join(over) + "。执行器按“放大器 > 受益者卡 > loop keep > econ”优先级保留。")
    if under:
        out.append("- keep 数量本身达不到 beneficiary.min_count、必须买酒馆里的受益种族随从补足的套："
                   + "；".join(under) + "。执行器会预注入并养大这些“兑现件”。")
    unavailable = [f"{r['id']}（{len(r.get('spec_unavailable') or [])} 张）"
                   for r in results if r.get("spec_unavailable")]
    if unavailable:
        out.append("- 规格 `unavailable` 列出的当前卡池不可得卡（不属于必需卡，故不影响 POOL 判定）："
                   + "、".join(unavailable) + "。")
    windows = [f"{r['id']}（{json.dumps(r['start_window'], ensure_ascii=False)}）"
               for r in results if r.get("start_window")]
    if windows:
        out.append("- 带 `start_window` 建议的套：" + "、".join(windows)
                   + "。沙盒从第 1 回合就是 6 本/无限金，窗口只记录、不限制执行。")
    return out


def write_report(results: list[dict], path: str, turns: int) -> None:
    lines: list[str] = []
    counts: dict[str, int] = {}
    for r in results:
        counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
    lines.append("# 31 套规格驱动沙盒报告（comp_run2 v3）")
    lines.append("")
    lines.append(f"- 生成时间：{datetime.now().isoformat(timespec='seconds')}")
    lines.append(f"- 命令：`PYTHONPATH=rust/python:. python scripts/comp_run2.py --all --turns {turns}`")
    lines.append(f"- 沙盒：6 本、金币 999、血量 999、free_refreshes=99、禁用饰品 "
                 "`BG36_MagicItem_414`、所需卡直接注入商店后真实购买")
    lines.append(f"- 判定：OK = 受益者 ≥ `beneficiary.min_count` 且 终局强度 ≥ 2× 首回合；"
                 "WEAK = 成长/受益不足；IMPL_ERR = 执行层结构性问题；"
                 "POOL_MISSING = 必需卡不在本局 universe")
    lines.append(f"- 汇总：**OK {counts.get('OK', 0)} / WEAK {counts.get('WEAK', 0)} / "
                 f"IMPL_ERR {counts.get('IMPL_ERR', 0)} / POOL_MISSING {counts.get('POOL_MISSING', 0)}**"
                 f"（共 {len(results)} 套）")
    lines.append("")
    lines.append("> **怎么看这份结果**：沙盒每回合白送 999 金币、12 次购买、6 本卡池，所以 31 套都"
                 "“能滚起来”并不等于真实对局都能成型；本报告的结论是**机制链路是否打通**"
                 "（购买触发/施法触发/磁力吸附/酒馆强化/战吼成长等确实在引擎里发生），"
                 "绝对值不能拿去和真实对局强度对比。三态判定函数本身（OK/WEAK/IMPL_ERR/"
                 "POOL_MISSING）在 `tests/test_comp_sandbox.py` 里逐态覆盖。")
    lines.append("")
    lines.append("## 31 套总表")
    lines.append("")
    lines.append("| # | 阵容 | 判定 | 回合 | 首→终 (倍数) | 受益/需 | 买 | 施法 | 循环 | 逐回合强度 | 原因 |")
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|")
    for r in results:
        turns_r = r.get("turns") or []
        first = int(turns_r[0]["strength"]) if turns_r else 0
        final = int(turns_r[-1]["strength"]) if turns_r else 0
        benef = int(turns_r[-1]["benef"]) if turns_r else 0
        tot = _totals(r)
        lines.append(
            f"| {r['id']} | {r['name']} | **{r['verdict']}** | {tot['turns']} | "
            f"{first}→{final} ({_growth(r):.1f}×) | {benef}/{r.get('min_count', 1)} | "
            f"{tot['buys']} | {tot['spells']} | {tot['cycles']} | "
            f"{_curve([int(t['strength']) for t in turns_r])} | {r.get('reason') or ''} |")
    lines.append("")
    lines.append("## 逐套原因与盘面")
    lines.append("")
    for r in results:
        turns_r = r.get("turns") or []
        tot = _totals(r)
        lines.append(f"### {r['id']} {r['name']} — {r['verdict']}")
        lines.append("")
        lines.append(f"- 种子：`{r.get('seed')}`；回合：{tot['turns']}；"
                     f"买 {tot['buys']} / 施法 {tot['spells']} / 循环 {tot['cycles']} / "
                     f"卖出 {tot['sells']} / 发动 {tot['activations']} / 磁力 {tot['magnetized']}")
        if r.get("missing"):
            lines.append(f"- 缺卡：{'、'.join(r['missing'])}")
        lines.append(f"- 原因：{r.get('reason')}")
        if r.get("spec_unavailable"):
            lines.append(f"- 规格 unavailable：{'、'.join(str(x) for x in r['spec_unavailable'])}")
        if r.get("structural"):
            lines.append(f"- 结构性问题：{'；'.join(r['structural'])}")
        if r.get("discarded"):
            lines.append(f"- 弃牌 {r['discarded']} 张（会误伤核心且找不到祭品的循环件）")
        if r.get("truncated_combats"):
            lines.append(f"- 战斗被引擎守卫截断 {r['truncated_combats']} 次")
        if r.get("inject_fail") or r.get("buy_fail"):
            lines.append(f"- 注入失败 {r.get('inject_fail', 0)} / 购买失败 {r.get('buy_fail', 0)}")
        if r.get("final_board"):
            board_txt = "、".join(
                (f"{m['name']}{'★' if m.get('golden') else ''} {m['atk']}/{m['hp']}"
                 for m in r["final_board"])) or "（空）"
            lines.append(f"- 终局盘面：{board_txt}")
        st = r.get("final_stats") or {}
        ev = (f"minions_bought={st.get('minions_bought', 0)}"
              f" / spells_cast={st.get('spells_cast', 0)}"
              f" / tavern_spells_cast={st.get('tavern_spells_cast', 0)}"
              f" / battlecries={st.get('battlecries_triggered', 0)}"
              f" / deathrattles={st.get('deathrattles_triggered', 0)}"
              f" / magnetized={st.get('magnetized', 0)}")
        extra = []
        for key, label in (("tavern_atk", "酒馆+攻"), ("tavern_hp", "酒馆+血"),
                           ("tavern_elemental_atk", "酒馆元素+攻"),
                           ("gem_atk", "宝石+攻"), ("gem_hp", "宝石+血"),
                           ("beetle_atk", "甲虫+攻"), ("beetle_hp", "甲虫+血"),
                           ("undead_atk", "亡灵+攻"), ("knight_bonus", "骑士成长")):
            if int(st.get(key) or 0):
                extra.append(f"{label}={int(st[key])}")
        if extra:
            ev += " / " + "、".join(extra)
        lines.append(f"- 机制证据：{ev}")
        lines.append(f"- 逐回合强度：{_curve([int(t['strength']) for t in turns_r])}")
        lines.append("")
    lines.append("## 规格 / 执行器发现的问题")
    lines.append("")
    issues = _spec_issues(results)
    lines.extend(issues if issues else ["- 无。"])
    lines.append("- 旧版 `comp_run2.py` 的两个编码 bug 已修：① `A_PLAY + hand` → "
                 "`A_PLAY + hand*8 + pos`（法术 pos=0）；② `player_json().card` 直接是 "
                 "`catalog_json().cid`，旧版 +1 属于 off-by-one。")
    lines.append("- 另一个真实的坑：以脚本方式运行（`python scripts/comp_run2.py`）时 "
                 "`sys.path[0]` 是 `scripts/`，其中有一份**过时的** `scripts/hsbg/` 快照，"
                 "会把 `import hsbg.az.train.game_rules` 抢走（那份没有 `banned_trinkets`，"
                 "导致配置 JSON 变成 `None`、饰品禁用失效、结果与直接 import 不一致）。"
                 "本版在导入前无条件把仓库根与 `rust/python` 提到 `sys.path` 最前。")
    lines.append("- `data/comp_exec.json` 未做任何修改；判定为 POOL_MISSING 的触发条件"
                 "（`in_pool=False` 的必需卡）用单元测试里的假规格覆盖，当前 31 套的必需卡"
                 "都有 in_pool 版本。")
    lines.append("- 战斗阶段（进击/亡语/复生/圣盾破裂等）的永久成长发生在战斗里；本报告记录的是"
                 "**每回合招募结束时的盘面强度**，因此纯战斗型成长会偏保守。")
    lines.append("")
    lines.append("## 沙盒与判定的边界")
    lines.append("")
    lines.append("- 只精控 seat 0；其余 7 座交给引擎 bot，战斗由引擎自动跑。")
    lines.append("- 强度 = 招募结束、结束回合前的盘面 Σ(atk+hp)，不包含手牌、酒馆、全局计数器；"
                 "甲虫/亡灵攻击力等全局成长改为在“机制证据”里单独列出。")
    lines.append("- `start_window` 是攻略建议（第 4/6/8 回合前启动），沙盒从第 1 回合就是 6 本，"
                 "所以只记录不限制。")
    lines.append("- 指向性效果：增益类优先指向放大器/受益者卡；`消灭/摧毁友方` 类优先指向非核心"
                 "祭品，没有祭品时宁可不打（避免把核心吃掉）。")
    lines.append("- keep/amplifier 的首份永不卖；同一张核心卡在场上出现第 2 份时，多出来的那份"
                 "视为可卖件（保留一张），用来给循环件腾格子。")
    lines.append("")
    lines.append("## 可复现命令")
    lines.append("")
    lines.append("```bash")
    lines.append(f"PYTHONPATH=rust/python:. python scripts/comp_run2.py --all --turns {turns}")
    lines.append("PYTHONPATH=rust/python:. python scripts/comp_run2.py --plan 30 --turns 12 --trace")
    lines.append("PYTHONPATH=rust/python:. /opt/conda/bin/python -m pytest tests/test_comp_sandbox.py -q")
    lines.append("```")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _print_result(r: dict, trace: bool) -> None:
    tot = _totals(r)
    turns_r = r.get("turns") or []
    first = int(turns_r[0]["strength"]) if turns_r else 0
    final = int(turns_r[-1]["strength"]) if turns_r else 0
    benef = int(turns_r[-1]["benef"]) if turns_r else 0
    print("%-3s %-20s %-11s 回合%2d 首%5d→终%5d(%.1f×) 受益%2d/%d 买%3d 法%3d 循%3d | %s"
          % (r["id"], r["name"], r["verdict"], tot["turns"], first, final,
             _growth(r), benef, r.get("min_count", 1),
             tot["buys"], tot["spells"], tot["cycles"], r.get("reason") or ""))
    if r.get("missing"):
        print("    缺卡：%s" % "、".join(r["missing"]))
    if trace:
        for t in turns_r:
            print("    t%-2d 强度%5d 受益%2d 买%2d 法%2d 循%2d 卖出%2d 发动%d 磁力%d | %s"
                  % (t["turn"], t["strength"], t["benef"], t["buys"], t["spells"],
                     t["cycles"], t["sells"], t["activations"], t["magnetized"],
                     "、".join(t["board"])))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="规格驱动套路沙盒执行器（v3）")
    ap.add_argument("--plan", default="", help="只跑某一套（id，如 04）")
    ap.add_argument("--all", action="store_true", help="跑全部 31 套")
    ap.add_argument("--turns", type=int, default=12, help="回合数（默认 12）")
    ap.add_argument("--out", default="runs/comp_sim.json", help="全量 JSON 输出")
    ap.add_argument("--report", default="runs/comp_sim_report.md", help="Markdown 报告输出")
    ap.add_argument("--trace", action="store_true", help="打印逐回合 trace")
    ap.add_argument("--no-write", action="store_true", help="只打印，不写文件")
    a = ap.parse_args(argv)

    if not a.all and not a.plan:
        ap.error("用 --plan <id> 或 --all")
    todo = SPECS if a.all else [s for s in SPECS if str(s.get("id")) == a.plan]
    if not todo:
        ap.error(f"找不到规格：{a.plan}")

    results = [run_comp(sp, a.turns) for sp in todo]
    for r in results:
        _print_result(r, a.trace)
    counts: dict[str, int] = {}
    for r in results:
        counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
    print("\n汇总：%s（共 %d 套）" % (
        " / ".join(f"{k} {v}" for k, v in sorted(counts.items())), len(results)))

    if not a.no_write:
        out = a.out if os.path.isabs(a.out) else os.path.join(ROOT, a.out)
        payload = {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "turns": a.turns,
            "sandbox": {"tier": 6, "gold": 999, "health": 999, "free_refreshes": 99,
                        "banned_trinkets": ["BG36_MagicItem_414"],
                        "cards_injected_to_shop": True},
            "summary": counts,
            "results": results,
        }
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)
        rep = a.report if os.path.isabs(a.report) else os.path.join(ROOT, a.report)
        write_report(results, rep, a.turns)
        print("写出：%s\n       %s" % (os.path.relpath(out, ROOT), os.path.relpath(rep, ROOT)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
