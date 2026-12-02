//! 37.2.0 Timewarped 池脚本 D（`upg372_tw4`）：剩余 6 张 Timewarped 酒馆法术。
//!
//! 名单来源：`upg372_pool_guard` 的 `missing timewarp` 减去 `upg372_tw`（70 随从）、
//! `upg372_tw2`（旧缺口）、`upg372_tw3`（23 张）后剩下的：
//! `BG37_Giant_880/882/885/886/887/889`。数据真值：`data/p2_372/cards_372.json`
//! （Timewarped 法术没有金色形态，`_G` 不存在）。
//!
//! `BG37_Giant_887` Wisdomball："Your Refreshes this turn will occasionally be helpful"
//! 走 engine 的 helpful 系统入口 `content::helpful::arm_helpful_turn`（本回合按 50%/刷新
//! 命中，官方未给概率，沿用 Wondrous 的 50% 口径）。

#![allow(unused_imports)]

use super::*;

// ------------------------------------------------------------------ BG37_Giant_880 Piggy Bank

/// "Gain {0} Gold. (Improves each turn!)"：基础 2 金，每过一回合 +1 金（2, 3, 4, ...）。
///
/// 官方只写 "(Improves each turn!)" 没给公式；沿用同族 "Improves each turn!" 的线性
/// +1/回合口径（Timewarped Sr. Scout 的 Tier 也是 +1/回合），并在测试里锁定
/// turn 1 = 2、turn 3 = 4。
fn piggy_bank_gold(c: &Ctx, card: CardId) -> i32 {
    let base = db()
        .get(card)
        .script_data
        .first()
        .copied()
        .unwrap_or(0)
        .max(0);
    base.saturating_add(c.g.turn.max(1) as i32 - 1)
}

fn piggy_bank(c: &mut Ctx, me: Me, _t: EntityId) {
    c.gain_gold(me.side, piggy_bank_gold(c, me.card));
}

// ------------------------------------------------------- BG37_Giant_882 Telescope / 885 Fuel

/// "Discover a minion of your most common type with a Dark Gift."（Telescope；同 Wallow 的
/// 本族 Discover 口径：池内、可带 Dark Gift、与最常见类型匹配）。
fn telescope(c: &mut Ctx, me: Me, _t: EntityId) {
    let race = c.most_common_race(me.side).unwrap_or(Races::NONE);
    let gifts = window_gifts(c);
    let turn = c.g.turn;
    let cands: Vec<CardId> = c
        .g
        .universe
        .iter()
        .copied()
        .filter(|x| {
            let d = db().get(*x);
            d.is_minion()
                && c.g.pool.get(*x) > 0
                && crate::recruit::gift_discoverable(d, turn)
                && (race.is_none() || d.races.intersects(race))
        })
        .collect();
    let options = gifted_options(c, me.side, &cands, 3, &gifts, race, false);
    if !options.is_empty() {
        c.offer_discover(me.side, me.card, options);
    }
}

/// "Discover two Tier 6 minions with Dark Gifts."（Fuel）
fn fuel(c: &mut Ctx, me: Me, _t: EntityId) {
    for _ in 0..2 {
        super::heroes_special::discover_with_gift(c, me.side, me.card, 6, 6);
    }
}

// ------------------------------------------------- BG37_Giant_886 Rite of Atrocity / 889 Story

/// "Choose a minion to get a plain copy of. Then choose a Dark Gift to give it."：目标的普通
/// 形态做 3 个带不同 Dark Gift 的 Discover 选项 —— 选哪张就是选哪个 Gift，选中的
/// 普通复制会带着 Gift 进手牌（Discover 走正常入手机制，不额外消耗手牌位）。
fn rite_of_atrocity(c: &mut Ctx, me: Me, target: EntityId) {
    let Some(m) = c.find_any(target) else { return };
    let card = db().normal_of(m.card);
    let def = db().get(card);
    let gifts = window_gifts(c);
    let lowest = def.tier;
    // Gift 的权重函数在 gifts.rs 私有；这里按等权挑选 3 个“适配该随从”的 Gift。
    let fit: Vec<(CardId, u64)> = gifts
        .iter()
        .copied()
        .filter(|g| gift_fits(c, me.side, *g, def, lowest))
        .map(|g| (g, 1u64))
        .collect();
    let picks = c.weighted_distinct(fit, 3);
    if picks.is_empty() {
        return;
    }
    let turn = c.g.turn;
    let mut options = Vec::new();
    for g in picks {
        let mut x = c.new_minion(me.side, card);
        x.attached.push(g);
        gift_init(&mut x, g, turn);
        options.push(Item::Minion(x));
    }
    c.offer_discover(me.side, me.card, options);
}

/// "Give a minion every Bonus Keyword."（Story；37.2 的 Bonus Keyword = Kw::BONUS）
fn story(c: &mut Ctx, _me: Me, target: EntityId) {
    if c.find_any(target).is_none() {
        return;
    }
    for k in Kw::BONUS {
        c.give_kw(target, k);
    }
}

pub fn scripts() -> Vec<(&'static str, Script)> {
    vec![
        // Timewarped Piggy Bank: gain 2 Gold, improved each turn (golden: none).
        (
            "BG37_Giant_880",
            Script {
                spell: Some(piggy_bank),
                // "Gain 2 Gold. (Improves each turn!)"
                shown: Some(|c, sh| vec![piggy_bank_gold(c, sh.card)]),
                ..E
            },
        ),
        // Timewarped Telescope: Discover a minion of your most common type with a Dark Gift.
        (
            "BG37_Giant_882",
            Script {
                spell: Some(telescope),
                ..E
            },
        ),
        // Timewarped Fuel: Discover two Tier 6 minions with Dark Gifts.
        (
            "BG37_Giant_885",
            Script {
                spell: Some(fuel),
                ..E
            },
        ),
        // Timewarped Rite of Atrocity: choose a minion, then choose the Dark Gift its plain
        // copy gets.
        (
            "BG37_Giant_886",
            Script {
                spell: Some(rite_of_atrocity),
                spell_target: TargetSpec::Friendly,
                ..E
            },
        ),
        // Timewarped Story: give a minion every Bonus Keyword.
        (
            "BG37_Giant_889",
            Script {
                spell: Some(story),
                spell_target: TargetSpec::Friendly,
                ..E
            },
        ),
        // Timewarped Wisdomball: arm the helpful-Refresh source for the rest of this turn.
        (
            "BG37_Giant_887",
            Script {
                spell: Some(|c, me, _| {
                    super::helpful::arm_helpful_turn(c, me.side);
                }),
                ..E
            },
        ),
    ]
}
