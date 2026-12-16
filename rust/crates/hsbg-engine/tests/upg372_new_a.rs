//! 37.2.0 新入池随从批 A（ABERRATION/BEAST/DEMON/DRAGON/ELEMENTAL）行为契约测试。
//!
//! 每张已实现卡至少一条真实引擎路径用例（`Action::Play`/`Action::Activate`/事件/board hook），
//! 覆盖普通与金色的差异；随机效果通过收窄 `Game::spell_universe` 变成确定性断言。
//! 依赖新系统（Mission/TempDR/Beast 全局加成/英雄累计受伤/购买折扣）的 7 张卡暂不注册，
//! 见 `src/content/upg372_new_a/mod.rs` 头部 BLOCKED 清单。
//!
//! 运行：cargo test --release -p hsbg-engine --test upg372_new_a

mod common;

use common::*;
use hsbg_engine::cards::{CardKind, cid, db};
use hsbg_engine::content::CHROMADRAKES;
use hsbg_engine::event::Event;
use hsbg_engine::script::{Me, Shown, script};
use hsbg_engine::state::ShopSlot;

/// Player hand card ids, left to right.
fn hand_cards(g: &Game, p: PlayerId) -> Vec<CardId> {
    g.players[p].hand.iter().map(|h| h.item.card()).collect()
}

/// How many copies of `id` are in hand.
fn count_hand(g: &Game, p: PlayerId, id: &str) -> usize {
    let c = cid(id);
    g.players[p]
        .hand
        .iter()
        .filter(|h| h.item.card() == c)
        .count()
}

/// (attack, health) of the board minions with card `id`, left to right.
fn stats_of(g: &Game, p: PlayerId, id: &str) -> Vec<(i32, i32)> {
    let c = cid(id);
    g.players[p]
        .board
        .iter()
        .filter(|m| m.card == c)
        .map(|m| (m.atk, m.hp))
        .collect()
}

/// A `Me` for a minion already on `c`'s board.
fn me_of(c: &Ctx, side: usize, eid: u32) -> Me {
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


/// The numbers `Script::shown` reports for a fresh instance of `id`.
fn shown_numbers(g: &mut Game, p: PlayerId, id: &str) -> Vec<i32> {
    let card = cid(id);
    g.with_recruit(p, |c| {
        let m = c.new_minion(p, card);
        let sh = Shown {
            side: p,
            card,
            golden: db().get(card).normal.is_some(),
            minion: Some(&m),
            data: 0,
        };
        (script(card).unwrap().shown.unwrap())(c, &sh)
    })
}

/// The numbers `Script::shown` reports for the board minion `id`.
fn shown_board(g: &mut Game, p: PlayerId, id: &str) -> Vec<i32> {
    let card = cid(id);
    g.with_recruit(p, |c| {
        let m = c.boards[p]
            .iter()
            .find(|m| m.card == card)
            .cloned()
            .expect("on the board");
        let sh = Shown {
            side: p,
            card: m.card,
            golden: m.golden,
            minion: Some(&m),
            data: 0,
        };
        (script(card).unwrap().shown.unwrap())(c, &sh)
    })
}

fn avenge_of(id: &str) -> (u16, u16, hsbg_engine::script::Fx) {
    script(cid(id)).unwrap().avenge.unwrap()
}

// ══════════════════════════════════════════════════════════════════════
// ABERRATION
// ══════════════════════════════════════════════════════════════════════

#[test]
fn erupting_eyestalk_buffs_itself_and_deity_when_an_aberration_is_summoned() {
    let mut g = game(101);
    set_board(&mut g, 0, &["BG37_050"]);
    let deity = g.players[0].deity.clone().unwrap();

    g.with_recruit(0, |c| {
        c.summon_card(0, 1, cid("BGFYM_002t"), 1);
    });
    assert_eq!(stats(&g, 0)[0], (3, 7), "this gets +2/+1");
    let after = g.players[0].deity.clone().unwrap();
    assert_eq!((after.atk, after.hp), (deity.atk + 2, deity.hp + 1));

    // 金色数值在金色卡的 script_data 里：+4/+2。
    let mut g = game(102);
    set_board(&mut g, 0, &["BG37_050_G"]);
    let deity = g.players[0].deity.clone().unwrap();
    g.with_recruit(0, |c| {
        c.summon_card(0, 1, cid("BGFYM_002t"), 1);
    });
    assert_eq!(stats(&g, 0)[0], (6, 14));
    let after = g.players[0].deity.clone().unwrap();
    assert_eq!((after.atk, after.hp), (deity.atk + 4, deity.hp + 2));
}

#[test]
fn faceless_necromancer_activate_discards_and_gives_leftmost_aberration_reborn() {
    let mut g = game(103);
    set_board(&mut g, 0, &["BG37_512", "BGFYM_002t"]);
    let fodder = give(&mut g, 0, "BG20_100");
    g.players[0].gold = 5;
    g.apply(0, Action::Activate(0)).unwrap();
    let Some(Pending::Target { options, .. }) = g.players[0].pending.last().cloned() else {
        panic!("Activate (0): discard a card should ask for a hand target")
    };
    assert_eq!(options, vec![fodder]);
    g.apply(0, Action::Choose(0)).unwrap();
    assert!(g.players[0].hand.is_empty(), "the card is discarded");
    assert_eq!(g.players[0].gold, 5, "Activate (0) costs nothing");
    assert!(
        g.players[0].board[0].kw.has(Kw::REBORN),
        "the left-most Aberration (itself) gets Reborn until next turn"
    );
    assert!(!g.players[0].board[1].kw.has(Kw::REBORN));

    // 金色：2 left-most。
    let mut g = game(104);
    set_board(&mut g, 0, &["BG37_512_G", "BGFYM_002t", "BGFYM_002t"]);
    give(&mut g, 0, "BG20_100");
    g.players[0].gold = 5;
    g.apply(0, Action::Activate(0)).unwrap();
    g.apply(0, Action::Choose(0)).unwrap();
    assert!(g.players[0].board[0].kw.has(Kw::REBORN));
    assert!(g.players[0].board[1].kw.has(Kw::REBORN));
    assert!(!g.players[0].board[2].kw.has(Kw::REBORN));
}

#[test]
fn sickly_ooze_rally_gets_growing_ooze() {
    let mut g = game(105);
    set_board(&mut g, 0, &["BG37_521"]);
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| c.trigger_rally(0, e, 0));
    assert_eq!(count_hand(&g, 0, "BG36_305"), 1);

    let mut g = game(106);
    set_board(&mut g, 0, &["BG37_521_G"]);
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| c.trigger_rally(0, e, 0));
    assert_eq!(count_hand(&g, 0, "BG36_305"), 2, "golden: 2 Oozes");
}

