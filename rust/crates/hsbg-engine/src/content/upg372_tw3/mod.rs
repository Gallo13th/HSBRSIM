//! 37.2.0 Timewarped 池脚本（`upg372_tw3`）：`upg372_pool_guard` 的剩余缺口。
//!
//! 名单来源：`cargo test --release -p hsbg-engine --test upg372_pool_guard -- --ignored` 的
//! `missing timewarp:` 段，去掉 `upg372_tw`（81 张新 Timewarped，env-372）与 `upg372_tw2`
//! （旧池缺口，data-372）已在做的卡后剩下的 23 张。本文件先实现其中行为可独立实现的 7 张；
//! 其余 16 张在文件末尾逐条列 BLOCKED 原因（不写空脚本，避免把未实现伪装成已实现）。
//!
//! 数据真值：`data/p2_372/cards_372.json`（普通 + 金色两行）；数值按现有 content 风格硬编码 +
//! `me.g()`，金色值已对金色卡面核过。

#![allow(unused_imports)]

use super::*;
use crate::script::{Hook, minion_has};

const SATELLITE: &str = "BG34_Giant_610t"; // 4/4 Magnetic Satellite
const APPRENTICE: &str = "BG33_890t"; // 1/1 Murloc: Battlecry: casts its taught spell
const GOLDRINNS_BLESSING: &str = "BG37_320"; // Tavern spell: your Beasts +1/+1 this game

/// "Tavern spells that give stats"（`p3_batch_b::STAT_SPELLS` 的 37.2 口径，31 张；数据没有
/// tag 4254，沿用上游显式清单，不用文本正则猜）。
const STAT_SPELLS: [&str; 31] = [
    "BG28_168",
    "BG28_169",
    "BG28_503",
    "BG28_520",
    "BG28_825",
    "BG28_838",
    "BG28_845",
    "BG28_886",
    "BG28_888",
    "BG28_897",
    "BG28_966",
    "BG31_880",
    "BG31_881",
    "BG31_886",
    "BG32_337",
    "BG32_815",
    "BG33_811",
    "BG33_812",
    "BG33_813",
    "BG34_272",
    "BG34_444",
    "BG34_990",
    "BG35_912",
    "BG35_922",
    "BG35_951",
    "BG36_246",
    "BG36_301t",
    "BG36_371",
    "BG36_624",
    "BG36_883",
    "EBG_Spell_032",
];

/// "Get `n` random Tavern spells that give stats"（Tier <= 你的酒馆等级）。
fn get_stat_spells(c: &mut Ctx, side: Side, n: usize) {
    let tier = c.tier(side);
    for _ in 0..n {
        if let Some(s) =
            c.random_spell(|d| d.tier <= tier && STAT_SPELLS.contains(&d.id.as_str()))
        {
            c.give_card(side, s);
        }
    }
}

/// Timewarped Magnetron: after you cast 2 Tavern spells, Magnetize a 4/4 Satellite to all your
/// Mechs（金色：每条 Mech 两次）。
fn magnetron(c: &mut Ctx, me: Me) {
    let Some(m) = c.minion_mut(me.eid) else { return };
    m.counter += 1;
    if m.counter < 2 {
        return;
    }
    if let Some(m) = c.minion_mut(me.eid) {
        m.counter = 0;
    }
    let mechs: Vec<EntityId> = c.friendly_where(me.side, |m| m.is(Races::MECH));
    for host in mechs {
        for _ in 0..me.g() {
            let sat = c.new_minion(me.side, cid(SATELLITE));
            crate::recruit::magnetize_onto(c, me.side, host, sat);
        }
    }
}

/// Timewarped Doppelganger: Deathrattle: summon and get a minion from a random opponent's
/// warband（金色：twice）。The warband is the opposing board in this combat; the copies are plain
/// cards (the text doesn't say they keep stats).
fn doppelganger(c: &mut Ctx, me: Me) {
    let foes: Vec<EntityId> = c.boards[1 - me.side]
        .iter()
        .filter(|m| m.alive())
        .map(|m| m.eid)
        .collect();
    for _ in 0..me.g() {
        let Some(&enemy) = c.g.rng.pick(&foes) else {
            break;
        };
        let Some(card) = c.minion(enemy).map(|m| m.card) else {
            break;
        };
        c.summon_card(me.side, me.pos, card, 1);
        c.give_card(me.side, card);
    }
}

