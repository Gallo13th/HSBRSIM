//! 37.2.0.258741 变化卡（50 张）的行为/卡面断言。
//!
//! 数据基线是 `rust/crates/hsbg-engine/data/cards.json` = 37.2.0.258741（data/p2_372 生成）。
//! 每张卡按 37.2 官方卡面锁值：普通卡的数字来自普通卡文本，金色卡的数字来自金色卡自己
//! 的文本（脚本用 `me.g()` 处理）；卡面占位符 `{0}/{1}` 的最终值已写入数据表。
//!
//! 说明：37.2 的 `card_map.json` 里 `changed_cards_impact.entries.old/new` 是**金色**口径，
//! 本文件的依据是 `delta_258741.json` 的 `changed.<id>.text`（普通）+ 数据表普通/金色两行。

mod common;
#[allow(unused_imports)]
use common::*;

use hsbg_engine::content::{BLOOD_GEM, TENTACLE};
use hsbg_engine::event::Event;
use hsbg_engine::state::{Item, Pending, ShopSlot};

// ---------------------------------------------------------------------------- fixtures

/// Tavern Coin: "Gain 1 Gold."（无目标的酒馆法术）
const COIN: &str = "BG28_810";
/// Tavern Dish Banana: "Give a minion +2/+2."
const DISH_BANANA: &str = "BG28_897";
/// Suspicious Prisonguard: 3/3 无种族，无触发（作为安静的靶子/身体）。
const GUARD: &str = "BG36_345";
/// 1/1 Imp（Demon，无文本）。
const IMP: &str = "BG_BRM_006t";
/// 1/1 Beast（无文本；不用带 Rally 的蝙蝠）。
const BEAST: &str = "BG36_200t";
/// 4/4 Magnetic Mech（无文本）。
const MECH: &str = "BG34_Giant_610t";
/// 1/1 Pirate（无文本）。
const PIRATE: &str = "BGS_061t";
/// 1/1 Elemental（无文本）。
const ELEMENTAL: &str = "BG22_HERO_001p_t1et";
/// Repair Job: "Give a minion +4/+8."
const REPAIR_JOB: &str = "BG36_624";

/// 用 `ids` 替换玩家 0 的酒馆（与既有 fixture 一致）。
fn shop(g: &mut Game, ids: &[&str]) {
    g.players[0].shop.clear();
    for id in ids {
        let m = minion(g, 0, id);
        g.players[0]
            .shop
            .push(ShopSlot::new(m.eid, Item::Minion(m)));
    }
}

fn shop_stats(g: &Game) -> Vec<(i32, i32)> {
    g.players[0]
        .shop
        .iter()
        .filter_map(|s| s.item.as_minion())
        .map(|m| (m.atk, m.max_hp))
        .collect()
}

/// 给玩家 0 一张牌并打出（最后一张手牌）。
fn cast(g: &mut Game, id: &str) {
    give(g, 0, id);
    play_last(g, 0);
}

fn hand_count(g: &Game, p: PlayerId, id: &str) -> usize {
    g.players[p]
        .hand
        .iter()
        .filter(|h| h.item.card() == cid(id))
        .count()
}

fn has_kw(g: &Game, p: PlayerId, idx: usize, k: Kw) -> bool {
    g.players[p].board[idx].has(k)
}

/// 玩家 0 执行一次 `script.end_of_turn`（不结束回合、不进战斗）。
fn end_of_turn(g: &mut Game) {
    g.with_recruit(0, |c| {
        c.run_board_hook(0, |s| s.end_of_turn, 1, "end of turn");
    });
}

/// 一张 15/15 的合成金色身体（放上棋盘后手动标金色）。
fn golden_body(g: &mut Game) -> Minion {
    let mut m = minion(g, 0, "BG29_864_Gt"); // 10/10 无文本 token
    m.golden = true;
    m
}

// ------------------------------------------------------------------ numeric-keyword 14

#[test]
fn sanguine_champion_battlecry_and_deathrattle_give_one_one() {
    // "Battlecry and Deathrattle: Your Blood Gems give an extra +1/+1 this game."
    for (card, k) in [("BG23_017", 1), ("BG23_017_G", 2)] {
        let mut g = game(37_201);
        g.players[0].gold = 10;
        give(&mut g, 0, card);
        play_last(&mut g, 0);
        let st = &g.players[0].stats;
        assert_eq!((st.gem_atk, st.gem_hp), (k, k), "{card}");
        // 金色卡面是 +2/+2，不是旧值的 +4/+2。
        assert_eq!(
            db().get(cid(card)).text.contains(&format!("+{k}/+{k}")),
            true,
            "{card} 卡面"
        );
    }
}

