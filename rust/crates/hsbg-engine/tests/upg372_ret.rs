//! 37.2 回归池/依赖卡脚本行为用例（`src/content/upg372_ret`）。
//!
//! 每张已实现的回归池卡至少一条用例，锁住 37.2 卡面的关键数字与触发时点。
//! 数值口径：普通卡 base 数值，金色用 `me.g()` 翻倍（个别金色是"重复一次"而不是数值翻倍，
//! 测试里单独断言）。
//!
//! 说明：Ancestral Automaton 的属性由 `engine::bonus_of` 的全局计数（SYS-ATTACHDEP）
//! 提供，本模块只注册空脚本；Recurring Nightmare 用 `gained_dr` + 死亡记录判定实现。

mod common;

use common::*;
use hsbg_engine::content::{BONUS_KWS, is_tavern_spell};
use hsbg_engine::event::Event;
use hsbg_engine::script::{Me, script};
use hsbg_engine::types::Mech;

// ---------------------------------------------------------------------------- helpers

fn eids(g: &Game, p: PlayerId) -> Vec<u32> {
    g.players[p].board.iter().map(|m| m.eid).collect()
}

fn stats_of(g: &Game, p: PlayerId, eid: u32) -> (i32, i32) {
    let m = g.players[p].board.iter().find(|m| m.eid == eid).unwrap();
    (m.atk, m.hp)
}

/// 直接调用随从的 Battlecry 钩子（绕开 Action 的目标选择，锁脚本本身）。
fn battlecry(g: &mut Game, p: PlayerId, eid: u32, target: u32) {
    let (card, golden) = {
        let m = g.players[p].board.iter().find(|m| m.eid == eid).unwrap();
        (m.card, m.golden)
    };
    let f = script(card).and_then(|s| s.battlecry).expect("battlecry");
    g.with_recruit(p, |c| {
        f(
            c,
            Me {
                side: p,
                eid,
                card,
                golden,
                opt: 0,
                pos: 0,
                data: 0,
            },
            target,
        )
    });
}

fn deathrattle(g: &mut Game, p: PlayerId, eid: u32) {
    g.with_recruit(p, |c| c.trigger_deathrattles(p, eid));
}

/// 摧毁某随从并结算死亡（走真正的死亡路径 + 死亡记录）。
fn kill(g: &mut Game, p: PlayerId, eid: u32) {
    g.with_recruit(p, |c| {
        c.destroy(eid);
        c.resolve_deaths();
    });
}

fn eot(g: &mut Game, p: PlayerId) {
    g.with_recruit(p, |c| c.run_board_hook(p, |s| s.end_of_turn, 1, "eot"));
}

fn hand_cards(g: &Game, p: PlayerId) -> Vec<String> {
    g.players[p]
        .hand
        .iter()
        .map(|h| db().get(h.item.card()).id.clone())
        .collect()
}

fn hand_count(g: &Game, p: PlayerId, id: &str) -> usize {
    hand_cards(g, p).iter().filter(|x| x.as_str() == id).count()
}

fn spell_cast(g: &mut Game, p: PlayerId) {
    g.with_recruit(p, |c| {
        c.emit(Event::SpellCast {
            side: p,
            card: cid("BG28_810"),
            target: 0,
            tavern: true,
            data: 0,
            opt: 0,
        });
    });
}

fn bonus_kw_count(m: &Minion) -> usize {
    BONUS_KWS.iter().filter(|k| m.has(**k)).count()
}

/// 脚本额外给的 Bonus Keyword 数（Mantid Queen 卡面自带 Venomous，不计入）。
fn granted_bonus_keywords(m: &Minion) -> usize {
    BONUS_KWS
        .iter()
        .filter(|k| m.has(**k) && **k != Kw::VENOMOUS)
        .count()
}

// ---------------------------------------------------------------------------- 随从

#[test]
fn mantid_queen_scales_with_minion_types() {
    let mut g = game(101);
    // 无类型 + 野兽 + 龙 = 2 种类型（Mantid 自身无类型）。
    set_board(&mut g, 0, &["BG22_402", "BG26_800", "BG24_003"]);
    let mut c = combat_ctx(&mut g);
    let e = c.boards[0][0].eid;
    c.run_board_hook(0, |s| s.start_of_combat, 1, "SoC");
    let m = c.minion(e).unwrap();
    assert_eq!((m.atk, m.max_hp), (15, 15), "5 + 5 x 2 types");
    assert_eq!(
        granted_bonus_keywords(m),
        2,
        "one random Bonus Keyword per type (Venomous is printed)"
    );

    // 金色："每类型 +5/+5 和一个随机 Bonus Keyword，twice"。
    let mut g = game(102);
    set_board(&mut g, 0, &["BG22_402_G", "BG26_800"]);
    let mut c = combat_ctx(&mut g);
    let e = c.boards[0][0].eid;
    c.run_board_hook(0, |s| s.start_of_combat, 1, "SoC");
    let m = c.minion(e).unwrap();
    assert_eq!((m.atk, m.max_hp), (20, 20), "10 base + 5 x 2 for one type");
    assert_eq!(granted_bonus_keywords(m), 2, "twice the keywords");
}

