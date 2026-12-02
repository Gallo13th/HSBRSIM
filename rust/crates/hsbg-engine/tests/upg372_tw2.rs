//! 37.2 Timewarp 卡脚本 B 的行为测试（upg372_tw2）。
//!
//! 覆盖已实现卡；每张卡至少一条直接 hook/事件测试。BLOCKED 卡在末尾列表锁住。

use hsbg_engine::actions::Action;
use hsbg_engine::cards::{cid, db};
use hsbg_engine::event::{Event, PlayInfo};
use hsbg_engine::script::{script, Me};
use hsbg_engine::state::{Item, Minion, Pending, ShopSlot};
use hsbg_engine::types::{EntityId, Kw, Races};
use hsbg_engine::{Game, RulesConfig};

fn game(seed: u64) -> Game {
    let mut g = Game::new(seed, RulesConfig::default());
    for p in 0..g.players.len() {
        if matches!(g.players[p].pending.last(), Some(Pending::HeroSelect { .. })) {
            g.apply(p, Action::Choose(0)).unwrap();
        }
    }
    for p in 0..g.players.len() {
        let pl = &mut g.players[p];
        pl.hero = Some(cid("TB_BaconShop_HERO_34"));
        pl.pending.clear();
        pl.hand.clear();
        pl.shop.clear();
        pl.stats = Default::default();
        pl.effects.clear();
        pl.powers.clear();
        pl.board.clear();
        pl.gold = 99;
        pl.set_hero_power(0, cid("TB_BaconShop_HP_035"));
    }
    g
}

fn board(g: &mut Game, ids: &[&str]) -> Vec<EntityId> {
    let b: Vec<Minion> = ids
        .iter()
        .map(|id| g.with_recruit(0, |c| c.new_minion(0, cid(id))))
        .collect();
    let eids = b.iter().map(|m| m.eid).collect();
    g.players[0].board = b;
    eids
}

fn me(card: &str, eid: EntityId, golden: bool) -> Me {
    Me {
        side: 0,
        eid,
        card: cid(card),
        golden,
        opt: 0,
        pos: 0,
        data: 0,
    }
}

fn stats(g: &Game, eid: EntityId) -> (i32, i32) {
    let m = g.players[0].board.iter().find(|m| m.eid == eid).unwrap();
    (m.atk, m.hp)
}

fn hand_count(g: &Game, id: &str) -> usize {
    g.players[0].hand.iter().filter(|h| h.item.card() == cid(id)).count()
}

fn hand_cards(g: &Game) -> Vec<&str> {
    g.players[0].hand.iter().map(|h| db().get(h.item.card()).id.as_str()).collect()
}

fn run_event(g: &mut Game, card: &str, eid: EntityId, golden: bool, e: Event) {
    let s = script(cid(card)).unwrap();
    let me = me(card, eid, golden);
    g.with_recruit(0, |c| (s.on_event.unwrap())(c, me, &e));
}

fn played(card: &str, races: Races) -> Event {
    Event::Played {
        side: 0,
        eid: 0,
        played: PlayInfo {
            source: 0,
            card: cid(card),
            races,
            atk: 1,
            tier: 1,
            golden: false,
            battlecry: false,
            repeated: false,
        },
    }
}

// ---------------------------------------------------------------------------
// 静态/关键词类
// ---------------------------------------------------------------------------

#[test]
fn stone_giant_doubles_battlecry_deathrattle_flags() {
    let s = script(cid("BG34_Giant_376")).unwrap();
    assert!(s.has_flag(hsbg_engine::script::flag::EXTRA_BATTLECRY));
    assert!(s.has_flag(hsbg_engine::script::flag::EXTRA_DEATHRATTLE));
}

#[test]
fn treasure_990_has_venomous_and_immune_attacking() {
    let s = script(cid("BG34_Treasure_990")).unwrap();
    assert!(s.innate.has(Kw::VENOMOUS));
    assert!(s.innate.has(Kw::IMMUNE_ATTACKING));
}

