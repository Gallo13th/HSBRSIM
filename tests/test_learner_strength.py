"""learner 回合末强度与目标强度表（相对对手世界 Part A；CPU，合成 batch）。

覆盖 ``hsbg/az/train/learner_strength.py``：

1. ``board_strength_from_features``：己方战团块 ``features[SLICE_BOARD]``（N_BOARD × MINION_F）解码 ``Σ(atk+hp)``；
2. ``eot_strength_by_game``：取回合内**最后一个决策**；经过真实的 ``pack_records_arrays`` +
   ``build_batch_from_arrays``（名次过滤 + 稳定排序）与多 shard 拼接后顺序结论仍成立；
   batch 被打乱 / 多座位交错时抛 ``ValueError``；
3. 反归一化：``(f − mean) / std`` 的 float32 record 解回与原始编码相同的强度；
4. ``update_table``：指数滑动、单步限幅、样本不足沿用旧值、冷启动、prev 为 0 时不限幅；
5. JSON 往返、整数 / 字符串键、互斥守卫 ``legacy_cap_conflict``。
"""

from __future__ import annotations

import json
import math
import os
import stat
from types import SimpleNamespace

import numpy as np
import pytest

from hsbg.env.obs_std import MINION_F, N_ACTIONS, OBS_CARDS, OBS_FLOATS, SLICE_BOARD
from hsbg.az.train import learner_strength as LS

ALPHA10 = 1.0 - 0.5 ** 0.1          # halflife_iters=10


# ────────────────────────── 合成 batch ──────────────────────────


def feats(board) -> np.ndarray:
    """``board = [(atk, hp), …]`` → 一条只填了己方战团块的标准观测（原始编码）。"""
    f = np.zeros(OBS_FLOATS, dtype=np.float32)
    for i, (atk, hp) in enumerate(board):
        base = SLICE_BOARD.start + i * MINION_F
        f[base] = 1.0
        f[base + 1] = atk / 10.0
        f[base + 2] = hp / 10.0
    return f


def fake_batch(rows):
    """``rows = [(game_id, turn, board), …]``（已按数组顺序排好）→ 最小 batch 对象。"""
    return SimpleNamespace(
        features=(np.stack([feats(b) for _g, _t, b in rows]) if rows
                  else np.zeros((0, OBS_FLOATS), dtype=np.float32)),
        game_ids=np.asarray([g for g, _t, _b in rows], dtype=np.int64),
        turns=np.asarray([t for _g, t, _b in rows], dtype=np.int32),
        seats=np.zeros(len(rows), dtype=np.int32))


def games_batch(per_game: dict, *, strength_of=None):
    """``{game: {turn: [各决策的强度]}}`` → batch；强度 s 落成一个 (atk, hp) = (s−1, 1) 的单随从（0 = 空战团）。"""
    strength_of = strength_of or (lambda s: [] if s <= 0 else [(int(s) - 1, 1)])
    rows = []
    for g in sorted(per_game):
        for t in sorted(per_game[g]):
            for s in per_game[g][t]:
                rows.append((g, t, strength_of(s)))
    return fake_batch(rows)


# ────────────────────────── 1. 解码 ──────────────────────────


def test_board_strength_from_features_decodes_sum():
    f = feats([(7, 8), (2, 3), (1, 1)])
    assert float(LS.board_strength_from_features(f)[0]) == 22.0
    assert float(LS.board_strength_from_features(np.stack([feats([]), f]))[0]) == 0.0
    big = feats([(33, 47)] * 7)                     # 满编 7 个
    assert float(LS.board_strength_from_features(big)[0]) == 7 * 80
    # 存在位在别的维度上为 0：空槽即使有 atk/hp 也不算
    g = feats([]).copy()
    g[SLICE_BOARD.start + MINION_F + 1] = 9.9
    assert float(LS.board_strength_from_features(g)[0]) == 0.0
    with pytest.raises(ValueError):
        LS.board_strength_from_features(np.zeros((2, 100), np.float32))


# ────────────────────────── 2. 回合末与顺序 ──────────────────────────


