//! 37.2 新入池随从批 B 的卡牌契约测试（MECHANICAL / MURLOC / PIRATE / QUILBOAR /
//! UNDEAD / 中立，共 32 张）。
//!
//! 每张卡至少一个真实引擎路径用例（`Action::Play` / `Action::Buy` / `Action::Activate` /
//! 直接 hook / `Ctx::emit` 事件派发），覆盖普通与金色数值差异；随机效果尽量收窄
//! `Game::spell_universe` / `Game::universe` 变成确定性断言。
//!
//! 依赖说明（见任务汇报）：BG37_238 的 bg_cost、shop 法术价覆盖、Mission 战斗进度回写、
//! SYS-EXCESS（SummonExcess）、SYS-HANDSPELL（boost_hand_spell）均已落地并有用例；
//! BG37_862 的目标筛选暂用 `TargetSpec::Hand` + 处理器校验（等引擎加手牌「给属性法术」spec）。
//!
//! 运行：cargo test --release -p hsbg-engine --test upg372_new_b

mod common;

use common::*;
use hsbg_engine::cards::CardKind;
use hsbg_engine::content::is_bounty;
use hsbg_engine::event::Event;
use hsbg_engine::script::{Me, script};
use hsbg_engine::state::ShopSlot;

// ---------------------------------------------------------------------------- 测试 helper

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

fn eid_at(g: &Game, p: PlayerId, idx: usize) -> u32 {
    g.players[p].board[idx].eid
}

/// 用指定随从填满 `p` 的酒馆（先清空）。
fn fill_shop(g: &mut Game, p: PlayerId, ids: &[&str]) {
    g.players[p].shop.clear();
    for id in ids {
        let m = minion(g, p, id);
        let sid = m.eid;
        g.players[p].shop.push(ShopSlot::new(sid, Item::Minion(m)));
    }
}

fn slot_prices(g: &Game, p: PlayerId) -> Vec<i32> {
    (0..g.players[p].shop.len())
        .map(|i| g.slot_price(p, i).unwrap().0)
        .collect()
}

fn hand_cards(g: &Game, p: PlayerId) -> Vec<CardId> {
    g.players[p].hand.iter().map(|h| h.item.card()).collect()
}

fn choose_target(g: &mut Game, p: PlayerId, eid: u32) {
    let i = match g.players[p].pending.last() {
        Some(Pending::Target { options, .. }) => options
            .iter()
            .position(|e| *e == eid)
            .unwrap_or_else(|| panic!("target {eid} not in options")),
        other => panic!("expected Target pending, got {other:?}"),
    };
    g.apply(p, Action::Choose(i)).unwrap();
}

fn emit(g: &mut Game, p: PlayerId, e: Event) {
    g.with_recruit(p, |c| c.emit(e));
}

fn bonus_kw_count(kw: Kw) -> usize {
    Kw::BONUS.iter().filter(|k| kw.has(**k)).count()
}

fn run_start_of_turn(g: &mut Game, p: PlayerId, id: &str) {
    let eid = g.players[p].board[0].eid;
    assert_eq!(db().get(cid(id)).id, db().get(g.players[p].board[0].card).id);
    let f = script(cid(id)).and_then(|s| s.start_of_turn).unwrap();
    g.with_recruit(p, |c| f(c, me_of(c, p, eid)));
}

fn run_end_of_turn(g: &mut Game, p: PlayerId, id: &str, idx: usize) {
    let eid = g.players[p].board[idx].eid;
    let f = script(cid(id)).and_then(|s| s.end_of_turn).unwrap();
    g.with_recruit(p, |c| f(c, me_of(c, p, eid)));
}

// ══════════════════════════════════════════════════════════════════════
// PIRATE
// ══════════════════════════════════════════════════════════════════════

/// BG37_238 Cut-rate Crewman：Taunt + 数据 `bg_cost=2`（SYS-COST 已读，买价 2 而非默认 3）。
#[test]
fn cut_rate_crewman_costs_two() {
    let d = db().get(cid("BG37_238"));
    assert_eq!(d.cost, 2);
    assert_eq!(d.bg_cost, Some(2), "BACON_OVERRIDE_BG_COST");
    assert!(d.kw.has(Kw::TAUNT));
    assert_eq!(d.races, Races::PIRATE);
    assert!(
        hsbg_engine::script::implemented(cid("BG37_238")),
        "E 注册满足池覆盖守卫"
    );
    let s = script(cid("BG37_238")).expect("E 注册");
    assert!(s.battlecry.is_none() && s.on_event.is_none() && s.activate.is_none());
    assert!(s.shown.is_none());

    let mut g = game(3100);
    g.players[0].gold = 10;
    let m = minion(&mut g, 0, "BG37_238");
    let (sid, eid) = (m.eid, m.eid);
    g.players[0].shop = vec![ShopSlot::new(sid, Item::Minion(m))];
    let _ = eid;
    assert_eq!(g.slot_price(0, 0).unwrap().0, 2, "bg_cost 覆盖默认买价");
    let gold = g.players[0].gold;
    g.apply(0, Action::Buy(0)).unwrap();
    assert_eq!(g.players[0].gold, gold - 2);
}