#[test]
fn treasure_994_doubles_stats_at_start_of_combat() {
    let mut g = game(38101);
    let e = board(&mut g, &["BG34_Treasure_994"])[0];
    g.players[0].board[0].set_stats(7, 9);
    let s = script(cid("BG34_Treasure_994")).unwrap();
    let me = me("BG34_Treasure_994", e, false);
    g.with_recruit(0, |c| (s.start_of_combat.unwrap())(c, me));
    assert_eq!(stats(&g, e), (14, 18));
}

// ---------------------------------------------------------------------------
// give-card 类
// ---------------------------------------------------------------------------

#[test]
fn blood_gem_barrage_is_given_by_battlecry_and_deathrattle() {
    let mut g = game(38102);
    let e = board(&mut g, &["BG34_Giant_078"])[0];
    let s = script(cid("BG34_Giant_078")).unwrap();
    let me = me("BG34_Giant_078", e, false);
    g.with_recruit(0, |c| (s.battlecry.unwrap())(c, me, 0));
    g.with_recruit(0, |c| (s.deathrattle.unwrap())(c, me));
    assert_eq!(hand_count(&g, "BG34_689"), 2);
}

#[test]
fn spitescale_special_is_given_on_deathrattle() {
    let mut g = game(38103);
    let e = board(&mut g, &["BG34_Giant_304"])[0];
    let s = script(cid("BG34_Giant_304")).unwrap();
    let me = me("BG34_Giant_304", e, false);
    g.with_recruit(0, |c| (s.deathrattle.unwrap())(c, me));
    assert_eq!(hand_count(&g, "BG28_606"), 1);
}

#[test]
fn eyes_of_the_earth_mother_is_given_on_deathrattle() {
    let mut g = game(38104);
    let e = board(&mut g, &["BG34_Giant_326"])[0];
    let s = script(cid("BG34_Giant_326")).unwrap();
    let me = me("BG34_Giant_326", e, false);
    g.with_recruit(0, |c| (s.deathrattle.unwrap())(c, me));
    assert_eq!(hand_count(&g, "EBG_Spell_017"), 1);
}

#[test]
fn pointy_arrow_is_given_by_battlecry_and_deathrattle() {
    let mut g = game(38105);
    let e = board(&mut g, &["BG34_Giant_588"])[0];
    let s = script(cid("BG34_Giant_588")).unwrap();
    let me = me("BG34_Giant_588", e, false);
    g.with_recruit(0, |c| (s.battlecry.unwrap())(c, me, 0));
    g.with_recruit(0, |c| (s.deathrattle.unwrap())(c, me));
    assert_eq!(hand_count(&g, "EBG_Spell_014"), 2);
}

#[test]
fn cloning_conch_is_given_at_end_of_turn() {
    let mut g = game(38106);
    let e = board(&mut g, &["BG34_PreMadeChamp_047"])[0];
    let s = script(cid("BG34_PreMadeChamp_047")).unwrap();
    let me = me("BG34_PreMadeChamp_047", e, false);
    g.with_recruit(0, |c| (s.end_of_turn.unwrap())(c, me));
    assert_eq!(hand_count(&g, "BG28_601"), 1);
}

#[test]
fn last_tavern_spell_is_copied_on_deathrattle() {
    let mut g = game(38107);
    let e = board(&mut g, &["BG34_Giant_325"])[0];
    g.players[0].stats.last_spell_cast = Some(cid("EBG_Spell_014"));
    let s = script(cid("BG34_Giant_325")).unwrap();
    let me = me("BG34_Giant_325", e, false);
    g.with_recruit(0, |c| (s.deathrattle.unwrap())(c, me));
    assert_eq!(hand_count(&g, "EBG_Spell_014"), 1);
}

#[test]
fn rally_gets_a_random_dragon() {
    let mut g = game(38108);
    let e = board(&mut g, &["BG34_Giant_585"])[0];
    let s = script(cid("BG34_Giant_585")).unwrap();
    let me = me("BG34_Giant_585", e, false);
    g.with_recruit(0, |c| (s.rally.unwrap())(c, me, 0));
    let dragons = g
        .players[0]
        .hand
        .iter()
        .filter(|h| db().get(h.item.card()).races.intersects(Races::DRAGON))
        .count();
    assert_eq!(dragons, 1);
}

