"""``scripts/priv_critic_offline.py``（特权 critic 的离线检验）与 ``scripts/collect_priv_log.py`` 的单测：
CPU、小规模合成数据。

覆盖：
1. 按局划分不泄漏：同一局的决策只落在一侧、两侧局号不相交、比例约 80/20、带 seed 可复现；
2. 按局充分统计量与直接计算逐项相等（全体与各回合桶、含重采样权重）；
3. 三个 critic（(a) 仅观测、(b) 观测+特权、(c) 观测+DeepSets）都能在小合成数据上过拟合；
4. ``run_split`` 端到端（训练、指标、按局 bootstrap、判据汇总、Markdown）在小数据上跑通，
   bootstrap 区间把点估计包在里面；
5. 采集脚本：基线 args 用训练入口自己的 argparse 解析、``CollectConfig`` 与基线逐字段同源、
   特权局的选取、分片读取（行号偏移、排序、一致性校验）与数据集构建。
"""

from __future__ import annotations

import json
import os

import numpy as np
import pytest

from hsbg.env import obs_std as O  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _torch():
    return pytest.importorskip("torch")


# ── 1. 按局划分 ───────────────────────────────────────────────────────────
def test_split_by_games_keeps_each_game_on_one_side():
    from scripts.priv_critic_offline import split_by_games

    rng = np.random.default_rng(0)
    game = np.repeat(np.arange(300), rng.integers(20, 400, 300))       # 每局 20–400 个决策
    game = game[rng.permutation(game.size)]                              # 顺序打乱
    sp = split_by_games(game, valid_frac=0.2, seed=3)
    tr, va = set(sp["train_games"].tolist()), set(sp["valid_games"].tolist())
    assert not (tr & va), "训练与验证的局号必须不相交"
    assert tr | va == set(np.unique(game).tolist()), "两侧合起来必须覆盖全部局"
    assert abs(len(va) - 0.2 * 300) <= 1
    # 一局的所有决策只落在一侧
    for g in list(tr)[:20] + list(va)[:20]:
        assert (g in tr) != (g in va)
    # 同 seed 可复现，不同 seed 不同
    assert np.array_equal(split_by_games(game, seed=3)["valid_games"], sp["valid_games"])
    assert not np.array_equal(split_by_games(game, seed=4)["valid_games"], sp["valid_games"])
    assert np.all(np.diff(sp["valid_games"]) > 0) and np.all(np.diff(sp["train_games"]) > 0)
    with pytest.raises(ValueError):
        split_by_games(np.zeros(3, dtype=np.int64))


# ── 2. 充分统计量 ─────────────────────────────────────────────────────────
def test_suff_stats_match_direct_evaluation_with_and_without_weights():
    from scripts.priv_critic_offline import SuffStats, evaluate_arrays, utility_from_ranks

    rng = np.random.default_rng(1)
    n, g = 4000, 37
    game_row = rng.integers(0, g, n)
    turns = rng.integers(0, 21, n)
    ranks = rng.integers(1, 9, n)
    u = utility_from_ranks(ranks)
    v = u + rng.normal(0, 0.3, n)
    ce = rng.random(n) * 2
    st = SuffStats(ce, u, v, turns, game_row, g)
    direct = evaluate_arrays(ce, u, u - v, turns)
    full = st.eval(None)
    for k in direct:
        assert direct[k]["n"] > 0
        assert full[k]["ce"] == pytest.approx(direct[k]["ce"], rel=1e-9, abs=1e-12)
        assert full[k]["resid_ratio"] == pytest.approx(direct[k]["resid_ratio"], rel=1e-9)
    # 重采样：按局的重数展开成样本下标后与直接计算一致
    w = rng.integers(0, 4, g).astype(np.float64)
    idx = np.concatenate([np.flatnonzero(game_row == i) for i in range(g) for _ in range(int(w[i]))])
    res = st.eval(w)
    direct_b = evaluate_arrays(ce[idx], u[idx], (u - v)[idx], turns[idx])
    for k in direct_b:
        assert res[k]["ce"] == pytest.approx(direct_b[k]["ce"], rel=1e-9, abs=1e-12)
        assert res[k]["resid_ratio"] == pytest.approx(direct_b[k]["resid_ratio"], rel=1e-9)
    # 完美预测 → 残差比 0；常数预测 → 残差比 1
    assert SuffStats(ce, u, u.copy(), turns, game_row, g).eval(None)["all"]["resid_ratio"] == pytest.approx(0, abs=1e-12)
    assert SuffStats(ce, u, np.zeros(n), turns, game_row, g).eval(None)["all"]["resid_ratio"] == pytest.approx(1.0)


