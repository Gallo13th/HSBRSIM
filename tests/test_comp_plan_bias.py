"""B14：31 套攻略规格驱动的条件偏置（CompPlanBias）单元测试。

覆盖：
- 关闭时 soft=bias 返回 None、must=恒等 mask（逐位等价旧路径）；
- soft：活动 loop.buy 加权、phase 窗口、放大器机制协同、受益者补位、闸门放行；
- must：只留目标买卡、keep 不卖、每回合限流；
- 真实规格 data/comp_bias.json 的加载与 04/16/30 关键字段。
"""
from __future__ import annotations

import json
import os

import numpy as np
from hsbg.az.train.common import OBS_CARDS, OBS_FLOATS  # noqa: E402
import pytest

from hsbg.az.train.comp_plan_bias import CompPlanBias, CompPlanSpec
from hsbg.env.action_space_std import (A_BUY, A_END, A_PLAY, A_REFRESH, A_SELL,
                                      A_UPGRADE, N_ACTIONS)
from hsbg.env.obs_std import (GLOBAL_FIELD_INDEX, GLOBAL_FIELD_SCALE, SLICE_CARD_BOARD,
                              SLICE_CARD_HAND, SLICE_CARD_SHOP)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REAL_SPEC = os.path.join(ROOT, "data", "comp_bias.json")

# 合成规格：与 comp_bias.json 同 schema，卡编码任意（不依赖真实卡池）
SYNTH = {
    "version": 1,
    "amp_mech": {"测试放大器": "战吼"},
    "cards": {
        "101": {"name": "测试核心", "id": "T1", "kind": "minion", "tier": 4,
                "races": ["BEAST"], "mech": [], "roles": ["keep"], "comps": ["01"]},
        "102": {"name": "测试循环件", "id": "T2", "kind": "minion", "tier": 5,
                "races": ["BEAST"], "mech": ["战吼"], "roles": ["keep", "buy"],
                "comps": ["01"]},
        "103": {"name": "测试放大器", "id": "T3", "kind": "minion", "tier": 5,
                "races": [], "mech": [], "roles": ["amp"], "comps": ["01"]},
        "104": {"name": "测试法术", "id": "T4", "kind": "tavern_spell", "tier": 3,
                "races": [], "mech": ["酒馆法术"], "roles": ["buy"], "comps": ["01"]},
        "105": {"name": "测试受益者", "id": "T5", "kind": "minion", "tier": 5,
                "races": ["BEAST"], "mech": [], "roles": ["keep"], "comps": ["01"]},
        "106": {"name": "测试无关", "id": "T6", "kind": "minion", "tier": 2,
                "races": ["MURLOC"], "mech": [], "roles": [], "comps": []},
        "107": {"name": "测试经济", "id": "T7", "kind": "minion", "tier": 2,
                "races": [], "mech": [], "roles": ["keep", "econ"], "comps": ["01"]},
    },
    "comps": {
        "01": {
            "name": "测试套", "grade": "S",
            "beneficiary": {"kind": "race", "value": "BEAST", "min_count": 2},
            "keep": [101, 105, 107], "econ": [107], "amplifiers": [103],
            "loops": [
                {"name": "循环", "phase": [5, 12], "buy": [102, 104],
                 "keep": [101, 105], "play_then_sell": True},
            ],
            "start_window": None, "keep_max_slots": 7, "unavailable": [],
        },
    },
    "unresolved": [],
}


def _write_spec(tmp_path, raw=None) -> str:
    p = tmp_path / "comp_bias.json"
    p.write_text(json.dumps(raw or SYNTH, ensure_ascii=False), encoding="utf-8")
    return str(p)


def _cfg(w=2.0, mode="soft", **over):
    base = dict(comp_plan_w=w, comp_plan_mode=mode, comp_plan_spec="",
                comp_plan_health_floor=12.0, comp_plan_late_turn=17,
                comp_plan_tier_min=3, comp_plan_max_copies=2,
                comp_plan_commit_min=1, comp_plan_max_per_turn=4,
                comp_plan_loop_w=1.0, comp_plan_syn_w=0.6, comp_plan_ben_w=0.5,
                comp_plan_amp_w=0.5, comp_plan_cycle_w=0.8,
                comp_plan_keep_w=0.0,
                comp_plan_amp_health=15.0, comp_plan_amp_turn=12)
    base.update(over)
    return type("C", (), base)()


