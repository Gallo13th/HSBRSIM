//! `content/upg372_tw3`（37.2 Timewarped 剩余缺口）的逐卡行为测试。
//!
//! 每张已实现的卡至少一条真实引擎路径；BLOCKED 的卡在模块里逐条写明原因，这里不测试。

mod common;
#[allow(unused_imports)]
use common::*;

use hsbg_engine::state::{Item, Pending};

const COIN: &str = "BG28_810"; // Tavern Coin: a Tavern spell
const GUARD: &str = "BG36_345"; // Suspicious Prisonguard: 3/3 typeless
const MECH: &str = "BG34_Giant_610t"; // 4/4 Magnetic Mech
const APPRENTICE: &str = "BG33_890t"; // 1/1 Murloc: casts its taught spell
const UNDERROT: &str = "BG36_116"; // Deathrattle: summon a 1/1 Tentacle; minions +1 Attack
const BAT: &str = "BG36_200"; // Rally: summon a 1/1 Beast

fn cast(g: &mut Game, id: &str) {
    give(g, 0, id);
    play_last(g, 0);
}

#[test]
fn goldrinns_chosen_casts_the_blessing_twice() {
    // "Deathrattle: Cast Goldrinn's Blessing twice."（金色：four times）
    // Goldrinn's Blessing（BG37_320）：你的野兽本局 +2/+2（无论在哪）。
    for (card, n) in [("BG34_Giant_362", 2), ("BG34_Giant_362_G", 4)] {
        let mut g = game(37_401);
        set_board(&mut g, 0, &[card]);
        let m = g.players[0].board[0].clone();
        g.with_recruit(0, |c| c.run_deathrattles(0, &m, 0));
        assert_eq!(
            g.players[0].stats.tavern_spells_cast, n,
            "{card}: Goldrinn's Blessing casts"
        );
        // 每次施放给野兽 +2/+2：新获得的野兽带 2n/2n。
        let beast = g.with_recruit(0, |c| c.new_minion(0, cid("BG36_200t")));
        assert_eq!(
            (beast.atk, beast.max_hp),
            (1 + 2 * n as i32, 1 + 2 * n as i32),
            "{card}: Beast bonus"
        );
    }
}

#[test]
fn stash_of_the_scribe_gets_two_or_four_stat_spells() {
    // "At the end of your turn, get 2 random Tavern spells that give stats."
    for (card, n) in [("BG34_Giant_603", 2), ("BG34_Giant_603_G", 4)] {
        let mut g = game(37_402);
        g.players[0].tier = 6;
        set_board(&mut g, 0, &[card]);
        g.with_recruit(0, |c| {
            c.run_board_hook(0, |s| s.end_of_turn, 1, "end of turn");
        });
        let spells: Vec<_> = g.players[0]
            .hand
            .iter()
            .filter_map(|h| match h.item {
                Item::Spell { card, .. } => Some(db().get(card)),
                _ => None,
            })
            .collect();
        assert_eq!(spells.len(), n, "{card}");
        for d in spells {
            assert_eq!(
                d.kind,
                hsbg_engine::cards::CardKind::TavernSpell,
                "{card}: a Tavern spell"
            );
            // "Gives stats" 口径与引擎 `upg372_new_b::STAT_SPELLS` 一致：既包括 +X/+Y 的加成
            // 法术，也包括 BG28_838 "Set a minion's stats to 20/20"。
            assert!(
                d.text.contains('+') || d.text.contains("Set a minion's stats"),
                "{card}: gives stats: {}",
                d.id
            );
            assert!(d.tier <= 6, "{card}: up to your Tier");
        }
    }
}