#[test]
fn felboar_consumes_after_four_spells() {
    // "After you cast 4 spells, consume a minion in the Tavern to gain its stats. (4 left!)"
    for (felboar, mult) in [("BG28_633", 1), ("BG28_633_G", 2)] {
        let mut g = game(37_202);
        g.players[0].gold = 20;
        set_board(&mut g, 0, &[felboar]);
        shop(&mut g, &[GUARD]);
        let before = stats(&g, 0)[0];
        for i in 1..=3 {
            cast(&mut g, COIN);
            assert_eq!(
                g.players[0].board[0].counter, i,
                "{felboar}: counter after {i} spells"
            );
            assert_eq!(stats(&g, 0)[0], before, "{felboar}: not yet");
            assert_eq!(shop_stats(&g), vec![(3, 3)], "{felboar}: tavern untouched");
        }
        cast(&mut g, COIN);
        assert_eq!(
            stats(&g, 0)[0],
            (before.0 + 3 * mult, before.1 + 3 * mult),
            "{felboar}: 4th spell consumes"
        );
        assert!(shop_stats(&g).is_empty(), "{felboar}: consumed");
        assert_eq!(g.players[0].board[0].counter, 0, "{felboar}: 4 left again");
        // shown: 卡面数字按 37.2 文本 = [4, 4-counter]
        let shown = g.with_recruit(0, |c| {
            let m = c.new_minion(0, cid(felboar));
            let sh = hsbg_engine::script::Shown {
                side: 0,
                card: cid(felboar),
                golden: db().get(cid(felboar)).is_golden(),
                minion: Some(&m),
                data: 0,
            };
            hsbg_engine::script::script(cid(felboar))
                .and_then(|s| s.shown)
                .map(|f| f(c, &sh))
        });
        assert_eq!(shown, Some(vec![4, 4]), "{felboar}: shown");
    }
}

#[test]
fn surfing_sylvar_gives_two_attack_per_repeat() {
    // "At the end of your turn, give adjacent minions +2 Attack. Repeat for each friendly
    // Golden minion."（金色普通各一：+2，金色卡自身算 1 个金色 → 重复 2 次 +4 = +8）
    for (card, per_repeat, repeats) in [("BG32_235", 2, 1), ("BG32_235_G", 4, 2)] {
        let mut g = game(37_203);
        set_board(&mut g, 0, &[GUARD, card, GUARD]);
        let before = stats(&g, 0);
        end_of_turn(&mut g);
        let after = stats(&g, 0);
        assert_eq!(
            after[0],
            (before[0].0 + per_repeat * repeats, before[0].1),
            "{card}: left neighbour"
        );
        assert_eq!(
            after[2],
            (before[2].0 + per_repeat * repeats, before[2].1),
            "{card}: right neighbour"
        );
        assert_eq!(after[1], before[1], "{card}: itself unchanged");
    }
}

#[test]
fn intrepid_botanist_gives_two_attack_or_health() {
    // "Choose One - Your Tavern spells give an extra +2 Attack this game; or +2 Health."
    for (card, k) in [("BG32_237", 2), ("BG32_237_G", 4)] {
        let mut g = game(37_204);
        g.players[0].gold = 10;
        give(&mut g, 0, card);
        play_last(&mut g, 0);
        g.apply(0, Action::Choose(0)).unwrap();
        assert_eq!(g.players[0].stats.spell_atk, k, "{card}: +Attack");
        assert_eq!(g.players[0].stats.spell_hp, 0, "{card}");

        let mut g = game(37_204);
        g.players[0].gold = 10;
        give(&mut g, 0, card);
        play_last(&mut g, 0);
        g.apply(0, Action::Choose(1)).unwrap();
        assert_eq!(g.players[0].stats.spell_atk, 0, "{card}");
        assert_eq!(g.players[0].stats.spell_hp, k, "{card}: +Health");
    }
}

#[test]
fn timewarp_hooktail_three_three_and_nomi_five_five() {
    // Hooktail: "Whenever you cast a Tavern spell, give your minions +3/+3."
    for (hooktail, k) in [("BG34_Giant_015", 3), ("BG34_Giant_015_G", 6)] {
        let mut g = game(37_205);
        g.players[0].gold = 20;
        set_board(&mut g, 0, &[hooktail, GUARD]);
        let before = stats(&g, 0);
        cast(&mut g, COIN);
        let after = stats(&g, 0);
        for i in 0..2 {
            assert_eq!(
                after[i],
                (before[i].0 + k, before[i].1 + k),
                "{hooktail}: minion {i}"
            );
        }
    }
    // Nomi: "After you play an Elemental, give minions in the Tavern +5/+5 this game."
    for (nomi, k) in [("BG34_Giant_032", 5), ("BG34_Giant_032_G", 10)] {
        let mut g = game(37_205);
        g.players[0].gold = 20;
        set_board(&mut g, 0, &[nomi]);
        shop(&mut g, &[GUARD]);
        give(&mut g, 0, ELEMENTAL);
        play_last(&mut g, 0);
        assert_eq!(
            shop_stats(&g),
            vec![(3 + k, 3 + k)],
            "{nomi}: Tavern this game"
        );
    }
}

#[test]
fn timewarp_lubber_spell_aura_is_two_two() {
    // "Your Tavern spells give an extra +2/+2."（金色 +4/+4；引擎的 spell_extra 加成）
    for (lubber, extra) in [("BG34_Giant_066", 2), ("BG34_Giant_066_G", 4)] {
        let mut g = game(37_206);
        g.players[0].gold = 20;
        set_board(&mut g, 0, &[lubber, GUARD]);
        give(&mut g, 0, DISH_BANANA);
        cast_on(&mut g, 0, 1);
        assert_eq!(
            stats(&g, 0)[1],
            (3 + 2 + extra, 3 + 2 + extra),
            "{lubber}: +2/+2 from the spell plus the aura"
        );
    }
}