/// BG37_031 Hostile Haggler：起始回合随机 2 张酒馆卡 -1（金色 -2）。
#[test]
fn hostile_haggler_discounts_two_tavern_cards() {
    let mut g = game(3101);
    set_board(&mut g, 0, &["BG37_031"]);
    fill_shop(&mut g, 0, &["BG20_100", "BG20_100", "BG20_100"]);
    let before = slot_prices(&g, 0);
    run_start_of_turn(&mut g, 0, "BG37_031");
    let after = slot_prices(&g, 0);
    let dropped: i32 = before.iter().zip(&after).map(|(b, a)| b - a).sum();
    assert_eq!(dropped, 2, "普通：随机两张各 -1，before={before:?} after={after:?}");
    assert!(after.iter().all(|p| *p >= 0));

    // 金色：每张 -2。
    let mut g = game(3102);
    set_board(&mut g, 0, &["BG37_031_G"]);
    fill_shop(&mut g, 0, &["BG20_100", "BG20_100", "BG20_100"]);
    let before = slot_prices(&g, 0);
    run_start_of_turn(&mut g, 0, "BG37_031_G");
    let after = slot_prices(&g, 0);
    let dropped: i32 = before.iter().zip(&after).map(|(b, a)| b - a).sum();
    assert_eq!(dropped, 4, "金色：随机两张各 -2");

    // 法术槽也能被覆盖价（两张 1 费酒馆法术 → 都变 0）。
    let mut g = game(3103);
    set_board(&mut g, 0, &["BG37_031"]);
    g.players[0].shop.clear();
    for id in ["BG28_897", "BG37_900"] {
        let sid = g.alloc_eid();
        g.players[0]
            .shop
            .push(ShopSlot::new(sid, Item::spell(cid(id))));
    }
    assert_eq!(slot_prices(&g, 0), vec![1, 1]);
    run_start_of_turn(&mut g, 0, "BG37_031");
    assert_eq!(slot_prices(&g, 0), vec![0, 0], "两张法术各 -1");
}

/// BG37_232 Ruthless Pursuer：卖出时刷新酒馆并额外放 2（金色 4）张 1 费 Bounty。
#[test]
fn ruthless_pursuer_adds_bounties_on_sell() {
    let mut g = game(3201);
    set_board(&mut g, 0, &["BG37_232"]);
    g.apply(0, Action::Sell(0)).unwrap();
    let bounties: Vec<_> = g.players[0]
        .shop
        .iter()
        .filter(|s| is_bounty(s.item.card()))
        .collect();
    assert_eq!(bounties.len(), 2, "普通：2 张额外 Bounty");
    assert!(bounties.iter().all(|s| s.price == Some(1)));
    // 购买价真是 1（slot_price 读 ShopSlot::price 的法术分支）。
    for (i, slot) in g.players[0].shop.iter().enumerate() {
        if is_bounty(slot.item.card()) {
            assert_eq!(g.slot_price(0, i).unwrap().0, 1);
        }
    }

    let mut g = game(3202);
    set_board(&mut g, 0, &["BG37_232_G"]);
    g.apply(0, Action::Sell(0)).unwrap();
    let bounties: Vec<_> = g.players[0]
        .shop
        .iter()
        .filter(|s| is_bounty(s.item.card()))
        .collect();
    assert_eq!(bounties.len(), 4, "金色：4 张额外 Bounty");
}

/// BG37_231 Crooked Banker：Activate (1) 使酒馆中所有卡 -1（金色 -2）。
#[test]
fn crooked_banker_discounts_the_whole_tavern() {
    let mut g = game(3301);
    g.players[0].gold = 10;
    set_board(&mut g, 0, &["BG37_231"]);
    fill_shop(&mut g, 0, &["BG20_100", "BG20_100"]);
    let before = slot_prices(&g, 0);
    let gold = g.players[0].gold;
    g.apply(0, Action::Activate(0)).expect("activate");
    let after = slot_prices(&g, 0);
    assert_eq!(g.players[0].gold, gold - 1, "Activate (1)");
    assert_eq!(after, before.iter().map(|p| p - 1).collect::<Vec<_>>());

    let mut g = game(3302);
    g.players[0].gold = 10;
    set_board(&mut g, 0, &["BG37_231_G"]);
    fill_shop(&mut g, 0, &["BG20_100", "BG20_100"]);
    let before = slot_prices(&g, 0);
    g.apply(0, Action::Activate(0)).expect("activate");
    let after = slot_prices(&g, 0);
    assert_eq!(after, before.iter().map(|p| p - 2).collect::<Vec<_>>());

    // 法术槽同样被覆盖（下限 0）。
    let mut g = game(3303);
    g.players[0].gold = 10;
    set_board(&mut g, 0, &["BG37_231"]);
    g.players[0].shop.clear();
    let m = minion(&mut g, 0, "BG20_100");
    let sid = m.eid;
    g.players[0]
        .shop
        .push(ShopSlot::new(sid, Item::Minion(m)));
    let sid2 = g.alloc_eid();
    g.players[0]
        .shop
        .push(ShopSlot::new(sid2, Item::spell(cid("BG28_897"))));
    assert_eq!(slot_prices(&g, 0), vec![3, 1]);
    g.apply(0, Action::Activate(0)).expect("activate");
    assert_eq!(slot_prices(&g, 0), vec![2, 0]);
}

/// BG37_033 Freedom Fighter：买到 ≤2 费卡时给海盗 +4/+4（金色两次）。
#[test]
fn freedom_fighter_buffs_pirates_on_cheap_buys() {
    let mut g = game(3401);
    set_board(&mut g, 0, &["BG37_033", "BG20_100"]);
    let before = stats(&g, 0);
    let cheap = Event::Bought {
        side: 0,
        card: cid("BG20_100"),
        eid: 0,
        sid: 0,
        price: 2,
    };
    emit(&mut g, 0, cheap.clone());
    let after = stats(&g, 0);
    assert_eq!((after[0].0 - before[0].0, after[0].1 - before[0].1), (4, 4));
    assert_eq!(after[1], before[1], "非海盗不受影响");
    // 3 费不触发。
    emit(
        &mut g,
        0,
        Event::Bought {
            side: 0,
            card: cid("BG20_100"),
            eid: 0,
            sid: 0,
            price: 3,
        },
    );
    assert_eq!(stats(&g, 0)[0], after[0]);

    // 金色：一次触发两次。
    let mut g = game(3402);
    set_board(&mut g, 0, &["BG37_033_G", "BG20_100"]);
    let before = stats(&g, 0);
    emit(&mut g, 0, cheap);
    let after = stats(&g, 0);
    assert_eq!((after[0].0 - before[0].0, after[0].1 - before[0].1), (8, 8));
}

