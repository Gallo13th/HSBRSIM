//! 37.2.0 新系统自带的卡脚本/钩子（`upg372_sys`）。
//!
//! 只放「系统级」内容：新 token（Growing Ooze、Echoing Roar 等）、只服务于新系统的
//! 玩家级钩子；普通新卡脚本放 `upg372_new_*` 模块。由 engine-372 维护；
//! 注册入口在 `content/mod.rs::all_scripts`。

#![allow(unused_imports)]

use super::*;

// ── 跨局/隐藏信息类卡（37.2 design gap 的引擎实现） ─────────────────────────────

/// 从 `cards` 里无放回随机抽至多 `n` 个不同的卡（Discover 选项）。
fn pick_distinct(c: &mut Ctx, cards: Vec<CardId>, n: usize) -> Vec<CardId> {
    let mut idx: Vec<usize> = (0..cards.len()).collect();
    for i in (1..idx.len()).rev() {
        let j = c.g.rng.below(i + 1);
        idx.swap(i, j);
    }
    let mut out: Vec<CardId> = Vec::new();
    for k in idx {
        let card = cards[k];
        if !out.contains(&card) {
            out.push(card);
        }
        if out.len() >= n {
            break;
        }
    }
    out
}

/// Timewarped Thief / Master Thief: Discover a minion from your warband *last game*.
/// 跨局快照由环境通过 `Game.set_last_warband` 注入；默认空（训练）时无目标、不发生任何事。
/// `set_stats = Some((a,h))` 时把选项的属性改为固定值（Thief: 20/20），关键词仍保留。
fn timewarped_thief(c: &mut Ctx, me: Me, set_stats: Option<(i32, i32)>) {
    let entries: Vec<crate::state::LastWarbandEntry> = c
        .player_ref(me.side)
        .map(|p| p.last_warband.clone())
        .unwrap_or_default();
    if entries.is_empty() {
        return;
    }
    let cards: Vec<CardId> = entries.iter().map(|e| e.card).collect();
    let chosen = pick_distinct(c, cards, 3);
    let mut opts: Vec<Item> = Vec::new();
    for card in chosen {
        let Some(e) = entries.iter().find(|e| e.card == card).copied() else {
            continue;
        };
        let mut m = c.new_minion(me.side, card);
        let (a, h) = set_stats.unwrap_or((e.atk, e.hp));
        m.set_stats(a, h);
        m.kw = Kw(e.kw);
        opts.push(Item::Minion(m));
    }
    c.offer_discover(me.side, me.card, opts);
}

/// Timewarped Holmes: Activate(0) — guess which minion is in your next opponent's warband.
/// 选项 = 该对手**上一次可见**战队里的至多 3 张卡；玩家选中的那张若仍在该对手当前的
/// 战队里，就获得一张复制（普通形态），否则猜测失败、什么都不拿。
fn holmes_activate(c: &mut Ctx, me: Me, _target: EntityId) {
    let Some(p) = c.player_ref(me.side) else {
        return;
    };
    let (Some(opp), false) = (p.next_opponent, p.next_is_ghost) else {
        return;
    };
    let cards: Vec<CardId> = c.g.players[opp].last_board.iter().map(|m| m.card).collect();
    let chosen = pick_distinct(c, cards, 3);
    if chosen.is_empty() {
        return;
    }
    let opts: Vec<Item> = chosen
        .into_iter()
        .map(|card| Item::Minion(c.new_minion(me.side, card)))
        .collect();
    c.offer_discover(me.side, me.card, opts);
}

/// Holmes 的猜测结算：选中且对手当前战队里确实有这张卡 → 保留复制；否则消耗掉。
fn holmes_pick(c: &mut Ctx, side: Side, source: CardId, item: Item) -> Option<Item> {
    if db().normal_of(source) != cid("BG37_Giant_910") {
        return Some(item);
    }
    let opp = c.player_ref(side).and_then(|p| p.next_opponent)?;
    let card = item.card();
    if c.g.players[opp].board.iter().any(|m| m.card == card) {
        Some(item)
    } else {
        None
    }
}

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
        // Timewarped Master Thief / Thief (37.2): Discover from the injected last-game warband.
        (
            "BG34_Treasure_902",
            Script {
                spell: Some(|c, me, _| timewarped_thief(c, me, None)),
                ..E
            },
        ),
        (
            "BG34_Treasure_966",
            Script {
                spell: Some(|c, me, _| {
                    let sd = &db().get(me.card).script_data;
                    let a = sd.first().copied().unwrap_or(20);
                    let h = sd.get(1).copied().unwrap_or(20);
                    timewarped_thief(c, me, Some((a, h)));
                }),
                ..E
            },
        ),
        // Timewarped Holmes (37.2): Activate(0) guess against the next opponent's warband.
        (
            "BG37_Giant_910",
            Script {
                activate: Some((0, TargetSpec::None, holmes_activate)),
                discover_pick: Some(holmes_pick),
                ..E
            },
        ),
    ]
}