#[test]
fn timewarp_saurolisk_rewinder_and_hyena_numbers() {
    // Saurolisk: "After you trigger a Deathrattle, gain +4/+3 permanently."
    for (card, gain) in [("BG34_Giant_202", (4, 3)), ("BG34_Giant_202_G", (8, 6))] {
        let mut g = game(37_207);
        set_board(&mut g, 0, &[card, GUARD]);
        let before = stats(&g, 0);
        {
            let mut c = combat_ctx(&mut g);
            c.emit(Event::DeathrattleTriggered { side: 0, eid: 0 });
        }
        let after = stats(&g, 0);
        assert_eq!(
            after[0],
            (before[0].0 + gain.0, before[0].1 + gain.1),
            "{card}"
        );
    }
    // Rewinder: "After your hero takes damage, rewind it and give your Demons +2 Health."
    for (card, k) in [("BG34_Giant_300", 2), ("BG34_Giant_300_G", 4)] {
        let mut g = game(37_207);
        set_board(&mut g, 0, &[card, IMP]);
        let hp = g.players[0].health;
        g.with_recruit(0, |c| c.hero_damage(0, 3));
        assert_eq!(g.players[0].health, hp, "{card}: rewound");
        assert_eq!(stats(&g, 0)[1], (1, 1 + k), "{card}: Demons +Health");
    }
    // Hyena: "Whenever a friendly Beast dies, gain +2/+3 permanently."
    for (card, gain) in [("BG34_Giant_581", (2, 3)), ("BG34_Giant_581_G", (4, 6))] {
        let mut g = game(37_207);
        set_board(&mut g, 0, &[card, BEAST]);
        let before = stats(&g, 0);
        {
            let mut c = combat_ctx(&mut g);
            c.emit(Event::Died {
                side: 0,
                eid: 0,
                card: cid(BEAST),
                races: Races::BEAST,
            });
        }
        let after = stats(&g, 0);
        assert_eq!(
            after[0],
            (before[0].0 + gain.0, before[0].1 + gain.1),
            "{card}"
        );
    }
}

#[test]
fn imp_filtrator_triggers_every_seven_gold() {
    // "After you spend 7 Gold, give minions in the Tavern +3/+3 this game. (7 Gold left!)"
    for (card, k) in [
        ("BG34_PreMadeChamp_013", 3),
        ("BG34_PreMadeChamp_013_G", 6),
    ] {
        let mut g = game(37_208);
        g.players[0].gold = 20;
        set_board(&mut g, 0, &[card]);
        shop(&mut g, &[GUARD]);
        g.with_recruit(0, |c| c.spend_gold(0, 6));
        assert_eq!(g.players[0].board[0].counter, 6, "{card}: 1 Gold left");
        assert_eq!(g.players[0].stats.tavern_atk, 0, "{card}");
        g.with_recruit(0, |c| c.spend_gold(0, 1)); // 7 = 一次
        assert_eq!(g.players[0].stats.tavern_atk, k, "{card}");
        assert_eq!(g.players[0].stats.tavern_hp, k, "{card}");
        assert_eq!(shop_stats(&g), vec![(3 + k, 3 + k)], "{card}");
        assert_eq!(g.players[0].board[0].counter, 0, "{card}: 7 Gold left again");
    }
}

#[test]
fn lurking_leviathan_gives_two_attack_and_improves() {
    // "Whenever you summon a Beast, give it +2 Attack and improve this permanently."
    for (card, first, second) in [("BG35_602", 2, 4), ("BG35_602_G", 4, 8)] {
        let mut g = game(37_209);
        set_board(&mut g, 0, &[card]);
        g.with_recruit(0, |c| {
            c.summon_card(0, 1, cid(BEAST), 1);
        });
        assert_eq!(g.players[0].board[1].atk, 1 + first, "{card}: first Beast");
        g.with_recruit(0, |c| {
            c.summon_card(0, 2, cid(BEAST), 1);
        });
        assert_eq!(
            g.players[0].board[2].atk,
            1 + second,
            "{card}: improved Beast"
        );
    }
}

#[test]
fn devilish_distractor_one_one_and_harbinger_one_one() {
    // Devilish Distractor: "Whenever you cast a spell on this, minions in the Tavern +1/+1."
    for (card, k) in [("BG36_762", 1), ("BG36_762_G", 2)] {
        let mut g = game(37_210);
        g.players[0].gold = 20;
        set_board(&mut g, 0, &[card]);
        shop(&mut g, &[GUARD]);
        give(&mut g, 0, DISH_BANANA);
        cast_on(&mut g, 0, 0);
        assert_eq!(shop_stats(&g), vec![(3 + k, 3 + k)], "{card}");
    }
    // Harbinger Aph'lass: "Whenever you discard a card, give your Deity +1/+1 and improve this."
    for (card, k) in [("BGFYM_005", 1), ("BGFYM_005_G", 2)] {
        let mut g = game(37_210);
        set_board(&mut g, 0, &[card]);
        let (a, h) = {
            let d = g.players[0].deity.clone().expect("fixture has a Deity");
            (d.atk, d.hp)
        };
        let hid = give(&mut g, 0, GUARD);
        g.with_recruit(0, |c| {
            hsbg_engine::recruit::discard_card(c, 0, hid).unwrap();
        });
        let d = g.players[0].deity.clone().unwrap();
        assert_eq!((d.atk, d.hp), (a + k, h + k), "{card}: Deity");
        assert_eq!(g.players[0].board[0].counter, k, "{card}: improved");
    }
}

// ------------------------------------------------------------------------ redesign 34