#[test]
fn underrot_infestor_deathrattle_summons_tentacles_with_its_attack() {
    let mut g = game(107);
    set_board(&mut g, 0, &["BG37_051"]);
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        c.buff(e, 5, 0); // 6/4 -> 11 Attack
        c.trigger_deathrattles(0, e);
    });
    let tents = stats_of(&g, 0, "BGFYM_002t");
    assert_eq!(tents.len(), 2, "two 1/1 Tentacles");
    assert!(
        tents.iter().all(|(a, _)| *a == 12),
        "each gets this minion's 11 Attack on top of its 1: {tents:?}"
    );

    // 金色：4 只。
    let mut g = game(108);
    set_board(&mut g, 0, &["BG37_051_G"]);
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        c.buff(e, 5, 0);
        c.trigger_deathrattles(0, e);
    });
    assert_eq!(stats_of(&g, 0, "BGFYM_002t").len(), 4);
}

#[test]
fn vindictive_preacher_avenge_gives_deity_stats() {
    let (tn, tg, fx) = avenge_of("BG37_054");
    assert_eq!((tn, tg), (3, 3));
    let mut g = game(109);
    set_board(&mut g, 0, &["BG37_054"]);
    let e = g.players[0].board[0].eid;
    let d0 = g.players[0].deity.clone().unwrap();
    g.with_recruit(0, |c| {
        let me = me_of(c, 0, e);
        fx(c, me);
    });
    let d1 = g.players[0].deity.clone().unwrap();
    assert_eq!((d1.atk, d1.hp), (d0.atk + 7, d0.hp + 7));

    // 金色：+14/+14。
    let mut g = game(110);
    set_board(&mut g, 0, &["BG37_054_G"]);
    let e = g.players[0].board[0].eid;
    let d0 = g.players[0].deity.clone().unwrap();
    g.with_recruit(0, |c| {
        let me = me_of(c, 0, e);
        fx(c, me);
    });
    let d1 = g.players[0].deity.clone().unwrap();
    assert_eq!((d1.atk, d1.hp), (d0.atk + 14, d0.hp + 14));
}

#[test]
fn ominous_ooze_battlecry_and_deathrattle_get_growing_ooze() {
    let mut g = game(111);
    set_board(&mut g, 0, &["BG37_514"]);
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| c.trigger_battlecry_ext(0, e));
    assert_eq!(count_hand(&g, 0, "BG36_305"), 1);
    g.with_recruit(0, |c| c.trigger_deathrattles(0, e));
    assert_eq!(count_hand(&g, 0, "BG36_305"), 2);

    let mut g = game(112);
    set_board(&mut g, 0, &["BG37_514_G"]);
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| c.trigger_battlecry_ext(0, e));
    g.with_recruit(0, |c| c.trigger_deathrattles(0, e));
    assert_eq!(count_hand(&g, 0, "BG36_305"), 4, "golden: 2 + 2");
}

#[test]
fn shambling_shadowfiend_discards_the_card_and_its_neighbors_for_gold() {
    let mut g = game(113);
    set_board(&mut g, 0, &["BG37_052"]);
    let left = give(&mut g, 0, "BG20_100");
    let mid = give(&mut g, 0, "BG28_897");
    let right = give(&mut g, 0, "BG23_004");
    assert_ne!(left, mid);
    assert_ne!(mid, right);
    g.players[0].gold = 0;
    g.apply(0, Action::Activate(0)).unwrap();
    let Some(Pending::Target { options, .. }) = g.players[0].pending.last().cloned() else {
        panic!("Activate (0): discard a card")
    };
    let i = options.iter().position(|e| *e == mid).unwrap();
    g.apply(0, Action::Choose(i)).unwrap();
    assert!(g.players[0].hand.is_empty(), "card + both neighbors");
    assert_eq!(g.players[0].gold, 3, "1 Gold per discarded card");

    // 金色：每张 2 Gold。
    let mut g = game(114);
    set_board(&mut g, 0, &["BG37_052_G"]);
    give(&mut g, 0, "BG20_100");
    let mid = give(&mut g, 0, "BG28_897");
    give(&mut g, 0, "BG23_004");
    g.players[0].gold = 0;
    g.apply(0, Action::Activate(0)).unwrap();
    let Some(Pending::Target { options, .. }) = g.players[0].pending.last().cloned() else {
        panic!()
    };
    let i = options.iter().position(|e| *e == mid).unwrap();
    g.apply(0, Action::Choose(i)).unwrap();
    assert_eq!(g.players[0].gold, 6, "golden: 2 Gold each");
}