#[test]
fn reef_explorer_discovers_a_type_you_dont_control() {
    let mut g = game(110);
    set_board(&mut g, 0, &["BG26_800"]); // 只控制野兽
    let e = g.with_recruit(0, |c| {
        let m = c.new_minion(0, cid("BG23_016"));
        let e = m.eid;
        c.boards[0].push(m);
        e
    });
    battlecry(&mut g, 0, e, 0);
    let Some(Pending::Discover { options, .. }) = g.players[0].pending.last() else {
        panic!("expected a Discover");
    };
    assert!(!options.is_empty());
    for it in options {
        let m = it.as_minion().expect("minion option");
        assert!(
            !m.races.intersects(Races::BEAST),
            "{} is a Beast (a type we control)",
            m.name()
        );
        assert!(!m.races.is_none(), "a minion of some type");
    }
}

#[test]
fn nether_drake_improves_each_turn() {
    let mut g = game(120);
    set_board(&mut g, 0, &["BG24_003"]);
    let e = eids(&g, 0)[0];
    eot(&mut g, 0);
    assert_eq!(stats_of(&g, 0, e), (6, 14), "+2/+2");
    eot(&mut g, 0);
    assert_eq!(stats_of(&g, 0, e), (10, 18), "improved to +4/+4");

    // 金色：base +4/+4，每次提升两次。
    let mut g = game(121);
    set_board(&mut g, 0, &["BG24_003_G"]);
    let e = eids(&g, 0)[0];
    eot(&mut g, 0);
    assert_eq!(stats_of(&g, 0, e), (12, 28));
    eot(&mut g, 0);
    assert_eq!(stats_of(&g, 0, e), (20, 36));
}

#[test]
fn peggy_sturdybone_buffs_another_pirate_on_card_added() {
    let mut g = game(130);
    set_board(&mut g, 0, &["BG25_032", "BG36_521"]); // Peggy + 另一个海盗 6/3
    g.with_recruit(0, |c| {
        c.give_card(0, cid("BG28_810"));
    });
    assert_eq!(stats(&g, 0)[1], (8, 5), "another friendly Pirate +2/+2");

    // 金色："+2/+2, twice"。
    let mut g = game(131);
    set_board(&mut g, 0, &["BG25_032_G", "BG36_521"]);
    g.with_recruit(0, |c| {
        c.give_card(0, cid("BG28_810"));
    });
    assert_eq!(stats(&g, 0)[1], (10, 7), "golden: twice");
}

#[test]
fn scrap_scraper_gives_a_random_magnetic_mech() {
    let mut g = game(140);
    set_board(&mut g, 0, &["BG26_148"]);
    let e = eids(&g, 0)[0];
    deathrattle(&mut g, 0, e);
    let hs: Vec<Minion> = g.players[0]
        .hand
        .iter()
        .filter_map(|h| h.item.as_minion().cloned())
        .collect();
    assert_eq!(hs.len(), 1);
    let d = db().get(hs[0].card).clone();
    assert!(d.races.intersects(Races::MECH) && d.mech.has(Mech::MAGNETIC));

    // 金色：2 张。
    let mut g = game(141);
    set_board(&mut g, 0, &["BG26_148_G"]);
    let e = eids(&g, 0)[0];
    deathrattle(&mut g, 0, e);
    assert_eq!(g.players[0].hand.len(), 2);
}

#[test]
fn moon_bacon_jazzer_adds_gem_health() {
    let mut g = game(150);
    set_board(&mut g, 0, &["BG26_159"]);
    let e = eids(&g, 0)[0];
    battlecry(&mut g, 0, e, 0);
    assert_eq!(g.players[0].stats.gem_hp, 1);

    let mut g = game(151);
    set_board(&mut g, 0, &["BG26_159_G"]);
    let e = eids(&g, 0)[0];
    battlecry(&mut g, 0, e, 0);
    assert_eq!(g.players[0].stats.gem_hp, 2);
}

#[test]
fn prickly_piper_adds_gem_attack() {
    let mut g = game(160);
    set_board(&mut g, 0, &["BG26_160"]);
    let e = eids(&g, 0)[0];
    deathrattle(&mut g, 0, e);
    assert_eq!(g.players[0].stats.gem_atk, 1);

    let mut g = game(161);
    set_board(&mut g, 0, &["BG26_160_G"]);
    let e = eids(&g, 0)[0];
    deathrattle(&mut g, 0, e);
    assert_eq!(g.players[0].stats.gem_atk, 2);
}

#[test]
fn manasaber_summons_cublings() {
    let mut g = game(170);
    set_board(&mut g, 0, &["BG26_800"]);
    let e = eids(&g, 0)[0];
    kill(&mut g, 0, e);
    assert_eq!(g.players[0].board.len(), 2);
    assert!(
        g.players[0]
            .board
            .iter()
            .all(|m| m.card == cid("BG26_800t")
                && (m.atk, m.hp) == (0, 1)
                && m.has(Kw::TAUNT)),
        "two 0/1 Cublings with Taunt"
    );

    // 金色："four 0/1 Cublings"（普通 token）。
    let mut g = game(171);
    set_board(&mut g, 0, &["BG26_800_G"]);
    let e = eids(&g, 0)[0];
    kill(&mut g, 0, e);
    assert_eq!(g.players[0].board.len(), 4);
    assert!(
        g.players[0]
            .board
            .iter()
            .all(|m| m.card == cid("BG26_800t") && (m.atk, m.hp) == (0, 1))
    );
}