#[test]
fn stone_age_slab_is_an_activate_for_the_next_buy() {
    // "Activate (0): Give the next minion you buy this turn +20/+20 and double its stats."
    // 金色是 "triple its stats"。
    for (card, mult) in [("BG34_950", 2), ("BG34_950_G", 3)] {
        let mut g = game(37_301);
        g.players[0].gold = 20;
        set_board(&mut g, 0, &[card]);
        // 未激活：买了也不加成。
        shop(&mut g, &[GUARD]);
        g.apply(0, Action::Buy(0)).unwrap();
        let plain = g
            .players[0]
            .hand
            .iter()
            .filter_map(|h| h.item.as_minion())
            .last()
            .map(|m| (m.atk, m.max_hp))
            .unwrap();
        assert_eq!(plain, (3, 3), "{card}: not armed");
        // 激活后买下一个 1/1 Imp：(1+20)*mult。
        shop(&mut g, &[IMP]);
        g.apply(0, Action::Activate(0)).unwrap();
        g.apply(0, Action::Buy(0)).unwrap();
        let armed = g
            .players[0]
            .hand
            .iter()
            .filter_map(|h| h.item.as_minion())
            .last()
            .map(|m| (m.atk, m.max_hp))
            .unwrap();
        assert_eq!(armed, ((1 + 20) * mult, (1 + 20) * mult), "{card}");
    }
}

#[test]
fn timewarp_devourer_and_tipper_are_activates() {
    // Devourer: "Activate (0): Consume another friendly minion to gain its stats and 3 Gold."
    for (card, mult) in [("BG34_Giant_583", 1), ("BG34_Giant_583_G", 2)] {
        let mut g = game(37_302);
        g.players[0].gold = 10;
        set_board(&mut g, 0, &[card, GUARD]);
        let base = (db().get(cid(card)).atk, db().get(cid(card)).hp);
        g.apply(0, Action::Activate(0)).unwrap();
        let Some(Pending::Target { options, .. }) = g.players[0].pending.last().cloned() else {
            panic!("{card}: expected a target")
        };
        assert_eq!(options, vec![g.players[0].board[1].eid], "{card}: another minion");
        g.apply(0, Action::Choose(0)).unwrap();
        assert_eq!(
            stats(&g, 0),
            vec![(base.0 + 3 * mult, base.1 + 3 * mult)],
            "{card}: stats"
        );
        assert_eq!(g.players[0].gold, 10 + 3 * mult, "{card}: Gold");
    }
    // Tipper: "Activate (1): Increase your maximum Gold by 1."
    for (card, k) in [("BG34_Giant_604", 1), ("BG34_Giant_604_G", 2)] {
        let mut g = game(37_302);
        g.players[0].gold = 10;
        set_board(&mut g, 0, &[card]);
        let before = g.players[0].max_gold_bonus;
        g.apply(0, Action::Activate(0)).unwrap();
        assert_eq!(g.players[0].gold, 9, "{card}: pays (1)");
        assert_eq!(g.players[0].max_gold_bonus, before + k, "{card}");
    }
}

#[test]
fn bloodbinder_and_bandit_are_activates() {
    // Bloodbinder: "Activate (0): Get 5 Blood Gems. They also count as Tavern spells."
    for (card, n) in [("BG34_PreMadeChamp_076", 5), ("BG34_PreMadeChamp_076_G", 10)] {
        let mut g = game(37_303);
        g.players[0].gold = 10;
        set_board(&mut g, 0, &[card]);
        g.apply(0, Action::Activate(0)).unwrap();
        assert_eq!(g.players[0].hand.len(), n, "{card}");
        for h in &g.players[0].hand {
            assert!(
                matches!(h.item, Item::Spell { card, data } if card == cid(BLOOD_GEM) && data == 4),
                "{card}: Tavern-spell Blood Gem"
            );
        }
    }
    // Bandit: "Activate (0): Discard a card for this to play 4 Blood Gems on all your minions."
    for (card, k) in [("BG34_PreMadeChamp_078", 4), ("BG34_PreMadeChamp_078_G", 8)] {
        let mut g = game(37_303);
        g.players[0].gold = 10;
        set_board(&mut g, 0, &[card, GUARD]);
        let before = stats(&g, 0);
        let hid = give(&mut g, 0, IMP);
        g.apply(0, Action::Activate(0)).unwrap();
        let Some(Pending::Target { options, .. }) = g.players[0].pending.last().cloned() else {
            panic!("{card}: expected a hand target")
        };
        let i = options.iter().position(|e| *e == hid).expect("hand card");
        g.apply(0, Action::Choose(i)).unwrap();
        assert!(hand_count(&g, 0, IMP) == 0, "{card}: discarded");
        let after = stats(&g, 0);
        for j in 0..2 {
            assert_eq!(
                after[j],
                (before[j].0 + k, before[j].1 + k),
                "{card}: minion {j}"
            );
        }
    }
}

#[test]
fn prismscale_casts_azerite_empowerment_twice_at_end_of_turn() {
    // "At the end of your turn, cast Azerite Empowerment twice."（金色：four times）
    // 一次 Azerite Empowerment = 全体 +2/+2 两次 = +4/+4；普通 2 次 = +8/+8，金色 4 次 = +16/+16。
    for (card, k) in [("BG34_PreMadeChamp_022", 8), ("BG34_PreMadeChamp_022_G", 16)] {
        let mut g = game(37_304);
        set_board(&mut g, 0, &[card, GUARD]);
        let before = stats(&g, 0);
        end_of_turn(&mut g);
        let after = stats(&g, 0);
        for i in 0..2 {
            assert_eq!(
                after[i],
                (before[i].0 + k, before[i].1 + k),
                "{card}: minion {i}"
            );
        }
    }
}

