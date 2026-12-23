//! 37.2.0 Timewarped Tavern 第一批（`upg372_tw`）行为契约测试。
//!
//! 每张已实现卡至少一条真实引擎路径用例；随机效果通过收窄目标集合变成确定性断言。
//! 运行：cargo test --release -p hsbg-engine --test upg372_tw

mod common;

use common::*;
use hsbg_engine::event::{Event, PlayInfo};
use hsbg_engine::script::{Me, script};
use hsbg_engine::types::Mech;
use hsbg_engine::state::ShopSlot;

fn count_hand(g: &Game, p: PlayerId, id: &str) -> usize {
    let c = cid(id);
    g.players[p]
        .hand
        .iter()
        .filter(|h| h.item.card() == c)
        .count()
}

fn me_for(c: &Ctx, side: usize, eid: u32) -> Me {
    let m = c.minion(eid).unwrap();
    Me {
        side,
        eid,
        card: m.card,
        golden: m.golden,
        opt: 0,
        pos: 0,
        data: 0,
    }
}

fn play_info(card: &str, races: Races) -> PlayInfo {
    PlayInfo {
        source: 0,
        card: cid(card),
        races,
        atk: 1,
        tier: 1,
        golden: false,
        battlecry: false,
        repeated: false,
    }
}

// ══════════════════════════════════════════════════════════════════════
// 触发 / 经济
// ══════════════════════════════════════════════════════════════════════

#[test]
fn breakout_gives_a_lockbox_and_hastens_it() {
    let mut g = game(201);
    set_board(&mut g, 0, &["BG37_Giant_230"]);
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_230")).unwrap();
        (s.battlecry.unwrap())(c, me_for(c, 0, eid), 0);
    });
    assert_eq!(count_hand(&g, 0, "BG36_520t"), 1);
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_230")).unwrap();
        (s.rally.unwrap())(c, me_for(c, 0, eid), 0);
    });
    match &g.players[0].hand[0].item {
        Item::Spell { data, .. } => assert_eq!(*data, 4, "normal: 5 - 1 turn"),
        other => panic!("expected Lockbox, got {other:?}"),
    }

    let mut g = game(202);
    set_board(&mut g, 0, &["BG37_Giant_230_G"]);
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_230_G")).unwrap();
        (s.deathrattle.unwrap())(c, me_for(c, 0, eid));
        (s.deathrattle.unwrap())(c, me_for(c, 0, eid));
    });
    match &g.players[0].hand[0].item {
        Item::Spell { data, .. } => assert_eq!(*data, 3, "golden: first Lockbox 5, then -2 turns"),
        other => panic!("expected Lockbox, got {other:?}"),
    }
}

#[test]
fn fruit_vendor_activate_gives_bananas() {
    let mut g = game(203);
    set_board(&mut g, 0, &["BG37_Giant_301"]);
    g.players[0].gold = 0;
    g.apply(0, Action::Activate(0)).unwrap();
    assert_eq!(count_hand(&g, 0, "BG28_897"), 3);
    assert_eq!(g.players[0].gold, 0, "Activate (0) is free");

    let mut g = game(204);
    set_board(&mut g, 0, &["BG37_Giant_301_G"]);
    g.apply(0, Action::Activate(0)).unwrap();
    assert_eq!(count_hand(&g, 0, "BG28_897"), 6);
}

#[test]
fn prophet_of_the_boar_gets_and_plays_a_gem_on_quilboar_play() {
    let mut g = game(205);
    set_board(&mut g, 0, &["BG37_Giant_815"]);
    let eid = g.players[0].board[0].eid;
    let before = g.players[0].board[0].clone();
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_815")).unwrap();
        let ev = Event::Played {
            side: 0,
            eid: 0,
            played: play_info("BG20_100", Races::QUILBOAR),
        };
        (s.on_event.unwrap())(c, me_for(c, 0, eid), &ev);
    });
    assert_eq!(count_hand(&g, 0, "BG20_GEM"), 1);
    let m = &g.players[0].board[0];
    assert_eq!(m.gems, 1);
    assert!(m.atk > before.atk && m.hp > before.hp);

    let mut g = game(206);
    set_board(&mut g, 0, &["BG37_Giant_815_G"]);
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_815_G")).unwrap();
        let ev = Event::Played {
            side: 0,
            eid: 0,
            played: play_info("BG20_100", Races::QUILBOAR),
        };
        (s.on_event.unwrap())(c, me_for(c, 0, eid), &ev);
    });
    assert_eq!(count_hand(&g, 0, "BG20_GEM"), 2);
    assert_eq!(g.players[0].board[0].gems, 2);
}

// ══════════════════════════════════════════════════════════════════════
// 战斗 / 召唤
// ══════════════════════════════════════════════════════════════════════

#[test]
fn amalgadon_deathrattle_summons_plants() {
    let mut g = game(207);
    set_board(&mut g, 0, &["BG37_Giant_900"]);
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_900")).unwrap();
        (s.deathrattle.unwrap())(c, me_for(c, 0, eid));
    });
    let plants: Vec<_> = g.players[0]
        .board
        .iter()
        .filter(|m| m.card == cid("BG_UNG_999t2t1"))
        .collect();
    assert_eq!(plants.len(), 2);
    assert!(plants.iter().all(|m| (m.atk, m.hp) == (1, 1)));

    let mut g = game(208);
    set_board(&mut g, 0, &["BG37_Giant_900_G"]);
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_900_G")).unwrap();
        (s.deathrattle.unwrap())(c, me_for(c, 0, eid));
    });
    assert_eq!(
        g.players[0]
            .board
            .iter()
            .filter(|m| m.card == cid("BG_UNG_999t2t1"))
            .count(),
        4
    );
}

#[test]
fn bubblebot_shields_neighbours_and_adds_hits_to_existing_shields() {
    let mut g = game(209);
    set_board(&mut g, 0, &["BG20_100", "BG37_Giant_172", "BG20_100"]);
    g.players[0].board[0].give(Kw::DIVINE_SHIELD);
    let mut c = combat_ctx(&mut g);
    c.run_board_hook(0, |s| s.start_of_combat, 1, "test SoC");
    let b = &c.boards[0];
    assert_eq!(b[0].shield_hits, 3, "existing shield: +2 hits");
    assert!(b[2].has(Kw::DIVINE_SHIELD));
    assert_eq!(b[2].shield_hits, 1);

    let mut g = game(210);
    set_board(&mut g, 0, &["BG20_100", "BG37_Giant_172_G", "BG20_100"]);
    g.players[0].board[0].give(Kw::DIVINE_SHIELD);
    let mut c = combat_ctx(&mut g);
    c.run_board_hook(0, |s| s.start_of_combat, 1, "test SoC");
    assert_eq!(c.boards[0][0].shield_hits, 4, "golden: +3 hits");
}

