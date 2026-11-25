"""强制升本守卫（forced upgrade）：用一条**硬规则**生成"贪本"轨迹，绕开探索难题。

规则（`docs/_history/B08_DESIGN.md §A'`，B10 起加"到 5 本即停"）：
    本回合任一决策点，若**当前 tier < max_tier（默认 5）** 且
        ``gold > upgrade_price + 商店里当下最便宜的商品价格``
    且动作为合法的「升级」（``A_UPGRADE``），则**只允许升级**（把 mask 其余位清零）。

到 ``max_tier``（默认 5）之后不再强制：规则只负责"把模型送上 5 本"，
5 本之后怎么滚（升 6、买核心、roll）交给策略自己决定——避免规则把"复利"一起
焊死成"无脑升 6 本"。

为什么用它：低本稳健运营是当前策略的局部最优；而"早升本"的收益在 13+ 回合后才兑现，
PPO 的 GAE 视野 + 稀有高本数据都不足以把这个方向探索出来（见
`docs/_history/OBS_CREDIT_DISCUSSION.md` 命题 1/5）。这条规则直接**把行为拉到另一条轨迹分布上**，
用真实对局数据去回答"高本到底值不值"。

口径与实现：
- 只用**观测**（不读 ``player_json``，避免每决策多一次 JSON 开销）：
  ``gold``/``upgrade_price`` 取 global 块（÷10 归一），商店最便宜价取 ``shop_items`` 块的
  ``ITEM_COST``（引擎里 ``cost/5.0`` 归一，回乘 5 还原）。
- ``A_UPGRADE = 3``（``hsbg/env/action_space_std.py``）。
- 默认关闭：``cfg.forced_upgrade=False`` 且环境变量 ``HSBRSIM_FORCE_UPGRADE`` 不为 ``1`` 时，
  :meth:`rewrite` 是恒等函数（旧路径逐位不变）。

**按曲线强制**（D-20261124-16；环境变量 ``HSBRSIM_FORCE_UPGRADE_CURVE="6:3,8:4,10:5,12:6"``，
格式与 ``--tier-target-table`` 相同：回合:酒馆等级，训练与评测同源）：到了某一回合、酒馆还没到曲线上的等级，
买得起升级时**只允许升级**；到点了却还买不起时不许把金币花在别处（刷新、冻结、英雄技能、购买、暗馈），
留钱升本；曲线之前的回合不强制。与旧规则（买得起「升级 + 最便宜商品」就立刻强制、到 5 本即停）的差别：
节奏跟人类一样按回合走，升本回合之间留出整回合的金币买牌；上限取曲线的最高一档。
"""

from __future__ import annotations

import os
from typing import Any, Dict, Tuple

import numpy as np

from hsbg.env.obs_std import (
    GLOBAL_FIELD_INDEX,
    GLOBAL_FIELD_SCALE,
    ITEM_COST,
    ITEM_PRESENT,
    SLICE_SHOP,
    N_SHOP,
    ITEM_F,
)
from hsbg.env.action_space_std import A_BUY, A_DARK_GIFT, A_FREEZE, A_HERO_POWER, A_REFRESH, A_UPGRADE

#: global 字段的归一化除数（与 `obs_std.GLOBAL_FIELD_SCALE` 一致）
_GOLD_SCALE = 10.0
_UPGRADE_SCALE = 10.0
#: item 价格的归一化除数（引擎 `obs.rs::push_item`: `cost as f32 / 5.0`）
_COST_SCALE = 5.0

_GOLD = int(GLOBAL_FIELD_INDEX["gold"])
_UPGRADE = int(GLOBAL_FIELD_INDEX["upgrade_price"])
_TIER = int(GLOBAL_FIELD_INDEX["tier"])
_TURN = int(GLOBAL_FIELD_INDEX["turn"])
#: tier 的归一化除数（`obs_std.GLOBAL_FIELD_SCALE["tier"]`）
_TIER_SCALE = 6.0
_TURN_SCALE = float(GLOBAL_FIELD_SCALE["turn"])

#: item 子块的跨距（`shop_items` 是 N_SHOP × ITEM_F 的扁平块）
_ITEM_STRIDE = int(ITEM_F)