# ── 3. 三个 critic 的过拟合 ──────────────────────────────────────────────
def _synthetic_dataset(n: int = 160, games: int = 16, seed: int = 0) -> dict:
    from hsbg.env import obs_std as O
    from scripts.priv_critic_offline import utility_from_ranks

    rng = np.random.default_rng(seed)
    d_obs, d_priv = 12, 10
    ranks = rng.integers(1, 9, n).astype(np.int64)                 # 随机标签：纯记忆
    minions = np.zeros((n, O.N_OPP, O.N_BOARD, O.MINION_F), dtype=np.float32)
    hands = np.zeros((n, O.N_OPP, O.N_HAND, O.ITEM_F), dtype=np.float32)
    mpresent = np.zeros((n, O.N_OPP, O.N_BOARD), dtype=bool)
    hpresent = np.zeros((n, O.N_OPP, O.N_HAND), dtype=bool)
    for i in range(n):
        k = i % O.N_OPP
        minions[i, k, 0] = rng.random(O.MINION_F).astype(np.float32)
        mpresent[i, k, 0] = True
        hands[i, k, 0] = rng.random(O.ITEM_F).astype(np.float32)
        hpresent[i, k, 0] = True
    game = np.repeat(np.arange(games), n // games)
    return {"n": n, "game": game.astype(np.int64), "ranks": ranks,
            "turn": rng.integers(0, 21, n), "u": utility_from_ranks(ranks),
            "obs": rng.normal(size=(n, d_obs)).astype(np.float32),
            "priv": rng.normal(size=(n, d_priv)).astype(np.float32),
            "minions": minions, "mpresent": mpresent, "hands": hands, "hpresent": hpresent}


@pytest.mark.parametrize("name", ["a_obs", "b_obs_priv", "c_obs_deepsets"])
def test_each_critic_overfits_small_synthetic_data(name):
    _torch()
    from scripts.priv_critic_offline import _critic_log_probs

    d = _synthetic_dataset()
    tr = np.arange(d["n"])
    torch = __import__("torch")
    torch.manual_seed(0)
    kw = dict(hidden=64, layers=2, max_epochs=200, patience=200, lr=3e-3, batch=64)
    lp, info = _critic_log_probs(name, d, tr, tr[: d["n"] // 4], device="cpu", seed=0, **kw)
    ce = -lp[np.arange(d["n"]), d["ranks"] - 1].mean()
    assert lp.shape == (d["n"], 8) and np.isfinite(lp).all()
    assert abs(float(np.exp(lp).sum(axis=1).mean()) - 1.0) < 1e-4
    assert ce < 0.25, (name, float(ce), info)          # 随机标签的 CE 起点 = ln 8 ≈ 2.08


def test_deepsets_is_permutation_invariant_over_slots_and_opponents():
    torch = _torch()
    from hsbg.env import obs_std as O
    from scripts.priv_critic_offline import DeepSetsCritic

    torch.manual_seed(0)
    model = DeepSetsCritic(12, hidden=32, layers=2, enc=16).eval()
    rng = np.random.default_rng(0)
    n = 4
    xa = torch.randn(n, 12)
    minions = torch.from_numpy(rng.random((n, O.N_OPP, O.N_BOARD, O.MINION_F)).astype(np.float32))
    hands = torch.from_numpy(rng.random((n, O.N_OPP, O.N_HAND, O.ITEM_F)).astype(np.float32))
    mp = torch.ones(n, O.N_OPP, O.N_BOARD, dtype=torch.bool)
    hp = torch.ones(n, O.N_OPP, O.N_HAND, dtype=torch.bool)
    with torch.no_grad():
        base = model(xa, minions, mp, hands, hp)
        pm = torch.from_numpy(rng.permutation(O.N_BOARD)).long()
        pp = torch.from_numpy(rng.permutation(O.N_OPP)).long()
        ph = torch.from_numpy(rng.permutation(O.N_HAND)).long()
        moved = model(xa, minions[:, pp][:, :, pm], mp[:, pp][:, :, pm],
                      hands[:, pp][:, :, ph], hp[:, pp][:, :, ph])
    assert torch.allclose(base, moved, atol=1e-4)


# ── 4. run_split 端到端 ───────────────────────────────────────────────────
def test_run_split_end_to_end_on_synthetic_data():
    _torch()
    from scripts import priv_critic_offline as PC

    rng = np.random.default_rng(5)
    d = _synthetic_dataset(n=240, games=24, seed=5)
    # 让标签带一点可学的结构：名次随观测第 0 维单调
    d["ranks"] = np.clip(1 + np.argsort(np.argsort(d["obs"][:, 0] + rng.normal(0, 0.5, d["n"]))) * 8 // d["n"],
                         1, 8).astype(np.int64)
    d["u"] = PC.utility_from_ranks(d["ranks"])
    refs = {"const": np.tile(np.log(np.ones(8) / 8)[None, :], (d["n"], 1))}
    kw = dict(hidden=32, layers=2, max_epochs=4, patience=4, lr=1e-2, batch=64)
    rs = PC.run_split(d, seed=0, device="cpu", critics=PC.COMPACT_CRITICS, references=refs, boot=40,
                      train_kw=kw)
    for name in ("a_obs", "b_obs_priv", "c_obs_deepsets", "const"):
        v = rs["critics"][name]["valid"]
        assert v["all"]["n"] == rs["n_valid"] and v["all"]["ce"] > 0
        assert 0 <= v["all"]["resid_ratio"]
        assert v["ge8"]["n"] >= v["ge9"]["n"]          # 回合 ≥ 8 ⊇ 回合 ≥ 9
    assert rs["train_games"] + rs["valid_games"] == 24
    assert rs["n_train"] + rs["n_valid"] == d["n"]
    b = rs["bootstrap"]
    for k in ("b_obs_priv_over_a_obs.all", "c_obs_deepsets_over_a_obs.all",
              "b_obs_priv_minus_a_obs_ce.all", "a_obs.ce.all"):
        assert k in b and b[k]["n"] == 40 and b[k]["ci95"][0] <= b[k]["ci95"][1]
    res = {"per_split": [rs], "summary": PC.summarize({"per_split": [rs], "multi_split": {}})}
    for name in ("b_obs_priv", "c_obs_deepsets"):
        s_ = res["summary"]["per_critic"][name]
        assert s_["verdict_all"] in ("pass", "fail", "unclear", "n/a")
        assert isinstance(s_["passes_S3"], bool)
    assert PC._verdict(0.5, [0.4, 0.6], 0.85) == "pass"
    assert PC._verdict(0.9, [0.86, 0.95], 0.85) == "fail"
    assert PC._verdict(0.9, [0.8, 0.95], 0.85) == "unclear"
    assert PC._verdict(-0.1, [-0.2, -0.06], -0.05) == "pass"        # ΔCE：区间上端 ≤ −0.05
    assert PC._verdict(-0.02, [-0.1, 0.04], -0.05) == "unclear"
    assert PC._verdict(0.01, [-0.01, 0.03], -0.05) == "fail"
    assert PC._verdict(None, None, 0.85) == "n/a"


# ── 5. 采集脚本 ───────────────────────────────────────────────────────────
def test_priv_game_indices_are_spread_and_unique():
    from scripts.collect_priv_log import priv_game_indices

    s = priv_game_indices(1000, 300)
    assert len(s) == 300 and min(s) == 0 and max(s) == 999
    assert priv_game_indices(1000, 0) == set() and len(priv_game_indices(10, 50)) == 10


def test_baseline_collect_config_comes_from_the_entry_own_argparse():
    pytest.importorskip("hsbg_engine")          # 训练入口 import 时需要引擎
    from scripts.collect_priv_log import (build_collect_cfg, capture_baseline_args,
                                          collect_config_keywords, world_summary)
    from hsbg.az.train.ppo import CollectConfig

    manifest = os.path.join(ROOT, "data", "baseline_sota.json")
    kws = collect_config_keywords()
    assert {"frozen_opponent", "human_boards", "human_board_p", "fast_act", "games"} <= set(kws)
    assert kws.index("games") == 0
    args = capture_baseline_args(manifest, ["--pipeline", "0", "--checkpoint", "x.pt"])
    assert int(args["pipeline"]) == 0 and args["checkpoint"] == "x.pt"       # 追加的参数生效
    assert int(args["frozen_seats"]) == 2 and int(args["human_board_seats"]) == 5
    cfg = build_collect_cfg(args, games=1, seed=123, game_id_offset=7)
    c = CollectConfig(**cfg)
    assert c.games == 1 and c.seed == 123 and c.game_id_offset == 7
    assert c.opponent == "bot" and c.behavior == "net" and c.fast_act is True
    assert c.move_guard is False and c.max_actions_per_turn == 40
    assert c.frozen_seats == 2 and c.human_board_p == pytest.approx(0.9)
    assert c.human_board_sample == "p75" and c.human_board_fidelity == "full"
    assert c.human_board_fast_inject is True and c.human_board_set_tier is True
    assert float(c.shaping_coef) == 0.0 and c.forced_upgrade is False
    assert c.curriculum_gold_mult == 1.0 and c.seq_aux is False
    # 没被 _collect_for 传的字段保持 dataclass 默认
    assert c.temperature == CollectConfig().temperature and c.learner_seat == 0
    w = world_summary(cfg, args, "intended")
    assert w["frozen_mode"] == "intended" and w["frozen_seats"] == 2
    with pytest.raises(NotImplementedError):
        build_collect_cfg({**args, "mirror_p_ramp": "0.1@0,0.2@1"})


def _write_fake_log(out_dir: str, *, n_games: int = 6, per_game: int = 12, seed: int = 0) -> dict:
    """两个分片的小日志：每局 per_game 个决策，其中一半的局带特权观测。"""
    from hsbg.env import obs_std as O

    rng = np.random.default_rng(seed)
    os.makedirs(out_dir, exist_ok=True)
    games_all = []
    feats = rng.random((n_games * per_game, O.OBS_FLOATS)).astype(np.float32) * 0.2
    for shard, gids in enumerate([list(range(0, n_games, 2)), list(range(1, n_games, 2))]):
        rows = np.concatenate([np.arange(g * per_game, (g + 1) * per_game) for g in gids])
        priv_games = [g for g in gids if g % 4 == 0]
        glob = (np.concatenate([np.arange(g * per_game, (g + 1) * per_game) for g in priv_games])
                if priv_games else np.zeros(0, dtype=np.int64))
        prow = np.searchsorted(rows, glob).astype(np.int64)     # 分片内的行号（采集脚本写的就是这种）
        priv = np.isin(rows, glob)
        np.savez_compressed(
            os.path.join(out_dir, f"shard_{shard:02d}.npz"),
            feat=feats[rows].astype(np.float16),
            card=np.zeros((rows.size, O.OBS_CARDS), dtype=np.int16),
            mask=np.ones((rows.size, O.N_ACTIONS), dtype=bool),
            turn=np.tile(np.arange(per_game) % 21, len(gids)).astype(np.int16),
            game=np.repeat(np.asarray(gids, dtype=np.int32), per_game),
            row=np.tile(np.arange(per_game), len(gids)).astype(np.int16),
            logp=np.zeros(rows.size, dtype=np.float32), value=np.zeros(rows.size, dtype=np.float32),
            forced=np.zeros(rows.size, dtype=bool), priv=priv,
            pf=rng.random((prow.size, O.PRIV_FLOATS_REFERENCE)).astype(np.float16) if prow.size else np.zeros((0, O.PRIV_FLOATS_REFERENCE), np.float16),
            pc=np.zeros((prow.size, O.PRIV_CARDS_REFERENCE), dtype=np.int16),
            prow=prow)
        info = {"worker": shard, "done_games": len(gids), "error": None, "decisions": int(rows.size),
                "priv_decisions": int(prow.size), "games": [
                    {"gi": int(g), "seed": 100 + g, "rank": int(1 + g % 8), "decisions": per_game,
                     "steps": 3 * per_game, "truncated": 0, "illegal": 0, "records": per_game,
                     "priv": g in priv_games, "n_priv": per_game if g in priv_games else 0,
                     "valid": True, "seconds": 0.1} for g in gids]}
        with open(os.path.join(out_dir, f"shard_{shard:02d}.json"), "w", encoding="utf-8") as f:
            json.dump(info, f)
        games_all.extend(info["games"])
    return {"games": games_all}


def test_load_shards_merges_priv_rows_and_sorts(tmp_path):
    from scripts.collect_priv_log import load_shards

    info = _write_fake_log(str(tmp_path))
    d = load_shards(str(tmp_path))
    assert d["feat"].shape == (72, O.OBS_FLOATS) and d["feat"].dtype == np.float32
    assert d["pf"].shape == (24, O.PRIV_FLOATS_REFERENCE) and d["prow"].shape == (24,)       # 局 0、4 各 12 个决策
    # 决策按 (game, row) 排序且每局行号连续；特权行号指向带 priv 标记的行，并且每个特权局全覆盖
    order = np.lexsort((d["row"].astype(np.int64), d["game"].astype(np.int64)))
    assert np.array_equal(np.arange(72), order)
    assert d["priv"][d["prow"]].all() and int(d["priv"].sum()) == 24
    assert sorted(set(d["game"][d["prow"]].tolist())) == [0, 4]
    assert len(d["games"]) == 6 and d["invalid_games"] == 0
    assert {g["rank"] for g in info["games"]} == set(range(1, 7))


def test_build_dataset_from_fake_log(tmp_path):
    from scripts.priv_critic_offline import build_dataset
    from hsbg.az.train import priv_features as PF

    _write_fake_log(str(tmp_path))
    d = build_dataset(str(tmp_path), with_priv=True)
    assert d["n"] == 24 and d["n_games"] == 2                     # 只有带特权观测的局（0、4）
    assert d["obs"].shape == (24, len(PF.OBS_COMPACT_NAMES)) and d["priv"].shape == (24, len(PF.PRIV_COMPACT_NAMES))
    assert d["minions"].shape == (24, O.N_OPP, O.N_BOARD, O.MINION_F) and d["hands"].shape == (24, O.N_OPP, O.N_HAND, O.ITEM_F)
    assert np.isfinite(d["obs"]).all() and np.isfinite(d["priv"]).all()
    assert set(d["ranks"].tolist()) == {1, 5}                     # 局 0 → 名次 1，局 4 → 名次 5
    assert np.allclose(d["u"], 1.0 - 2.0 * (d["ranks"] - 1) / 7.0)
    dfull = build_dataset(str(tmp_path), with_priv=False)
    assert "priv" not in dfull and "raw" in dfull             # SOTA 参照的前向要用原始分片


def test_merge_datasets_offsets_game_ids_and_keeps_raw_parts(tmp_path):
    from scripts.priv_critic_offline import _critic_log_probs, build_dataset, merge_datasets

    a = str(tmp_path / "a")
    b = str(tmp_path / "b")
    _write_fake_log(a, n_games=6, seed=1)
    _write_fake_log(b, n_games=6, seed=2)
    da, db = build_dataset(a), build_dataset(b)
    assert set(da["game"].tolist()) == set(db["game"].tolist()) == {0, 4}   # 两份日志的局号撞在一起
    m = merge_datasets([da, db])
    assert m["n"] == da["n"] + db["n"] and m["n_games"] == 4
    assert len(set(m["game"].tolist())) == 4                         # 偏移后不再撞号
    assert np.array_equal(m["obs"][: da["n"]], da["obs"]) and np.array_equal(m["ranks"][da["n"]:], db["ranks"])
    assert [p[0] for p in m["parts"]] == [0, da["n"]]
    assert m["parts"][0][1] is da["raw"]
    assert merge_datasets([da])["n"] == da["n"]
    with pytest.raises(KeyError):
        _critic_log_probs("nope", da, np.arange(da["n"]), np.arange(4), device="cpu", seed=0,
                          hidden=8, layers=1)


def test_ridge_probe_detects_incremental_information():
    """线性探针：目标里只放在特权特征上的那部分，应让 trunk+priv 的验证 R² 明显高于 trunk。"""
    from scripts.priv_critic_offline import linear_probe, render_probe, ridge_r2

    rng = np.random.default_rng(0)
    n = 4000
    games = (np.arange(n) // 20).astype(np.int64)                 # 200 局 × 20 个决策
    trunk = rng.normal(size=(n, 8)).astype(np.float32)
    priv = rng.normal(size=(n, 5)).astype(np.float32)
    hidden = 2.0 * priv[:, 0] + priv[:, 1]                          # 只在特权特征里
    u = 3.0 * trunk[:, 0] + hidden + rng.normal(scale=0.1, size=n)
    d = {"game": games, "trunk": trunk, "priv": priv, "u": u,
         "obs": rng.normal(size=(n, 4)).astype(np.float32)}
    pr = linear_probe(d, np.zeros(n), seed=0)
    r = pr["r2"]["u"]
    assert r["trunk+priv"]["best"] > r["trunk"]["best"] + 0.2
    assert r["obs+priv"]["best"] > r["obs"]["best"] + 0.2
    assert 0.0 < r["trunk"]["best"] < 1.0 and set(pr["r2"]) == {"u", "u_minus_V_sota"}
    md = render_probe(pr)
    assert "trunk+priv" in md and "u_minus_V_sota" in md
    # 没有信息的特征：验证 R² 不会凭空为正
    y = rng.normal(size=n)
    x = rng.normal(size=(n, 6))
    assert ridge_r2(x[:2000], y[:2000], x[2000:], y[2000:], 1e-2) < 0.05