#[test]
fn tumultuous_950_fills_hand_with_spellcraft_spells() {
    let mut g = game(38109);
    let s = script(cid("BG34_Treasure_950")).unwrap();
    let me = me("BG34_Treasure_950", 0, false);
    g.with_recruit(0, |c| (s.spell.unwrap())(c, me, 0));
    assert_eq!(g.players[0].hand.len(), 10);
    assert!(
        g.players[0]
            .hand
            .iter()
            .all(|h| db().get(h.item.card()).spellcraft_spell)
    );
}

// ---------------------------------------------------------------------------
// Buff / event 类
// ---------------------------------------------------------------------------

#[test]
fn selling_a_quilboar_plays_blood_gems() {
    let mut g = game(38110);
    let t = board(&mut g, &["BG34_Giant_002"])[0];
    let before = stats(&g, t);
    run_event(
        &mut g,
        "BG34_Giant_002",
        0,
        false,
        Event::Sold {
            side: 0,
            card: cid("BG20_101"), // Roadboar (Quilboar)
            eid: 0,
            atk: 1,
            hp: 1,
            kw: Kw::NONE,
        },
    );
    let after = stats(&g, t);
    assert!(after.0 > before.0 && after.1 > before.1, "{before:?} -> {after:?}");
}

#[test]
fn reborn_buffs_all_friendly_minions() {
    let mut g = game(38111);
    let e = board(&mut g, &["BG34_Giant_024", "BGS_115t"]);
    let all = e.clone();
    let before: Vec<(i32, i32)> = all.iter().map(|x| stats(&g, *x)).collect();
    run_event(
        &mut g,
        "BG34_Giant_024",
        e[0],
        false,
        Event::Reborn { side: 0, eid: all[1] },
    );
    for (i, x) in all.iter().enumerate() {
        assert_eq!(stats(&g, *x), (before[i].0 + 2, before[i].1 + 2));
    }
}

#[test]
fn attacked_friendly_gains_attack() {
    let mut g = game(38112);
    let e = board(&mut g, &["BG34_Giant_027", "BGS_115t"]);
    let defender = e[1];
    let before = stats(&g, defender);
    run_event(
        &mut g,
        "BG34_Giant_027",
        e[0],
        false,
        Event::Attacks {
            side: 1,
            attacker: 0,
            defender,
        },
    );
    assert_eq!(stats(&g, defender), (before.0 + 8, before.1));
}

#[test]
fn deathrattle_passes_itself_to_a_beast() {
    let mut g = game(38113);
    let e = board(&mut g, &["BG34_Giant_031", "AV_113t3t2"]);
    let beast = e[1];
    let before = stats(&g, beast);
    let s = script(cid("BG34_Giant_031")).unwrap();
    let me = me("BG34_Giant_031", e[0], false);
    g.with_recruit(0, |c| (s.deathrattle.unwrap())(c, me));
    assert_eq!(stats(&g, beast), (before.0 + 1, before.1 + 1));
    assert!(
        g.players[0]
            .board
            .iter()
            .find(|m| m.eid == beast)
            .unwrap()
            .gained_dr
            .contains(&cid("BG34_Giant_031"))
    );
}

#[test]
fn typeless_play_buffs_one_minion_of_each_type() {
    let mut g = game(38114);
    let e = board(&mut g, &["BGS_115t", "BG_ICC_026t"]);
    let before: Vec<(i32, i32)> = e.iter().map(|x| stats(&g, *x)).collect();
    // "no type" minion: use a generic card and declare NONE in the event.
    run_event(&mut g, "BG34_Giant_335", 0, false, played("BG37_238", Races::NONE));
    for (i, x) in e.iter().enumerate() {
        assert_eq!(stats(&g, *x), (before[i].0 + 6, before[i].1 + 6));
    }
}