#[test]
fn three_lil_quilboar_plays_gems_on_quilboar() {
    let mut g = game(180);
    set_board(&mut g, 0, &["BG26_867", "BG26_159"]); // 3/3 + 2/3 Quilboar
    let e = eids(&g, 0)[0];
    kill(&mut g, 0, e);
    assert_eq!(stats(&g, 0), vec![(5, 6)], "3 Blood Gems = +3/+3");

    let mut g = game(181);
    set_board(&mut g, 0, &["BG26_867_G", "BG26_159"]);
    let e = eids(&g, 0)[0];
    kill(&mut g, 0, e);
    assert_eq!(stats(&g, 0), vec![(8, 9)], "golden: 6 Gems");
}

#[test]
fn ignition_specialist_gets_two_tavern_spells() {
    let mut g = game(190);
    set_board(&mut g, 0, &["BG28_595"]);
    eot(&mut g, 0);
    let cards = hand_cards(&g, 0);
    assert_eq!(cards.len(), 2);
    for id in &cards {
        assert!(is_tavern_spell(cid(id)), "{id} is a Tavern spell");
    }

    let mut g = game(191);
    set_board(&mut g, 0, &["BG28_595_G"]);
    eot(&mut g, 0);
    assert_eq!(g.players[0].hand.len(), 4, "golden: 4 spells");
}

#[test]
fn clunker_junker_discovers_a_magnetic_mech_and_magnetizes_it() {
    let mut g = game(200);
    set_board(&mut g, 0, &["BG29_503", "BG26_148"]); // 目标：另一个机械 6/5
    let (e, t) = (eids(&g, 0)[0], eids(&g, 0)[1]);
    battlecry(&mut g, 0, e, t);
    let (pa, ph) = {
        let Some(Pending::Discover { options, .. }) = g.players[0].pending.last() else {
            panic!("expected a Discover");
        };
        assert!(!options.is_empty());
        for it in options {
            let m = it.as_minion().expect("minion option");
            let d = db().get(m.card);
            assert!(
                d.races.intersects(Races::MECH) && d.mech.has(Mech::MAGNETIC),
                "{} is not a Magnetic Mech",
                d.name
            );
        }
        let m = options[0].as_minion().unwrap();
        (m.atk, m.max_hp)
    };
    let before = stats_of(&g, 0, t);
    g.apply(0, Action::Choose(0)).unwrap();
    assert_eq!(
        stats_of(&g, 0, t),
        (before.0 + pa, before.1 + ph),
        "magnetized onto the chosen Mech"
    );
}

#[test]
fn reverber_drake_casts_echoing_roar_on_a_dragon() {
    let mut g = game(210);
    set_board(&mut g, 0, &["BG31_300", "BG28_590"]); // 目标：0/3 龙
    let (e, t) = (eids(&g, 0)[0], eids(&g, 0)[1]);
    battlecry(&mut g, 0, e, t);
    assert!(
        g.players[0].board[1].has_attached("BG28_814"),
        "Echoing Roar attached"
    );
    g.with_recruit(0, |c| {
        c.run_minion_hook(0, t, |s| s.end_of_turn, 1, "eot")
    });
    // Proto-Whelp 自己的 EoT +1/+1，加上 Echoing Roar 的 +3/+3。
    assert_eq!(stats_of(&g, 0, t), (4, 7));

    // 金色：Cast twice。
    let mut g = game(211);
    set_board(&mut g, 0, &["BG31_300_G", "BG28_590"]);
    let (e, t) = (eids(&g, 0)[0], eids(&g, 0)[1]);
    battlecry(&mut g, 0, e, t);
    g.with_recruit(0, |c| {
        c.run_minion_hook(0, t, |s| s.end_of_turn, 1, "eot")
    });
    // +1/+1 of its own, twice Echoing Roar's +3/+3.
    assert_eq!(stats_of(&g, 0, t), (7, 10));
}

#[test]
fn efficient_engineer_activate_triggers_another_eot() {
    let mut g = game(220);
    set_board(&mut g, 0, &["BG31_301", "BG35_433"]); // Redtusk: EoT get a Reborn gem
    g.players[0].gold = 10;
    g.apply(0, Action::Activate(0)).unwrap();
    let Some(Pending::Target { options, .. }) = g.players[0].pending.last() else {
        panic!("expected a target choice");
    };
    assert_eq!(options, &vec![eids(&g, 0)[1]]);
    g.apply(0, Action::Choose(0)).unwrap();
    assert_eq!(hand_count(&g, 0, "BG20_GEM_Reborn"), 1);
    assert_eq!(g.players[0].gold, 9, "Activate (1)");
}

#[test]
fn auto_assembler_summons_an_ancestral_automaton() {
    let mut g = game(230);
    set_board(&mut g, 0, &["BG32_172"]);
    let e = eids(&g, 0)[0];
    kill(&mut g, 0, e);
    assert_eq!(g.players[0].board.len(), 1);
    assert_eq!(g.players[0].board[0].card, cid("BG_TTN_401"));

    let mut g = game(231);
    set_board(&mut g, 0, &["BG32_172_G"]);
    let e = eids(&g, 0)[0];
    kill(&mut g, 0, e);
    assert_eq!(g.players[0].board[0].card, cid("BG_TTN_401_G"));
}

#[test]
fn apprentice_of_sefin_gains_stats_and_a_bonus_keyword() {
    let mut g = game(240);
    set_board(&mut g, 0, &["BG32_332"]);
    eot(&mut g, 0);
    let m = &g.players[0].board[0];
    assert_eq!((m.atk, m.hp), (6, 6));
    assert_eq!(bonus_kw_count(m), 1);

    let mut g = game(241);
    set_board(&mut g, 0, &["BG32_332_G"]);
    eot(&mut g, 0);
    let m = &g.players[0].board[0];
    assert_eq!((m.atk, m.hp), (12, 12), "golden base 8/8 + 4/4");
    assert_eq!(bonus_kw_count(m), 2);
}