#[test]
fn eye_of_gorath_gains_deity_stats_at_start_of_combat() {
    let mut g = game(211);
    set_board(&mut g, 0, &["BG37_Giant_534"]);
    let base = stats(&g, 0)[0];
    let deity = g.players[0].deity.clone().unwrap();
    let mut c = combat_ctx(&mut g);
    c.run_board_hook(0, |s| s.start_of_combat, 1, "test SoC");
    assert_eq!(
        (c.boards[0][0].atk, c.boards[0][0].hp),
        (base.0 + deity.atk, base.1 + deity.hp)
    );

    let mut g = game(212);
    set_board(&mut g, 0, &["BG37_Giant_534_G"]);
    let base = stats(&g, 0)[0];
    let deity = g.players[0].deity.clone().unwrap();
    let mut c = combat_ctx(&mut g);
    c.run_board_hook(0, |s| s.start_of_combat, 1, "test SoC");
    assert_eq!(
        (c.boards[0][0].atk, c.boards[0][0].hp),
        (base.0 + 2 * deity.atk, base.1 + 2 * deity.hp)
    );
}

// ══════════════════════════════════════════════════════════════════════
// 目标 / 激活
// ══════════════════════════════════════════════════════════════════════

#[test]
fn ball_of_minions_gives_its_stats() {
    let mut g = game(213);
    set_board(&mut g, 0, &["BG37_Giant_901", "BG20_100"]);
    g.players[0].gold = 5;
    let (src, target) = (stats(&g, 0)[0], stats(&g, 0)[1]);
    g.apply(0, Action::Activate(0)).unwrap();
    let Some(Pending::Target { options, .. }) = g.players[0].pending.last().cloned() else {
        panic!("Activate should ask for a friendly target")
    };
    let t = g.players[0].board[1].eid;
    let i = options.iter().position(|e| *e == t).unwrap();
    g.apply(0, Action::Choose(i)).unwrap();
    assert_eq!(stats(&g, 0)[1], (target.0 + src.0, target.1 + src.1));
}

#[test]
fn mosher_gives_health_and_resilient_to_another_demon() {
    let mut g = game(214);
    set_board(&mut g, 0, &["BG37_Giant_502", "BG35_150t"]);
    g.players[0].gold = 5;
    let hp = stats(&g, 0)[1].1;
    g.apply(0, Action::Activate(0)).unwrap();
    let Some(Pending::Target { options, .. }) = g.players[0].pending.last().cloned() else {
        panic!("Activate should ask for another Demon")
    };
    let t = g.players[0].board[1].eid;
    let i = options.iter().position(|e| *e == t).unwrap();
    g.apply(0, Action::Choose(i)).unwrap();
    assert_eq!(stats(&g, 0)[1].1, hp + 15);
    assert!(g.players[0].board[1].has(Kw::RESILIENT));
}

#[test]
fn nether_construct_doubles_tavern_stats() {
    let mut g = game(215);
    set_board(&mut g, 0, &["BG37_Giant_831"]);
    let m1 = minion(&mut g, 0, "BG20_100");
    let m2 = minion(&mut g, 0, "BG35_150t");
    let before = [(m1.atk, m1.hp), (m2.atk, m2.hp)];
    g.players[0].shop = vec![
        ShopSlot::new(m1.eid, Item::Minion(m1)),
        ShopSlot::new(m2.eid, Item::Minion(m2)),
    ];
    g.players[0].gold = 5;
    g.apply(0, Action::Activate(0)).unwrap();
    for (slot, (a, h)) in g.players[0].shop.iter().zip(before) {
        let m = match &slot.item {
            Item::Minion(m) => m,
            _ => panic!("expected a Tavern minion"),
        };
        assert_eq!((m.atk, m.hp), (2 * a, 2 * h));
    }
}

#[test]
fn mirror_mage_gets_plain_copies_of_non_timewarped_minions() {
    let mut g = game(216);
    set_board(&mut g, 0, &["BG37_Giant_826", "BG20_100"]);
    g.apply(0, Action::Activate(0)).unwrap();
    assert_eq!(count_hand(&g, 0, "BG20_100"), 1);

    let mut g = game(217);
    set_board(&mut g, 0, &["BG37_Giant_826_G", "BG20_100"]);
    g.apply(0, Action::Activate(0)).unwrap();
    assert_eq!(count_hand(&g, 0, "BG20_100"), 2);
}

#[test]
fn slinger_makes_another_murloc_golden() {
    let mut g = game(218);
    set_board(&mut g, 0, &["BG37_Giant_801", "BG37_Giant_805"]);
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_801")).unwrap();
        (s.battlecry.unwrap())(c, me_for(c, 0, eid), 0);
    });
    assert_eq!(g.players[0].board[1].card, cid("BG37_Giant_805_G"));
    assert!(g.players[0].board[1].golden);
}

// ══════════════════════════════════════════════════════════════════════
// 获取卡牌
// ══════════════════════════════════════════════════════════════════════

#[test]
fn mount_gives_a_dragonstorm_on_each_trigger() {
    let mut g = game(219);
    set_board(&mut g, 0, &["BG37_Giant_400"]);
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_400")).unwrap();
        (s.battlecry.unwrap())(c, me_for(c, 0, eid), 0);
        (s.deathrattle.unwrap())(c, me_for(c, 0, eid));
        (s.rally.unwrap())(c, me_for(c, 0, eid), 0);
    });
    assert_eq!(count_hand(&g, 0, "BG37_311"), 3);

    let mut g = game(220);
    set_board(&mut g, 0, &["BG37_Giant_400_G"]);
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_400_G")).unwrap();
        (s.battlecry.unwrap())(c, me_for(c, 0, eid), 0);
    });
    assert_eq!(count_hand(&g, 0, "BG37_311"), 2);
}

#[test]
fn sweet_tooth_gives_corrupted_coins() {
    let mut g = game(221);
    set_board(&mut g, 0, &["BG37_Giant_535"]);
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_535")).unwrap();
        (s.battlecry.unwrap())(c, me_for(c, 0, eid), 0);
        (s.deathrattle.unwrap())(c, me_for(c, 0, eid));
    });
    assert_eq!(count_hand(&g, 0, "BG36_303"), 2);
}