/// BG37_314 Ambitious Cannoneer：Mission 在回合结束时攻击 ≥7 → 铸币上限 +1（金色 +2）。
#[test]
fn ambitious_cannoneer_mission_raises_max_gold() {
    let mut g = game(3501);
    set_board(&mut g, 0, &["BG37_314"]);
    let eid = eid_at(&g, 0, 0);
    run_end_of_turn(&mut g, 0, "BG37_314", 0);
    assert_eq!(g.players[0].max_gold_bonus, 0, "1 攻击未达 7");
    // 拉到 7 攻击后完成。
    g.with_recruit(0, |c| c.buff(eid, 6, 0));
    run_end_of_turn(&mut g, 0, "BG37_314", 0);
    assert_eq!(g.players[0].max_gold_bonus, 1);
    assert!(g.players[0].board[0].mission_done);

    // 金色：+2。
    let mut g = game(3502);
    set_board(&mut g, 0, &["BG37_314_G"]);
    let eid = eid_at(&g, 0, 0);
    g.with_recruit(0, |c| c.buff(eid, 6, 0));
    run_end_of_turn(&mut g, 0, "BG37_314_G", 0);
    assert_eq!(g.players[0].max_gold_bonus, 2);
}

// ══════════════════════════════════════════════════════════════════════
// MECHANICAL
// ══════════════════════════════════════════════════════════════════════

/// BG37_180 Bot Launcher：Mission 5 次友方圣盾丢失 → 2（金色 4）张随机磁力机械。
#[test]
fn bot_launcher_mission_gives_magnetic_mechs() {
    let mut g = game(3601);
    set_board(&mut g, 0, &["BG37_180", "BG20_100"]);
    g.universe = vec![cid("BG26_146")]; // Lullabot：1 星磁力机械
    let dummy = eid_at(&g, 0, 1);
    for _ in 0..5 {
        g.with_recruit(0, |c| {
            c.give_kw(dummy, Kw::DIVINE_SHIELD);
            c.damage(0, dummy, 1);
        });
    }
    let hand = hand_cards(&g, 0);
    assert_eq!(hand.len(), 2, "普通：两张磁力机械，hand={hand:?}");
    for card in hand {
        let d = db().get(card);
        assert_eq!(d.kind, CardKind::Minion);
        assert!(d.races.intersects(Races::MECH));
        assert!(d.kw.has(Kw::MAGNETIC));
    }
    assert!(g.players[0].board[0].mission_done);

    // 金色：4 张。
    let mut g = game(3602);
    set_board(&mut g, 0, &["BG37_180_G", "BG20_100"]);
    g.universe = vec![cid("BG26_146")];
    let dummy = eid_at(&g, 0, 1);
    for _ in 0..5 {
        g.with_recruit(0, |c| {
            c.give_kw(dummy, Kw::DIVINE_SHIELD);
            c.damage(0, dummy, 1);
        });
    }
    assert_eq!(hand_cards(&g, 0).len(), 4);
}

/// BG37_018 Prototype Builder：每场战斗一旦有空位召唤星元自动机，并复制本随从的
/// 额外关键词（非额外关键词不复制）。
#[test]
fn prototype_builder_summons_automaton_with_bonus_keywords() {
    let mut g = game(3701);
    set_board(&mut g, 0, &["BG37_018"]);
    let eid = eid_at(&g, 0, 0);
    let f = script(cid("BG37_018")).and_then(|s| s.start_of_combat).unwrap();
    {
        let mut c = combat_ctx(&mut g);
        c.give_kw(eid, Kw::TAUNT);
        c.give_kw(eid, Kw::RESILIENT);
        c.give_kw(eid, Kw::MAGNETIC); // 非 Bonus Keyword：不复制
        let me = me_of(&c, 0, eid);
        f(&mut c, me);
        assert_eq!(c.boards[0].len(), 2, "空位时立刻召唤");
        let auto = c.boards[0][1].clone();
        assert_eq!(db().get(auto.card).id, "BG_TTN_401");
        assert!(auto.kw.has(Kw::TAUNT));
        assert!(auto.kw.has(Kw::RESILIENT));
        assert!(!auto.kw.has(Kw::MAGNETIC));
    }
}

/// BG37_019 Hammer Hero：友方圣盾丢失 → 全体 +1/+1；磁力后 improve（金色 +2/+2 起）。
#[test]
fn hammer_hero_buffs_and_improves() {
    let mut g = game(3801);
    set_board(&mut g, 0, &["BG37_019", "BG20_100"]);
    let dummy = eid_at(&g, 0, 1);
    let before = stats(&g, 0);
    g.with_recruit(0, |c| {
        c.give_kw(dummy, Kw::DIVINE_SHIELD);
        c.damage(0, dummy, 1);
    });
    let after = stats(&g, 0);
    for i in 0..2 {
        assert_eq!(
            (after[i].0 - before[i].0, after[i].1 - before[i].1),
            (1, 1)
        );
    }
    // 磁力一次：counter +1，下一次圣盾丢失改为 +2/+2。
    let host = eid_at(&g, 0, 0);
    emit(
        &mut g,
        0,
        Event::Magnetized {
            side: 0,
            host,
            card: cid("BG26_146"),
        },
    );
    assert_eq!(g.players[0].board[0].counter, 1);
    let before = stats(&g, 0);
    g.with_recruit(0, |c| {
        c.give_kw(dummy, Kw::DIVINE_SHIELD);
        c.damage(0, dummy, 1);
    });
    let after = stats(&g, 0);
    assert_eq!((after[0].0 - before[0].0, after[0].1 - before[0].1), (2, 2));

    // 金色：+2/+2 起。
    let mut g = game(3802);
    set_board(&mut g, 0, &["BG37_019_G", "BG20_100"]);
    let dummy = eid_at(&g, 0, 1);
    let before = stats(&g, 0);
    g.with_recruit(0, |c| {
        c.give_kw(dummy, Kw::DIVINE_SHIELD);
        c.damage(0, dummy, 1);
    });
    let after = stats(&g, 0);
    assert_eq!((after[0].0 - before[0].0, after[0].1 - before[0].1), (2, 2));
}