#[test]
fn sindorei_straight_shot_removes_all_bonus_keywords() {
    // "Rally: Remove all Bonus Keywords from the target."（37.2 的 Bonus 集 = Taunt/DS/Windfury/
    // Reborn/Venomous/Resilient，Stealth 不再是 Bonus Keyword）
    let mut g = game(37_305);
    set_board(&mut g, 0, &["BG25_016"]);
    set_board(&mut g, 1, &[GUARD]);
    let mut c = combat_ctx(&mut g);
    let shooter = c.boards[0][0].eid;
    let target = c.boards[1][0].eid;
    for k in Kw::BONUS {
        c.boards[1][0].give(k);
    }
    c.boards[1][0].give(Kw::STEALTH);
    c.boards[1][0].give(Kw::POISONOUS);
    hsbg_engine::combat::run_rally(&mut c, 0, shooter, target);
    let m = c.minion(target).unwrap();
    for k in Kw::BONUS {
        assert!(!m.has(k), "removed {k:?}");
    }
    assert!(m.has(Kw::STEALTH), "Stealth is not a Bonus Keyword in 37.2");
    assert!(m.has(Kw::POISONOUS), "Poisonous is not a Bonus Keyword");
}

#[test]
fn tichondrius_two_two_and_improves_at_end_of_turn() {
    // "After your hero takes damage, give your Demons +2/+2. At the end of your turn, improve this."
    for (card, first, second) in [("BG26_523", 2, 4), ("BG26_523_G", 4, 8)] {
        let mut g = game(37_306);
        set_board(&mut g, 0, &[card, IMP]);
        let before = stats(&g, 0)[1];
        g.with_recruit(0, |c| c.hero_damage(0, 3));
        assert_eq!(
            stats(&g, 0)[1],
            (before.0 + first, before.1 + first),
            "{card}: first"
        );
        end_of_turn(&mut g);
        g.with_recruit(0, |c| c.hero_damage(0, 3));
        assert_eq!(
            stats(&g, 0)[1],
            (before.0 + first + second, before.1 + first + second),
            "{card}: improved"
        );
    }
}

#[test]
fn hackerfin_repeats_per_distinct_bonus_keyword() {
    // "Battlecry: Give your other minions +3/+2. Repeat for each different Bonus Keyword in
    // your warband." — 1 个不同关键词 → 重复 1 次（共 2 次）。
    for (card, a, h) in [("BG31_148", 3, 2), ("BG31_148_G", 6, 4)] {
        let mut g = game(37_307);
        g.players[0].gold = 20;
        set_board(&mut g, 0, &[GUARD]);
        g.players[0].board[0].give(Kw::TAUNT);
        let before = stats(&g, 0)[0];
        give(&mut g, 0, card);
        play_last(&mut g, 0);
        assert_eq!(
            stats(&g, 0)[0],
            (before.0 + 2 * a, before.1 + 2 * h),
            "{card}: one distinct Bonus Keyword repeats once"
        );

        // 无 Bonus Keyword 时只给一次。
        let mut g = game(37_307);
        g.players[0].gold = 20;
        set_board(&mut g, 0, &[GUARD]);
        let before = stats(&g, 0)[0];
        give(&mut g, 0, card);
        play_last(&mut g, 0);
        assert_eq!(
            stats(&g, 0)[0],
            (before.0 + a, before.1 + h),
            "{card}: no keyword, once"
        );
    }
}

#[test]
fn timewarp_nalaa_end_of_turn_and_per_tavern_spell() {
    // "At end of turn, give a friendly minion of each type +3/+3. (Improved by each Tavern
    // spell you've cast this turn!)"
    for (card, k) in [("BG34_Giant_205", 3), ("BG34_Giant_205_G", 6)] {
        let mut g = game(37_308);
        g.players[0].gold = 20;
        set_board(&mut g, 0, &[card, IMP]); // ALL-type + Demon：各拿一次
        let before = stats(&g, 0);
        cast(&mut g, COIN);
        cast(&mut g, COIN); // 本回合 2 个酒馆法术
        assert_eq!(g.players[0].board[0].counter, 2, "{card}: 2 tavern spells");
        end_of_turn(&mut g);
        let after = stats(&g, 0);
        let want = k * (1 + 2);
        assert_eq!(
            after[0],
            (before[0].0 + want, before[0].1 + want),
            "{card}: Nalaa"
        );
        assert_eq!(
            after[1],
            (before[1].0 + want, before[1].1 + want),
            "{card}: Demon"
        );
    }
}

#[test]
fn sensei_casts_repair_job_on_adjacent_mechs() {
    // "At the end of your turn, cast Repair Job on adjacent Mechs."（金色：twice each）
    for (card, k) in [("BG34_Giant_209", 1), ("BG34_Giant_209_G", 2)] {
        let mut g = game(37_309);
        g.players[0].gold = 20;
        set_board(&mut g, 0, &[MECH, card, MECH]);
        let before = stats(&g, 0);
        end_of_turn(&mut g);
        let after = stats(&g, 0);
        // Repair Job = +4/+8，each cast; golden casts twice.
        assert_eq!(
            after[0],
            (before[0].0 + 4 * k, before[0].1 + 8 * k),
            "{card}: left Mech"
        );
        assert_eq!(
            after[2],
            (before[2].0 + 4 * k, before[2].1 + 8 * k),
            "{card}: right Mech"
        );
        assert_eq!(after[1], before[1], "{card}: the Sensei is not a Mech");
    }
}

