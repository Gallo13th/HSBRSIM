//! 37.2 system tests (phase A): observation layout v2, Resilient, Bonus Keyword gain event.
//!
//! 这些用例只依赖 37.0.2 的卡表（不含 37.2 新卡），手搭 `Ctx`/`Minion` 验证系统钩子。

use hsbg_engine::actions::Action;
use hsbg_engine::cards::cid;
use hsbg_engine::combat;
use hsbg_engine::engine::Ctx;
use hsbg_engine::event::{Event, ev};
use hsbg_engine::cards::db;
use hsbg_engine::script::{Hook, minion_has, script};
use hsbg_engine::state::{Item, Minion, Pending, ShopSlot};
use hsbg_engine::types::Mech;
use hsbg_engine::types::{Kw, Races};
use hsbg_engine::script::TargetSpec;
use hsbg_engine::{Game, RulesConfig};

fn game(seed: u64) -> Game {
    let mut g = Game::new(seed, RulesConfig::default());
    for p in 0..8 {
        if matches!(g.players[p].pending.last(), Some(Pending::HeroSelect { .. })) {
            g.apply(p, Action::Choose(0)).unwrap();
        }
        g.players[p].pending.clear();
        g.players[p].board.clear();
        g.players[p].hand.clear();
    }
    g
}

/// A hand-built minion on the 37.0.2 body BG36_345 (3/3): stats and keywords overwritten.
fn token(eid: u32, atk: i32, hp: i32, kw: Kw) -> Minion {
    let mut m = Minion::new(eid, cid("BG36_345"));
    m.kw = kw;
    m.set_stats(atk, hp);
    m
}

/// Run one attack in a hand-built combat; returns (attacker hp, all side-1 hp).
fn attack(attacker: Minion, defenders: Vec<Minion>, defender_idx: usize) -> (i32, Vec<i32>) {
    let attacker_eid = attacker.eid;
    let defender_eid = defenders[defender_idx].eid;
    let mut g = game(7);
    let mut ctx = Ctx::new(&mut g, [vec![attacker], defenders], [Some(0), Some(1)], true);
    combat::do_attack(&mut ctx, 0, attacker_eid, defender_eid);
    let a = ctx.minion(attacker_eid).map_or(-1, |m| m.hp);
    let side1: Vec<i32> = ctx.boards[1].iter().map(|m| m.hp).collect();
    (a, side1)
}

#[test]
fn resilient_halves_damage_from_attacks_rounding_up() {
    for (atk, taken) in [(1, 1), (2, 1), (3, 2), (8, 4), (9, 5)] {
        let a = token(1, atk, 100, Kw::NONE);
        let def = token(2, 0, 100, Kw::RESILIENT);
        let (_hp_a, hp) = attack(a, vec![def], 0);
        assert_eq!(hp[0], 100 - taken, "attack {atk} should deal {taken}");
    }
}

#[test]
fn resilient_does_not_reduce_damage_it_deals_while_attacking() {
    // The attacker has Resilient: the damage IT deals is not reduced; the return hit is on a
    // minion that was not attacked, so it is not reduced either.
    let a = token(1, 1, 100, Kw::RESILIENT);
    let def = token(2, 9, 100, Kw::NONE);
    let (hp_a, hp) = attack(a, vec![def], 0);
    assert_eq!(hp[0], 100 - 1, "defender (no Resilient) takes the full 1");
    assert_eq!(hp_a, 100 - 9, "the attacking Resilient minion takes the full 9");
}

#[test]
fn resilient_cleave_splash_is_halved_too() {
    // Attacker 8 Attack + Cleave. All three defenders have Resilient: the locked-in ruling is
    // that Cleave splash is damage from an attack, so it is halved as well.
    let mut a = token(1, 8, 100, Kw::NONE);
    a.give(Kw::CLEAVE);
    let side1 = vec![
        token(2, 0, 100, Kw::RESILIENT),
        token(3, 0, 100, Kw::RESILIENT),
        token(4, 0, 100, Kw::RESILIENT),
    ];
    let mut g = game(11);
    let mut ctx = Ctx::new(&mut g, [vec![a], side1], [Some(0), Some(1)], true);
    combat::do_attack(&mut ctx, 0, 1, 3); // middle defender
    let hps: Vec<i32> = ctx.boards[1].iter().map(|m| m.hp).collect();
    assert_eq!(hps, vec![96, 96, 96], "8 Attack => ceil(8/2)=4 to every Resilient body");
}

