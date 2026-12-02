"""目标强度缩放 / split 筛选 / legacy 路径逐位不变的回归测试（评测底座 S0，CPU 即可）。

覆盖（``docs/RL_FORMALIZATION.md`` §17 S0；``hsbg/az/train/human_board_pool.py``）：

1. ``_scale_board_to_strength``：可行时**精确命中**目标；目标低于下限之和时取下限并标
   ``floored``；双向（缩小 / 放大）；0 攻随从保持 0 攻；卡 id / 金身 / 关键词不动；
   同一 payload 缩放两次 == 直接缩到最终目标；整数最大余数法的确定性；
2. ``HumanBoardPool`` / ``load_pool`` 的 ``splits`` 筛选（大小写不敏感、被筛掉的行计数）；
3. ``inject_turn(strength_table=None)``：legacy 路径与**改动前**逐位一致——对照是测试里照抄的
   HEAD 版单座位路径（同样的 RNG 消耗、同样的 ``_cap_human_board`` 与注入调用），board / full
   两档 × fast / slow × 封顶开 / 关；
4. 目标强度模式下 fast 注入路径与参考路径的 ``state_json`` **逐字节相同**——同一库行按座位乘数
   缩放成不同身材（fast 路径的视图缓存键必须带上身材，否则第二次起静默用回第一次的身材）；
5. ``inject_turn`` 的目标强度模式：注入后的总强度精确等于目标（或落到下限）、统计字段齐全；
   座位乘数按座位在本轮名单里的序号循环，没被注入的座位不改变后面座位的乘数；表里没有的回合
   退化到最近回合。
"""

from __future__ import annotations

import itertools
import json
import random
from pathlib import Path

import pytest
hsbg_engine = pytest.importorskip(
    "hsbg_engine",
    reason="hsbg_engine 未安装（Rust 引擎需 `cd rust && python3 -m pip install -e .`）")
HB = pytest.importorskip("hsbg.az.train.human_board_pool",
                         reason="hsbg.az.train.human_board_pool 不可用")

def _cid(card_id: str) -> int:
    """卡 id -> 当前引擎卡表下标（跨数据版本不要硬编码下标）。"""
    import json as _json
    for _row in _json.loads(hsbg_engine.catalog_json()):
        if _row.get("id") == card_id:
            return int(_row["cid"])
    raise AssertionError(f"card id not in current table: {card_id}")


N_PLAYERS = 8
#: 37.2 卡表里两个 minion（用 id 查下标，不写死）。

CARD_A = _cid("BG28_300")
CARD_B = _cid("BG29_611")


# ────────────────────────── 1. 缩放函数 ──────────────────────────


def _sig(board) -> list:
    return [[int(c), int(a), int(h)] for c, a, h in board]


def _strength(board) -> int:
    return sum(int(a) + int(h) for _c, a, h in board)


def test_scale_hits_target_exactly_when_feasible():
    """可行（目标 ≥ 下限之和）时缩放后总强度精确等于目标（四舍五入后的整数）。"""
    for board in ([[CARD_A, 7, 8], [CARD_B, 2, 3]], [[CARD_A, 1, 1]],
                  [[CARD_A, 0, 5], [CARD_B, 3, 3], [CARD_A, 10, 1]],
                  [[CARD_A, 33, 47]] * 7):
        low = sum((1 if a >= 1 else 0) + 1 for _c, a, h in board)
        for tgt in list(range(low, low + 60, 7)) + [low, 10_003, 123_457]:
            b = [list(m) for m in board]
            ev = HB._scale_board_to_strength(b, None, tgt)
            assert ev["floored"] is False, (board, tgt, ev)
            assert ev["target"] == int(tgt), ev
            assert ev["after"] == int(tgt) == _strength(b), (board, tgt, ev, b)
            assert ev["before"] == _strength(board)
            # 下限：hp ≥ 1；原 atk ≥ 1 的 atk ≥ 1
            for (_c, a0, _h), (_c2, a, h) in zip(board, b):
                assert h >= 1 and (a >= 1 or a0 < 1), (board, tgt, b)