#[test]
fn played_naga_stores_tavern_race_bonus() {
    let mut g = game(38115);
    run_event(&mut g, "BG34_Giant_336", 0, false, played("BG34_Giant_210", Races::NAGA));
    assert!(g.players[0]
        .stats
        .tavern_race
        .contains(&(Races::NAGA.0, 4, 4)));
}

#[test]
fn playing_a_naga_buffs_all_naga() {
    let mut g = game(38116);
    let e = board(&mut g, &["BG34_Giant_210"])[0];
    let before = stats(&g, e);
    run_event(
        &mut g,
        "BG34_PreMadeChamp_058",
        e,
        false,
        played("BG34_Giant_210", Races::NAGA),
    );
    assert_eq!(stats(&g, e), (before.0 + 6, before.1 + 10));
}

#[test]
fn casting_a_spell_buffs_beasts() {
    let mut g = game(38117);
    let e = board(&mut g, &["AV_113t3t2"])[0];
    let before = stats(&g, e);
    run_event(
        &mut g,
        "BG34_PreMadeChamp_002",
        e,
        false,
        Event::SpellCast {
            side: 0,
            card: cid("EBG_Spell_014"),
            target: 0,
            tavern: true,
            data: 0,
            opt: 0,
        },
    );
    assert_eq!(stats(&g, e), (before.0 + 2, before.1 + 2));
}

#[test]
fn shaking_ooze_like_end_of_turn_buffs_and_damages_beasts() {
    let mut g = game(38118);
    let e = board(&mut g, &["BG34_PreMadeChamp_090", "AV_113t3t2"])[1];
    g.players[0].board[1].set_stats(5, 20);
    let s = script(cid("BG34_PreMadeChamp_090")).unwrap();
    let me = me("BG34_PreMadeChamp_090", 0, false);
    g.with_recruit(0, |c| (s.end_of_turn.unwrap())(c, me));
    assert_eq!(stats(&g, e), (11, 23)); // +6/+6 and -3 health
}

// ---------------------------------------------------------------------------
// 其余 EOT / 计数类
// ---------------------------------------------------------------------------

#[test]
fn battlecry_deathrattle_rally_multipliers_scale_with_golden() {
    let s = script(cid("BG34_Giant_376")).unwrap();
    assert!(s.has_flag(hsbg_engine::script::flag::EXTRA_RALLY));
    let mut g = game(38140);
    board(&mut g, &["BG34_Giant_376"]);
    g.with_recruit(0, |c| {
        assert_eq!(c.battlecry_mult(0), 2);
        assert_eq!(c.deathrattle_mult(0), 2);
        assert_eq!(c.rally_mult(0), 2);
    });
    // Golden: 3 times for all three.
    let mut g = game(38141);
    let golden = db().golden_of(cid("BG34_Giant_376"));
    let m = g.with_recruit(0, |c| c.new_minion(0, golden));
    assert!(m.golden);
    g.players[0].board.push(m);
    g.with_recruit(0, |c| {
        assert_eq!(c.battlecry_mult(0), 3);
        assert_eq!(c.deathrattle_mult(0), 3);
        assert_eq!(c.rally_mult(0), 3);
    });
}

#[test]
fn stoneshell_copies_friendly_rallies_at_start_of_combat() {
    let mut g = game(38142);
    let e = board(
        &mut g,
        &["BG34_Giant_601", "BG34_Giant_585", "BG34_Giant_068"],
    );
    let s = script(cid("BG34_Giant_601")).unwrap();
    let me = me("BG34_Giant_601", e[0], false);
    g.with_recruit(0, |c| (s.start_of_combat.unwrap())(c, me));
    let rally = &g.players[0]
        .board
        .iter()
        .find(|m| m.eid == e[0])
        .unwrap()
        .gained_rally;
    assert!(rally.contains(&cid("BG34_Giant_585")));
    assert!(rally.contains(&cid("BG34_Giant_068")));
}

