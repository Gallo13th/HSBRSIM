//! 37.2.0 新卡脚本：9 张新入池法术 + 5 张 Timewarp Power 法术。
//!
//! 数据真值：`data/p2_372/cards_372.json`。数字一律从 `CardDef::script_data` 读，
//! 不硬编码卡面数值；金色由 `me.g()` 处理（这些 37.2 新法术没有独立金色 id）。
//!
//! 依赖尚未落地的系统、这里只做/暂不做部分：
//! - BG37_311 Dragonstorm：作为 enchant 挂到每条龙上（复用 spells.rs / darkmoon.rs 的
//!   `attached.push(me.card)` 模式），端回合钩子在本卡脚本里。
//! - BG37_320 Goldrinn's Blessing：SYS-RACEBONUS 已落地，用 `Ctx::bump_race_bonus`。
//!
//! 注册：`content/mod.rs` 已调用 `upg372_spells::scripts()`；正常/金色 id 由脚本表按
//! 普通 id 自动解析（见 `script.rs` 的 `normal_of` 约定）。

#![allow(unused_imports)]

use super::*;

fn sp(f: crate::script::FxT) -> Script {
    Script {
        spell: Some(f),
        ..E
    }
}

fn tsp(spec: TargetSpec, f: crate::script::FxT) -> Script {
    Script {
        spell: Some(f),
        spell_target: spec,
        ..E
    }
}

/// `TAG_SCRIPT_DATA_NUM_i`（1-based），缺失按 0。
fn sdn(card: CardId, i: usize) -> i32 {
    db().get(card)
        .script_data
        .get(i - 1)
        .copied()
        .unwrap_or(0)
}

/// 把 `card` 挂到实体 `eid`（板面/手牌/酒馆都行）；同一张不重复挂。
fn attach_once(c: &mut Ctx, eid: EntityId, card: CardId) {
    if eid == 0 {
        return;
    }
    if let Some(m) = c.find_any_mut(eid)
        && !m.attached.contains(&card)
    {
        m.attached.push(card);
    }
}

/// "Cast `n` random Tavern spells (targeting `source` if possible)"。
/// 逻辑与 `content/p3_batch_b.rs::cast_random_tavern_spells` 相同（该函数是私有，
/// 这里按同一口径复制；Choose One 随机模式）。
fn cast_random_tavern_spells(c: &mut Ctx, side: Side, source: EntityId, n: i32) {
    let tier = c.tier(side);
    for _ in 0..n.max(0) {
        if source != 0 && c.find_any(source).is_none() {
            break;
        }
        let Some(s) = c.random_spell(|d| d.tier <= tier) else {
            break;
        };
        let spec = effect_target_spec(s).unwrap_or(TargetSpec::None);
        let target = if spec == TargetSpec::None {
            0
        } else {
            let opts = c.legal_targets(side, spec, source);
            if source != 0 && opts.contains(&source) {
                source
            } else {
                c.g.rng.pick(&opts).copied().unwrap_or(0)
            }
        };
        let choose = script(s).is_some_and(|x| x.choose_one);
        let opt = if choose { c.g.rng.below(2) as u8 } else { 0 };
        c.you_cast(side, s, 0, target, opt);
    }
}

/// "Power of X" Timewarp spell: make the named Hero Power the second one
/// (`Casts When Bought`). 与 `hero_powers.rs::power_of()` 同口径（该函数私有）。
fn power_of() -> Script {
    Script {
        spell: Some(|c, me, _| {
            let text = &db().get(me.card).text;
            let name = text.split('\'').nth(1).unwrap_or_default();
            if let Some(hp) = hero_power_named(name) {
                storm_replaced(c, me.side, 1);
                c.set_hero_power(me.side, 1, hp);
            }
        }),
        flags: flag::CAST_ON_BUY,
        ..E
    }
}

