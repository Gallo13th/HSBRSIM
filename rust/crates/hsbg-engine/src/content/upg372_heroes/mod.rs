//! 37.2.0 新卡脚本：真英雄 BG37_HERO_300 / BG37_HERO_301 与两个技能。
//!
//! 英雄卡本身是纯数据（`CardDef::hero_power` 链路由 p2_372 保证）；这里注册技能：
//! - BG37_HERO_300p Strategic Edge：Discover a Tier 1 minion（基础部分）。
//!   “每买一个随从提高 Tier”需要 `PlayerStats` 的**本回合**购买计数；当前只有
//!   游戏总计 `minions_bought`，无法忠实实现 → **部分 blocked**。
//! - BG37_HERO_301p Dawn of the Infinite：跳过首回合 + 访问 Major Timewarp + 买牌锁定
//!   直到花掉 45 Gold；需要引擎 flow 的“跳过招募回合/锁定购买”钩子，当前无 API →
//!   **blocked**（不注册半成品，避免英雄被误判为已实现）。
//!
//! 注册：`content/mod.rs` 已调用 `upg372_heroes::scripts()`；技能 id 直接作为卡 id 注册。

#![allow(unused_imports)]

use super::*;

pub fn scripts() -> Vec<(&'static str, Script)> {
    vec![
        // Strategic Edge: Discover a Tier 1 minion. (Improved by each minion bought this turn!)
        // 基础版固定 Tier 1；提升部分见文件头 blocked 说明。
        (
            "BG37_HERO_300p",
            Script {
                hero_power: Some(|c, me, _| {
                    c.discover_minion(me.side, me.card, 3, |d| {
                        d.kind == crate::cards::CardKind::Minion && d.tier <= 1
                    });
                }),
                ..E
            },
        ),
        // Dawn of the Infinite: BLOCKED（见文件头）。不注册空脚本，避免 `implemented()`
        // 把英雄/技能当成已完成；Lead 可在 flow 支持后在此文件补上。
    ]
}
