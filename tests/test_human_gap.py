"""离人类高手的差距（``scripts/human_gap.py``）：强度比值、回合差、掉血率。纯函数，CPU。"""

from __future__ import annotations

import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from scripts import human_gap as HG  # noqa: E402

HUMAN = {8: 200.0, 10: 800.0, 12: 3200.0, 14: 12800.0}       # 每两个回合 ×4


def test_human_curve_interpolates_in_log_space():
    assert HG.human_curve_value(HUMAN, 10) == pytest.approx(800.0)
    assert HG.human_curve_value(HUMAN, 11) == pytest.approx(1600.0)      # 相邻两个回合之间是几何平均
    assert HG.human_curve_value(HUMAN, 10.5) == pytest.approx(800.0 * 2 ** 0.5)
    assert HG.human_curve_value(HUMAN, 7) is None and HG.human_curve_value(HUMAN, 15) is None


def test_turns_behind_reads_the_human_curve():
    assert HG.turns_behind(800.0, 12, HUMAN) == pytest.approx(2.0)       # t12 的强度 = 人类 t10
    assert HG.turns_behind(1600.0, 12, HUMAN) == pytest.approx(1.0)      # 人类 t11
    assert HG.turns_behind(12800.0, 14, HUMAN) == pytest.approx(0.0)     # 与人类持平
    assert HG.turns_behind(100.0, 12, HUMAN) is None                     # 低于曲线起点
    assert HG.turns_behind(0.0, 12, HUMAN) is None


def test_strength_ratio_and_geo_mean():
    by_turn = [{"turn": 8, "n": 100, "ours_p50": 100.0}, {"turn": 10, "n": 90, "ours_p50": 400.0},
               {"turn": 12, "n": 50, "ours_p50": None}, {"turn": 14, "n": 0, "ours_p50": 999.0}]
    r = HG.strength_ratio(by_turn, HUMAN)
    assert r == {8: {"ours": 100.0, "human": 200.0, "ratio": 0.5},
                 10: {"ours": 400.0, "human": 800.0, "ratio": 0.5},
                 12: {"ours": None, "human": 3200.0, "ratio": None}}     # n=0 的回合不出现
    assert HG.geo_mean_ratio(r, 8, 14) == pytest.approx(0.5)
    assert HG.geo_mean_ratio(r, 11, 13) is None                          # 范围内没有有值的回合


def _row(turns):
    return {"turns": [{"turn": t, "alive": True, "health": h} for t, h in turns]}


def test_loss_rates_use_consecutive_alive_turns():
    rows = [_row([(8, 30), (9, 30), (10, 20), (11, 20)]),          # t9 没掉血，t10 掉，t11 没掉
            _row([(8, 30), (9, 15), (10, 15), (11, 5)])]           # t9 掉，t10 没掉，t11 掉
    lr = HG.loss_rates(rows, 9, 11)
    assert lr["by_turn"] == {9: 0.5, 10: 0.5, 11: 0.5} and lr["overall"] == pytest.approx(0.5)
    assert lr["n"] == {9: 2, 10: 2, 11: 2}
    # 死亡之后的回合不计；t8 不在范围内
    rows = [_row([(8, 30), (9, 30), (10, 20)])]
    assert HG.loss_rates(rows, 10, 12)["n"] == {10: 1}
    assert HG.loss_rates([], 9, 11)["overall"] is None