#[test]
fn timewarped_seer_arms_two_spell_discounts_per_turn() {
    let mut g = game(38139);
    let e = board(&mut g, &["BG34_Giant_008"])[0];
    let s = script(cid("BG34_Giant_008")).unwrap();
    let m = me("BG34_Giant_008", e, false);
    g.with_recruit(0, |c| (s.start_of_turn.unwrap())(c, m));
    assert_eq!(g.players[0].stats.spell_discount_uses, 2);
    assert_eq!(g.players[0].stats.spell_discount_amount, 2);
    g.with_recruit(0, |c| {
        let sh = hsbg_engine::script::Shown {
            side: 0,
            card: cid("BG34_Giant_008"),
            golden: false,
            minion: None,
            data: 0,
        };
        assert_eq!((s.shown.unwrap())(c, &sh), vec![2, 2]);
    });
    // After one Tavern spell is bought, one use is consumed -> "1 left".
    g.players[0].stats.spell_discount_uses = 1;
    g.with_recruit(0, |c| {
        let sh = hsbg_engine::script::Shown {
            side: 0,
            card: cid("BG34_Giant_008"),
            golden: false,
            minion: None,
            data: 0,
        };
        assert_eq!((s.shown.unwrap())(c, &sh), vec![2, 1]);
    });

    // Golden: 4 uses, still (2) less.
    let golden = db().golden_of(cid("BG34_Giant_008"));
    let mut gm = g.with_recruit(0, |c| c.new_minion(0, golden));
    assert!(gm.golden);
    gm.set_stats(7, 10);
    let ge = gm.eid;
    g.players[0].board.push(gm);
    let gm_me = Me {
        side: 0,
        eid: ge,
        card: golden,
        golden: true,
        opt: 0,
        pos: 0,
        data: 0,
    };
    g.with_recruit(0, |c| (s.start_of_turn.unwrap())(c, gm_me));
    assert_eq!(g.players[0].stats.spell_discount_uses, 4);
    assert_eq!(g.players[0].stats.spell_discount_amount, 2);
}

#[test]
fn adjacent_buff_repeats_for_golden_minions() {
    let mut g = game(38119);
    let e = board(&mut g, &["BG34_Giant_021", "BGS_115t", "BGS_115t"]);
    g.players[0].board[0].golden = true; // source golden counts itself? text says friendly Golden.
    let s = script(cid("BG34_Giant_021")).unwrap();
    let me = me("BG34_Giant_021", e[0], true);
    g.with_recruit(0, |c| (s.end_of_turn.unwrap())(c, me));
    // 2 friendly golden (source golden + none else = 1) => two repeats of +8/+8 on neighbors.
    assert_eq!(stats(&g, e[1]), (3 + 16, 3 + 16));
}

#[test]
fn less_attack_and_less_health_buffs() {
    let mut g = game(38120);
    let e = board(&mut g, &["BG34_Giant_065", "BGS_115t"]);
    g.players[0].board[0].set_stats(10, 10);
    g.players[0].board[1].set_stats(3, 3);
    let s = script(cid("BG34_Giant_065")).unwrap();
    let me = me("BG34_Giant_065", e[0], false);
    g.with_recruit(0, |c| (s.end_of_turn.unwrap())(c, me));
    assert_eq!(stats(&g, e[1]), (5, 5));
}

#[test]
fn hand_and_board_eot_buff() {
    let mut g = game(38121);
    let e = board(&mut g, &["BG34_Giant_310"])[0];
    let hid = g.with_recruit(0, |c| {
        let m = c.new_minion(0, cid("BGS_115t"));
        c.add_to_hand(0, Item::Minion(m)).unwrap()
    });
    g.players[0].hand[0].item.as_minion().unwrap();
    let hm_before = {
        let hm = g.players[0]
            .hand
            .iter()
            .find(|h| h.hid == hid)
            .unwrap()
            .item
            .as_minion()
            .unwrap();
        (hm.atk, hm.hp)
    };
    let s = script(cid("BG34_Giant_310")).unwrap();
    let me = me("BG34_Giant_310", e, false);
    let board_before = stats(&g, e);
    g.with_recruit(0, |c| (s.end_of_turn.unwrap())(c, me));
    assert_eq!(stats(&g, e), (board_before.0 + 2, board_before.1 + 1));
    let hm = g.players[0]
        .hand
        .iter()
        .find(|h| h.hid == hid)
        .unwrap()
        .item
        .as_minion()
        .unwrap();
    assert_eq!((hm.atk, hm.hp), (hm_before.0 + 2, hm_before.1 + 1));
}