#[test]
fn thunder_knight_gives_command_the_elements() {
    let mut g = game(222);
    set_board(&mut g, 0, &["BG37_Giant_830"]);
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_830")).unwrap();
        (s.battlecry.unwrap())(c, me_for(c, 0, eid), 0);
        (s.deathrattle.unwrap())(c, me_for(c, 0, eid));
    });
    assert_eq!(count_hand(&g, 0, "BG37_894"), 2);
}

// ══════════════════════════════════════════════════════════════════════
// 关键词 / 反弃牌
// ══════════════════════════════════════════════════════════════════════

#[test]
fn bronze_gatekeeper_is_magnetic_resilient() {
    assert!(script(cid("BG37_Giant_532")).is_some());
    let d = db().get(cid("BG37_Giant_532"));
    assert!(d.kw.has(Kw::MAGNETIC));
    assert!(d.kw.has(Kw::RESILIENT));
}

#[test]
fn converter_gives_deity_stats_improved_by_discards() {
    let mut g = game(223);
    set_board(&mut g, 0, &["BG37_Giant_528"]);
    let before = g.players[0].deity.clone().unwrap();
    g.players[0].stats.cards_discarded = 2;
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_528")).unwrap();
        (s.deathrattle.unwrap())(c, me_for(c, 0, eid));
    });
    let after = g.players[0].deity.clone().unwrap();
    assert_eq!((after.atk, after.hp), (before.atk + 12, before.hp + 12));
}

#[test]
fn flat_tusk_plays_gems_on_quilboar_every_five_gold() {
    let mut g = game(224);
    set_board(&mut g, 0, &["BG37_Giant_810", "BG20_100"]);
    let eid = g.players[0].board[0].eid;
    let before = stats(&g, 0)[1];
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_810")).unwrap();
        let ev = Event::GoldSpent { side: 0, amount: 5 };
        (s.on_event.unwrap())(c, me_for(c, 0, eid), &ev);
    });
    assert_eq!(stats(&g, 0)[1], (before.0 + 1, before.1 + 1));
    assert_eq!(g.players[0].board[0].counter, 0);
}

#[test]
fn gem_smuggler_plays_gems_on_other_minions() {
    let mut g = game(225);
    set_board(&mut g, 0, &["BG37_Giant_812", "BG20_100", "BG35_150t"]);
    let eid = g.players[0].board[0].eid;
    let before = stats(&g, 0);
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_812")).unwrap();
        (s.battlecry.unwrap())(c, me_for(c, 0, eid), 0);
    });
    assert_eq!(stats(&g, 0)[0], before[0], "source itself is not hit");
    assert_eq!(stats(&g, 0)[1], (before[1].0 + 2, before[1].1 + 2));
    assert_eq!(stats(&g, 0)[2], (before[2].0 + 2, before[2].1 + 2));
}

// ══════════════════════════════════════════════════════════════════════
// Batch 2: 触发 / 经济 / 弃牌
// ══════════════════════════════════════════════════════════════════════

#[test]
fn assistant_adds_fodder_to_the_next_three_refreshes() {
    let mut g = game(230);
    set_board(&mut g, 0, &["BG37_Giant_304"]);
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_304")).unwrap();
        (s.battlecry.unwrap())(c, me_for(c, 0, eid), 0);
    });
    assert_eq!(g.players[0].fodder_queue.len(), 3);
    assert!(g.players[0].fodder_queue.iter().all(|n| *n == 1));

    let mut g = game(231);
    set_board(&mut g, 0, &["BG37_Giant_304_G"]);
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_304_G")).unwrap();
        (s.rally.unwrap())(c, me_for(c, 0, eid), 0);
    });
    assert!(g.players[0].fodder_queue.iter().all(|n| *n == 2));
}

#[test]
fn contortionist_buffs_tavern_spells() {
    let mut g = game(232);
    set_board(&mut g, 0, &["BG37_Giant_806"]);
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_806")).unwrap();
        (s.rally.unwrap())(c, me_for(c, 0, eid), 0);
    });
    assert_eq!(
        (g.players[0].stats.spell_atk, g.players[0].stats.spell_hp),
        (1, 1)
    );

    let mut g = game(233);
    set_board(&mut g, 0, &["BG37_Giant_806_G"]);
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_806_G")).unwrap();
        (s.rally.unwrap())(c, me_for(c, 0, eid), 0);
    });
    assert_eq!(
        (g.players[0].stats.spell_atk, g.players[0].stats.spell_hp),
        (2, 2)
    );
}

#[test]
fn cub_gives_goldrinns_blessing() {
    let mut g = game(234);
    set_board(&mut g, 0, &["BG37_Giant_302"]);
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_302")).unwrap();
        (s.deathrattle.unwrap())(c, me_for(c, 0, eid));
    });
    assert_eq!(count_hand(&g, 0, "BG37_320"), 1);

    let mut g = game(235);
    set_board(&mut g, 0, &["BG37_Giant_302_G"]);
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_302_G")).unwrap();
        (s.deathrattle.unwrap())(c, me_for(c, 0, eid));
    });
    assert_eq!(count_hand(&g, 0, "BG37_320"), 2);
}

#[test]
fn avalanche_caller_sells_and_gains_stats_and_bonus_keywords() {
    let mut g = game(236);
    set_board(&mut g, 0, &["BG37_Giant_836", "BG20_100"]);
    g.players[0].board[1].give(Kw::DIVINE_SHIELD);
    let before = stats(&g, 0)[0];
    let (a, h) = stats(&g, 0)[1];
    g.apply(0, Action::Activate(0)).unwrap();
    let Some(Pending::Target { options, .. }) = g.players[0].pending.last().cloned() else {
        panic!("Activate should ask for a friendly minion to sell")
    };
    let t = g.players[0].board[1].eid;
    let i = options.iter().position(|e| *e == t).unwrap();
    g.apply(0, Action::Choose(i)).unwrap();
    assert_eq!(g.players[0].board.len(), 1, "sold minion is gone");
    assert_eq!(stats(&g, 0)[0], (before.0 + a, before.1 + h));
    assert!(g.players[0].board[0].has(Kw::DIVINE_SHIELD));
}