#[test]
fn painter_buffs_your_minions_and_improves_on_low_tier_cards() {
    // "At the end of your turn, give your minions +1/+1. After you play a card from Tier 3 or
    // below, improve this."
    for (card, first, second) in [("BG34_Giant_319", 1, 2), ("BG34_Giant_319_G", 2, 4)] {
        let mut g = game(37_310);
        g.players[0].gold = 20;
        set_board(&mut g, 0, &[card, GUARD]);
        let before = stats(&g, 0);
        end_of_turn(&mut g);
        let after = stats(&g, 0);
        for i in 0..2 {
            assert_eq!(
                after[i],
                (before[i].0 + first, before[i].1 + first),
                "{card}: first end of turn, minion {i}"
            );
        }
        // 打出一张 Tier 1 牌 → 改进。
        give(&mut g, 0, PIRATE);
        play_last(&mut g, 0);
        g.players[0].gold = 20;
        // 先卖/不管；再结束回合，全体 +second。
        let before = stats(&g, 0);
        end_of_turn(&mut g);
        let after = stats(&g, 0);
        for i in 0..before.len() {
            assert_eq!(
                after[i],
                (before[i].0 + second, before[i].1 + second),
                "{card}: improved, minion {i}"
            );
        }
    }
}

#[test]
fn collector_needs_another_golden_minion() {
    // "Rally: If you control another Golden minion, gain Divine Shield."
    for card in ["BG34_Giant_680", "BG34_Giant_680_G"] {
        // 只有一个金色随从（自身之外）→ 获得圣盾。
        let mut g = game(37_311);
        set_board(&mut g, 0, &[card]);
        let body = golden_body(&mut g);
        g.players[0].board.push(body);
        let eid = g.players[0].board[0].eid;
        let mut c = combat_ctx(&mut g);
        c.trigger_rally(0, eid, 0);
        assert!(
            c.minion(eid).unwrap().has(Kw::DIVINE_SHIELD),
            "{card}: another Golden minion"
        );

        // 没有金色随从（也不含自身）→ 不获得。
        let mut g = game(37_311);
        set_board(&mut g, 0, &[card, GUARD]);
        let eid = g.players[0].board[0].eid;
        let mut c = combat_ctx(&mut g);
        c.trigger_rally(0, eid, 0);
        assert!(
            !c.minion(eid).unwrap().has(Kw::DIVINE_SHIELD),
            "{card}: normal minions only"
        );
    }
}

#[test]
fn hooktusk_buffs_other_pirates_two_two() {
    // "After you Discover a card, give your other Pirates +2/+2. (Improved by Golden minions
    // you played this game!)"
    for (card, base) in [("BG36_344", 2), ("BG36_344_G", 4)] {
        let mut g = game(37_312);
        set_board(&mut g, 0, &[card]);
        let pirate = minion(&mut g, 0, PIRATE);
        g.players[0].board.push(pirate);
        let before = stats(&g, 0);
        g.players[0].stats.golden_played = 0;
        g.with_recruit(0, |c| {
            c.emit(Event::Discovered {
                side: 0,
                card: cid(PIRATE),
                hid: 0,
            });
        });
        let after = stats(&g, 0);
        assert_eq!(after[0], before[0], "{card}: Hooktusk itself is not buffed");
        assert_eq!(
            after[1],
            (before[1].0 + base, before[1].1 + base),
            "{card}: other Pirate"
        );

        // 金色随从 played this game = 1 → 改进 1 步。
        let before = stats(&g, 0);
        g.players[0].stats.golden_played = 1;
        g.with_recruit(0, |c| {
            c.emit(Event::Discovered {
                side: 0,
                card: cid(PIRATE),
                hid: 0,
            });
        });
        let after = stats(&g, 0);
        assert_eq!(
            after[1],
            (before[1].0 + 2 * base, before[1].1 + 2 * base),
            "{card}: improved"
        );
    }
}

#[test]
fn rescue_bot_battlecry_and_deathrattle_get_repair_jobs() {
    // "Taunt Battlecry and Deathrattle: Get a Repair Job."（金色 2 个）
    for (card, n) in [("BG36_854", 1), ("BG36_854_G", 2)] {
        let mut g = game(37_313);
        g.players[0].gold = 20;
        give(&mut g, 0, card);
        play_last(&mut g, 0);
        assert_eq!(hand_count(&g, 0, REPAIR_JOB), n, "{card}: Battlecry");
    }
}

#[test]
fn mukla_gives_tavern_dish_bananas_each_turn() {
    // "At the start of each turn, get 2 Tavern Dish Bananas and give everyone else one."
    let mut g = game(37_314);
    g.set_hero_power(0, 0, cid("TB_BaconShop_HP_038"));
    g.start_turn();
    assert_eq!(hand_count(&g, 0, DISH_BANANA), 2, "the owner gets 2");
    for p in 1..8 {
        assert_eq!(hand_count(&g, p, DISH_BANANA), 1, "player {p} gets one");
    }
}