def test_eot_takes_last_decision_of_each_turn():
    batch = games_batch({1: {5: [10, 15, 18], 6: [20, 25]}, 2: {5: [12], 7: [30]},
                         3: {4: [8]}})
    out = LS.eot_strength_by_game(batch)
    assert out == {1: {5: 18.0, 6: 25.0}, 2: {5: 12.0, 7: 30.0}, 3: {4: 8.0}}
    assert all(isinstance(t, int) and isinstance(v, float)
               for per in out.values() for t, v in per.items())
    assert LS.turn_medians(out) == {
        4: {"n": 1, "median": 8.0}, 5: {"n": 2, "median": 15.0},
        6: {"n": 1, "median": 25.0}, 7: {"n": 1, "median": 30.0}}


def test_eot_through_real_batch_builder_keeps_chronological_order():
    """lockstep 式交错 + 多 shard 拼接：真实建批链路（名次过滤 + 稳定排序）之后顺序结论仍成立。"""
    from hsbg.az.train.ppo import build_batch_from_arrays, pack_records_arrays

    def rec(g, t, s):
        return {"features": feats([(s - 1, 1)]), "cards": np.zeros(OBS_CARDS, np.int32),
                "mask": np.zeros(N_ACTIONS, bool), "action": 0, "old_logprob": -1.0,
                "value": 0.0, "seat": 0, "turn": int(t), "game_id": int(g),
                "forced": False, "rank": 1}
    plan = {10: {1: [3, 5, 6], 2: [9], 3: [12, 14]}, 11: {1: [4], 2: [7, 8, 11]},
            12: {1: [2, 4]}}                         # 12 是截断局（rank=0 → 被丢）
    streams = {g: [rec(g, t, s) for t in sorted(per) for s in per[t]] for g, per in plan.items()}
    # 逐「轮」交错（lockstep 的 policy.records 就是这个形状）
    interleaved = []
    for i in range(max(len(v) for v in streams.values())):
        for g in sorted(streams):
            if i < len(streams[g]):
                interleaved.append(dict(streams[g][i]))
    for r in interleaved:
        if r["game_id"] == 12:
            r["rank"] = 0

    def build(records):
        return build_batch_from_arrays(pack_records_arrays(records), gamma=1.0, lam=0.995)

    want = {10: {1: 6.0, 2: 9.0, 3: 14.0}, 11: {1: 4.0, 2: 11.0}}
    assert LS.eot_strength_by_game(build(interleaved)) == want
    # 多 worker：各自建批再在父进程里拼接
    shard_a = build([r for r in interleaved if r["game_id"] != 11])
    shard_b = build([r for r in interleaved if r["game_id"] == 11])
    keys = ("features", "game_ids", "turns", "seats")
    merged = SimpleNamespace(**{k: np.concatenate([getattr(shard_a, k), getattr(shard_b, k)])
                                for k in keys})
    assert LS.eot_strength_by_game(merged) == want
    assert 12 not in LS.eot_strength_by_game(build(interleaved))


def test_eot_rejects_shuffled_or_interleaved_batch():
    batch = games_batch({1: {5: [10, 18], 6: [25]}, 2: {5: [12], 7: [30]}})
    rng = np.random.default_rng(0)
    perm = rng.permutation(len(batch.turns))
    shuffled = SimpleNamespace(**{k: getattr(batch, k)[perm]
                                  for k in ("features", "game_ids", "turns", "seats")})
    with pytest.raises(ValueError, match="不连续|单调"):
        LS.eot_strength_by_game(shuffled)
    # 同一局两个座位的记录交错（多 learner 座位的 batch）：先按 seat 过滤再看顺序——
    # 过滤后时序正确就能用，时序错了（下面把 seat 0 的两条对调）仍然报错
    rows = [(1, 5, [(9, 1)]), (1, 5, [(9, 1)]), (1, 6, [(9, 1)]), (1, 6, [(9, 1)])]
    two = fake_batch(rows)
    two.seats = np.asarray([0, 1, 0, 1], dtype=np.int32)
    assert LS.eot_strength_by_game(two, seat=0) == {1: {5: 10.0, 6: 10.0}}
    two.turns = np.asarray([6, 5, 5, 6], dtype=np.int32)
    with pytest.raises(ValueError, match="单调"):
        LS.eot_strength_by_game(two, seat=0)
    # 同一局同一座位的记录被拆成两段（中间夹着别的局）：报错
    split = fake_batch([(1, 5, [(9, 1)]), (2, 5, [(9, 1)]), (1, 6, [(9, 1)])])
    with pytest.raises(ValueError, match="不连续"):
        LS.eot_strength_by_game(split)
    # 只含别的座位：空结果，不报错
    assert LS.eot_strength_by_game(batch, seat=3) == {}
    assert LS.eot_strength_by_game(fake_batch([])) == {}