#[test]
fn bonus_keyword_gain_events_fire_once_per_new_bonus_keyword() {
    let m = token(1, 1, 100, Kw::NONE);
    let mut g = game(3);
    let mut ctx = Ctx::new(&mut g, [vec![m], vec![]], [Some(0), None], false);
    assert_eq!(ctx.kw_gain_events, 0);
    ctx.give_kw(1, Kw::TAUNT);
    assert_eq!(ctx.kw_gain_events, 1, "a new Bonus Keyword fires");
    ctx.give_kw(1, Kw::TAUNT);
    assert_eq!(ctx.kw_gain_events, 1, "already having it does not fire again");
    ctx.give_kw(1, Kw::MAGNETIC);
    assert_eq!(ctx.kw_gain_events, 1, "Magnetic is not a Bonus Keyword");
    ctx.give_kw_temp(1, Kw::WINDFURY);
    assert_eq!(ctx.kw_gain_events, 2, "a temporary Bonus Keyword is a gain too");
    ctx.give_kw(1, Kw::DIVINE_SHIELD);
    assert_eq!(ctx.kw_gain_events, 3, "each new Bonus Keyword fires once");

    let e = Event::KwGained {
        side: 0,
        eid: 1,
        kw: Kw::TAUNT,
        temp: false,
    };
    assert_eq!(e.kind(), ev::KW_GAINED);
    assert_eq!(e.side(), 0);
}

#[test]
fn layout_v2_matches_the_python_contract() {
    use hsbg_engine::obs::{self as o};
    assert_eq!(o::MINION_F, 8 + Kw::NAMES.len() + Races::COUNT);
    assert_eq!(o::MINION_F, 32);
    assert_eq!(o::ITEM_F, 41);
    assert_eq!(o::OBS_FLOATS, 3317);
    assert_eq!(o::OBS_CARDS, 124);
    assert_eq!(o::PRIV_FLOATS, 4559);
    assert_eq!(o::PRIV_CARDS, 231);
    assert_eq!(o::PRIV_VERSION, 2);
    // RESILIENT is appended last; the 12 old keyword columns did not move.
    assert_eq!(o::MINION_F - Races::COUNT - 8, 13);
    assert_eq!(Kw::NAMES[12], "RESILIENT");
    assert!(Kw::BONUS.contains(&Kw::RESILIENT));
    assert!(!Kw::BONUS.contains(&Kw::STEALTH));
}

#[test]
fn mission_data_goals_are_exposed_and_fire_once() {
    // 37.2 data: BG37_001 "Buy 5 cards" (goal 5), BG37_400 "Fill your warband" (goal 1),
    // BG37_314 "end your turn at 7+ Attack" (goal 7), BG37_324 60 damage; non-Missions are 0.
    assert_eq!(game(1).with_recruit(0, |c| c.mission_goal(cid("BG37_001"))), 5);
    assert_eq!(game(1).with_recruit(0, |c| c.mission_goal(cid("BG37_400"))), 1);
    assert_eq!(game(1).with_recruit(0, |c| c.mission_goal(cid("BG37_314"))), 7);
    assert_eq!(game(1).with_recruit(0, |c| c.mission_goal(cid("BG37_324"))), 60);
    assert_eq!(game(1).with_recruit(0, |c| c.mission_goal(cid("BG25_001"))), 0);

    let mut g = game(21);
    g.with_recruit(0, |c| {
        let mut m = c.new_minion(0, cid("BG37_001"));
        let eid = m.eid;
        c.boards[0].push(m);
        assert_eq!(c.mission_left(eid), 5);
        for _ in 0..4 {
            assert!(!c.mission_advance(eid, 1), "not complete before the 5th");
        }
        assert_eq!(c.mission_left(eid), 1);
        assert!(c.mission_advance(eid, 1), "the 5th event completes the Mission");
        assert_eq!(c.mission_left(eid), 0);
        assert!(!c.mission_advance(eid, 1), "a completed Mission fires only once");
        // A triple resets a finished Mission: it can be completed again from 0.
        c.minion_mut(eid).unwrap().reset_mission();
        assert_eq!(c.mission_left(eid), 5);
        assert!(c.mission_advance(eid, 5));
    });
}