#[test]
fn zoatroid_and_underrot_spawn_give_one_one_tentacles() {
    // Zoatroid: "When you sell this, get a 1/1 Tentacle."
    for (card, n) in [("BG36_098", 1), ("BG36_098_G", 2)] {
        let mut g = game(37_315);
        g.players[0].gold = 20;
        set_board(&mut g, 0, &[card]);
        g.apply(0, Action::Sell(0)).unwrap();
        assert_eq!(hand_count(&g, 0, TENTACLE), n, "{card}");
        for h in &g.players[0].hand {
            if let Some(m) = h.item.as_minion() {
                assert_eq!((m.atk, m.max_hp), (1, 1), "{card}: 1/1");
                assert!(!m.has(Kw::TAUNT), "{card}: no Taunt on the 1/1");
            }
        }
    }
    // Underrot Spawn: "Deathrattle: Summon a 1/1 Tentacle. Give your minions +1 Attack."
    let mut g = game(37_315);
    set_board(&mut g, 0, &[GUARD, "BG36_116"]);
    let before = stats(&g, 0);
    {
        let mut c = combat_ctx(&mut g);
        let e = c.boards[0][1].eid;
        c.destroy(e);
        c.resolve_deaths();
        let b = &c.boards[0];
        assert_eq!(b.len(), 2, "a Tentacle came back");
        assert_eq!(b[0].atk, before[0].0 + 1, "your minions +1 Attack");
        assert_eq!(db().normal_of(b[1].card), cid(TENTACLE), "1/1 Tentacle");
        assert_eq!((b[1].atk, b[1].max_hp), (2, 1), "1/1 + the +1 Attack");
    }
}

#[test]
fn willbreaker_sells_a_linked_pair_of_tavern_spells() {
    // "When you sell this, get 2 random Tavern spells. When you cast one, discard the other."
    // 普通卖出的两张是关联对（施放一个即弃另一个；引擎的 `play_hand_spell` 负责结算）。
    let mut g = game(37_316);
    g.players[0].tier = 6;
    g.players[0].gold = 20;
    set_board(&mut g, 0, &["BG36_100"]);
    g.apply(0, Action::Sell(0)).unwrap();
    let spells: Vec<_> = g.players[0]
        .hand
        .iter()
        .filter(|h| h.item.as_minion().is_none())
        .collect();
    assert_eq!(spells.len(), 2, "2 random Tavern spells");
    assert_eq!(spells[0].link, spells[1].hid, "linked pair");
    assert_eq!(spells[1].link, spells[0].hid, "linked pair");
    // 金色：4 张一个 linked group（cast 2, discard the others）。
    let mut g = game(37_316);
    g.players[0].tier = 6;
    g.players[0].gold = 20;
    set_board(&mut g, 0, &["BG36_100_G"]);
    g.apply(0, Action::Sell(0)).unwrap();
    let spells: Vec<_> = g.players[0]
        .hand
        .iter()
        .filter(|h| h.item.as_minion().is_none())
        .collect();
    assert_eq!(spells.len(), 4, "4 random Tavern spells");
    let group = spells[0].group;
    assert_ne!(group, 0, "one linked group");
    assert!(spells.iter().all(|h| h.group == group && h.group_left == 2));
}

// --------------------------------------------------------------- text-only / data-only

#[test]
fn text_only_37_2_changes_are_locked() {
    let text = |id: &str| db().get(cid(id)).text.clone();
    // "When you have space" → "Once you have space"（行动者；行为由 when_space 一次结算）
    assert!(text("BG22_HERO_000p_Alt").contains("Once you have space next combat"));
    assert!(text("BG22_HERO_002p").contains("Once you have space each combat"));
    assert!(text("BG22_HERO_003p").contains("Once you have space each combat"));
    assert!(text("BG23_HERO_201p").contains("Once you have space each combat"));
    assert!(text("BG25_HERO_103p").contains("Once you have space, resummon"));
    assert!(text("BG27_556").contains("Once you have space each combat"));
    assert!(text("BG28_603").contains("Once you have space in combat"));
    // "twice its stats" → "double its stats"
    assert!(text("BG31_871").contains("gain its stats"));
    assert!(text("BG31_871_G").contains("gain double its stats"));
    // "by (1)" → "by 1"
    assert_eq!(text("BG34_Giant_082"), "Avenge (4): Increase your maximum Gold by 1.");
    // 卡面加粗/措辞
    assert!(text("BG34_Giant_684").contains("(except Timewarped Mythrax)"));
    assert_eq!(text("BG36_098"), "When you sell this, get a 1/1 Tentacle.");
    assert_eq!(
        text("BG36_100"),
        "When you sell this, get 2 random Tavern spells. When you cast one, discard the other."
    );
    // 字符串里 0/2 Taunt → 1/1
    assert!(text("BG36_116").contains("1/1 Tentacle"));
    assert!(text("BG36_100_G").contains("When you cast two, discard the others"));
    // 只有关键字：Taunt 加入（数据层）
    assert!(db().get(cid("BG36_113")).kw.has(Kw::TAUNT));
    assert!(text("BG36_113").contains("Taunt, Reborn"));
    // 旧卡 "Pirates" → "other Pirates"（脚本另测）
    assert!(text("BG36_344").contains("your other Pirates +2/+2"));
}

