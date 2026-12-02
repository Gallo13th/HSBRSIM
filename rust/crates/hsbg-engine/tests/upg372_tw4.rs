//! 37.2.0 Timewarped 池 D 批（`upg372_tw4`）行为契约测试：6 张剩余 Timewarped 酒馆法术。
//!
//! 5 张已实现（BG37_Giant_880/882/885/886/889）；BG37_Giant_887 Timewarped Wisdomball
//! 依赖 helpful 系统的“本回合刷新”来源，暂 blocked（见实现文件头）。
//!
//! 运行：cargo test --release -p hsbg-engine --test upg372_tw4

mod common;

use common::*;
use hsbg_engine::cards::{CardId, cid, db};
use hsbg_engine::script::{Shown, script};

/// (card, attached Dark Gifts) of the hand minions, left to right.
fn hand_minions(g: &Game, p: PlayerId) -> Vec<(CardId, Vec<CardId>)> {
    g.players[p]
        .hand
        .iter()
        .filter_map(|h| h.item.as_minion().map(|m| (m.card, m.attached.clone())))
        .collect()
}

/// Numbers `Script::shown` reports for a fresh copy of `id` at the game's current turn.
fn shown_numbers(g: &mut Game, p: PlayerId, id: &str) -> Vec<i32> {
    let card = cid(id);
    g.with_recruit(p, |c| {
        let sh = Shown {
            side: p,
            card,
            golden: db().get(card).normal.is_some(),
            minion: None,
            data: 0,
        };
        (script(card).unwrap().shown.unwrap())(c, &sh)
    })
}

// ══════════════════════════════════════════════════════════════════════
// BG37_Giant_880 Timewarped Piggy Bank
// ══════════════════════════════════════════════════════════════════════

#[test]
fn piggy_bank_gains_two_gold_and_improves_one_each_turn() {
    let mut g = game(1801);
    g.players[0].gold = 0;
    give(&mut g, 0, "BG37_Giant_880");
    play_last(&mut g, 0);
    assert_eq!(g.players[0].gold, 2, "turn 1: 2 Gold");
    assert_eq!(shown_numbers(&mut g, 0, "BG37_Giant_880"), vec![2]);

    let mut g = game(1802);
    g.turn = 3;
    g.players[0].gold = 0;
    give(&mut g, 0, "BG37_Giant_880");
    play_last(&mut g, 0);
    assert_eq!(g.players[0].gold, 4, "turn 3: 2 + 2 improvements");
    assert_eq!(shown_numbers(&mut g, 0, "BG37_Giant_880"), vec![4]);
}

// ══════════════════════════════════════════════════════════════════════
// BG37_Giant_882 Timewarped Telescope
// ══════════════════════════════════════════════════════════════════════

#[test]
fn telescope_discovers_a_dark_gift_minion_of_the_most_common_type() {
    let mut g = game(1821);
    g.turn = 5; // Dark Gift 窗口从第 3 回合起才有
    set_board(&mut g, 0, &["BGS_126"]); // Wildfire Elemental
    g.universe = vec![cid("BGS_126"), cid("BG31_812")];
    g.pool.put(cid("BGS_126"), 6);
    g.pool.put(cid("BG31_812"), 6);
    give(&mut g, 0, "BG37_Giant_882");
    play_last(&mut g, 0);

    let Some(Pending::Discover { options, .. }) = g.players[0].pending.last().cloned() else {
        panic!("Telescope: Discover expected")
    };
    assert!(!options.is_empty());
    for it in &options {
        let m = it.as_minion().expect("a minion option");
        assert!(
            db().get(m.card).races.intersects(Races::ELEMENTAL),
            "most common type is Elemental, got {}",
            db().get(m.card).id
        );
        assert!(!m.attached.is_empty(), "the option has a Dark Gift");
    }
    g.apply(0, Action::Choose(0)).unwrap();
    let hand = hand_minions(&g, 0);
    assert_eq!(hand.len(), 1, "the gifted pick goes to the hand");
    assert!(db().get(hand[0].0).races.intersects(Races::ELEMENTAL));
    assert!(!hand[0].1.is_empty(), "the Dark Gift stays on the picked minion");
}

// ══════════════════════════════════════════════════════════════════════
// BG37_Giant_885 Timewarped Fuel
// ══════════════════════════════════════════════════════════════════════

