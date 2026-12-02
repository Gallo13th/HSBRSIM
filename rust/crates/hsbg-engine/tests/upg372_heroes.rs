//! 37.2.0 新英雄行为测试（upg372_heroes）。
//!
//! - 两个真英雄是纯数据：验证 `hero_power` 链接；
//! - BG37_HERO_300p Strategic Edge：Discover a Tier 1 minion（基础行为）；
//! - BG37_HERO_301p Dawn of the Infinite：blocked（需 flow 跳过首回合 / 购买锁），
//!   本测试锁住“尚未注册”的事实，避免误判为已实现。

use hsbg_engine::actions::Action;
use hsbg_engine::cards::{cid, db};
use hsbg_engine::script::script;
use hsbg_engine::state::{Item, Pending};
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

#[test]
fn new_heroes_link_to_their_hero_powers() {
    assert_eq!(
        db().get(cid("BG37_HERO_300")).hero_power,
        Some(cid("BG37_HERO_300p"))
    );
    assert_eq!(
        db().get(cid("BG37_HERO_301")).hero_power,
        Some(cid("BG37_HERO_301p"))
    );
    // 两个技能都在英雄池/数据表里，且都不是普通随从。
    assert_eq!(db().get(cid("BG37_HERO_300p")).kind, hsbg_engine::cards::CardKind::HeroPower);
    assert_eq!(db().get(cid("BG37_HERO_301p")).kind, hsbg_engine::cards::CardKind::HeroPower);
}

#[test]
fn strategic_edge_discovers_a_tier_1_minion() {
    let mut g = game(37301);
    g.set_hero_power(0, 0, cid("BG37_HERO_300p"));
    g.players[0].pending.clear();
    g.apply(0, Action::HeroPower(0)).unwrap();
    assert!(matches!(
        g.players[0].pending.last(),
        Some(Pending::Discover { .. })
    ));
    g.apply(0, Action::Choose(0)).unwrap();
    let minion = g.players[0]
        .hand
        .iter()
        .find_map(|h| match &h.item {
            Item::Minion(m) => Some(m),
            _ => None,
        })
        .expect("discovered minion in hand");
    assert_eq!(db().get(minion.card).tier, 1);
}

#[test]
fn dawn_of_the_infinite_is_blocked_pending_flow_support() {
    // 数据：技能存在且 45 Gold 参数在 script_data。
    let d = db().get(cid("BG37_HERO_301p"));
    assert_eq!(d.script_data, vec![45, 0, 45, 1, 0, 0]);
    // 引擎尚无“跳过首回合 / 购买锁定”钩子：不注册半成品。
    assert!(
        script(cid("BG37_HERO_301p")).is_none(),
        "BLOCKED: skip-first-turn / buy-lock flow not implemented"
    );
}