#[test]
fn mission_deity_and_rate_data_are_37_2() {
    let text = |id: &str| db().get(cid(id)).text.clone();
    // Mission 转化：数值不变（6 Attack / 35 damage），文本加 Mission:。
    assert!(text("BG35_814").starts_with("Mission:"));
    assert!(text("BG35_814").contains("gain Divine Shield permanently."));
    assert!(text("BG36_763").starts_with("Mission:"));
    assert!(text("BG36_763").contains("(35 left!)"));
    assert!(text("BG36_763_G").contains("get two Golden Touches"));
    // Deity (4)：阈值来自数据（C'Thun / Y'Shaarj = 4）。
    assert_eq!(db().get(cid("BGFYM_000")).deity, 4);
    assert_eq!(db().get(cid("BGFYM_011")).deity, 4);
    assert!(text("BGFYM_000").starts_with("Deity (4)."));
    assert!(text("BGFYM_000_G").contains("give double this minion's stats"));
    assert!(text("BGFYM_011").starts_with("Deity (4)."));
    // Goldrinn 改为本局永久 +5/+5（wherever they are）。脚本侧仍 BLOCKED 于 SYS-RACEBONUS，
    // 这里只锁卡面；见 upg372_changed 汇报。
    assert_eq!(
        text("BGS_018"),
        "Deathrattle: Your Beasts have +5/+5 this game (wherever they are)."
    );
    assert!(text("BGS_018").contains("+5/+5 this game"));
}

#[test]
fn goldrinn_gives_beasts_five_five_for_the_game_wherever_they_are() {
    // "Deathrattle: Your Beasts have +5/+5 this game (wherever they are)."
    let mut g = game(37_318);
    set_board(&mut g, 0, &["BGS_018", BEAST]);
    let hid = give(&mut g, 0, BEAST);
    let beast_before = stats(&g, 0)[1];
    {
        let mut c = combat_ctx(&mut g);
        let gold = c.boards[0][0].eid;
        c.destroy(gold);
        c.resolve_deaths();
    }
    // 战场上的 Beast。
    assert_eq!(
        stats(&g, 0)[1],
        (beast_before.0 + 5, beast_before.1 + 5),
        "warband Beast"
    );
    // 手牌里的 Beast。
    let hand = g.players[0]
        .hand
        .iter()
        .find(|h| h.hid == hid)
        .and_then(|h| h.item.as_minion())
        .unwrap();
    assert_eq!((hand.atk, hand.max_hp), (6, 6), "hand Beast");
    // 之后获得的 Beast 也带加成；非 Beast 没有。
    let future = g.with_recruit(0, |c| c.new_minion(0, cid(BEAST)));
    assert_eq!((future.atk, future.max_hp), (6, 6), "future Beast");
    let non_beast = g.with_recruit(0, |c| c.new_minion(0, cid(GUARD)));
    assert_eq!((non_beast.atk, non_beast.max_hp), (3, 3), "non-Beast");
}

#[test]
fn scarlet_survivor_mission_still_gains_permanent_divine_shield() {
    // "Mission: Once this reaches 6 Attack, gain Divine Shield permanently."
    let mut g = game(37_317);
    set_board(&mut g, 0, &["BG35_814"]);
    assert!(!has_kw(&g, 0, 0, Kw::DIVINE_SHIELD));
    g.with_recruit(0, |c| {
        let e = c.boards[0][0].eid;
        c.buff(e, 3, 0); // 3 → 6 Attack
    });
    assert!(has_kw(&g, 0, 0, Kw::DIVINE_SHIELD));
}

#[test]
fn acidmaw_and_route_data_lock() {
    // 34 张 redesign 里有些只是文本/机制标签变化；把它们的 37.2 卡面一并锁住，避免数据回退。
    let cases = [
        (
            "BG34_Giant_066",
            "The Tavern always offers 1 extra Tavern spell. Your Tavern spells give an extra +2/+2.",
        ),
        ("BG34_Giant_202", "After you trigger a Deathrattle, gain +4/+3 permanently."),
        (
            "BG34_Giant_300",
            "After your hero takes damage, rewind it and give your Demons +2 Health.",
        ),
        (
            "BG34_Giant_581",
            "Whenever a friendly Beast dies, gain +2/+3 permanently.",
        ),
        (
            "BG34_PreMadeChamp_013",
            "After you spend 7 Gold, give minions in the Tavern +3/+3 this game. (7 Gold left!)",
        ),
        (
            "BG35_602",
            "Whenever you summon a Beast, give it +2 Attack and improve this permanently.",
        ),
        (
            "BG36_762",
            "Whenever you cast a spell on this, give minions in the Tavern +1/+1 this game.",
        ),
        (
            "BGFYM_005",
            "Whenever you discard a card, give your Deity +1/+1 and improve this.",
        ),
        (
            "BG34_Giant_205",
            "At end of turn, give a friendly minion of each type +3/+3. (Improved by each Tavern \
             spell you've cast this turn!)",
        ),
        ("BG34_Giant_209", "At the end of your turn, cast Repair Job on adjacent Mechs."),
        (
            "BG34_Giant_305",
            "Avenge (5): Get a Blood Gem. Your Blood Gems give an extra +1/+1 this game.",
        ),
        (
            "BG34_Giant_319",
            "At the end of your turn, give your minions +1/+1. After you play a card from Tier 3 \
             or below, improve this.",
        ),
        (
            "BG36_344",
            "After you Discover a card, give your other Pirates +2/+2. (Improved by Golden \
             minions you played this game!)",
        ),
        (
            "BG34_Giant_680",
            "Also damages adjacent minions. Rally: If you control another Golden minion, gain \
             Divine Shield.",
        ),
        (
            "BG34_Giant_684",
            "Start of Combat: Gain the stats of 3 friendly minions of different types (except \
             Timewarped Mythrax).",
        ),
    ];
    for (id, want) in cases {
        assert_eq!(db().get(cid(id)).text, want, "{id}");
    }
}

