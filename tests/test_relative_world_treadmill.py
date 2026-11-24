"""相对对手世界的训练侧跑步机（``hsbg/az/train/relative_world.py``；CPU，合成 batch）。

覆盖：

1. ``StrengthTreadmill.observe``：按窗口内全部局取中位数后做指数滑动；窗口只保留最近
   ``pool_iters`` 个 iteration；单步限幅；样本不足的回合沿用旧值；
2. ``save`` / ``load``：落盘与续训恢复（更新次数、见过的局数一并恢复）；
3. ``history_entry``：表指纹与采集 meta 里的 ``human_board_strength_table_sha`` 同一算法；
4. ``parse_multipliers`` / ``permute_multipliers`` / ``collect_summary``。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import random
from types import SimpleNamespace

import numpy as np
import pytest

from hsbg.env.obs_std import MINION_F, OBS_FLOATS, SLICE_BOARD
from hsbg.az.train import relative_world as RW

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ALPHA10 = 1.0 - 0.5 ** 0.1          # halflife_iters=10


def batch_of(per_game: dict, strength_of=None):
    """``{game: {turn: 强度}}`` → 最小 batch（每回合只有一个决策，强度落成一个 (s−1, 1) 的随从）。"""
    strength_of = strength_of or (lambda s: [] if s <= 0 else [(int(s) - 1, 1)])
    feats, gids, turns = [], [], []
    for g in sorted(per_game):
        for t in sorted(per_game[g]):
            f = np.zeros(OBS_FLOATS, dtype=np.float32)
            for i, (atk, hp) in enumerate(strength_of(per_game[g][t])):
                base = SLICE_BOARD.start + i * MINION_F
                f[base], f[base + 1], f[base + 2] = 1.0, atk / 10.0, hp / 10.0
            feats.append(f)
            gids.append(g)
            turns.append(t)
    return SimpleNamespace(features=np.stack(feats), game_ids=np.asarray(gids, dtype=np.int64),
                           turns=np.asarray(turns, dtype=np.int32),
                           seats=np.zeros(len(gids), dtype=np.int32))


def uniform_batch(n: int, turn: int, strength: int, game0: int = 0):
    """``n`` 局，每局在回合 ``turn`` 的回合末强度都是 ``strength``。"""
    return batch_of({game0 + g: {turn: strength} for g in range(n)})


# ────────────────────────── 1. 更新 ──────────────────────────


def test_observe_moves_the_table_toward_the_median_with_ema():
    tm = RW.StrengthTreadmill({10: 100.0, 12: 200.0}, pool_iters=2, cold_start_updates=0)
    info = tm.observe(uniform_batch(60, 10, 150))
    # 60 局 ≥ min_games=50：new = 100 + α·(150 − 100) = 103.4，离 ±10% 的限幅还远
    assert info["turns"]["10"]["status"] == "updated" and info["turns"]["10"]["limited"] is False
    assert tm.table[10] == pytest.approx(100.0 + ALPHA10 * 50.0)
    # 回合 12 本轮没有数据：原样沿用
    assert tm.table[12] == 200.0 and info["turns"]["12"]["status"] == "no_data"
    assert tm.updates == 1 and tm.games_seen == 60 and len(tm.pool) == 1
    # 12 轮后：150 − 50·(1 − α)^12 ≈ 126.5（半衰期 10 轮：约走完四分之三）
    for _ in range(11):
        tm.observe(uniform_batch(60, 10, 150))
    assert tm.table[10] == pytest.approx(150.0 - 50.0 * (1.0 - ALPHA10) ** 12, abs=1e-9)
    for _ in range(300):
        tm.observe(uniform_batch(60, 10, 150))
    assert tm.table[10] == pytest.approx(150.0, abs=1e-6)


def test_observe_clamps_a_single_step_to_ten_percent():
    # 向上：中位数是旧值的 4 倍，α·300 = 20 > 10 → 限到 +10%
    tm = RW.StrengthTreadmill({10: 100.0}, max_rel_change=0.10, cold_start_updates=0)
    info = tm.observe(uniform_batch(60, 10, 400))
    assert info["turns"]["10"]["limited"] is True and tm.table[10] == pytest.approx(110.0)
    # 向下：半衰期 10 轮时一步最多 α·旧值 = 6.7%，永远碰不到 −10%（pool_iters=1：每步只看本轮）
    tm = RW.StrengthTreadmill({10: 110.0}, max_rel_change=0.10, pool_iters=1, cold_start_updates=0)
    info = tm.observe(uniform_batch(60, 10, 0))                # 强度 0 = 空战团
    assert info["turns"]["10"]["limited"] is False
    assert tm.table[10] == pytest.approx(110.0 * (1.0 - ALPHA10))
    # 半衰期 1 轮（α = 0.5）时向下也会被限到 −10%
    tm = RW.StrengthTreadmill({10: 100.0}, halflife_iters=1.0, cold_start_updates=0)
    info = tm.observe(uniform_batch(60, 10, 0))
    assert info["turns"]["10"]["limited"] is True and tm.table[10] == pytest.approx(90.0)


def test_pool_keeps_only_the_last_iterations_and_pools_games():
    tm = RW.StrengthTreadmill({10: 100.0}, pool_iters=3, max_rel_change=1.0, cold_start_updates=0)
    # 每轮 20 局，单轮都不够 min_games=50；窗口攒到 3 轮 = 60 局后才开始更新
    info = tm.observe(uniform_batch(20, 10, 300, game0=0))
    assert info["turns"]["10"]["status"] == "kept_low_n" and tm.table[10] == 100.0
    tm.observe(uniform_batch(20, 10, 300, game0=100))
    info = tm.observe(uniform_batch(20, 10, 300, game0=200))
    assert info["pool_iters"] == 3 and info["games"] == 60 and info["turns"]["10"]["n"] == 60
    assert info["turns"]["10"]["status"] == "updated"
    assert tm.table[10] == pytest.approx(100.0 + ALPHA10 * 200.0)
    # 第 4 轮：窗口滚掉第 1 轮，仍是 60 局；game_id 重复也不影响（按序列逐个取值）
    tm.observe(uniform_batch(20, 10, 300, game0=0))
    assert tm.last_info["games"] == 60 and len(tm.pool) == 3 and tm.updates == 4


def test_low_sample_turn_keeps_previous_value_and_cold_start_is_skipped():
    tm = RW.StrengthTreadmill({10: 100.0}, pool_iters=1)
    info = tm.observe(batch_of({g: {10: 500, 14: 900} for g in range(10)}))   # 10 < 50
    assert info["turns"]["10"]["status"] == "kept_low_n" and tm.table[10] == 100.0
    # 表里没有的回合、样本又不足：不进表（注入时退化到最近回合）
    assert info["turns"]["14"]["status"] == "skipped_low_n" and 14 not in tm.table
    info = tm.observe(batch_of({g: {10: 500, 16: 900} for g in range(60)}))
    assert info["turns"]["16"]["status"] == "cold_start" and tm.table[16] == 900.0
    # 表里和本轮数据里都没有的回合不会出现在 info 里
    assert set(info["turns"]) == {"10", "16"}
    with pytest.raises(ValueError):
        RW.StrengthTreadmill({10: 100.0}, pool_iters=0)
    with pytest.raises(ValueError):
        RW.StrengthTreadmill({})


# ────────────────────────── 2. 落盘 / 恢复 ──────────────────────────


def test_save_and_load_roundtrip_restores_table_and_counters(tmp_path):
    tm = RW.StrengthTreadmill({10: 100.0, 12: 200.0}, pool_iters=2, halflife_iters=5.0)
    tm.observe(uniform_batch(60, 10, 130))
    path = tm.save(str(tmp_path / "out" / "strength_table.json"), meta={"iteration": 7})
    assert path.endswith("strength_table.json")
    doc = json.loads((tmp_path / "out" / "strength_table.json").read_text(encoding="utf-8"))
    assert doc["turns"] == {"10": tm.table[10], "12": 200.0}
    assert doc["meta"]["iteration"] == 7 and doc["meta"]["updates"] == 1
    back = RW.StrengthTreadmill.load(path, pool_iters=2, halflife_iters=5.0)
    assert back.table == tm.table and back.updates == 1 and back.games_seen == 60
    assert back.pool_iters == 2 and back.halflife_iters == 5.0 and len(back.pool) == 0
    # 续训后与不中断的轨道完全相同
    for tm2 in (tm, back):
        tm2.observe(uniform_batch(60, 10, 130))
    assert back.table == tm.table and back.updates == tm.updates
    # 旧封顶表（{"p90": …}）不是目标强度表
    bad = tmp_path / "cap.json"
    bad.write_text(json.dumps({"p90": {"10": 50.0}}), encoding="utf-8")
    with pytest.raises(ValueError):
        RW.StrengthTreadmill.load(str(bad))


# ────────────────────────── 3. history ──────────────────────────


def test_table_sha_matches_the_collector_meta_fingerprint_format():
    table = {12: 728.0, 3: 23, "10": 430.0}
    want = hashlib.sha256(json.dumps([[3, 23.0], [10, 430.0], [12, 728.0]],
                                     separators=(",", ":")).encode("utf-8")).hexdigest()[:16]
    assert RW.table_sha(table) == want and len(want) == 16
    assert RW.table_sha({3: 23.0, 10: 430.0, 12: 728.0}) == want


def test_history_entry_and_collect_summary():
    tm = RW.StrengthTreadmill({10: 100.0}, pool_iters=1, max_rel_change=0.10, cold_start_updates=0)
    first = tm.history_entry()
    assert first["table_updates"] == 0 and first["pool_games"] == 0 and first["cold_start"] is False
    assert first["turns"] == {"10": {"table": 100.0}}          # 还没更新：只有表值
    assert first["table_sha"] == RW.table_sha({10: 100.0})
    info = tm.observe(uniform_batch(60, 10, 400))
    h = tm.history_entry(info)
    assert h["table_updates"] == 1 and h["pool_iters"] == 1 and h["pool_games"] == 60
    assert h["limited_turns"] == 1 and h["status_counts"] == {"updated": 1}
    assert h["table_sha"] == tm.sha() == RW.table_sha(tm.table)
    # HISTORY_TURNS 里的回合 10：表值与更新明细
    t10 = h["turns"]["10"]
    assert t10["table"] == pytest.approx(110.0)
    assert {k: v for k, v in t10.items() if k != "table"} == {
        "n": 60, "median": 400.0, "prev": 100.0, "limited": True, "status": "updated"}
    assert set(h) == {"table_sha", "ema_sha", "anchored_turns", "table_updates", "pool_iters",
                      "pool_games", "games_seen", "fixed", "cold_start", "limited_turns",
                      "status_counts", "turns"}
    assert (h["cold_start"] is False and h["anchored_turns"] == [] and h["ema_sha"] == h["table_sha"]
            and h["fixed"] is False)
    assert tm.params() == {"halflife_iters": 10.0, "max_rel_change": 0.10, "min_games": 50,
                           "pool_iters": 1, "seat": 0, "cold_start_updates": 0,
                           "cold_max_rel_change": 1.0, "floor_turns": 0}
    cfg_table = tm.table_for_cfg()
    assert list(cfg_table) == [10] and cfg_table[10] == pytest.approx(110.0)
    assert cfg_table is not tm.table
    meta = {"decisions": 5, "human_board_strength_table_sha": "abc",
            "human_board_seat_multipliers": [0.7, 0.9], "human_scale_count": 12,
            "human_scale_floored": 3, "human_board_split": "train,calibration"}
    assert RW.collect_summary(meta) == {
        "human_board_strength_table_sha": "abc", "human_board_seat_multipliers": [0.7, 0.9],
        "human_board_split": "train,calibration", "human_scale_count": 12, "human_scale_floored": 3}
    assert RW.collect_summary({"decisions": 5}) == {}


# ────────────────────────── 4. 乘数 ──────────────────────────


def test_parse_and_permute_multipliers():
    assert RW.parse_multipliers("") == () and RW.parse_multipliers(None) == ()
    assert RW.parse_multipliers("0.7,0.9,1.1,1.3,1.5") == (0.7, 0.9, 1.1, 1.3, 1.5)
    assert RW.parse_multipliers(" 1，2 ") == (1.0, 2.0)
    assert RW.parse_multipliers("1") == (1.0,)
    assert RW.DEFAULT_SEAT_MULTIPLIERS == (0.7, 0.9, 1.1, 1.3, 1.5)
    for bad in ("-1", "nan", "inf", ","):
        with pytest.raises(ValueError):
            RW.parse_multipliers(bad)
    mults = [0.7, 0.9, 1.1, 1.3, 1.5]
    r1, r2 = random.Random(3), random.Random(3)
    p = RW.permute_multipliers(mults, r1)
    assert sorted(p) == sorted(mults) and p == RW.permute_multipliers(mults, r2)   # 确定性
    assert p != mults                                                              # 这颗种子确实换了顺序
    # 至多一个乘数：原样返回，且不消耗随机数
    state = r1.getstate()
    assert RW.permute_multipliers([2.0], r1) == [2.0] and RW.permute_multipliers([], r1) == []
    assert r1.getstate() == state


# ────────────────────────── 5. 冷启动 ──────────────────────────


def test_cold_start_replaces_table_with_training_medians_then_smooths():
    """初值表来自评测面板，t10+ 偏低：前 pool_iters 次更新直接换成训练 batch 的中位数，之后才指数滑动。"""
    init = {10: 596.0, 12: 806.5, 14: 50.0}                 # 回合 14 本轮没有数据
    tm = RW.StrengthTreadmill(init, pool_iters=4)           # cold_start_updates 默认 = 4
    assert tm.cold_start_updates == 4 and tm.in_cold_start() is True
    batch = batch_of({g: {10: 695, 12: 1200} for g in range(60)})
    info = tm.observe(batch)
    assert info["cold_start"] is True
    assert info["turns"]["10"]["status"] == "replaced_cold_start"
    assert info["turns"]["12"]["status"] == "replaced_cold_start"
    assert tm.table == {10: 695.0, 12: 1200.0, 14: 50.0}    # 一步到位；没数据的回合不动
    h = tm.history_entry(info)
    assert h["cold_start"] is True and h["status_counts"] == {
        "replaced_cold_start": 2, "no_data": 1}
    assert h["turns"]["10"] == {"table": 695.0, "n": 60, "median": 695.0, "prev": 596.0,
                                "limited": False, "status": "replaced_cold_start"}
    # 冷启动期间每次都直接取窗口里全部局的中位数
    tm.observe(batch_of({g: {10: 800, 12: 1200} for g in range(60, 120)}))
    assert tm.table[10] == pytest.approx(747.5)            # 695×60 与 800×60 的中位数
    for g0 in (120, 180):
        info = tm.observe(batch_of({g: {10: 800, 12: 1200} for g in range(g0, g0 + 60)}))
        assert info["cold_start"] is True and tm.table[10] == pytest.approx(800.0)
    # 第 5 次更新起是指数滑动：窗口 = 800×3 + 1000×1 → 中位数 800 → 800 + α·0
    info = tm.observe(batch_of({g: {10: 1000, 12: 1200} for g in range(240, 300)}))
    assert info["cold_start"] is False and info["turns"]["10"]["status"] == "updated"
    assert tm.table[10] == pytest.approx(800.0)
    assert tm.history_entry(info)["cold_start"] is False
    # 窗口 = 800×2 + 1000×2 → 中位数 900 → 800 + α·100
    tm.observe(batch_of({g: {10: 1000, 12: 1200} for g in range(300, 360)}))
    assert tm.table[10] == pytest.approx(800.0 + ALPHA10 * 100.0)


def test_cold_start_is_clamped_relative_to_the_initial_table():
    tm = RW.StrengthTreadmill({10: 100.0}, pool_iters=1)             # 默认 ±100%
    info = tm.observe(uniform_batch(60, 10, 400))
    assert info["turns"]["10"]["status"] == "replaced_cold_start"
    assert info["turns"]["10"]["limited"] is True and tm.table[10] == pytest.approx(200.0)
    tm = RW.StrengthTreadmill({10: 100.0}, pool_iters=1, cold_max_rel_change=3.0)
    info = tm.observe(uniform_batch(60, 10, 400))
    assert info["turns"]["10"]["limited"] is False and tm.table[10] == pytest.approx(400.0)
    info = tm.observe(uniform_batch(60, 10, 400))                    # 第 2 次：不再是冷启动
    assert info["cold_start"] is False and info["turns"]["10"]["status"] == "updated"


def test_cold_start_can_be_disabled_and_survives_resume(tmp_path):
    tm = RW.StrengthTreadmill({10: 100.0}, pool_iters=2, cold_start_updates=0)
    assert tm.in_cold_start() is False
    info = tm.observe(uniform_batch(60, 10, 130))
    assert info["cold_start"] is False and tm.table[10] == pytest.approx(100.0 + ALPHA10 * 30.0)
    # 冷启动中途落盘再恢复：剩下的冷启动次数接着算
    tm = RW.StrengthTreadmill({10: 100.0}, pool_iters=3)
    tm.observe(uniform_batch(60, 10, 130))
    assert tm.updates == 1 and tm.in_cold_start() is True
    back = RW.StrengthTreadmill.load(tm.save(str(tmp_path / "t.json")), pool_iters=3)
    assert back.cold_start_updates == 3 and back.in_cold_start() is True
    assert back.table == tm.table


# ────────────────────────── 6. 训练入口用的纯函数 ──────────────────────────


def _ok_kwargs(tmp_path):
    init = tmp_path / "init.json"
    RW.save_table(str(init), {10: 100.0})
    return {"strength_table": str(init), "human_boards": "lib.jsonl", "human_board_p": 0.9,
            "lockstep": 1, "processes": 16, "multipliers": (0.7, 0.9, 1.1, 1.3, 1.5),
            "shuffle": 1, "halflife": 10.0, "max_rel_change": 0.1, "min_games": 50,
            "pool_iters": 4, "cold_start": 4, "use_checkpoint": 0}


def test_check_relative_world_args_accepts_the_manifest_and_rejects_misuse(tmp_path, monkeypatch):
    monkeypatch.delenv("HSBRSIM_HUMAN_BOARD_CAP_JSON", raising=False)
    kw = _ok_kwargs(tmp_path)
    assert RW.check_relative_world_args(**kw) == []
    # 关闭时恒通过：默认路径不设限
    assert RW.check_relative_world_args() == []
    assert RW.check_relative_world_args(strength_table="", multipliers=(), shuffle=0) == []

    def bad(**over):
        return RW.check_relative_world_args(**{**kw, **over})

    assert any("静默忽略" in e for e in bad(strength_table=""))                 # 只给乘数不给表
    assert any("--human-boards" in e for e in bad(human_board_p=0.0))
    assert any("lockstep" in e for e in bad(lockstep=0))
    assert any("lockstep" in e for e in bad(processes=1))
    monkeypatch.setenv("HSBRSIM_HUMAN_BOARD_CAP_JSON", "data/b13_model_p90.json")
    assert any("互斥" in e for e in bad())
    monkeypatch.delenv("HSBRSIM_HUMAN_BOARD_CAP_JSON")
    for key, val, flag in (("halflife", -1.0, "--human-board-strength-halflife"),
                           ("halflife", float("nan"), "--human-board-strength-halflife"),
                           ("max_rel_change", -0.1, "--human-board-strength-max-step"),
                           ("min_games", 0, "--human-board-strength-min-games"),
                           ("pool_iters", 0, "--human-board-strength-pool-iters"),
                           ("cold_start", -2, "--human-board-strength-cold-start")):
        errs = bad(**{key: val})
        assert len(errs) == 1 and flag in errs[0], (key, val, errs)
    assert any("文件不存在" in e for e in bad(strength_table=str(tmp_path / "nope.json")))
    not_table = tmp_path / "cap.json"
    not_table.write_text(json.dumps({"p90": {"10": 1.0}}), encoding="utf-8")
    assert any("不是目标强度表" in e for e in bad(strength_table=str(not_table)))
    assert any("没有东西可置换" in e for e in bad(shuffle=1, multipliers=(1.0,)))
    assert any("取 0 / 1" in e for e in bad(shuffle=2))
    assert any("frozen-seats-use-checkpoint" in e for e in bad(use_checkpoint=2))
    assert any("需要 --frozen-opponent" in e for e in bad(use_checkpoint=1))
    assert bad(use_checkpoint=1, frozen_opponent="x.pt", frozen_seats=2) == []
    assert bad(halflife=0.0, cold_start=4) == []            # 固定表是合法配置
    # 棘轮：需要目标强度模式 + 固定基准表；人类表要存在且是强度表
    rt = "data/human_reference_p50.json"
    if not os.path.isfile(os.path.join(ROOT_DIR, rt)):
        pytest.skip("人类强度表不在这台机器上")
    assert any("只在给了 --human-board-strength-table" in e for e in bad(strength_table="", ratchet_table=rt))
    assert any("需要固定基准表" in e for e in bad(halflife=10.0, ratchet_table=rt))
    assert bad(ratchet_table=rt, halflife=0.0) == []          # 固定基准表 + 人类表：合法
    for over_, frag in ((dict(ratchet_every=0), "--human-board-ratchet-every"),
                        (dict(ratchet_rank=0.0), "--human-board-ratchet-rank"),
                        (dict(ratchet_step=0.0), "--human-board-ratchet-step"),
                        (dict(ratchet_max_s=1.2), "--human-board-ratchet-max-s"),
                        (dict(ratchet_s0=0.5, ratchet_max_s=0.3), "--human-board-ratchet-s0"),
                        (dict(ratchet_min_s=1.2), "--human-board-ratchet-min-s"),
                        (dict(ratchet_min_s=0.5, ratchet_max_s=0.3), "--human-board-ratchet-min-s"),
                        (dict(ratchet_table=str(tmp_path / "nope.json")), "文件不存在"),
                        (dict(ratchet_table=str(not_table)), "不是强度表")):
        errs = bad(halflife=0.0, **{"ratchet_table": rt, **over_})
        assert len(errs) == 1 and frag in errs[0], (over_, errs)
    assert bad(ratchet_table=rt, halflife=0.0, ratchet_min_s=0.3) == []       # 下限在 [0, 上限] 内：合法
    assert any("只在给了 --human-board-ratchet-table" in e for e in bad(halflife=0.0, ratchet_min_s=0.3))
    # 锚（绝对下限表）：只在目标强度模式下生效；文件要存在且是强度表
    fl = tmp_path / "floor.json"
    RW.save_table(str(fl), {10: 500.0})
    assert any("只在给了 --human-board-strength-table" in e for e in bad(floor=str(fl), strength_table=""))
    assert bad(floor=str(fl)) == []
    assert len(bad(floor=str(tmp_path / "nope.json"))) == 1
    assert any("不是强度表" in e for e in bad(floor=str(not_table)))


def test_resolve_table_source_prefers_the_run_table_only_when_resuming(tmp_path):
    out = tmp_path / "run"
    out.mkdir()
    init = str(tmp_path / "init.json")
    # 没有运行期的表：一律用初值表
    assert RW.resolve_table_source(str(out), init, 0) == (init, "init")
    assert RW.resolve_table_source(str(out), init, 7) == (init, "init")
    run_table = out / RW.RUN_TABLE_NAME
    RW.save_table(str(run_table), {10: 120.0})
    # 从头开始（start_iter = 0）：即使目录里留着上一次的表也用初值表
    assert RW.resolve_table_source(str(out), init, 0) == (init, "init")
    assert RW.resolve_table_source(str(out), init, 7) == (str(run_table), "resumed")


# ────────────────────────── 7. 锚（绝对下限） ──────────────────────────


def test_floor_anchors_the_effective_table_without_touching_the_ema_state(tmp_path):
    """给了下限：交给采集的表 = max(滑动的表, 下限)；滑动的状态照常跟着 learner 走。"""
    floor = {10: 500.0, 12: 1000.0, 16: 300.0}          # 16 不在初值表里
    tm = RW.StrengthTreadmill({10: 100.0, 12: 2000.0}, pool_iters=1, cold_start_updates=0,
                              halflife_iters=1.0, max_rel_change=10.0, floor=floor)   # 限幅放到不触发
    assert tm.table == {10: 100.0, 12: 2000.0}            # 状态不受下限影响
    assert tm.effective_table() == {10: 500.0, 12: 2000.0, 16: 300.0}
    # 被锚住 = 下限高于滑动表（滑动表里没有的回合也算，例如只出现在下限里的 16）
    assert tm.anchored_turns() == [10, 16]
    assert tm.sha() == RW.table_sha(tm.effective_table()) != tm.ema_sha()
    assert tm.table_for_cfg() == tm.effective_table() and tm.params()["floor_turns"] == 3
    h = tm.history_entry()
    assert h["anchored_turns"] == [10, 16] and h["ema_sha"] == RW.table_sha(tm.table)
    assert h["turns"]["16"] == {"table": 300.0, "ema": None}   # 只出现在下限里的回合
    assert h["turns"]["10"] == {"table": 500.0, "ema": 100.0}     # 被锚住：两个值都记
    assert h["turns"]["12"] == {"table": 2000.0}                  # 下限在下面：只记生效值
    # learner 变强（半衰期 1、限幅放宽）：t10 500 → 700 越过下限后跟着走；t12 往下走但被下限接住
    tm.observe(batch_of({g: {10: 900, 12: 900} for g in range(60)}))
    assert tm.table[10] == pytest.approx(500.0) and tm.table[12] == pytest.approx(1450.0)
    assert tm.effective_table()[10] == pytest.approx(500.0) and tm.anchored_turns() == [16]
    tm.observe(batch_of({g: {10: 900, 12: 900} for g in range(60, 120)}))
    assert tm.table[10] == pytest.approx(700.0) and tm.effective_table()[10] == pytest.approx(700.0)
    assert tm.table[12] == pytest.approx(1175.0) and tm.effective_table()[12] == pytest.approx(1175.0)
    tm.observe(batch_of({g: {10: 900, 12: 900} for g in range(120, 180)}))
    assert tm.table[12] == pytest.approx(1037.5) and tm.effective_table()[12] == pytest.approx(1037.5)
    tm.observe(batch_of({g: {10: 900, 12: 900} for g in range(180, 240)}))
    assert tm.table[12] == pytest.approx(968.75) and tm.effective_table()[12] == pytest.approx(1000.0)
    assert tm.anchored_turns() == [12, 16]
    h = tm.history_entry(tm.last_info)
    assert h["turns"]["12"]["table"] == pytest.approx(1000.0) and h["turns"]["12"]["ema"] == pytest.approx(968.75)


def test_floor_is_off_by_default_and_survives_resume(tmp_path):
    plain = RW.StrengthTreadmill({10: 100.0})
    assert plain.floor is None and plain.anchored_turns() == [] and plain.params()["floor_turns"] == 0
    assert plain.effective_table() == {10: 100.0} and plain.sha() == plain.ema_sha()
    eff = plain.effective_table()
    eff[10] = 1.0
    assert plain.table[10] == 100.0                       # 返回的是拷贝
    tm = RW.StrengthTreadmill({10: 100.0}, floor={10: 400.0})
    tm.observe(uniform_batch(60, 10, 120))
    back = RW.StrengthTreadmill.load(tm.save(str(tmp_path / "t.json")), floor={10: 400.0})
    assert back.floor == {10: 400.0} and back.effective_table() == tm.effective_table()
    assert back.table == tm.table
    with pytest.raises(ValueError):
        RW.StrengthTreadmill({10: 100.0}, floor={"p90": {10: 1.0}})   # 旧封顶表不是下限表


# ────────────────────────── 8. 下限表的生成脚本 ──────────────────────────


def test_build_strength_floor_matches_capped_world():
    """下限 = 旧封顶世界里人类席注入后强度的中位数：固定 seed 可复现，且不超过封顶值。"""
    lib = os.path.join(ROOT_DIR, "data", "real_library", "library_real_quasi_full.jsonl")
    cap = os.path.join(ROOT_DIR, "data", "b13_model_p90.json")
    if not (os.path.isfile(lib) and os.path.isfile(cap)):
        pytest.skip("人类盘面库或封顶表不在这台机器上")
    from scripts import build_strength_floor as BF
    with open(cap, encoding="utf-8") as fh:
        p90 = {int(k): float(v) for k, v in json.load(fh)["p90"].items() if v is not None}
    a = BF.build(cap_path=cap, lib_path=lib, per_turn=150)
    b = BF.build(cap_path=cap, lib_path=lib, per_turn=150)
    assert a["turns"] == b["turns"] and a["schema"] == "hsbg.relative_world_strength_table"
    assert sorted(int(k) for k in a["turns"]) == sorted(p90)
    for k, v in a["turns"].items():
        st = a["meta"]["per_turn_stats"][k]
        cap_v = max(a["meta"]["cap"]["floor"], p90[int(k)] * a["meta"]["cap"]["factor"])
        # 只缩不放：不超过原始中位数。legacy 封顶是逐随从把 atk / hp 各自取整，7 个随从最多高出封顶值 7 点
        assert v <= cap_v + 7.5 and v <= st["raw_p50"] + 1e-6, (k, v, cap_v, st)
        assert 0.0 <= st["scaled_share"] <= 1.0 and st["n"] == 150
    # 封顶值高于库里原始战团的回合（早期）下限就是原始中位数；从某个回合起全部被缩到封顶值
    stats = a["meta"]["per_turn_stats"]
    assert stats["6"]["scaled_share"] == 0.0 and abs(a["turns"]["6"] - stats["6"]["raw_p50"]) < 0.6
    assert stats["12"]["scaled_share"] == 1.0 and abs(a["turns"]["12"] - stats["12"]["cap"]) < 7.5


def test_build_human_shape_table_is_the_human_table_times_the_level():
    """人类形状的基准表 = 人类强度表 × ℓ0（D-20261124-14）；与同一张人类表配成棘轮时倍数从 ℓ0 走到 1。"""
    human_path = os.path.join(ROOT_DIR, "data", "human_reference_p50.json")
    base_path = os.path.join(ROOT_DIR, "data", "human_shape_base_l60.json")
    if not (os.path.isfile(human_path) and os.path.isfile(base_path)):
        pytest.skip("人类强度表或人类形状的基准表不在这台机器上")
    from scripts import build_human_shape_table as BH
    human, _ = RW.load_table(human_path)
    turns = BH.build(human_path=human_path, base_level=0.6)
    assert turns == {t: round(v * 0.6, 1) for t, v in human.items()}
    assert turns[12] == pytest.approx(2674.8) and turns[10] == pytest.approx(677.1) and turns[14] == pytest.approx(12681.6)
    assert BH.main(["--check"]) == 0                      # 仓库里的文件与重算一致
    with pytest.raises(SystemExit):
        BH.build(human_path=human_path, base_level=1.2)
    base, _ = RW.load_table(base_path)
    tm = RW.StrengthTreadmill(base, halflife_iters=0.0, ratchet_human=human, ratchet_every=10)
    eff = tm.effective_table()
    assert all(eff[t] == pytest.approx(human[t] * 0.6, rel=1e-9) for t in human)     # s = 0：就是基准表
    tm.s = 1.0
    assert all(tm.effective_table()[t] == pytest.approx(human[t], rel=1e-9) for t in human)
    tm.s = 0.5
    assert all(tm.effective_table()[t] == pytest.approx(human[t] * 0.6 ** 0.5, rel=1e-9) for t in human)


# ────────────────────────── 9. 固定表（半衰期 0） ──────────────────────────


def test_fixed_table_never_moves_but_still_reports_the_learner(tmp_path):
    """半衰期 0：表不随 learner 更新；observe 仍然报出 learner 的回合末强度中位数（供监控）。"""
    table = {10: 850.0, 12: 1200.0, 14: 1550.0}
    tm = RW.StrengthTreadmill(table, halflife_iters=0.0, pool_iters=2, cold_start_updates=-1)
    assert tm.fixed is True and tm.cold_start_updates == 0 and tm.in_cold_start() is False
    sha0 = tm.sha()
    # learner 远低于参考（t10 550）和远高于参考（t14 3000）：表都不动
    info = tm.observe(batch_of({g: {10: 550, 12: 1000, 14: 3000} for g in range(60)}))
    assert info["fixed"] is True and info["cold_start"] is False and info["pool_iters"] == 1
    assert tm.table == table and tm.sha() == sha0 and tm.updates == 0 and tm.games_seen == 60
    assert info["turns"]["10"] == {"n": 60, "median": 550.0, "prev": 850.0, "new": 850.0,
                                   "limited": False, "status": "fixed"}
    tm.observe(batch_of({g: {10: 650, 12: 1100, 14: 3300} for g in range(60, 120)}))
    assert tm.last_info["turns"]["10"]["median"] == 600.0 and tm.last_info["turns"]["10"]["n"] == 120
    assert tm.last_info["turns"]["10"]["new"] == 850.0 and tm.table == table
    # 窗口照常滚动（2 轮）：第 3 轮进来后第 1 轮滚出
    info = tm.observe(batch_of({g: {10: 900, 12: 1100, 14: 3300} for g in range(120, 180)}))
    assert info["turns"]["10"]["median"] == 775.0 and info["turns"]["10"]["n"] == 120
    h = tm.history_entry(info)
    assert h["fixed"] is True and h["table_updates"] == 0 and h["table_sha"] == sha0
    assert h["status_counts"] == {"fixed": 3} and h["cold_start"] is False
    assert h["turns"]["10"] == {"table": 850.0, "n": 120, "median": 775.0, "prev": 850.0,
                                "limited": False, "status": "fixed"}
    assert h["turns"]["14"]["table"] == 1550.0 and h["turns"]["14"]["median"] == 3300.0
    # 续训恢复后仍是固定表
    back = RW.StrengthTreadmill.load(tm.save(str(tmp_path / "t.json")), halflife_iters=0.0, pool_iters=2)
    assert back.fixed is True and back.table == table and back.updates == 0 and back.games_seen == 180
    with pytest.raises(ValueError):
        RW.StrengthTreadmill(table, halflife_iters=-1.0)


# ────────────────────────── 10. 棘轮（只升不降） ──────────────────────────

BASE = {4: 36.0, 8: 327.0, 10: 850.0, 12: 1202.0, 14: 1551.0, 20: 530.0}
HUMAN = {4: 26.0, 8: 266.0, 10: 1128.5, 12: 4458.0, 14: 21136.0}       # 没有 t20


def _ranked(per_game: dict, rank_by_game: dict):
    """给合成 batch 加上终局名次（每局一条记录名次相同，重复几条模拟一个局的多个决策）。"""
    b = batch_of(per_game)
    rows = [(g, r) for g, r in rank_by_game.items() for _ in per_game.get(g, {1: 1})]
    b.ranks = np.asarray([r for _g, r in rows], dtype=np.int64)
    b.game_ids = np.asarray([g for g, _r in rows], dtype=np.int64)
    b.turns = np.ones(len(rows), dtype=np.int32)
    b.features = np.zeros((len(rows), b.features.shape[1]), dtype=np.float32)
    b.seats = np.zeros(len(rows), dtype=np.int64)
    return b


def test_ratchet_requires_fixed_base_and_valid_parameters():
    kw = dict(halflife_iters=0.0, ratchet_human=HUMAN)
    assert RW.StrengthTreadmill(BASE, **kw).ratchet is True
    assert RW.StrengthTreadmill(BASE, halflife_iters=0.0).ratchet is False
    with pytest.raises(ValueError, match="固定基准表"):
        RW.StrengthTreadmill(BASE, halflife_iters=10.0, ratchet_human=HUMAN)
    for bad in (dict(ratchet_every=0), dict(ratchet_rank=0.0), dict(ratchet_rank=float("nan")),
                dict(ratchet_step=0.0), dict(ratchet_max_s=1.2), dict(ratchet_s0=0.5, ratchet_max_s=0.3)):
        with pytest.raises(ValueError):
            RW.StrengthTreadmill(BASE, **kw, **bad)


def test_ratchet_interpolates_in_log_space_and_s0_is_the_base_table():
    tm = RW.StrengthTreadmill(BASE, halflife_iters=0.0, ratchet_human=HUMAN)
    assert tm.s == 0.0 and tm.effective_table() == BASE           # s = 0：逐位等于基准表
    plain = RW.StrengthTreadmill(BASE, halflife_iters=0.0)
    assert tm.sha() == plain.sha() and tm.table_for_cfg() == plain.table_for_cfg()
    tm.s = 0.5
    eff = tm.effective_table()
    for t in HUMAN:
        assert eff[t] == pytest.approx(math.sqrt(BASE[t] * HUMAN[t]), rel=1e-12)
    assert eff[20] == 530.0                                         # 人类表里没有的回合：基准值
    tm.s = 1.0
    eff = tm.effective_table()
    for t in HUMAN:
        assert eff[t] == pytest.approx(HUMAN[t], rel=1e-12)
    assert tm.sha() != plain.sha()
    # 逐回合相对基准的倍数：t14 是 13.6^s，t10 是 1.33^s
    tm.s = 0.5
    assert tm.effective_table()[14] / BASE[14] == pytest.approx(math.sqrt(21136.0 / 1551.0), rel=1e-12)


def test_ratchet_raises_only_on_sustained_wins_and_never_goes_down(tmp_path):
    tm = RW.StrengthTreadmill(BASE, halflife_iters=0.0, ratchet_human=HUMAN,
                              ratchet_every=3, ratchet_rank=4.0, ratchet_step=0.1)
    games = {g: {10: 500, 12: 900} for g in range(60)}

    def feed(rank_of_game):
        return tm.observe(_ranked(games, rank_of_game))["learner_rank"]

    # 窗口没满：名次再好也不动
    info = feed({g: 1 for g in games})
    assert info["rank_mean"] == 1.0 and info["window_iters"] == 1 and "check" not in info
    feed({g: 2 for g in games})
    assert tm.s == 0.0 and len(tm.rank_window) == 2
    # 第 3 轮：窗口均值 (1 + 2 + 3) / 3 = 2 ≤ 4 → s += 0.1，窗口清空
    info = feed({g: 3 for g in games})
    ck = info["check"]
    assert ck["raised"] is True and ck["mean_rank"] == pytest.approx(2.0) and ck["games"] == 180
    assert ck["s_before"] == 0.0 and ck["s_after"] == pytest.approx(0.1)
    assert tm.s == pytest.approx(0.1) and tm.rank_window == []
    # 接下来名次很差：不下调（只升不降）
    for _ in range(3):
        info = feed({g: 6 for g in games})
    assert info["check"]["raised"] is False and tm.s == pytest.approx(0.1)
    assert len(tm.ratchet_events) == 2
    # 一直赢：每次 +0.1，到 1.0 封顶；封顶之后再赢也不动
    for _ in range(12):
        for _k in range(3):
            info = feed({g: 2 for g in games})
    assert tm.s == pytest.approx(1.0)
    assert sum(1 for e in tm.ratchet_events if e["raised"]) == 10
    assert info["check"]["raised"] is False
    assert tm.effective_table()[14] == pytest.approx(21136.0, rel=1e-12)
    # history 与落盘恢复（含判定记录）
    h = tm.history_entry(tm.last_info)
    assert h["ratchet"]["s"] == pytest.approx(1.0) and h["ratchet"]["checks"] == len(tm.ratchet_events)
    assert h["learner_rank_mean"] == 2.0
    back = RW.StrengthTreadmill.load(tm.save(str(tmp_path / "r.json")), halflife_iters=0.0,
                                     ratchet_human=HUMAN, ratchet_every=3)
    assert back.s == pytest.approx(1.0) and back.ratchet_events == tm.ratchet_events
    # 没有棘轮的配置读同一份文件：s 不生效，就是基准表
    plain = RW.StrengthTreadmill.load(str(tmp_path / "r.json"), halflife_iters=0.0)
    assert plain.ratchet is False and plain.effective_table() == BASE
    # 窗口没判定完就落盘：恢复后接着攒
    tm5 = RW.StrengthTreadmill(BASE, halflife_iters=0.0, ratchet_human=HUMAN, ratchet_every=3)
    tm5.observe(_ranked(games, {g: 1 for g in games}))
    back5 = RW.StrengthTreadmill.load(tm5.save(str(tmp_path / "r5.json")), halflife_iters=0.0,
                                      ratchet_human=HUMAN, ratchet_every=3)
    assert back5.rank_window == [(60, 60.0)] and back5.observations == 1 and back5.s == 0.0
    back5.observe(_ranked(games, {g: 1 for g in games}))
    back5.observe(_ranked(games, {g: 1 for g in games}))
    assert back5.s == pytest.approx(0.05)                            # 默认步长


def test_ratchet_threshold_is_inclusive_and_counts_games_not_decisions():
    games = {0: {10: 500, 12: 900, 14: 1500}, 1: {10: 500}, 2: {10: 500}}   # 三局的决策数不同
    tm = RW.StrengthTreadmill(BASE, halflife_iters=0.0, ratchet_human=HUMAN, ratchet_every=1)
    info = tm.observe(_ranked(games, {0: 1, 1: 8, 2: 3}))["learner_rank"]   # 按局：均值 4.0
    assert info["games"] == 3 and info["rank_mean"] == pytest.approx(4.0)
    assert info["check"]["raised"] is True and tm.s == pytest.approx(0.05)  # 恰好等于阈值：上调
    tm2 = RW.StrengthTreadmill(BASE, halflife_iters=0.0, ratchet_human=HUMAN, ratchet_every=1)
    info = tm2.observe(_ranked(games, {0: 1, 1: 8, 2: 4}))["learner_rank"]  # 均值 4.33
    assert info["check"]["raised"] is False and tm2.s == 0.0


def test_ratchet_without_ranks_in_batch_is_a_noop():
    tm = RW.StrengthTreadmill(BASE, halflife_iters=0.0, ratchet_human=HUMAN, ratchet_every=1)
    info = tm.observe(batch_of({g: {10: 500} for g in range(10)}))          # 合成 batch 没有 ranks
    assert "learner_rank" not in info and tm.s == 0.0 and tm.rank_window == []
    assert tm.history_entry(info)["ratchet"]["window_iters"] == 0


def test_ratchet_floor_applies_on_start_and_on_resume(tmp_path):
    """``ratchet_min_s``：启动时 s 不低于下限；续训时落盘的 s 低于下限就抬上去、旧窗口作废、记一条 floor 事件。"""
    kw = dict(halflife_iters=0.0, ratchet_human=HUMAN, ratchet_every=3)
    tm0 = RW.StrengthTreadmill(BASE, **kw)                                  # 默认 0：什么都不变
    assert tm0.s == 0.0 and tm0.ratchet_events == [] and tm0.params()["ratchet_min_s"] == 0.0
    # 启动：初值 0、下限 0.3 → s = 0.3，表是 base^0.7 × human^0.3
    tm = RW.StrengthTreadmill(BASE, **kw, ratchet_min_s=0.3)
    assert tm.s == pytest.approx(0.3) and len(tm.ratchet_events) == 1
    ev = tm.ratchet_events[0]
    assert ev["kind"] == "floor" and ev["s_before"] == 0.0 and ev["s_after"] == pytest.approx(0.3)
    assert ev["games"] == 0 and ev["mean_rank"] is None and ev["raised"] is True
    assert tm.params()["ratchet_min_s"] == pytest.approx(0.3)
    eff = tm.effective_table()
    for t in HUMAN:
        assert eff[t] == pytest.approx(BASE[t] ** 0.7 * HUMAN[t] ** 0.3, rel=1e-12)
    # 落盘的 s 高于下限：不动、不记事件
    tm_hi = RW.StrengthTreadmill(BASE, **kw, ratchet_s0=0.6)
    back = RW.StrengthTreadmill.load(tm_hi.save(str(tmp_path / "hi.json")), **kw, ratchet_min_s=0.3)
    assert back.s == pytest.approx(0.6) and back.ratchet_events == []
    # 续训：落盘的 s = 0.1（低于下限），窗口里攒了 2 轮 → 抬到 0.3，窗口清空，记 floor 事件
    games = {g: {10: 500, 12: 900} for g in range(30)}
    tm_lo = RW.StrengthTreadmill(BASE, **kw, ratchet_s0=0.1)
    tm_lo.observe(_ranked(games, {g: 1 for g in games}))
    tm_lo.observe(_ranked(games, {g: 1 for g in games}))
    path = tm_lo.save(str(tmp_path / "lo.json"))
    same = RW.StrengthTreadmill.load(path, **kw)                            # 不给下限：原样恢复
    assert same.s == pytest.approx(0.1) and same.rank_window == [(30, 30.0), (30, 30.0)]
    up = RW.StrengthTreadmill.load(path, **kw, ratchet_min_s=0.3)
    assert up.s == pytest.approx(0.3) and up.rank_window == [] and up.observations == 2
    assert [e.get("kind", "check") for e in up.ratchet_events] == ["floor"]
    assert up.ratchet_events[0]["observation"] == 2
    # 抬过之后照常判定：窗口要重新攒满 3 轮；赢 → 按整数步 +0.05
    info = up.observe(_ranked(games, {g: 1 for g in games}))["learner_rank"]
    assert info["window_iters"] == 1 and "check" not in info
    up.observe(_ranked(games, {g: 1 for g in games}))
    info = up.observe(_ranked(games, {g: 1 for g in games}))["learner_rank"]
    assert info["check"]["raised"] is True and up.s == pytest.approx(0.35)
    # 再落盘再读：s 已高于下限，不重复记 floor 事件
    again = RW.StrengthTreadmill.load(up.save(str(tmp_path / "up.json")), **kw, ratchet_min_s=0.3)
    assert again.s == pytest.approx(0.35)
    assert [e.get("kind", "check") for e in again.ratchet_events] == ["floor", "check"]
    h = again.history_entry(again.last_info)
    assert h["ratchet"]["s"] == pytest.approx(0.35) and h["ratchet"]["checks"] == 2
    # 参数校验
    for bad in (dict(ratchet_min_s=1.2), dict(ratchet_min_s=-0.1)):
        with pytest.raises(ValueError, match="ratchet_min_s"):
            RW.StrengthTreadmill(BASE, **kw, **bad)
    with pytest.raises(ValueError, match="只在棘轮模式下有效"):
        RW.StrengthTreadmill(BASE, halflife_iters=0.0, ratchet_min_s=0.3)
