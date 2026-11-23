"""B15 free 协议（唯一定义；评测与课程 launcher 共用）。

设计 §2：**free** = upgrade bias 0、comp W/keep/roll 0、comp_buy 0、forced 0、
rerank/search-teacher/action override 0、archetype/replication bias 0；只使用引擎
合法 mask。显式 ``0`` 必须压过继承 env；空 ban 必须 fail-fast，固定必禁 ID 是
代码常量，不能由待审输入/manifest 自报列表替代。
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Mapping, Optional

__all__ = [
    "BAN_TRINKET_REQUIRED",
    "FREE_REMOVE_ENV",
    "FREE_ZERO_ENV",
    "apply_free_profile",
    "free_profile_env",
    "resolve_required_bans",
]

#: 唯一固定必禁饰品 ID（代码常量）
BAN_TRINKET_REQUIRED = "BG36_MagicItem_414"

#: free 必须清零的行为改写环境变量（显式 0 压过继承 env）
FREE_ZERO_ENV: Dict[str, str] = {
    "HSBRSIM_FORCE_UPGRADE": "0",
    "HSBRSIM_FORCE_UPGRADE_MAX_TIER": "0",
    "HSBRSIM_COMP_BUY_BIAS": "0",
    "HSBRSIM_COMP_BUY_PARTNER": "0",
    "HSBRSIM_COMP_BUY_PARTNER_MODE": "off",
    "HSBRSIM_COMP_BUY_PARTNER_MAX_PER_TURN": "0",
    "HSBRSIM_COMP_BUY_PARTNER_TIER_MIN": "0",
    "HSBRSIM_COMP_PLAN_W": "0",
    "HSBRSIM_COMP_PLAN_KEEP_W": "0",
    "HSBRSIM_COMP_PLAN_ROLL_W": "0",
    "HSBRSIM_COMP_PLAN_MODE": "soft",
    "HSBRSIM_COMP_PLAN_MUST_SOFT": "0",
    "HSBRSIM_UPGRADE_BIAS_W": "0",
    "HSBRSIM_COMP_RERANK_K": "0",
    "HSBRSIM_COMP_STEP_REWARD": "0",
    "HSBRSIM_COMP_REVIEW": "0",
}

#: free 必须删除（不能只置 0）的变量
FREE_REMOVE_ENV = ("HSBRSIM_COMP_PLAN_ONLY",)


def resolve_required_bans(raw: Any = None) -> List[str]:
    """ban 列表 fail-fast：空/缺失/不含固定必禁 ID 都报错。"""
    items = [str(x).strip() for x in str(raw or "").split(",") if str(x).strip()]
    if not items:
        raise ValueError("ban 列表为空；BG36_MagicItem_414 非可选")
    if BAN_TRINKET_REQUIRED not in items:
        raise ValueError(f"ban 列表缺少固定必禁 {BAN_TRINKET_REQUIRED}")
    return items


def apply_free_profile(env: Dict[str, str]) -> Dict[str, str]:
    """全 free：清掉**所有**行为改写（含 inherited HSBRSIM_COMP_BUY_BIAS）。"""
    for k in FREE_REMOVE_ENV:
        env.pop(k, None)
    for k, v in FREE_ZERO_ENV.items():
        env[k] = v
    return env


def free_profile_env(*, base: Optional[Mapping[str, str]] = None,
                     ban_ids: Optional[List[str]] = None) -> Dict[str, str]:
    """从环境解析出 free profile；返回新 dict，不改调用方 env。"""
    env: Dict[str, str] = dict(os.environ if base is None else base)
    raw = ",".join(ban_ids) if ban_ids is not None else env.get(
        "HSBRSIM_BAN_TRINKETS", BAN_TRINKET_REQUIRED)
    bans = resolve_required_bans(raw)
    env["HSBRSIM_BAN_TRINKETS"] = ",".join(bans)
    return apply_free_profile(env)
