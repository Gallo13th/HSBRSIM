"""``scripts/quality_monitor.py`` 的聚合纯函数 ``aggregate(rows, ctx)`` 与逐局行落盘的回归测试
（评测底座 S0，``docs/RL_FORMALIZATION.md`` §17）。

契约：

- ``aggregate`` 只读 ``rows``（逐局原始行）与 ``ctx``（聚合所需的标量：阈值、校准表、载体清单、
  环境变量派生的开关、策略级统计……），不碰环境变量、不碰策略对象；
- 同一批行 + 同一份 ctx ⇒ 输出逐键相同；行经 JSON Lines 落盘再读回也不变；
- 注入计数逐行携带、在这里求和；旧键（改动前的 91 个）不变，新键追加在末尾。

两类用例：(1) **合成行**——不依赖模型与引擎，手算期望值；(2) 真跑 6 局——子进程跑
``quality_monitor.py --save-rows``，再从行文件重新聚合，必须与那次运行的 ``out`` 逐键相等
（有 CUDA 就跑；没有 CUDA 时设 ``AZ_EVAL=1`` 才用 CPU 跑）。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

Q = pytest.importorskip("scripts.quality_monitor",
                        reason="scripts.quality_monitor 不可用（需要 torch 等训练侧依赖）")

CKPT = ROOT / "runs" / "b15_16m_dynamic_frozen_block2" / "model.pt"
LIB = ROOT / "data" / "real_library" / "library_real_quasi_full.jsonl"

#: 改动前面板输出的 91 个键（顺序也一致）；新键只能追加在后面
OLD_KEYS = [
    "checkpoint", "games", "policy",
    "panel_free", "bot_only", "clean",
    "ban_ids", "ban_hits", "free_config",
    "seed_base", "weighted", "longstrong",
    "placements", "mean_rank", "top4",
    "win", "upgrades_total", "upgrades_per_game_mean",
    "games_zero_upgrade_ratio", "tier_ge3_t12_ratio", "tier_ge3_t15_ratio",
    "tier_ge4_t15_ratio", "health_p50_t8", "health_p50_t12",
    "death_turn_hist", "death_strength_p50", "death_strength_mean",
    "by_turn", "death_turn_p50", "move_guard",
    "move_cap", "move_repeat_limit", "turns_total",
    "move_actions_total", "moves_per_turn_mean", "moves_per_turn_p50",
    "moves_per_turn_p90", "moves_per_turn_max", "turns_with_move",
    "turns_with_move_ratio", "move_legal_turns", "moves_per_move_legal_turn_mean",
    "move_turns", "moves_per_move_turn_mean", "net_board_unchanged_turns",
    "net_board_unchanged_measured", "net_board_unchanged_ratio", "net_board_unchanged_move_turns",
    "net_board_unchanged_move_ratio", "tier_p50_t9", "tier_p50_t12",
    "tier_p50_t15", "tier_ge5_t9", "tier_ge5_t12",
    "tier_ge5_t15", "strength_ratio_t9", "strength_ratio_t12",
    "strength_ratio_t15", "move_guard_meta", "infer_search",
    "survive_t12_ratio", "survive_t15_ratio", "upgrades_per_game",
    "alive_turns", "tier_ge4_ratio", "tier_ge4_turn_ratio",
    "tier_turn_hist", "max_tier_p50", "learner_turn_p50",
    "game_turn_p50", "turns_alive_total", "human_board",
    "carrier_buff_share_mean", "carrier_buff_share_p50", "carrier_buff_p50",
    "buy_core_bias", "carrier_target_bias", "carrier_audit",
    "carrier_ids", "carrier_encounter_rate", "carrier_t9_rate",
    "carrier_t12_rate", "carrier_shop_offer_rate", "carrier_turns_mean",
    "casts_on_carrier_mean", "casts_on_carrier_mean_given_carrier", "r_carrier_turns_str12",
    "r_carrier_turns_str12_ci95", "r_carrier_turns_str12_spearman", "n_t12",
    "str12_p50",
]
#: aggregate 追加的新键（main 另外在最外层再写一个 aggregate_context）
NEW_KEYS = ["seeds", "policy_rng", "human_board_split", "human_board_fast_inject", "strength",
            "cap", "human_board_rng", "human_board_pool", "human_board_scaling",
            "human_board_rejects", "engine", "argv", "python", "human_board_resolve_pending"]
assert len(OLD_KEYS) == 91


# ────────────────────────── 合成行 ──────────────────────────


def turn_row(t: int, *, strength: int, tier: int, gold: int = 3, health: int = 30,
             alive: bool = True, moves: int = 0, move_legal: bool = False,
             board=("100", "101"), end_board=None, trinkets=()) -> dict:
    be = list(board if end_board is None else end_board)
    return {"turn": t, "strength": strength, "count": len(board), "tier": tier, "gold": gold,
            "health": health, "alive": alive, "moves": moves, "move_legal": move_legal,
            "board_carriers": [], "shop_carrier_ids": [], "casts_on_carrier_turn": 0,
            "board_start": list(board), "board_detail": [], "trinkets": list(trinkets),
            "board_end": be}


def make_row(seed: int, placement: int, last_turn: int, *, upgrades: int = 0,
             hb: dict | None = None, scale: dict | None = None, trinkets=(),
             move_turn: int | None = None) -> dict:
    """一条与 ``_play`` 同构的逐局行：learner 活到 ``last_turn``，强度 = 10 × turn。"""
    turns = [turn_row(t, strength=10 * t, tier=min(6, 1 + t // 4), health=max(1, 30 - 2 * t),
                      moves=(2 if t == move_turn else 0), move_legal=(t == move_turn),
                      end_board=(list(("100", "101")) if t != move_turn else ["101", "100"]),
                      trinkets=(trinkets if t == 2 else ()))
             for t in range(1, last_turn + 1)]
    dt = last_turn if placement > 1 else None
    return {"seed": seed, "placement": placement, "death_turn": dt,
            "death_strength": (10 * last_turn if placement > 1 else None), "turns": turns,
            "upgrades": upgrades, "game_turns": last_turn + 2,
            "final_max_strength": 500.0, "final_max_bot_strength": 400.0,
            "carrier_buff": 0.0, "total_buff": 0.0, "carrier_buff_share": None,
            "carrier_turns": 0, "carrier_ever_on_board": False, "carrier_shop_seen": False,
            "casts_on_carrier": 0,
            "human_board": dict(hb or {}), "human_scale": dict(scale or {})}


def hb(attempt: int, applied: int, rejected: dict, last=(("pending_choice(1)",),)) -> dict:
    """HumanBoardStats.to_meta() 的样子（只填这里会用到的键）。"""
    out = {"human_board_source": "human_board_approx",
           "human_board_attempt": attempt, "human_board_applied": applied,
           "human_board_rejected": sum(rejected.values()), "human_board_missing": 0,
           "human_board_errors": 0, "human_board_tier_set": applied,
           "human_board_fidelity": "full", "human_board_full_applied": applied,
           "human_board_rejected_by_reason": dict(rejected),
           "human_board_last_rejected": [list(x) for x in last]}
    assert attempt == applied + out["human_board_rejected"]
    return out


def scale(mode: str, events: dict, *, floored: int = 0, cap_evaluated: int = 0) -> dict:
    """HumanBoardStats.to_scale_meta() 的样子；``events``: turn -> [[before, target, after, ...]]。"""
    n = sum(len(v) for v in events.values())
    return {"human_scale_mode": mode, "human_scale_count": n,
            "human_scale_changed": sum(1 for v in events.values() for e in v if e[0] != e[2]),
            "human_scale_floored": floored, "human_scale_nearest_table": 0,
            "human_cap_evaluated": cap_evaluated,
            "human_scale_by_turn": {str(t): [list(e) for e in v] for t, v in events.items()}}


def make_ctx(**over) -> dict:
    """聚合所需的全部标量（build_context 的形态；这里手填，不依赖策略与环境）。"""
    ctx = {
        "checkpoint": "runs/x/model.pt", "policy": "selfplay", "seed_base": 1000,
        "policy_rng": "per_game", "move_guard": False, "move_cap": 3, "move_repeat_limit": 2,
        "upgrade_bias_w": None, "weight_alpha": 0.5, "weight_beta": 0.5,
        "longstrong_quantile": 0.75, "dump_boards": False, "buy_core_bias": 0.0,
        "carrier_target_bias": 0.0, "human_board_on": True, "human_board_seats": 5,
        "human_board_p": 0.9, "human_board_sample": "p75", "human_board_fidelity": "full",
        "human_board_split": ["evaluation"], "human_board_fast_inject": False,
        "carrier_ids": [], "calibration": {"1": {"real": {"p50": 5.0, "p75": 6.0, "p90": 7.0}},
                                           "10": {"real": {"p50": 5.0, "p75": 60.0, "p90": 70.0}}},
        "panel_free": True, "ban_ids": ["BG36_MagicItem_414"],
        "free_config": {"upgrade_bias_w": None, "comp_plan_w": "0", "comp_plan_keep_w": "",
                        "force_upgrade": "0", "force_upgrade_curve": ""},
        "cap": {"on": True, "json": "cap.json", "factor": 1.15, "floor": 5.0},
        "move_guard_meta": {},
        "infer_search_stats": {"search_enabled": 0, "search_calls": 0,
                               "mean_ms_per_call": None},
        "human_board_pool": {"rows": 1961, "kept": 316, "splits": ["evaluation"]},
        "strength": {"mode": "none", "targets": None},
        "engine": {"core_sha256": "abc"}, "argv": ["--games", "4"], "python": "python3",
    }
    ctx.update(over)
    return ctx


ROWS4 = [
    make_row(1000, 1, 19, upgrades=3, hb=hb(70, 50, {"not_alive": 15, "pending_choice": 5}),
             scale=scale("cap", {10: [[800, 493.7, 492], [900, 493.7, 494]]}, cap_evaluated=70)),
    make_row(1001, 3, 12, upgrades=2, move_turn=5,
             hb=hb(40, 30, {"not_alive": 8, "pending_choice": 2}),
             scale=scale("cap", {10: [[1775, 850.4, 850]]}, cap_evaluated=40)),
    make_row(1002, 5, 9, upgrades=2, trinkets=("BG36_MagicItem_414",),
             hb=hb(30, 20, {"not_alive": 10}), scale=scale("cap", {})),
    make_row(1003, 8, 13, upgrades=4, hb=hb(45, 35, {"pending_choice": 10})),
]


def test_synthetic_core_metrics_match_hand_computation():
    out = Q.aggregate([json.loads(json.dumps(r)) for r in ROWS4], make_ctx())
    assert out["games"] == 4 and out["seeds"] == [1000, 1001, 1002, 1003]
    assert out["placements"] == [1, 3, 5, 8]
    assert out["mean_rank"] == pytest.approx(4.25) and out["top4"] == 0.5 and out["win"] == 0.25
    # 存活到 t12：alive_turns = [19, 12, 9, 13]
    assert out["alive_turns"] == [19, 12, 9, 13]
    assert out["survive_t12_ratio"] == 0.75 and out["survive_t15_ratio"] == 0.25
    assert out["upgrades_total"] == 11 and out["upgrades_per_game"] == [3, 2, 2, 4]
    assert out["upgrades_per_game_mean"] == pytest.approx(2.75)
    assert out["games_zero_upgrade_ratio"] == 0.0
    # tier = min(6, 1 + turn // 4)：t9 -> 3，t12/t13 -> 4
    assert out["tier_ge3_t12_ratio"] == 0.75            # 3 局活到 t12，tier 都是 4
    assert out["tier_ge4_t15_ratio"] == 0.25            # 只有第 1 局活到 t15（tier 4）
    assert out["tier_ge4_ratio"] == 0.75 and out["tier_p50_t12"] == 4.0
    assert out["tier_p50_t9"] == 3.0 and out["tier_p50_t15"] == 4.0
    # game_turns 取逐局行里 learner 走到的最大回合（不是行上的 game_turns 字段），这里与 alive_turns 相同
    assert out["learner_turn_p50"] == 12.5 and out["game_turn_p50"] == 12.5
    # 死亡：3 局（名次 > 1），death_turn_hist = {9: 1, 12: 1, 13: 1}，death_strength p50 = 120
    assert out["death_turn_hist"] == {"9": 1, "12": 1, "13": 1}
    assert out["death_strength_p50"] == 120.0 and out["death_turn_p50"] == 12.0
    # by_turn：t10 有 3 局走到（第 3 局 t9 就死了），强度都是 100，ratio_p50 = 100 / 5.0
    t10 = next(x for x in out["by_turn"] if x["turn"] == 10)
    assert t10["n"] == 3 and t10["ours_p50"] == 100.0 and t10["ratio_p50"] == 20.0
    assert next(x for x in out["by_turn"] if x["turn"] == 9)["n"] == 4
    assert next(x for x in out["by_turn"] if x["turn"] == 19)["n"] == 1
    # 换位：第 2 局 t5 换了 2 次、盘面顺序变了 -> 不算「净盘面不变」
    assert out["move_actions_total"] == 2 and out["move_turns"] == 1
    assert out["turns_total"] == 53 == out["net_board_unchanged_measured"]
    assert out["net_board_unchanged_turns"] == 52            # 53 个回合里只有那 1 个换位回合变了
    assert out["net_board_unchanged_move_turns"] == 0
    assert out["clean"] is False and out["ban_hits"] == 1     # 第 3 局 t2 带着被 ban 的饰品
    assert out["panel_free"] is True and out["bot_only"] is False
    assert out["policy"] == "selfplay" and out["checkpoint"] == "runs/x/model.pt"


def test_human_board_counts_are_summed_from_rows():
    out = Q.aggregate([json.loads(json.dumps(r)) for r in ROWS4], make_ctx())
    hb_out = out["human_board"]
    assert hb_out["human_board_attempt"] == 185 and hb_out["human_board_applied"] == 135
    assert hb_out["human_board_rejected"] == 50 and hb_out["human_board_errors"] == 0
    assert hb_out["human_board_full_applied"] == 135
    assert hb_out["seats"] == 5 and hb_out["p"] == 0.9 and hb_out["on"] is True
    assert hb_out["sample"] == "p75" and hb_out["fidelity"] == "full"
    # 改动前 human_board 段 = human_board_ 前缀的 int 键求和 + 4 个口径键（字符串 / dict / list
    # 的键——source、rejected_by_reason、last_rejected——历来不进这一段），新诊断放在别的键下
    assert set(hb_out) == {
        "human_board_attempt", "human_board_applied", "human_board_rejected",
        "human_board_missing", "human_board_errors", "human_board_tier_set",
        "human_board_full_applied", "seats", "p", "sample", "fidelity", "on"}
    # 拒绝原因的计数（以前聚合时被丢弃）
    rj = out["human_board_rejects"]
    assert rj["by_reason"] == {"not_alive": 33, "pending_choice": 17}
    assert rj["attempt"] == 185 and rj["rejected"] == 50
    assert rj["rejected_share"] == pytest.approx(50 / 185)
    assert rj["last_rejected"][:1] == [["pending_choice(1)"]]
    # 缩放诊断：计数求和、逐回合中位数
    sc = out["human_board_scaling"]
    assert sc["mode"] == "cap" and sc["human_scale_count"] == 3 and sc["human_cap_evaluated"] == 110
    t10 = sc["by_turn"][0]
    assert t10["turn"] == 10 and t10["n"] == 3 and t10["changed"] == 3
    assert t10["before_p50"] == 900.0 and t10["target_p50"] == pytest.approx(493.7)
    assert t10["after_p50"] == 494.0 and t10["floored"] == 0
    assert t10["changed"] == 3 and t10["ratio_p50"] == pytest.approx(494.0 / 900.0)


def test_aggregate_is_pure_deterministic_and_json_round_trips():
    rows = [json.loads(json.dumps(r)) for r in ROWS4]
    ctx = json.loads(json.dumps(make_ctx()))
    a = Q.aggregate(rows, ctx)
    b = Q.aggregate(json.loads(json.dumps(rows)), json.loads(json.dumps(ctx)))
    assert json.dumps(a, ensure_ascii=False) == json.dumps(b, ensure_ascii=False)
    # 旧键在前、顺序不变；新键追加在后。载体清单为空时 _carrier_panel 只给 carrier_audit 一个键，
    # 所以这里是「77 个旧键 + carrier_audit + 14 个新键」
    keys = list(a)
    assert len(OLD_KEYS) == 91 and OLD_KEYS[77] == "carrier_audit"
    assert keys[:77] == OLD_KEYS[:77]
    assert keys[77:] == ["carrier_audit"] + NEW_KEYS
    assert json.loads(json.dumps(a, ensure_ascii=False)) == a     # 可 JSON 序列化且无损
    # 行顺序只影响逐局数组的顺序；按 seed 排序后输出相同
    import random
    shuf = list(rows)
    random.Random(3).shuffle(shuf)
    c = Q.aggregate(shuf, ctx)
    assert sorted(c["placements"]) == sorted(a["placements"]) and c["mean_rank"] == a["mean_rank"]
    shuf.sort(key=lambda r: r["seed"])
    assert Q.aggregate(shuf, ctx) == a


def test_aggregate_empty_rows_and_bot_only():
    out = Q.aggregate([], make_ctx(human_board_on=False, human_board_p=0.0,
                                   strength={"mode": "level", "targets": {"4": 70.7}}))
    assert out["games"] == 0 and out["placements"] == [] and out["seeds"] is None
    assert out["mean_rank"] is None and out["top4"] is None and out["win"] is None
    assert out["bot_only"] is True
    assert out["human_board"] == {"seats": 5, "p": 0.0, "sample": "p75", "fidelity": "full",
                                  "on": False}
    assert out["human_board_scaling"]["by_turn"] == [] and out["human_board_rejects"]["attempt"] == 0
    assert out["weighted"] is None and out["longstrong"] is None
    # 不带 human_scale 的旧行：缩放计数为 0，不报错
    old = json.loads(json.dumps(ROWS4[1]))
    old.pop("human_scale")
    o2 = Q.aggregate([old], make_ctx())
    assert o2["human_board_scaling"]["human_scale_count"] == 0


def test_panel_free_and_dump_boards_flags():
    rows = [json.loads(json.dumps(r)) for r in ROWS4]
    assert Q.aggregate(rows, make_ctx(panel_free=False))["panel_free"] is False
    assert Q.aggregate(rows, make_ctx(move_guard=True, panel_free=False))["move_guard"] is True
    out = Q.aggregate(rows, make_ctx(dump_boards=True))
    assert len(out["boards"]) == 4 and out["boards"][0]["placement"] == 1
    assert "boards" not in Q.aggregate(rows, make_ctx())


def test_save_rows_and_load_rows_round_trip(tmp_path: Path):
    rows = [json.loads(json.dumps(r)) for r in ROWS4]
    p = tmp_path / "rows.jsonl"
    assert Q.save_rows(str(p), rows) == 4
    assert Q.load_rows(str(p)) == rows
    assert not p.with_suffix(".jsonl.tmp").exists()
    assert Q.load_rows(str(p))[0]["seed"] == 1000
    (tmp_path / "empty.jsonl").write_text("\n\n", encoding="utf-8")
    assert Q.load_rows(str(tmp_path / "empty.jsonl")) == []


# ────────────────────────── 参数解析（纯函数） ──────────────────────────


def _args(**kw) -> SimpleNamespace:
    base = dict(human_board_strength_table="", human_board_strength_factor=1.0,
                human_board_level=None, human_board_reference_table=str(ROOT / "data" / "b13_model_p90.json"),
                human_board_strength_multipliers="1.0", human_boards="lib.jsonl", human_board_p=0.9)
    base.update(kw)
    return SimpleNamespace(**base)


def test_resolve_strength_mode_none_table_and_level(monkeypatch, tmp_path: Path):
    for k in ("HSBRSIM_HUMAN_BOARD_CAP_JSON", "HSBRSIM_HUMAN_BOARD_CAP_FACTOR",
              "HSBRSIM_HUMAN_BOARD_CAP_FLOOR"):
        monkeypatch.delenv(k, raising=False)
    none = Q.resolve_strength_mode(_args())
    assert none["mode"] == "none" and none["targets"] is None and none["seat_multipliers"] == [1.0]
    tbl = tmp_path / "strength.json"
    tbl.write_text(json.dumps({"1": 10, "4": 40.5, "12": 1200}), encoding="utf-8")
    a = Q.resolve_strength_mode(_args(human_board_strength_table=str(tbl),
                                      human_board_strength_factor=0.5,
                                      human_board_strength_multipliers="1, 2,0.5"))
    assert a["mode"] == "table" and a["targets"] == {1: 5.0, 4: 20.25, 12: 600.0}
    assert a["factor"] == 0.5 and a["seat_multipliers"] == [1.0, 2.0, 0.5]
    ref = ROOT / "data" / "b13_model_p90.json"
    if ref.is_file():
        lv = Q.resolve_strength_mode(_args(human_board_level=2.0))
        p90 = json.loads(ref.read_text(encoding="utf-8"))["p90"]
        assert lv["mode"] == "level" and lv["level"] == 2.0
        assert lv["targets"][12] == pytest.approx(2 * max(5.0, 1.15 * p90["12"]))
        assert lv["targets"][1] == pytest.approx(2 * 5.0)         # p90 为 0 时取下限
        # 现行封顶的数值：level 1 的目标 == legacy 的 cap = max(5, 1.15 × p90)
        l1 = Q.resolve_strength_mode(_args(human_board_level=1.0))["targets"]
        assert lv["reference_factor"] == 1.15 and none["reference_factor"] is None
        for t, v in p90.items():
            assert l1[int(t)] == pytest.approx(max(5.0, 1.15 * v))
        # 以人类强度为参照：参考乘数 1.0 + 人类中位数表，level 就是「人类中位战团强度的几倍」
        href = ROOT / "data" / "human_reference_p50.json"
        if href.is_file():
            hv = Q.resolve_strength_mode(_args(human_board_level=0.5, human_board_reference_table=str(href),
                                                human_board_reference_factor=1.0))
            human = json.loads(href.read_text(encoding="utf-8"))["p90"]
            assert hv["reference_factor"] == 1.0 and hv["reference_table"] == str(href)
            for t_, v_ in human.items():
                assert hv["targets"][int(t_)] == pytest.approx(max(5.0, float(v_)) * 0.5)
        for bad in (0.0, -1.0, float("nan")):
            with pytest.raises(ValueError, match="reference-factor"):
                Q.resolve_strength_mode(_args(human_board_level=1.0, human_board_reference_factor=bad))


def test_resolve_strength_mode_rejects_conflicts(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("HSBRSIM_HUMAN_BOARD_CAP_JSON", raising=False)
    tbl = tmp_path / "strength.json"
    tbl.write_text(json.dumps({"1": 10}), encoding="utf-8")
    with pytest.raises(ValueError, match="只能给一个"):
        Q.resolve_strength_mode(_args(human_board_strength_table=str(tbl), human_board_level=1.0))
    with pytest.raises(ValueError, match="需要 --human-boards"):
        Q.resolve_strength_mode(_args(human_board_level=1.0, human_board_p=0.0))
    with pytest.raises(ValueError, match="非法"):
        Q.resolve_strength_mode(_args(human_board_level=-1.0))
    with pytest.raises(ValueError, match="非法"):
        Q.resolve_strength_mode(_args(human_board_strength_table=str(tbl),
                                      human_board_strength_factor=float("nan")))
    with pytest.raises(ValueError, match="不存在"):
        Q.resolve_strength_mode(_args(human_board_strength_table=str(tmp_path / "nope.json")))
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps([1, 2, 3]), encoding="utf-8")
    with pytest.raises(ValueError):
        Q.resolve_strength_mode(_args(human_board_strength_table=str(bad)))
    # 与 legacy 封顶互斥
    monkeypatch.setenv("HSBRSIM_HUMAN_BOARD_CAP_JSON", "data/b13_model_p90.json")
    with pytest.raises(ValueError, match="互斥"):
        Q.resolve_strength_mode(_args(human_board_level=1.0))
    with pytest.raises(ValueError, match="互斥"):
        Q.resolve_strength_mode(_args(human_board_strength_table=str(tbl)))


def test_reseed_policy_calls_reseed_with_per_game_seed():
    seen = []

    class P:
        def reseed(self, seed: int) -> None:
            seen.append(int(seed))

    assert Q._reseed_policy(P(), 520000) is True
    assert seen == [520000 * Q.POLICY_RNG_MUL + Q.POLICY_RNG_ADD]

    class NoReseed:
        pass

    assert Q._reseed_policy(NoReseed(), 520000) is False


# ────────────────────────── 真跑 6 局 ──────────────────────────


def _device() -> str:
    env = str(os.environ.get("HSBRSIM_TEST_DEVICE", "")).strip()
    if env:
        return env
    torch = pytest.importorskip("torch", reason="需要 torch 加载 checkpoint")
    if torch.cuda.is_available():
        return "cuda:0"
    if os.environ.get("AZ_EVAL", "") == "1":
        return "cpu"
    pytest.skip("没有 CUDA：设 AZ_EVAL=1 才用 CPU 跑真实 6 局")


def _clean_env() -> dict:
    """与 eval_sota_panel.sh / eval_panel_sharded.py 同一口径：清掉继承值，套 baseline 白名单。"""
    pytest.importorskip("hsbg_engine", reason="hsbg_engine 未安装")
    from scripts import baseline
    env = {k: v for k, v in os.environ.items()
           if not (k.startswith("HSBG_") or k.startswith("HSBRSIM_"))}
    for line in baseline.env_lines(baseline.load_manifest()):
        k, _, v = line.partition("=")
        env[k] = v
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT / "rust" / "python"), str(ROOT),
                                         env.get("PYTHONPATH", "")])
    return env


@pytest.fixture(scope="module")
def live_run(tmp_path_factory: Path) -> dict:
    """真跑 6 局（SOTA、留出集、legacy 封顶、per_game），落盘逐局行；整模块只跑一次。"""
    if not CKPT.is_file() or not LIB.is_file():
        pytest.skip("缺少 SOTA checkpoint 或准完整库")
    d = tmp_path_factory.mktemp("qm6")
    out = d / "out.json"
    rows = d / "rows.jsonl"
    cmd = [sys.executable, str(ROOT / "scripts" / "quality_monitor.py"),
           "--checkpoint", str(CKPT), "--device", _device(), "--games", "6", "--seed-base", "520000",
           "--human-boards", str(LIB), "--human-board-seats", "5", "--human-board-p", "0.9",
           "--human-board-fidelity", "full", "--human-board-sample", "p75",
           "--human-board-set-tier", "1", "--move-guard", "0", "--infer-search", "0",
           "--policy-rng", "per_game", "--human-board-split", "evaluation",
           "--out", str(out), "--save-rows", str(rows)]
    proc = subprocess.run(cmd, cwd=str(ROOT), env=_clean_env(), capture_output=True, text=True,
                          timeout=1800)
    assert proc.returncode == 0, f"rc={proc.returncode}\n{proc.stdout[-3000:]}\n{proc.stderr[-3000:]}"
    return {"out": json.loads(out.read_text(encoding="utf-8")),
            "rows": Q.load_rows(str(rows)), "dir": d, "stdout": proc.stdout}


def test_live_aggregate_reproduces_run_output(live_run):
    """从落盘的逐局行重新聚合，必须与那次运行的 out 逐键相等（out 只多一个 aggregate_context）。"""
    out = live_run["out"]
    rows = live_run["rows"]
    assert out["games"] == len(rows) == 6
    re = Q.aggregate(rows, out["aggregate_context"])
    assert set(re) == set(out) - {"aggregate_context"}
    diff = [k for k in re if re[k] != out[k]]
    assert diff == [], diff
    assert json.dumps(re, ensure_ascii=False) == json.dumps(
        {k: out[k] for k in re}, ensure_ascii=False)


def test_live_saved_rows_have_required_fields(live_run):
    """逐局行含 seed、名次、死亡回合与强度、逐回合强度/等级/金币/血量/换位、升本次数、注入与缩放计数。"""
    rows = live_run["rows"]
    assert [r["seed"] for r in rows] == [520000 + i for i in range(6)]
    for r in rows:
        assert 1 <= r["placement"] <= 8
        assert (r["death_turn"] is None) == (r["death_strength"] is None)
        assert r["upgrades"] >= 0 and r["turns"]
        for t in r["turns"]:
            for k in ("turn", "strength", "tier", "gold", "health", "moves"):
                assert k in t, k
        hb = r["human_board"]
        assert hb["human_board_attempt"] >= hb["human_board_applied"] >= 0
        assert hb["human_board_rejected"] + hb["human_board_applied"] <= hb["human_board_attempt"]
        assert r["human_scale"]["human_scale_mode"] == "cap"
        assert sum(len(v) for v in r["human_scale"]["human_scale_by_turn"].values()) == \
            r["human_scale"]["human_scale_count"]
    out = live_run["out"]
    assert out["policy_rng"] == "per_game" and out["human_board_split"] == ["evaluation"]
    assert out["human_board_pool"]["splits"] == ["evaluation"]
    assert out["human_board_pool"]["kept"] == 316
    assert out["strength"]["mode"] == "none" and out["cap"]["on"] is True
    assert out["seeds"] == [520000 + i for i in range(6)]


def test_live_strength_mode_runs_and_hits_target(live_run, tmp_path: Path):
    """目标强度模式（--human-board-level 1、封顶关）：注入后的总强度 == 目标；旧键齐全。"""
    if not CKPT.is_file() or not LIB.is_file():
        pytest.skip("缺少 SOTA checkpoint 或准完整库")
    env = _clean_env()
    for k in list(env):
        if k.startswith("HSBRSIM_HUMAN_BOARD_CAP_"):
            del env[k]
    out = tmp_path / "strength.json"
    cmd = [sys.executable, str(ROOT / "scripts" / "quality_monitor.py"),
           "--checkpoint", str(CKPT), "--device", _device(), "--games", "2", "--seed-base", "520000",
           "--human-boards", str(LIB), "--human-board-seats", "5", "--human-board-p", "0.9",
           "--human-board-fidelity", "full", "--human-board-sample", "p75",
           "--human-board-set-tier", "1", "--move-guard", "0", "--infer-search", "0",
           "--policy-rng", "per_game", "--human-board-split", "evaluation",
           "--human-board-level", "1", "--out", str(out)]
    proc = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True, text=True,
                          timeout=1800)
    assert proc.returncode == 0, proc.stderr[-3000:]
    d = json.loads(out.read_text(encoding="utf-8"))
    assert d["strength"]["mode"] == "level" and d["cap"]["on"] is False
    sc = d["human_board_scaling"]
    assert sc["mode"] == "strength" and sc["human_scale_count"] > 0
    # 目标强度模式精确命中：没有落到下限的回合，缩放后 == 目标（逐事件如此，中位数也如此）
    hit = [t for t in sc["by_turn"] if t["floored"] == 0]
    assert hit, sc["by_turn"]
    for t in hit:
        assert t["after_p50"] == t["target_p50"] and t["after_p90"] == t["target_p90"], t
    assert sc["human_scale_floored"] == sum(t["floored"] for t in sc["by_turn"])
    # 旧键仍然齐全、顺序不变（载体审计开着时是完整的 91 个）
    assert list(d)[:len(OLD_KEYS)] == OLD_KEYS


def test_live_mutual_exclusion_exits_nonzero(tmp_path: Path):
    """目标强度模式 + legacy 封顶环境变量同时开：报错退出（rc=2），不产出面板。"""
    if not CKPT.is_file() or not LIB.is_file():
        pytest.skip("缺少 SOTA checkpoint 或准完整库")
    out = tmp_path / "never.json"
    common = [sys.executable, str(ROOT / "scripts" / "quality_monitor.py"),
              "--checkpoint", str(CKPT), "--device", _device(), "--games", "1",
              "--human-boards", str(LIB), "--human-board-p", "0.9", "--out", str(out)]

    def run(extra: list, env: dict) -> subprocess.CompletedProcess:
        return subprocess.run(common + extra, cwd=str(ROOT), env=env, capture_output=True,
                              text=True, timeout=600)

    # 目标强度模式 + legacy 封顶环境变量
    proc = run(["--human-board-level", "1", "--seed-base", "1"], _clean_env())
    assert proc.returncode == 2 and "互斥" in proc.stderr and not out.exists()
    # 两套目标强度参数同时给
    tbl = tmp_path / "t.json"
    tbl.write_text(json.dumps({"1": 5}), encoding="utf-8")
    env = {k: v for k, v in _clean_env().items() if not k.startswith("HSBRSIM_HUMAN_BOARD_CAP_")}
    proc = run(["--human-board-level", "1", "--human-board-strength-table", str(tbl),
                "--seed-base", "1"], env)
    assert proc.returncode == 2 and "只能给一个" in proc.stderr and not out.exists()
    # 留出集 split 写错 -> 筛完为空 -> 报错退出，不静默退回纯 bot（这一步要等模型加载完才会发现）
    proc = run(["--human-board-split", "no_such_split", "--seed-base", "1"], env)
    assert proc.returncode == 2 and "筛完为空" in proc.stderr and not out.exists()


def test_build_human_reference_matches_calibration():
    """人类参照表 = strength_calibration.json 里真实玩家的逐回合中位数；--check 的同一逻辑可复现。"""
    src = ROOT / "data" / "real_library" / "strength_calibration.json"
    if not src.is_file():
        pytest.skip("strength_calibration.json 不在这台机器上")
    from scripts import build_human_reference as BHR
    doc = BHR.build()
    cal = json.loads(src.read_text(encoding="utf-8"))
    assert doc["schema"] == "hsbg.human_board_reference" and doc == BHR.build()
    # 只收有中位数的回合（最后一个回合可能没有数据）
    assert sorted(int(k) for k in doc["p90"]) == sorted(
        int(k) for k in cal if str(k).isdigit() and (cal[k].get("real") or {}).get("p50") is not None)
    assert len(doc["p90"]) >= 15
    for t_, v_ in doc["p90"].items():
        assert v_ == pytest.approx(float(cal[t_]["real"]["p50"]))
        assert doc["meta"]["per_turn"][t_]["count"] == cal[t_]["real"]["count"]
    out = ROOT / "data" / "human_reference_p50.json"
    if out.is_file():
        assert json.loads(out.read_text(encoding="utf-8")) == doc      # 入库的文件没有过时


def test_rewrite_note_names_forced_upgrade_and_shows_in_compare_output():
    """硬行为改写不进口径签名（带规则的策略对不带的参照比是合法的），但输出里要说清楚。

    2026-11-25 的教训：这一臂的起点阶梯因为分片评测没带上曲线强制，评成了另一个策略。
    """
    from scripts.eval_panel_sharded import format_compare, rewrite_note
    free = {"panel_free": True, "free_config": {"force_upgrade": "0", "force_upgrade_curve": ""}}
    forced = {"panel_free": False,
              "free_config": {"force_upgrade": "1", "force_upgrade_curve": "6:3,8:4,10:5,12:6"}}
    assert rewrite_note(free, free) is None
    want = "行为改写：候选 panel_free=False（强制升本 curve=6:3,8:4,10:5,12:6）"
    assert rewrite_note(forced) == want and rewrite_note(forced, free) == want
    assert "参照 panel_free=False（强制升本 curve=6:3,8:4,10:5,12:6）" in rewrite_note(free, forced)
    text = format_compare({"n_paired": 1, "seed_overlap": None,
                           "candidate": {"mean_rank": 1.0, "n": 1, "policy_rng": "x"},
                           "reference": {"mean_rank": 1.0, "n": 1, "policy_rng": "x"},
                           "signature": {"candidate": None}, "metrics": {},
                           "rewrite": rewrite_note(forced, free)})
    assert "  " + want in text


def test_rewrite_note_names_the_move_guard():
    """换位去抖守卫也是行为策略的一部分（D-20261124-23）：面板里 move_guard 为真时写进口径说明，与曲线强制并列。"""
    from scripts.eval_panel_sharded import rewrite_note
    mg = {"panel_free": False, "free_config": {"force_upgrade": "0"}, "move_guard": True, "move_cap": 3}
    assert rewrite_note(mg) == "行为改写：候选 panel_free=False（换位守卫 cap=3）"
    both = {"panel_free": False, "free_config": {"force_upgrade": "1", "force_upgrade_curve": "2:2,4:3,6:4,8:5,10:6"},
            "move_guard": True, "move_cap": 3}
    assert rewrite_note(both) == "行为改写：候选 panel_free=False（强制升本 curve=2:2,4:3,6:4,8:5,10:6，换位守卫 cap=3）"
    off = {"panel_free": True, "free_config": {"force_upgrade": "0"}, "move_guard": False, "move_cap": 3}
    assert rewrite_note(off, off) is None
    assert rewrite_note(both, off) == rewrite_note(both)                      # 参照是自由策略时只说候选
    assert rewrite_note(off, both) == "行为改写：参照 panel_free=False（强制升本 curve=2:2,4:3,6:4,8:5,10:6，换位守卫 cap=3）"
    # 上限 0（不许换位，D-20261124-26）是一个合法的值：不能被当成「没给」而写成 3；没有这个键时才写默认的 3
    zero = {"panel_free": False, "free_config": {"force_upgrade": "0"}, "move_guard": True, "move_cap": 0}
    assert rewrite_note(zero) == "行为改写：候选 panel_free=False（换位守卫 cap=0）"
    no_key = {"panel_free": False, "free_config": {"force_upgrade": "0"}, "move_guard": True}
    assert rewrite_note(no_key) == "行为改写：候选 panel_free=False（换位守卫 cap=3）"