def _obs(shop_ids=(), board_ids=(), hand_ids=(), health=30, turn=8, tier=5,
         buy_slots=None, sell_slots=None):
    cards = np.zeros(260, dtype=np.int16)
    for i, cid in enumerate(shop_ids):
        cards[int(SLICE_CARD_SHOP.start) + i] = cid
    for i, cid in enumerate(board_ids):
        cards[int(SLICE_CARD_BOARD.start) + i] = cid
    for i, cid in enumerate(hand_ids):
        cards[int(SLICE_CARD_HAND.start) + i] = cid
    f = np.zeros(OBS_FLOATS, dtype=np.float32)
    f[GLOBAL_FIELD_INDEX["health"]] = health / GLOBAL_FIELD_SCALE["health"]
    f[GLOBAL_FIELD_INDEX["turn"]] = turn / GLOBAL_FIELD_SCALE["turn"]
    f[GLOBAL_FIELD_INDEX["tier"]] = tier / GLOBAL_FIELD_SCALE["tier"]
    mask = np.zeros(N_ACTIONS, dtype=bool)
    mask[A_END] = mask[A_REFRESH] = mask[A_UPGRADE] = True
    n_buy = 7 if buy_slots is None else int(buy_slots)
    n_sell = 7 if sell_slots is None else int(sell_slots)
    for i in range(n_buy):
        mask[A_BUY + i] = True
    for i in range(n_sell):
        mask[A_SELL + i] = True
    return f, cards, mask


# ── 关闭 / 恒等 ─────────────────────────────────────────────────────
def test_disabled_identity(tmp_path):
    spec = _write_spec(tmp_path)
    g = CompPlanBias(_cfg(w=0.0), spec_path=spec)
    assert not g.enabled
    f, c, m = _obs(shop_ids=[102], board_ids=[101], turn=8)
    assert g.bias(f, c, m) is None
    out, changed = g.rewrite(f, c, m, game_id=1, seat=0)
    assert changed is False and out is m
    assert g.stats() == {}


def test_soft_loop_buy_bias(tmp_path):
    spec = _write_spec(tmp_path)
    g = CompPlanBias(_cfg(w=2.0), spec_path=spec)
    f, c, m = _obs(shop_ids=[102, 104, 106], board_ids=[101], turn=8)
    v = g.bias(f, c, m, game_id=1, seat=0)
    assert v is not None
    assert v[int(A_BUY) + 0] > 0.5          # 102 是 loop.buy（minion）
    assert v[int(A_BUY) + 1] > 0.5          # 104 是 loop.buy（tavern_spell）
    assert v[int(A_BUY) + 2] == 0.0         # 106 无关
    assert g.n_loop >= 2 and g.last_comp == "01"


def test_soft_phase_window_release(tmp_path):
    spec = _write_spec(tmp_path)
    g = CompPlanBias(_cfg(w=2.0), spec_path=spec)
    # turn=3 不在 loop.phase [5,12] 内；shop 里只有非受益种族/非放大器卡 → 无 bias
    f, c, m = _obs(shop_ids=[106], board_ids=[101], turn=3)
    assert g.bias(f, c, m, game_id=1, seat=0) is None
    assert g.n_loop == 0


def test_amp_synergy_bias(tmp_path):
    """场上已有真放大器 → 任意同机制卡获得权重（而不是人工配套表）。"""
    spec = _write_spec(tmp_path)
    g = CompPlanBias(_cfg(w=2.0), spec_path=spec)
    # 106 是鱼人无关卡；102 带战吼（放大器需要战吼协同）
    f, c, m = _obs(shop_ids=[106, 102], board_ids=[103], turn=8)
    v = g.bias(f, c, m, game_id=1, seat=0)
    assert v is not None and v[int(A_BUY) + 1] > 0.0