#[test]
fn deity_thresholds_come_from_the_card_data() {
    use hsbg_engine::state::DeityState;
    let mut g = game(31);
    let mk = |card: &str| DeityState {
        card: cid(card),
        atk: 1,
        hp: 1,
        golden: false,
        reborn: false,
    };
    for (card, want) in [("BGFYM_009", 3u32), ("BGFYM_000", 4), ("BGFYM_011", 4)] {
        g.players[0].deity = Some(mk(card));
        assert_eq!(
            g.with_recruit(0, |c| c.deity_threshold(0)),
            want,
            "{card} Deity threshold"
        );
    }
    g.players[0].deity = None;
    let fallback = g.cfg.deity_threshold;
    assert_eq!(g.with_recruit(0, |c| c.deity_threshold(0)), fallback);
    // N'Zoth "Return to sleep": reset this combat's bookkeeping for a later reawakening.
    g.with_recruit(0, |c| {
        c.combat = true;
        c.cs[0].deity_awakened = true;
        c.cs[0].aberration_deaths = 2;
        c.cs[0].deity_eid = 7;
        c.deity_to_sleep(0);
        assert!(!c.cs[0].deity_awakened);
        assert_eq!(c.cs[0].aberration_deaths, 0);
        assert_eq!(c.cs[0].deity_eid, 0);
    });
}


fn first_card_of(pred: impl Fn(&hsbg_engine::cards::CardDef) -> bool) -> hsbg_engine::cards::CardId {
    db().iter().find(|d| pred(d)).expect("a card matches").cid
}

#[test]
fn excess_summon_event_counts_every_dropped_body() {
    let mut g = game(41);
    g.with_recruit(0, |c| {
        let body = c.new_minion(0, cid("BG37_330t"));
        let mut row = Vec::new();
        for i in 0..7 {
            let mut m = body.clone();
            m.eid = 100 + i;
            row.push(m);
        }
        c.boards[0] = row;
        let extra = c.new_minion(0, cid("BG37_330t"));
        assert!(c.summon(0, 0, extra).is_none(), "full board drops the body");
        assert_eq!(c.excess_summon_events, 1, "one SummonExcess event");
        assert!(c.summon_card(0, 0, cid("BG37_330t"), 3).is_empty());
        assert_eq!(c.excess_summon_events, 4, "summon_card reports each skipped body");
    });
}

#[test]
fn bg_cost_overrides_the_tier_price_for_minions_and_slots_price_spells() {
    let mut g = game(42);
    g.players[0].shop.clear();
    // BG37_238 Cut-rate Crewman: BACON_OVERRIDE_BG_COST=2, although its tier is 1 (3 Gold).
    let m = g.with_recruit(0, |c| c.new_minion(0, cid("BG37_238")));
    let eid = m.eid;
    g.players[0].shop.push(ShopSlot::new(eid, Item::Minion(m)));
    assert_eq!(g.slot_price(0, 0).unwrap().0, 2);
    // A slot's explicit price now also applies to spells (Bounty at (1)).
    let sid = g.with_recruit(0, |c| c.g.alloc_eid());
    let mut slot = ShopSlot::new(sid, Item::spell(cid("BG28_897")));
    slot.price = Some(1);
    g.players[0].shop.push(slot);
    assert_eq!(g.slot_price(0, 1).unwrap().0, 1);
}