/// BG37_182 Defense Mechanism：被攻击时给一个不同的友方随从圣盾（金色两个）。
#[test]
fn defense_mechanism_shields_another_minion_when_attacked() {
    let mut g = game(3901);
    set_board(&mut g, 0, &["BG37_182", "BG20_100"]);
    let me = eid_at(&g, 0, 0);
    let dummy = eid_at(&g, 0, 1);
    emit(
        &mut g,
        0,
        Event::Attacks {
            side: 1,
            attacker: 0,
            defender: me,
        },
    );
    assert!(g.players[0].board[1].has(Kw::DIVINE_SHIELD));
    let _ = dummy;

    // 金色：两个不同的友方随从。
    let mut g = game(3902);
    set_board(&mut g, 0, &["BG37_182_G", "BG20_100", "BG20_100"]);
    let me = eid_at(&g, 0, 0);
    emit(
        &mut g,
        0,
        Event::Attacks {
            side: 1,
            attacker: 0,
            defender: me,
        },
    );
    assert!(g.players[0].board[1].has(Kw::DIVINE_SHIELD));
    assert!(g.players[0].board[2].has(Kw::DIVINE_SHIELD));
}

/// BG37_178 Light Generator：友方圣盾丢失 → 酒馆法术 +1 攻 this game（金色 +2）。
#[test]
fn light_generator_improves_tavern_spells() {
    let mut g = game(4001);
    set_board(&mut g, 0, &["BG37_178", "BG20_100"]);
    let dummy = eid_at(&g, 0, 1);
    g.with_recruit(0, |c| {
        c.give_kw(dummy, Kw::DIVINE_SHIELD);
        c.damage(0, dummy, 1);
    });
    assert_eq!(g.players[0].stats.spell_atk, 1);

    let mut g = game(4002);
    set_board(&mut g, 0, &["BG37_178_G", "BG20_100"]);
    let dummy = eid_at(&g, 0, 1);
    g.with_recruit(0, |c| {
        c.give_kw(dummy, Kw::DIVINE_SHIELD);
        c.damage(0, dummy, 1);
    });
    assert_eq!(g.players[0].stats.spell_atk, 2);
}

/// BG37_173 Surging Sanctifier：对本随从施法后 cast Sanctify（金色两次）。
#[test]
fn surging_sanctifier_casts_sanctify() {
    let mut g = game(4101);
    g.cfg.record_log = true;
    set_board(&mut g, 0, &["BG37_173"]);
    give(&mut g, 0, "BG28_897");
    cast_on(&mut g, 0, 0);
    let casts = g.log.iter().filter(|l| l.contains("Sanctify")).count();
    assert_eq!(casts, 1, "普通：一次，log={:?}", g.log);

    let mut g = game(4102);
    g.cfg.record_log = true;
    set_board(&mut g, 0, &["BG37_173_G"]);
    give(&mut g, 0, "BG28_897");
    cast_on(&mut g, 0, 0);
    let casts = g.log.iter().filter(|l| l.contains("Sanctify")).count();
    assert_eq!(casts, 2, "金色：两次");
}

// ══════════════════════════════════════════════════════════════════════
// MURLOC
// ══════════════════════════════════════════════════════════════════════

/// BG37_863 Greymist Infiltrator：Mission 累计受到 20 伤害 → 得 Big Brann Play
/// （金色两张）。
#[test]
fn greymist_infiltrator_mission_takes_20_damage() {
    let mut g = game(4201);
    set_board(&mut g, 0, &["BG37_863"]);
    let eid = eid_at(&g, 0, 0);
    g.with_recruit(0, |c| {
        c.buff(eid, 0, 100); // 撑过累计伤害
        c.damage(0, eid, 10);
    });
    assert!(!g.players[0].board[0].mission_done, "10/20 未完成");
    assert_eq!(hand_cards(&g, 0).len(), 0);
    g.with_recruit(0, |c| c.damage(0, eid, 10));
    assert!(g.players[0].board[0].mission_done);
    assert_eq!(hand_cards(&g, 0), vec![cid("BGS_Treasures_030")]);

    // 金色：两张。
    let mut g = game(4202);
    set_board(&mut g, 0, &["BG37_863_G"]);
    let eid = eid_at(&g, 0, 0);
    g.with_recruit(0, |c| {
        c.buff(eid, 0, 100);
        c.damage(0, eid, 20);
    });
    assert_eq!(
        hand_cards(&g, 0),
        vec![cid("BGS_Treasures_030"), cid("BGS_Treasures_030")]
    );
}

/// BG37_862 Squirky：Activate (0) 选一张手牌「给属性」酒馆法术，使其本次施放额外
/// +3/+3（金色 +6/+6）。
#[test]
fn squirky_boosts_a_hand_tavern_spell() {
    let mut g = game(4251);
    g.players[0].gold = 20;
    set_board(&mut g, 0, &["BG37_862", "BG20_100"]);
    give(&mut g, 0, "BG28_897"); // 给一个随从 +2/+2 的酒馆法术
    let hid = g.players[0].hand[0].hid;
    g.apply(0, Action::Activate(0)).expect("activate");
    choose_target(&mut g, 0, hid);
    let before = stats(&g, 0)[1];
    // 以真实路径施放被标记的那张手牌。
    let idx = g
        .players[0]
        .hand
        .iter()
        .position(|h| h.hid == hid)
        .unwrap();
    let pos = g.players[0].board.len();
    g.apply(0, Action::Play { hand: idx, pos }).unwrap();
    let target = eid_at(&g, 0, 1);
    if let Some(Pending::Target { options, .. }) = g.players[0].pending.last() {
        let i = options.iter().position(|e| *e == target).unwrap();
        g.apply(0, Action::Choose(i)).unwrap();
    }
    let after = stats(&g, 0)[1];
    assert_eq!(
        (after.0 - before.0, after.1 - before.1),
        (2 + 3, 2 + 3),
        "牌面 +2/+2 加上 Squirky 的 +3/+3"
    );
}

/// BG37_862 金色：额外 +6/+6。
#[test]
fn golden_squirky_boosts_six_stats() {
    let mut g = game(4252);
    g.players[0].gold = 20;
    set_board(&mut g, 0, &["BG37_862_G", "BG20_100"]);
    give(&mut g, 0, "BG28_897");
    let hid = g.players[0].hand[0].hid;
    g.apply(0, Action::Activate(0)).expect("activate");
    choose_target(&mut g, 0, hid);
    let before = stats(&g, 0)[1];
    g.apply(0, Action::Play { hand: 0, pos: 2 }).unwrap();
    let target = eid_at(&g, 0, 1);
    if let Some(Pending::Target { options, .. }) = g.players[0].pending.last() {
        let i = options.iter().position(|e| *e == target).unwrap();
        g.apply(0, Action::Choose(i)).unwrap();
    }
    let after = stats(&g, 0)[1];
    assert_eq!((after.0 - before.0, after.1 - before.1), (2 + 6, 2 + 6));
}