#[test]
fn tainted_tormentor_buffs_summoned_aberrations_improved_by_discards() {
    let mut g = game(115);
    set_board(&mut g, 0, &["BG37_049"]);
    g.with_recruit(0, |c| {
        c.summon_card(0, 1, cid("BGFYM_002t"), 1);
    });
    assert_eq!(stats_of(&g, 0, "BGFYM_002t"), vec![(4, 1)], "1/1 + 3 Attack");

    // 本局已弃 2 张：+3 × (1+2) = +9。
    g.players[0].stats.cards_discarded = 2;
    g.with_recruit(0, |c| {
        c.summon_card(0, 1, cid("BGFYM_002t"), 1);
    });
    assert!(
        stats_of(&g, 0, "BGFYM_002t").contains(&(10, 1)),
        "one Tentacle is 1 + 9: {:?}",
        stats_of(&g, 0, "BGFYM_002t")
    );

    // 金色基础 +6。
    let mut g = game(116);
    set_board(&mut g, 0, &["BG37_049_G"]);
    g.players[0].stats.cards_discarded = 2;
    g.with_recruit(0, |c| {
        c.summon_card(0, 1, cid("BGFYM_002t"), 1);
    });
    assert_eq!(stats_of(&g, 0, "BGFYM_002t"), vec![(19, 1)], "1 + 6×3");
}

#[test]
fn merciless_warden_avenge_hits_the_highest_health_enemy_for_its_attack() {
    let (tn, tg, fx) = avenge_of("BG37_510");
    assert_eq!((tn, tg), (4, 4));
    let mut g = game(117);
    set_board(&mut g, 0, &["BG37_510"]);
    set_board(&mut g, 1, &["BG20_100", "BG23_004"]);
    g.players[1].board[0].set_stats(2, 10);
    g.players[1].board[1].set_stats(1, 3);
    {
        let mut c = combat_ctx(&mut g);
        let e = c.boards[0][0].eid;
        let me = me_of(&c, 0, e);
        fx(&mut c, me);
        assert_eq!(c.boards[1][0].hp, 5, "highest Health takes Warden's 5 Attack");
        assert_eq!(c.boards[1][1].hp, 3, "the other enemy is untouched");
    }

    // 金色：打两次。
    let mut g = game(118);
    set_board(&mut g, 0, &["BG37_510_G"]);
    set_board(&mut g, 1, &["BG20_100", "BG23_004"]);
    g.players[1].board[0].set_stats(2, 20);
    g.players[1].board[1].set_stats(1, 3);
    {
        let mut c = combat_ctx(&mut g);
        let e = c.boards[0][0].eid;
        let me = me_of(&c, 0, e);
        fx(&mut c, me);
        assert_eq!(c.boards[1][0].hp, 0, "10 Attack twice: 20 -> 0");
        assert_eq!(c.boards[1][1].hp, 3);
    }
}

// ══════════════════════════════════════════════════════════════════════
// BEAST
// ══════════════════════════════════════════════════════════════════════

#[test]
fn young_mukla_battlecry_gets_tavern_dish_bananas() {
    let mut g = game(201);
    set_board(&mut g, 0, &["BG37_325"]);
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| c.trigger_battlecry_ext(0, e));
    assert_eq!(count_hand(&g, 0, "BG28_897"), 2);

    let mut g = game(202);
    set_board(&mut g, 0, &["BG37_325_G"]);
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| c.trigger_battlecry_ext(0, e));
    assert_eq!(count_hand(&g, 0, "BG28_897"), 4);
}

#[test]
fn flying_monkey_deathrattle_gets_tavern_dish_bananas() {
    let mut g = game(203);
    set_board(&mut g, 0, &["BG37_326"]);
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| c.trigger_deathrattles(0, e));
    assert_eq!(count_hand(&g, 0, "BG28_897"), 2);

    let mut g = game(204);
    set_board(&mut g, 0, &["BG37_326_G"]);
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| c.trigger_deathrattles(0, e));
    assert_eq!(count_hand(&g, 0, "BG28_897"), 4);
}

#[test]
fn great_wolf_cub_battlecry_and_great_direwolf_rally_get_goldrinns_blessing() {
    let mut g = game(205);
    set_board(&mut g, 0, &["BG37_322"]);
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| c.trigger_battlecry_ext(0, e));
    assert_eq!(count_hand(&g, 0, "BG37_320"), 1);

    let mut g = game(206);
    set_board(&mut g, 0, &["BG37_322_G"]);
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| c.trigger_battlecry_ext(0, e));
    assert_eq!(count_hand(&g, 0, "BG37_320"), 2);

    let mut g = game(207);
    set_board(&mut g, 0, &["BG37_327"]);
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| c.trigger_rally(0, e, 0));
    assert_eq!(count_hand(&g, 0, "BG37_320"), 1);

    let mut g = game(208);
    set_board(&mut g, 0, &["BG37_327_G"]);
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| c.trigger_rally(0, e, 0));
    assert_eq!(count_hand(&g, 0, "BG37_320"), 2);
}