#[test]
fn next_battlecry_discount_applies_and_is_consumed_on_buy() {
    let mut g = game(43);
    g.players[0].shop.clear();
    let card = first_card_of(|d| d.pools.minion && d.mech.has(Mech::BATTLECRY));
    let m = g.with_recruit(0, |c| c.new_minion(0, card));
    let eid = m.eid;
    g.players[0].shop.push(ShopSlot::new(eid, Item::Minion(m)));
    g.players[0].gold = 10;
    // A golden Future Fighter puts 2 stacks; each purchase is (1) cheaper and consumes one.
    g.with_recruit(0, |c| c.discount_next_battlecry(0, 2));
    let base = g.minion_price(0);
    assert_eq!(g.slot_price(0, 0).unwrap().0, (base - 1).max(0));
    g.apply(0, Action::Buy(0)).unwrap();
    assert_eq!(g.players[0].next_battlecry_discount, 1, "one stack spent");
    // Second purchase: the remaining stack is still one (1) discount, not zero/gone.
    let m2 = g.with_recruit(0, |c| c.new_minion(0, card));
    let e2 = m2.eid;
    g.players[0].shop.push(ShopSlot::new(e2, Item::Minion(m2)));
    g.players[0].gold = 10;
    assert_eq!(g.slot_price(0, 0).unwrap().0, (base - 1).max(0));
    g.apply(0, Action::Buy(0)).unwrap();
    assert_eq!(g.players[0].next_battlecry_discount, 0);
}

#[test]
fn hand_minion_target_skips_hand_spells() {
    let mut g = game(44);
    g.with_recruit(0, |c| {
        let m = c.new_minion(0, cid("BG37_330t"));
        let minion_hid = c.add_to_hand(0, Item::Minion(m)).expect("hand minion");
        let spell_hid = c
            .add_to_hand(0, Item::spell(cid("BG28_897")))
            .expect("hand spell");
        let targets = c.legal_targets(0, TargetSpec::HandMinion, 0);
        assert_eq!(targets, vec![minion_hid]);
        let discard_targets = c.legal_targets(0, TargetSpec::Hand, 0);
        assert!(discard_targets.contains(&minion_hid));
        assert!(discard_targets.contains(&spell_hid));
    });
}

#[test]
fn hand_spell_boost_is_added_to_its_cast() {
    let mut g = game(45);
    g.with_recruit(0, |c| {
        let mut m = c.new_minion(0, cid("BG36_345"));
        m.set_stats(1, 1);
        let eid = m.eid;
        c.boards[0].push(m);
        let hid = c
            .add_to_hand(0, Item::spell(cid("BG28_897")))
            .expect("hand spell");
        c.boost_hand_spell(0, hid, 1, 1);
        c.play_hand_spell(0, hid, 0, eid);
        let m = c.minion(eid).unwrap();
        assert_eq!((m.atk, m.hp), (1 + 2 + 1, 1 + 2 + 1), "Banana +2/+2 + boost +1/+1");
        assert_eq!(c.hand_spell_bonus(0, hid), (0, 0), "consumed by the cast");
    });
}

#[test]
fn temp_deathrattle_lasts_until_the_next_turn() {
    let dr_card = first_card_of(|d| {
        d.kind == hsbg_engine::cards::CardKind::Minion
            && script(d.cid).is_some_and(|s| s.deathrattle.is_some())
    });
    let mut g = game(46);
    g.with_recruit(0, |c| {
        let m = c.new_minion(0, cid("BG36_345"));
        let eid = m.eid;
        c.boards[0].push(m);
        let m = c.minion(eid).unwrap();
        assert!(!minion_has(m, Hook::Deathrattle));
        c.give_temp_deathrattle(eid, dr_card);
        let m = c.minion(eid).unwrap();
        assert!(minion_has(m, Hook::Deathrattle), "the copied Deathrattle counts");
        assert_eq!(m.temp_dr_until, 2);
        c.expire_temp_deathrattles(0, 1);
        let m = c.minion(eid).unwrap();
        assert!(minion_has(m, Hook::Deathrattle), "still there during the turn");
        c.expire_temp_deathrattles(0, 2);
        let m = c.minion(eid).unwrap();
        assert!(!minion_has(m, Hook::Deathrattle), "expires at the next turn");
    });
}