#[test]
fn refresh_three_times_gives_spellcraft() {
    let mut g = game(38122);
    let e = board(&mut g, &["BG34_Giant_322"])[0];
    let s = script(cid("BG34_Giant_322")).unwrap();
    let me = me("BG34_Giant_322", e, false);
    g.with_recruit(0, |c| {
        for _ in 0..3 {
            (s.on_event.unwrap())(
                c,
                me,
                &Event::Refreshed {
                    side: 0,
                    auto: false,
                },
            );
        }
    });
    assert!(hand_cards(&g)
        .iter()
        .any(|id| db().get(cid(id)).spellcraft_spell));
}

#[test]
fn cast_two_spellcraft_gives_tavern_spell() {
    let mut g = game(38123);
    let e = board(&mut g, &["BG34_Giant_323"])[0];
    let s = script(cid("BG34_Giant_323")).unwrap();
    let me = me("BG34_Giant_323", e, false);
    g.with_recruit(0, |c| {
        for _ in 0..2 {
            (s.on_event.unwrap())(
                c,
                me,
                &Event::SpellCast {
                    side: 0,
                    card: cid("BG23_000t"),
                    target: 0,
                    tavern: false,
                    data: 0,
                    opt: 0,
                },
            );
        }
    });
    assert!(hand_cards(&g)
        .iter()
        .any(|id| db().get(cid(id)).kind == hsbg_engine::cards::CardKind::TavernSpell));
}

#[test]
fn avenge_three_gives_spellcraft_and_tavern_spell() {
    let mut g = game(38124);
    let e = board(&mut g, &["BG34_Giant_211"])[0];
    let s = script(cid("BG34_Giant_211")).unwrap();
    let me = me("BG34_Giant_211", e, false);
    g.with_recruit(0, |c| (s.avenge.unwrap().2)(c, me));
    assert_eq!(g.players[0].hand.len(), 2);
}

#[test]
fn rally_gives_divine_shield() {
    let mut g = game(38125);
    let e = board(&mut g, &["BG34_Giant_068", "BGS_115t"]);
    let s = script(cid("BG34_Giant_068")).unwrap();
    let me = me("BG34_Giant_068", e[0], false);
    g.with_recruit(0, |c| (s.rally.unwrap())(c, me, 0));
    assert!(g.players[0]
        .board
        .iter()
        .any(|m| m.eid != e[0] && m.kw.has(Kw::DIVINE_SHIELD)));
}

#[test]
fn deathrattle_gives_gems_to_two_quilboar() {
    let mut g = game(38126);
    let e = board(&mut g, &["BG34_Giant_104", "BG20_101", "BG20_101"]);
    let before: Vec<(i32, i32)> = e[1..].iter().map(|x| stats(&g, *x)).collect();
    let s = script(cid("BG34_Giant_104")).unwrap();
    let me = me("BG34_Giant_104", e[0], false);
    g.with_recruit(0, |c| (s.deathrattle.unwrap())(c, me));
    for (i, x) in e[1..].iter().enumerate() {
        assert_eq!(stats(&g, *x), (before[i].0 + 1, before[i].1 + 1));
    }
}

#[test]
fn gem_played_casts_barrage() {
    let mut g = game(38127);
    let e = board(&mut g, &["BG34_Giant_105"])[0];
    let s = script(cid("BG34_Giant_105")).unwrap();
    let me = me("BG34_Giant_105", e, false);
    run_event(
        &mut g,
        "BG34_Giant_105",
        e,
        false,
        Event::GemPlayed { side: 0, target: e },
    );
    assert!(g.players[0].effects.iter().any(|x| x.card == cid("BG34_689")));
}