#[test]
fn clan_trainer_doubles_the_two_lowest_attack_minions() {
    let mut g = game(237);
    set_board(&mut g, 0, &["BG37_Giant_891", "BG20_100", "BG35_150t"]);
    // Make the highest-Attack minion distinct.
    g.players[0].board[0].atk = 9;
    let before = stats(&g, 0);
    g.players[0].gold = 5;
    g.apply(0, Action::Activate(0)).unwrap();
    let after = stats(&g, 0);
    assert_eq!(after[0], before[0], "highest Attack is not one of the two");
    assert_eq!(after[1], (2 * before[1].0, 2 * before[1].1));
    assert_eq!(after[2], (2 * before[2].0, 2 * before[2].1));
}

#[test]
fn morchie_discovers_a_two_cost_minor_timewarp_minion() {
    let mut g = game(238);
    set_board(&mut g, 0, &["BG37_Giant_899"]);
    g.players[0].gold = 9;
    g.apply(0, Action::Activate(0)).unwrap();
    assert!(matches!(
        g.players[0].pending.last(),
        Some(Pending::Discover { .. })
    ));
    g.apply(0, Action::Choose(0)).unwrap();
    let card = g.players[0].hand.last().unwrap().item.card();
    assert_eq!(db().get(card).cost, 2);
    assert!(db().get(card).is_minion());
}

#[test]
fn murozond_discovers_a_two_cost_major_timewarp_card() {
    let mut g = game(239);
    set_board(&mut g, 0, &["BG37_Giant_893"]);
    g.apply(0, Action::Activate(0)).unwrap();
    assert!(matches!(
        g.players[0].pending.last(),
        Some(Pending::Discover { .. })
    ));
    g.apply(0, Action::Choose(0)).unwrap();
    let card = g.players[0].hand.last().unwrap().item.card();
    assert_eq!(db().get(card).cost, 2);

    let mut g = game(240);
    set_board(&mut g, 0, &["BG37_Giant_893_G"]);
    g.apply(0, Action::Activate(0)).unwrap();
    g.apply(0, Action::Choose(0)).unwrap();
    assert!(matches!(
        g.players[0].pending.last(),
        Some(Pending::Discover { .. })
    ));
    g.apply(0, Action::Choose(0)).unwrap();
    assert_eq!(g.players[0].hand.len(), 2);
}

#[test]
fn tickatus_discovers_a_tier_three_darkmoon_prize() {
    let mut g = game(241);
    set_board(&mut g, 0, &["BG37_Giant_897"]);
    g.players[0].gold = 5;
    g.apply(0, Action::Activate(0)).unwrap();
    assert!(matches!(
        g.players[0].pending.last(),
        Some(Pending::Discover { .. })
    ));
    g.apply(0, Action::Choose(0)).unwrap();
    let card = g.players[0].hand.last().unwrap().item.card();
    assert_eq!(db().get(card).prize_tier, 3);
}

#[test]
fn endurer_gives_resilient_until_next_turn_with_a_turn_limit() {
    let mut g = game(242);
    set_board(&mut g, 0, &["BG37_Giant_811", "BG20_100"]);
    let eid = g.players[0].board[0].eid;
    let target = g.players[0].board[1].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_811")).unwrap();
        for _ in 0..4 {
            let ev = Event::GemPlayed { side: 0, target };
            (s.on_event.unwrap())(c, me_for(c, 0, eid), &ev);
        }
    });
    assert_eq!(g.players[0].board[0].counter, 3, "only 3 uses per turn");
    assert!(g.players[0].board[1].has(Kw::RESILIENT));
    assert!(g.players[0].board[1].temp_kw.has(Kw::RESILIENT));
}

#[test]
fn voidpriest_copies_discarded_cards_with_a_turn_limit() {
    let mut g = game(243);
    set_board(&mut g, 0, &["BG37_Giant_529"]);
    let eid = g.players[0].board[0].eid;
    let card = cid("BG20_100");
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_529")).unwrap();
        for _ in 0..4 {
            let ev = Event::Discarded {
                side: 0,
                card,
                atk: 2,
                hp: 1,
                kw: Kw::DIVINE_SHIELD,
            };
            (s.on_event.unwrap())(c, me_for(c, 0, eid), &ev);
        }
    });
    assert_eq!(count_hand(&g, 0, "BG20_100"), 3);
    assert_eq!(g.players[0].board[0].counter, 3);
}

#[test]
fn replicator_discards_right_most_cards_and_summons_itself() {
    let mut g = game(244);
    set_board(&mut g, 0, &["BG37_515"]);
    give(&mut g, 0, "BG20_100");
    give(&mut g, 0, "BG35_150t");
    let eid = g.players[0].board[0].eid;
    let me = {
        let m = g.players[0].board[0].clone();
        Me {
            side: 0,
            eid,
            card: m.card,
            golden: m.golden,
            opt: 0,
            pos: 0,
            data: 0,
        }
    };
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_515")).unwrap();
        (s.deathrattle.unwrap())(c, me);
    });
    assert!(g.players[0].hand.is_empty());
    assert_eq!(
        g.players[0]
            .board
            .iter()
            .filter(|m| m.card == cid("BG37_515"))
            .count(),
        2
    );
}

#[test]
fn sergeant_improves_after_gaining_attack() {
    let mut g = game(245);
    set_board(&mut g, 0, &["BG37_Giant_820", "BG20_100", "BG35_150t"]);
    let eid = g.players[0].board[0].eid;
    let before = stats(&g, 0);
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_820")).unwrap();
        if let Some(m) = c.minion_mut(eid) {
            m.atk += 1;
            m.peak_atk = m.atk - 1;
        }
        (s.on_stats.unwrap())(c, me_for(c, 0, eid));
        (s.deathrattle.unwrap())(c, me_for(c, 0, eid));
    });
    let after = stats(&g, 0);
    assert_eq!(after[1].1, before[1].1 + 6, "+3 base, improved once");
    assert_eq!(after[2].1, before[2].1 + 6);
    assert_eq!(after[0].1, before[0].1, "itself is not buffed");
}

#[test]
fn sanctifier_casts_sanctify_on_divine_shield_minions() {
    let mut g = game(246);
    set_board(&mut g, 0, &["BG37_Giant_171", "BG20_100"]);
    g.players[0].board[1].give(Kw::DIVINE_SHIELD);
    let eid = g.players[0].board[0].eid;
    let before = stats(&g, 0)[1].0;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_171")).unwrap();
        (s.end_of_turn.unwrap())(c, me_for(c, 0, eid));
    });
    // 1 base cast + 1 for the Divine Shield minion = 2 Sanctify (+4 Attack each).
    assert_eq!(stats(&g, 0)[1].0, before + 8);
}