#[test]
fn beast_race_bonus_applies_wherever_and_updates_existing_minions() {
    let beast = first_card_of(|d| d.pools.minion && d.races.contains(Races::BEAST));
    let other = first_card_of(|d| d.pools.minion && !d.races.contains(Races::BEAST));
    let mut g = game(47);
    let (b_eid, b_atk, b_hp) = g.with_recruit(0, |c| {
        let m = c.new_minion(0, beast);
        let (e, a, h) = (m.eid, m.atk, m.hp);
        c.boards[0].push(m);
        (e, a, h)
    });
    g.with_recruit(0, |c| c.bump_race_bonus(0, Races::BEAST, 2, 3));
    let (a, h) = g.with_recruit(0, |c| {
        let m = c.minion(b_eid).unwrap();
        (m.atk, m.hp)
    });
    assert_eq!((a, h), (b_atk + 2, b_hp + 3), "existing Beast re-synced");
    let o = g.with_recruit(0, |c| c.new_minion(0, other));
    assert_eq!((o.atk, o.hp), (db().get(other).atk, db().get(other).hp), "other types unaffected");
}

#[test]
fn hero_damage_total_drives_pain_promoter_aura() {
    let mut g = game(48);
    g.with_recruit(0, |c| c.hero_damage(0, 3));
    assert_eq!(g.players[0].stats.damage_taken_total, 3);
    let (eid, base) = g.with_recruit(0, |c| {
        let m = c.new_minion(0, cid("BG37_007"));
        let (e, a, h) = (m.eid, db().get(m.card).atk, db().get(m.card).hp);
        c.boards[0].push(m);
        (e, (a, h))
    });
    let (a, h) = g.with_recruit(0, |c| {
        let m = c.minion(eid).unwrap();
        (m.atk, m.hp)
    });
    assert_eq!((a, h), (base.0 + 3, base.1 + 6), "+1/+2 per damage");
    g.with_recruit(0, |c| c.hero_damage(0, 2));
    let (a, h) = g.with_recruit(0, |c| {
        let m = c.minion(eid).unwrap();
        (m.atk, m.hp)
    });
    assert_eq!((a, h), (base.0 + 5, base.1 + 10), "aura follows the new total");
    // Ashen Corruptor rewinds the damage; it was taken all the same.
    let health = g.players[0].health;
    g.with_recruit(0, |c| {
        let m = c.new_minion(0, cid("BG32_873"));
        c.boards[0].push(m);
        c.hero_damage(0, 1);
    });
    assert_eq!(g.players[0].health, health, "rewound");
    assert_eq!(g.players[0].stats.damage_taken_total, 6);
    let (a, h) = g.with_recruit(0, |c| {
        let m = c.minion(eid).unwrap();
        (m.atk, m.hp)
    });
    assert_eq!((a, h), (base.0 + 6, base.1 + 12), "rewound damage counts");
}

#[test]
fn activate_refresh_and_mission_progress_persist_out_of_combat_copies() {
    let mut g = game(49);
    let m = Minion::new(1, cid("BG37_001"));
    let mut warband = m.clone();
    warband.eid = 1;
    g.players[0].board = vec![warband.clone()];
    g.with_recruit(0, |c| {
        let mut x = c.new_minion(0, cid("BG37_011"));
        x.activations = 1;
        let eid = x.eid;
        c.boards[0].push(x);
        c.refresh_activations(eid);
        assert_eq!(c.minion(eid).unwrap().activations, 0);
    });
    let mut ctx = Ctx::new(&mut g, [vec![m], vec![]], [Some(0), None], true);
    assert!(!ctx.mission_advance(1, 3));
    assert_eq!(ctx.g.players[0].board[0].mission_progress, 3, "written back to warband");
    assert!(ctx.mission_advance(1, 2));
    assert!(ctx.g.players[0].board[0].mission_done);
}