#[test]
fn ucha_summons_a_monkey_improved_by_tavern_spells() {
    let mut g = game(209);
    set_board(&mut g, 0, &["BG37_330"]);
    g.players[0].stats.tavern_spells_cast = 2;
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| c.trigger_deathrattles(0, e));
    assert_eq!(
        stats_of(&g, 0, "BG37_330t"),
        vec![(6, 6)],
        "2/2 × (1 + 2 spells)"
    );

    let mut g = game(210);
    set_board(&mut g, 0, &["BG37_330_G"]);
    g.players[0].stats.tavern_spells_cast = 2;
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| c.trigger_deathrattles(0, e));
    assert_eq!(stats_of(&g, 0, "BG37_330t"), vec![(12, 12)], "4/4 × 3");
}

#[test]
fn ribbiting_magician_avenge_gives_tavern_spell_bonus() {
    let (tn, tg, fx) = avenge_of("BG37_323");
    assert_eq!((tn, tg), (3, 3));
    let mut g = game(211);
    set_board(&mut g, 0, &["BG37_323"]);
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let me = me_of(c, 0, e);
        fx(c, me);
    });
    assert_eq!(
        (g.players[0].stats.spell_atk, g.players[0].stats.spell_hp),
        (2, 1)
    );

    let mut g = game(212);
    set_board(&mut g, 0, &["BG37_323_G"]);
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        let me = me_of(c, 0, e);
        fx(c, me);
    });
    assert_eq!(
        (g.players[0].stats.spell_atk, g.players[0].stats.spell_hp),
        (4, 2)
    );
}

// ══════════════════════════════════════════════════════════════════════
// DEMON
// ══════════════════════════════════════════════════════════════════════

#[test]
fn hardy_felhound_has_resilient_and_takes_half_attack_damage() {
    let mut g = game(301);
    set_board(&mut g, 0, &["BG37_005"]);
    assert!(g.players[0].board[0].kw.has(Kw::RESILIENT), "keyword body");
    set_board(&mut g, 1, &["BG20_100"]);
    {
        let mut c = combat_ctx(&mut g);
        let d = c.boards[0][0].eid;
        let a = c.boards[1][0].eid;
        c.boards[1][0].set_stats(3, 3);
        hsbg_engine::combat::do_attack(&mut c, 1, a, d);
        // 3 Attack against a Resilient defender: ceil(3/2) = 2.
        assert_eq!(c.boards[0][0].hp, 2, "2/4 takes 2");
        assert_eq!(c.boards[1][0].hp, 1, "the attacker is not reduced (takes 2)");
    }

    // 金色：2/8。
    let mut g = game(302);
    set_board(&mut g, 0, &["BG37_005_G"]);
    set_board(&mut g, 1, &["BG20_100"]);
    {
        let mut c = combat_ctx(&mut g);
        let d = c.boards[0][0].eid;
        let a = c.boards[1][0].eid;
        c.boards[1][0].set_stats(3, 3);
        hsbg_engine::combat::do_attack(&mut c, 1, a, d);
        assert_eq!(c.boards[0][0].hp, 6, "2/8 takes 2");
    }
}

#[test]
fn nonchalant_napper_gets_a_random_tavern_spell_when_attacked() {
    let mut g = game(303);
    set_board(&mut g, 0, &["BG37_006"]);
    g.spell_universe = vec![cid("BG28_897")];
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        c.emit(Event::Attacks {
            side: 1,
            attacker: 0,
            defender: e,
        })
    });
    assert_eq!(count_hand(&g, 0, "BG28_897"), 1);

    let mut g = game(304);
    set_board(&mut g, 0, &["BG37_006_G"]);
    g.spell_universe = vec![cid("BG28_897")];
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        c.emit(Event::Attacks {
            side: 1,
            attacker: 0,
            defender: e,
        })
    });
    assert_eq!(count_hand(&g, 0, "BG28_897"), 2, "golden: 2 spells");
}

// ══════════════════════════════════════════════════════════════════════
// DRAGON
// ══════════════════════════════════════════════════════════════════════

#[test]
fn emerald_proto_whelp_gains_stats_at_end_of_turn() {
    let mut g = game(401);
    set_board(&mut g, 0, &["BG28_590"]);
    g.with_recruit(0, |c| {
        c.run_board_hook(0, |s| s.end_of_turn, 1, "test EOT")
    });
    assert_eq!(stats(&g, 0)[0], (1, 4), "0/3 + 1/+1");

    let mut g = game(402);
    set_board(&mut g, 0, &["BG28_590_G"]);
    g.with_recruit(0, |c| {
        c.run_board_hook(0, |s| s.end_of_turn, 1, "test EOT")
    });
    assert_eq!(stats(&g, 0)[0], (2, 8), "0/6 + 2/+2");
}