def test_amp_bias_ignores_broad_amp_role(tmp_path):
    """只有 amp_mech 里的真放大器才触发协同；普通 'amp' 角色引擎件不算。"""
    raw = json.loads(json.dumps(SYNTH))
    raw["cards"]["108"] = {"name": "引擎件", "id": "T8", "kind": "minion", "tier": 5,
                           "races": [], "mech": ["战吼"], "roles": ["amp"],
                           "comps": ["01"]}
    spec = _write_spec(tmp_path, raw)
    g = CompPlanBias(_cfg(w=2.0), spec_path=spec)
    # 场上只有 108（不在 amp_mech）；102 的战吼不应由"放大器协同"加权
    f, c, m = _obs(shop_ids=[102], board_ids=[108], turn=8, tier=5)
    v = g.bias(f, c, m, game_id=1, seat=0)
    # 108 也不是 keep/econ → 无承诺；结果只能是 None
    assert v is None


def test_beneficiary_support(tmp_path):
    spec = _write_spec(tmp_path)
    g = CompPlanBias(_cfg(w=2.0), spec_path=spec)
    # 场上受益种族只有 1 张（< min_count=2）；105 是受益种族且不在 loop.buy
    f, c, m = _obs(shop_ids=[105, 106], board_ids=[101], turn=8)
    v = g.bias(f, c, m, game_id=1, seat=0)
    assert v is not None and v[int(A_BUY) + 0] > 0.0
    assert v[int(A_BUY) + 1] == 0.0


def test_release_gates(tmp_path):
    spec = _write_spec(tmp_path)
    f, c, m = _obs(shop_ids=[102], board_ids=[101], health=5, turn=8)
    g = CompPlanBias(_cfg(w=2.0), spec_path=spec)
    assert g.bias(f, c, m, game_id=1, seat=0) is None and g.n_release >= 1
    f, c, m = _obs(shop_ids=[102], board_ids=[101], health=30, turn=18)
    g2 = CompPlanBias(_cfg(w=2.0), spec_path=spec)
    assert g2.bias(f, c, m, game_id=1, seat=0) is None
    # tier < tier_min → loop 不加权；shop 用非受益种族卡（106）避免受益者补位
    f, c, m = _obs(shop_ids=[106], board_ids=[101], turn=8, tier=2)
    g3 = CompPlanBias(_cfg(w=2.0), spec_path=spec)
    assert g3.bias(f, c, m, game_id=1, seat=0) is None


def test_max_copies(tmp_path):
    spec = _write_spec(tmp_path)
    g = CompPlanBias(_cfg(w=2.0), spec_path=spec)
    # 已持有 2 张 loop.buy（board+hand）→ 不再加权
    f, c, m = _obs(shop_ids=[102], board_ids=[101, 102], hand_ids=[102], turn=8)
    v = g.bias(f, c, m, game_id=1, seat=0)
    assert v is None or v[int(A_BUY) + 0] == 0.0


def test_econ_not_committed(tmp_path):
    """只买经济件（107）不算承诺 → 不偏置。"""
    spec = _write_spec(tmp_path)
    g = CompPlanBias(_cfg(w=2.0), spec_path=spec)
    f, c, m = _obs(shop_ids=[102], board_ids=[107], turn=8)
    assert g.bias(f, c, m, game_id=1, seat=0) is None


def test_cycle_play_bias(tmp_path):
    spec = _write_spec(tmp_path)
    g = CompPlanBias(_cfg(w=2.0), spec_path=spec)
    # 手牌里有 play_then_sell 的循环件 102；Play 动作获得权重
    f, c, m = _obs(shop_ids=[106], board_ids=[101], hand_ids=[102], turn=8)
    m[A_PLAY + 0 * 8 + 0] = True          # hand 0, pos 0
    v = g.bias(f, c, m, game_id=1, seat=0)
    assert v is not None and v[A_PLAY] > 0.0