#[test]
fn hand_stat_spell_target_skips_non_stat_spells_and_minions() {
    let mut g = game(50);
    g.with_recruit(0, |c| {
        let stat_hid = c
            .add_to_hand(0, Item::spell(cid("BG28_897")))
            .expect("stat spell");
        let gold_hid = c
            .add_to_hand(0, Item::spell(cid("BG28_810")))
            .expect("gold spell");
        let hand_minion = c.new_minion(0, cid("BG37_330t"));
        let minion_hid = c
            .add_to_hand(0, Item::Minion(hand_minion))
            .expect("hand minion");
        let targets = c.legal_targets(0, TargetSpec::HandStatSpell, 0);
        assert_eq!(targets, vec![stat_hid]);
        assert_ne!(targets, vec![gold_hid]);
        assert_ne!(targets, vec![minion_hid]);
        assert!(hsbg_engine::script::is_stat_spell(cid("BG28_897")));
        assert!(!hsbg_engine::script::is_stat_spell(cid("BG28_810")));
    });
}

#[test]
fn automaton_counter_scales_other_automatons() {
    let card = cid("BG_TTN_401");
    let mut g = game(52);
    let e1 = g
        .with_recruit(0, |c| {
            let m = c.new_minion(0, card);
            c.summon(0, 0, m)
        })
        .unwrap();
    let s1 = g.with_recruit(0, |c| {
        let m = c.minion(e1).unwrap();
        (m.atk, m.hp)
    });
    assert_eq!(s1, (3, 4), "the first Automaton has no other copies");
    let e2 = g
        .with_recruit(0, |c| {
            let m = c.new_minion(0, card);
            c.summon(0, 0, m)
        })
        .unwrap();
    let (a1, h1, a2, h2) = g.with_recruit(0, |c| {
        let x = c.minion(e1).unwrap();
        let y = c.minion(e2).unwrap();
        (x.atk, x.hp, y.atk, y.hp)
    });
    assert_eq!((a1, h1, a2, h2), (7, 6, 7, 6), "each gets +4/+2 per other copy");
}

#[test]
fn growing_ooze_discarded_buffs_and_improves_the_next() {
    let mut g = game(53);
    let eid = g.with_recruit(0, |c| {
        let m = c.new_minion(0, cid("BG20_100"));
        let eid = m.eid;
        c.boards[0].push(m);
        eid
    });
    let base = (g.players[0].board[0].atk, g.players[0].board[0].hp);
    let discard = |g: &mut Game| {
        g.with_recruit(0, |c| {
            let hid = c.give_card(0, cid("BG36_305")).unwrap();
            hsbg_engine::recruit::discard_card(c, 0, hid).unwrap();
        })
    };
    discard(&mut g);
    let m = g.players[0].board.iter().find(|m| m.eid == eid).unwrap();
    assert_eq!((m.atk, m.hp), (base.0 + 2, base.1 + 1), "the Ooze itself gives +2/+1");
    discard(&mut g);
    let m = g.players[0].board.iter().find(|m| m.eid == eid).unwrap();
    assert_eq!((m.atk, m.hp), (base.0 + 6, base.1 + 3), "the next one +4/+2");
    let ooze = g.with_recruit(0, |c| c.new_minion(0, cid("BG36_305")));
    assert_eq!((ooze.atk, ooze.hp), (2, 1), "Oozes stay 2/1");
}

#[test]
fn tavern_tier_aura_applies_to_low_tier_tavern_minions() {
    let mut g = game(54);
    g.with_recruit(0, |c| c.refresh_shop(0));
    let before = g.with_recruit(0, |c| {
        c.player_ref(0)
            .unwrap()
            .shop
            .iter()
            .filter_map(|s| s.item.as_minion())
            .find(|m| m.tier <= 3)
            .map(|m| (m.atk, m.hp))
    });
    assert!(before.is_some());
    g.with_recruit(0, |c| c.buff_tavern_tier(0, 3, 3, 3));
    let after = g.with_recruit(0, |c| {
        c.player_ref(0)
            .unwrap()
            .shop
            .iter()
            .filter_map(|s| s.item.as_minion())
            .find(|m| m.tier <= 3)
            .map(|m| (m.atk, m.hp))
    });
    let b = before.unwrap();
    let a = after.unwrap();
    assert_eq!((a.0, a.1), (b.0 + 3, b.1 + 3));
}