# ────────────────────────── 3. 反归一化 ──────────────────────────


def _normalized(batch, rng, *, with_std=True):
    """按 ``PPOSelfPlayPolicy._finish`` 的写法：``norm_mean`` 非 None 时写 ``(f − mean) / std``（float32 运算）。"""
    mean = rng.normal(0.0, 1.5, OBS_FLOATS).astype(np.float32)
    std = (rng.uniform(0.05, 4.0, OBS_FLOATS)).astype(np.float32) if with_std else None
    f32 = batch.features.astype(np.float32)
    x = (f32 - mean) if std is None else (f32 - mean) / std
    assert x.dtype == np.float32
    out = SimpleNamespace(**{k: getattr(batch, k) for k in ("game_ids", "turns", "seats")})
    out.features = x
    return out, mean, std


def test_denormalization_recovers_raw_strength():
    rng = np.random.default_rng(7)
    boards = [[(7, 8), (2, 3)], [(33, 47)], [(1, 1), (1, 1), (1, 1), (1, 1), (1, 1), (1, 1), (1, 1)], []]
    raw = fake_batch([(1, 5, boards[0]), (1, 6, boards[1]), (1, 7, boards[2]),
                      (2, 5, boards[3]), (2, 6, boards[0])])
    want = LS.eot_strength_by_game(raw)
    assert want == {1: {5: 20.0, 6: 80.0, 7: 14.0}, 2: {5: 0.0, 6: 20.0}}
    norm, mean, std = _normalized(raw, rng, with_std=True)
    assert not np.array_equal(norm.features, raw.features)
    # 不反归一化直接解码会得到无意义的数
    assert LS.eot_strength_by_game(norm) != want
    assert LS.eot_strength_by_game(norm, norm_mean=mean, norm_std=std) == want
    # record 只减均值（norm_std=None）的情形
    norm2, mean2, _ = _normalized(raw, rng, with_std=False)
    assert LS.eot_strength_by_game(norm2, norm_mean=mean2) == want
    with pytest.raises(ValueError, match="norm_mean"):
        LS.board_strength_from_features(raw.features, norm_mean=np.ones(10, np.float32))
    with pytest.raises(ValueError, match="norm_std"):
        LS.board_strength_from_features(raw.features, norm_mean=np.zeros(OBS_FLOATS, np.float32),
                                        norm_std=np.full(OBS_FLOATS, np.nan, np.float32))


# ────────────────────────── 4. update_table ──────────────────────────


def _many_games(turn_values: dict, n: int):
    """``{turn: 强度}`` 重复 ``n`` 局（再加一局使中位数可预测：全部相同 → 中位数就是它）。"""
    return games_batch({100 + i: {t: [v] for t, v in turn_values.items()} for i in range(n)})