/// Timewarped Hologram: after a friendly minion loses Divine Shield, give your minions
/// +3/+3 (+6/+6) permanently.
fn hologram(c: &mut Ctx, me: Me) {
    let k = 3 * me.g();
    for t in c.friendly(me.side) {
        c.buff_perm(me.side, t, k, k);
    }
}

/// Timewarped Raptor: whenever you play a Deathrattle or Rally minion, trigger its
/// Deathrattles and Rallies（金色：twice）。
fn raptor(c: &mut Ctx, me: Me, e: &Event) {
    let Event::CardPlayed { side, eid, .. } = e else {
        return;
    };
    if *side != me.side || *eid == me.eid {
        return;
    }
    let Some(m) = c.minion(*eid) else { return };
    if !(minion_has(m, Hook::Deathrattle) || minion_has(m, Hook::Rally)) {
        return;
    }
    for _ in 0..me.g() {
        c.trigger_deathrattles(me.side, *eid);
        c.trigger_rally(me.side, *eid, 0);
    }
}

/// Timewarped Tidecaller: Activate (1): Discover a Tavern spell and get a 1/1 Murloc to teach
/// that spell（金色：twice）。The taught spell is the Apprentice's counter (`card + 1`), as
/// `content/mod.rs::after_discover` does for Magicfin Relic.
fn teach_newest_apprentice(c: &mut Ctx, side: Side, card: CardId) -> bool {
    let Some(p) = c.owner[side] else { return false };
    let hid = c.g.players[p]
        .hand
        .iter()
        .rev()
        .find(|h| {
            h.item
                .as_minion()
                .is_some_and(|m| m.card == cid(APPRENTICE) && m.counter == 0)
        })
        .map(|h| h.hid);
    let Some(hid) = hid else { return false };
    let Some(m) = c.find_any_mut(hid) else {
        return false;
    };
    m.counter = card.0 as i32 + 1;
    true
}

fn tidecaller(c: &mut Ctx, me: Me) {
    for _ in 0..me.g() {
        give_n(c, me.side, APPRENTICE, 1);
        let tier = c.tier(me.side);
        c.discover_spell(me.side, me.card, 3, |d| d.tier <= tier);
    }
}