def test_soft_keep_protection_negative_sell_bias(tmp_path):
    """soft keep_w>0：承诺核心/放大器卖出加负 bias；经济件不保护。"""
    spec = _write_spec(tmp_path)
    f, c, m = _obs(shop_ids=[], board_ids=[101, 103, 107], turn=8,
                   buy_slots=0, sell_slots=3)
    g = CompPlanBias(_cfg(w=2.0, comp_plan_keep_w=0.8), spec_path=spec)
    v = g.bias(f, c, m, game_id=1, seat=0)
    assert v is not None
    assert v[int(A_SELL) + 0] < 0.0       # 101 非 econ keep
    assert v[int(A_SELL) + 1] < 0.0       # 103 真放大器
    assert v[int(A_SELL) + 2] == 0.0      # 107 econ 不保护
    assert g.n_soft_keep >= 2
    # 默认 keep_w=0 不产生任何卖出负 bias
    g2 = CompPlanBias(_cfg(w=2.0), spec_path=spec)
    assert g2.bias(f, c, m, game_id=1, seat=0) is None


def test_final_metrics_for_delayed_reward(tmp_path):
    """B15：终局面板按 comp spec 计算 keep/benefit/amp；econ 不计 keep。"""
    spec = _write_spec(tmp_path)
    g = CompPlanBias(_cfg(w=2.0), spec_path=spec)
    met = g.final_metrics([101, 105, 103, 107])
    assert met["comp"] == "01"
    assert met["keep_hits"] == 2          # 101/105；107 是 econ 不算
    assert met["benefit"] == 2 and met["benefit_ok"] is True
    assert met["amp"] is True


# ── must 模式 ──────────────────────────────────────────────────────
def test_must_rewrite_only_targets(tmp_path):
    spec = _write_spec(tmp_path)
    g = CompPlanBias(_cfg(w=2.0, mode="must"), spec_path=spec)
    f, c, m = _obs(shop_ids=[106, 102], board_ids=[101], turn=8)
    out, changed = g.rewrite(f, c, m, game_id=1, seat=0)
    assert changed
    legal = set(np.flatnonzero(out).tolist())
    assert legal == {int(A_BUY) + 1}      # 只留 102
    assert g.n_must == 1


def test_must_protect_keep_sell(tmp_path):
    spec = _write_spec(tmp_path)
    g = CompPlanBias(_cfg(w=2.0, mode="must"), spec_path=spec)
    f, c, m = _obs(shop_ids=[102], board_ids=[101], turn=8)
    assert bool(m[int(A_SELL) + 0])
    out, changed = g.rewrite(f, c, m, game_id=1, seat=0)
    assert changed
    assert not bool(out[int(A_SELL) + 0])  # 核心 101 不许卖
    # 经济件 107 允许卖
    f2, c2, m2 = _obs(shop_ids=[102], board_ids=[107], turn=8)
    out2, _ = g.rewrite(f2, c2, m2, game_id=1, seat=1)
    assert bool(out2[int(A_SELL) + 0])


def test_must_max_per_turn(tmp_path):
    spec = _write_spec(tmp_path)
    g = CompPlanBias(_cfg(w=2.0, mode="must", comp_plan_max_per_turn=1), spec_path=spec)
    f, c, m = _obs(shop_ids=[102], board_ids=[101], turn=8)
    o1, c1 = g.rewrite(f, c, m, game_id=1, seat=0)
    o2, c2 = g.rewrite(f, c, m, game_id=1, seat=0)
    assert c1 is True and bool(o1[int(A_BUY) + 0])
    # 强制时只留买卡（EndTurn/Refresh 被清掉）；同回合第二次不再强制（仍保留这些动作）
    assert not bool(o1[A_END])
    assert bool(o2[A_END]) and bool(o2[A_BUY + 0])


def test_soft_max_per_turn(tmp_path):
    spec = _write_spec(tmp_path)
    g = CompPlanBias(_cfg(w=2.0, comp_plan_max_per_turn=1), spec_path=spec)
    f, c, m = _obs(shop_ids=[102], board_ids=[101], turn=8)
    assert g.bias(f, c, m, game_id=1, seat=0) is not None
    assert g.bias(f, c, m, game_id=1, seat=0) is None   # 同回合第二次放行