def test_summarize_and_format_on_a_synthetic_panel(tmp_path):
    by_turn = [{"turn": 10, "n": 100, "ours_p50": 400.0}, {"turn": 12, "n": 100, "ours_p50": 1600.0}]
    panel = {"games": 100, "mean_rank": 4.2, "strength": {"level": 1.0},
             "human_board": {"seats": 7}, "by_turn": by_turn}
    (tmp_path / "panel.json").write_text(json.dumps(panel), encoding="utf-8")
    rows = [_row([(9, 30), (10, 30), (11, 20), (12, 20), (13, 10)]) for _ in range(4)]
    (tmp_path / "panel.rows.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    s = HG.summarize(str(tmp_path), human=HUMAN, lo=10, hi=12)
    assert s["games"] == 100 and s["geo_mean_ratio"] == pytest.approx(0.5)
    assert s["turns"]["12"] == {"ours": 1600.0, "human": 3200.0, "ratio": 0.5, "turns_behind": pytest.approx(1.0)}
    assert s["loss_rate"]["by_turn"] == {10: 0.0, 11: 1.0, 12: 0.0} and s["loss_rate"]["overall"] == pytest.approx(1 / 3)
    # 存活率：4 局在 t10、t11、t12 都活着，t13 只剩 4 局（_row 的行都带 t13）；等级来自面板的 by_turn
    assert s["alive_share"] == {10: 1.0, 11: 1.0, 12: 1.0} and s["rows"] == 4
    txt = HG.format_table([dict(s, label="X")], 10, 12)
    assert "X" in txt and "t12" in txt and "0.50" in txt and "+1.0" in txt and "0.33" in txt
    # 掉血率的样本不够（4 局 < max(50, 5% × 4)）：只给局数，不给会误读的比率
    assert "—(4)" in txt and "alive" in txt and " 1.00 " not in txt
    # 样本够时照常给出
    rows = [_row([(9, 30), (10, 30), (11, 20), (12, 20), (13, 10)]) for _ in range(100)]
    (tmp_path / "panel.rows.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    by_turn = [dict(r, tier_p50=3.0) for r in by_turn]
    panel.update(by_turn=by_turn, tier_ge4_ratio=0.25, upgrades_per_game_mean=2.5, survive_t15_ratio=0.1)
    (tmp_path / "panel.json").write_text(json.dumps(panel), encoding="utf-8")
    s = HG.summarize(str(tmp_path), human=HUMAN, lo=10, hi=12)
    assert s["tier_p50"] == {10: 3.0, 12: 3.0} and s["scalars"]["tier_ge4_ratio"] == 0.25
    assert s["scalars"]["death_turn_p50"] is None                        # 面板里没有的标量是 None
    txt = HG.format_table([dict(s, label="X")], 10, 12)
    assert " 1.00 " in txt and "100%" in txt and "到过4级 0.250" in txt and "每局升本 2.500" in txt
    # 没有 rows.jsonl 的面板：没有掉血率，但比值和回合差照常
    d2 = tmp_path / "no_rows"
    d2.mkdir()
    (d2 / "panel.json").write_text(json.dumps(panel), encoding="utf-8")
    s2 = HG.summarize(str(d2), human=HUMAN)
    assert "loss_rate" not in s2 and s2["turns"]["10"]["turns_behind"] == pytest.approx(1.0)   # 400 = 人类 t9


def test_sota_holdout_panel_numbers():
    """SOTA 在留出集面板上的比值（t12 约 0.16、落后约 2.6 个回合）——人类表在仓库里，面板在本机。"""
    d = os.path.join(ROOT, "runs", "eval_v2", "d0_520000")
    if not os.path.isfile(os.path.join(d, "panel.json")):
        pytest.skip("D0 面板不在这台机器上")
    human = HG.load_human()
    assert human[12] == pytest.approx(4458.0) and human[14] == pytest.approx(21136.0)
    s = HG.summarize(d, human=human, lo=9, hi=15)
    assert s["turns"]["12"]["ratio"] == pytest.approx(728.0 / 4458.0)
    assert s["turns"]["12"]["turns_behind"] == pytest.approx(2.6, abs=0.1)
    assert s["turns"]["15"]["turns_behind"] == pytest.approx(5.4, abs=0.1)
    assert 0.12 < s["geo_mean_ratio"] < 0.15
    if "loss_rate" in s:
        assert set(s["loss_rate"]["by_turn"]) == {9, 10, 11, 12, 13, 14, 15}
