"""强制升本守卫（forced_upgrade）的单元测试。"""
import numpy as np
from hsbg.az.train.common import OBS_CARDS, OBS_FLOATS  # noqa: E402
import pytest

from hsbg.az.train.forced_upgrade import ForcedUpgradeGuard, cheapest_shop_item, parse_curve
from hsbg.env.obs_std import GLOBAL_FIELD_INDEX, ITEM_COST, ITEM_F, ITEM_PRESENT, SLICE_SHOP
from hsbg.env.action_space_std import A_BUY, A_CHOOSE, A_REFRESH, A_UPGRADE


def _features(gold: float, upgrade: float, shop_costs) -> np.ndarray:
    f = np.zeros(OBS_FLOATS, dtype=np.float32)
    f[GLOBAL_FIELD_INDEX["gold"]] = gold / 10.0
    f[GLOBAL_FIELD_INDEX["upgrade_price"]] = upgrade / 10.0
    base = SLICE_SHOP.start
    for i, c in enumerate(shop_costs):
        if c is None:
            continue
        f[base + i * ITEM_F + ITEM_PRESENT] = 1.0
        f[base + i * ITEM_F + ITEM_COST] = c / 5.0
    return f


def _cfg(on=True, margin=0.0):
    return type("C", (), {"forced_upgrade": on, "forced_upgrade_margin": margin})()


def _mask():
    m = np.zeros(274, dtype=bool)
    m[0] = True
    m[A_UPGRADE] = True
    m[10] = True
    return m


def test_cheapest_shop_item():
    assert cheapest_shop_item(_features(9, 7, [3, None, 2, 1])) == 1
    assert cheapest_shop_item(_features(9, 7, [None, None])) == 0


def test_force_when_affordable():
    g = ForcedUpgradeGuard(_cfg())
    out, forced = g.rewrite(_features(9, 7, [3, 2, 1]), _mask())
    assert forced and list(np.flatnonzero(out)) == [A_UPGRADE]
    _, forced2 = g.rewrite(_features(8, 7, [1]), _mask())
    assert not forced2                     # 严格大于：8 > 8 不成立
    g2 = ForcedUpgradeGuard(_cfg(margin=0.5))
    _, f3 = g2.rewrite(_features(9, 7, [1]), _mask())
    assert f3
    _, f4 = g2.rewrite(_features(8.2, 7, [1]), _mask())
    assert not f4


def test_no_force_when_upgrade_illegal_or_maxed():
    g = ForcedUpgradeGuard(_cfg())
    m = _mask()
    m[A_UPGRADE] = False
    _, forced = g.rewrite(_features(20, 7, [1]), m)
    assert not forced
    _, forced0 = g.rewrite(_features(20, 0, [1]), _mask())
    assert not forced0


def test_disabled_is_identity():
    g = ForcedUpgradeGuard(_cfg(on=False))
    assert not g.enabled
    m = _mask()
    out, forced = g.rewrite(_features(20, 7, [1]), m)
    assert not forced and out is m


def test_env_switch_enables(monkeypatch):
    monkeypatch.setenv("HSBRSIM_FORCE_UPGRADE", "1")
    assert ForcedUpgradeGuard(_cfg(on=False)).enabled
    monkeypatch.delenv("HSBRSIM_FORCE_UPGRADE")
    assert not ForcedUpgradeGuard(_cfg(on=False)).enabled


def test_no_force_at_max_tier():
    """B10：到 5 本（默认封顶）之后不再强制；4 本仍强制。"""
    def feat(gold, upgrade, tier, shops=(1,)):
        f = _features(gold, upgrade, shops)
        f[GLOBAL_FIELD_INDEX["tier"]] = tier / 6.0
        return f
    g = ForcedUpgradeGuard(_cfg())
    assert g.max_tier == 5
    _, f4 = g.rewrite(feat(20, 7, 4), _mask())
    assert f4                                   # 4 本 -> 强制
    _, f5 = g.rewrite(feat(20, 7, 5), _mask())
    assert not f5                               # 5 本 -> 放手
    _, f6 = g.rewrite(feat(20, 7, 6), _mask())
    assert not f6
    # max_tier<=0 = 不限
    g2 = ForcedUpgradeGuard(type("C", (), {"forced_upgrade": True,
                                           "forced_upgrade_margin": 0.0,
                                           "forced_upgrade_max_tier": 0})())
    _, fx = g2.rewrite(feat(20, 7, 6), _mask())
    assert fx