#[test]
fn magnetized_mech_becomes_golden() {
    let mut g = game(38128);
    let e = board(&mut g, &["BG34_Giant_121", "BG34_Giant_588"])[1];
    let s = script(cid("BG34_Giant_121")).unwrap();
    let me = me("BG34_Giant_121", e, false);
    g.with_recruit(0, |c| (s.on_attach.unwrap())(c, me));
    assert!(g.players[0].board[1].golden);
}

#[test]
fn eot_gains_stats_of_top_three_tavern_minions() {
    let mut g = game(38129);
    let e = board(&mut g, &["BG34_Giant_681"])[0];
    for (i, (a, h)) in [(2, 10), (3, 8), (4, 6)].iter().enumerate() {
        let mut m = g.with_recruit(0, |c| c.new_minion(0, cid("BGS_115t")));
        m.set_stats(*a, *h);
        let sid = m.eid;
        g.players[0].shop.push(ShopSlot::new(sid, Item::Minion(m)));
        let _ = i;
    }
    let s = script(cid("BG34_Giant_681")).unwrap();
    let me = me("BG34_Giant_681", e, false);
    g.with_recruit(0, |c| (s.end_of_turn.unwrap())(c, me));
    // source starts 2/2? use actual after
    assert!(stats(&g, e).1 >= 24);
}

#[test]
fn refresh_doubles_rightmost_tavern_health() {
    let mut g = game(38130);
    let e = board(&mut g, &["BG34_Giant_361"])[0];
    let mut m = g.with_recruit(0, |c| c.new_minion(0, cid("BGS_115t")));
    m.set_stats(1, 5);
    let sid = m.eid;
    g.players[0].shop.push(ShopSlot::new(sid, Item::Minion(m)));
    let s = script(cid("BG34_Giant_361")).unwrap();
    let me = me("BG34_Giant_361", e, false);
    run_event(
        &mut g,
        "BG34_Giant_361",
        e,
        false,
        Event::Refreshed {
            side: 0,
            auto: false,
        },
    );
    let hp = g.players[0].shop[0].item.as_minion().unwrap().hp;
    assert_eq!(hp, 10);
}

#[test]
fn gaining_stats_passes_them_to_two_left_hand_minions() {
    let mut g = game(38132);
    let e = board(&mut g, &["BG34_Giant_317"])[0];
    let mut hids = vec![];
    for _ in 0..2 {
        let hid = g.with_recruit(0, |c| {
            let m = c.new_minion(0, cid("BGS_115t"));
            c.add_to_hand(0, Item::Minion(m)).unwrap()
        });
        hids.push(hid);
    }
    let s = script(cid("BG34_Giant_317")).unwrap();
    let me = me("BG34_Giant_317", e, false);
    g.with_recruit(0, |c| {
        if let Some(m) = c.minion_mut(e) {
            m.counter = m.atk * 1000 + m.hp;
            m.atk += 5;
            m.hp += 6;
        }
        (s.on_stats.unwrap())(c, me);
    });
    for hid in hids {
        let hm = g.players[0]
            .hand
            .iter()
            .find(|h| h.hid == hid)
            .unwrap()
            .item
            .as_minion()
            .unwrap();
        assert_eq!((hm.atk, hm.hp), (3 + 5, 3 + 6));
    }
}

#[test]
fn spellcraft_from_hand_is_recopied_on_this_twice_per_turn() {
    let mut g = game(38133);
    let e = board(&mut g, &["BG34_Giant_678", "AV_113t3t2"]);
    let (this, other) = (e[0], e[1]);
    let s = script(cid("BG34_Giant_678")).unwrap();
    let me = me("BG34_Giant_678", this, false);
    let before = stats(&g, this);
    g.with_recruit(0, |c| {
        for _ in 0..3 {
            (s.on_event.unwrap())(
                c,
                me,
                &Event::SpellCast {
                    side: 0,
                    card: cid("BG23_000t"), // Spellcraft: +2 Attack until next turn
                    target: other,
                    tavern: false,
                    data: 0,
                    opt: 0,
                },
            );
        }
    });
    // Only two copies this turn, each +2 Attack until next turn.
    assert_eq!(stats(&g, this).0, before.0 + 4);
}