#[test]
fn fire_forged_evoker_improves_after_tavern_spells() {
    let mut g = game(250);
    set_board(&mut g, 0, &["BG32_822", "BG28_590"]);
    let (e, other) = (eids(&g, 0)[0], eids(&g, 0)[1]);
    {
        let mut c = combat_ctx(&mut g);
        c.run_board_hook(0, |s| s.start_of_combat, 1, "SoC");
        assert_eq!(
            (
                c.minion(e).unwrap().atk,
                c.minion(e).unwrap().max_hp,
                c.minion(other).unwrap().atk,
            ),
            (10, 8, 2),
            "Start of Combat: Dragons +2/+2"
        );
        // 施放一个酒馆法术：永久提升（下一次战斗生效）。
        c.emit(Event::SpellCast {
            side: 0,
            card: cid("BG28_810"),
            target: 0,
            tavern: true,
            data: 0,
            opt: 0,
        });
        assert_eq!(c.minion(e).unwrap().counter, 1);
        c.run_board_hook(0, |s| s.start_of_combat, 1, "SoC");
        assert_eq!(c.minion(e).unwrap().atk, 8 + 2 + 4, "the first buff stays");
    }
}

#[test]
fn shadowdancer_gives_a_staff_of_enrichment() {
    let mut g = game(260);
    set_board(&mut g, 0, &["BG32_891"]);
    let e = eids(&g, 0)[0];
    kill(&mut g, 0, e);
    assert_eq!(hand_count(&g, 0, "BG28_886"), 1);

    let mut g = game(261);
    set_board(&mut g, 0, &["BG32_891_G"]);
    let e = eids(&g, 0)[0];
    kill(&mut g, 0, e);
    assert_eq!(hand_count(&g, 0, "BG28_886"), 2);
}

#[test]
fn dream_inquisitor_damages_hero_and_buffs_demons() {
    let mut g = game(270);
    g.players[0].armor = 0;
    set_board(&mut g, 0, &["BG32_892"]);
    let hp = g.players[0].health;
    spell_cast(&mut g, 0);
    assert_eq!(g.players[0].health, hp - 1);
    assert_eq!(stats(&g, 0)[0], (6, 6));

    // 金色：伤害仍为 1，Demons +1/+1 twice。
    let mut g = game(271);
    g.players[0].armor = 0;
    set_board(&mut g, 0, &["BG32_892_G"]);
    let hp = g.players[0].health;
    spell_cast(&mut g, 0);
    assert_eq!(g.players[0].health, hp - 1);
    assert_eq!(stats(&g, 0)[0], (12, 12));
}

#[test]
fn divine_sparkbot_gives_a_sanctify() {
    let mut g = game(280);
    set_board(&mut g, 0, &["BG33_809"]);
    let e = eids(&g, 0)[0];
    kill(&mut g, 0, e);
    assert_eq!(hand_count(&g, 0, "BG33_817"), 1);

    let mut g = game(281);
    set_board(&mut g, 0, &["BG33_809_G"]);
    let e = eids(&g, 0)[0];
    kill(&mut g, 0, e);
    assert_eq!(hand_count(&g, 0, "BG33_817"), 2);
}

#[test]
fn wizened_captain_buffs_pirates_on_tavern_spell() {
    let mut g = game(290);
    set_board(&mut g, 0, &["BG33_826", "BG36_521"]);
    spell_cast(&mut g, 0);
    assert_eq!(stats(&g, 0)[0], (9, 8), "captain +3/+2");
    assert_eq!(stats(&g, 0)[1], (9, 5), "the other Pirate too");

    let mut g = game(291);
    set_board(&mut g, 0, &["BG33_826_G"]);
    spell_cast(&mut g, 0);
    assert_eq!(stats(&g, 0)[0], (18, 16), "golden: 12/12 base, twice");
}

#[test]
fn bloodsnout_warlord_plays_gems_when_a_rally_minion_attacks() {
    let mut g = game(300);
    set_board(&mut g, 0, &["BG33_884", "BG36_200"]); // 军阀 + Flittering Bat (Rally)
    let (w, bat) = (eids(&g, 0)[0], eids(&g, 0)[1]);
    g.with_recruit(0, |c| {
        c.emit(Event::Attacks {
            side: 0,
            attacker: bat,
            defender: 0,
        })
    });
    assert_eq!(stats_of(&g, 0, w), (8, 8), "3 Blood Gems on all your minions");
    assert_eq!(stats_of(&g, 0, bat), (4, 7));
}

#[test]
fn hog_watcher_gives_a_divine_shield_blood_gem() {
    let mut g = game(310);
    set_board(&mut g, 0, &["BG33_888"]);
    let e = eids(&g, 0)[0];
    battlecry(&mut g, 0, e, 0);
    assert_eq!(hand_count(&g, 0, "BG20_GEM_DivineShield"), 1);

    let mut g = game(311);
    set_board(&mut g, 0, &["BG33_888_G"]);
    let e = eids(&g, 0)[0];
    battlecry(&mut g, 0, e, 0);
    assert_eq!(hand_count(&g, 0, "BG20_GEM_DivineShield"), 2);
}