#[test]
fn magnetron_magnetizes_a_satellite_to_all_mechs_after_two_tavern_spells() {
    // "After you cast 2 Tavern spells, Magnetize a 4/4 Satellite to all your Mechs. (2 left!)"
    for (card, k) in [("BG34_Giant_610", 4), ("BG34_Giant_610_G", 8)] {
        let mut g = game(37_403);
        g.players[0].gold = 20;
        set_board(&mut g, 0, &[card, MECH]);
        let before = stats(&g, 0);
        cast(&mut g, COIN);
        assert_eq!(g.players[0].board[0].counter, 1, "{card}: 1 left");
        assert_eq!(stats(&g, 0), before, "{card}: not yet");
        cast(&mut g, COIN);
        let after = stats(&g, 0);
        assert_eq!(after[0], (before[0].0 + k, before[0].1 + k), "{card}: itself");
        assert_eq!(
            after[1],
            (before[1].0 + k, before[1].1 + k),
            "{card}: the other Mech"
        );
        assert_eq!(g.players[0].board[0].counter, 0, "{card}: 2 left again");
        // shown: [2, 4, 4, 2-counter]
        let shown = g.with_recruit(0, |c| {
            let m = c.new_minion(0, cid(card));
            let sh = hsbg_engine::script::Shown {
                side: 0,
                card: cid(card),
                golden: db().get(cid(card)).is_golden(),
                minion: Some(&m),
                data: 0,
            };
            hsbg_engine::script::script(cid(card))
                .and_then(|s| s.shown)
                .map(|f| f(c, &sh))
        });
        assert_eq!(shown, Some(vec![2, 4, 4, 2]), "{card}");
    }
}

#[test]
fn doppelganger_summons_and_gets_an_opponent_minion() {
    // "Deathrattle: Summon and get a minion from a random opponent's warband."
    for (card, n) in [("BG34_Giant_619", 1), ("BG34_Giant_619_G", 2)] {
        let mut g = game(37_404);
        set_board(&mut g, 0, &[card]);
        set_board(&mut g, 1, &[GUARD]);
        {
            let mut c = combat_ctx(&mut g);
            let e = c.boards[0][0].eid;
            c.destroy(e);
            c.resolve_deaths();
            let mine = &c.boards[0];
            assert_eq!(mine.len(), n, "{card}: summoned {n}");
            for m in mine {
                assert_eq!(m.card, cid(GUARD), "{card}: a warband minion");
            }
        }
        assert_eq!(
            g.players[0]
                .hand
                .iter()
                .filter(|h| h.item.card() == cid(GUARD))
                .count(),
            n,
            "{card}: got {n}"
        );
    }
}

#[test]
fn hologram_buffs_all_after_a_friendly_shield_is_lost() {
    // "Divine Shield. After a friendly minion loses Divine Shield, give your minions +3/+3
    // permanently."（金色 +6/+6）
    for (card, k) in [("BG34_Giant_656", 3), ("BG34_Giant_656_G", 6)] {
        let mut g = game(37_405);
        set_board(&mut g, 0, &[card, GUARD]);
        let before = stats(&g, 0);
        {
            let mut c = combat_ctx(&mut g);
            let guard = c.boards[0][1].eid;
            c.emit(hsbg_engine::event::Event::ShieldLost {
                side: 0,
                eid: guard,
                amount: 1,
            });
        }
        let after = stats(&g, 0);
        for i in 0..2 {
            assert_eq!(
                after[i],
                (before[i].0 + k, before[i].1 + k),
                "{card}: minion {i}"
            );
        }
    }
}

#[test]
fn raptor_triggers_played_deathrattle_and_rally_minions() {
    // "Whenever you play a Deathrattle or Rally minion, trigger its Deathrattles and Rallies."
    for (raptor, n) in [("BG37_Giant_500", 1), ("BG37_Giant_500_G", 2)] {
        // A Deathrattle minion: its Deathrattle summons a 1/1 Tentacle.
        let mut g = game(37_406);
        g.players[0].gold = 20;
        set_board(&mut g, 0, &[raptor]);
        give(&mut g, 0, UNDERROT);
        play_last(&mut g, 0);
        let tentacles = g.players[0]
            .board
            .iter()
            .filter(|m| db().normal_of(m.card) == cid("BGFYM_002t"))
            .count();
        assert_eq!(tentacles, n, "{raptor}: Deathrattle triggered {n} time(s)");
        // A Rally minion: its Rally summons a 1/1 Beast.
        let mut g = game(37_406);
        g.players[0].gold = 20;
        set_board(&mut g, 0, &[raptor]);
        give(&mut g, 0, BAT);
        play_last(&mut g, 0);
        let beasts = g.players[0]
            .board
            .iter()
            .filter(|m| m.card == cid("BG36_200t"))
            .count();
        assert_eq!(beasts, n, "{raptor}: Rally triggered {n} time(s)");
    }
}