def test_env_max_tier(monkeypatch):
    monkeypatch.setenv("HSBRSIM_FORCE_UPGRADE", "1")
    monkeypatch.setenv("HSBRSIM_FORCE_UPGRADE_MAX_TIER", "4")
    g = ForcedUpgradeGuard(_cfg(on=False))
    assert g.enabled and g.max_tier == 4
    monkeypatch.delenv("HSBRSIM_FORCE_UPGRADE_MAX_TIER")
    assert ForcedUpgradeGuard(_cfg(on=False)).max_tier == 5


# ── 按曲线强制（D-20261124-16）────────────────────────────────────────────
def _features_at(gold, upgrade, shop_costs, tier, turn):
    f = _features(gold, upgrade, shop_costs)
    f[GLOBAL_FIELD_INDEX["tier"]] = tier / 6.0
    f[GLOBAL_FIELD_INDEX["turn"]] = turn / 20.0
    return f


def test_curve_parsing():
    assert parse_curve("6:3,8:4,10:5,12:6") == {6: 3, 8: 4, 10: 5, 12: 6}
    assert parse_curve("") == {} and parse_curve(None) == {}
    for bad in ("6", "0:3", "6:9", "6:3,6:4", "a:b"):
        with pytest.raises(ValueError):
            parse_curve(bad)


def test_curve_forces_only_from_its_turn(monkeypatch):
    monkeypatch.setenv("HSBRSIM_FORCE_UPGRADE", "1")
    monkeypatch.setenv("HSBRSIM_FORCE_UPGRADE_CURVE", "6:3,8:4,10:5,12:6")
    g = ForcedUpgradeGuard(_cfg(on=False))
    assert g.enabled and g.curve == {6: 3, 8: 4, 10: 5, 12: 6} and g.max_tier == 6
    assert (g.required_tier(5), g.required_tier(6), g.required_tier(11), g.required_tier(12)) == (0, 3, 5, 6)
    m = _mask()                                    # EndTurn、升级、买槽 2 合法
    m2, forced = g.rewrite(_features_at(8, 7, [3], tier=2, turn=5), m)
    assert not forced and np.array_equal(m2, m)    # 还没到 t6：不强制
    m3, forced = g.rewrite(_features_at(8, 7, [3], tier=2, turn=6), m)
    assert forced and int(m3.sum()) == 1 and bool(m3[A_UPGRADE])     # 到 t6 还是 2 本：只许升本
    m5, forced = g.rewrite(_features_at(8, 7, [3], tier=3, turn=7), m)
    assert not forced and np.array_equal(m5, m)    # 到点了且已达标：原样
    m6, forced = g.rewrite(_features_at(8, 7, [3], tier=5, turn=12), m)
    assert forced                                   # t12 起要求 6 本
    m7, forced = g.rewrite(_features_at(8, 0, [3], tier=6, turn=13), m)
    assert not forced and np.array_equal(m7, m)    # 到 6 本之后交给策略
    # 到点了但买不起（升级不在合法集）：刷新和购买被屏蔽，不花金币的动作留着
    ms = _mask()
    ms[A_UPGRADE] = False
    ms[A_REFRESH] = True
    ms[A_BUY + 4] = True
    m4, forced = g.rewrite(_features_at(3, 7, [3], tier=2, turn=6), ms)
    assert not forced and bool(m4[0]) and not m4[A_REFRESH] and not m4[10] and not m4[A_BUY + 4]
    # 没有可花金币的动作（例如只有选择项）：原样放行
    mc = np.zeros(274, dtype=bool)
    mc[A_CHOOSE] = True
    m8, forced = g.rewrite(_features_at(3, 7, [3], tier=2, turn=6), mc)
    assert not forced and np.array_equal(m8, mc)
    st = g.stats()
    assert st["forced_upgrade_curve"] == "6:3,8:4,10:5,12:6"
    assert st["forced_upgrade"] == 2 and st["forced_upgrade_saves"] == 1 and st["forced_upgrade_max_tier"] == 6


def test_curve_env_is_fail_fast_and_off_without_switch(monkeypatch):
    monkeypatch.setenv("HSBRSIM_FORCE_UPGRADE", "1")
    monkeypatch.setenv("HSBRSIM_FORCE_UPGRADE_CURVE", "6")
    with pytest.raises(ValueError):
        ForcedUpgradeGuard(_cfg(on=False))
    monkeypatch.setenv("HSBRSIM_FORCE_UPGRADE_CURVE", "6:3")
    monkeypatch.setenv("HSBRSIM_FORCE_UPGRADE", "0")
    g = ForcedUpgradeGuard(_cfg(on=False))         # 总开关关着：曲线不生效，仍是恒等
    assert not g.enabled and g.curve == {} and g.stats() == {}