#[test]
fn primitive_painter_buffs_murlocs_after_a_low_tier_card() {
    let mut g = game(320);
    set_board(&mut g, 0, &["BG33_893", "BG35_143"]); // 画家 3/7 + Chieftain 3/2（都是鱼人）
    g.players[0].gold = 99;
    give(&mut g, 0, "BG28_590"); // Tier 1 龙
    play_last(&mut g, 0);
    assert_eq!(
        &stats(&g, 0)[..2],
        &[(7, 11), (7, 6)],
        "+4/+4 to your Murlocs"
    );

    let mut g = game(321);
    set_board(&mut g, 0, &["BG33_893_G", "BG35_143"]);
    g.players[0].gold = 99;
    give(&mut g, 0, "BG28_590");
    play_last(&mut g, 0);
    // 金色本体 6/14，+8/+8。
    assert_eq!(stats(&g, 0)[0], (14, 22), "golden: +8/+8");
}

#[test]
fn junk_jouster_buffs_after_a_magnetization() {
    let mut g = game(330);
    set_board(&mut g, 0, &["BG34_175"]);
    let e = eids(&g, 0)[0];
    g.with_recruit(0, |c| {
        c.emit(Event::Magnetized {
            side: 0,
            host: e,
            card: cid("BG26_146"),
        })
    });
    assert_eq!(stats_of(&g, 0, e), (10, 10));

    let mut g = game(331);
    set_board(&mut g, 0, &["BG34_175_G"]);
    let e = eids(&g, 0)[0];
    g.with_recruit(0, |c| {
        c.emit(Event::Magnetized {
            side: 0,
            host: e,
            card: cid("BG26_146"),
        })
    });
    assert_eq!(stats_of(&g, 0, e), (20, 20), "golden: 10/10 base, +10/+10");
}

#[test]
fn wintergrasp_ghoul_gives_a_tomb_turning() {
    let mut g = game(340);
    set_board(&mut g, 0, &["BG34_694"]);
    let e = eids(&g, 0)[0];
    kill(&mut g, 0, e);
    assert_eq!(hand_count(&g, 0, "BG34_888"), 1);

    let mut g = game(341);
    set_board(&mut g, 0, &["BG34_694_G"]);
    let e = eids(&g, 0)[0];
    kill(&mut g, 0, e);
    assert_eq!(hand_count(&g, 0, "BG34_888"), 2);
}

#[test]
fn deepwater_chieftain_gets_a_clan_twice() {
    let mut g = game(350);
    set_board(&mut g, 0, &["BG35_143"]);
    let e = eids(&g, 0)[0];
    battlecry(&mut g, 0, e, 0);
    assert_eq!(hand_count(&g, 0, "BG35_149"), 1, "Battlecry");
    deathrattle(&mut g, 0, e);
    assert_eq!(hand_count(&g, 0, "BG35_149"), 2, "Deathrattle");
}

#[test]
fn void_pup_trainer_buffs_low_tier_tavern_minions() {
    let mut g = game(360);
    set_board(&mut g, 0, &["BG35_152"]);
    g.with_recruit(0, |c| c.refresh_shop(0));
    let before: Vec<(u32, (i32, i32))> = g.players[0]
        .shop
        .iter()
        .filter_map(|s| s.item.as_minion().map(|m| (s.sid, (m.atk, m.hp))))
        .collect();
    assert!(!before.is_empty(), "the shop has minions (Tier 1)");
    let e = eids(&g, 0)[0];
    battlecry(&mut g, 0, e, 0);
    for (sid, (a, h)) in before {
        let m = g.players[0]
            .shop
            .iter()
            .find(|s| s.sid == sid)
            .and_then(|s| s.item.as_minion())
            .unwrap();
        assert_eq!((m.atk, m.hp), (a + 3, h + 3));
    }
    // "this game"：写进玩家的 Tier≤3 酒馆 aura，之后进入酒馆的随从也带 +3/+3。
    let p = &g.players[0];
    assert_eq!((p.stats.tavern_tier_max, p.stats.tavern_tier_atk, p.stats.tavern_tier_hp), (3, 3, 3));
    g.with_recruit(0, |c| c.refresh_shop(0));
    for slot in &g.players[0].shop {
        if let Some(m) = slot.item.as_minion()
            && m.tier <= 3
        {
            assert_eq!(m.pbonus_atk, 3, "future Tier<=3 Tavern minions carry the aura");
            assert_eq!(m.pbonus_hp, 3);
        }
    }

    let mut g = game(361);
    set_board(&mut g, 0, &["BG35_152_G"]);
    g.with_recruit(0, |c| c.refresh_shop(0));
    let before: Vec<(u32, (i32, i32))> = g.players[0]
        .shop
        .iter()
        .filter_map(|s| s.item.as_minion().map(|m| (s.sid, (m.atk, m.hp))))
        .collect();
    let e = eids(&g, 0)[0];
    battlecry(&mut g, 0, e, 0);
    for (sid, (a, h)) in before {
        let m = g.players[0]
            .shop
            .iter()
            .find(|s| s.sid == sid)
            .and_then(|s| s.item.as_minion())
            .unwrap();
        assert_eq!((m.atk, m.hp), (a + 6, h + 6), "golden: +6/+6");
    }
}

#[test]
fn earthsong_shaman_plays_a_gem_per_bonus_keyword() {
    let mut g = game(370);
    // 自身带 Windfury（Bonus Keyword）=> 重复 1 次，共 2 颗。
    set_board(&mut g, 0, &["BG35_431", "BG33_826"]);
    eot(&mut g, 0);
    assert_eq!(stats(&g, 0), vec![(6, 7), (8, 8)]);

    let mut g = game(371);
    set_board(&mut g, 0, &["BG35_431_G"]);
    eot(&mut g, 0);
    // 金色：每次 2 颗 x 2 次 = +4/+4（8/10 -> 12/14）。
    assert_eq!(stats(&g, 0)[0], (12, 14));
}