#[test]
fn timeless_mount_gets_echoing_roar_from_deathrattle_and_rally() {
    let mut g = game(403);
    set_board(&mut g, 0, &["BG37_304"]);
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| c.trigger_deathrattles(0, e));
    assert_eq!(count_hand(&g, 0, "BG28_814"), 1);
    g.with_recruit(0, |c| c.trigger_rally(0, e, 0));
    assert_eq!(count_hand(&g, 0, "BG28_814"), 2);

    let mut g = game(404);
    set_board(&mut g, 0, &["BG37_304_G"]);
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| c.trigger_deathrattles(0, e));
    g.with_recruit(0, |c| c.trigger_rally(0, e, 0));
    assert_eq!(count_hand(&g, 0, "BG28_814"), 4, "golden: 2 + 2");
}

#[test]
fn twilight_traverser_gets_random_chromadrakes_at_end_of_turn() {
    let mut g = game(405);
    set_board(&mut g, 0, &["BG37_012"]);
    g.with_recruit(0, |c| {
        c.run_board_hook(0, |s| s.end_of_turn, 1, "test EOT")
    });
    // Chromadrake token ids: BG34_634t .. BG34_638t。
    let all: Vec<CardId> = hand_cards(&g, 0);
    assert_eq!(all.len(), 1);
    let id = db().get(all[0]).id.clone();
    assert!(
        CHROMADRAKES.iter().any(|x| *x == id),
        "a Chromadrake, got {id}"
    );

    let mut g = game(406);
    set_board(&mut g, 0, &["BG37_012_G"]);
    g.with_recruit(0, |c| {
        c.run_board_hook(0, |s| s.end_of_turn, 1, "test EOT")
    });
    assert_eq!(hand_cards(&g, 0).len(), 2, "golden: 2 Chromadrakes");
}

#[test]
fn scaled_sovereign_activates_and_refreshes_after_a_dragon_is_played() {
    let mut g = game(407);
    set_board(&mut g, 0, &["BG37_011"]);
    g.players[0].gold = 5;
    g.apply(0, Action::Activate(0)).unwrap();
    assert_eq!(g.players[0].gold, 3, "Activate (2)");
    assert_eq!(g.players[0].board[0].activations, 1, "on cooldown");

    // "After you play a Dragon, refresh this."
    give(&mut g, 0, "BG28_590"); // 另一条龙
    play_last(&mut g, 0);
    assert_eq!(
        g.players[0].board[0].activations, 0,
        "playing a Dragon refreshes the Activate"
    );
}

// ══════════════════════════════════════════════════════════════════════
// ELEMENTAL
// ══════════════════════════════════════════════════════════════════════

#[test]
fn driftaway_djinni_gains_stats_when_a_friendly_minion_gains_a_bonus_keyword() {
    let mut g = game(501);
    set_board(&mut g, 0, &["BG37_887", "BGS_126"]);
    let other = g.players[0].board[1].eid;
    let before = stats(&g, 0)[0];
    g.with_recruit(0, |c| c.give_kw(other, Kw::TAUNT));
    assert_eq!(stats(&g, 0)[0], (before.0 + 3, before.1 + 4));

    let mut g = game(502);
    set_board(&mut g, 0, &["BG37_887_G", "BGS_126"]);
    let other = g.players[0].board[1].eid;
    let before = stats(&g, 0)[0];
    g.with_recruit(0, |c| c.give_kw(other, Kw::TAUNT));
    assert_eq!(stats(&g, 0)[0], (before.0 + 6, before.1 + 8), "golden: twice");
}

#[test]
fn tsunami_surfer_and_effusive_dancer_get_elemental_invocations() {
    let mut g = game(503);
    set_board(&mut g, 0, &["BG37_015"]);
    g.players[0].tier = 6; // 4 张 Invocation 覆盖 Tier 2/3/4/5
    g.spell_universe = vec![cid("BG37_892")];
    g.with_recruit(0, |c| {
        c.run_board_hook(0, |s| s.end_of_turn, 1, "test EOT")
    });
    assert_eq!(count_hand(&g, 0, "BG37_892"), 1);

    let mut g = game(504);
    set_board(&mut g, 0, &["BG37_015_G"]);
    g.players[0].tier = 6;
    g.spell_universe = vec![cid("BG37_892")];
    g.with_recruit(0, |c| {
        c.run_board_hook(0, |s| s.end_of_turn, 1, "test EOT")
    });
    assert_eq!(count_hand(&g, 0, "BG37_892"), 2, "golden: 2");

    // Effusive Dancer: Battlecry and Deathrattle 各一次（金色各两次）。
    let mut g = game(505);
    set_board(&mut g, 0, &["BG37_016"]);
    g.players[0].tier = 6;
    g.spell_universe = vec![cid("BG37_892")];
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| c.trigger_battlecry_ext(0, e));
    assert_eq!(count_hand(&g, 0, "BG37_892"), 1);
    g.with_recruit(0, |c| c.trigger_deathrattles(0, e));
    assert_eq!(count_hand(&g, 0, "BG37_892"), 2);

    let mut g = game(506);
    set_board(&mut g, 0, &["BG37_016_G"]);
    g.players[0].tier = 6;
    g.spell_universe = vec![cid("BG37_892")];
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| c.trigger_battlecry_ext(0, e));
    g.with_recruit(0, |c| c.trigger_deathrattles(0, e));
    assert_eq!(count_hand(&g, 0, "BG37_892"), 4);
}