/// BG37_864 Ambitious Recruit：战吼给手牌中的一个随从 +6/+6，每张本回合酒馆法术提升
/// 一次（金色 +12/+12）。
#[test]
fn ambitious_recruit_buffs_a_hand_minion() {
    let mut g = game(4301);
    g.players[0].gold = 30;
    give(&mut g, 0, "BG20_100");
    let hid = g.players[0].hand[0].hid;
    give(&mut g, 0, "BG37_864");
    play_last(&mut g, 0);
    choose_target(&mut g, 0, hid);
    let m = g.players[0].hand[0].item.as_minion().unwrap();
    assert_eq!((m.atk, m.hp), (2 + 6, 1 + 6));

    // 本回合已施放 2 张酒馆法术：+18/+18。
    let mut g = game(4302);
    g.players[0].gold = 30;
    set_board(&mut g, 0, &["BG20_100"]);
    for _ in 0..2 {
        give(&mut g, 0, "BG28_897");
        cast_on(&mut g, 0, 0);
    }
    give(&mut g, 0, "BG20_100");
    let hid = g.players[0].hand.iter().find(|h| h.item.as_minion().is_some()).unwrap().hid;
    give(&mut g, 0, "BG37_864");
    play_last(&mut g, 0);
    choose_target(&mut g, 0, hid);
    let m = g
        .players[0]
        .hand
        .iter()
        .find(|h| h.hid == hid)
        .unwrap()
        .item
        .as_minion()
        .unwrap();
    assert_eq!((m.atk, m.hp), (2 + 18, 1 + 18));

    // 金色：+12/+12 起。
    let mut g = game(4303);
    g.players[0].gold = 30;
    give(&mut g, 0, "BG20_100");
    let hid = g.players[0].hand[0].hid;
    give(&mut g, 0, "BG37_864_G");
    play_last(&mut g, 0);
    choose_target(&mut g, 0, hid);
    let m = g.players[0].hand[0].item.as_minion().unwrap();
    assert_eq!((m.atk, m.hp), (2 + 12, 1 + 12));
}

/// BG37_023 Bloodfin Scholar：回合结束施放手牌最左边酒馆法术的复制（不消耗原牌），
/// 金色两次；尽可能以自身为目标。
#[test]
fn bloodfin_scholar_casts_leftmost_hand_spell_copy() {
    let mut g = game(4401);
    set_board(&mut g, 0, &["BG37_023"]);
    give(&mut g, 0, "BG28_897");
    let before = stats(&g, 0)[0];
    run_end_of_turn(&mut g, 0, "BG37_023", 0);
    let after = stats(&g, 0)[0];
    assert_eq!(
        (after.0 - before.0, after.1 - before.1),
        (2, 2),
        "复制以自身为目标施放"
    );
    assert_eq!(hand_cards(&g, 0), vec![cid("BG28_897")], "复制不消耗原牌");

    // 金色：两次 = +4/+4。
    let mut g = game(4402);
    set_board(&mut g, 0, &["BG37_023_G"]);
    give(&mut g, 0, "BG28_897");
    let before = stats(&g, 0)[0];
    run_end_of_turn(&mut g, 0, "BG37_023_G", 0);
    let after = stats(&g, 0)[0];
    assert_eq!((after.0 - before.0, after.1 - before.1), (4, 4));
}

/// BG37_022 Gorloc Gardener：使用 3 个随从后随机得一张 Tier 3 酒馆法术
/// （金色两张），可重复。
#[test]
fn gorloc_gardener_gives_tier3_spell_after_three_minions() {
    let mut g = game(4501);
    set_board(&mut g, 0, &["BG37_022"]);
    g.spell_universe = vec![cid("BG37_900")]; // Unholy Ritual：Tier 3 酒馆法术
    for _ in 0..2 {
        give(&mut g, 0, "BG20_100");
        play_last(&mut g, 0);
    }
    assert!(!hand_cards(&g, 0).contains(&cid("BG37_900")), "2 个随从还没触发");
    give(&mut g, 0, "BG20_100");
    play_last(&mut g, 0);
    assert!(hand_cards(&g, 0).contains(&cid("BG37_900")));

    // 金色：两张。
    let mut g = game(4502);
    set_board(&mut g, 0, &["BG37_022_G"]);
    g.spell_universe = vec![cid("BG37_900")];
    for _ in 0..3 {
        give(&mut g, 0, "BG20_100");
        play_last(&mut g, 0);
    }
    assert_eq!(
        hand_cards(&g, 0)
            .iter()
            .filter(|c| **c == cid("BG37_900"))
            .count(),
        2
    );
}

// ══════════════════════════════════════════════════════════════════════
// QUILBOAR
// ══════════════════════════════════════════════════════════════════════

/// BG37_037 Tenacious Thorn-witch：Mission 8 次法术指向本随从 → 血宝石 +2/+3
/// this game（金色 +4/+6）。
#[test]
fn tenacious_thorn_witch_mission_improves_blood_gems() {
    let mut g = game(4601);
    g.players[0].gold = 40;
    set_board(&mut g, 0, &["BG37_037"]);
    for _ in 0..8 {
        give(&mut g, 0, "BG28_897");
        cast_on(&mut g, 0, 0);
    }
    assert!(g.players[0].board[0].mission_done);
    assert_eq!(
        (g.players[0].stats.gem_atk, g.players[0].stats.gem_hp),
        (2, 3)
    );

    let mut g = game(4602);
    g.players[0].gold = 40;
    set_board(&mut g, 0, &["BG37_037_G"]);
    for _ in 0..8 {
        give(&mut g, 0, "BG28_897");
        cast_on(&mut g, 0, 0);
    }
    assert_eq!(
        (g.players[0].stats.gem_atk, g.players[0].stats.gem_hp),
        (4, 6)
    );
}