#: 花金币的动作（到点买不起升级时先把钱留住）：刷新、冻结、英雄技能、暗馈、7 个购买槽。
#: 不碰取消、选择、打出、卖出、换位、结束回合这些不花金币的动作。
_SPEND_ACTIONS: Tuple[int, ...] = (int(A_REFRESH), int(A_FREEZE), int(A_HERO_POWER), int(A_DARK_GIFT)) \
    + tuple(range(int(A_BUY), int(A_BUY) + 8))


def cheapest_shop_item(features: Any) -> int:
    """商店里当下最便宜**存在**商品的价格（金币）；没有商品返回 0。"""
    f = np.asarray(features, dtype=np.float32).reshape(-1)
    base = int(SLICE_SHOP.start)
    best = 0
    for i in range(int(N_SHOP)):
        off = base + i * _ITEM_STRIDE
        if off + _ITEM_STRIDE > f.size:
            break
        if float(f[off + int(ITEM_PRESENT)]) <= 0.0:
            continue
        cost = int(round(float(f[off + int(ITEM_COST)]) * _COST_SCALE))
        if cost <= 0:
            continue
        best = cost if best == 0 else min(best, cost)
    return best


def _env_enabled() -> bool:
    return (os.environ.get("HSBRSIM_FORCE_UPGRADE", "") or "").strip() in ("1", "true", "yes")


def _env_max_tier() -> int:
    """``HSBRSIM_FORCE_UPGRADE_MAX_TIER``（评测侧与训练同源）；缺省 5，<=0 表示不限。"""
    raw = (os.environ.get("HSBRSIM_FORCE_UPGRADE_MAX_TIER", "") or "").strip()
    if not raw:
        return 5
    try:
        return int(float(raw))
    except (TypeError, ValueError):
        return 5


def parse_curve(spec: Any) -> Dict[int, int]:
    """``"6:3,8:4,10:5,12:6"`` → ``{6: 3, 8: 4, 10: 5, 12: 6}``（回合 → 该回合起必须达到的酒馆等级）。

    空串 / None → ``{}``（不按曲线强制）。回合须 ≥ 1、等级须在 1..7、回合不得重复，否则 ``ValueError``。
    """
    if spec is None:
        return {}
    if isinstance(spec, dict):
        return {int(k): int(v) for k, v in spec.items()}
    out: Dict[int, int] = {}
    for raw in str(spec).replace(";", ",").split(","):
        item = raw.strip()
        if not item:
            continue
        if ":" not in item:
            raise ValueError(f"强制升本的曲线应为 回合:等级，得到 {item!r}")
        turn_s, tier_s = item.split(":", 1)
        turn, tier = int(turn_s.strip()), int(tier_s.strip())
        if turn < 1 or not (1 <= tier <= 7):
            raise ValueError(f"强制升本的曲线非法：{item!r}")
        if turn in out:
            raise ValueError(f"强制升本的曲线回合重复：{turn}")
        out[turn] = tier
    return out


def format_curve(curve: Dict[int, int]) -> str:
    """曲线 → CLI / meta 用的字符串，按回合升序。"""
    return ",".join(f"{t}:{v}" for t, v in sorted(curve.items()))


def _env_curve() -> Dict[int, int]:
    """``HSBRSIM_FORCE_UPGRADE_CURVE``；没设或是空串 → ``{}``（旧规则）。非法格式抛 ``ValueError``（fail-fast）。"""
    return parse_curve((os.environ.get("HSBRSIM_FORCE_UPGRADE_CURVE", "") or "").strip())