pub fn scripts() -> Vec<(&'static str, Script)> {
    vec![
        // Command the Elements: get all 4 Elemental Invocations.
        (
            "BG37_894",
            sp(|c, me, _| {
                for id in ["BG37_890", "BG37_891", "BG37_892", "BG37_893"] {
                    give_n(c, me.side, id, 1);
                }
            }),
        ),
        // Dragonstorm: give your Dragons "At the end of your turn, gain +2/+2".
        // The spell card itself is the attachment; its `end_of_turn` hook reads script_data.
        (
            "BG37_311",
            Script {
                spell: Some(|c, me, _| {
                    let dragons = c.friendly_where(me.side, |m| m.is(Races::DRAGON));
                    for e in dragons {
                        attach_once(c, e, me.card);
                    }
                }),
                end_of_turn: Some(|c, me| {
                    let a = sdn(me.card, 1);
                    let h = sdn(me.card, 2);
                    let g = me.g();
                    c.buff(me.eid, a * g, h * g);
                }),
                ..E
            },
        ),
        // Invocation of Water: +6/+6; if Elemental, Divine Shield until next turn.
        (
            "BG37_890",
            tsp(TargetSpec::FriendlyOrTavern, |c, me, t| {
                spell_buff(c, me, t, sdn(me.card, 1), sdn(me.card, 2));
                if c.find_any(t).is_some_and(|m| m.is(Races::ELEMENTAL)) {
                    c.give_kw_temp(t, Kw::DIVINE_SHIELD);
                }
            }),
        ),
        // Invocation of Earth: +3/+3; if Elemental, Taunt until next turn.
        (
            "BG37_891",
            tsp(TargetSpec::FriendlyOrTavern, |c, me, t| {
                spell_buff(c, me, t, sdn(me.card, 1), sdn(me.card, 2));
                if c.find_any(t).is_some_and(|m| m.is(Races::ELEMENTAL)) {
                    c.give_kw_temp(t, Kw::TAUNT);
                }
            }),
        ),
        // Invocation of Fire: +4/+4; if Elemental, Reborn until next turn.
        (
            "BG37_892",
            tsp(TargetSpec::FriendlyOrTavern, |c, me, t| {
                spell_buff(c, me, t, sdn(me.card, 1), sdn(me.card, 2));
                if c.find_any(t).is_some_and(|m| m.is(Races::ELEMENTAL)) {
                    c.give_kw_temp(t, Kw::REBORN);
                }
            }),
        ),
        // Invocation of Air: +5/+5; if Elemental, Windfury until next turn.
        (
            "BG37_893",
            tsp(TargetSpec::FriendlyOrTavern, |c, me, t| {
                spell_buff(c, me, t, sdn(me.card, 1), sdn(me.card, 2));
                if c.find_any(t).is_some_and(|m| m.is(Races::ELEMENTAL)) {
                    c.give_kw_temp(t, Kw::WINDFURY);
                }
            }),
        ),
        // Tumultuous Growth: choose a minion; cast 2 random Tavern spells (targeting it if possible).
        (
            "BG37_901",
            tsp(TargetSpec::FriendlyOrTavern, |c, me, t| {
                let n = sdn(me.card, 1);
                cast_random_tavern_spells(c, me.side, t, n);
            }),
        ),
        // Unholy Ritual: give an Undead "Deathrattle: Summon one 1/1 Skeleton." (37.2 server
        // hotfix; the 37.2.0.258741 client text still says two.)
        (
            "BG37_900",
            Script {
                spell: Some(|c, me, t| attach_once(c, t, me.card)),
                spell_target: TargetSpec::AnyRace(Races::UNDEAD),
                deathrattle: Some(|c, me| {
                    summon_n(c, me, SKELETON, 1, me.golden);
                }),
                ..E
            },
        ),
        // Goldrinn's Blessing: your Beasts have +1/+1 this game (wherever they are).
        // SYS-RACEBONUS: PlayerStats::race_bonus applies to current/future Beasts.
        (
            "BG37_320",
            sp(|c, me, _| {
                c.bump_race_bonus(
                    me.side,
                    Races::BEAST,
                    sdn(me.card, 1),
                    sdn(me.card, 2),
                );
            }),
        ),
        // Timewarp "Power of X" spells: make the named Hero Power your second Hero Power.
        ("BG37_HeroPowerSpell_000", power_of()),
        ("BG37_HeroPowerSpell_001", power_of()),
        ("BG37_HeroPowerSpell_003", power_of()),
        ("BG37_HeroPowerSpell_004", power_of()),
        ("BG37_HeroPowerSpell_005", power_of()),
    ]
    // BG37_320 Goldrinn's Blessing: BLOCKED（需要 PlayerStats 的野兽全局 +a/+h 字段；
    // 现有 `beast_atk_aura` 只是单场战斗的 SideState，不是“本局对战、无论在哪”）。
}