/// BG37_038 Brutal Bristlethorn：每花 5 铸币随机获得一个临时额外关键词（金色两个）。
#[test]
fn brutal_bristlethorn_gains_temp_keyword_after_5_gold() {
    let mut g = game(4701);
    set_board(&mut g, 0, &["BG37_038"]);
    emit(&mut g, 0, Event::GoldSpent { side: 0, amount: 4 });
    assert_eq!(bonus_kw_count(g.players[0].board[0].kw), 0, "4/5 未触发");
    emit(&mut g, 0, Event::GoldSpent { side: 0, amount: 1 });
    assert_eq!(bonus_kw_count(g.players[0].board[0].kw), 1);
    assert_ne!(g.players[0].board[0].temp_kw, Kw::NONE);

    let mut g = game(4702);
    set_board(&mut g, 0, &["BG37_038_G"]);
    emit(&mut g, 0, Event::GoldSpent { side: 0, amount: 5 });
    assert_eq!(bonus_kw_count(g.players[0].board[0].kw), 2, "金色两个");
}

/// BG37_035 Dauntless Adventurer：战吼在友方野猪人上打 2 张血宝石（金色 4），
/// 战队中每个不同额外关键词再提升一次。
#[test]
fn dauntless_adventurer_plays_gems_scaled_by_keywords() {
    let mut g = game(4801);
    set_board(&mut g, 0, &["BG20_100"]);
    let before = stats(&g, 0)[0];
    give(&mut g, 0, "BG37_035");
    play_last(&mut g, 0);
    let target = eid_at(&g, 0, 0);
    choose_target(&mut g, 0, target);
    let after = stats(&g, 0)[0];
    assert_eq!((after.0 - before.0, after.1 - before.1), (2, 2));

    // 战队里有一个不同额外关键词：4 张血宝石。
    let mut g = game(4802);
    set_board(&mut g, 0, &["BG20_100"]);
    let target = eid_at(&g, 0, 0);
    g.with_recruit(0, |c| c.give_kw(target, Kw::TAUNT));
    let before = stats(&g, 0)[0];
    give(&mut g, 0, "BG37_035");
    play_last(&mut g, 0);
    choose_target(&mut g, 0, target);
    let after = stats(&g, 0)[0];
    assert_eq!((after.0 - before.0, after.1 - before.1), (4, 4));

    // 金色：4 张起。
    let mut g = game(4803);
    set_board(&mut g, 0, &["BG20_100"]);
    let before = stats(&g, 0)[0];
    give(&mut g, 0, "BG37_035_G");
    play_last(&mut g, 0);
    let target = eid_at(&g, 0, 0);
    choose_target(&mut g, 0, target);
    let after = stats(&g, 0)[0];
    assert_eq!((after.0 - before.0, after.1 - before.1), (4, 4));
}

/// BG37_034 Voidtouched Geopriestess：友方随从获得额外关键词 → 对所有友方各打
/// 2 张血宝石（金色 4 张）。
#[test]
fn voidtouched_geopriestess_plays_gems_on_keyword_gain() {
    let mut g = game(4901);
    set_board(&mut g, 0, &["BG37_034", "BG20_100"]);
    let dummy = eid_at(&g, 0, 1);
    let before = stats(&g, 0);
    emit(
        &mut g,
        0,
        Event::KwGained {
            side: 0,
            eid: dummy,
            kw: Kw::TAUNT,
            temp: false,
        },
    );
    let after = stats(&g, 0);
    for i in 0..2 {
        assert_eq!(
            (after[i].0 - before[i].0, after[i].1 - before[i].1),
            (2, 2),
            "minion {i}"
        );
    }

    let mut g = game(4902);
    set_board(&mut g, 0, &["BG37_034_G", "BG20_100"]);
    let dummy = eid_at(&g, 0, 1);
    let before = stats(&g, 0);
    emit(
        &mut g,
        0,
        Event::KwGained {
            side: 0,
            eid: dummy,
            kw: Kw::TAUNT,
            temp: true,
        },
    );
    let after = stats(&g, 0);
    assert_eq!((after[0].0 - before[0].0, after[0].1 - before[0].1), (4, 4));
}

// ══════════════════════════════════════════════════════════════════════
// UNDEAD
// ══════════════════════════════════════════════════════════════════════

/// BG37_041 Patrolling Gargoyle：战吼获得 Unholy Ritual（金色两张）。
#[test]
fn patrolling_gargoyle_gets_unholy_ritual() {
    let mut g = game(5001);
    give(&mut g, 0, "BG37_041");
    play_last(&mut g, 0);
    assert_eq!(hand_cards(&g, 0), vec![cid("BG37_900")]);

    let mut g = game(5002);
    give(&mut g, 0, "BG37_041_G");
    play_last(&mut g, 0);
    let count = hand_cards(&g, 0)
        .iter()
        .filter(|c| **c == cid("BG37_900"))
        .count();
    assert_eq!(count, 2, "金色两张 Unholy Ritual");
}

/// BG37_042 Crypt Crawler：Mission 18 个友方随从死亡 → 亡灵 +10 攻 this game（金色 +20）。
#[test]
fn crypt_crawler_mission_counts_friendly_deaths() {
    let mut g = game(5101);
    set_board(&mut g, 0, &["BG37_042"]);
    for _ in 0..17 {
        emit(
            &mut g,
            0,
            Event::Died {
                side: 0,
                eid: 999_999,
                card: cid("BG20_100"),
                races: Races::BEAST,
            },
        );
    }
    assert_eq!(g.players[0].stats.undead_atk, 0, "17/18 未完成");
    emit(
        &mut g,
        0,
        Event::Died {
            side: 0,
            eid: 999_999,
            card: cid("BG20_100"),
            races: Races::BEAST,
        },
    );
    assert_eq!(g.players[0].stats.undead_atk, 10);

    let mut g = game(5102);
    set_board(&mut g, 0, &["BG37_042_G"]);
    for _ in 0..18 {
        emit(
            &mut g,
            0,
            Event::Died {
                side: 0,
                eid: 999_999,
                card: cid("BG20_100"),
                races: Races::BEAST,
            },
        );
    }
    assert_eq!(g.players[0].stats.undead_atk, 20);
}