#[test]
fn wave_watcher_repeats_for_each_bonus_keyword_in_the_warband() {
    // 没有 Bonus Keyword：+3/+3 一次。
    let mut g = game(507);
    set_board(&mut g, 0, &["BG37_883", "BGS_126"]);
    let before = stats(&g, 0);
    g.with_recruit(0, |c| {
        c.run_board_hook(0, |s| s.end_of_turn, 1, "test EOT")
    });
    let after = stats(&g, 0);
    let delta = |i: usize| (after[i].0 - before[i].0, after[i].1 - before[i].1);
    assert_eq!(delta(0), (4, 3));
    assert_eq!(delta(1), (4, 3));

    // warband 有 1 个不同的 Bonus Keyword（Taunt）：+4/+3 两次。
    let mut g = game(508);
    set_board(&mut g, 0, &["BG37_883", "BGS_126"]);
    g.players[0].board[1].kw = Kw::TAUNT;
    let before = stats(&g, 0);
    g.with_recruit(0, |c| {
        c.run_board_hook(0, |s| s.end_of_turn, 1, "test EOT")
    });
    let after = stats(&g, 0);
    let delta = |i: usize| (after[i].0 - before[i].0, after[i].1 - before[i].1);
    assert_eq!(delta(0), (8, 6));
    assert_eq!(delta(1), (8, 6));

    // 金色：基础效果本身两次（无 Bonus Keyword 时 +8/+6）。
    let mut g = game(509);
    set_board(&mut g, 0, &["BG37_883_G", "BGS_126"]);
    let before = stats(&g, 0);
    g.with_recruit(0, |c| {
        c.run_board_hook(0, |s| s.end_of_turn, 1, "test EOT")
    });
    let after = stats(&g, 0);
    let delta = |i: usize| (after[i].0 - before[i].0, after[i].1 - before[i].1);
    assert_eq!(delta(0), (8, 6));
    assert_eq!(delta(1), (8, 6));
}

#[test]
fn desert_duelist_buffs_all_minions_when_a_bonus_keyword_is_gained() {
    let mut g = game(510);
    set_board(&mut g, 0, &["BG37_888", "BGS_126"]);
    let other = g.players[0].board[1].eid;
    let before = stats(&g, 0);
    g.with_recruit(0, |c| c.give_kw(other, Kw::TAUNT));
    let after = stats(&g, 0);
    assert_eq!(after[0], (before[0].0 + 6, before[0].1 + 6));
    assert_eq!(after[1], (before[1].0 + 6, before[1].1 + 6));

    let mut g = game(511);
    set_board(&mut g, 0, &["BG37_888_G", "BGS_126"]);
    let other = g.players[0].board[1].eid;
    let before = stats(&g, 0);
    g.with_recruit(0, |c| c.give_kw(other, Kw::TAUNT));
    let after = stats(&g, 0);
    assert_eq!(after[0], (before[0].0 + 12, before[0].1 + 12), "golden: twice");
    assert_eq!(after[1], (before[1].0 + 12, before[1].1 + 12));
}

#[test]
fn thunder_knight_gives_command_the_elements_when_sold() {
    let mut g = game(512);
    set_board(&mut g, 0, &["BG37_013"]);
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        c.run_minion_hook(0, e, |s| s.on_sell, 1, "test sell")
    });
    assert_eq!(count_hand(&g, 0, "BG37_894"), 1);

    let mut g = game(513);
    set_board(&mut g, 0, &["BG37_013_G"]);
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| {
        c.run_minion_hook(0, e, |s| s.on_sell, 1, "test sell")
    });
    assert_eq!(count_hand(&g, 0, "BG37_894"), 2);
}

#[test]
fn land_upheaver_deathrattle_buffs_elementals_improved_by_elementals_played() {
    let mut g = game(514);
    set_board(&mut g, 0, &["BG37_014", "BGS_126"]);
    g.players[0].stats.elementals_played = 2;
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| c.trigger_deathrattles(0, e));
    assert_eq!(
        stats_of(&g, 0, "BGS_126"),
        vec![(15, 9)],
        "6/3 + (3/2)×3"
    );

    // 金色：整套两次（+12/+12）。
    let mut g = game(515);
    set_board(&mut g, 0, &["BG37_014_G", "BGS_126"]);
    g.players[0].stats.elementals_played = 2;
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| c.trigger_deathrattles(0, e));
    assert_eq!(stats_of(&g, 0, "BGS_126"), vec![(24, 15)], "6/3 + (3/2)×3 twice");
}

// ══════════════════════════════════════════════════════════════════════
// 依赖新系统的卡（Mission / TempDR / 全局种族加成 / 累计受伤 / 购买折扣）
// ══════════════════════════════════════════════════════════════════════

#[test]
fn pain_promoter_scales_with_damage_taken_this_game() {
    let mut g = game(601);
    g.players[0].stats.damage_taken_total = 3;
    set_board(&mut g, 0, &["BG37_007"]);
    assert_eq!(stats(&g, 0)[0], (9, 9), "6/3 + 3×(1/2)");

    let mut g = game(602);
    g.players[0].stats.damage_taken_total = 3;
    set_board(&mut g, 0, &["BG37_007_G"]);
    assert_eq!(stats(&g, 0)[0], (18, 18), "12/6 + 3×(2/4)");
}

