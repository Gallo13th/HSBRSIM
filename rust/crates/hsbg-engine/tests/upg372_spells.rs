//! 37.2.0 新法术行为测试（upg372_spells）。
//!
//! 覆盖 9 张新入池法术 + 5 张 Timewarp Power 法术；数据真值 `data/p2_372/cards_372.json`。
//! 使用真实 `Game`/`Ctx`/hook 分发；不 mock 脚本。

use hsbg_engine::actions::Action;
use hsbg_engine::cards::{cid, db};
use hsbg_engine::script::{script, Me};
use hsbg_engine::state::{Minion, Pending};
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

fn give(g: &mut Game, id: &str) {
    let card = cid(id);
    g.with_recruit(0, |c| {
        c.give_card(0, card);
    });
}

fn cast(g: &mut Game, id: &str, target: EntityId) {
    let card = cid(id);
    give(g, id);
    let hand = g.players[0]
        .hand
        .iter()
        .position(|h| h.item.card() == card)
        .expect("spell in hand");
    g.apply(0, Action::Play { hand, pos: 0 }).unwrap();
    if let Some(Pending::Target { options, .. }) = g.players[0].pending.last() {
        let i = options.iter().position(|e| *e == target).expect("target offered");
        g.apply(0, Action::Choose(i)).unwrap();
    }
}

fn hand_count(g: &Game, id: &str) -> usize {
    g.players[0]
        .hand
        .iter()
        .filter(|h| h.item.card() == cid(id))
        .count()
}

fn stats(g: &Game, eid: EntityId) -> (i32, i32) {
    let m = g.players[0].board.iter().find(|m| m.eid == eid).unwrap();
    (m.atk, m.hp)
}

fn has_kw(g: &Game, eid: EntityId, k: Kw) -> bool {
    g.players[0]
        .board
        .iter()
        .find(|m| m.eid == eid)
        .is_some_and(|m| m.kw.has(k))
}

fn attached(g: &Game, eid: EntityId, id: &str) -> bool {
    g.players[0]
        .board
        .iter()
        .find(|m| m.eid == eid)
        .is_some_and(|m| m.attached.contains(&cid(id)))
}

// ---------------------------------------------------------------------------
// 9 张新入池法术
// ---------------------------------------------------------------------------

#[test]
fn command_the_elements_gives_all_four_invocations() {
    let mut g = game(37201);
    cast(&mut g, "BG37_894", 0);
    for id in ["BG37_890", "BG37_891", "BG37_892", "BG37_893"] {
        assert_eq!(hand_count(&g, id), 1, "{id} should be in hand once");
    }
}

#[test]
fn dragonstorm_attaches_end_of_turn_buff_to_dragons_only() {
    let mut g = game(37202);
    // Onyxian Whelp (Dragon) + Harmless Bonehead (non-Dragon).
    let (dragon, other) = {
        let e = board(&mut g, &["BG22_HERO_305t", "BG28_300"]);
        (e[0], e[1])
    };
    let before = stats(&g, dragon);
    let other_before = stats(&g, other);
    cast(&mut g, "BG37_311", 0);
    assert!(attached(&g, dragon, "BG37_311"));
    assert!(!attached(&g, other, "BG37_311"));
    g.with_recruit(0, |c| {
        c.run_board_hook(0, |s| s.end_of_turn, 1, "end of turn");
    });
    assert_eq!(stats(&g, dragon), (before.0 + 2, before.1 + 2));
    assert_eq!(stats(&g, other), other_before); // untouched
}

/// What an end of turn adds to a minion.
fn end_of_turn_gain(g: &mut Game, e: EntityId) -> (i32, i32) {
    let was = stats(g, e);
    g.with_recruit(0, |c| c.run_board_hook(0, |s| s.end_of_turn, 1, "end of turn"));
    let now = stats(g, e);
    (now.0 - was.0, now.1 - was.1)
}

/// From a real game: Scaled Sovereign's casts at +1/+1 extra spell stats gave each Dragon 3/3, 6/6, 9/9...
/// and one at +5/+1 took 24/21 to 31/24; every end of turn then gave the sum.
#[test]
fn dragonstorm_casts_add_up_with_the_spell_bonus_of_each() {
    let mut g = game(37210);
    let dragon = board(&mut g, &["BG22_HERO_305t"])[0];
    cast(&mut g, "BG37_311", 0);
    assert_eq!(end_of_turn_gain(&mut g, dragon), (2, 2));
    g.players[0].stats.spell_atk = 5;
    g.players[0].stats.spell_hp = 1;
    cast(&mut g, "BG37_311", 0);
    assert_eq!(end_of_turn_gain(&mut g, dragon), (9, 5));
    assert_eq!(end_of_turn_gain(&mut g, dragon), (9, 5), "again each turn");
}

#[test]
fn echoing_roar_casts_add_up_with_the_spell_bonus_of_each() {
    let mut g = game(37211);
    let e = board(&mut g, &["BG28_300"])[0];
    cast(&mut g, "BG28_814", e);
    g.players[0].stats.spell_hp = 2;
    cast(&mut g, "BG28_814", e);
    assert_eq!(end_of_turn_gain(&mut g, e), (6, 8));
}

#[test]
fn unholy_ritual_casts_add_up() {
    let mut g = game(37212);
    let e = board(&mut g, &["BG28_300"])[0];
    for n in 1..=2 {
        cast(&mut g, "BG37_900", e);
        let m = g.players[0].board.iter().find(|m| m.eid == e).unwrap();
        assert_eq!(m.attached.iter().filter(|a| **a == cid("BG37_900")).count(), n);
    }
}