#[test]
fn bristleback_bully_gives_a_taunt_blood_gem() {
    let mut g = game(380);
    set_board(&mut g, 0, &["BG35_432"]);
    let e = eids(&g, 0)[0];
    kill(&mut g, 0, e);
    assert_eq!(hand_count(&g, 0, "BG20_GEM_Taunt"), 1);

    let mut g = game(381);
    set_board(&mut g, 0, &["BG35_432_G"]);
    let e = eids(&g, 0)[0];
    kill(&mut g, 0, e);
    assert_eq!(hand_count(&g, 0, "BG20_GEM_Taunt"), 2);
}

#[test]
fn redtusk_thornraiser_gets_a_reborn_blood_gem() {
    let mut g = game(390);
    set_board(&mut g, 0, &["BG35_433"]);
    eot(&mut g, 0);
    assert_eq!(hand_count(&g, 0, "BG20_GEM_Reborn"), 1);

    let mut g = game(391);
    set_board(&mut g, 0, &["BG35_433_G"]);
    eot(&mut g, 0);
    assert_eq!(hand_count(&g, 0, "BG20_GEM_Reborn"), 2);
}

#[test]
fn kangor_summons_the_first_mechs_that_died() {
    let mut g = game(400);
    set_board(&mut g, 0, &["BGS_012", "BG26_148", "BG34_175"]); // 都是机械（Kangor 无类型）
    let mut c = combat_ctx(&mut g);
    let (k, m1, m2) = (
        c.boards[0][0].eid,
        c.boards[0][1].eid,
        c.boards[0][2].eid,
    );
    c.destroy(m1);
    c.resolve_deaths();
    c.destroy(m2);
    c.resolve_deaths();
    c.destroy(k);
    c.resolve_deaths();
    let cards: Vec<_> = c.boards[0].iter().map(|m| m.card).collect();
    assert_eq!(cards.len(), 2, "plain copies of the first 2 Mechs");
    assert!(cards.contains(&cid("BG26_148")));
    assert!(cards.contains(&cid("BG34_175")));
}

#[test]
fn deflect_o_bot_gains_attack_on_combat_mech_summons() {
    let mut g = game(410);
    set_board(&mut g, 0, &["BGS_071"]);
    let mut c = combat_ctx(&mut g);
    let e = c.boards[0][0].eid;
    c.summon_card(0, 1, cid("BG26_148"), 1);
    let m = c.minion(e).unwrap();
    assert_eq!(m.atk, 5, "3 + 2");
    assert!(m.has(Kw::DIVINE_SHIELD));

    let mut g = game(411);
    let gid = db().get(db().golden_of(cid("BGS_071"))).id.clone();
    set_board(&mut g, 0, &[gid.as_str()]);
    let mut c = combat_ctx(&mut g);
    let e = c.boards[0][0].eid;
    c.summon_card(0, 1, cid("BG26_148"), 1);
    // 金色本体 6/4（TB_BaconUps_123），+4 Attack。
    assert_eq!(c.minion(e).unwrap().atk, 10, "golden base 6 + 4");
}

#[test]
fn monstrous_macaw_triggers_the_leftmost_deathrattle() {
    let mut g = game(420);
    set_board(&mut g, 0, &["BGS_078", "BG26_800"]); // Macaw + Manasaber
    let mut c = combat_ctx(&mut g);
    let macaw = c.boards[0][0].eid;
    c.trigger_rally(0, macaw, 0);
    let cubs = c.boards[0]
        .iter()
        .filter(|m| m.card == cid("BG26_800t"))
        .count();
    assert_eq!(cubs, 2, "Manasaber's Deathrattle ran");

    // 金色：trigger twice。
    let mut g = game(421);
    let gid = db().get(db().golden_of(cid("BGS_078"))).id.clone();
    set_board(&mut g, 0, &[gid.as_str(), "BG26_800"]);
    let mut c = combat_ctx(&mut g);
    let macaw = c.boards[0][0].eid;
    c.trigger_rally(0, macaw, 0);
    let cubs = c.boards[0]
        .iter()
        .filter(|m| m.card == cid("BG26_800t"))
        .count();
    assert_eq!(cubs, 4);
}

#[test]
fn gentle_djinni_gives_a_random_elemental() {
    let mut g = game(430);
    set_board(&mut g, 0, &["BGS_121"]);
    let e = eids(&g, 0)[0];
    deathrattle(&mut g, 0, e);
    assert_eq!(g.players[0].hand.len(), 1);
    let card = g.players[0].hand[0].item.card();
    assert!(db().get(card).races.intersects(Races::ELEMENTAL));
}

#[test]
fn recurring_nightmare_grants_a_deathrattle_to_another_undead() {
    let mut g = game(600);
    set_board(&mut g, 0, &["BG26_055", "BG34_694"]); // Nightmare + 亡灵
    let n = eids(&g, 0)[0];
    kill(&mut g, 0, n);
    let ghoul = &g.players[0].board[0];
    assert_eq!(ghoul.card, cid("BG34_694"));
    assert!(
        ghoul.summon_dr.iter().any(|d| d.card == cid("BG26_055")),
        "granted Deathrattle: Summon a Recurring Nightmare"
    );
}