#[test]
fn sabercat_gives_tavern_spells_attack_when_a_deathrattle_minion_dies() {
    let mut g = game(247);
    set_board(&mut g, 0, &["BG37_Giant_823"]);
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_823")).unwrap();
        let ev = Event::Died {
            side: 0,
            eid: 999,
            card: cid("BG37_Giant_302"),
            races: Races::BEAST,
        };
        (s.on_event.unwrap())(c, me_for(c, 0, eid), &ev);
    });
    assert_eq!(g.players[0].stats.spell_atk, 1);
}

#[test]
fn tour_group_buffs_minions_of_the_played_tier_or_higher() {
    let mut g = game(248);
    set_board(&mut g, 0, &["BG37_Giant_902", "BG20_100", "BG35_150t"]);
    let eid = g.players[0].board[0].eid;
    let before = stats(&g, 0);
    // BG37_Giant_171 is Tier 5, BG20_100 Tier 1, BG35_150t Tier 1.
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_902")).unwrap();
        let ev = Event::CardPlayed {
            side: 0,
            card: cid("BG37_Giant_171"),
            eid: 0,
        };
        (s.on_event.unwrap())(c, me_for(c, 0, eid), &ev);
    });
    let after = stats(&g, 0);
    assert_eq!(after[0], (before[0].0 + 2, before[0].1 + 2));
    assert_eq!(after[1], before[1]);
    assert_eq!(after[2], before[2]);
}

#[test]
fn kthir_discards_the_hand_and_buffs_per_card() {
    let mut g = game(249);
    set_board(&mut g, 0, &["BG37_Giant_526", "BG20_100"]);
    give(&mut g, 0, "BG20_100");
    give(&mut g, 0, "BG35_150t");
    give(&mut g, 0, "BG37_Giant_302");
    let before = stats(&g, 0)[1];
    g.apply(0, Action::Activate(0)).unwrap();
    assert!(g.players[0].hand.is_empty());
    assert_eq!(stats(&g, 0)[1], (before.0 + 15, before.1 + 15));
}

#[test]
fn engineer_triggers_friendly_end_of_turn_effects() {
    let mut g = game(250);
    set_board(&mut g, 0, &["BG37_Giant_401", "BG37_Giant_171", "BG20_100"]);
    g.players[0].board[2].give(Kw::DIVINE_SHIELD);
    let before = stats(&g, 0)[2].0;
    g.players[0].gold = 5;
    g.apply(0, Action::Activate(0)).unwrap();
    assert_eq!(stats(&g, 0)[2].0, before + 8);
}

#[test]
fn spawn_of_nzoth_gives_max_stats_to_the_deity() {
    let mut g = game(251);
    set_board(&mut g, 0, &["BG37_Giant_531"]);
    let eid = g.players[0].board[0].eid;
    let (a, h) = stats(&g, 0)[0];
    let before = g.players[0].deity.clone().unwrap();
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_531")).unwrap();
        (s.deathrattle.unwrap())(c, me_for(c, 0, eid));
    });
    let after = g.players[0].deity.clone().unwrap();
    assert_eq!((after.atk, after.hp), (before.atk + a, before.hp + h));
}

// ══════════════════════════════════════════════════════════════════════
// Batch 3
// ══════════════════════════════════════════════════════════════════════

#[test]
fn outpourer_casts_an_elemental_invocation_on_a_played_elemental() {
    let mut g = game(260);
    set_board(&mut g, 0, &["BG37_Giant_835", "BG20_100"]);
    let eid = g.players[0].board[0].eid;
    let target = g.players[0].board[1].eid;
    let before = g.players[0].stats.spells_cast;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_835")).unwrap();
        let ev = Event::Played {
            side: 0,
            eid: target,
            played: play_info("BG35_150t", Races::ELEMENTAL),
        };
        (s.on_event.unwrap())(c, me_for(c, 0, eid), &ev);
    });
    assert!(g.players[0].stats.spells_cast > before);
}

#[test]
fn cage_gnawer_casts_goldrinns_blessing_on_attacking_beast() {
    let mut g = game(261);
    set_board(&mut g, 0, &["BG37_Giant_303", "BG37_Giant_302"]);
    let eid = g.players[0].board[0].eid;
    let beast = g.players[0].board[1].eid;
    let before = g.players[0].stats.spells_cast;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_303")).unwrap();
        let ev = Event::Attacks {
            side: 0,
            attacker: beast,
            defender: 0,
        };
        (s.on_event.unwrap())(c, me_for(c, 0, eid), &ev);
    });
    assert!(g.players[0].stats.spells_cast > before);
}

#[test]
fn clunker_discovers_three_magnetic_mechs() {
    let mut g = game(262);
    set_board(&mut g, 0, &["BG37_Giant_533"]);
    g.players[0].gold = 5;
    g.apply(0, Action::Activate(0)).unwrap();
    for _ in 0..3 {
        assert!(matches!(
            g.players[0].pending.last(),
            Some(Pending::Discover { .. })
        ));
        g.apply(0, Action::Choose(0)).unwrap();
    }
    assert_eq!(g.players[0].hand.len(), 3);
    for h in &g.players[0].hand {
        let d = db().get(h.item.card());
        assert!(d.is_minion() && d.races.intersects(Races::MECH) && d.kw.has(Kw::MAGNETIC));
    }
}

#[test]
fn deliverer_discovers_a_golden_tier_four_minion() {
    let mut g = game(263);
    set_board(&mut g, 0, &["BG37_Giant_232"]);
    g.players[0].gold = 5;
    g.apply(0, Action::Activate(0)).unwrap();
    assert!(matches!(
        g.players[0].pending.last(),
        Some(Pending::Discover { .. })
    ));
    g.apply(0, Action::Choose(0)).unwrap();
    let card = g.players[0].hand.last().unwrap().item.card();
    assert_eq!(db().get(card).tier, 4);
    assert!(db().get(card).is_golden());
}

#[test]
fn necromancer_discards_and_gives_leftmost_aberration_reborn() {
    let mut g = game(264);
    set_board(&mut g, 0, &["BG37_Giant_520", "BG20_100"]);
    give(&mut g, 0, "BG35_150t");
    g.apply(0, Action::Activate(0)).unwrap();
    assert!(matches!(
        g.players[0].pending.last(),
        Some(Pending::Target { .. })
    ));
    g.apply(0, Action::Choose(0)).unwrap();
    assert!(g.players[0].hand.is_empty());
    assert!(g.players[0].board[0].has(Kw::REBORN));
    assert!(!g.players[0].board[1].has(Kw::REBORN));
}