#[test]
fn dawn_of_the_infinite_locks_bought_cards_until_forty_five_gold() {
    let mut g = game(55);
    g.with_recruit(0, |c| c.set_hero_power(0, 0, cid("BG37_HERO_301p")));
    assert_eq!(g.players[0].buy_lock_until_gold, 45, "on_attach arms the lock");
    g.players[0].shop.clear();
    let m = g.with_recruit(0, |c| c.new_minion(0, cid("BG36_345")));
    let eid = m.eid;
    g.players[0].shop.push(ShopSlot::new(eid, Item::Minion(m)));
    g.players[0].gold = 10;
    g.apply(0, Action::Buy(0)).unwrap();
    let (locked, held, left) = g.with_recruit(0, |c| {
        let h = &c.player_ref(0).unwrap().hand[0];
        (h.locked, h.held, h.held_gold)
    });
    assert!((locked > 0) && held, "the bought card is held");
    // The purchase's own cost counts toward the 45: price 3 => 42 left.
    assert_eq!(left, 42);
    g.with_recruit(0, |c| {
        c.pay_gold(0, 5);
    });
    assert_eq!(g.players[0].buy_lock_until_gold, 37);
    let left = g.with_recruit(0, |c| c.player_ref(0).unwrap().hand[0].held_gold);
    assert_eq!(left, 37, "spending Gold counts down the lock");
}

#[test]
fn strategic_edge_discovers_a_tier_raised_by_purchases() {
    let mut g = game(56);
    g.with_recruit(0, |c| c.set_hero_power(0, 0, cid("BG37_HERO_300p")));
    g.players[0].gold = 10;
    g.players[0].stats.minions_bought_turn = 2;
    g.apply(0, Action::HeroPower(0)).unwrap();
    let Some(Pending::Discover { options, .. }) = g.players[0].pending.last() else {
        panic!("Strategic Edge should offer a Discover");
    };
    assert_eq!(options.len(), 3);
    for it in options {
        let m = it.as_minion().expect("minion option");
        assert_eq!(m.tier, 3, "Tier 1 raised by two purchases");
    }
}

#[test]
fn sell_snapshot_carries_stats_and_keywords() {
    let mut g = game(57);
    g.with_recruit(0, |c| {
        let mut m = c.new_minion(0, cid("BG37_330t"));
        m.set_stats(7, 9);
        m.give(Kw::TAUNT);
        c.boards[0].push(m);
        c.sell_minion(0, 0);
        let s = c.last_sold().expect("sell snapshot");
        assert_eq!((s.atk, s.hp), (7, 9));
        assert!(s.has(Kw::TAUNT), "Recyclebot can read the sold keywords");
    });
}

#[test]
fn concierge_and_future_fighter_static_price_rules() {
    let mut g = game(58);
    g.players[0].shop.clear();
    // Concierge: Tavern spells that give stats cost (1) less; a Gold spell is unaffected.
    let con = g.with_recruit(0, |c| c.new_minion(0, cid("BG37_Giant_231")));
    let ce = con.eid;
    g.with_recruit(0, |c| c.boards[0].push(con));
    let stat_spell = cid("BG28_897");
    assert_eq!(
        g.spell_price(0, stat_spell),
        (db().get(stat_spell).cost - 1).max(0)
    );
    assert_eq!(g.spell_price(0, cid("BG28_810")), db().get(cid("BG28_810")).cost);
    let _ = ce;
    // Future Fighter: Battlecry minions in the Tavern cost (1) less.
    let card = first_card_of(|d| d.pools.minion && d.mech.has(Mech::BATTLECRY));
    let m = g.with_recruit(0, |c| c.new_minion(0, card));
    let eid = m.eid;
    g.players[0].shop.push(ShopSlot::new(eid, Item::Minion(m)));
    let before = g.slot_price(0, 0).unwrap().0;
    let ff = g.with_recruit(0, |c| c.new_minion(0, cid("BG37_Giant_402")));
    let fe = ff.eid;
    g.with_recruit(0, |c| c.boards[0].push(ff));
    assert_eq!(g.slot_price(0, 0).unwrap().0, (before - 1).max(0));
    let _ = fe;
}