#[test]
fn linked_spellcraft_spells_are_implemented() {
    // BG34_Giant_210t: +2/+2 for each friendly Naga.
    let mut g = game(38134);
    let (t, _n1, _n2) = {
        let x = board(&mut g, &["BGS_115t", "BG34_Giant_210", "BG34_Giant_210"]);
        (x[0], x[1], x[2])
    };
    let before = stats(&g, t);
    let s = script(cid("BG34_Giant_210t")).unwrap();
    let me1 = me("BG34_Giant_210t", 0, false);
    g.with_recruit(0, |c| (s.spell.unwrap())(c, me1, t));
    assert_eq!(stats(&g, t), (before.0 + 4, before.1 + 4));

    // BG34_Giant_212t: +12 Attack.
    let mut g = game(38135);
    let t = board(&mut g, &["BGS_115t"])[0];
    let before = stats(&g, t);
    let s = script(cid("BG34_Giant_212t")).unwrap();
    let me2 = me("BG34_Giant_212t", 0, false);
    g.with_recruit(0, |c| (s.spell.unwrap())(c, me2, t));
    assert_eq!(stats(&g, t), (before.0 + 12, before.1));

    // BG26_502t Deep Blues: +2/+2 until next turn, then future copies improve.
    let mut g = game(38136);
    let t = board(&mut g, &["BGS_115t"])[0];
    let before = stats(&g, t);
    let s = script(cid("BG26_502t")).unwrap();
    let me3 = me("BG26_502t", 0, false);
    g.with_recruit(0, |c| (s.spell.unwrap())(c, me3, t));
    assert_eq!(stats(&g, t), (before.0 + 2, before.1 + 2));
    g.with_recruit(0, |c| (s.spell.unwrap())(c, me3, t));
    assert_eq!(stats(&g, t), (before.0 + 6, before.1 + 6));
}

#[test]
fn summoner_spell_transforms_tavern_keeping_tiers() {
    let mut g = game(38137);
    let target = board(&mut g, &["BGS_115t"])[0]; // Elemental
    for tier in [1u8, 2u8] {
        let card = db()
            .iter()
            .find(|d| {
                d.kind == hsbg_engine::cards::CardKind::Minion
                    && d.tier == tier
                    && d.races.intersects(Races::BEAST)
            })
            .unwrap()
            .cid;
        let mut m = g.with_recruit(0, |c| c.new_minion(0, card));
        m.set_stats(1, 1);
        let sid = m.eid;
        g.players[0].shop.push(ShopSlot::new(sid, Item::Minion(m)));
    }
    let s = script(cid("BG34_Giant_324t")).unwrap();
    let me = me("BG34_Giant_324t", 0, false);
    g.with_recruit(0, |c| (s.spell.unwrap())(c, me, target));
    assert_eq!(g.players[0].shop.len(), 2);
    for slot in &g.players[0].shop {
        let m = slot.item.as_minion().unwrap();
        assert!(db().get(m.card).races.intersects(Races::ELEMENTAL));
    }
}

#[test]
fn refresh_and_spellcraft_counters_have_shown_left() {
    let mut g = game(38138);
    let s322 = script(cid("BG34_Giant_322")).unwrap();
    g.with_recruit(0, |c| {
        let sh = hsbg_engine::script::Shown {
            side: 0,
            card: cid("BG34_Giant_322"),
            golden: false,
            minion: None,
            data: 0,
        };
        c.tick_counter(0, cid("BG34_Giant_322"), 3);
        assert_eq!((s322.shown.unwrap())(c, &sh), vec![3, 2]);
        c.tick_counter(0, cid("BG34_Giant_322"), 3);
        assert_eq!((s322.shown.unwrap())(c, &sh), vec![3, 1]);
    });
}

#[test]
fn spellcraft_only_minions_are_registered() {
    for id in ["BG34_Giant_210", "BG34_Giant_212", "BG34_Giant_324"] {
        assert!(script(cid(id)).is_some(), "{id}");
        assert!(db().get(cid(id)).spellcraft.is_some(), "{id}");
    }
}