#[test]
fn reverber_drake_casts_echoing_roar_on_this_and_another() {
    let mut g = game(265);
    set_board(&mut g, 0, &["BG37_Giant_306", "BG20_100"]);
    g.apply(0, Action::Activate(0)).unwrap();
    assert!(matches!(
        g.players[0].pending.last(),
        Some(Pending::Target { .. })
    ));
    g.apply(0, Action::Choose(0)).unwrap();
    let attached: Vec<CardId> = g.players[0]
        .board
        .iter()
        .flat_map(|m| m.attached.iter().copied())
        .collect();
    assert!(attached.contains(&cid("BG28_814")));
}

#[test]
fn picky_eater_consumes_a_tavern_minion() {
    let mut g = game(266);
    set_board(&mut g, 0, &["BG37_Giant_305"]);
    let m = minion(&mut g, 0, "BG20_100");
    let (a, h) = (m.atk, m.hp);
    let before = stats(&g, 0)[0];
    g.players[0].shop = vec![ShopSlot::new(m.eid, Item::Minion(m))];
    g.apply(0, Action::Activate(0)).unwrap();
    assert!(matches!(
        g.players[0].pending.last(),
        Some(Pending::Target { .. })
    ));
    g.apply(0, Action::Choose(0)).unwrap();
    assert!(g.players[0].shop.is_empty());
    assert_eq!(stats(&g, 0)[0], (before.0 + a, before.1 + h));
}

#[test]
fn scrapsmith_gives_two_blood_gem_variants() {
    let mut g = game(267);
    set_board(&mut g, 0, &["BG37_Giant_816"]);
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_816")).unwrap();
        (s.battlecry.unwrap())(c, me_for(c, 0, eid), 0);
        (s.deathrattle.unwrap())(c, me_for(c, 0, eid));
    });
    let gems: Vec<_> = g.players[0]
        .hand
        .iter()
        .filter(|h| db().get(h.item.card()).id.starts_with("BG20_GEM"))
        .collect();
    assert_eq!(gems.len(), 2);
}

#[test]
fn rylak_triggers_adjacent_battlecries() {
    let mut g = game(268);
    set_board(&mut g, 0, &["BG37_Giant_300", "BG36_520"]);
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_300")).unwrap();
        (s.deathrattle.unwrap())(c, me_for(c, 0, eid));
    });
    assert_eq!(count_hand(&g, 0, "BG36_520t"), 1);
}

#[test]
fn soldier_gives_stat_gains_to_the_deity() {
    let mut g = game(269);
    set_board(&mut g, 0, &["BG37_Giant_521"]);
    let eid = g.players[0].board[0].eid;
    let before = g.players[0].deity.clone().unwrap();
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_521")).unwrap();
        if let Some(m) = c.minion_mut(eid) {
            m.atk += 3;
            m.hp += 2;
        }
        (s.on_stats.unwrap())(c, me_for(c, 0, eid));
    });
    let after = g.players[0].deity.clone().unwrap();
    assert_eq!((after.atk, after.hp), (before.atk + 3, before.hp + 2));
}

#[test]
fn terrorguard_adds_fodders_to_next_refresh() {
    let mut g = game(270);
    set_board(&mut g, 0, &["BG37_Giant_503"]);
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_503")).unwrap();
        let ev = Event::SpellCast {
            side: 0,
            card: cid("BG28_897"),
            target: 0,
            tavern: true,
            data: 0,
            opt: 0,
        };
        (s.on_event.unwrap())(c, me_for(c, 0, eid), &ev);
    });
    assert_eq!(g.players[0].fodder_queue.first().copied(), Some(2));
}

#[test]
fn mecherel_regains_divine_shield_when_another_loses_it() {
    let mut g = game(271);
    set_board(&mut g, 0, &["BG37_181", "BG20_100"]);
    let eid = g.players[0].board[0].eid;
    let other = g.players[0].board[1].eid;
    g.players[0].board[0].remove(Kw::DIVINE_SHIELD);
    assert!(!g.players[0].board[0].has(Kw::DIVINE_SHIELD));
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_181")).unwrap();
        let ev = Event::ShieldLost {
            side: 0,
            eid: other,
            amount: 3,
        };
        (s.on_event.unwrap())(c, me_for(c, 0, eid), &ev);
    });
    assert!(g.players[0].board[0].has(Kw::DIVINE_SHIELD));
}

#[test]
fn nightmare_gives_another_undead_a_deathrattle_that_summons_one() {
    let mut g = game(272);
    set_board(&mut g, 0, &["BG37_Giant_822"]);
    give(&mut g, 0, "BG20_100");
    // Give a friendly Undead: use a known Undead minion.
    let mut target = minion(&mut g, 0, "BG31_147");
    target.races = Races::UNDEAD;
    g.players[0].board.push(target);
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_822")).unwrap();
        (s.deathrattle.unwrap())(c, me_for(c, 0, eid));
    });
    // The card's text: the target gains "Deathrattle: Summon a Timewarped Nightmare".
    let target = &g.players[0].board[1];
    assert!(target.gained_dr.is_empty());
    assert_eq!(target.summon_dr.len(), 1);
    assert_eq!((target.summon_dr[0].card, target.summon_dr[0].n), (cid("BG37_Giant_822"), 1));
}

#[test]
fn phalanx_buffs_one_minion_per_type_and_improves_on_no_type_plays() {
    let mut g = game(273);
    set_board(&mut g, 0, &["BG37_Giant_894", "BG20_100", "BG35_150t"]);
    let eid = g.players[0].board[0].eid;
    let before = stats(&g, 0);
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_894")).unwrap();
        let ev = Event::Played {
            side: 0,
            eid: 0,
            played: play_info("BG37_Giant_891", Races::NONE),
        };
        (s.on_event.unwrap())(c, me_for(c, 0, eid), &ev);
        (s.deathrattle.unwrap())(c, me_for(c, 0, eid));
    });
    let after = stats(&g, 0);
    assert_eq!(after[0], (before[0].0 + 4, before[0].1 + 4));
    assert_eq!(after[1], (before[1].0 + 4, before[1].1 + 4));
    assert_eq!(after[2], (before[2].0 + 4, before[2].1 + 4));
}

// ══════════════════════════════════════════════════════════════════════
// Batch 4
// ══════════════════════════════════════════════════════════════════════