#[test]
fn recurring_nightmare_summons_a_copy_when_the_granted_undead_dies() {
    let mut g = game(601);
    set_board(&mut g, 0, &["BG26_055", "BG34_694"]);
    let (n, ghoul) = (eids(&g, 0)[0], eids(&g, 0)[1]);
    kill(&mut g, 0, n);
    kill(&mut g, 0, ghoul);
    assert_eq!(g.players[0].board.len(), 1);
    assert_eq!(g.players[0].board[0].card, cid("BG26_055"));

    // 金色 Nightmare 挂的是金色亡语：召唤 Golden Recurring Nightmare。
    let mut g = game(602);
    set_board(&mut g, 0, &["BG26_055_G", "BG34_694"]);
    let (n, ghoul) = (eids(&g, 0)[0], eids(&g, 0)[1]);
    kill(&mut g, 0, n);
    assert!(
        g.players[0].board[0]
            .summon_dr
            .iter()
            .any(|d| d.card == cid("BG26_055_G")),
        "golden grants the golden summon"
    );
    kill(&mut g, 0, ghoul);
    assert_eq!(g.players[0].board[0].card, cid("BG26_055_G"));
}

#[test]
fn ancestral_automaton_scales_with_others_summoned() {
    let mut g = game(700);
    // 必须真正 "summon"（计数只在 `Ctx::summon` 里累加）。
    g.with_recruit(0, |c| {
        let m = c.new_minion(0, cid("BG_TTN_401"));
        c.summon(0, 0, m).unwrap();
    });
    assert_eq!(stats(&g, 0), vec![(3, 4)], "alone");
    assert_eq!(g.players[0].stats.automatons_summoned, 1);

    g.with_recruit(0, |c| {
        let m = c.new_minion(0, cid("BG_TTN_401"));
        c.summon(0, 1, m).unwrap();
    });
    assert_eq!(
        stats(&g, 0),
        vec![(7, 6), (7, 6)],
        "each has one other Automaton: +4/+2"
    );

    g.with_recruit(0, |c| {
        let m = c.new_minion(0, cid("BG_TTN_401"));
        c.summon(0, 2, m).unwrap();
    });
    assert_eq!(
        stats(&g, 0),
        vec![(11, 8), (11, 8), (11, 8)],
        "two others: +8/+4"
    );
}

#[test]
fn ancestral_automaton_in_hand_counts_every_one_summoned() {
    // Not summoned yet, so every Automaton summoned is another: playing it changes nothing.
    let mut g = game(701);
    g.with_recruit(0, |c| {
        let m = c.new_minion(0, cid("BG_TTN_401"));
        c.summon(0, 0, m).unwrap();
    });
    give(&mut g, 0, "BG_TTN_401");
    let in_hand = g.players[0].hand[0].item.as_minion().map(|m| (m.atk, m.hp));
    assert_eq!(in_hand, Some((7, 6)));
    play_last(&mut g, 0);
    assert_eq!(stats(&g, 0), vec![(7, 6), (7, 6)]);
}

#[test]
fn alleycat_summons_a_cat() {
    let mut g = game(440);
    set_board(&mut g, 0, &["BG_CFM_315"]);
    let e = eids(&g, 0)[0];
    battlecry(&mut g, 0, e, 0);
    assert_eq!(g.players[0].board.len(), 2);
    let cat = &g.players[0].board[1];
    assert_eq!((cat.atk, cat.hp), (1, 1));

    // 金色："a 2/2 Cat" = 普通 token 的金色形态。
    let mut g = game(441);
    let gid = db().get(db().golden_of(cid("BG_CFM_315"))).id.clone();
    set_board(&mut g, 0, &[gid.as_str()]);
    let e = eids(&g, 0)[0];
    battlecry(&mut g, 0, e, 0);
    let cat = &g.players[0].board[1];
    assert_eq!((cat.atk, cat.hp), (2, 2));
}

// ---------------------------------------------------------------------------- 法术 / 依赖卡

#[test]
fn echoing_roar_attaches_an_end_of_turn_buff() {
    let mut g = game(500);
    set_board(&mut g, 0, &["BG28_590"]);
    g.players[0].gold = 99;
    give(&mut g, 0, "BG28_814");
    cast_on(&mut g, 0, 0);
    let t = eids(&g, 0)[0];
    assert!(g.players[0].board[0].has_attached("BG28_814"));
    g.with_recruit(0, |c| {
        c.run_minion_hook(0, t, |s| s.end_of_turn, 1, "eot")
    });
    assert_eq!(stats_of(&g, 0, t), (4, 7), "own +1/+1 and Echoing Roar +3/+3");
}

#[test]
fn sanctify_buffs_only_divine_shield_minions() {
    let mut g = game(510);
    set_board(&mut g, 0, &["BG33_809", "BG26_159"]); // Sparkbot 带圣盾；Jazzer 没有
    g.players[0].gold = 99;
    give(&mut g, 0, "BG33_817");
    play_last(&mut g, 0);
    assert_eq!(stats(&g, 0), vec![(8, 1), (2, 3)], "only the DS minion +4 Attack");
}

#[test]
fn deepwater_clan_buffs_the_target_and_your_murlocs() {
    let mut g = game(520);
    set_board(&mut g, 0, &["BG35_143", "BG33_893"]); // 两条鱼人 3/2 与 3/7
    g.players[0].gold = 99;
    give(&mut g, 0, "BG35_149");
    cast_on(&mut g, 0, 0);
    assert_eq!(
        stats(&g, 0),
        vec![(7, 6), (5, 9)],
        "target +2/+2 then your Murlocs +2/+2"
    );
}