#[test]
fn imperial_mission_after_five_attacks_gives_a_golden_demon() {
    let mut g = game(603);
    set_board(&mut g, 0, &["BG37_008"]);
    g.universe = vec![cid("BG21_029")]; // 1-Tier Demon with a Golden form
    let e = g.players[0].board[0].eid;
    for _ in 0..4 {
        g.with_recruit(0, |c| {
            c.emit(Event::Attacks {
                side: 1,
                attacker: 0,
                defender: e,
            })
        });
    }
    assert!(g.players[0].hand.is_empty(), "4 attacks: not yet");
    assert_eq!(shown_board(&mut g, 0, "BG37_008"), vec![5, 1]);
    g.with_recruit(0, |c| {
        c.emit(Event::Attacks {
            side: 1,
            attacker: 0,
            defender: e,
        })
    });
    let hand = hand_cards(&g, 0);
    assert_eq!(hand.len(), 1, "5th attack completes the Mission");
    assert!(db().get(hand[0]).normal.is_some(), "a Golden minion");
    assert_eq!(db().get(hand[0]).id, "BG21_029_G");
    assert!(
        g.players[0].hand[0]
            .item
            .as_minion()
            .is_some_and(|m| m.triple_reward),
        "a Golden minion from an effect gives its Triple Reward"
    );
    assert_eq!(shown_board(&mut g, 0, "BG37_008"), vec![5, 0]);

    // 金色 Mission：完成时 2 只 Golden Demon。
    let mut g = game(604);
    set_board(&mut g, 0, &["BG37_008_G"]);
    g.universe = vec![cid("BG21_029")];
    let e = g.players[0].board[0].eid;
    for _ in 0..5 {
        g.with_recruit(0, |c| {
            c.emit(Event::Attacks {
                side: 1,
                attacker: 0,
                defender: e,
            })
        });
    }
    assert_eq!(hand_cards(&g, 0).len(), 2);
}

#[test]
fn crafty_cookfire_mission_counts_bonus_keyword_gains() {
    let mut g = game(605);
    set_board(&mut g, 0, &["BG37_886"]);
    let e = g.players[0].board[0].eid;
    for _ in 0..7 {
        g.with_recruit(0, |c| {
            c.emit(Event::KwGained {
                side: 0,
                eid: e,
                kw: Kw::TAUNT,
                temp: false,
            })
        });
    }
    assert!(g.players[0].hand.is_empty(), "7 gains: not yet");
    assert_eq!(shown_board(&mut g, 0, "BG37_886"), vec![8, 1]);
    g.with_recruit(0, |c| {
        c.emit(Event::KwGained {
            side: 0,
            eid: e,
            kw: Kw::TAUNT,
            temp: false,
        })
    });
    assert_eq!(count_hand(&g, 0, "BG26_175"), 1, "Elemental of Surprise");

    // 金色：2 只。
    let mut g = game(606);
    set_board(&mut g, 0, &["BG37_886_G"]);
    let e = g.players[0].board[0].eid;
    for _ in 0..8 {
        g.with_recruit(0, |c| {
            c.emit(Event::KwGained {
                side: 0,
                eid: e,
                kw: Kw::TAUNT,
                temp: false,
            })
        });
    }
    assert_eq!(count_hand(&g, 0, "BG26_175"), 2);
}

#[test]
fn loti_mission_after_40_damage_gives_a_tier_7_minion() {
    let mut g = game(607);
    set_board(&mut g, 0, &["BG37_324"]);
    set_board(&mut g, 1, &["BG20_100"]);
    g.players[1].board[0].set_stats(1, 100);
    g.universe = vec![cid("BG34_950")]; // Stone Age Slab, Tier 7 Elemental
    assert_eq!(shown_numbers(&mut g, 0, "BG37_324"), vec![40, 7, 40]);
    {
        let mut c = combat_ctx(&mut g);
        let loti = c.boards[0][0].eid;
        let enemy = c.boards[1][0].eid;
        c.damage(loti, enemy, 30);
        // 显示：目标、Tier 7、"10 left"。
        let m = c.minion(loti).unwrap().clone();
        let sh = Shown {
            side: 0,
            card: m.card,
            golden: m.golden,
            minion: Some(&m),
            data: 0,
        };
        let shown = script(cid("BG37_324")).unwrap().shown.unwrap();
        assert_eq!(shown(&c, &sh), vec![40, 7, 10]);
        c.damage(loti, enemy, 30);
    }
    let hand = hand_cards(&g, 0);
    assert_eq!(hand.len(), 1, "40 damage completes the Mission");
    assert!(db().get(hand[0]).pools.tier7);

    // 金色：2 张 Tier 7。
    let mut g = game(608);
    set_board(&mut g, 0, &["BG37_324_G"]);
    set_board(&mut g, 1, &["BG20_100"]);
    g.players[1].board[0].set_stats(1, 200);
    g.universe = vec![cid("BG34_950")];
    assert_eq!(shown_numbers(&mut g, 0, "BG37_324_G"), vec![40, 7, 40]);
    {
        let mut c = combat_ctx(&mut g);
        let loti = c.boards[0][0].eid;
        let enemy = c.boards[1][0].eid;
        c.damage(loti, enemy, 40);
    }
    assert_eq!(hand_cards(&g, 0).len(), 2);
}

