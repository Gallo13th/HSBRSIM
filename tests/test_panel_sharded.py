"""分片评测（``scripts/eval_panel_sharded.py``）与强度阶梯（``scripts/eval_ladder.py``）的回归测试。

不依赖模型的部分：

- ``shard_ranges``：K 段互不相交、正好铺满 ``[seed_base, seed_base + games)``；
- ``child_env``：清掉继承的 ``HSBG_*`` / ``HSBRSIM_*``，只套 baseline 白名单；``--cap none`` 去掉
  封顶变量；``--engine-dir`` 排在 PYTHONPATH 最前；``CUDA_VISIBLE_DEVICES`` 被拿掉；
- ``paired_compare``：同 seed 配对的 Δrank、bootstrap 区间与上界、预注册判定（通过 / 不通过 /
  样本不足）、seed_base 不同即报错、旧面板（没有 seeds 键）按 seed_base + 下标推断；
- ``L50``：按 log2(level) 线性插值、两端超出范围、不单调、bootstrap；
- 阶梯指标 ``stats_over`` 与 ``quality_monitor.aggregate`` 的定义逐项相同。

依赖模型的部分（有 CUDA 就跑；没有 CUDA 时设 ``AZ_EVAL=1`` 才用 CPU）：2 个分片 × 4 局与
单进程 8 局（``per_game``）逐局名次相同，合并面板与单进程输出同构。
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

S = pytest.importorskip("scripts.eval_panel_sharded",
                        reason="scripts.eval_panel_sharded 不可用")
L = pytest.importorskip("scripts.eval_ladder", reason="scripts.eval_ladder 不可用")
Q = pytest.importorskip("scripts.quality_monitor", reason="scripts.quality_monitor 不可用")

CKPT = ROOT / "runs" / "b15_16m_dynamic_frozen_block2" / "model.pt"
LIB = ROOT / "data" / "real_library" / "library_real_quasi_full.jsonl"


# ────────────────────────── 分片区间 / 环境 ──────────────────────────


@pytest.mark.parametrize("games,k", [(8, 2), (2560, 16), (2560, 64), (7, 16), (1, 4), (33, 5)])
def test_shard_ranges_disjoint_covering_and_sizes(games, k):
    r = S.shard_ranges(520000, games, k)
    assert len(r) == min(k, games)
    assert [n for _s, n in r] == sorted([n for _s, n in r], reverse=True)     # 前面的分片不少拿
    assert max(n for _s, n in r) - min(n for _s, n in r) <= 1
    seeds = [s + i for s, n in r for i in range(n)]
    assert seeds == list(range(520000, 520000 + games))                      # 不重复、不遗漏、有序
    assert r[0][0] == 520000 and r[-1][0] + r[-1][1] == 520000 + games
    with pytest.raises(SystemExit):
        S.shard_ranges(1, 0, 4)


def test_child_env_whitelist_cap_and_engine_dir(monkeypatch):
    from scripts import baseline
    white = {k: v for k, v in (line.split("=", 1) for line in
                               baseline.env_lines(baseline.load_manifest()))}
    assert white["HSBRSIM_HUMAN_BOARD_CAP_JSON"] == "data/b13_model_p90.json"
    # 继承来的脏值：必须全部被清掉 / 覆盖
    monkeypatch.setenv("HSBRSIM_FORCE_UPGRADE", "1")
    monkeypatch.setenv("HSBRSIM_HUMAN_BOARD_CAP_JSON", "/dirty/cap.json")
    monkeypatch.setenv("HSBRSIM_HUMAN_BOARD_CAP_FACTOR", "9")
    monkeypatch.setenv("HSBG_TIER_UPGRADE_DISCOUNT", "5")
    monkeypatch.setenv("HSBRSIM_COMP_PLAN_W", "3")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "5")
    monkeypatch.setenv("PYTHONPATH", "/keep/me")
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    env, w = S.child_env(manifest=str(ROOT / "data" / "baseline_sota.json"), cap="baseline",
                         engine_dir="/eng", threads=3)
    assert w == white
    assert env["HSBRSIM_FORCE_UPGRADE"] == "0" and env["HSBRSIM_COMP_PLAN_W"] == "0"
    assert env["HSBRSIM_HUMAN_BOARD_CAP_JSON"] == "data/b13_model_p90.json"
    assert env["HSBRSIM_HUMAN_BOARD_CAP_FACTOR"] == "1.15"
    assert "HSBG_TIER_UPGRADE_DISCOUNT" not in env and "CUDA_VISIBLE_DEVICES" not in env
    assert all(k in white for k in env if k.startswith(("HSBG_", "HSBRSIM_")))
    assert env["PYTHONPATH"] == os.pathsep.join(["/eng", str(ROOT), "/keep/me"])
    assert env["OMP_NUM_THREADS"] == "3" and env["MKL_NUM_THREADS"] == "3"
    # --cap none：只去掉封顶的三个变量，其余白名单不动
    env2, w2 = S.child_env(manifest=str(ROOT / "data" / "baseline_sota.json"), cap="none",
                           engine_dir="", threads=0)
    assert not any(k.startswith("HSBRSIM_HUMAN_BOARD_CAP_") for k in w2)
    assert {k: v for k, v in w2.items()} == {
        k: v for k, v in white.items() if not k.startswith("HSBRSIM_HUMAN_BOARD_CAP_")}
    assert env2["PYTHONPATH"].startswith(os.path.join(str(ROOT), "rust", "python") + os.pathsep)
    assert "OMP_NUM_THREADS" not in env2


# ────────────────────────── 配对比较 ──────────────────────────


def _holdout_fields(**over):
    """留出集判定面板的口径字段（quality_monitor 输出里的键）；默认值 = D0 面板的口径。"""
    d = {"policy_rng": "per_game", "human_board_split": ["evaluation"],
         "human_board": {"on": True, "seats": 5, "p": 0.9, "sample": "p75", "fidelity": "full"},
         "cap": {"on": True, "json": "data/b13_model_p90.json", "factor": 1.15, "floor": 5.0},
         "strength": {"mode": "none", "level": None, "factor": 1.0, "seat_multipliers": [1.0],
                      "reference_table": None},
         "ban_ids": ["BG36_MagicItem_414"], "move_guard": False,
         "infer_search": {"search_enabled": 0}}
    d.update(over)
    return d


def _panel(seeds, ranks, alive=None, seed_base=520000, with_seeds=True, caliber=None):
    d = {**_holdout_fields(), **(caliber or {}),
         "placements": [int(x) for x in ranks], "seed_base": int(seed_base),
         "policy_rng": "per_game"}
    for k in ("policy_rng",):
        if caliber and k in caliber:
            d[k] = caliber[k]
    if with_seeds:
        d["seeds"] = [int(x) for x in seeds]
    d["alive_turns"] = ([int(x) for x in alive] if alive is not None
                        else [19 if r == 1 else 8 + (r % 8) for r in ranks])
    d["mean_rank"] = float(np.mean(ranks))
    d["top4"] = float(np.mean([r <= 4 for r in ranks]))
    d["win"] = float(np.mean([r == 1 for r in ranks]))
    d["survive_t12_ratio"] = float(np.mean([a >= 12 for a in d["alive_turns"]]))
    return d


def test_paired_compare_identical_panels_give_zero_delta_and_not_pass():
    rng = np.random.default_rng(0)
    seeds = list(range(520000, 520000 + 2560))
    ranks = rng.integers(1, 9, size=2560)
    a = _panel(seeds, ranks)
    c = S.paired_compare(a, _panel(seeds, ranks), bootstrap=10000, seed=1)
    assert c["n_paired"] == 2560 and c["bootstrap"] >= S.MIN_BOOTSTRAP == 10000
    for m in ("rank", "top4", "win", "survive12"):
        assert c["metrics"][m]["delta"] == 0.0 and c["metrics"][m]["ci95"] == [0.0, 0.0]
        assert c["metrics"][m]["upper95"] == 0.0
    # 上界 = 0 不小于 0、点估计 0 > -0.10：不通过
    assert c["verdict"] == "不通过" and c["enough_games"] is True
    assert c["upper_below_zero"] is False and c["point_ok"] is False


def test_paired_compare_detects_improvement_and_insufficient_sample():
    rng = np.random.default_rng(1)
    seeds = list(range(520000, 520000 + 2560))
    ref_r = rng.integers(1, 9, size=2560)
    cand_r = np.clip(ref_r - 2, 1, 8)                      # 每局都好 2 名（夹到 1）
    alive = rng.integers(8, 20, size=2560)                 # 存活回合两边相同 -> Δsurvive12 = 0
    ref = _panel(seeds, ref_r, alive=alive)
    cand = _panel(seeds, cand_r, alive=alive)
    c = S.paired_compare(cand, ref, bootstrap=10000, seed=1)
    assert c["delta_rank"] < 0 and c["delta_rank_ci95"][1] < 0 and c["delta_rank_upper95"] < 0
    assert c["verdict"] == "通过"
    assert c["metrics"]["top4"]["delta"] >= 0 and c["metrics"]["win"]["delta"] >= 0
    assert c["metrics"]["survive12"]["delta"] == pytest.approx(0.0)   # survive12 用的是同一套 alive_turns
    assert c["metrics"]["rank"]["better"] == int((cand_r < ref_r).sum())
    # 局数不够：写「样本不足」，即使 Δ 很好看
    c2 = S.paired_compare(cand, ref, bootstrap=10000, seed=1, min_games=5000)
    assert c2["verdict"] == "样本不足" and "min_games" in c2["reason"]
    # 参照面板总局数不够也算不足
    c3 = S.paired_compare(cand, _panel(seeds[:100], ref_r[:100]), bootstrap=10000, seed=1)
    assert c3["verdict"] == "样本不足" and "参照总局数" in c3["reason"]
    # 确定性：同样的输入两次结果逐位相同
    assert S.paired_compare(cand, ref, bootstrap=10000, seed=1) == c
    txt = S.format_compare(c)
    assert "通过" in txt and "Δrank" in txt and "Δtop4" in txt


def test_paired_compare_refuses_mismatched_calibers():
    """口径不同的两个面板（例如一边是人类盘面、一边全是 bot）：写「不可比」，不给通过 / 不通过。

    2026-11-24 实测：漏传对手参数的「留出集面板」对手全是引擎 bot（名次 1.52），与 D0 配对后
    给出 Δ = −2.99「通过」。这个守卫就是为这种情况加的。
    """
    seeds = list(range(520000, 520000 + 2560))
    ref = _panel(seeds, [4] * 2560)
    bot_only = _panel(seeds, [1] * 2560, caliber={
        "human_board": {"on": False, "seats": 5, "p": 0.9, "sample": "p75", "fidelity": "full"}})
    c = S.paired_compare(bot_only, ref, bootstrap=10000, seed=1)
    assert c["verdict"] == "不可比" and list(c["signature_mismatch"]) == ["human_board_on"]
    assert "metrics" not in c and "n_paired" not in c      # 口径不同：不做配对，直接返回
    txt = S.format_compare(c)
    assert "不可比" in txt and "对手全是引擎 bot" in txt and "Δrank" not in txt
    # 封顶开 / 关、留出集 / 全库、强度 level、搜索、注入前清待定选择：任一项不同都不可比
    for over, key in (({"cap": {"on": False}}, "cap_on"),
                      ({"human_board_split": []}, "human_board_split"),
                      ({"strength": {"mode": "level", "level": 2.0}}, "strength_mode"),
                      ({"infer_search": {"search_enabled": 1}}, "search_enabled"),
                      ({"ban_ids": []}, "ban_ids"),
                      ({"human_board": {"on": True, "seats": 3, "p": 0.9, "sample": "p75",
                                        "fidelity": "full"}}, "human_board_seats"),
                      ({"human_board_resolve_pending": 3}, "human_board_resolve_pending")):
        c = S.paired_compare(_panel(seeds, [3] * 2560, caliber=over), ref, bootstrap=10000, seed=1)
        assert c["verdict"] == "不可比" and key in c["signature_mismatch"], (over, c["reason"])
    # 参考表只比文件名（绝对 / 相对路径不算不同）
    same = _panel(seeds, [4] * 2560, caliber={"strength": {"mode": "level", "level": 1.0,
                                                           "reference_table": "/a/b/data/b13_model_p90.json"}})
    same_ref = _panel(seeds, [4] * 2560, caliber={"strength": {"mode": "level", "level": 1.0,
                                                               "reference_table": "data/b13_model_p90.json"}})
    assert S.paired_compare(same, same_ref, bootstrap=10000, seed=1)["verdict"] == "非判定口径"


def test_paired_compare_same_caliber_but_not_holdout_has_no_verdict():
    """两个同样口径但不是留出集判定面板的面板（比如都是 bot 面板）：数字照常，判定写「非判定口径」。"""
    seeds = list(range(520000, 520000 + 2560))
    bot = {"human_board": {"on": False}, "cap": {"on": False}}
    a = _panel(seeds, [2] * 2560, caliber=bot)
    b = _panel(seeds, [5] * 2560, caliber=bot)
    c = S.paired_compare(a, b, bootstrap=10000, seed=1)
    assert c["delta_rank"] == -3.0 and c["delta_rank_upper95"] < 0 and c["enough_games"] is True
    assert c["verdict"] == "非判定口径" and c["holdout_caliber"] is False
    assert "human_board_on" in c["reason"] and "cap_on" in c["reason"]
    assert "signature_mismatch" not in c
    assert "非判定口径" in S.format_compare(c)


def test_apply_preset_adds_standard_opponents_and_holdout_split(capsys):
    from types import SimpleNamespace
    hold = SimpleNamespace(preset="holdout")
    none = SimpleNamespace(preset="none")
    # 什么都没给：补标准对手参数 + 留出集；已有的参数排在后面（后者覆盖前者）
    out = S.apply_preset(hold, ["--checkpoint", "x.pt", "--move-guard", "1"])
    assert out[:len(S.HOLDOUT_ARGS)] == list(S.HOLDOUT_ARGS)
    assert out[len(S.HOLDOUT_ARGS):] == ["--checkpoint", "x.pt", "--move-guard", "1",
                                         "--human-board-split", "evaluation"]
    assert out.count("--move-guard") == 2 and out.index("--move-guard") < out.index("x.pt")
    assert "预设 holdout" in capsys.readouterr().out
    # 自己给了对手参数：不重复补，只补 split
    out = S.apply_preset(hold, ["--human-boards", "lib.jsonl", "--human-board-seats", "3",
                               "--human-board-level", "2"])
    assert out == ["--human-boards", "lib.jsonl", "--human-board-seats", "3",
                   "--human-board-level", "2", "--human-board-split", "evaluation"]
    out = S.apply_preset(hold, ["--human-boards", "lib.jsonl", "--human-board-split", "train"])
    assert out == ["--human-boards", "lib.jsonl", "--human-board-split", "train"]
    # --preset none：什么都不补，没有对手参数时警告
    capsys.readouterr()
    assert S.apply_preset(none, ["--checkpoint", "x.pt"]) == ["--checkpoint", "x.pt"]
    assert "对手全是引擎 bot" in capsys.readouterr().out
    assert S.apply_preset(none, ["--human-boards", "lib.jsonl"]) == ["--human-boards", "lib.jsonl"]
    assert S.apply_preset(SimpleNamespace(), ["--checkpoint", "x.pt"])[:2] == list(S.HOLDOUT_ARGS[:2])


def test_paired_compare_pairs_by_seed_value_not_by_position():
    rng = np.random.default_rng(2)
    seeds = list(range(520000, 520000 + 300))
    ranks = rng.integers(1, 9, size=300)
    a = _panel(seeds, ranks)
    # 候选的行顺序打乱：按 seed 配对后 Δ 仍然全 0
    perm = rng.permutation(300)
    b = _panel([seeds[i] for i in perm], ranks[perm])
    c = S.paired_compare(b, a, bootstrap=10000, seed=1, min_games=100)
    assert c["n_paired"] == 300 and c["delta_rank"] == 0.0 and c["verdict"] == "不通过"


def test_paired_compare_requires_same_seed_base_and_overlapping_ranges():
    seeds = list(range(520000, 520000 + 64))
    a = _panel(seeds, [2] * 64)
    with pytest.raises(SystemExit, match="seed_base 相同"):
        S.paired_compare(a, _panel(seeds, [3] * 64, seed_base=522560), bootstrap=10000)
    c = S.paired_compare(a, _panel(seeds[:10], [3] * 10), bootstrap=10000, min_games=2560)
    assert c["n_paired"] == 10 and c["verdict"] == "样本不足"
    c = S.paired_compare(a, _panel(list(range(530000, 530064)), [3] * 64, seed_base=520000),
                         bootstrap=10000)
    assert c["n_paired"] == 0 and c["verdict"] == "样本不足" and "没有重叠" in c["reason"]
    # 旧面板（没有 seeds 键）：按 seed_base + 下标推断，并标注
    old = _panel(seeds, [3] * 64, with_seeds=False)
    c = S.paired_compare(a, old, bootstrap=10000, min_games=10)
    assert c["n_paired"] == 64 and c["delta_rank"] == -1.0
    assert c["reference"]["seeds_inferred"] is True and c["candidate"]["seeds_inferred"] is False
    # 参照面板没有 alive_turns：survive12 那一行是 None，其它照常
    old2 = dict(old)
    old2.pop("alive_turns")
    c = S.paired_compare(a, old2, bootstrap=10000, min_games=10)
    assert c["metrics"]["survive12"] is None and c["metrics"]["rank"]["delta"] == -1.0


# ────────────────────────── L50 / 阶梯指标 ──────────────────────────


LEVELS = [0.5, 1.0, 2.0, 4.0]


def test_l50_linear_interpolation_in_log2():
    # mean_rank 在 level 1 与 2 之间从 4.0 升到 5.0：4.5 正好在 log2 = 0.5
    r = L.l50_from_means(LEVELS, [3.5, 4.0, 5.0, 6.0], 4.5)
    assert r["status"] == "ok" and r["level"] == pytest.approx(2 ** 0.5) and r["log2"] == pytest.approx(0.5)
    assert r["bracket"] == [1.0, 2.0] and r["monotone"] is True
    txt = L.l50_text({**r, "ci95": [1.3, 1.45]}, LEVELS)
    assert txt == "L50 = 1.41（log2 = +0.500，在 1 与 2 之间；bootstrap 95% 区间 1.3–1.45）", txt
    assert L.l50_text(dict(r), LEVELS) == "L50 = 1.41（log2 = +0.500，在 1 与 2 之间）"
    # 端点恰好命中
    assert L.l50_from_means(LEVELS, [3.0, 4.5, 5.0, 6.0], 4.5)["level"] == pytest.approx(1.0)
    # 顺序打乱也能排好
    assert L.l50_from_means([4.0, 0.5, 2.0, 1.0], [6.0, 3.5, 5.0, 4.0], 4.5)["level"] == \
        pytest.approx(2 ** 0.5)
    # 水平线段（两个 level 的 mean_rank 相同且跨过目标）不会除零
    r = L.l50_from_means(LEVELS, [4.0, 4.4, 4.6, 4.6], 4.5)
    assert r["status"] == "ok" and 1.0 <= r["level"] <= 2.0


def test_l50_out_of_range_and_non_monotone():
    r = L.l50_from_means(LEVELS, [4.6, 5.0, 6.0, 7.0], 4.5)
    assert r["status"] == "below_min" and r["level"] is None
    assert "L50 < 最小 level（0.5）" in L.l50_text(r, LEVELS)
    r = L.l50_from_means(LEVELS, [3.0, 3.5, 4.0, 4.4], 4.5)
    assert r["status"] == "above_max" and r["level"] is None
    assert "L50 > 最大 level（4）" in L.l50_text(r, LEVELS)
    # 不单调：先高后低再高 -> 取第一次上穿
    r = L.l50_from_means(LEVELS, [3.0, 5.0, 4.0, 6.0], 4.5)
    assert r["status"] == "ok" and r["monotone"] is False and r["bracket"] == [0.5, 1.0]
    assert r["level"] == pytest.approx(2 ** ((4.5 - 3.0) / (5.0 - 3.0) * 1.0 - 1.0))
    assert "不单调" in L.l50_text(r, LEVELS)
    assert L.l50_from_means(LEVELS, [4.0, 4.2, 4.4, 4.4], 4.5)["status"] == "above_max"
    assert L.l50_from_means([2.0], [4.0], 4.5)["status"] == "single_level"
    assert L.l50_text(L.l50_from_means([2.0], [4.0], 4.5), [2.0]) == "只有一个 level，无法插值出 L50"


def test_l50_bootstrap_brackets_the_point_estimate():
    rng = np.random.default_rng(3)
    n = 2560
    base = rng.integers(1, 9, size=n)
    cols = []
    for lv in LEVELS:                       # 越高越差：把名次往上推
        r = np.clip(base + int(round(math.log2(lv) * 1.2 + 0.6)), 1, 8).astype(np.float64)
        cols.append(r)
    Y = np.column_stack(cols)
    pt = L.l50_from_means(LEVELS, Y.mean(axis=0), 4.5)
    idx = rng.integers(0, n, size=(20000, n))
    boot = np.column_stack([Y[idx, k].mean(axis=1) for k in range(len(LEVELS))])
    bs = L.l50_bootstrap(LEVELS, boot, 4.5)
    assert pt["status"] == "ok"
    assert bs["ci95"][0] <= pt["level"] <= bs["ci95"][1]
    assert abs(sum(bs["share"].values()) - 1.0) < 1e-12 and bs["share"]["ok"] > 0.95
    assert bs["share"]["below_min"] + bs["share"]["above_max"] < 0.05
    # 各 level 只差一个常数（同一个随机变量平移）：每次重采样都落在同一段里 -> ok 占比 1，
    # 区间宽度只来自 level 0.5 那一列的均值噪声（标准误约 0.04 名次 -> 很窄）
    same = np.tile(Y[:, 0][:, None], (1, len(LEVELS))) + np.arange(len(LEVELS))[None, :] * 0.7
    sb = np.column_stack([same[idx, k].mean(axis=1) for k in range(len(LEVELS))])
    bs2 = L.l50_bootstrap(LEVELS, sb, 4.5)
    pt2 = L.l50_from_means(LEVELS, same.mean(axis=0), 4.5)
    assert bs2["share"]["ok"] == 1.0
    assert bs2["ci95"][0] <= pt2["level"] <= bs2["ci95"][1]
    assert bs2["ci95"][1] - bs2["ci95"][0] < 0.5


def test_build_ladder_and_do_compare_on_synthetic_panels(tmp_path: Path):
    """阶梯的合成端到端：build_ladder（指标 / L50 / panel_path）→ do_compare（与自己对配，Δ = 0）→ MD。"""
    from types import SimpleNamespace
    from tests.test_eval_aggregate import make_row, make_ctx
    rng = np.random.default_rng(5)
    n = 256
    base = rng.integers(1, 9, size=n)
    levels = [0.5, 1.0, 2.0, 4.0]
    out_dir = tmp_path / "lad"
    records = []
    for k, lv in enumerate(levels):
        ranks = np.clip(base - 2 + k, 1, 8)        # level 越高名次越差
        d = out_dir / f"level_{lv:g}"
        d.mkdir(parents=True)
        rows = [make_row(520000 + i, int(r), 20 - int(r)) for i, r in enumerate(ranks)]
        Q.save_rows(str(d / "panel.rows.jsonl"), rows)
        panel = Q.aggregate(json.loads(json.dumps(rows)), make_ctx(seed_base=520000))
        panel["strength"] = {"mode": "level", "level": lv, "targets": {"4": 70.7 * lv}}
        (d / "panel.json").write_text(json.dumps(panel, ensure_ascii=False), encoding="utf-8")
        records.append({"level": lv, "panel": panel,
                        "g": L.per_game(json.loads(json.dumps(rows))),
                        "seeds": [r["seed"] for r in rows]})
    a = SimpleNamespace(bootstrap=10000, boot_seed=1, l50_target=4.5, out_dir=str(out_dir),
                        min_games=10, max_point=-0.10, checkpoint="ck.pt",
                        reference_table="ref.json")
    lad = L.build_ladder(records, a)
    assert lad["levels"] == levels and lad["games_paired"] == n and lad["seed_base"] == 520000
    assert [p["panel_path"] for p in lad["panels"]] == [
        "level_0.5/panel.json", "level_1/panel.json", "level_2/panel.json", "level_4/panel.json"]
    pts = [p["metrics"]["mean_rank"]["point"] for p in lad["panels"]]
    assert pts == sorted(pts) and pts[0] < 4.5 < pts[-1], pts
    for p, rec in zip(lad["panels"], records):
        assert p["panel_values"]["mean_rank"] == rec["panel"]["mean_rank"]
        assert p["metrics"]["mean_rank"]["point"] == pytest.approx(rec["panel"]["mean_rank"])
        assert p["metrics"]["mean_rank"]["se"] > 0 and p["targets"] == {"4": 70.7 * p["level"]}
    assert lad["L50"]["status"] == "ok" and 0.5 <= lad["L50"]["level"] <= 4.0
    assert lad["L50"]["ci95"][0] <= lad["L50"]["level"] <= lad["L50"]["ci95"][1]
    assert lad["L50"]["boot_share"]["ok"] > 0.95
    assert "在" in lad["l50_text"] and "之间" in lad["l50_text"]
    # 与自己对配（REF_LADDER.json 就是刚写出的 ladder.json）：每个 level 的 Δ 都恰好是 0
    (out_dir / "ladder.json").write_text(json.dumps(lad, ensure_ascii=False), encoding="utf-8")
    cmps = L.do_compare(lad, str(out_dir / "ladder.json"), a)
    assert [c["level"] for c in cmps] == levels
    for c in cmps:
        # 同口径（可配），但阶梯面板不是留出集判定面板：数字照常，判定写「非判定口径」
        assert c["n_paired"] == n and c["delta_rank"] == 0.0 and c["verdict"] == "非判定口径"
        assert c["metrics"]["rank"]["tie"] == n and c["holdout_caliber"] is False
        assert "signature_mismatch" not in c
    md = L.render_md(lad, a, cmps)
    assert "| 0.5 | 256 |" in md and "## 与参照阶梯" in md and "L50 =" in md
    assert L.render_md(lad, a, []).count("## 与参照阶梯") == 0
    # 与自己整体配对的 ΔL50：每次重采样都是 0
    self_l50 = L.paired_ladder_l50(lad, str(out_dir / "ladder.json"), a)
    assert self_l50["status"] == "ok" and self_l50["n_paired"] == n
    assert self_l50["delta_log2"] == 0.0 and self_l50["delta_level"] == 0.0
    assert self_l50["ci95_log2"] == [0.0, 0.0] and self_l50["lower95_log2"] == 0.0
    assert self_l50["share_defined"] == 1.0
    assert "配对 ΔL50 = +0.000" in L.paired_l50_text(self_l50)
    md2 = L.render_md(lad, a, cmps, self_l50)
    assert "配对 ΔL50 = +0.000" in md2


def _synthetic_ladder(out_dir: Path, levels, base, offset, bonus=(0, 0, 0, 0)):
    """合成阶梯：level k 的名次 = clip(base + offset[k] − bonus[k], 1, 8)。返回 (ladder, a)。"""
    from types import SimpleNamespace
    from tests.test_eval_aggregate import make_row, make_ctx
    records = []
    for k, lv in enumerate(levels):
        ranks = np.clip(np.rint(base + offset[k] - bonus[k]), 1, 8).astype(int)
        d = out_dir / f"level_{lv:g}"
        d.mkdir(parents=True)
        rows = [make_row(520000 + i, int(r), 20 - int(r)) for i, r in enumerate(ranks)]
        Q.save_rows(str(d / "panel.rows.jsonl"), rows)
        panel = Q.aggregate(json.loads(json.dumps(rows)), make_ctx(seed_base=520000))
        (d / "panel.json").write_text(json.dumps(panel, ensure_ascii=False), encoding="utf-8")
        records.append({"level": lv, "panel": panel,
                        "g": L.per_game(json.loads(json.dumps(rows))),
                        "seeds": [r["seed"] for r in rows]})
    a = SimpleNamespace(bootstrap=10000, boot_seed=1, l50_target=4.5, out_dir=str(out_dir),
                        min_games=10, max_point=-0.10, checkpoint="ck.pt",
                        reference_table="ref.json")
    return L.build_ladder(records, a), a


def test_paired_ladder_l50_detects_a_stronger_candidate(tmp_path: Path):
    """候选在 level 1–4 上名次都更好：配对 ΔL50 > 0，95% 单侧下界 > 0；换算成 level 与点估计一致。"""
    rng = np.random.default_rng(11)
    n = 2560
    base = rng.integers(1, 9, size=n).astype(float)          # 均值约 4.5
    offset = (-3.0, 1.0, 2.0, 3.0)                           # 各 level 均值约 1.5 / 5.5 / 6.5 / 7.5
    ref, a_ref = _synthetic_ladder(tmp_path / "ref", LEVELS, base, offset)
    ref_path = tmp_path / "ref" / "ladder.json"
    ref_path.write_text(json.dumps(ref, ensure_ascii=False), encoding="utf-8")
    assert ref["L50"]["status"] == "ok" and 0.5 < ref["L50"]["level"] < 1.0
    # 候选：level 1–3 名次更好（均值约 1.5 / 3.5 / 5.5 / 6.5），L50 落到 1 与 2 之间
    cand, a_cand = _synthetic_ladder(tmp_path / "cand", LEVELS, base, offset, bonus=(0, 2, 1, 1))
    assert 1.0 < cand["L50"]["level"] < 2.0
    c = L.paired_ladder_l50(cand, str(ref_path), a_cand)
    assert c["status"] == "ok" and c["n_paired"] == n and c["levels"] == LEVELS
    assert c["delta_log2"] > 0.5 and c["lower95_log2"] > 0.0
    assert c["ci95_log2"][0] <= c["delta_log2"] <= c["ci95_log2"][1]
    assert c["share_defined"] == 1.0
    assert c["candidate"]["level"] == pytest.approx(cand["L50"]["level"])
    assert c["reference"]["level"] == pytest.approx(ref["L50"]["level"])
    assert c["delta_level"] == pytest.approx(cand["L50"]["level"] - ref["L50"]["level"])
    assert c["ci95_level"][0] > 0.0
    txt = L.paired_l50_text(c)
    assert "配对 ΔL50 = " in txt and "单侧下界" in txt and "换算成 level" in txt


def test_paired_ladder_l50_undefined_when_out_of_range(tmp_path: Path):
    """候选在每个 level 的名次都 ≥ 4.5：点估计的 L50 无定义，ΔL50 也写无定义而不是给个数。"""
    rng = np.random.default_rng(12)
    n = 512
    base = rng.integers(5, 9, size=n).astype(float)           # 均值约 6.5，全在 4.5 以上
    ref, a_ref = _synthetic_ladder(tmp_path / "ref", LEVELS, rng.integers(1, 9, size=n).astype(float),
                                   (-3.0, 1.0, 2.0, 3.0))
    ref_path = tmp_path / "ref" / "ladder.json"
    ref_path.write_text(json.dumps(ref, ensure_ascii=False), encoding="utf-8")
    cand, a_cand = _synthetic_ladder(tmp_path / "cand", LEVELS, base, (0.0, 0.0, 0.0, 0.0))
    assert cand["L50"]["status"] == "below_min"
    c = L.paired_ladder_l50(cand, str(ref_path), a_cand)
    assert c["status"] == "无定义" and "below_min" in c["reason"]
    assert "无定义" in L.paired_l50_text(c)


def test_l50_log2_replicates_matches_l50_bootstrap():
    """拆出来的逐次重采样函数与 l50_bootstrap 的区间同源：水平线性时每次重采样都落在同一 log2 上。"""
    Y = np.array([[3.0, 4.0, 6.0, 7.0], [2.0, 3.0, 6.0, 7.0], [5.0, 5.0, 5.0, 5.0], [1.0, 2.0, 3.0, 4.0]])
    x = L.l50_log2_replicates(LEVELS, Y, 4.5)
    # 都在 level 1 与 2 之间上穿 4.5：log2 = (4.5 − y1) / (y2 − y1)
    assert x[0] == pytest.approx(0.25) and x[1] == pytest.approx(0.5)
    assert np.isnan(x[2]) and np.isnan(x[3])                 # 最小 level 已 ≥ 4.5 / 最大 level 仍 ≤ 4.5
    bs = L.l50_bootstrap(LEVELS, Y, 4.5)
    assert bs["share"] == {"ok": 0.5, "below_min": 0.25, "above_max": 0.25, "no_crossing": 0.0}
    # 不单调（先高后低）时取最低 level 处的第一次上穿：−1 + (4.5 − 3) / (5 − 3) = −0.25
    assert L.l50_log2_replicates(LEVELS, np.array([[3.0, 5.0, 4.0, 6.0]]), 4.5)[0] == pytest.approx(-0.25)
    assert np.isnan(L.l50_log2_replicates([2.0], np.array([[4.0], [5.0]]), 4.5)).all()   # 单 level 插不出


def test_ladder_stats_match_quality_monitor_definitions():
    """阶梯的逐局指标（stats_over）与 quality_monitor.aggregate 在同一批行上逐项相同。"""
    from tests.test_eval_aggregate import make_row, make_ctx
    rows = [make_row(1000 + i, 1 + i, 19 - 3 * i, upgrades=i) for i in range(6)]
    out = Q.aggregate(json.loads(json.dumps(rows)), make_ctx())
    st = L.stats_over(L.per_game(json.loads(json.dumps(rows))), np.arange(6)[None, :])
    for name, key in L._PANEL_KEY.items():
        mine, ref = st[name][0], out[key]
        assert (mine is None and ref is None) or mine == pytest.approx(float(ref)), (name, mine, ref)
    assert L._check_point(L.per_game(rows), out) == []
    bad = dict(out)
    bad["tier_ge4_ratio"] = 0.123
    assert L._check_point(L.per_game(rows), bad) == [
        f"tier_ge4_ratio: 阶梯 {float(out['tier_ge4_ratio'])!r} vs 面板 0.123"]


# ────────────────────────── 真跑：2 分片 × 4 局 vs 单进程 8 局 ──────────────────────────


def _device() -> str:
    env = str(os.environ.get("HSBRSIM_TEST_DEVICE", "")).strip()
    if env:
        return env
    torch = pytest.importorskip("torch", reason="需要 torch 加载 checkpoint")
    if torch.cuda.is_available():
        return "cuda:0"
    if os.environ.get("AZ_EVAL", "") == "1":
        return "cpu"
    pytest.skip("没有 CUDA：设 AZ_EVAL=1 才用 CPU 跑真实分片对比")


def _env() -> dict:
    """单进程那一臂的环境必须与分片子进程**同口径**：清掉继承值，再套 baseline 白名单
    （含 legacy 封顶的三个变量——分片评测默认 ``--cap baseline``，两臂环境不同逐局结果必然不同）。"""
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


HB = ["--human-boards", str(LIB), "--human-board-seats", "5", "--human-board-p", "0.9",
      "--human-board-fidelity", "full", "--human-board-sample", "p75", "--human-board-set-tier", "1",
      "--human-board-split", "evaluation"]


def test_two_shards_times_four_games_match_single_process_eight(tmp_path: Path):
    """分片不改变逐局结果：2 分片 × 4 局合并后的名次 == 单进程 8 局（per_game）。"""
    if not CKPT.is_file() or not LIB.is_file():
        pytest.skip("缺少 SOTA checkpoint 或准完整库")
    dev = _device()
    env = _env()
    single = tmp_path / "single.json"
    cmd = [sys.executable, str(ROOT / "scripts" / "quality_monitor.py"),
           "--checkpoint", str(CKPT), "--device", dev, "--games", "8", "--seed-base", "900000",
           "--move-guard", "0", "--infer-search", "0", "--policy-rng", "per_game", *HB,
           "--out", str(single)]
    p = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=1800)
    assert p.returncode == 0, p.stdout[-2000:] + p.stderr[-3000:]
    one = json.loads(single.read_text(encoding="utf-8"))
    out_dir = tmp_path / "sharded"
    cmd = [sys.executable, str(ROOT / "scripts" / "eval_panel_sharded.py"),
           "--out-dir", str(out_dir), "--games", "8", "--seed-base", "900000", "--shards", "2",
           "--devices", dev, "--checkpoint", str(CKPT), "--move-guard", "0", "--infer-search", "0",
           *HB, "--compare", str(single), "--bootstrap", "10000", "--quiet", "1"]
    p = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=1800)
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-4000:]
    two = json.loads((out_dir / "panel.json").read_text(encoding="utf-8"))
    assert two["shards"]["k"] == 2 and two["shards"]["games_per_shard"] == [4, 4]
    assert two["shards"]["seed_ranges"] == [[900000, 900004], [900004, 900008]]
    assert two["shards"]["exact"] is True and two["shards"]["missing_seeds"] == []
    assert two["seeds"] == one["seeds"] == list(range(900000, 900008))
    assert two["placements"] == one["placements"], "分片与单进程的逐局名次必须相同"
    assert two["mean_rank"] == one["mean_rank"] and two["top4"] == one["top4"]
    assert two["alive_turns"] == one["alive_turns"]
    # 合并面板与单进程输出同构：逐键相等（策略级统计取自分片 0，这里是关闭态；只有命令行必然不同）
    diff = [k for k in one if k not in ("aggregate_context", "argv") and one[k] != two.get(k)]
    assert diff == [], diff
    # sidecar / 分片日志 / 逐局行都在
    side = json.loads((out_dir / "panel.env.json").read_text(encoding="utf-8"))
    for k in ("command_template", "env", "shards", "checkpoint_sha256", "code_sha256",
              "engine", "policy_rng", "cap", "games", "seed_base"):
        assert k in side, k
    assert side["env"]["HSBRSIM_HUMAN_BOARD_CAP_JSON"] == "data/b13_model_p90.json"
    assert side["env"]["HSBRSIM_BAN_TRINKETS"] == "BG36_MagicItem_414"
    assert side["checkpoint_sha256"] and len(side["checkpoint_sha256"]) == 64
    assert len(side["shards"]) == 2 and all(s["rc"] == 0 for s in side["shards"])
    for i in range(2):
        for suf in (".json", ".rows.jsonl", ".log"):
            assert (out_dir / "shards" / f"shard_{i:02d}{suf}").is_file(), suf
    assert len(Q.load_rows(str(out_dir / "panel.rows.jsonl"))) == 8
    # 与单进程面板配对：Δ 恒为 0；局数远小于 min_games -> 样本不足
    cmp = two["compare"]
    assert cmp["n_paired"] == 8 and cmp["delta_rank"] == 0.0
    assert cmp["verdict"] == "样本不足"
    assert json.loads((out_dir / "panel.compare.json").read_text(encoding="utf-8"))["verdict"] == "样本不足"


def test_sharded_cli_rejects_legacy_with_multiple_shards(tmp_path: Path):
    cmd = [sys.executable, str(ROOT / "scripts" / "eval_panel_sharded.py"),
           "--out-dir", str(tmp_path / "x"), "--games", "8", "--shards", "2",
           "--policy-rng", "legacy", "--checkpoint", "x.pt"]
    p = subprocess.run(cmd, cwd=str(ROOT), env=_env(), capture_output=True, text=True, timeout=300)
    assert p.returncode == 2 and "legacy" in p.stderr and "per_game" in p.stderr
    # 目标强度模式与 legacy 封顶（--cap baseline）互斥：在起任何子进程之前就报错
    cmd[cmd.index("--policy-rng") + 1] = "per_game"
    cmd += ["--human-board-level", "1"]
    p = subprocess.run(cmd, cwd=str(ROOT), env=_env(), capture_output=True, text=True, timeout=300)
    assert p.returncode == 2 and "互斥" in p.stderr and "--cap none" in p.stderr
    assert not (tmp_path / "x" / "shards").exists()