#[test]
fn fuel_discovers_two_tier_6_minions_with_dark_gifts() {
    let mut g = game(1831);
    g.turn = 5;
    g.universe = vec![cid("BG37_888")]; // Tier 6 Desert Duelist
    g.pool.put(cid("BG37_888"), 9);
    give(&mut g, 0, "BG37_Giant_885");
    play_last(&mut g, 0);

    for i in 0..2 {
        let Some(Pending::Discover { options, .. }) = g.players[0].pending.last().cloned() else {
            panic!("Fuel: Discover #{} expected", i + 1)
        };
        assert!(!options.is_empty());
        let m = options[0].as_minion().expect("a minion option");
        assert_eq!(db().get(m.card).tier, 6, "Tier 6 only");
        assert!(!m.attached.is_empty(), "with a Dark Gift");
        g.apply(0, Action::Choose(0)).unwrap();
    }
    let hand = hand_minions(&g, 0);
    assert_eq!(hand.len(), 2, "two Tier 6 minions");
    assert!(hand.iter().all(|(c, gifts)| {
        db().get(*c).tier == 6 && !gifts.is_empty()
    }));
}

// ══════════════════════════════════════════════════════════════════════
// BG37_Giant_886 Timewarped Rite of Atrocity
// ══════════════════════════════════════════════════════════════════════

#[test]
fn rite_of_atrocity_gives_a_gifted_plain_copy_of_the_chosen_minion() {
    let mut g = game(1841);
    g.turn = 5;
    set_board(&mut g, 0, &["BGS_126"]); // 6/3, then + buffs maybe
    // 让目标与手牌模板不同：目标带一层 buff，复制品必须是普通形态。
    let e = g.players[0].board[0].eid;
    g.with_recruit(0, |c| c.buff(e, 3, 3));

    give(&mut g, 0, "BG37_Giant_886");
    cast_on(&mut g, 0, 0);
    let Some(Pending::Discover { options, .. }) = g.players[0].pending.last().cloned() else {
        panic!("Rite of Atrocity: choose a Dark Gift expected")
    };
    assert!(!options.is_empty());
    for it in &options {
        let m = it.as_minion().expect("a minion option");
        assert_eq!(
            db().get(m.card).id,
            "BGS_126",
            "the chosen minion's plain card"
        );
        assert!(!m.attached.is_empty(), "each option is a gift variant");
    }
    g.apply(0, Action::Choose(0)).unwrap();
    let hand = hand_minions(&g, 0);
    assert_eq!(hand.len(), 1);
    assert_eq!(db().get(hand[0].0).id, "BGS_126");
    assert!(!hand[0].1.is_empty(), "the chosen Dark Gift is attached");
}

// ══════════════════════════════════════════════════════════════════════
// BG37_Giant_889 Timewarped Story
// ══════════════════════════════════════════════════════════════════════

#[test]
fn story_gives_a_minion_every_bonus_keyword() {
    let mut g = game(1851);
    set_board(&mut g, 0, &["BGS_126"]);
    give(&mut g, 0, "BG37_Giant_889");
    cast_on(&mut g, 0, 0);
    let m = &g.players[0].board[0];
    assert!(m.kw.has(Kw::TAUNT));
    assert!(m.kw.has(Kw::DIVINE_SHIELD));
    assert!(m.kw.has(Kw::WINDFURY));
    assert!(m.kw.has(Kw::REBORN));
    assert!(m.kw.has(Kw::VENOMOUS));
    assert!(m.kw.has(Kw::RESILIENT), "37.2 Bonus Keywords include Resilient");
}

// ══════════════════════════════════════════════════════════════════════
// BG37_Giant_887 Timewarped Wisdomball
// ══════════════════════════════════════════════════════════════════════

#[test]
fn wisdomball_arms_this_turns_refreshes_to_be_occasionally_helpful() {
    // 施放后，helpful 来源被标记为“本回合”。
    let mut g = game(1871);
    let turn = g.turn;
    give(&mut g, 0, "BG37_Giant_887");
    play_last(&mut g, 0);
    assert_eq!(
        g.with_recruit(0, |c| c.card_data(0, cid("BG37_Giant_887"))),
        turn as i32,
        "armed for the current turn"
    );

    // 本回合每个刷新按钮 50% 命中 helpful；跨多个固定 seed 至少命中一次。
    let mut hits = 0;
    for seed in 0..12u64 {
        let mut g = game(1871 + seed);
        g.cfg.record_log = true;
        g.players[0].gold = 50;
        give(&mut g, 0, "BG37_Giant_887");
        play_last(&mut g, 0);
        g.log.clear();
        g.apply(0, Action::Refresh).unwrap();
        if g.log.iter().any(|l| l.contains("helpful Refresh")) {
            hits += 1;
        }
    }
    assert!(
        hits > 0,
        "at least one of the 12 seeded first Refreshes should be a helpful one"
    );
}

// ══════════════════════════════════════════════════════════════════════
// 注册
// ══════════════════════════════════════════════════════════════════════

#[test]
fn tw4_registers_all_six_timewarped_spells() {
    for id in [
        "BG37_Giant_880",
        "BG37_Giant_882",
        "BG37_Giant_885",
        "BG37_Giant_886",
        "BG37_Giant_887",
        "BG37_Giant_889",
    ] {
        assert!(script(cid(id)).is_some(), "{id} should be implemented");
    }
}
