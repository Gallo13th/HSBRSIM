//! 37.2.0 新系统自带的卡脚本/钩子（`upg372_sys`）。
//!
//! 只放「系统级」内容：新 token（Growing Ooze、Echoing Roar 等）、只服务于新系统的
//! 玩家级钩子；普通新卡脚本放 `upg372_new_*` 模块。由 engine-372 维护；
//! 注册入口在 `content/mod.rs::all_scripts`。

#![allow(unused_imports)]

use super::*;

pub fn scripts() -> Vec<(&'static str, Script)> {
    vec![
        // Growing Ooze (BG36_305, 37.2 system token): "If you discard this, give your minions
        // and Deity +2/+1. Improve future Growing Oozes." It listens while in the hand; the
        // discard event is emitted after the card leaves it (me.eid is the old hand id).
        (
            "BG36_305",
            Script {
                on_event: Some(|c, me, e| {
                    if matches!(e, Event::Discarded { side, card, .. } if *side == me.side && *card == db().normal_of(me.card))
                    {
                        c.growing_ooze_discarded(me.side, me.g());
                        c.give_growing_ooze(me.side, 0);
                    }
                }),
                listens: ev::DISCARDED,
                listens_in_hand: true,
                ..E
            },
        ),
        // Vanessa the Ringleader (BG37_HERO_300p Strategic Edge): "Discover a Tier 1 minion.
        // (Improved by each minion you've bought this turn!)" -> Tier 1 + bought-this-turn.
        (
            "BG37_HERO_300p",
            Script {
                hero_power: Some(|c, me, _| {
                    let bought = c
                        .player_ref(me.side)
                        .map_or(0, |p| p.stats.minions_bought_turn.max(0));
                    let tier = (1 + bought).clamp(1, 6) as u8;
                    c.discover_minion(me.side, me.card, 3, |d| {
                        d.tier == tier && d.pools.minion
                    });
                }),
                ..E
            },
        ),
        // Eternus (BG37_HERO_301p Dawn of the Infinite): skip your first turn to visit the Major
        // Timewarp instead; lock the cards you buy until 45 Gold has been spent.
        (
            "BG37_HERO_301p",
            Script {
                on_attach: Some(|c, me| {
                    if let Some(p) = c.player(me.side) {
                        p.buy_lock_until_gold = 45;
                    }
                }),
                start_of_turn: Some(|c, me| {
                    if c.g.turn == 1 {
                        if let Some(p) = c.player(me.side) {
                            p.gold = 0;
                            p.skipping = true;
                        }
                        crate::content::timewarp::open(c, me.side, true);
                    }
                }),
                shown: Some(|c, sh| {
                    let left = c
                        .player_ref(sh.side)
                        .map_or(0, |p| p.buy_lock_until_gold);
                    vec![45, left]
                }),
                flags: flag::PASSIVE,
                hero_power_uses: 0,
                ..E
            },
        ),
    ]
}