def test_scale_rounds_half_up_and_rejects_bad_targets():
    b = [[CARD_A, 1, 1]]
    assert HB._scale_board_to_strength(b, None, 10.4)["target"] == 10
    assert HB._scale_board_to_strength(b, None, 10.5)["target"] == 11
    assert HB._scale_board_to_strength(b, None, 10.6)["target"] == 11
    for bad in (-1.0, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            HB._scale_board_to_strength([list(m) for m in b], None, bad)


def test_scale_lower_bound_is_floored():
    """目标低于下限之和：取下限之和并标记 floored。"""
    board = [[CARD_A, 7, 8], [CARD_B, 2, 3], [CARD_A, 0, 4]]
    # 下限 = (1+1) + (1+1) + (0+1) = 5；目标先四舍五入（4.4 -> 4 < 5 落到下限，4.6 -> 5 恰好可行）
    for tgt, want_tgt in ((0, 0), (1, 1), (4.4, 4)):
        b = [list(m) for m in board]
        ev = HB._scale_board_to_strength(b, None, tgt)
        assert ev["floored"] is True, ev
        assert ev["target"] == want_tgt and ev["after"] == 5 == _strength(b), ev
        assert _sig(b) == [[CARD_A, 1, 1], [CARD_B, 1, 1], [CARD_A, 0, 1]], b
    # 恰好等于下限之和：可行、不算 floored
    b = [list(m) for m in board]
    ev = HB._scale_board_to_strength(b, None, 5)
    assert ev["floored"] is False and ev["after"] == 5


def test_scale_is_bidirectional():
    """同一副战团既能缩小也能放大。

    分配顺序：每个槽位先拿下限（共 4），余量按原始身材（权重 6,2,2,2 / 12）做最大余数法。
    """
    board = [[CARD_A, 6, 2], [CARD_B, 2, 2]]           # 强度 12
    down = [list(m) for m in board]
    ev = HB._scale_board_to_strength(down, None, 6)    # 余 2：atk 6 拿 1（余数 0）；另一个给 hp 余数并列里下标最小的
    assert ev["after"] == 6 and ev["after"] < ev["before"] == 12
    assert _sig(down) == [[CARD_A, 2, 2], [CARD_B, 1, 1]]
    up = [list(m) for m in board]
    ev = HB._scale_board_to_strength(up, None, 60)     # 余 56：28 + 9.33×3 -> 29/10/10/10，多出的 1 给下标最小的并列者
    assert ev["after"] == 60 and ev["before"] == 12
    assert _sig(up) == [[CARD_A, 29, 11], [CARD_B, 10, 10]]
    # 比例近似保持（下限先各给 1，所以放大后不是严格的 5 倍）
    a0 = [x for m in board for x in m[1:]]
    a1 = [x for m in up for x in m[1:]]
    assert all(abs(r - 5.0) <= 0.6 for r in (y / x for x, y in zip(a0, a1)))


def test_scale_keeps_zero_attack_and_card_identity():
    """0 攻随从保持 0 攻（放大时增量全给别的槽位）；卡 id 不动。"""
    board = [[CARD_A, 0, 4], [CARD_B, 3, 3]]           # 权重 (0,4,3,3)，下限 (0,1,1,1)
    up = [list(m) for m in board]
    ev = HB._scale_board_to_strength(up, None, 70)     # 余 67：26.8 / 20.1 / 20.1 -> 27/21/21，+1 给余数最大的 hp
    assert ev["after"] == 70
    assert _sig(up) == [[CARD_A, 0, 28], [CARD_B, 21, 21]], up
    tiny = [list(m) for m in board]
    ev = HB._scale_board_to_strength(tiny, None, 3)    # 恰为下限之和：atk 0 -> 0
    assert ev["floored"] is False and ev["after"] == 3
    assert _sig(tiny) == [[CARD_A, 0, 1], [CARD_B, 1, 1]]


def test_scale_rewrites_payload_board_and_keeps_other_fields():
    """payload["board"] 的 atk/hp 同步改写；金身 / 关键词 / 圣盾层数 / 位置不动。"""
    board = [[CARD_A, 4, 5], [CARD_B, 1, 2]]           # 强度 12，权重 (4,5,1,2)
    payload = {"board": [{"card": CARD_A, "atk": 4, "hp": 5, "golden": True, "kw": 3,
                          "bonus_kw": 1, "shield_max": 3, "position": 1},
                         {"card": CARD_B, "atk": 1, "hp": 2, "golden": False, "kw": 0,
                          "bonus_kw": 0, "shield_max": 1, "position": 2}],
              "hand": [{"card": CARD_A, "kind": "minion", "atk": 4, "hp": 5}]}
    ev = HB._scale_board_to_strength(board, payload, 36)   # 余 32：10.67 / 13.33 / 2.67 / 5.33
    assert ev["after"] == 36
    assert _sig(board) == [[CARD_A, 12, 14], [CARD_B, 4, 6]]
    pb = payload["board"]
    assert [(m["atk"], m["hp"]) for m in pb] == [(12, 14), (4, 6)]
    assert pb[0]["golden"] is True and pb[0]["kw"] == 3 and pb[0]["bonus_kw"] == 1
    assert pb[0]["shield_max"] == 3 and pb[0]["position"] == 1
    # 手牌不在缩放范围内
    assert payload["hand"][0]["atk"] == 4 and payload["hand"][0]["hp"] == 5


def test_scale_twice_equals_direct_to_final_target():
    """同一 payload 先缩到 T1 再缩到 T2 == 直接缩到 T2（权重取最初的原始值）。"""
    board = [[CARD_A, 5, 7], [CARD_B, 3, 2], [CARD_A, 1, 9]]
    low = 6

    def fresh_payload() -> dict:
        return {"board": [{"card": c, "atk": a, "hp": h} for c, a, h in board]}

    for t1 in (low, 7, 13, 40, 97, 300):
        for t2 in (low, 8, 11, 26, 61, 150, 512):
            two = [list(m) for m in board]
            p2 = fresh_payload()
            HB._scale_board_to_strength(two, p2, t1)
            ev = HB._scale_board_to_strength(two, p2, t2)
            one = [list(m) for m in board]
            HB._scale_board_to_strength(one, fresh_payload(), t2)
            assert _sig(two) == _sig(one), (t1, t2, _sig(two), _sig(one))
            assert ev["after"] == int(t2) and ev["floored"] is False
    # 不带 payload（board-only 档）：没有地方记原始值，第二次只能拿取整后的值当权重——
    # 总量仍然精确命中，但各槽位会差出被放大的取整误差（整数缩放的固有限制，不是 bug）。
    two = [list(m) for m in board]
    HB._scale_board_to_strength(two, None, 7)
    assert HB._scale_board_to_strength(two, None, 61)["after"] == 61
    one = [list(m) for m in board]
    HB._scale_board_to_strength(one, None, 61)
    assert _sig(two) != _sig(one)          # 这里就是会差；上面的带 payload 用例才是逐项相同


def test_scale_largest_remainder_is_deterministic_and_integral():
    """最大余数法（整数运算）：余数大的先拿 1，余数相同按下标；结果与调用顺序无关。"""
    board = [[CARD_A, 2, 2], [CARD_B, 2, 2], [CARD_A, 2, 2]]     # 6 个等权槽位，下限之和 6
    outs = set()
    for _ in range(5):
        b = [list(m) for m in board]
        HB._scale_board_to_strength(b, None, 11)                   # 余 5 个单位：余数并列，给下标最小的 5 个
        outs.add(tuple(tuple(m) for m in _sig(b)))
    assert outs == {((CARD_A, 2, 2), (CARD_B, 2, 2), (CARD_A, 2, 1))}
    b = [list(m) for m in board]
    HB._scale_board_to_strength(b, None, 6.4)                      # 四舍五入到 6 = 下限之和
    assert _strength(b) == 6


def test_scale_empty_board_and_mismatched_payload_are_safe():
    ev = HB._scale_board_to_strength([], None, 10)
    assert ev == {"before": 0, "target": 10, "after": 0, "floored": True}
    assert HB._scale_board_to_strength([], None, 0.4) == {
        "before": 0, "target": 0, "after": 0, "floored": False}
    board = [[CARD_A, 1, 1]]
    payload = {"board": [{"card": CARD_A, "atk": 1, "hp": 1}, {"card": CARD_B, "atk": 1, "hp": 1}]}
    ev = HB._scale_board_to_strength(board, payload, 9)            # 长度对不上：不动 payload
    assert ev["after"] == 9 and payload["board"][0]["atk"] == 1


# ────────────────────────── 2. split 筛选 ──────────────────────────


def _row(turn: int, board, split: str = "train", game_id: str = "g") -> dict:
    b = [{"card": int(c), "atk": int(a), "hp": int(h), "position": i + 1}
         for i, (c, a, h) in enumerate(board)]
    out = {"turn": int(turn), "strength": sum(int(a) + int(h) for c, a, h in board), "board": b,
           "hero": 371, "source": "real_10k", "game_id": game_id}
    if split is not None:
        out["split"] = split
    return out


def test_splits_filter_counts_and_is_case_insensitive(tmp_path: Path):
    rows = [_row(3, [(CARD_A, s, 1)], split="train") for s in (2, 4, 6)]
    rows += [_row(3, [(CARD_B, s, 1)], split="Evaluation") for s in (8, 10)]
    rows += [_row(3, [(CARD_A, 12, 1)], split="calibration"),
             _row(3, [(CARD_A, 14, 1)], split=None)]
    path = tmp_path / "pool.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    allp = HB.load_pool(str(path))
    assert allp.kept == 7 and allp.splits is None and allp.stats()["splits"] is None
    assert "split_filtered" not in allp.filtered
    ev = HB.load_pool(str(path), splits=["evaluation"])
    assert ev.kept == 2 and ev.rows == 7
    assert ev.filtered == {"split_filtered": 5}         # 没有 split 字段的行也被筛掉
    assert ev.stats()["splits"] == ["evaluation"]
    assert sorted(b.strength for b in ev.index[3]) == [9, 11]
    # 构造参数 / 字符串 / 大小写混写都一样
    p2 = HB.HumanBoardPool(str(path), splits="EVALUATION")
    assert p2.kept == 2 and p2.stats()["splits"] == ["evaluation"]
    p3 = HB.HumanBoardPool(str(path), splits=["train", "CALIBRATION"])
    assert p3.kept == 4 and p3.filtered == {"split_filtered": 3}
    assert {b.split for t in ev.turns() for b in ev.index[t]} == {"evaluation"}
    assert {b.split for t in allp.turns() for b in allp.index[t]} == {"train", "evaluation", "calibration", ""}
    # 不筛选时不碰 split 字段；load() 沿用构造时的 splits
    p4 = HB.HumanBoardPool(splits=["evaluation"])
    assert p4.load(str(path)) == 2 and p4.kept == 2
    with pytest.raises(ValueError):
        HB.load_pool(str(path), splits=[])
    with pytest.raises(ValueError):
        HB.load_pool(str(path), splits=" , ")


@pytest.mark.skipif(not Path("data/real_library/library_real_quasi_full.jsonl").is_file(),
                    reason="真实准完整库不存在")
def test_splits_on_real_library_keep_only_that_split():
    lib = Path("data/real_library/library_real_quasi_full.jsonl")
    n_total = n_eval = 0
    with open(lib, "r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                n_total += 1
                n_eval += str(json.loads(line).get("split") or "").lower() == "evaluation"
    full = HB.load_pool(str(lib))
    ev = HB.load_pool(str(lib), splits=["evaluation"])
    n_ev_kept = sum(1 for t in full.turns() for b in full.index[t] if b.split == "evaluation")
    assert n_eval == 319 and n_total == 1961
    # 319 行里有 3 行是观测离群值（单随从 atk+hp > 100k，stat_outlier），被既有的过滤丢掉
    assert ev.rows == n_total and ev.kept == n_ev_kept == 316
    assert ev.filtered.get("stat_outlier", 0) == 3 and full.filtered.get("stat_outlier", 0) == 3
    assert ev.filtered["split_filtered"] == n_total - n_eval
    # 留下的行全部来自 evaluation；覆盖 turn 1..16（17 及以后靠最近回合并 fallback）
    assert {b.split for t in ev.turns() for b in ev.index[t]} == {"evaluation"}
    assert ev.turns() == list(range(1, 17))
    assert {b.split for t in full.turns() for b in full.index[t]} == {
        "train", "evaluation", "calibration"}


# ────────────────────────── 引擎小局面 ──────────────────────────


def drive_to_turn(g, target: int) -> None:
    guard = 0
    while not g.is_over() and int(g.turn) < int(target) and guard < 20000:
        for p in range(N_PLAYERS):
            if g.is_over() or int(g.turn) >= int(target):
                break
            if g.needs_action(p):
                g.bot_play(p)
        guard += 1


def injectable_seats(g) -> list:
    """存活且没有 pending 选择的座位（只有它们能作为注入目标）。"""
    out = []
    for s in range(N_PLAYERS):
        pj = json.loads(g.player_json(int(s)))
        if pj.get("alive") and not pj.get("pending"):
            out.append(int(s))
    return out


def seat_board(g, seat: int) -> list:
    pj = json.loads(g.player_json(int(seat)))
    return [(int(m["card"]), int(m["atk"]), int(m["hp"])) for m in (pj.get("board") or [])]


def detail_row(turn: int, minions, split: str = "evaluation") -> dict:
    """带 ``board_detail`` 的准完整行（full 档可注入）。"""
    return {"turn": int(turn), "strength": sum(a + h for _c, a, h in minions),
            "board": [[c, a, h] for c, a, h in minions],
            "board_detail": [{"card": c, "atk": a, "hp": h, "golden": False, "kw": 0,
                              "bonus_kw": 0, "shield_max": 1, "position": i + 1}
                             for i, (c, a, h) in enumerate(minions)],
            "hand": [], "hand_available": True, "tier": 2, "hero": 371,
            "source": "human_obs_quasi_full", "game_id": "g-scale", "split": split,
            "schema": "hsbg.human_state_quasi_full", "schema_version": 1}


def one_row_pool(tmp_path: Path, turn: int, minions, **kw) -> "HB.HumanBoardPool":
    """该回合只有一行的池：每个注入座位采样到的都是同一行（逼出视图缓存的身材问题）。"""
    path = tmp_path / "one.jsonl"
    path.write_text(json.dumps(detail_row(turn, minions)) + "\n", encoding="utf-8")
    return HB.HumanBoardPool(str(path), **kw)


def game_at(turn: int, seed: int = 772000):
    g = hsbg_engine.Game(seed=seed)
    drive_to_turn(g, turn)
    assert int(g.turn) == turn, g.turn
    return g


def _cap_env(monkeypatch, tmp_path: Path, p90: dict):
    """打开 legacy 封顶（环境变量），表路径每个测试唯一以绕开模块级缓存。"""
    path = tmp_path / f"cap_{next(_counter)}.json"
    path.write_text(json.dumps({"p90": {str(k): v for k, v in p90.items()}}), encoding="utf-8")
    monkeypatch.setenv("HSBRSIM_HUMAN_BOARD_CAP_JSON", str(path))
    monkeypatch.setenv("HSBRSIM_HUMAN_BOARD_CAP_FACTOR", "1.15")
    monkeypatch.setenv("HSBRSIM_HUMAN_BOARD_CAP_FLOOR", "5.0")


_counter = itertools.count()


def _no_cap_env(monkeypatch):
    for k in ("HSBRSIM_HUMAN_BOARD_CAP_JSON", "HSBRSIM_HUMAN_BOARD_CAP_FACTOR",
              "HSBRSIM_HUMAN_BOARD_CAP_FLOOR"):
        monkeypatch.delenv(k, raising=False)


def _legacy_reference(g, pool, turn: int, seat: int, *, fid: str, fast: bool, rng_seed: int = 0):
    """改动前（HEAD）``inject_turn`` 对单个座位的路径，逐行照抄，作为回归对照。

    ``seats=[seat]`` 不消耗 RNG、``p=1.0`` 不掷骰，所以唯一的 RNG 消费点是采样那一次。
    """
    payload = None
    if fid == "board":
        board = pool.sample(turn, rng=random.Random(rng_seed))
    else:
        payload = pool.sample_payload(turn, rng=random.Random(rng_seed))
        board = payload.get("board_flat") or []
    HB._cap_human_board(board, payload if fid != "board" else None, int(turn))
    tier = int(HB.turn_tier(int(turn)))
    if fid != "board" and bool(payload.get("has_detail", False)):
        from hsbg.az.train.human_obs_full import inject_quasi_state
        return inject_quasi_state(g, seat, payload, fid, reset_ended=True,
                                  tier_fn=HB.turn_tier, fast=bool(fast))
    return g.inject_board(seat, [list(x) for x in board], tier)


MINIONS = [(CARD_A, 7, 8), (CARD_B, 2, 3), (CARD_A, 1, 1)]           # 强度 22


@pytest.mark.parametrize("fid", ["board", "full"])
@pytest.mark.parametrize("fast", [False, True])
@pytest.mark.parametrize("cap_on", [False, True])
def test_legacy_path_is_bit_identical_to_pre_change(tmp_path: Path, monkeypatch, fid, fast, cap_on):
    """``strength_table=None``：注入后的 state_json 与改动前逐字节相同（RNG / 状态都一样）。"""
    if cap_on:
        _cap_env(monkeypatch, tmp_path, {4: 12.0})          # cap = 13.8 < 22 -> 真的缩
    else:
        _no_cap_env(monkeypatch)
    pool = one_row_pool(tmp_path, 4, MINIONS)
    base = game_at(4)
    seats = [s for s in injectable_seats(base) if s != 0]
    assert seats, "turn 4 应有可注入座位"
    seat = seats[0]
    ref = base.copy()
    got = base.copy()
    r_ref = _legacy_reference(ref, pool, 4, seat, fid=fid, fast=fast)
    st = HB.inject_turn(got, pool, 4, seats=[seat], p=1.0, rng=random.Random(0), learner_seat=0,
                        fidelity=fid, fast_inject=fast)
    assert st.applied == 1 and st.scale_mode == ("cap" if cap_on else ""), st.to_meta()
    assert bool(r_ref.get("applied")) is True, r_ref
    assert got.state_json() == ref.state_json()
    if cap_on:
        # 封顶真的发生了（诊断不再丢弃）：13.8 / 22 -> 逐项取整后 14
        assert st.scale_count == 1 and st.cap_evaluated == 1
        assert seat_board(got, seat) != MINIONS
        assert sum(a + h for _c, a, h in seat_board(got, seat)) == sum(
            a + h for _c, a, h in seat_board(ref, seat))
    else:
        assert st.scale_count == 0 and st.cap_evaluated == 0
        assert seat_board(got, seat) == MINIONS


def test_legacy_path_same_game_wide_injection(tmp_path: Path, monkeypatch):
    """整局口径：每回合 5 席 p0.9 随机注入（封顶开），legacy 路径的终局状态与改动前逐字节相同。"""
    _cap_env(monkeypatch, tmp_path, {t: 3.0 * t for t in range(1, 25)})
    rows = [detail_row(t, [(CARD_A, 2 + t, 3 + t), (CARD_B, 1 + t // 2, 2)]) for t in range(1, 12)]
    path = tmp_path / "lib.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    pool = HB.HumanBoardPool(str(path), sample="p75")
    seed = 774000

    def run(inject: bool, use_legacy_reference: bool) -> tuple:
        g = hsbg_engine.Game(seed=seed)
        rng = random.Random(seed * 1000003 + 17)
        turn = int(g.turn)
        st = HB.HumanBoardStats()
        guard = 0
        while not g.is_over() and guard < 200000:
            guard += 1
            if int(g.turn) != turn:
                turn = int(g.turn)
                if inject and turn >= 1:
                    if use_legacy_reference:
                        # 改动前的随机座位 + 掷骰 + 采样 + 封顶 + 注入（逐行照抄）
                        seats = HB.random_seats(5, rng, 8, 0)
                        for s in seats:
                            if rng.random() >= 0.9:
                                continue
                            payload = pool.sample_payload(turn, rng=rng)
                            board = payload.get("board_flat") or []
                            if not board:
                                continue
                            HB._cap_human_board(board, payload, turn)
                            from hsbg.az.train.human_obs_full import inject_quasi_state
                            inject_quasi_state(g, s, payload, "full", reset_ended=True,
                                               tier_fn=HB.turn_tier, fast=False)
                    else:
                        HB.inject_turn(g, pool, turn, seats_count=5, p=0.9, rng=rng,
                                       learner_seat=0, stats=st, fidelity="full")
            acted = False
            for p in range(N_PLAYERS):
                if g.needs_action(p):
                    g.bot_play(p)
                    acted = True
            if not acted:
                break
        return g, st

    g_ref, _ = run(True, True)
    g_new, st = run(True, False)
    assert st.applied > 10, st.to_meta()
    assert st.scale_mode == "cap" and st.scale_count > 0
    assert g_new.state_json() == g_ref.state_json()
    assert g_new.is_over()


@pytest.mark.parametrize("fid", ["full", "board"])
def test_strength_mode_fast_equals_reference_byte_for_byte(tmp_path: Path, monkeypatch, fid):
    """目标强度模式下：fast 注入路径与参考路径注入后的 state_json 逐字节相同。

    池里该回合只有一行，4 个座位按乘数 1 / 2 / 0.5 / 3 缩放成不同身材——视图缓存若只按
    fidelity 建键，fast 路径从第二个座位起会用回第一个座位的身材。
    """
    _no_cap_env(monkeypatch)
    pool = one_row_pool(tmp_path, 4, MINIONS)
    base = game_at(4)
    seats = [s for s in injectable_seats(base) if s != 0][:4]
    assert len(seats) >= 3, seats
    mults = [1.0, 2.0, 0.5, 3.0]
    a = base.copy()
    b = base.copy()
    sa = HB.inject_turn(a, pool, 4, seats=seats, p=1.0, rng=random.Random(0), learner_seat=0,
                        fidelity=fid, fast_inject=False,
                        strength_table={4: 30}, seat_multipliers=mults)
    sb = HB.inject_turn(b, pool, 4, seats=seats, p=1.0, rng=random.Random(0), learner_seat=0,
                        fidelity=fid, fast_inject=True,
                        strength_table={4: 30}, seat_multipliers=mults)
    assert sa.applied == sb.applied == len(seats), (sa.to_meta(), sb.to_meta())
    assert sa.rejected == sb.rejected == 0
    assert a.state_json() == b.state_json()
    # 乘数确实生效：各座位总强度 = 30 × 乘数（同一库行、不同身材）
    got = [sum(x + h for _c, x, h in seat_board(a, s)) for s in seats]
    assert got == [int(30 * m) for m in mults[:len(seats)]], got
    assert sb.to_meta()["human_scale_count"] == len(seats)
    assert sb.scale_nearest_table == 0


def test_strength_mode_fast_equals_reference_same_library_row_repeated(tmp_path: Path, monkeypatch):
    """同一行被反复注入同一座位、每次目标不同：fast 路径不能沿用上一次的身材。"""
    _no_cap_env(monkeypatch)
    pool = one_row_pool(tmp_path, 4, MINIONS)
    base = game_at(4)
    seat = [s for s in injectable_seats(base) if s != 0][0]
    a = base.copy()
    b = base.copy()
    for tgt in (22, 50, 9, 22, 77):
        sa = HB.inject_turn(a, pool, 4, seats=[seat], p=1.0, rng=random.Random(0), learner_seat=0,
                            fidelity="full", fast_inject=False, strength_table={4: tgt})
        sb = HB.inject_turn(b, pool, 4, seats=[seat], p=1.0, rng=random.Random(0), learner_seat=0,
                            fidelity="full", fast_inject=True, strength_table={4: tgt})
        assert sa.applied == sb.applied == 1
        assert a.state_json() == b.state_json(), tgt
        assert sum(x + h for _c, x, h in seat_board(a, seat)) == tgt


def test_strength_mode_hits_target_and_records_stats(tmp_path: Path, monkeypatch):
    """目标 = 表值 × factor（四舍五入后精确命中）；目标过低落到下限；诊断写进统计。"""
    _no_cap_env(monkeypatch)
    pool = one_row_pool(tmp_path, 4, MINIONS)              # 强度 22，下限之和 6
    base = game_at(4)
    seats = [s for s in injectable_seats(base) if s != 0]
    seat = seats[0]
    # (表值, factor, 期望的 after, 记录的 target, floored)
    for table, factor, want, want_tgt, floored in (({4: 60}, 1.0, 60, 60, 0),
                                                   ({4: 20}, 1.5, 30, 30, 0),
                                                   ({4: 2.5}, 1.0, 6, 3, 1)):
        g = base.copy()
        st = HB.inject_turn(g, pool, 4, seats=[seat], p=1.0, rng=random.Random(0), learner_seat=0,
                            fidelity="full", strength_table=table, strength_factor=factor)
        assert st.applied == 1 and st.scale_mode == "strength", st.to_meta()
        assert sum(x + h for _c, x, h in seat_board(g, seat)) == want
        assert st.scale_count == 1 and st.scale_floored == floored
        meta = st.to_meta()
        assert meta["human_scale_mode"] == "strength"
        assert meta["human_scale_count"] == 1 and meta["human_scale_floored"] == floored
        sm = st.to_scale_meta()
        assert sm["human_scale_by_turn"]["4"] == [[22, want_tgt, want, floored]]
        assert "human_scale_by_turn" not in meta          # 逐回合事件不进 meta（训练 history 不落盘）
    # legacy 封顶环境变量还在时，目标强度模式也不调用 _cap_human_board
    _cap_env(monkeypatch, tmp_path, {4: 1.0})
    g = base.copy()
    st = HB.inject_turn(g, pool, 4, seats=[seat], p=1.0, rng=random.Random(0), learner_seat=0,
                        fidelity="full", strength_table={4: 44})
    assert st.scale_mode == "strength" and st.cap_evaluated == 0
    assert sum(x + h for _c, x, h in seat_board(g, seat)) == 44


def test_seat_multipliers_cycle_by_seat_position(tmp_path: Path, monkeypatch):
    """座位乘数按座位在本轮抽取名单里的序号循环取（全部注入时）。"""
    _no_cap_env(monkeypatch)
    pool = one_row_pool(tmp_path, 4, MINIONS)
    base = game_at(4)
    seats = [s for s in injectable_seats(base) if s != 0]
    assert len(seats) >= 3, seats
    g = base.copy()
    st = HB.inject_turn(g, pool, 4, seats=seats, p=1.0, rng=random.Random(0), learner_seat=0,
                        fidelity="board", strength_table={4: 10}, seat_multipliers=[1.0, 2.0])
    assert st.applied == len(seats)
    ev = st.to_scale_meta()["human_scale_by_turn"]["4"]
    assert [e[1] for e in ev] == [[10, 20][i % 2] for i in range(len(seats))]
    assert [sum(x + h for _c, x, h in seat_board(g, s)) for s in seats] == [e[2] for e in ev]
    # 没给乘数 = 全部 1.0
    g2 = base.copy()
    st2 = HB.inject_turn(g2, pool, 4, seats=seats, p=1.0, rng=random.Random(0), learner_seat=0,
                         fidelity="board", strength_table={4: 10})
    assert [e[1] for e in st2.to_scale_meta()["human_scale_by_turn"]["4"]] == [10] * len(seats)
    for bad in ([-1.0], [float("nan")]):
        with pytest.raises(ValueError):
            HB.inject_turn(base.copy(), pool, 4, seats=seats[:1], p=1.0, rng=random.Random(0),
                           strength_table={4: 10}, seat_multipliers=bad)
    # 只给了乘数、没给表：乘数不起作用（走 legacy 路径，不报错）
    g3 = base.copy()
    st3 = HB.inject_turn(g3, pool, 4, seats=seats[:1], p=1.0, rng=random.Random(0),
                         fidelity="board", seat_multipliers=[3.0])
    assert st3.applied == 1 and st3.scale_mode != "strength"


class _ScriptedRoll:
    """掷骰用的 ``random()`` 按脚本返回，其余调用（采样用的 ``randrange``）交给内置的 Random。"""

    def __init__(self, rolls):
        self._r = random.Random(0)
        self._rolls = [float(x) for x in rolls]

    def random(self):
        return self._rolls.pop(0) if self._rolls else 0.0

    def __getattr__(self, name):
        return getattr(self._r, name)


def test_seat_multipliers_do_not_shift_when_a_seat_is_skipped(tmp_path: Path, monkeypatch):
    """没被注入的座位不挤占后面座位的乘数。

    4 个座位、乘数 1 / 2 / 0.5 / 3、表值 10。第 1 个座位这一轮没被注入（掷骰没过，或采样失败）时，
    后面 3 个座位的目标仍是 20 / 5 / 30。若乘数按「实际注入的先后」取，它们会变成 10 / 20 / 5——
    p=0.9 时排在高倍数那一档的对手就会系统性地少出现。
    """
    _no_cap_env(monkeypatch)
    pool = one_row_pool(tmp_path, 4, MINIONS)
    base = game_at(4)
    seats = [s for s in injectable_seats(base) if s != 0][:4]
    assert len(seats) == 4, seats
    mults = [1.0, 2.0, 0.5, 3.0]
    # (a) 第 1 个座位掷骰没过（p=0.8）
    g = base.copy()
    st = HB.inject_turn(g, pool, 4, seats=seats, p=0.8, rng=_ScriptedRoll([0.99]), learner_seat=0,
                        fidelity="board", strength_table={4: 10}, seat_multipliers=mults)
    assert st.applied == 3
    ev = st.to_scale_meta()["human_scale_by_turn"]["4"]
    assert [e[1] for e in ev] == [20, 5, 30], ev          # 目标 = 10 × 乘数 [2, 0.5, 3]
    assert [e[2] for e in ev] == [20, 6, 30], ev          # 5 低于下限之和 6，落到下限（floored）
    assert [sum(x + h for _c, x, h in seat_board(g, s)) for s in seats[1:]] == [20, 6, 30]

    # (b) 第 1 个座位采样失败（引擎异常 -> 该座位保持原状）
    class _FailFirst:
        def __init__(self, inner):
            self._inner = inner
            self.calls = 0

        def sample(self, turn, rng=None, mode=None):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("boom")
            return self._inner.sample(turn, rng=rng, mode=mode)

        def __getattr__(self, name):
            return getattr(self._inner, name)

    g2 = base.copy()
    st2 = HB.inject_turn(g2, _FailFirst(pool), 4, seats=seats, p=1.0, rng=random.Random(0),
                         learner_seat=0, fidelity="board", strength_table={4: 10},
                         seat_multipliers=mults)
    assert st2.applied == 3 and st2.errors == 1
    assert [e[1] for e in st2.to_scale_meta()["human_scale_by_turn"]["4"]] == [20, 5, 30]
    with pytest.raises(ValueError):
        HB.inject_turn(base.copy(), pool, 4, seats=seats[:1], p=1.0, rng=random.Random(0),
                       strength_table={4: 10}, strength_factor=-1.0)
    with pytest.raises(ValueError):
        HB.inject_turn(base.copy(), pool, 4, seats=seats[:1], p=1.0, rng=random.Random(0),
                       strength_table={"4": -3})
    with pytest.raises(ValueError):
        HB.inject_turn(base.copy(), pool, 4, seats=seats[:1], p=1.0, rng=random.Random(0),
                       strength_table=[(4, 10.0)])


def test_strength_table_missing_turn_falls_back_to_nearest(tmp_path: Path, monkeypatch):
    """表里没有该回合：退化到最近回合（差值相同取较小者），并计 scale_nearest_table。"""
    _no_cap_env(monkeypatch)
    pool = one_row_pool(tmp_path, 4, MINIONS)
    base = game_at(4)
    seat = [s for s in injectable_seats(base) if s != 0][0]
    g = base.copy()
    st = HB.inject_turn(g, pool, 4, seats=[seat], p=1.0, rng=random.Random(0), learner_seat=0,
                        fidelity="board", strength_table={"2": 44, "6": 88, "1": 4})
    assert st.scale_nearest_table == 1
    assert sum(x + h for _c, x, h in seat_board(g, seat)) == 44     # |4-2| == |4-6| -> 取 2
    assert HB._strength_table_value({3: 1.0, 10: 2.0}, 12) == (2.0, True)
    assert HB._strength_table_value({3: 1.0, 10: 2.0}, 10) == (2.0, False)
    with pytest.raises(ValueError):
        HB._strength_table_value({}, 4)


def test_stats_add_merges_scaling_diagnostics():
    a = HB.HumanBoardStats()
    a.record_scale(3, {"before": 20, "target": 40, "after": 40, "floored": False})
    a.record_scale(3, {"before": 9, "target": 2, "after": 6, "floored": True})
    b = HB.HumanBoardStats()
    b.record_cap(5, {"before": 30.0, "cap": 12.0, "after": 12.0, "scale": 0.4})
    b.record_cap(5, {"before": 3.0, "cap": 5.0, "after": 3.0, "scale": 1.0})   # 未缩放
    m = HB.HumanBoardStats()
    m.add(a)
    m.add(b)
    assert (m.scale_count, m.scale_changed, m.scale_floored, m.cap_evaluated) == (3, 3, 1, 2)
    assert m.scale_mode == "cap"                    # 最后一个带模式的来源
    assert m.to_scale_meta()["human_scale_by_turn"] == {
        "3": [[20, 40, 40, 0], [9, 2, 6, 1]], "5": [[30, 12.0, 12]]}
    meta = m.to_meta()
    for k in ("human_scale_mode", "human_scale_count", "human_scale_changed",
              "human_scale_floored", "human_scale_nearest_table", "human_cap_evaluated"):
        assert not k.startswith("human_board_"), k          # 不会被按前缀求和进 human_board 段
        assert isinstance(meta[k], (int, str))
    assert meta["human_scale_count"] == 3 and meta["human_cap_evaluated"] == 2