#[test]
fn cunning_chameleon_discovers_and_copies_the_deathrattle_until_next_turn() {
    let mut g = game(609);
    set_board(&mut g, 0, &["BG37_321"]);
    g.players[0].gold = 5;
    g.universe = vec![cid("BG37_326")]; // Flying Monkey: Deathrattle
    g.pool.put(cid("BG37_326"), 9); // Discover 从池里取复制
    g.apply(0, Action::Activate(0)).unwrap();
    assert!(
        matches!(g.players[0].pending.last(), Some(Pending::Discover { .. })),
        "Activate (2): Discover a Deathrattle minion"
    );
    g.apply(0, Action::Choose(0)).unwrap();
    let e = g.players[0].board[0].eid;
    assert_eq!(
        g.players[0].board[0].temp_dr,
        vec![cid("BG37_326")],
        "the Deathrattle is copied onto itself, until next turn"
    );
    assert!(
        g.players[0].hand.is_empty(),
        "the Discovered minion is consumed, not kept"
    );
    g.with_recruit(0, |c| c.trigger_deathrattles(0, e));
    assert_eq!(count_hand(&g, 0, "BG28_897"), 2, "the copied Deathrattle runs");

    // 金色：2 次 Discover（同一个目标，亡语不重复叠加）。
    let mut g = game(610);
    set_board(&mut g, 0, &["BG37_321_G"]);
    g.players[0].gold = 5;
    g.universe = vec![cid("BG37_326")];
    g.pool.put(cid("BG37_326"), 9);
    g.apply(0, Action::Activate(0)).unwrap();
    g.apply(0, Action::Choose(0)).unwrap();
    g.apply(0, Action::Choose(0)).unwrap();
    assert_eq!(g.players[0].board[0].temp_dr, vec![cid("BG37_326")]);
}

#[test]
fn elder_moonbeast_gives_your_beasts_stats_this_game_when_a_spell_hits_it() {
    let mut g = game(611);
    set_board(&mut g, 0, &["BG37_328", "BG37_326"]); // Moonbeast + Flying Monkey (Beast)
    let before = stats(&g, 0);
    give(&mut g, 0, "BG28_897");
    cast_on(&mut g, 0, 0); // the spell is cast on the Moonbeast
    let after = stats(&g, 0);
    assert_eq!(
        after[1],
        (before[1].0 + 3, before[1].1 + 3),
        "the other Beast gets +3/+3 this game"
    );
    assert_eq!(
        after[0],
        (before[0].0 + 5, before[0].1 + 5),
        "the Moonbeast gets the spell's +2/+2 and its own +3/+3"
    );

    // 金色 +6/+6。
    let mut g = game(612);
    set_board(&mut g, 0, &["BG37_328_G", "BG37_326"]);
    let before = stats(&g, 0);
    give(&mut g, 0, "BG28_897");
    cast_on(&mut g, 0, 0);
    let after = stats(&g, 0);
    assert_eq!(after[1], (before[1].0 + 6, before[1].1 + 6));
}

#[test]
fn future_fighter_discounts_the_next_battlecry_buy() {
    let mut g = game(613);
    set_board(&mut g, 0, &["BG37_009"]);
    g.with_recruit(0, |c| {
        c.run_board_hook(0, |s| s.end_of_turn, 1, "test EOT")
    });
    assert_eq!(g.players[0].next_battlecry_discount, 1);
    // 真买一张 Battlecry 随从：便宜 1 Gold。
    g.players[0].shop.clear();
    let m = g.with_recruit(0, |c| c.new_minion(0, cid("BG20_100")));
    let eid = m.eid;
    g.players[0].shop.push(ShopSlot::new(eid, Item::Minion(m)));
    g.players[0].gold = 10;
    let base = g.minion_price(0);
    assert_eq!(g.slot_price(0, 0).unwrap().0, (base - 1).max(0));

    // 金色：下一张两张 → 2 层折扣。
    let mut g = game(614);
    set_board(&mut g, 0, &["BG37_009_G"]);
    g.with_recruit(0, |c| {
        c.run_board_hook(0, |s| s.end_of_turn, 1, "test EOT")
    });
    assert_eq!(g.players[0].next_battlecry_discount, 2);
}

// ══════════════════════════════════════════════════════════════════════
// 注册/阻塞表
// ══════════════════════════════════════════════════════════════════════

#[test]
fn all_new_a_cards_are_registered() {
    for id in [
        "BG37_050", "BG37_512", "BG37_521", "BG37_051", "BG37_054", "BG37_514", "BG37_052",
        "BG37_049", "BG37_510", "BG37_325", "BG37_326", "BG37_322", "BG37_327", "BG37_330",
        "BG37_323", "BG37_321", "BG37_324", "BG37_328", "BG37_005", "BG37_006", "BG37_007",
        "BG37_008", "BG28_590", "BG37_009", "BG37_304", "BG37_012", "BG37_011", "BG37_887",
        "BG37_015", "BG37_016", "BG37_883", "BG37_888", "BG37_886", "BG37_013", "BG37_014",
    ] {
        assert!(script(cid(id)).is_some(), "{id} should be implemented");
    }
    // 数据里纯关键词卡的关键字确实由数据进入实例。
    let mut g = game(900);
    set_board(&mut g, 0, &["BG37_005"]);
    assert_eq!(db().get(cid("BG37_005")).kind, CardKind::Minion);
    assert!(g.players[0].board[0].kw.has(Kw::RESILIENT));
}