/// BG37_870 Graveyard Skulker：Activate (0) 摧毁另一个友方亡灵得 2 铸币（金色 4）。
#[test]
fn graveyard_skulker_destroys_undead_for_gold() {
    let mut g = game(5201);
    g.players[0].gold = 10;
    set_board(&mut g, 0, &["BG37_870", "BG37_041"]);
    let target = eid_at(&g, 0, 1);
    let gold = g.players[0].gold;
    g.apply(0, Action::Activate(0)).expect("activate");
    choose_target(&mut g, 0, target);
    assert_eq!(g.players[0].board.len(), 1);
    assert_eq!(g.players[0].gold, gold + 2);

    let mut g = game(5202);
    g.players[0].gold = 10;
    set_board(&mut g, 0, &["BG37_870_G", "BG37_041"]);
    let target = eid_at(&g, 0, 1);
    let gold = g.players[0].gold;
    g.apply(0, Action::Activate(0)).expect("activate");
    choose_target(&mut g, 0, target);
    assert_eq!(g.players[0].gold, gold + 4);
}

/// BG37_110 Ossifier：对本随从施法召唤 1/1 骷髅，每回合 3 次（金色两个骷髅）。
#[test]
fn ossifier_summons_skeletons_three_times_per_turn() {
    let mut g = game(5301);
    g.players[0].gold = 40;
    set_board(&mut g, 0, &["BG37_110"]);
    for _ in 0..4 {
        give(&mut g, 0, "BG28_897");
        cast_on(&mut g, 0, 0);
    }
    assert_eq!(g.players[0].board.len(), 4, "3 次上限，第 4 次不再召唤");
    assert_eq!(g.players[0].board[0].counter, 3);
    // 新回合重置。
    run_start_of_turn(&mut g, 0, "BG37_110");
    assert_eq!(g.players[0].board[0].counter, 0);
    give(&mut g, 0, "BG28_897");
    cast_on(&mut g, 0, 0);
    assert_eq!(g.players[0].board.len(), 5);

    // 金色：每次两个。
    let mut g = game(5302);
    g.players[0].gold = 40;
    set_board(&mut g, 0, &["BG37_110_G"]);
    for _ in 0..2 {
        give(&mut g, 0, "BG28_897");
        cast_on(&mut g, 0, 0);
    }
    assert_eq!(g.players[0].board.len(), 5, "两个法术各两个骷髅");
}

/// BG37_039 Saronite Colossus：过量召唤时给生命值最高的友方随从 +10/+10（金色 +20/+20）。
#[test]
fn saronite_colossus_buffs_highest_health_on_excess_summon() {
    let mut g = game(5351);
    set_board(
        &mut g,
        0,
        &[
            "BG37_039",
            "BG20_100",
            "BG20_100",
            "BG20_100",
            "BG20_100",
            "BG20_100",
            "BG20_100",
        ],
    );
    let before = stats(&g, 0);
    let excess = g.with_recruit(0, |c| {
        let pos = c.boards[0].len();
        c.summon_card(0, pos, cid("BG20_100"), 1);
        c.excess_summon_events
    });
    assert!(excess >= 1, "满场召唤应发 SummonExcess");
    let after = stats(&g, 0);
    // 最高生命是 Saronite 自己（4/6 vs 2/1）。
    assert_eq!((after[0].0 - before[0].0, after[0].1 - before[0].1), (10, 10));

    // 金色：+20/+20。
    let mut g = game(5352);
    set_board(
        &mut g,
        0,
        &[
            "BG37_039_G",
            "BG20_100",
            "BG20_100",
            "BG20_100",
            "BG20_100",
            "BG20_100",
            "BG20_100",
        ],
    );
    let before = stats(&g, 0);
    g.with_recruit(0, |c| {
        let pos = c.boards[0].len();
        c.summon_card(0, pos, cid("BG20_100"), 1);
    });
    let after = stats(&g, 0);
    assert_eq!((after[0].0 - before[0].0, after[0].1 - before[0].1), (20, 20));
}

/// BG37_871 Scaretaker：Activate (1) 对另一个亡灵 cast Unholy Ritual（金色两次）。
#[test]
fn scaretaker_casts_unholy_ritual() {
    let mut g = game(5401);
    g.players[0].gold = 10;
    g.cfg.record_log = true;
    set_board(&mut g, 0, &["BG37_871", "BG37_041"]);
    let target = eid_at(&g, 0, 1);
    let gold = g.players[0].gold;
    g.apply(0, Action::Activate(0)).expect("activate");
    choose_target(&mut g, 0, target);
    assert_eq!(g.players[0].gold, gold - 1, "Activate (1)");
    assert_eq!(
        g.log.iter().filter(|l| l.contains("Unholy Ritual")).count(),
        1
    );

    let mut g = game(5402);
    g.players[0].gold = 10;
    g.cfg.record_log = true;
    set_board(&mut g, 0, &["BG37_871_G", "BG37_041"]);
    let target = eid_at(&g, 0, 1);
    g.apply(0, Action::Activate(0)).expect("activate");
    choose_target(&mut g, 0, target);
    assert_eq!(
        g.log.iter().filter(|l| l.contains("Unholy Ritual")).count(),
        2,
        "金色：两次"
    );
}

/// BG37_876 Shackled Shade：友方亡语随从死亡 → 亡灵 +2 攻 this game（金色 +4）。
#[test]
fn shackled_shade_buffs_undead_on_deathrattle_deaths() {
    let mut g = game(5501);
    set_board(&mut g, 0, &["BG37_876", "BG19_010"]); // Sewer Rat：亡语
    g.with_recruit(0, |c| {
        let t = c.boards[0][1].eid;
        c.destroy(t);
        c.resolve_deaths();
    });
    assert_eq!(g.players[0].stats.undead_atk, 2);

    // 非亡语随从死亡不触发。
    let mut g = game(5502);
    set_board(&mut g, 0, &["BG37_876", "BG37_041"]);
    g.with_recruit(0, |c| {
        let t = c.boards[0][1].eid;
        c.destroy(t);
        c.resolve_deaths();
    });
    assert_eq!(g.players[0].stats.undead_atk, 0);

    // 金色：+4。
    let mut g = game(5503);
    set_board(&mut g, 0, &["BG37_876_G", "BG19_010"]);
    g.with_recruit(0, |c| {
        let t = c.boards[0][1].eid;
        c.destroy(t);
        c.resolve_deaths();
    });
    assert_eq!(g.players[0].stats.undead_atk, 4);
}

