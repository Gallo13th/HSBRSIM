"""相对对手世界（Part A）：训练采集侧的目标强度接线、盘面 split、互斥守卫。

需要引擎 + torch，CPU 上用 tiny 网络跑少量局。``docs/DECISIONS.md`` D-20261123-07 / D-20261124-02。

(a) ``collect_ppo_lockstep`` 的新参数全为默认值时，与「只把旧参数转给 ``inject_turn``」的对照逐位相同
    （records 的动作 / logprob / 特征、每局终局 ``state_json``、整份 meta）；
(b) 给了目标强度表与座位乘数时，被注入座位在**注入后**的战团总强度 = ``m_k × 表值 × 系数``
    （±2%；引擎拒绝的座位-回合排除并计数）。乘数按座位在本轮名单里的序号取：某个座位没被注入
    （p<1 掷骰没过）时，其余座位的乘数不变；
(c) ``human_board_split="train,calibration"``：worker 载入的库不含 ``evaluation`` 行，缓存键带 split；
(d) 目标强度表与 legacy 封顶环境变量同时存在时报错；缩放统计能经 ``runlog`` 进训练 history。

观测手段：把 ``parallel_collect.load_engine()`` 换成一个垫片，``Game()`` 仍建真实对局，只是包一层
只做记录的代理——拦 ``inject_board`` / ``apply_turn_snapshots``（注入真正写引擎的两个入口）与
seat 0 的 ``observe``（learner 每次决策前），其余属性原样转发，不改任何语义。另把 ``human_board_pool``
的 ``random_seats`` 包一层，记下每回合实际抽到的名单。
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import random
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pytest

pytest.importorskip("hsbg_engine", reason="hsbg_engine 未安装")
torch = pytest.importorskip("torch", reason="torch 未安装")
import hsbg_engine as E  # noqa: E402

def _cid(card_id: str) -> int:
    """卡 id -> 当前引擎卡表下标（跨数据版本不要硬编码下标）。"""
    import json as _json
    for _row in _json.loads(E.catalog_json()):
        if _row.get("id") == card_id:
            return int(_row["cid"])
    raise AssertionError(f"card id not in current table: {card_id}")



from hsbg.az.train import human_board_pool as HB  # noqa: E402
from hsbg.az.train import learner_strength as LS  # noqa: E402
from hsbg.az.train import parallel_collect as PC  # noqa: E402
from hsbg.az.train import process_pool as PP  # noqa: E402
from hsbg.az.train.batch_eval import BatchLeafServer, BatchPPOEvaluator  # noqa: E402
from hsbg.az.train.model import build_net, save_checkpoint  # noqa: E402
from hsbg.az.train.ppo import CollectConfig, PPOSelfPlayPolicy, build_batch_from_records  # noqa: E402
from hsbg.az.train.runlog import aggregate_injection, slim_collect  # noqa: E402

CAP_ENV = "HSBRSIM_HUMAN_BOARD_CAP_JSON"
#: 真实卡表里确定是 minion 的两张卡（与 tests/test_human_board_pool.py 相同）。
CARD_A, CARD_B = _cid("BG28_300"), _cid("BG29_611")
MULTS = LS.DEFAULT_SEAT_MULTIPLIERS
#: inject_turn 在目标强度模式下的三个新参数。
NEW_KWARGS = ("strength_table", "strength_factor", "seat_multipliers", "resolve_pending")
HUMAN_SEATS = [3, 4, 5, 6, 7]                 # 传了对手策略、frozen_seats=2 时的名单（升序）
SCALE_KEYS = ("human_scale_mode", "human_scale_count", "human_scale_changed",
              "human_scale_floored", "human_scale_nearest_table", "human_cap_evaluated")
MODE_KEYS = ("human_board_strength_mode", "human_board_strength_factor",
             "human_board_seat_multipliers", "human_board_strength_table_sha")
TURNS = range(1, 18)
ROOT = Path(__file__).resolve().parents[1]


# ────────────────────────── 合成人类库 ──────────────────────────


def detail_row(turn: int, minions, split: str) -> dict:
    """带 ``board_detail`` 的准完整行（full 档可注入）。"""
    return {"turn": int(turn), "strength": sum(a + h for _c, a, h in minions),
            "board": [[c, a, h] for c, a, h in minions],
            "board_detail": [{"card": c, "atk": a, "hp": h, "golden": False, "kw": 0,
                              "bonus_kw": 0, "shield_max": 1, "position": i + 1}
                             for i, (c, a, h) in enumerate(minions)],
            "hand": [], "hand_available": True, "tier": 2, "hero": 371,
            "source": "human_obs_quasi_full", "game_id": f"synthetic-{split}",
            "split": split, "schema": "hsbg.human_state_quasi_full", "schema_version": 1}


def write_library(tmp_path: Path, *, splits=("train", "calibration", "evaluation"),
                  turns=TURNS) -> Tuple[str, Dict[str, int]]:
    """每个 (回合, split) 写 3 行强度不同的行；返回 ``(路径, {split: 行数})``。"""
    rows, counts = [], {}
    for t in turns:
        for split in splits:
            for minions in ([(CARD_A, 2 + t, 3), (CARD_B, 1, 2)],
                            [(CARD_A, 1 + t // 2, 1)],
                            [(CARD_A, 3 + t, 4), (CARD_B, 2, 5), (CARD_A, 1 + t // 3, 1)]):
                rows.append(detail_row(t, minions, split))
                counts[split] = counts.get(split, 0) + 1
    path = tmp_path / "human_lib.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return str(path), counts


def write_cap_table(tmp_path: Path) -> str:
    """legacy 封顶表（每次一个新路径，绕开 human_board_pool 的模块级缓存）。"""
    path = tmp_path / f"cap_{random.randbytes(4).hex()}.json"
    path.write_text(json.dumps({"p90": {str(t): 4.0 * t for t in range(0, 30)}}), encoding="utf-8")
    return str(path)


def set_cap_env(monkeypatch, path: Optional[str]) -> None:
    for k in (CAP_ENV, "HSBRSIM_HUMAN_BOARD_CAP_FACTOR", "HSBRSIM_HUMAN_BOARD_CAP_FLOOR"):
        monkeypatch.delenv(k, raising=False)
    if path:
        monkeypatch.setenv(CAP_ENV, path)
        monkeypatch.setenv("HSBRSIM_HUMAN_BOARD_CAP_FACTOR", "1.15")
        monkeypatch.setenv("HSBRSIM_HUMAN_BOARD_CAP_FLOOR", "5.0")


# ────────────────────────── 引擎垫片（只做观测） ──────────────────────────


def seat_strength(g: Any, seat: int) -> int:
    pj = json.loads(g.player_json(int(seat)))
    return sum(int(m.get("atk") or 0) + int(m.get("hp") or 0) for m in (pj.get("board") or []))


class _GameProxy:
    """真实 ``Game`` 的透传代理；只拦三个方法做记录，不改参数与返回值。"""

    def __init__(self, g: Any, gi: int) -> None:
        object.__setattr__(self, "_g", g)
        object.__setattr__(self, "gi", int(gi))
        #: 本局的注入调用 ``(turn, seat, 引擎是否接受, 注入后战团强度)``，按调用先后
        object.__setattr__(self, "log", [])
        #: learner 每次决策前的 ``(turn, 此时 learner 战团强度)``，按决策先后
        object.__setattr__(self, "obs", [])

    def __getattr__(self, name: str) -> Any:
        return getattr(object.__getattribute__(self, "_g"), name)

    def observe(self, seat: int):
        g = object.__getattribute__(self, "_g")
        if int(seat) == 0:
            object.__getattribute__(self, "obs").append((int(g.turn), seat_strength(g, 0)))
        return g.observe(int(seat))

    def inject_board(self, seat: int, minions: Any, tier: Any = None):
        g = object.__getattribute__(self, "_g")
        rep = g.inject_board(seat, minions, tier)
        object.__getattribute__(self, "log").append(
            (int(g.turn), int(seat), bool(rep.get("applied")), seat_strength(g, int(seat))))
        return rep

    def apply_turn_snapshots(self, snaps: Any, advance: Any = None):
        g = object.__getattribute__(self, "_g")
        rep = g.apply_turn_snapshots(snaps, advance)
        for item in snaps:
            seat = int(item[0])
            object.__getattribute__(self, "log").append(
                (int(g.turn), seat, bool(int(rep.get("applied", 0))), seat_strength(g, seat)))
        return rep


class _EngineShim:
    """顶替 ``parallel_collect.load_engine()`` 的返回值：``Game`` 建真实对局并包代理，其余属性转发。"""

    def __init__(self) -> None:
        self.games: List[_GameProxy] = []

    def Game(self, *a: Any, **k: Any) -> _GameProxy:
        p = _GameProxy(E.Game(*a, **k), len(self.games))
        self.games.append(p)
        return p

    def __getattr__(self, name: str) -> Any:
        return getattr(E, name)

    @property
    def log(self) -> List[Tuple[int, int, int, bool, int]]:
        """全部注入调用 ``(局号, turn, seat, 是否接受, 注入后强度)``。"""
        return [(p.gi, t, seat, applied, strength)
                for p in self.games for (t, seat, applied, strength) in p.log]


# ────────────────────────── 采集驱动 ──────────────────────────


@contextlib.contextmanager
def tiny_eval(seed: int = 1234):
    torch.manual_seed(seed)
    model = build_net(arch="tiny")
    model.eval()
    server = BatchLeafServer(model, device="cpu", batch_size=64, max_wait_ms=1.0)
    try:
        yield model, BatchPPOEvaluator(server)
    finally:
        server.close()


def _digest(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """records 的逐位摘要（特征 / 卡牌 / 掩码 / 动作 / logprob / value / turn / game_id / rank）。"""
    f = np.stack([np.asarray(r["features"], np.float32) for r in records])
    return {
        "features": f.tobytes(),
        "cards": np.stack([np.asarray(r["cards"], np.int32) for r in records]).tobytes(),
        "masks": np.stack([np.asarray(r["mask"], bool) for r in records]).tobytes(),
        "actions": [int(r["action"]) for r in records],
        "logprobs": np.asarray([r["old_logprob"] for r in records], np.float32).tobytes(),
        "values": np.asarray([r["value"] for r in records], np.float32).tobytes(),
        "turns": [int(r["turn"]) for r in records],
        "game_ids": [int(r["game_id"]) for r in records],
        "ranks": [int(r.get("rank", -1)) for r in records],
        "forced": [bool(r.get("forced", False)) for r in records],
    }


def run_collect(lib: str, *, games: int = 6, seed: int = 4242, p: float = 0.9,
                fidelity: str = "full", fast: bool = True, frozen: bool = True,
                legacy_forward: bool = False, strength_table: Any = None,
                factor: float = 1.0, mults: Optional[Sequence[float]] = None,
                shuffle: int = 0, cap_path: Optional[str] = None,
                resolve_pending: int = 0) -> Dict[str, Any]:
    """跑一次 ``collect_ppo_lockstep``。``legacy_forward=True`` 时把新参数剥掉再调 ``inject_turn``。

    测试用的替换（环境变量 / 引擎垫片 / 观测包装）在返回前全部还原，同进程里可以连着跑多次而不串扰。
    返回的 ``calls`` 是真正转给 ``inject_turn`` 的关键字参数，``seat_lists`` 是
    ``(局号, turn, 本轮名单)``。
    """
    mp = pytest.MonkeyPatch()
    try:
        set_cap_env(mp, cap_path)
        shim = _EngineShim()
        mp.setattr(PC, "load_engine", lambda: shim)
        real = PC.inject_human_boards
        real_random_seats = HB.random_seats
        calls: List[Dict[str, Any]] = []
        seat_lists: List[Tuple[int, int, List[int]]] = []

        def wrapper(g: Any, pool: Any, t: int, *rest: Any, **kw: Any) -> Any:
            """观测包装：记下真正转给 ``inject_turn`` 的参数与本轮名单（``seats`` 或它自己抽的名单）。"""
            if legacy_forward:
                for k in NEW_KWARGS:
                    kw.pop(k, None)
            calls.append(dict(kw))
            sampled: List[List[int]] = []

            def recording_random_seats(*a_: Any, **k_: Any) -> Any:
                out = real_random_seats(*a_, **k_)
                sampled.append([int(s) for s in out])
                return out

            HB.random_seats = recording_random_seats
            try:
                return real(g, pool, t, *rest, **kw)
            finally:
                HB.random_seats = real_random_seats
                seats = kw.get("seats")
                name_list = ([int(s) for s in seats] if seats is not None
                             else (sampled[0] if sampled else []))
                seat_lists.append((int(g.gi), int(t), name_list))

        mp.setattr(PC, "inject_human_boards", wrapper)
        pool = HB.load_pool(lib, sample="p75") if lib else None
        with tiny_eval() as (model, ev):
            cfg = CollectConfig(games=games, seed=seed, opponent="bot", behavior="net", max_steps=6000,
                                lockstep=True, fast_act=True, max_actions_per_turn=40,
                                frozen_seats=2 if frozen else 0)
            opp = PPOSelfPlayPolicy(model, device="cpu", config=cfg, eval_fn=ev, seed=99,
                                    move_model=False)
            kw: Dict[str, Any] = {}
            if strength_table is not None:
                kw = {"human_board_strength_table": strength_table,
                      "human_board_strength_factor": factor}
                if mults is not None:
                    kw["human_board_seat_multipliers"] = mults
            if shuffle:
                kw["human_board_seat_mult_shuffle"] = int(shuffle)
            if resolve_pending:
                kw["human_board_resolve_pending"] = int(resolve_pending)
            records, meta = PC.collect_ppo_lockstep(
                model, cfg, eval_fn=ev, device="cpu", seed=seed, games=games,
                opponent_policies=[opp] if frozen else None,
                human_board_pool=pool, human_board_p=p, human_board_seats=5,
                human_board_sample="p75", human_board_fidelity=fidelity,
                human_board_fast_inject=fast, **kw)
        return {"records": records, "meta": meta, "calls": calls, "shim": shim,
                "seat_lists": seat_lists, "digest": _digest(records),
                "states": [g.state_json() for g in shim.games]}
    finally:
        mp.undo()


# ────────────────────────── 命中核对 ──────────────────────────


def _table(scale: float = 120.0, step: float = 20.0) -> Dict[int, float]:
    return {t: scale + step * t for t in TURNS}


def _effective(table: Dict[int, float], turn: int) -> float:
    """表里没有该回合时，``inject_turn`` 退化到最近回合（差值相同取较小者）。"""
    if turn in table:
        return table[turn]
    return table[min(table, key=lambda k: (abs(int(k) - turn), int(k)))]


def _injections(res: Dict[str, Any]) -> Dict[Tuple[int, int], List[Tuple[int, bool, int]]]:
    """``{(局号, turn): [(seat, 引擎是否接受, 注入后强度), …]}``（保持调用先后）。"""
    out: Dict[Tuple[int, int], List[Tuple[int, bool, int]]] = {}
    for gi, turn, seat, applied, strength in res["shim"].log:
        out.setdefault((gi, turn), []).append((seat, applied, strength))
    return out


def _name_lists(res: Dict[str, Any]) -> Dict[Tuple[int, int], List[int]]:
    """``{(局号, turn): 本轮名单}``：``inject_turn`` 每回合实际拿到的座位名单（升序）。"""
    lists = {(gi, turn): seats for gi, turn, seats in res["seat_lists"]}
    for seats in lists.values():
        assert seats == sorted(seats) and len(set(seats)) == len(seats) and 0 not in seats
    return lists


def _check_hits(res: Dict[str, Any], table: Dict[int, float], mults: Sequence[float],
                *, factor: float = 1.0) -> Tuple[int, int, int]:
    """逐个注入调用核对「注入后总强度 = 表值 × factor × m[座位在本轮名单里的序号]」（±2%）。

    返回 ``(命中数, 引擎拒绝数, 落在下限的数)``：拒绝的座位-回合被排除（状态没变）；目标低于随从
    身材下限之和时缩放只能落在下限（``scale_floored``），也单独计数。
    """
    lists, inj = _name_lists(res), _injections(res)
    assert set(lists) == set(inj)                     # 每次注入调用都有对应的名额名单
    ok = rejected = floored = 0
    for key, calls in sorted(inj.items()):
        turn, name_list = key[1], lists[key]
        for seat, applied, strength in calls:
            want = _effective(table, turn) * factor * mults[name_list.index(seat) % len(mults)]
            if not applied:
                rejected += 1
            elif abs(strength - want) <= max(0.5, 0.02 * want):     # 2%，或目标取整的半个单位
                ok += 1
            elif strength > want:
                floored += 1
            else:
                raise AssertionError(f"game {key[0]} turn {turn} seat {seat}: "
                                     f"注入后强度 {strength}，目标 {want}")
    return ok, rejected, floored


def _assert_meta_counts(res: Dict[str, Any], ok: int, rejected: int, floored: int) -> None:
    """核对观测到的注入结果与 meta 的计数一致。

    缩放（以及「是否落在下限」）发生在引擎调用之前，所以 ``human_scale_*`` 把被引擎拒绝的座位-回合
    也各计一次；``human_scale_floored`` 只能在「已接受里落在下限的数」与「再加上被拒绝的数」之间。
    """
    m = res["meta"]
    assert ok + floored == m["human_board_applied"], (ok, floored, m["human_board_applied"])
    assert rejected == m["human_board_rejected"]
    assert m["human_scale_count"] == ok + floored + rejected
    assert floored <= m["human_scale_floored"] <= floored + rejected


def _strength_mode_meta(res: Dict[str, Any], table: Dict[int, float], *, factor: float,
                        mults: Sequence[float]) -> None:
    m = res["meta"]
    assert m["human_scale_mode"] == "strength"
    assert m["human_board_strength_mode"] == "strength"
    assert m["human_board_strength_factor"] == factor
    assert m["human_board_seat_multipliers"] == [float(x) for x in mults]
    assert len(m["human_board_strength_table_sha"]) == 16
    assert m["human_scale_changed"] == m["human_scale_count"]     # 合成表的目标都不等于库里的原始强度
    assert m["human_scale_floored"] == 0                          # 目标 ≥ 77，远高于身材下限之和
    # 表外的回合：每个注入座位都按最近回合缩放并各计一次 scale_nearest_table
    off_table = sum(len(calls) for (_gi, turn), calls in _injections(res).items() if turn not in table)
    assert m["human_scale_nearest_table"] == off_table
    assert m["human_cap_evaluated"] == 0                          # 不再走 legacy 封顶


# ══════════════════════════════ (a) 默认参数逐位不变 ══════════════════════════════


@pytest.mark.parametrize("fid,fast,cap_on", [("full", True, True), ("full", True, False),
                                             ("board", False, True)])
def test_default_params_bit_identical_to_legacy_call(tmp_path, fid, fast, cap_on):
    """新参数全默认：与「只把旧参数转给 inject_turn」逐位相同（records / 终局 state_json / meta）。"""
    lib, _ = write_library(tmp_path)
    cap = write_cap_table(tmp_path) if cap_on else None
    new = run_collect(lib, fidelity=fid, fast=fast, cap_path=cap)
    old = run_collect(lib, fidelity=fid, fast=fast, cap_path=cap, legacy_forward=True)
    assert len(new["records"]) > 0 and new["meta"]["human_board_applied"] > 0
    assert new["digest"] == old["digest"]
    assert new["states"] == old["states"] and len(new["states"]) == len(old["states"])
    assert new["meta"] == old["meta"]
    # 默认值传下去的就是 inject_turn 自己的默认值；对照里不出现新参数
    assert new["calls"] and all(
        kw["strength_table"] is None and kw["strength_factor"] == 1.0
        and kw["seat_multipliers"] is None for kw in new["calls"])
    assert old["calls"] and all(not (set(NEW_KWARGS) & set(kw)) for kw in old["calls"])
    # meta 里没有目标强度模式的新键；封顶开时是旧诊断（mode=cap），关时为空
    assert not (set(MODE_KEYS) | {"human_board_split"}) & set(new["meta"])
    assert new["meta"]["human_scale_mode"] == ("cap" if cap_on else "")
    assert new["meta"]["human_scale_nearest_table"] == 0 and new["meta"]["human_scale_floored"] == 0
    assert (new["meta"]["human_scale_count"] > 0) is cap_on      # 封顶开时真的缩过


def test_default_params_are_deterministic_across_runs(tmp_path):
    """默认参数下同一 seed 跑两遍逐位相同（接线本身不引入随机性）。"""
    lib, _ = write_library(tmp_path)
    a = run_collect(lib, games=4)
    b = run_collect(lib, games=4)
    assert a["digest"] == b["digest"] and a["meta"] == b["meta"] and a["states"] == b["states"]


# ══════════════════════════════ (b) 目标强度命中 ══════════════════════════════


@pytest.mark.parametrize("fid,fast", [("board", False), ("full", True), ("full", False)])
def test_strength_table_hits_target_per_seat(tmp_path, fid, fast):
    """p=1.0：名单固定是座位 3–7，注入后强度 = m_k × 表值（±2%）；引擎拒绝的排除并计数。"""
    lib, _ = write_library(tmp_path)
    table = _table()
    res = run_collect(lib, games=8, p=1.0, fidelity=fid, fast=fast,
                      strength_table=table, mults=MULTS)
    ok, rejected, floored = _check_hits(res, table, MULTS)
    assert ok >= 100 and floored == 0
    _assert_meta_counts(res, ok, rejected, floored)
    _strength_mode_meta(res, table, factor=1.0, mults=MULTS)
    inj, lists = _injections(res), _name_lists(res)
    # 每局每回合：名单都是 3–7，5 个座位都走到引擎
    assert inj and all(seats == HUMAN_SEATS for seats in lists.values())
    assert all([c[0] for c in calls] == HUMAN_SEATS for calls in inj.values())


def test_multiplier_does_not_shift_when_a_seat_is_skipped(tmp_path):
    """p=0.9：某个座位掷骰没过时，后面座位仍用自己的乘数（按名单里的序号，不按被注入的先后）。"""
    lib, _ = write_library(tmp_path)
    table = _table()
    res = run_collect(lib, games=8, p=0.9, strength_table=table, mults=MULTS)
    ok, rejected, floored = _check_hits(res, table, MULTS)
    assert ok >= 50 and floored == 0
    _assert_meta_counts(res, ok, rejected, floored)
    lists, inj = _name_lists(res), _injections(res)
    assert all(seats == HUMAN_SEATS for seats in lists.values())
    # 确实出现了「名单里前面的座位没走到注入、后面的座位照常注入」的回合——
    # 这些回合里后面的座位仍按自己的序号拿乘数（上面的命中核对已经逐个验过）
    gapped = [(key, [c[0] for c in calls])
              for key, calls in inj.items() if [c[0] for c in calls] != HUMAN_SEATS]
    assert gapped, "8 局 × 十几个回合里应当有座位掷骰没过的回合"
    skipped_before_last = [s for _k, s in gapped if len(s) >= 1 and s[-1] != HUMAN_SEATS[len(s) - 1]]
    assert skipped_before_last, "应当有「前面缺座位、最后一个被注入的座位不是名单里同序号那位」的回合"


def test_multiplier_follows_sampled_seat_list_without_opponent_policies(tmp_path):
    """没有对手策略：名单是每回合从不 learner 的 7 席里抽的 5 席（升序），序号相对这一回合的名单。"""
    lib, _ = write_library(tmp_path)
    table = _table()
    res = run_collect(lib, games=8, p=0.9, frozen=False, strength_table=table, mults=MULTS)
    ok, rejected, floored = _check_hits(res, table, MULTS)
    assert ok >= 50 and floored == 0
    _assert_meta_counts(res, ok, rejected, floored)
    _strength_mode_meta(res, table, factor=1.0, mults=MULTS)
    lists, inj = _name_lists(res), _injections(res)
    assert lists and all(len(seats) == 5 and set(seats) <= set(range(1, 8)) for seats in lists.values())
    assert {s for seats in lists.values() for s in seats} == set(range(1, 8))   # 7 个座位都被抽到过
    assert len({tuple(seats) for seats in lists.values()}) > 1                 # 名单每回合都不一样
    # 被跳过的座位（掷骰没过 / 被拒绝）仍占着自己的序号：被注入座位的序号序列会出现「缺档」
    patterns = set()
    for key, calls in inj.items():
        pos = [lists[key].index(c[0]) for c in calls if c[1]]
        assert pos == sorted(pos)
        patterns.add(tuple(pos))
    assert any(b - a > 1 for p in patterns for a, b in zip(p, p[1:])), sorted(patterns)[:12]


def test_factor_and_json_roundtripped_config(tmp_path):
    """系数乘进目标；CollectConfig 经 JSON 往返（键变字符串、tuple 变 list）后采集结果逐位相同。"""
    lib, _ = write_library(tmp_path)
    table = _table()
    cfg_kw = dict(games=4, seed=777, opponent="bot", behavior="net", max_steps=6000, lockstep=True,
                  fast_act=True, human_boards=lib, human_board_p=0.9, human_board_seats=5,
                  human_board_fidelity="full", human_board_fast_inject=True)
    cfg_a = CollectConfig(human_board_strength_table=table,
                          human_board_strength_factor=1.25,
                          human_board_seat_multipliers=MULTS, **cfg_kw)
    rt = json.loads(json.dumps(dataclasses.asdict(cfg_a)))
    assert set(rt["human_board_strength_table"]) == {str(t) for t in TURNS}
    assert isinstance(rt["human_board_seat_multipliers"], list)
    cfg_b = CollectConfig(**rt)                                      # JSON 往返后是 list，照样能用
    outs = []
    for cfg in (cfg_a, cfg_b):
        outs.append(run_collect(lib, games=4, seed=777,
                                strength_table=cfg.human_board_strength_table,
                                factor=cfg.human_board_strength_factor,
                                mults=cfg.human_board_seat_multipliers))
    assert outs[0]["digest"] == outs[1]["digest"]
    assert outs[0]["meta"] == outs[1]["meta"] and outs[0]["states"] == outs[1]["states"]
    ok, rejected, floored = _check_hits(outs[0], table, MULTS, factor=1.25)
    assert ok > 0 and floored == 0
    _assert_meta_counts(outs[0], ok, rejected, floored)
    _strength_mode_meta(outs[0], table, factor=1.25, mults=MULTS)


# ══════════════════════════════ 跑步机闭环 / history ══════════════════════════════


def test_eot_matches_next_turn_start_and_table_updates(tmp_path):
    """端到端：用仓库里的初始表采集 → 建 batch → 回合末强度 = 下一回合起点强度 → update_table。"""
    init_path = ROOT / "data" / "relative_world_init_table.json"
    assert init_path.is_file(), "缺 data/relative_world_init_table.json（scripts/build_strength_init.py）"
    table, meta = LS.load_table(str(init_path))
    assert meta.get("kind") == "relative_world_init_table"
    lib, _ = write_library(tmp_path)
    res = run_collect(lib, games=8, strength_table=table, mults=MULTS)
    shim = res["shim"]
    ok, rejected, floored = _check_hits(res, table, MULTS)
    assert ok > 0
    _assert_meta_counts(res, ok, rejected, floored)
    # (1) 解码口径：features 解出的强度 == 该决策时刻 player_json 里的 Σ(atk+hp)（逐个决策相等）
    records = res["records"]
    batch = build_batch_from_records(records, gamma=1.0, lam=0.995)
    eot = LS.eot_strength_by_game(batch)
    by_game: Dict[int, List[Dict[str, Any]]] = {}
    for r in records:
        by_game.setdefault(int(r["game_id"]), []).append(r)
    compared = within = 0
    for gid, recs in sorted(by_game.items()):
        if gid not in eot:                       # 截断局（rank=0）在建批时被丢，不在 batch 里
            continue
        # states 按 gi 升序建局（gid = game_id_offset + gi = gi）；learner 每个决策前 observe 一次
        obs = shim.games[gid].obs
        assert [t for t, _s in obs] == [int(r["turn"]) for r in recs]
        decoded = [float(LS.board_strength_from_features(r["features"])[0]) for r in recs]
        assert [s for _t, s in obs] == decoded
        starts: Dict[int, int] = {}              # 回合起点 = 该回合第一次决策前的强度
        last: Dict[int, int] = {}                # 回合末 = 该回合最后一次决策前的强度
        for (turn, strength), value in zip(obs, decoded):
            starts.setdefault(turn, strength)
            last[turn] = value
        assert eot[gid] == {t: float(v) for t, v in last.items()}
        # (2) 回合末 ≈ 下一回合起点：新回合开始时是同一副战团（引擎把它恢复到战斗前），只差回合结束 /
        #     开始时触发的成长效果——绝大多数相差不超过 1 点或 2%，其余是成长效果明显的回合
        for turn, value in last.items():
            if (turn + 1) in starts:
                compared += 1
                within += int(abs(starts[turn + 1] - value) <= max(1.0, 0.02 * value))
    assert compared >= 20 and within >= 0.8 * compared, (compared, within)
    new, info = LS.update_table(table, batch, min_games=1)
    assert info["games"] == len(eot) and info["pool_iters"] == 1
    assert set(new) >= set(table)                # 表里的回合全部沿用 / 更新；batch 里的新回合按中位数进表
    assert all(np.isfinite(v) and v >= 0 for v in new.values())
    assert all(r["status"] in ("updated", "no_data", "cold_start") for r in info["turns"].values())
    json.dumps(info)


def test_scale_stats_reach_history_through_runlog(tmp_path):
    """缩放统计与模式参数：worker meta → aggregate_injection → slim_collect 后仍在 collect 段顶层。"""
    lib, _ = write_library(tmp_path)
    res = run_collect(lib, games=4, strength_table=_table(), mults=MULTS)
    m = res["meta"]
    for k in SCALE_KEYS + MODE_KEYS:
        assert k in m, k
    workers = [dict(m), dict(m), dict(m)]
    collect_meta = {"mode": "process_pool", "decisions": 3 * m["decisions"], "worker_meta": workers}
    collect_meta.update(aggregate_injection(workers))            # ProcessActorPool.collect 的做法
    slim = slim_collect({"iter": 0, "collect": collect_meta})
    assert "worker_meta" not in slim
    for k in SCALE_KEYS[1:]:
        assert slim[k] == 3 * m[k], k                            # 计数：跨 worker 求和
    assert slim["human_scale_mode"] == "strength"
    assert slim["human_board_strength_mode"] == "strength"
    assert slim["human_board_strength_factor"] == 1.0
    assert slim["human_board_seat_multipliers"] == list(MULTS)
    assert slim["human_board_strength_table_sha"] == m["human_board_strength_table_sha"]
    # 只在 worker_meta 里（父进程没先聚合）时 slim_collect 也会补上
    lifted = slim_collect({"collect": {"worker_meta": workers}})
    assert lifted["human_scale_count"] == 3 * m["human_scale_count"]
    # legacy 路径的 worker meta 同样把封顶诊断带上来（mode=cap），没有模式参数键
    leg = run_collect(lib, games=2, cap_path=write_cap_table(tmp_path))
    assert leg["meta"]["human_scale_mode"] == "cap" and leg["meta"]["human_scale_count"] > 0
    lslim = slim_collect({"collect": {"worker_meta": [leg["meta"]]}})
    assert lslim["human_scale_mode"] == "cap"
    assert lslim["human_cap_evaluated"] == leg["meta"]["human_cap_evaluated"]
    assert not (set(MODE_KEYS) & set(lslim))


# ════════════════════════════ (b2) 每局置换一次乘数的顺序 ══════════════════════════════


def _mults_by_game(res: Dict[str, Any]) -> Dict[int, List[float]]:
    """``{局号: 该局传给 inject_turn 的乘数顺序}``；断言整局保持同一个顺序。"""
    assert len(res["calls"]) == len(res["seat_lists"])
    out: Dict[int, List[float]] = {}
    for (gi, _turn, _seats), kw in zip(res["seat_lists"], res["calls"]):
        m = [float(x) for x in (kw.get("seat_multipliers") or ())]
        if gi in out:
            assert out[gi] == m, "同一局里乘数的顺序变了"
        out[gi] = m
    return out


def test_seat_multiplier_shuffle_permutes_once_per_game(tmp_path):
    """开了置换：每局一个随机顺序、整局不变；注入后强度 = 表值 × 该局顺序里对应座位的乘数。"""
    lib, _ = write_library(tmp_path)
    table = _table()
    res = run_collect(lib, games=8, p=1.0, strength_table=table, mults=MULTS, shuffle=1)
    assert res["meta"]["human_board_seat_multipliers_shuffled"] is True
    assert res["meta"]["human_board_seat_multipliers"] == list(MULTS)      # 配置的顺序不变
    per_game = _mults_by_game(res)
    assert len(per_game) == 8
    for gi, m in per_game.items():
        assert sorted(m) == sorted(MULTS), (gi, m)
    assert len({tuple(m) for m in per_game.values()}) > 1                  # 8 局里顺序不全相同
    # 没有「座位 3 永远拿最小乘数」：每个乘数都出现在不同的位置上
    first = [m.index(min(MULTS)) for m in per_game.values()]
    assert len(set(first)) >= 2, first
    lists, inj = _name_lists(res), _injections(res)
    ok = 0
    for key, calls in inj.items():
        turn, name_list, m = key[1], lists[key], per_game[key[0]]
        for seat, applied, strength in calls:
            if not applied:
                continue
            want = _effective(table, turn) * m[name_list.index(seat) % len(m)]
            assert abs(strength - want) <= max(0.5, 0.02 * want), (key, seat, strength, want)
            ok += 1
    assert ok >= 100


def test_seat_multiplier_shuffle_is_deterministic_and_off_by_default(tmp_path):
    """同 seed 两遍顺序相同；不开置换时传下去的就是配置的顺序。"""
    lib, _ = write_library(tmp_path)
    table = _table()
    a = run_collect(lib, games=4, strength_table=table, mults=MULTS, shuffle=1)
    b = run_collect(lib, games=4, strength_table=table, mults=MULTS, shuffle=1)
    assert a["digest"] == b["digest"] and a["states"] == b["states"]
    assert _mults_by_game(a) == _mults_by_game(b)
    off = run_collect(lib, games=4, strength_table=table, mults=MULTS)
    assert "human_board_seat_multipliers_shuffled" not in off["meta"]
    assert all(m == list(MULTS) for m in _mults_by_game(off).values())


def test_seat_multiplier_shuffle_fails_closed(tmp_path):
    """开了置换却没有目标强度表 / 不足两个乘数：采集与 worker 守卫都报错，不静默忽略。"""
    lib, _ = write_library(tmp_path)
    with pytest.raises(RuntimeError, match="human_board_seat_mult_shuffle"):
        run_collect(lib, games=2, mults=MULTS, shuffle=1)                       # 没给表
    with pytest.raises(RuntimeError, match="至少两个"):
        run_collect(lib, games=2, strength_table=_table(), mults=(1.0,), shuffle=1)
    from hsbg.az.train.process_pool import _human_board_mode_error
    cfg = CollectConfig(games=2, human_board_seat_mult_shuffle=1,
                        human_board_seat_multipliers=MULTS)
    assert "human_board_strength_table" in _human_board_mode_error(cfg)
    cfg = CollectConfig(games=2, human_board_strength_table={4: 50.0},
                        human_board_seat_mult_shuffle=1, human_board_seat_multipliers=(1.0,))
    assert "不足两个" in _human_board_mode_error(cfg)
    cfg = CollectConfig(games=2, human_boards="x.jsonl", human_board_p=0.9,
                        human_board_strength_table={4: 50.0},
                        human_board_seat_mult_shuffle=1, human_board_seat_multipliers=MULTS)
    assert _human_board_mode_error(cfg) is None


def test_resolve_pending_is_off_by_default_and_reaches_the_inject_call(tmp_path):
    """注入前清待定选择（D-20261124-13）：默认关——meta 不新增键、传到 inject_turn 的是 0；
    开了之后参数传到 inject_turn、meta 记下上限；worker 侧从 CollectConfig 透传。"""
    lib, _ = write_library(tmp_path)
    off = run_collect(lib, games=3, p=1.0)
    assert "human_board_resolve_pending" not in off["meta"]
    assert all(kw.get("resolve_pending", 0) == 0 for kw in off["calls"])
    on = run_collect(lib, games=3, p=1.0, resolve_pending=3)
    assert on["meta"]["human_board_resolve_pending"] == 3
    assert on["calls"] and all(kw.get("resolve_pending") == 3 for kw in on["calls"])
    # 清掉的动作数（> 0 时才出现在 meta 里）不超过「尝试的座位数 × 上限」
    resolved = int(on["meta"].get("human_board_pending_resolved", 0) or 0)
    assert 0 <= resolved <= 3 * int(on["meta"].get("human_board_attempt", 0) or 0)
    # worker 侧：CollectConfig 的值经 process_pool 传到采集函数（默认 0）
    import inspect
    from hsbg.az.train import process_pool as PP
    from hsbg.az.train.ppo import CollectConfig
    assert CollectConfig().human_board_resolve_pending == 0
    assert CollectConfig(human_board_resolve_pending=3).human_board_resolve_pending == 3
    src = inspect.getsource(PP)
    assert 'getattr(cfg, "human_board_resolve_pending", 0)' in src
    sig = inspect.signature(PC.collect_ppo_lockstep)
    assert sig.parameters["human_board_resolve_pending"].default == 0


# ══════════════════════════════ (c) split ══════════════════════════════


def test_pool_split_filter_loads_only_requested_rows(tmp_path):
    lib, counts = write_library(tmp_path)
    pool = HB.load_pool(lib, sample="p75", splits="train,calibration")
    assert {hb.split for boards in pool.index.values() for hb in boards} == {"train", "calibration"}
    assert pool.kept == counts["train"] + counts["calibration"]
    assert pool.filtered.get("split_filtered") == counts["evaluation"]
    assert pool.stats()["splits"] == ["calibration", "train"]
    assert HB.load_pool(lib, sample="p75").kept == sum(counts.values())   # 不筛选 = 全量（旧行为）


def _pool_cfg(lib: str, **kw) -> Dict[str, Any]:
    """经 ProcessActorPool 采集用的 CollectConfig 关键字（lockstep + 人类盘面 board 档）。"""
    base = dict(games=2, seed=3, opponent="bot", behavior="net", max_steps=4000, fast_act=True,
                lockstep=True, human_boards=lib, human_board_p=0.9, human_board_seats=5,
                human_board_sample="p75", human_board_fidelity="board")
    base.update(kw)
    return base


def _tiny_ckpt(tmp_path: Path) -> str:
    torch.manual_seed(4321)
    model = build_net(arch="tiny")
    path = str(tmp_path / "tiny.pt")
    save_checkpoint(model, path, meta={"arch": "tiny"})
    return path


def test_worker_loads_pool_with_split_and_cache_key_has_split(tmp_path, monkeypatch):
    """经真实的 ProcessActorPool：human_board_split 生效（载入行数不含 evaluation），缓存键带 split。"""
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "")             # 强制 CPU
    set_cap_env(monkeypatch, None)
    lib, counts = write_library(tmp_path)
    pool = PP.ProcessActorPool(1, [0], _tiny_ckpt(tmp_path), arch="tiny", sims=0, determinizations=1,
                               seed=3, threads=1, batch_size=16, tmpdir=str(tmp_path / "proc"))
    try:
        kw = dict(gamma=1.0, lam=0.995, weights_version=0)
        batch, meta = pool.collect(CollectConfig(**_pool_cfg(lib, human_board_split="train,calibration",
                                                              seed=11)), 2, **kw, seed=11)
        assert len(batch.actions) > 0 and meta["human_board_on"] and meta["human_board_applied"] > 0
        assert meta["human_board_split"] == ["calibration", "train"]
        # 父进程 meta 只带白名单里的注入键：载入的行数看 human_board_payload_rows（合成库每行都带 payload）
        assert meta["human_board_payload_rows"] == counts["train"] + counts["calibration"]
        assert "human_board_strength_mode" not in meta and meta["human_scale_mode"] == ""
        # 同一个常驻 worker 换 split：不会沿用上一轮缓存的池
        _, meta2 = pool.collect(CollectConfig(**_pool_cfg(lib, human_board_split="train", seed=12)), 2,
                                **kw, seed=12)
        assert meta2["human_board_split"] == ["train"]
        assert meta2["human_board_payload_rows"] == counts["train"]
        assert meta2["human_board_applied"] > 0
        # 不给 split = 旧行为：全量载入，meta 里不出现新键
        _, meta3 = pool.collect(CollectConfig(**_pool_cfg(lib, seed=13)), 2, **kw, seed=13)
        assert meta3["human_board_payload_rows"] == sum(counts.values())
        assert "human_board_split" not in meta3
    finally:
        pool.close()


def test_worker_fails_closed_when_split_matches_no_rows(tmp_path, monkeypatch):
    """split 名字写错（行全被筛掉）：报错，而不是静默退回纯 bot；不给表 / split 时保持旧行为（只警告）。"""
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "")
    set_cap_env(monkeypatch, None)
    lib, _ = write_library(tmp_path)
    pool = PP.ProcessActorPool(1, [0], _tiny_ckpt(tmp_path), arch="tiny", sims=0, determinizations=1,
                               seed=3, threads=1, batch_size=16, tmpdir=str(tmp_path / "proc3"))
    try:
        with pytest.raises(RuntimeError, match="人类战团库不可用"):
            pool.collect(CollectConfig(**_pool_cfg(lib, human_board_split="no_such_split")), 2,
                         weights_version=0)
        # 旧路径：库路径不存在只警告，照常采集（纯 bot 对手）
        _, meta = pool.collect(
            CollectConfig(**_pool_cfg(str(tmp_path / "missing.jsonl"), seed=14)), 2,
            weights_version=0, seed=14)
        assert meta["human_board_on"] is False
    finally:
        pool.close()


# ══════════════════════════════ (d) 互斥守卫 ══════════════════════════════


def test_mode_guard_pure_function(tmp_path, monkeypatch):
    assert PP._human_board_mode_error(CollectConfig()) is None
    set_cap_env(monkeypatch, None)
    on = dict(human_boards="x.jsonl", human_board_p=0.9)
    assert PP._human_board_mode_error(CollectConfig(human_board_strength_table={"4": 40.0}, **on)) is None
    assert PP._human_board_mode_error(CollectConfig(human_board_split="train", **on)) is None
    set_cap_env(monkeypatch, write_cap_table(tmp_path))
    assert PP._human_board_mode_error(CollectConfig(**on)) is None       # 只有封顶（旧基线）：合法
    msg = PP._human_board_mode_error(CollectConfig(human_board_strength_table={"4": 40.0}, **on))
    assert msg and "互斥" in msg and CAP_ENV in msg
    monkeypatch.delenv(CAP_ENV)
    # 给了表 / split 却没开人类盘面注入
    assert "没有开启" in PP._human_board_mode_error(CollectConfig(human_board_strength_table={"4": 40.0}))
    assert "没有开启" in PP._human_board_mode_error(CollectConfig(human_board_split="train"))


def test_strength_table_with_cap_env_raises_in_lockstep(tmp_path, monkeypatch):
    lib, _ = write_library(tmp_path)
    set_cap_env(monkeypatch, write_cap_table(tmp_path))
    pool = HB.load_pool(lib, sample="p75")
    with tiny_eval() as (model, ev):
        cfg = CollectConfig(games=2, seed=5, opponent="bot", behavior="net", max_steps=4000,
                            lockstep=True, fast_act=True)
        common = dict(eval_fn=ev, device="cpu", seed=5, games=2, human_board_pool=pool,
                      human_board_p=0.9, human_board_seats=5, human_board_fidelity="board")
        with pytest.raises(RuntimeError, match="互斥"):
            PC.collect_ppo_lockstep(
                model, cfg, human_board_strength_table={"4": 40.0},
                human_board_seat_multipliers=MULTS, **common)
        set_cap_env(monkeypatch, None)
        with pytest.raises(RuntimeError, match="没有开启"):
            PC.collect_ppo_lockstep(model, cfg, eval_fn=ev, human_board_strength_table={"4": 40.0})
        for bad in ({}, {"4": -1.0}, {"x": 1.0}):
            with pytest.raises(ValueError):                    # 非法的表：跑任何对局之前就报错
                PC.collect_ppo_lockstep(model, cfg, human_board_strength_table=bad, **common)


def test_worker_rejects_table_with_cap_env(tmp_path, monkeypatch):
    """经真实 worker：环境变量在子进程里同样生效 → collect 报「互斥」并被父进程抛出。"""
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "")
    monkeypatch.setenv(CAP_ENV, write_cap_table(tmp_path))       # 先设环境变量，再起 worker
    monkeypatch.setenv("HSBRSIM_HUMAN_BOARD_CAP_FACTOR", "1.15")
    lib, _ = write_library(tmp_path)
    pool = PP.ProcessActorPool(1, [0], _tiny_ckpt(tmp_path), arch="tiny", sims=0, determinizations=1,
                               seed=3, threads=1, batch_size=16, tmpdir=str(tmp_path / "proc2"))
    try:
        with pytest.raises(RuntimeError, match="互斥"):
            pool.collect(CollectConfig(**_pool_cfg(lib, human_board_strength_table={"4": 40.0})), 2,
                         weights_version=0)
    finally:
        pool.close()