#[test]
fn amalgam_of_the_deep_discovers_a_minion_of_the_chosen_type() {
    let mut g = game(280);
    set_board(&mut g, 0, &["BG37_Giant_911", "BG20_100"]);
    g.players[0].gold = 5;
    g.apply(0, Action::Activate(0)).unwrap();
    assert!(matches!(
        g.players[0].pending.last(),
        Some(Pending::Target { .. })
    ));
    g.apply(0, Action::Choose(0)).unwrap();
    assert!(matches!(
        g.players[0].pending.last(),
        Some(Pending::Discover { .. })
    ));
    g.apply(0, Action::Choose(0)).unwrap();
    let card = g.players[0].hand.last().unwrap().item.card();
    assert!(db().get(card).is_minion());
    assert!(db().get(card).races.intersects(Races::QUILBOAR));
}

#[test]
fn rot_gives_growing_oozes_twice_per_turn() {
    let mut g = game(281);
    set_board(&mut g, 0, &["BG37_Giant_524"]);
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_524")).unwrap();
        for _ in 0..3 {
            let ev = Event::SpellCast {
                side: 0,
                card: cid("BG28_897"),
                target: eid,
                tavern: true,
                data: 0,
                opt: 0,
            };
            (s.on_event.unwrap())(c, me_for(c, 0, eid), &ev);
        }
    });
    assert_eq!(count_hand(&g, 0, "BG36_305"), 2);
    assert_eq!(g.players[0].board[0].counter, 2);
}

#[test]
fn reflector_recasts_the_spell_on_the_left_neighbour() {
    let mut g = game(282);
    set_board(&mut g, 0, &["BG20_100", "BG35_150t", "BG37_Giant_896"]);
    let eid = g.players[0].board[2].eid;
    let target = g.players[0].board[1].eid;
    let before = stats(&g, 0);
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_896")).unwrap();
        let ev = Event::SpellCast {
            side: 0,
            card: cid("BG28_897"),
            target,
            tavern: true,
            data: 0,
            opt: 0,
        };
        (s.on_event.unwrap())(c, me_for(c, 0, eid), &ev);
    });
    assert_eq!(stats(&g, 0)[0], (before[0].0 + 2, before[0].1 + 2));
}

#[test]
fn sr_scout_discovers_a_tier_two_minion_with_a_dark_gift() {
    let mut g = game(283);
    g.turn = 12;
    g.gift_universe = vec![cid("BG36_MidGameEffect_000t13")];
    set_board(&mut g, 0, &["BG37_Giant_895"]);
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_895")).unwrap();
        (s.on_sell.unwrap())(c, me_for(c, 0, eid));
    });
    assert!(matches!(
        g.players[0].pending.last(),
        Some(Pending::Discover { .. })
    ));
    g.apply(0, Action::Choose(0)).unwrap();
    let card = g.players[0].hand.last().unwrap().item.card();
    assert_eq!(db().get(card).tier, 6);
}

#[test]
fn wallow_discovers_a_tier_four_plus_minion_of_the_most_common_type() {
    let mut g = game(284);
    g.gift_universe = vec![cid("BG36_MidGameEffect_000t13")];
    g.turn = 12;
    g.lobby_races = Races::QUILBOAR;
    set_board(&mut g, 0, &["BG37_Giant_892", "BG20_100"]);
    g.players[0].gold = 5;
    g.apply(0, Action::Activate(0)).unwrap();
    assert!(matches!(
        g.players[0].pending.last(),
        Some(Pending::Discover { .. })
    ));
    g.apply(0, Action::Choose(0)).unwrap();
    let card = g.players[0].hand.last().unwrap().item.card();
    assert!(db().get(card).is_minion());
    assert!(db().get(card).tier >= 4);
    assert!(db().get(card).races.intersects(Races::QUILBOAR));
}

#[test]
fn cutlassier_mission_completes_after_fifteen_card_additions() {
    let mut g = game(285);
    set_board(&mut g, 0, &["BG37_516"]);
    let eid = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_516")).unwrap();
        for _ in 0..15 {
            let ev = Event::CardAdded { side: 0, hid: 0 };
            (s.on_event.unwrap())(c, me_for(c, 0, eid), &ev);
        }
    });
    assert_eq!(g.players[0].stats.spell_atk, 5);
    assert_eq!(g.players[0].stats.spell_hp, 5);
    assert!(g.players[0].board[0].mission_done);
}

#[test]
fn muscle_o_tron_mission_doubles_its_stats_after_three_magnetizations() {
    let mut g = game(286);
    set_board(&mut g, 0, &["BG37_170"]);
    let eid = g.players[0].board[0].eid;
    let before = stats(&g, 0)[0];
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_170")).unwrap();
        for _ in 0..3 {
            let ev = Event::Magnetized {
                side: 0,
                host: eid,
                card: cid("BG37_Giant_532"),
            };
            (s.on_event.unwrap())(c, me_for(c, 0, eid), &ev);
        }
    });
    assert_eq!(stats(&g, 0)[0], (2 * before.0, 2 * before.1));
    assert!(g.players[0].board[0].mission_done);
}

#[test]
fn willbreaker_gives_a_linked_group_of_tavern_spells() {
    let mut g = game(287);
    set_board(&mut g, 0, &["BG37_Giant_522"]);
    g.players[0].gold = 5;
    g.apply(0, Action::Activate(0)).unwrap();
    assert_eq!(g.players[0].hand.len(), 3);
    let groups: Vec<_> = g.players[0].hand.iter().map(|h| h.group).collect();
    assert!(groups.iter().all(|x| *x != 0));
    assert!(groups.iter().all(|x| *x == groups[0]));
    assert_eq!(g.players[0].hand[0].group_left, 1);
}

#[test]
fn hardlight_gains_attack_when_a_friendly_shield_prevents_damage() {
    let mut g = game(288);
    set_board(&mut g, 0, &["BG37_176", "BG20_100"]);
    let eid = g.players[0].board[0].eid;
    let other = g.players[0].board[1].eid;
    let before = stats(&g, 0)[0].0;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_176")).unwrap();
        let ev = Event::ShieldLost {
            side: 0,
            eid: other,
            amount: 4,
        };
        (s.on_event.unwrap())(c, me_for(c, 0, eid), &ev);
    });
    assert_eq!(stats(&g, 0)[0].0, before + 4);
}