// ══════════════════════════════════════════════════════════════════════
// 中立
// ══════════════════════════════════════════════════════════════════════

/// BG37_400 Patron Gatherer：Mission 填满战队 → 全体随从永久 +2/+1（金色 +4/+2）。
#[test]
fn patron_gatherer_mission_buffs_a_full_warband() {
    let mut g = game(5601);
    set_board(&mut g, 0, &["BG20_100", "BG20_100", "BG20_100", "BG20_100", "BG20_100", "BG20_100"]);
    let before = stats(&g, 0);
    give(&mut g, 0, "BG37_400");
    play_last(&mut g, 0);
    assert_eq!(g.players[0].board.len(), 7);
    let after = stats(&g, 0);
    for i in 0..6 {
        assert_eq!(
            (after[i].0 - before[i].0, after[i].1 - before[i].1),
            (2, 1),
            "minion {i}"
        );
    }
    assert_eq!(after[6], (2 + 2, 3 + 1), "本随从也吃到");
    assert!(g.players[0].board[6].mission_done);

    // 金色：+4/+2。
    let mut g = game(5602);
    set_board(&mut g, 0, &["BG20_100", "BG20_100", "BG20_100", "BG20_100", "BG20_100", "BG20_100"]);
    give(&mut g, 0, "BG37_400_G");
    play_last(&mut g, 0);
    assert_eq!(stats(&g, 0)[0], (2 + 4, 1 + 2));
}

/// BG37_001 Obsessive Artisan：Mission 买 5 张牌 → Discover 一个 Tier 4 随从（金色两次）。
#[test]
fn obsessive_artisan_mission_discovers_tier4() {
    let mut g = game(5701);
    set_board(&mut g, 0, &["BG37_001"]);
    for _ in 0..5 {
        emit(
            &mut g,
            0,
            Event::Bought {
                side: 0,
                card: cid("BG20_100"),
                eid: 0,
                sid: 0,
                price: 3,
            },
        );
    }
    let options = match g.players[0].pending.last() {
        Some(Pending::Discover { options, .. }) => options.clone(),
        other => panic!("expected Discover, got {other:?}"),
    };
    assert!(!options.is_empty());
    for it in &options {
        let d = db().get(it.card());
        assert_eq!(d.kind, CardKind::Minion);
        assert_eq!(d.tier, 4, "{} 不是 Tier 4", d.id);
    }

    // 金色：两次 Discover（两个 pending）。
    let mut g = game(5702);
    set_board(&mut g, 0, &["BG37_001_G"]);
    for _ in 0..5 {
        emit(
            &mut g,
            0,
            Event::Bought {
                side: 0,
                card: cid("BG20_100"),
                eid: 0,
                sid: 0,
                price: 3,
            },
        );
    }
    let discovers = g.players[0]
        .pending
        .iter()
        .filter(|p| matches!(p, Pending::Discover { .. }))
        .count();
    assert_eq!(discovers, 2);
}

/// BG37_312 Temple Keeper：Activate (0) 使另一个随从获得 2 个随机临时额外关键词
/// （金色 4 个）。
#[test]
fn temple_keeper_grants_temp_bonus_keywords() {
    let mut g = game(5801);
    set_board(&mut g, 0, &["BG37_312", "BG20_100"]);
    let target = eid_at(&g, 0, 1);
    g.apply(0, Action::Activate(0)).expect("activate");
    choose_target(&mut g, 0, target);
    let m = &g.players[0].board[1];
    assert_eq!(bonus_kw_count(m.temp_kw), 2);

    let mut g = game(5802);
    set_board(&mut g, 0, &["BG37_312_G", "BG20_100"]);
    let target = eid_at(&g, 0, 1);
    g.apply(0, Action::Activate(0)).expect("activate");
    choose_target(&mut g, 0, target);
    let m = &g.players[0].board[1];
    assert_eq!(bonus_kw_count(m.temp_kw), 4);
}

/// BG37_318 Eclectic Musician：回合结束给每个类型的一个友方随从 +3/+3 并 improve
/// （金色 +6/+6）。
#[test]
fn eclectic_musician_buffs_one_per_type_and_improves() {
    // 三种类型各一个：BEAST / MECH / UNDEAD。
    let ids = ["BG37_318", "BG19_010", "BG_BOT_911", "BG37_041"];
    let mut g = game(5901);
    set_board(&mut g, 0, &ids);
    let before = stats(&g, 0);
    run_end_of_turn(&mut g, 0, "BG37_318", 0);
    let after = stats(&g, 0);
    for i in 1..4 {
        assert_eq!(
            (after[i].0 - before[i].0, after[i].1 - before[i].1),
            (3, 3),
            "minion {i}"
        );
    }
    assert_eq!(after[0], before[0], "无类型的中立乐师不吃自己的 buff");
    assert_eq!(g.players[0].board[0].counter, 1);
    // 第二次：+6/+6。
    let before = stats(&g, 0);
    run_end_of_turn(&mut g, 0, "BG37_318", 0);
    let after = stats(&g, 0);
    for i in 1..4 {
        assert_eq!(
            (after[i].0 - before[i].0, after[i].1 - before[i].1),
            (6, 6)
        );
    }

    // 金色：+6/+6 起。
    let mut g = game(5902);
    set_board(&mut g, 0, &["BG37_318_G", "BG19_010"]);
    let before = stats(&g, 0);
    run_end_of_turn(&mut g, 0, "BG37_318_G", 0);
    let after = stats(&g, 0);
    assert_eq!((after[1].0 - before[1].0, after[1].1 - before[1].1), (6, 6));
}