# ── 真实规格 ────────────────────────────────────────────────────────
@pytest.mark.skipif(not os.path.isfile(REAL_SPEC), reason="缺 data/comp_bias.json")
def test_real_spec_loads():
    spec = CompPlanSpec(REAL_SPEC)
    assert len(spec.comps) == 31
    # 37.2 轮换后 comp_bias 只收 in_pool 卡（约 68 张），不再有 37.0.2 的 100+。
    assert len(spec.cards) > 50
    assert set(spec.amp_mech) == {"布莱恩·铜须", "达卡莱附魔师", "提图斯·瑞文戴尔"}
    assert spec.comps["04"]["beneficiary"]["value"] == "ELEMENTAL"
    # 16 的循环含酒馆法术（闪亮的戒指）
    kinds = {spec.card(c)["kind"] for lp in spec.comps["16"]["loops"] for c in lp["buy"]}
    assert "tavern_spell" in kinds


@pytest.mark.skipif(not os.path.isfile(REAL_SPEC), reason="缺 data/comp_bias.json")
def test_real_04_loop_bias():
    spec = CompPlanSpec(REAL_SPEC)
    az = spec.name_codes["活化艾泽里特"][0]
    whirl = None
    for c in spec.comps["04"]["loops"]:
        if c["phase"][0] <= 8 <= c["phase"][1]:
            whirl = sorted(c["buy"])[0]
            break
    assert whirl is not None
    g = CompPlanBias(_cfg(w=2.0), spec_path=REAL_SPEC)
    f, cards, m = _obs(shop_ids=[whirl, 106], board_ids=[az], turn=8)
    v = g.bias(f, cards, m, game_id=1, seat=0)
    assert v is not None and v[int(A_BUY) + 0] > 0.0


@pytest.mark.skipif(not os.path.isfile(REAL_SPEC), reason="缺 data/comp_bias.json")
def test_real_30_amp_synergy():
    spec = CompPlanSpec(REAL_SPEC)
    brann = spec.name_codes["布莱恩·铜须"][0]
    battle = next(iter(spec.mech_codes.get("战吼") or set()))
    if battle in spec.amp_code_mech:
        pytest.skip("抽到的战吼卡本身是放大器")
    g = CompPlanBias(_cfg(w=2.0), spec_path=REAL_SPEC)
    f, cards, m = _obs(shop_ids=[battle], board_ids=[brann], turn=8)
    v = g.bias(f, cards, m, game_id=1, seat=0)
    assert v is not None and v[int(A_BUY) + 0] > 0.0


def test_stats_keys(tmp_path):
    spec = _write_spec(tmp_path)
    g = CompPlanBias(_cfg(w=2.0), spec_path=spec)
    f, c, m = _obs(shop_ids=[102], board_ids=[101], turn=8)
    g.bias(f, c, m, game_id=1, seat=0)
    st = g.stats()
    assert st["comp_plan_mode"] == "soft"
    assert st["comp_plan_calls"] >= 1
    assert st["comp_plan_loop"] >= 1


def test_aggregate_comp_plan():
    """worker → 父进程的 comp_plan_* 汇总：计数求和、mode/w 取首行、空输入不新增键。"""
    from hsbg.az.train.comp_plan_bias import aggregate_comp_plan
    assert aggregate_comp_plan([]) == {}
    assert aggregate_comp_plan([{"other": 1}]) == {}
    metas = [
        {"comp_plan_mode": "soft", "comp_plan_w": 2.0, "comp_plan_calls": 2,
         "comp_plan_loop": 1, "comp_plan_syn": 0, "comp_plan_c04": 2},
        {"comp_plan_mode": "soft", "comp_plan_w": 2.0, "comp_plan_calls": 3,
         "comp_plan_loop": 4, "comp_plan_syn": 5, "comp_plan_c04": 1},
    ]
    out = aggregate_comp_plan(metas)
    assert out["comp_plan_calls"] == 5.0
    assert out["comp_plan_loop"] == 5.0
    assert out["comp_plan_syn"] == 5.0
    assert out["comp_plan_c04"] == 3.0
    assert out["comp_plan_mode"] == "soft" and out["comp_plan_w"] == 2.0