def test_update_table_exponential_smoothing():
    prev = {5: 100.0, 6: 200.0}
    batch = games_batch({100 + i: {5: [150.0], 6: [200.0]} for i in range(60)})
    table, info = LS.update_table(prev, batch, halflife_iters=10.0, min_games=50)
    assert info["alpha"] == pytest.approx(ALPHA10)
    assert table[5] == pytest.approx(100.0 + ALPHA10 * 50.0)
    assert table[6] == pytest.approx(200.0)                 # 中位数与 prev 相同 → 不动
    t5 = info["turns"]["5"]
    assert (t5["n"], t5["median"], t5["prev"], t5["limited"], t5["status"]) == (
        60, 150.0, 100.0, False, "updated")
    assert t5["new"] == pytest.approx(table[5])
    assert (info["games"], info["min_games"], info["halflife_iters"]) == (60, 50, 10.0)
    # 半衰期：中位数恒为 150 时，10 个 iteration 后表值到中位数的距离减半（150 − 50/2 = 125）
    table10 = prev
    for _ in range(10):
        table10, _ = LS.update_table(table10, batch, halflife_iters=10.0, min_games=50)
    assert table10[5] == pytest.approx(125.0, abs=1e-9)
    # 更短的半衰期 → 同样 10 步之后更接近中位数
    table_fast = prev
    for _ in range(10):
        table_fast, _ = LS.update_table(table_fast, batch, halflife_iters=2.0, min_games=50)
    assert table_fast[5] > table10[5]
    # 中位数：偶数个局取中间两个的平均
    mixed = games_batch({100 + i: {5: [100.0 if i % 2 else 200.0]} for i in range(60)})
    _, info = LS.update_table({}, mixed, min_games=50)
    assert info["turns"]["5"]["median"] == 150.0


def test_update_table_clamps_single_step_change():
    batch = games_batch({100 + i: {5: [500.0], 6: [0.0], 7: [103.0]} for i in range(60)})
    prev = {5: 100.0, 6: 100.0, 7: 100.0}
    table, info = LS.update_table(prev, batch, max_rel_change=0.10, min_games=50)
    assert table[5] == pytest.approx(110.0) and info["turns"]["5"]["limited"] is True   # 上限 +10%
    assert table[6] == pytest.approx(100.0 - ALPHA10 * 100.0)
    assert info["turns"]["6"]["limited"] is False                                        # −6.7% 在带内
    assert table[7] == pytest.approx(100.0 + ALPHA10 * 3.0)
    assert info["turns"]["7"]["limited"] is False
    # 更紧的带：向下也被限幅
    table2, info2 = LS.update_table(prev, batch, max_rel_change=0.02, min_games=50)
    assert table2[6] == pytest.approx(98.0) and info2["turns"]["6"]["limited"] is True
    # 不限幅
    table3, info3 = LS.update_table(prev, batch, max_rel_change=0.0, min_games=50)
    assert table3[5] == 100.0 and table3[6] == 100.0 and info3["turns"]["5"]["limited"]
    with pytest.raises(ValueError):
        LS.update_table(prev, batch, halflife_iters=0.0)
    with pytest.raises(ValueError):
        LS.update_table(prev, batch, max_rel_change=-0.1)


def test_update_table_low_sample_keeps_prev_and_skips_new_turn():
    # 回合 5：60 局（够）；回合 6：只有 10 局（不够，prev 里有 → 沿用）；回合 8：10 局（prev 里没有 → 不进表）
    per_game = {100 + i: {5: [150.0], 6: [150.0], 8: [150.0]} for i in range(10)}
    per_game.update({200 + i: {5: [150.0]} for i in range(50)})
    prev = {5: 100.0, 6: 200.0, 7: 300.0}
    table, info = LS.update_table(prev, games_batch(per_game), min_games=50)
    assert table == {5: pytest.approx(100.0 + ALPHA10 * 50.0), 6: 200.0, 7: 300.0}
    st = info["turns"]
    assert (st["6"]["n"], st["6"]["status"], st["6"]["new"]) == (10, "kept_low_n", 200.0)
    assert (st["8"]["n"], st["8"]["status"], st["8"]["new"]) == (10, "skipped_low_n", None)
    assert (st["7"]["n"], st["7"]["status"], st["7"]["new"]) == (0, "no_data", 300.0)
    assert set(map(int, st)) == {5, 6, 7, 8}
    json.dumps(info)                                   # JSON 友好（可直接进 history）