class ForcedUpgradeGuard:
    """把「买得起升级 + 最便宜商品」时的动作强制成升级；给了曲线时按曲线的回合强制（见模块说明）。"""

    def __init__(self, cfg: Any = None) -> None:
        cfg_en = bool(getattr(cfg, "forced_upgrade", False)) if cfg is not None else False
        self.enabled = bool(cfg_en or _env_enabled())
        self.margin = float(getattr(cfg, "forced_upgrade_margin", 0.0) or 0.0) \
            if cfg is not None else 0.0
        _cfg_mt = getattr(cfg, "forced_upgrade_max_tier", None) if cfg is not None else None
        self.max_tier = int(_env_max_tier() if _cfg_mt is None else int(_cfg_mt))
        # 按曲线强制：上限取曲线的最高一档（覆盖 max_tier）
        self.curve: Dict[int, int] = _env_curve() if self.enabled else {}
        if self.curve:
            self.max_tier = max(self.curve.values())
        self.forced = 0          # 被强制升级的决策数
        self.skipped_high_tier = 0   # 已到 max_tier 而放行的次数（诊断用）
        self.checks = 0          # 满足条件但升级非法的次数（诊断用）
        self.saves = 0           # 到点买不起、屏蔽花金币动作的决策数（诊断用）

    # ── 判定 ────────────────────────────────────────────────────────────
    def required_tier(self, turn: int) -> int:
        """曲线在该回合要求达到的酒馆等级（曲线之前的回合是 0 = 不要求）。"""
        need = 0
        for t, tier in self.curve.items():
            if int(turn) >= int(t):
                need = max(need, int(tier))
        return need

    def _due(self, f: Any) -> bool:
        tier = int(round(float(f[_TIER]) * _TIER_SCALE))
        turn = int(round(float(f[_TURN]) * _TURN_SCALE))
        return self.required_tier(turn) > tier

    def should_force(self, features: Any) -> bool:
        f = np.asarray(features, dtype=np.float32).reshape(-1)
        if f.size <= max(_GOLD, _UPGRADE):
            return False
        if self.curve:
            # 按曲线：到点了就强制；升级项在 mask 里本身就意味着买得起
            return self._due(f)
        # 金币/升级价在游戏里都是整数：先取整，避免 float32 归一化误差
        # （例如 8/10*10 = 8.0000001 会把「8 > 8」误判为真）
        if int(self.max_tier) > 0:
            tier = int(round(float(f[_TIER]) * _TIER_SCALE))
            if tier >= int(self.max_tier):
                return False                  # 已到上限本数：不再强制（交给策略）
        gold = int(round(float(f[_GOLD]) * _GOLD_SCALE))
        upgrade = int(round(float(f[_UPGRADE]) * _UPGRADE_SCALE))
        if upgrade <= 0.0:
            return False                      # 已到最高本 / 无升级项
        cheapest = cheapest_shop_item(f)
        need = upgrade + (cheapest if cheapest > 0 else 0) + float(self.margin)
        return gold > need

    def rewrite(self, features: Any, mask: Any) -> Tuple[Any, bool]:
        """按规则改写 mask；返回 ``(mask, forced)``。关闭时原样返回。"""
        if not self.enabled:
            return mask, False
        m = np.asarray(mask)
        if m.ndim != 1 or int(A_UPGRADE) >= m.size:
            return mask, False
        if self.curve:
            return self._rewrite_curve(features, mask)
        if not bool(m[int(A_UPGRADE)]):
            return mask, False
        if not self.should_force(features):
            return mask, False
        out = np.zeros_like(m)
        out[int(A_UPGRADE)] = True
        self.forced += 1
        return out, True

    def _rewrite_curve(self, features: Any, mask: Any) -> Tuple[Any, bool]:
        """按曲线强制：到点了 → 升本合法就只许升本；还不合法（买不起 / 有待定选择）就不许花金币。"""
        f = np.asarray(features, dtype=np.float32).reshape(-1)
        if f.size <= _TURN or not self._due(f):
            return mask, False
        m = np.asarray(mask)
        if bool(m[int(A_UPGRADE)]):
            out = np.zeros_like(m)
            out[int(A_UPGRADE)] = True
            self.forced += 1
            return out, True
        out = m.copy()
        for a in _SPEND_ACTIONS:
            if a < out.size:
                out[a] = False
        if not bool(out.any()):
            return mask, False                 # 没有可花金币的动作（例如只有选择项）：原样放行
        if not np.array_equal(out, m):
            self.saves += 1
        return out, False

    def stats(self) -> dict:
        if not self.enabled:
            return {}
        out = {"forced_upgrade": int(self.forced),
               "forced_upgrade_margin": float(self.margin),
               "forced_upgrade_max_tier": int(self.max_tier)}
        if self.curve:
            out["forced_upgrade_curve"] = format_curve(self.curve)
            out["forced_upgrade_saves"] = int(self.saves)
        return out
