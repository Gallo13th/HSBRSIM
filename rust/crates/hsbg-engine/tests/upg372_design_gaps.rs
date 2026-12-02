//! 37.2 design-gap 卡的引擎实现测试：跨局战队快照（Thief/Master Thief）与
//! 对手隐藏战队的猜测（Holmes）。数据真值 `data/p2_372/cards_372.json`。

use hsbg_engine::actions::Action;
use hsbg_engine::cards::cid;
use hsbg_engine::state::{Item, Minion, Pending};
use hsbg_engine::types::Kw;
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
        pl.pending.clear();
        pl.hand.clear();
        pl.shop.clear();
        pl.board.clear();
        pl.last_board.clear();
        pl.gold = 99;
    }
    g
}

fn give(g: &mut Game, id: &str) {
    let card = cid(id);
    g.with_recruit(0, |c| c.give_card(0, card));
}

fn play_first(g: &mut Game, id: &str) {
    let card = cid(id);
    let hand = g.players[0]
        .hand
        .iter()
        .position(|h| h.item.card() == card)
        .expect("spell in hand");
    g.apply(0, Action::Play { hand, pos: 0 }).unwrap();
}

fn hand_items(g: &Game) -> Vec<Item> {
    g.players[0].hand.iter().map(|h| h.item.clone()).collect()
}

fn discover_options(g: &Game) -> Vec<Item> {
    match g.players[0].pending.last() {
        Some(Pending::Discover { options, .. }) => options.clone(),
        other => panic!("expected Discover, got {other:?}"),
    }
}

fn pick(g: &mut Game, idx: usize) {
    g.apply(0, Action::Choose(idx)).unwrap();
}

/// Timewarped Thief 系列：没有注入「上一局战队」时是显式 no-op（训练默认）。
#[test]
fn timewarped_thief_without_last_warband_is_a_noop() {
    let mut g = game(370201);
    give(&mut g, "BG34_Treasure_902");
    play_first(&mut g, "BG34_Treasure_902");
    assert!(g.players[0].pending.is_empty(), "no last warband -> no discover");
    assert!(hand_items(&g).iter().all(|i| i.card() != cid("BG25_001")));
}

/// BG34_Treasure_902：从注入的上一局战队 Discover，保留属性与 Bonus Keywords。
#[test]
fn master_thief_discovers_from_injected_last_warband_keeping_stats_and_keywords() {
    let mut g = game(370202);
    g.set_last_warband(0, &[
        (cid("BG25_001"), 7, 9, Kw::TAUNT.0),
        (cid("BG19_010"), 3, 2, Kw::REBORN.0),
    ]);
    give(&mut g, "BG34_Treasure_902");
    play_first(&mut g, "BG34_Treasure_902");
    let opts = discover_options(&g);
    assert_eq!(opts.len(), 2);
    let i = opts.iter().position(|o| o.card() == cid("BG25_001")).unwrap();
    pick(&mut g, i);
    let got = g.players[0]
        .hand
        .iter()
        .find(|h| h.item.card() == cid("BG25_001"))
        .expect("discovered minion in hand");
    let m = got.item.as_minion().expect("minion item");
    assert_eq!((m.atk, m.hp), (7, 9));
    assert!(m.kw.has(Kw::TAUNT));
}

/// BG34_Treasure_966：属性置为 20/20，关键词保留。
#[test]
fn thief_sets_discovered_stats_to_twenty_twenty() {
    let mut g = game(370203);
    g.set_last_warband(0, &[(cid("BG25_001"), 1, 2, Kw::DIVINE_SHIELD.0)]);
    give(&mut g, "BG34_Treasure_966");
    play_first(&mut g, "BG34_Treasure_966");
    let opts = discover_options(&g);
    assert_eq!(opts.len(), 1);
    pick(&mut g, 0);
    let got = g.players[0]
        .hand
        .iter()
        .find(|h| h.item.card() == cid("BG25_001"))
        .expect("discovered minion in hand");
    let m = got.item.as_minion().expect("minion item");
    assert_eq!((m.atk, m.hp), (20, 20));
    assert!(m.kw.has(Kw::DIVINE_SHIELD));
}

/// Holmes：选项来自下一个对手上一次可见的战队；选中且仍在其当前战队 → 获得复制。
#[test]
fn holmes_guesses_the_next_opponents_warband_and_gets_a_copy() {
    let mut g = game(370204);
    let holmes = g.with_recruit(0, |c| c.new_minion(0, cid("BG37_Giant_910")));
    g.players[0].board = vec![holmes.clone()];
    // 对手 1 上一次可见：3 张；当前战队只剩 BG25_001。
    let last: Vec<Minion> = ["BG25_001", "BG19_010", "BG22_402"]
        .iter()
        .map(|id| g.with_recruit(1, |c| c.new_minion(1, cid(id))))
        .collect();
    let current = vec![g.with_recruit(1, |c| c.new_minion(1, cid("BG25_001")))];
    g.players[1].last_board = last;
    g.players[1].board = current;
    g.players[0].next_opponent = Some(1);
    g.players[0].next_is_ghost = false;

    g.apply(0, Action::Activate(0)).unwrap();
    let opts = discover_options(&g);
    assert_eq!(opts.len(), 3);
    let correct = opts.iter().position(|o| o.card() == cid("BG25_001")).unwrap();
    pick(&mut g, correct);
    let count = g.players[0]
        .hand
        .iter()
        .filter(|h| h.item.card() == cid("BG25_001"))
        .count();
    assert_eq!(count, 1, "correct guess gives a copy");
}

/// Holmes：猜错（选中的卡不在对手当前战队）则什么都不拿。
#[test]
fn holmes_wrong_guess_gives_nothing() {
    let mut g = game(370205);
    let holmes = g.with_recruit(0, |c| c.new_minion(0, cid("BG37_Giant_910")));
    g.players[0].board = vec![holmes];
    let last: Vec<Minion> = ["BG25_001", "BG19_010"]
        .iter()
        .map(|id| g.with_recruit(1, |c| c.new_minion(1, cid(id))))
        .collect();
    g.players[1].last_board = last;
    g.players[1].board = vec![g.with_recruit(1, |c| c.new_minion(1, cid("BG25_001")))];
    g.players[0].next_opponent = Some(1);
    g.players[0].next_is_ghost = false;

    g.apply(0, Action::Activate(0)).unwrap();
    let opts = discover_options(&g);
    let wrong = opts
        .iter()
        .position(|o| o.card() != cid("BG25_001"))
        .expect("a wrong option");
    let before: usize = g.players[0].hand.len();
    pick(&mut g, wrong);
    assert_eq!(g.players[0].hand.len(), before, "wrong guess adds nothing");
}