def test_update_table_cold_start_and_zero_prev():
    per_game = {100 + i: {5: [150.0], 6: [80.0], 9: [40.0]} for i in range(60)}
    for empty in (None, {}):
        table, info = LS.update_table(empty, games_batch(per_game), min_games=50)
        assert table == {5: 150.0, 6: 80.0, 9: 40.0}
        assert all(r["status"] == "cold_start" and r["prev"] is None for r in info["turns"].values())
    # prev 缺某个回合：该回合冷启动，其余照常
    table, info = LS.update_table({5: 100.0}, games_batch(per_game), min_games=50)
    assert table[5] == pytest.approx(100.0 + ALPHA10 * 50.0)
    assert info["turns"]["5"]["status"] == "updated"
    assert (table[6], info["turns"]["6"]["status"]) == (80.0, "cold_start")
    # prev 为 0：相对限幅没有定义 → 不限幅（否则该回合永远停在 0）
    table, info = LS.update_table({5: 0.0}, games_batch({100 + i: {5: [150.0]} for i in range(60)}),
                                  min_games=50)
    assert table[5] == pytest.approx(ALPHA10 * 150.0)
    assert info["turns"]["5"]["limited"] is False
    # prev 传 norm 参数时先反归一化
    raw = games_batch({100 + i: {5: [150.0]} for i in range(60)})
    norm, mean, std = _normalized(raw, np.random.default_rng(3))
    table_n, _ = LS.update_table(None, norm, min_games=50, norm_mean=mean, norm_std=std)
    assert table_n == {5: 150.0}


def test_update_table_equals_update_table_eot_with_single_iteration():
    """``update_table(prev, batch)`` 与 ``update_table_eot(prev, [eot_strength_by_game(batch)])`` 逐键相同。"""
    prev = {"5": 100.0, 6: 200.0, 7: 300.0}
    per_game = {100 + i: {5: [150.0 if i % 3 else 120.0], 6: [190.0], 9: [40.0]} for i in range(60)}
    per_game.update({200 + i: {5: [130.0], 7: [310.0]} for i in range(10)})
    batch = games_batch(per_game)
    for kwargs in ({}, {"halflife_iters": 3.0, "max_rel_change": 0.02, "min_games": 55}):
        t1, i1 = LS.update_table(prev, batch, **kwargs)
        t2, i2 = LS.update_table_eot(prev, [LS.eot_strength_by_game(batch)], **kwargs)
        assert t1 == t2 and i1 == i2
        assert (i1["pool_iters"], i1["games"]) == (1, 70)
    # 直接传单个映射（不包成序列）也是同一个结果；归一化过的 batch 走的是同一条路
    single, info_single = LS.update_table_eot(prev, LS.eot_strength_by_game(batch))
    assert (single, info_single) == LS.update_table(prev, batch)
    norm, mean, std = _normalized(batch, np.random.default_rng(5))
    assert LS.update_table(prev, norm, norm_mean=mean, norm_std=std) == LS.update_table(prev, batch)


def test_update_table_eot_pools_iterations_with_duplicate_game_ids():
    """两轮各 30 局在回合 T 有值，单轮都低于 min_games=50；合起来 60 局够 → 更新。game_id 重复不影响。"""
    prev = {5: 100.0, 17: 900.0}
    a = LS.eot_strength_by_game(games_batch({i: {5: [150.0], 17: [990.0]} for i in range(30)}))
    b = LS.eot_strength_by_game(games_batch({i: {5: [170.0], 17: [1010.0]} for i in range(30)}))
    assert set(a) == set(b) == set(range(30))                  # 两轮的 game_id 完全重复
    t_a, i_a = LS.update_table_eot(prev, [a], min_games=50)
    assert t_a == prev
    assert i_a["turns"]["5"]["status"] == i_a["turns"]["17"]["status"] == "kept_low_n"
    t_ab, i_ab = LS.update_table_eot(prev, [a, b], min_games=50)
    assert (i_ab["pool_iters"], i_ab["games"]) == (2, 60)
    assert (i_ab["turns"]["5"]["n"], i_ab["turns"]["5"]["median"]) == (60, 160.0)
    assert (i_ab["turns"]["17"]["n"], i_ab["turns"]["17"]["median"]) == (60, 1000.0)
    assert t_ab[5] == pytest.approx(100.0 + ALPHA10 * 60.0)
    assert t_ab[17] == pytest.approx(900.0 + ALPHA10 * 100.0)
    assert i_ab["turns"]["17"]["status"] == "updated"
    # 第二轮换个 game_id 号段：结果逐键相同（按序列取值，不按 game_id 合并）
    b2 = LS.eot_strength_by_game(games_batch({1000 + i: {5: [170.0], 17: [1010.0]} for i in range(30)}))
    assert LS.update_table_eot(prev, [a, b2], min_games=50) == (t_ab, i_ab)
    # 空序列：全部沿用
    t0, i0 = LS.update_table_eot(prev, [], min_games=50)
    assert t0 == prev and (i0["pool_iters"], i0["games"]) == (0, 0)
    assert all(r["status"] == "no_data" for r in i0["turns"].values())
    assert LS.turn_medians([a, b])[5] == {"n": 60, "median": 160.0}