#[test]
fn tidecaller_discovers_a_spell_and_a_murloc_teaches_it() {
    // "Activate (2): Discover a Tavern spell and get a 1/1 Murloc to teach that spell."
    for (card, n) in [("BG37_Giant_805", 1), ("BG37_Giant_805_G", 2)] {
        let mut g = game(37_407);
        g.players[0].gold = 20;
        g.players[0].tier = 6;
        set_board(&mut g, 0, &[card]);
        g.apply(0, Action::Activate(0)).unwrap();
        assert_eq!(g.players[0].gold, 18, "{card}: pays (2)");
        for _ in 0..n {
            assert!(
                matches!(g.players[0].pending.last(), Some(Pending::Discover { .. })),
                "{card}: a Discover is open"
            );
            g.apply(0, Action::Choose(0)).unwrap();
        }
        let murlocs: Vec<_> = g.players[0]
            .hand
            .iter()
            .filter_map(|h| h.item.as_minion())
            .filter(|m| m.card == cid(APPRENTICE))
            .collect();
        assert_eq!(murlocs.len(), n, "{card}: 1/1 Murlocs");
        for m in murlocs {
            assert_eq!((m.atk, m.max_hp), (1, 1), "{card}: 1/1");
            assert!(m.counter > 0, "{card}: taught a spell");
        }
        assert!(
            g.players[0].hand.iter().all(|h| h.item.as_minion().is_some()),
            "{card}: the Discovered spell is consumed (never in hand)"
        );
    }
}

#[test]
fn recyclebot_sells_a_satellite_with_the_bonus_keywords_and_stats() {
    // "When you sell this, get 2 Magnetic Satellites with this minion's Bonus Keywords and
    // stats."（金色：2 个金色卫星）
    for (card, sat) in [("BG37_Giant_170", "BG34_Giant_610t"), ("BG37_Giant_170_G", "BG34_Giant_610_Gt")] {
        let mut g = game(37_408);
        g.players[0].gold = 20;
        set_board(&mut g, 0, &[card]);
        {
            let m = &mut g.players[0].board[0];
            m.set_stats(7, 11);
            for k in [Kw::TAUNT, Kw::DIVINE_SHIELD, Kw::REBORN] {
                m.give(k);
            }
            m.give(Kw::STEALTH); // 37.2 起不是 Bonus Keyword
            m.give(Kw::POISONOUS); // 不是 Bonus Keyword
        }
        g.apply(0, Action::Sell(0)).unwrap();
        let sats: Vec<&hsbg_engine::state::Minion> = g.players[0]
            .hand
            .iter()
            .filter_map(|h| h.item.as_minion())
            .filter(|m| m.card == cid(sat))
            .collect();
        assert_eq!(sats.len(), 2, "{card}: 2 Satellites");
        for m in sats {
            assert_eq!((m.atk, m.max_hp), (7, 11), "{card}: the sold minion's stats");
            for k in [Kw::TAUNT, Kw::DIVINE_SHIELD, Kw::REBORN] {
                assert!(m.has(k), "{card}: keeps {k:?}");
            }
            assert!(!m.has(Kw::STEALTH), "{card}: Stealth is not a Bonus Keyword");
            assert!(!m.has(Kw::POISONOUS), "{card}: Poisonous is not a Bonus Keyword");
            assert!(m.has(Kw::MAGNETIC), "{card}: it is a Magnetic Satellite");
        }
    }
}