#[test]
fn tumor_gains_discarded_minion_stats_and_bonus_keywords() {
    let mut g = game(289);
    set_board(&mut g, 0, &["BG37_Giant_525"]);
    let eid = g.players[0].board[0].eid;
    let before = stats(&g, 0)[0];
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_525")).unwrap();
        let ev = Event::Discarded {
            side: 0,
            card: cid("BG20_100"),
            atk: 2,
            hp: 1,
            kw: Kw::DIVINE_SHIELD,
        };
        (s.on_event.unwrap())(c, me_for(c, 0, eid), &ev);
    });
    assert_eq!(stats(&g, 0)[0], (before.0 + 2, before.1 + 1));
    assert!(g.players[0].board[0].has(Kw::DIVINE_SHIELD));
}


#[test]
fn duke_auras_four_per_discarded_card() {
    let mut g = game(291);
    let m = minion(&mut g, 0, "BG37_Giant_523");
    g.players[0].stats.cards_discarded = 2;
    let st = g.players[0].stats.clone();
    let (a, h) = script(cid("BG37_Giant_523")).unwrap().aura.unwrap()(&st, &m);
    assert_eq!((a, h), (8, 8));

    let mut g = game(292);
    let m = minion(&mut g, 0, "BG37_Giant_523_G");
    g.players[0].stats.cards_discarded = 2;
    let st = g.players[0].stats.clone();
    let (a, h) = script(cid("BG37_Giant_523_G")).unwrap().aura.unwrap()(&st, &m);
    assert_eq!((a, h), (16, 16));
}

#[test]
fn looter_replaces_low_tier_tavern_minions_with_bounties() {
    let mut g = game(293);
    set_board(&mut g, 0, &["BG37_Giant_233"]);
    let mut m = minion(&mut g, 0, "BG20_100");
    g.with_recruit(0, |c| c.take_pool_copy(&mut m));
    let pooled = g.pool.get(cid("BG20_100"));
    g.players[0].shop = vec![ShopSlot::new(m.eid, Item::Minion(m))];
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_233")).unwrap();
        let me = Me {
            side: 0,
            eid: 0,
            card: cid("BG37_Giant_233"),
            golden: false,
            opt: 0,
            pos: 0,
            data: 0,
        };
        (s.on_fill_shop.unwrap())(c, me);
    });
    match &g.players[0].shop[0].item {
        Item::Spell { card, .. } => assert!(db().get(*card).id.starts_with("BG33_81")),
        other => panic!("expected a Bounty spell, got {other:?}"),
    }
    assert_eq!(g.pool.get(cid("BG20_100")), pooled + 1, "the minion's copy goes back");
}

#[test]
fn graverobber_gains_a_summon_deathrattle_until_next_turn() {
    let mut g = game(294);
    set_board(&mut g, 0, &["BG37_Giant_825", "BG20_100"]);
    let target = g.players[0].board[1].clone();
    g.apply(0, Action::Activate(0)).unwrap();
    assert!(matches!(g.players[0].pending.last(), Some(Pending::Target { .. })));
    g.apply(0, Action::Choose(0)).unwrap();
    assert_eq!(g.players[0].board.len(), 1);
    let dr = &g.players[0].board[0].summon_dr[0];
    assert_eq!((dr.card, dr.n), (target.card, 1));
    assert_eq!((dr.atk, dr.hp), (target.atk, target.hp));
    assert_eq!(dr.kw, target.kw);
    assert!(dr.until > g.turn, "until next turn");
}

#[test]
fn concierge_discounts_stat_giving_tavern_spells() {
    let mut g = game(295);
    set_board(&mut g, 0, &["BG37_Giant_231"]);
    let stat = cid("BG28_897");
    assert_eq!(g.spell_price(0, stat), (db().get(stat).cost - 1).max(0));
    let other = cid("BG28_810");
    assert_eq!(g.spell_price(0, other), db().get(other).cost);

    let mut g = game(296);
    set_board(&mut g, 0, &["BG37_Giant_231_G"]);
    assert_eq!(g.spell_price(0, stat), (db().get(stat).cost - 2).max(0));
}

#[test]
fn future_fighter_discounts_battlecry_tavern_minions() {
    let mut g = game(297);
    let m = minion(&mut g, 0, "BG20_100");
    assert!(db().get(m.card).mech.has(Mech::BATTLECRY));
    g.players[0].shop = vec![ShopSlot::new(m.eid, Item::Minion(m))];
    let before = g.slot_price(0, 0).unwrap().0;
    set_board(&mut g, 0, &["BG37_Giant_402"]);
    assert_eq!(g.slot_price(0, 0).unwrap().0, (before - 1).max(0));

    let mut g = game(298);
    let m = minion(&mut g, 0, "BG20_100");
    g.players[0].shop = vec![ShopSlot::new(m.eid, Item::Minion(m))];
    let before = g.slot_price(0, 0).unwrap().0;
    set_board(&mut g, 0, &["BG37_Giant_402_G"]);
    assert_eq!(g.slot_price(0, 0).unwrap().0, (before - 2).max(0));
}

#[test]
fn huhuran_triggers_the_played_deathrattle_and_rally_minion() {
    let mut g = game(295);
    set_board(&mut g, 0, &["BG37_Giant_500", "BG37_Giant_400"]);
    let played = g.players[0].board[1].eid;
    let hh = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let s = script(cid("BG37_Giant_500")).unwrap();
        let ev = Event::CardPlayed {
            side: 0,
            card: cid("BG37_Giant_400"),
            eid: played,
        };
        (s.on_event.unwrap())(c, me_for(c, 0, hh), &ev);
    });
    assert_eq!(count_hand(&g, 0, "BG37_311"), 2);
}

#[test]
fn traverser_triggers_a_chromadrakes_battlecry() {
    for seed in 300..320 {
        let mut g = game(seed);
        set_board(&mut g, 0, &["BG37_Giant_307"]);
        let before = (
            g.players[0].hand.len(),
            g.players[0].stats.spell_atk,
            g.players[0].stats.spell_hp,
            stats(&g, 0),
        );
        g.with_recruit(0, |c| {
            let s = script(cid("BG37_Giant_307")).unwrap();
            let me = me_for(c, 0, c.boards[0][0].eid);
            (s.end_of_turn.unwrap())(c, me);
        });
        let after = (
            g.players[0].hand.len(),
            g.players[0].stats.spell_atk,
            g.players[0].stats.spell_hp,
            stats(&g, 0),
        );
        if before != after {
            return;
        }
    }
    panic!("no Chromadrake Battlecry had a visible effect in 20 seeds");
}
