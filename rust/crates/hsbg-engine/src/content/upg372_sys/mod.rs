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
    ]
}