#[test]
fn free_travel_winner_completes_the_survive_mission() {
    let mut g = game(540);
    set_board(&mut g, 0, &["BG30_103"]);
    // 战斗：Start of Combat 标记"参战"。
    {
        let mut c = combat_ctx(&mut g);
        let e = c.boards[0][0].eid;
        c.run_board_hook(0, |s| s.start_of_combat, 1, "SoC");
        assert_eq!(c.minion(e).unwrap().counter, 1);
    }
    // 存活：标记回写到真实 warband。
    assert_eq!(g.players[0].board[0].counter, 1);
    g.with_recruit(0, |c| {
        c.run_board_hook(0, |s| s.start_of_turn, 1, "start of turn")
    });
    assert_eq!(
        hand_count(&g, 0, "TB_BaconShop_Triples_01"),
        1,
        "Mission reward"
    );
    // 已完成的 Mission 不会重复发奖。
    g.with_recruit(0, |c| {
        c.run_board_hook(0, |s| s.start_of_turn, 1, "start of turn")
    });
    assert_eq!(hand_count(&g, 0, "TB_BaconShop_Triples_01"), 1);

    // 金色："get 2 Triple Rewards"。
    let mut g = game(541);
    set_board(&mut g, 0, &["BG30_103_G"]);
    {
        let mut c = combat_ctx(&mut g);
        c.run_board_hook(0, |s| s.start_of_combat, 1, "SoC");
    }
    g.with_recruit(0, |c| {
        c.run_board_hook(0, |s| s.start_of_turn, 1, "start of turn")
    });
    assert_eq!(hand_count(&g, 0, "TB_BaconShop_Triples_01"), 2);
}

#[test]
fn free_travel_winner_needs_a_combat() {
    let mut g = game(542);
    set_board(&mut g, 0, &["BG30_103"]);
    // 没打过战斗（没有 Start of Combat）的随从不算"survives combat"。
    g.with_recruit(0, |c| {
        c.run_board_hook(0, |s| s.start_of_turn, 1, "start of turn")
    });
    assert_eq!(hand_count(&g, 0, "TB_BaconShop_Triples_01"), 0);
}

#[test]
fn catacomb_crasher_buffs_on_excess_summons() {
    let mut g = game(550);
    set_board(
        &mut g,
        0,
        &[
            "BG30_129", "BG26_800", "BG26_159", "BG26_160", "BG26_148", "BG26_867", "BG26_800",
        ],
    );
    let mut c = combat_ctx(&mut g);
    let e = c.boards[0][0].eid;
    c.summon_card(0, 7, cid("BG26_148"), 1); // 满场：过量召唤
    let m = c.minion(e).unwrap();
    assert_eq!((m.atk, m.max_hp), (6, 12), "+2/+2 permanently");

    let mut g = game(551);
    set_board(
        &mut g,
        0,
        &[
            "BG30_129_G", "BG26_800", "BG26_159", "BG26_160", "BG26_148", "BG26_867", "BG26_800",
        ],
    );
    let mut c = combat_ctx(&mut g);
    let e = c.boards[0][0].eid;
    c.summon_card(0, 7, cid("BG26_148"), 1);
    let m = c.minion(e).unwrap();
    assert_eq!((m.atk, m.max_hp), (12, 24), "golden: +4/+4");
}

#[test]
fn thundering_abomination_excess_clause_is_plus_six() {
    let mut g = game(560);
    set_board(
        &mut g,
        0,
        &[
            "BG30_124", "BG26_800", "BG26_159", "BG26_160", "BG26_148", "BG26_867", "BG26_800",
        ],
    );
    let mut c = combat_ctx(&mut g);
    let e = c.boards[0][0].eid;
    c.summon_card(0, 7, cid("BG34_694"), 1); // 亡灵，满场
    let m = c.minion(e).unwrap();
    assert_eq!((m.atk, m.max_hp), (8, 12), "+6/+6 instead of +2/+2");

    let mut g = game(561);
    set_board(
        &mut g,
        0,
        &[
            "BG30_124_G", "BG26_800", "BG26_159", "BG26_160", "BG26_148", "BG26_867", "BG26_800",
        ],
    );
    let mut c = combat_ctx(&mut g);
    let e = c.boards[0][0].eid;
    c.summon_card(0, 7, cid("BG34_694"), 1);
    let m = c.minion(e).unwrap();
    assert_eq!((m.atk, m.max_hp), (16, 24), "golden: +12/+12");
}

#[test]
fn thundering_abomination_gains_stats_on_undead_summons() {
    let mut g = game(530);
    set_board(&mut g, 0, &["BG30_124"]);
    let mut c = combat_ctx(&mut g);
    let e = c.boards[0][0].eid;
    c.summon_card(0, 1, cid("BG34_694"), 1); // 亡灵
    assert_eq!(
        (
            c.minion(e).unwrap().atk,
            c.minion(e).unwrap().max_hp
        ),
        (4, 8)
    );

    let mut g = game(531);
    set_board(&mut g, 0, &["BG30_124_G"]);
    let mut c = combat_ctx(&mut g);
    let e = c.boards[0][0].eid;
    c.summon_card(0, 1, cid("BG34_694"), 1);
    assert_eq!(
        (
            c.minion(e).unwrap().atk,
            c.minion(e).unwrap().max_hp
        ),
        (8, 16)
    );
}