# ────────────────────────── 5. 落盘与键 ──────────────────────────


def test_table_json_roundtrip_and_key_types(tmp_path):
    table, meta = {8: 173.0, 4: 40.0, 12: 806.5}, {"source": "合成", "n": np.int64(3),
                                                   "arr": [np.float64(0.5)]}
    path = str(tmp_path / "tbl.json")
    out = LS.save_table(path, table, meta)
    assert out == os.path.abspath(path)
    doc = json.load(open(path, encoding="utf-8"))
    assert doc["turns"] == {"4": 40.0, "8": 173.0, "12": 806.5}
    assert doc["meta"] == {"source": "合成", "n": 3, "arr": [0.5]}
    got, gmeta = LS.load_table(path)
    assert got == {4: 40.0, 8: 173.0, 12: 806.5} and all(isinstance(k, int) for k in got)
    assert gmeta["source"] == "合成"
    # 原子写：目录里不留临时文件；权限与普通 open() 一致（不是 mkstemp 的 0600）
    assert sorted(os.listdir(tmp_path)) == ["tbl.json"]
    um = os.umask(0)
    os.umask(um)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o666 & ~um
    LS.save_table(path, {"4": 41})
    assert LS.load_table(path)[0] == {4: 41.0}
    # 字符串键 / JSON 往返后的表与整数键的表等价
    assert LS.table_for_inject(json.loads(json.dumps(table))) == LS.table_for_inject(table)
    assert LS.table_for_inject({4: None, "8": "173"}) == {8: 173.0}
    assert LS.update_table(json.loads(json.dumps({5: 100.0})),
                           games_batch({100 + i: {5: [150.0]} for i in range(60)}),
                           min_games=50)[0][5] == pytest.approx(100.0 + ALPHA10 * 50.0)
    # 裸的 {turn: 强度} 也能读；旧封顶表 / 非法表报错
    bare = tmp_path / "bare.json"
    bare.write_text(json.dumps({"3": 23.0, "4": 40}), encoding="utf-8")
    assert LS.load_table(str(bare)) == ({3: 23.0, 4: 40.0}, {})
    cap = tmp_path / "cap.json"
    cap.write_text(json.dumps({"p90": {"4": 36.0}}), encoding="utf-8")
    with pytest.raises(ValueError, match="不是目标强度表"):
        LS.load_table(str(cap))
    for bad in ({}, {"a": 1.0}, {4: -1.0}, {4: float("nan")}, {4: "x"}, [(4, 1.0)], "abc"):
        with pytest.raises(ValueError):
            LS.table_for_inject(bad)
    with pytest.raises(ValueError, match="回合"):
        LS.table_for_inject({t: 1.0 for t in range(LS._MAX_TURNS + 1)})


def test_legacy_cap_conflict_guard(monkeypatch):
    monkeypatch.delenv(LS.CAP_ENV, raising=False)
    assert LS.legacy_cap_conflict(None) is None
    assert LS.legacy_cap_conflict({"4": 40.0}) is None
    monkeypatch.setenv(LS.CAP_ENV, "data/b13_model_p90.json")
    assert LS.legacy_cap_conflict(None) is None                  # 只有封顶：旧路径，合法
    msg = LS.legacy_cap_conflict({"4": 40.0})
    assert msg and "互斥" in msg and LS.CAP_ENV in msg
    assert LS.DEFAULT_SEAT_MULTIPLIERS == (0.7, 0.9, 1.1, 1.3, 1.5)
    assert math.isfinite(ALPHA10) and 0 < ALPHA10 < 1