#[test]
fn invocation_of_air_buffs_and_gives_windfury_only_to_elementals() {
    let mut g = game(37203);
    let (elemental, other) = {
        let e = board(&mut g, &["BGS_115t", "BG28_300"]);
        (e[0], e[1])
    };
    let before = stats(&g, elemental);
    cast(&mut g, "BG37_893", elemental);
    assert_eq!(stats(&g, elemental), (before.0 + 5, before.1 + 5));
    assert!(has_kw(&g, elemental, Kw::WINDFURY));
    let other_before = stats(&g, other);
    cast(&mut g, "BG37_893", other);
    assert_eq!(stats(&g, other), (other_before.0 + 5, other_before.1 + 5));
    assert!(!has_kw(&g, other, Kw::WINDFURY));
}

#[test]
fn invocation_of_earth_buffs_and_gives_taunt_only_to_elementals() {
    let mut g = game(37204);
    let elemental = board(&mut g, &["BGS_115t"])[0];
    let before = stats(&g, elemental);
    cast(&mut g, "BG37_891", elemental);
    assert_eq!(stats(&g, elemental), (before.0 + 3, before.1 + 3));
    assert!(has_kw(&g, elemental, Kw::TAUNT));
}

#[test]
fn invocation_of_fire_buffs_and_gives_reborn_only_to_elementals() {
    let mut g = game(37205);
    let elemental = board(&mut g, &["BGS_115t"])[0];
    let before = stats(&g, elemental);
    cast(&mut g, "BG37_892", elemental);
    assert_eq!(stats(&g, elemental), (before.0 + 4, before.1 + 4));
    assert!(has_kw(&g, elemental, Kw::REBORN));
}

#[test]
fn invocation_of_water_buffs_and_gives_divine_shield_only_to_elementals() {
    let mut g = game(37206);
    let elemental = board(&mut g, &["BGS_115t"])[0];
    let before = stats(&g, elemental);
    cast(&mut g, "BG37_890", elemental);
    assert_eq!(stats(&g, elemental), (before.0 + 6, before.1 + 6));
    assert!(has_kw(&g, elemental, Kw::DIVINE_SHIELD));
}

#[test]
fn tumultuous_growth_casts_random_tavern_spells() {
    let mut g = game(37207);
    let target = board(&mut g, &["BGS_115t"])[0];
    let before = g.players[0].stats.tavern_spells_cast;
    cast(&mut g, "BG37_901", target);
    // 本体 1 次 + script_data 的 2 次随机酒馆法术（至少 1 次能抽到 Tier<=1 的法术）。
    let after = g.players[0].stats.tavern_spells_cast;
    assert!(after >= before + 2, "own + random casts: {before} -> {after}");
}

#[test]
fn unholy_ritual_gives_undead_a_deathrattle_that_summons_two_skeletons() {
    let mut g = game(37208);
    let undead = board(&mut g, &["BG_ICC_026t"])[0];
    cast(&mut g, "BG37_900", undead);
    assert!(attached(&g, undead, "BG37_900"));
    g.with_recruit(0, |c| {
        c.destroy(undead);
        c.resolve_deaths();
    });
    let skeletons = g.players[0]
        .board
        .iter()
        .filter(|m| m.card == cid("BG_ICC_026t"))
        .count();
    assert_eq!(skeletons, 2);
}

#[test]
fn goldrinns_blessing_grants_global_beast_bonus() {
    let mut g = game(37209);
    cast(&mut g, "BG37_320", 0);
    assert!(g.players[0]
        .stats
        .race_bonus
        .contains(&(Races::BEAST.0, 1, 1)));
    // A Beast created after the spell gets the bonus (wherever it is).
    let beast = g.with_recruit(0, |c| c.new_minion(0, cid("AV_113t3t2")));
    assert_eq!((beast.atk, beast.hp), (2 + 1, 2 + 1));
}

// ---------------------------------------------------------------------------
// 5 张 Timewarp Power 法术
// ---------------------------------------------------------------------------

#[test]
fn power_spells_set_the_second_hero_power_by_name() {
    for (id, expect_name) in [
        ("BG37_HeroPowerSpell_000", "Lucky Roll"),
        ("BG37_HeroPowerSpell_001", "Double Time"),
        ("BG37_HeroPowerSpell_003", "Growing Collection"),
        ("BG37_HeroPowerSpell_004", "Alternate Timeline"),
        ("BG37_HeroPowerSpell_005", "Cloning Gallery"),
    ] {
        let mut g = game(37210);
        let card = cid(id);
        let s = script(card).expect(id);
        assert!(s.has_flag(hsbg_engine::script::flag::CAST_ON_BUY), "{id}");
        g.with_recruit(0, |c| {
            let me = Me {
                side: 0,
                eid: 0,
                card,
                golden: false,
                opt: 0,
                pos: 0,
                data: 0,
            };
            s.spell.unwrap()(c, me, 0);
        });
        let got = g.players[0].powers.get(1).expect("second hero power");
        assert_eq!(db().get(got.card).name, expect_name, "{id}");
    }
}

#[test]
fn power_spell_without_a_target_needs_no_hand_card() {
    // `flag::CAST_ON_BUY` 的钩子与“购买时施放”解耦：直接执行 spell 钩子即生效（上面已覆盖），
    // 这里只锁住 target 规格为空，避免被误当成需要目标的法术。
    for id in [
        "BG37_HeroPowerSpell_000",
        "BG37_HeroPowerSpell_001",
        "BG37_HeroPowerSpell_003",
        "BG37_HeroPowerSpell_004",
        "BG37_HeroPowerSpell_005",
    ] {
        let s = script(cid(id)).unwrap();
        assert_eq!(s.spell_target, hsbg_engine::script::TargetSpec::None, "{id}");
    }
}