#[test]
fn seer_arms_two_spell_discounts_and_consumes_one_per_buy() {
    let mut g = game(59);
    g.players[0].shop.clear();
    g.with_recruit(0, |c| c.arm_spell_discount(0, 2, 2));
    let spell = cid("BG28_810");
    assert_eq!(g.spell_price(0, spell), (db().get(spell).cost - 2).max(0));
    let m = g.with_recruit(0, |c| c.new_minion(0, cid("BG36_345")));
    let meid = m.eid;
    g.players[0].shop.push(ShopSlot::new(meid, Item::Minion(m)));
    let sid = g.with_recruit(0, |c| c.g.alloc_eid());
    g.players[0].shop.push(ShopSlot::new(sid, Item::spell(spell)));
    g.players[0].gold = 10;
    // index 1 is the spell; buy it: one of the two uses is consumed.
    g.apply(0, Action::Buy(1)).unwrap();
    assert_eq!(g.players[0].stats.spell_discount_uses, 1);
    assert_eq!(g.spell_price(0, spell), (db().get(spell).cost - 2).max(0));
}

#[test]
fn temp_summon_deathrattle_carries_payload() {
    let mut g = game(60);
    let (eid, token) = g.with_recruit(0, |c| {
        let m = c.new_minion(0, cid("BG36_345"));
        let eid = m.eid;
        c.boards[0].push(m);
        c.give_temp_summon_deathrattle(eid, cid("BG37_330t"), 1, 7, 9, Kw::TAUNT);
        c.destroy(eid);
        c.resolve_deaths();
        (eid, cid("BG37_330t"))
    });
    let _ = eid;
    let summoned = g.with_recruit(0, |c| {
        c.friendly(0)
            .into_iter()
            .filter_map(|e| c.minion(e))
            .find(|m| db().normal_of(m.card) == token)
            .map(|m| (m.atk, m.hp, m.has(Kw::TAUNT)))
    });
    assert_eq!(summoned, Some((7, 9, true)), "the copy keeps the destroyed stats/keywords");
}

#[test]
fn stoneshell_copies_rallies_and_traverser_runs_a_battlecry() {
    let mut g = game(61);
    g.with_recruit(0, |c| {
        let src = c.new_minion(0, cid("BG36_204")); // Rally: get a random Beast
        let se = src.eid;
        c.boards[0].push(src);
        let dst = c.new_minion(0, cid("BG36_345"));
        let de = dst.eid;
        c.boards[0].push(dst);
        assert!(!minion_has(c.minion(de).unwrap(), Hook::Rally));
        c.copy_rally_from(de, se);
        assert!(minion_has(c.minion(de).unwrap(), Hook::Rally));
        // Traverser: run a card's Battlecry without leaving it on the board.
        let hand = c.player_ref(0).unwrap().hand.len();
        c.trigger_battlecry_of_card(0, cid("BG37_322"));
        assert!(c.player_ref(0).unwrap().hand.len() > hand, "Battlecry gave a spell");
    });
}

#[test]
fn huhuran_helper_triggers_a_deathrattle_on_demand() {
    let mut g = game(62);
    g.with_recruit(0, |c| {
        let m = c.new_minion(0, cid("BG37_326")); // Deathrattle: get 2 Tavern Dish Bananas
        let eid = m.eid;
        c.boards[0].push(m);
        assert!(minion_has(c.minion(eid).unwrap(), Hook::Deathrattle));
        let hand = c.player_ref(0).unwrap().hand.len();
        c.trigger_deathrattles_now(0, eid, 0);
        assert!(c.player_ref(0).unwrap().hand.len() > hand, "the Deathrattle ran");
    });
}