pub fn scripts() -> Vec<(&'static str, Script)> {
    vec![
        // Timewarped Goldrinn's Chosen: Deathrattle: cast Goldrinn's Blessing twice
        // (golden: four times). DEPENDENCY: BG37_320 (upg372_spells) is still BLOCKED there;
        // the cast itself is correct and will apply the Beast bonus once that spell exists.
        (
            "BG34_Giant_362",
            Script {
                deathrattle: Some(|c, me| {
                    for _ in 0..2 * me.g() {
                        c.you_cast(me.side, cid(GOLDRINNS_BLESSING), 0, 0, 0);
                    }
                }),
                ..E
            },
        ),
        // Timewarped Stash of the Scribe: at the end of your turn, get 2 (4) random Tavern
        // spells that give stats.
        (
            "BG34_Giant_603",
            Script {
                end_of_turn: Some(|c, me| {
                    get_stat_spells(c, me.side, (2 * me.g()) as usize);
                }),
                ..E
            },
        ),
        // Timewarped Magnetron: after you cast 2 Tavern spells, Magnetize a 4/4 Satellite to all
        // your Mechs. (2 left!)  Golden: twice to each.
        (
            "BG34_Giant_610",
            Script {
                on_event: Some(|c, me, e| {
                    if matches!(
                        e,
                        Event::SpellCast {
                            side,
                            tavern: true,
                            ..
                        } if *side == me.side
                    ) {
                        magnetron(c, me);
                    }
                }),
                listens: ev::SPELL_CAST,
                // "After you cast 2 Tavern spells, Magnetize a 4/4 Satellite to all your Mechs.
                // (2 left!)"
                shown: Some(|_, sh| vec![2, 4, 4, (2 - sh.counter()).max(0)]),
                ..E
            },
        ),
        // Timewarped Doppelganger: Deathrattle: summon and get a minion from a random
        // opponent's warband (golden: twice).
        (
            "BG34_Giant_619",
            Script {
                deathrattle: Some(doppelganger),
                ..E
            },
        ),
        // Timewarped Hologram: Divine Shield. After a friendly minion loses Divine Shield, give
        // your minions +3/+3 (+6/+6) permanently.
        (
            "BG34_Giant_656",
            Script {
                on_event: Some(|c, me, e| {
                    if matches!(e, Event::ShieldLost { side, .. } if *side == me.side) {
                        hologram(c, me);
                    }
                }),
                listens: ev::SHIELD_LOST,
                ..E
            },
        ),
        // Timewarped Raptor: whenever you play a Deathrattle or Rally minion, trigger its
        // Deathrattles and Rallies (golden: twice each).
        (
            "BG37_Giant_500",
            Script {
                on_event: Some(raptor),
                listens: ev::CARD_PLAYED,
                ..E
            },
        ),
        // Timewarped Tidecaller: Activate (1): Discover a Tavern spell and get a 1/1 Murloc to
        // teach that spell (golden: twice).
        (
            "BG37_Giant_805",
            Script {
                activate: Some((1, TargetSpec::None, |c, me, _| tidecaller(c, me))),
                discover_pick: Some(|c, side, _source, item| {
                    if teach_newest_apprentice(c, side, item.card()) {
                        None
                    } else {
                        Some(item)
                    }
                }),
                ..E
            },
        ),
        // ---- BLOCKED（不注册；原因逐条列在这里，供 Lead/后续系统任务）---------------
        // BG34_Giant_008  "Two Tavern spells each turn cost (2) less. (2 left!)"：需要每回合
        //                  Tavern 法术价格规则钩子（spell_price / per-turn 计数），引擎无。
        // BG34_Giant_317  "After this gains stats, also give the stats to the two left-most
        //                  minions in your hand"：`on_stats` 回调没有本次增益的 delta（tw2 也
        //                  标记为 unavailable）；需要 engine 提供 last-stat-gain。
        // BG34_Giant_601  "Start of Combat: Copy all friendly Rallies (except other
        //                  Stoneshells)"：需要把其他随从的 Rally 钩子复制到本随从上，引擎无
        //                  “复制 hook”抽象。
        // BG34_Giant_678  "After you cast a Spellcraft spell from hand on a minion, also cast a
        //                  permanent copy on this"：需要把任意 Spellcraft 法术效果“永久”作用到
        //                  本随从上，无通用 helper。
        // BG34_Giant_825  "Activate (0): Destroy another friendly minion to gain 'Deathrattle:
        //                  Summon that minion' until next turn"：`give_temp_deathrattle` 只接
        //                  卡 id，无法记住被献祭的那只随从；需要 temp-DR 携带实例。
        // BG37_Giant_170  "When you sell this, get a Magnetic Satellite with this minion's Bonus
        //                  Keywords and stats"：on_sell 在随从已移出棋盘后触发（Me 不带
        //                  atk/hp/kw），Sold 事件也只有 atk/hp 无关键字。
        // BG37_Giant_231  AURA "Tavern spells that give stats cost (1) less"：价格规则，需 src。
        // BG37_Giant_233  AURA "Tier 2 以下酒馆随从改为 Bounty"：商店填充替换规则，需 src。
        // BG37_Giant_307  "get a random Chromadrake and trigger its Battlecry"：引擎只能
        //                  trigger 棋盘上随从的 Battlecry（trigger_battlecry_ext 读 minion()），
        //                  无法触发刚入手牌的 Battlecry。
        // BG37_Giant_402  AURA "Battlecry minions in the Tavern cost (1) less"：价格规则，需 src。
        // BG37_Giant_523  AURA "Has +4/+4 for each card you've discarded this game (wherever this
        //                  is)"：随从自身本局 AURA 必须由 engine::bonus_of 按 card id 应用。
        // BG37_Giant_525  "Whenever you discard a minion, gain its Bonus Keywords and stats"：
        //                  `Event::Discarded` 只带 card，不带被弃实例的 stats/keywords。
        // BG37_Giant_910  "Activate (0): Guess which minion is in your next opponent's warband"：
        //                  需要猜测/提交 UI，引擎无该交互。
        // BG34_Treasure_902 / _966  "Discover a minion from your warband last game"：跨局
        //                  warband 数据（上一局）不在 Game 状态里。
    ]
}
