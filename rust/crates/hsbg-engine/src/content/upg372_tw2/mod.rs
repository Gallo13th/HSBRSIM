//! 37.2 Timewarp 卡脚本 B：旧 Timewarped 池缺口（49 张普通 id）。
//!
//! 名单来自 `upg372_pool_guard --ignored` 的 `missing timewarp:`，扣除
//! `runs/upgrade_372/engine/card_map.json::timewarped.cards`（另一 agent 的 81 张）
//! 后剩余的 49 个普通 id。金色由脚本表自动解析普通 id。
//!
//! 写范围仅本目录；不修改其它 content/src/data。

#![allow(unused_imports)]

use super::*;

/// `TAG_SCRIPT_DATA_NUM_i`（1-based）。
fn sdn(card: CardId, i: usize) -> i32 {
    db().get(card).script_data.get(i - 1).copied().unwrap_or(0)
}

/// 从全卡表按条件随机一张（用于 "get a random Dragon / Spellcraft spell"）。
fn random_card(c: &mut Ctx, f: impl Fn(&crate::cards::CardDef) -> bool) -> Option<CardId> {
    let cards: Vec<CardId> = db().iter().filter(|d| f(d)).map(|d| d.cid).collect();
    c.g.rng.pick(&cards).copied()
}

fn give_random_spellcraft(c: &mut Ctx, side: Side) {
    if let Some(s) = random_card(c, |d| d.spellcraft_spell) {
        c.give_card(side, s);
    }
}

fn give_random_tavern_spell(c: &mut Ctx, side: Side) {
    let tier = c.tier(side);
    if let Some(s) = c.random_spell(|d| d.kind == crate::cards::CardKind::TavernSpell && d.tier <= tier) {
        c.give_card(side, s);
    }
}

fn buff_race(c: &mut Ctx, side: Side, race: Races, a: i32, h: i32) {
    for e in c.friendly_where(side, |m| m.is(race)) {
        c.buff(e, a, h);
    }
}

fn spell_210(c: &mut Ctx, me: Me, t: EntityId) {
    let n = c.friendly_where(me.side, |m| m.is(Races::NAGA)).len() as i32;
    let (a, h) = (sdn(me.card, 1) * n, sdn(me.card, 2) * n);
    spell_buff(c, me, t, a, h);
}

fn spell_212(c: &mut Ctx, me: Me, t: EntityId) {
    spell_buff(c, me, t, sdn(me.card, 1), 0);
}

fn spell_324(c: &mut Ctx, me: Me, t: EntityId) {
    let Some(race) = c.find_any(t).map(|m| m.races) else { return };
    if race.is_none() {
        return;
    }
    let Some(p) = c.owner[me.side] else { return };
    let slots: Vec<(usize, u8)> = c.g.players[p]
        .shop
        .iter()
        .enumerate()
        .filter_map(|(i, s)| s.item.as_minion().map(|m| (i, db().get(m.card).tier)))
        .collect();
    for (i, tier) in slots {
        if let Some(card) = c.random_minion(|d| {
            d.kind == crate::cards::CardKind::Minion
                && d.tier == tier
                && d.races.intersects(race)
        }) {
            let m = c.new_minion(me.side, card);
            let slot = crate::state::ShopSlot::new(m.eid, crate::state::Item::Minion(m));
            let old = std::mem::replace(&mut c.g.players[p].shop[i], slot);
            if let crate::state::Item::Minion(oldm) = old.item {
                c.g.pool.return_minion(&oldm);
            }
        }
    }
}

fn spell_deep_blues(c: &mut Ctx, me: Me, t: EntityId) {
    let imp = c.card_data(me.side, me.card).max(0);
    c.buff_temp(t, sdn(me.card, 1) + imp, sdn(me.card, 2) + imp);
    c.set_card_data(me.side, me.card, imp + 2);
}

pub fn scripts() -> Vec<(&'static str, Script)> {
    vec![
        // After you sell a Quilboar, this plays 4 Blood Gems on a random friendly minion.
        (
            "BG34_Giant_002",
            Script {
                on_event: Some(|c, me, e| {
                    if let Event::Sold { side, card, .. } = e
                        && *side == me.side
                        && db().get(*card).races.intersects(Races::QUILBOAR)
                        && let Some(t) = c.random_friendly(me.side, |_| true)
                    {
                        for _ in 0..sdn(me.card, 1).max(0) {
                            c.play_gem_perm(me.side, t);
                        }
                    }
                }),
                listens: ev::SOLD,
                ..E
            },
        ),
        // Deathrattle: Give this minion's maximum stats to another friendly minion.
        (
            "BG34_Giant_010",
            Script {
                deathrattle: Some(|c, me| {
                    let (a, h) = c.deathrattle_stats(me.side, me.eid).unwrap_or((0, 0));
                    for _ in 0..me.g() {
                        if let Some(t) = c.random_friendly(me.side, |m| m.eid != me.eid) {
                            c.buff(t, a, h);
                        }
                    }
                }),
                ..E
            },
        ),
        // At the end of your turn, give adjacent minions +8/+8. Repeat for each friendly Golden.
        (
            "BG34_Giant_021",
            Script {
                end_of_turn: Some(|c, me| {
                    let (a, h) = (sdn(me.card, 1), sdn(me.card, 2));
                    let reps = 1 + c
                        .friendly_where(me.side, |m| m.golden)
                        .len() as i32;
                    for _ in 0..reps {
                        for t in c.neighbors(me.eid) {
                            c.buff(t, a, h);
                        }
                    }
                }),
                ..E
            },
        ),
        // After a friendly minion is Reborn, give your minions +2/+2 permanently.
        (
            "BG34_Giant_024",
            Script {
                on_event: Some(|c, me, e| {
                    if let Event::Reborn { side, .. } = e
                        && *side == me.side
                    {
                        let (a, h) = (sdn(me.card, 1), sdn(me.card, 2));
                        for t in c.friendly(me.side) {
                            c.buff(t, a, h);
                        }
                    }
                }),
                listens: ev::REBORN,
                ..E
            },
        ),
        // Whenever a friendly minion is attacked, give it +8 Attack permanently.
        (
            "BG34_Giant_027",
            Script {
                on_event: Some(|c, me, e| {
                    if let Event::Attacks { defender, .. } = e
                        && c.locate(*defender).is_some_and(|(s, _)| s == me.side)
                    {
                        let a = sdn(me.card, 1);
                        c.buff(*defender, a, 0);
                    }
                }),
                listens: ev::ATTACKS,
                ..E
            },
        ),
        // Taunt/Reborn + Deathrattle: give a friendly Beast +1/+1 and this Deathrattle.
        (
            "BG34_Giant_031",
            Script {
                deathrattle: Some(|c, me| {
                    if let Some(t) = c.random_friendly(me.side, |m| {
                        m.eid != me.eid && m.is(Races::BEAST)
                    }) {
                        c.buff(t, me.g(), me.g());
                        if let Some(m) = c.minion_mut(t) {
                            let card = db().normal_of(me.card);
                            if !m.gained_dr.contains(&card) {
                                m.gained_dr.push(card);
                            }
                        }
                    }
                }),
                ..E
            },
        ),
        // At the end of your turn, give +2 Attack to your minions with less Attack; repeat with Health.
        (
            "BG34_Giant_065",
            Script {
                end_of_turn: Some(|c, me| {
                    let a = sdn(me.card, 1);
                    let Some(m) = c.minion(me.eid) else { return };
                    let (atk, hp) = (m.atk, m.max_hp);
                    let less_atk = c.friendly_where(me.side, |x| x.eid != me.eid && x.atk < atk);
                    for t in less_atk {
                        c.buff(t, a, 0);
                    }
                    let less_hp = c.friendly_where(me.side, |x| x.eid != me.eid && x.max_hp < hp);
                    for t in less_hp {
                        c.buff(t, 0, a);
                    }
                }),
                ..E
            },
        ),
        // Divine Shield Rally: give a different friendly minion Divine Shield permanently.
        (
            "BG34_Giant_068",
            Script {
                rally: Some(|c, me, _| {
                    for _ in 0..me.g() {
                        if let Some(t) = c.random_friendly(me.side, |m| {
                            m.eid != me.eid && !m.kw.has(Kw::DIVINE_SHIELD)
                        }) {
                            c.give_kw(t, Kw::DIVINE_SHIELD);
                        }
                    }
                }),
                ..E
            },
        ),
        // Battlecry and Deathrattle: get a Blood Gem Barrage.
        (
            "BG34_Giant_078",
            Script {
                battlecry: Some(|c, me, _| give_n(c, me.side, "BG34_689", me.g() as usize)),
                deathrattle: Some(|c, me| give_n(c, me.side, "BG34_689", me.g() as usize)),
                ..E
            },
        ),
        // Deathrattle: Give this minion's Blood Gems to 2 different friendly Quilboar.
        (
            "BG34_Giant_104",
            Script {
                deathrattle: Some(|c, me| {
                    let (a, h) = c.gem_stats(me.side);
                    let mut qs = c.friendly_where(me.side, |m| m.eid != me.eid && m.is(Races::QUILBOAR));
                    c.g.rng.shuffle(&mut qs);
                    for _ in 0..me.g() {
                        c.g.rng.shuffle(&mut qs);
                        for t in qs.iter().copied().take(2) {
                            c.play_gem_sized(me.side, t, a, h, true);
                        }
                    }
                }),
                ..E
            },
        ),
        // After you play a Blood Gem on this, cast Blood Gem Barrage.
        (
            "BG34_Giant_105",
            Script {
                on_event: Some(|c, me, e| {
                    if let Event::GemPlayed { side, target } = e
                        && *side == me.side
                        && *target == me.eid
                    {
                        for _ in 0..me.g() {
                            c.you_cast(me.side, cid("BG34_689"), 0, 0, 0);
                        }
                    }
                }),
                listens: ev::GEM_PLAYED,
                ..E
            },
        ),
        // Magnetic: After you Magnetize this to a Mech, make it Golden.
        (
            "BG34_Giant_121",
            Script {
                on_attach: Some(|c, me| {
                    if let Some(m) = c.minion_mut(me.eid)
                        && m.is(Races::MECH)
                        && !m.golden
                    {
                        make_golden(m);
                    }
                }),
                ..E
            },
        ),
        // Spellcraft-only minions: behaviour lives in the linked spell (`spellcraft` field),
        // the engine gives it; the script only marks the minion implemented.
        ("BG34_Giant_210", E),
        ("BG34_Giant_212", E),
        ("BG34_Giant_324", E),
        // Avenge (3): Get a random Spellcraft spell and Tavern spell.
        (
            "BG34_Giant_211",
            Script {
                avenge: Some((
                    3,
                    3,
                    |c, me| {
                        for _ in 0..me.g() {
                            give_random_spellcraft(c, me.side);
                            give_random_tavern_spell(c, me.side);
                        }
                    },
                )),
                ..E
            },
        ),
        // Deathrattle: Get a Spitescale Special.
        (
            "BG34_Giant_304",
            Script {
                deathrattle: Some(|c, me| give_n(c, me.side, "BG28_606", me.g() as usize)),
                ..E
            },
        ),
        // At the end of your turn, give minions in your hand and board +2/+1.
        (
            "BG34_Giant_310",
            Script {
                end_of_turn: Some(|c, me| {
                    let (a, h) = (sdn(me.card, 1), sdn(me.card, 2));
                    for (hid, _, _) in c.hand_minions(me.side) {
                        c.buff(hid, a, h);
                    }
                    for t in c.friendly(me.side) {
                        c.buff(t, a, h);
                    }
                }),
                ..E
            },
        ),
        // After this gains stats, also give the stats to the two left-most minions in your hand.
        // `on_stats` has no delta: the minion's counter stores the last atk*1000+hp snapshot.
        (
            "BG34_Giant_317",
            Script {
                on_create: Some(|m| {
                    m.counter = m.atk.saturating_mul(1000).saturating_add(m.hp);
                }),
                on_stats: Some(|c, me| {
                    let Some(m) = c.minion(me.eid) else { return };
                    let cur = m.atk.saturating_mul(1000).saturating_add(m.hp);
                    let prev = m.counter;
                    if prev <= 0 || cur == prev {
                        if let Some(m) = c.minion_mut(me.eid) {
                            m.counter = cur;
                        }
                        return;
                    }
                    let (da, dh) = (cur / 1000 - prev / 1000, cur % 1000 - prev % 1000);
                    if let Some(m) = c.minion_mut(me.eid) {
                        m.counter = cur;
                    }
                    if da > 0 || dh > 0 {
                        let g = me.g();
                        for (hid, _, _) in c.hand_minions(me.side).into_iter().take(2) {
                            c.buff(hid, da.max(0) * g, dh.max(0) * g);
                        }
                    }
                }),
                ..E
            },
        ),
        // Two Tavern spells each turn cost (2) less. (2 left!) — engine helper
        // `Ctx::arm_spell_discount(side, amount, uses)`; golden uses 4.
        (
            "BG34_Giant_008",
            Script {
                start_of_turn: Some(|c, me| {
                    c.arm_spell_discount(me.side, 2, sdn(me.card, 1));
                    c.add_turn_data(me.side, me.card, 1);
                }),
                on_event: Some(|c, me, e| {
                    if let Event::Played { side, eid, .. } = e
                        && *side == me.side
                        && *eid == me.eid
                    {
                        c.arm_spell_discount(me.side, 2, sdn(me.card, 1));
                        c.add_turn_data(me.side, me.card, 1);
                    }
                }),
                listens: ev::PLAYED,
                shown: Some(|c, sh| {
                    let base = sdn(sh.card, 1);
                    let armed = c.turn_data(sh.side, sh.card) > 0;
                    let uses = c
                        .player_ref(sh.side)
                        .map_or(base, |p| p.stats.spell_discount_uses);
                    // Fresh card (not armed yet this turn) shows its printed countdown.
                    vec![2, if armed { uses } else { base }]
                }),
                ..E
            },
        ),
        // After you Refresh 3 times, get a random Spellcraft spell.
        (
            "BG34_Giant_322",
            Script {
                on_event: Some(|c, me, e| {
                    if let Event::Refreshed { side, auto } = e
                        && *side == me.side
                        && !*auto
                        && c.tick_counter(me.side, me.card, 3)
                    {
                        for _ in 0..me.g() {
                            give_random_spellcraft(c, me.side);
                        }
                    }
                }),
                shown: Some(|c, sh| {
                    let goal = sdn(sh.card, 1);
                    vec![goal, (goal - c.card_data(sh.side, sh.card)).max(0)]
                }),
                listens: ev::REFRESHED,
                ..E
            },
        ),
        // After you cast 2 Spellcraft spells, get a random Tavern spell.
        (
            "BG34_Giant_323",
            Script {
                on_event: Some(|c, me, e| {
                    if let Event::SpellCast { side, card, .. } = e
                        && *side == me.side
                        && db().get(*card).spellcraft_spell
                        && c.tick_counter(me.side, me.card, 2)
                    {
                        for _ in 0..me.g() {
                            give_random_tavern_spell(c, me.side);
                        }
                    }
                }),
                shown: Some(|c, sh| {
                    let goal = sdn(sh.card, 1);
                    vec![goal, (goal - c.card_data(sh.side, sh.card)).max(0)]
                }),
                listens: ev::SPELL_CAST,
                ..E
            },
        ),
        // Deathrattle: Get a copy of the last Tavern spell you cast.
        (
            "BG34_Giant_325",
            Script {
                deathrattle: Some(|c, me| {
                    give_last_tavern_spell(c, me.side, me.g());
                }),
                ..E
            },
        ),
        // Deathrattle: Get a copy of Eyes of the Earth Mother.
        (
            "BG34_Giant_326",
            Script {
                deathrattle: Some(|c, me| give_n(c, me.side, "EBG_Spell_017", me.g() as usize)),
                ..E
            },
        ),
        // After you play a minion with no type, give a friendly minion of each type +6/+6.
        (
            "BG34_Giant_335",
            Script {
                on_event: Some(|c, me, e| {
                    if let Event::Played { side, played, .. } = e
                        && *side == me.side
                        && played.races.is_none()
                    {
                        let (a, h) = (sdn(me.card, 1), sdn(me.card, 2));
                        let races: Vec<Races> = c
                            .friendly(me.side)
                            .into_iter()
                            .filter_map(|x| c.minion(x).map(|m| m.races))
                            .flat_map(|r| r.iter())
                            .collect();
                        let mut seen = Races::NONE;
                        for race in races {
                            if seen.intersects(race) {
                                continue;
                            }
                            seen = seen.union(race);
                            if let Some(t) = c.random_friendly(me.side, |m| m.is(race)) {
                                c.buff(t, a, h);
                            }
                        }
                    }
                }),
                listens: ev::PLAYED,
                ..E
            },
        ),
        // After you play a minion, give minions of its type in the Tavern +4/+4 this game.
        (
            "BG34_Giant_336",
            Script {
                on_event: Some(|c, me, e| {
                    if let Event::Played { side, played, .. } = e
                        && *side == me.side
                    {
                        let (a, h) = (sdn(me.card, 1), sdn(me.card, 2));
                        for race in played.races.iter() {
                            for _ in 0..me.g() {
                                c.bump_player_stat(me.side, |st| {
                                    st.tavern_race.push((race.0, a, h));
                                });
                            }
                        }
                    }
                }),
                listens: ev::PLAYED,
                ..E
            },
        ),
        // After the Tavern is Refreshed, double the Health of its right-most minion.
        (
            "BG34_Giant_361",
            Script {
                on_event: Some(|c, me, e| {
                    if let Event::Refreshed { side, .. } = e
                        && *side == me.side
                        && let Some(t) = c.tavern_minions(me.side).last().copied()
                        && let Some((atk, hp)) = c.find_any(t).map(|m| (m.atk, m.max_hp))
                    {
                        if me.golden {
                            c.buff(t, atk, hp);
                        } else {
                            c.buff(t, 0, hp);
                        }
                    }
                }),
                listens: ev::REFRESHED,
                ..E
            },
        ),
        // Your Battlecries and Deathrattles trigger twice. (Rally double is BLOCKED: no API.)
        (
            "BG34_Giant_376",
            Script {
                flags: flag::EXTRA_BATTLECRY | flag::EXTRA_DEATHRATTLE | flag::EXTRA_RALLY,
                ..E
            },
        ),
        // Rally: Get a random Dragon.
        (
            "BG34_Giant_585",
            Script {
                rally: Some(|c, me, _| {
                    for _ in 0..me.g() {
                        if let Some(d) = c.random_minion(|d| {
                            d.kind == crate::cards::CardKind::Minion
                                && d.races.intersects(Races::DRAGON)
                        }) {
                            c.give_card(me.side, d);
                        }
                    }
                }),
                ..E
            },
        ),
        // Battlecry and Deathrattle: Get a Pointy Arrow.
        (
            "BG34_Giant_588",
            Script {
                battlecry: Some(|c, me, _| give_n(c, me.side, "EBG_Spell_014", me.g() as usize)),
                deathrattle: Some(|c, me| give_n(c, me.side, "EBG_Spell_014", me.g() as usize)),
                ..E
            },
        ),
        // Deathrattle: Give a random friendly minion Windfury, Divine Shield, and Taunt.
        (
            "BG34_Giant_592",
            Script {
                deathrattle: Some(|c, me| {
                    for _ in 0..me.g() {
                        if let Some(t) = c.random_friendly(me.side, |m| m.eid != me.eid) {
                            c.give_kw(t, Kw::WINDFURY);
                            c.give_kw(t, Kw::DIVINE_SHIELD);
                            c.give_kw(t, Kw::TAUNT);
                        }
                    }
                }),
                ..E
            },
        ),
        // At the end of your turn, gain the stats of the 3 highest-Health minions in the Tavern.
        (
            "BG34_Giant_681",
            Script {
                end_of_turn: Some(|c, me| {
                    let n = sdn(me.card, 1).max(0) as usize;
                    let mut stats: Vec<(i32, i32)> = c
                        .tavern_minions(me.side)
                        .into_iter()
                        .filter_map(|e| c.find_any(e).map(|m| (m.atk, m.max_hp)))
                        .collect();
                    stats.sort_by_key(|x| std::cmp::Reverse(x.1));
                    let (mut a, mut h): (i32, i32) = (0, 0);
                    for (x, y) in stats.into_iter().take(n) {
                        a = a.saturating_add(x);
                        h = h.saturating_add(y);
                    }
                    c.buff(me.eid, a, h);
                }),
                ..E
            },
        ),
        // After you cast a spell, give your Beasts +2/+2.
        (
            "BG34_PreMadeChamp_002",
            Script {
                on_event: Some(|c, me, e| {
                    if let Event::SpellCast { side, .. } = e
                        && *side == me.side
                    {
                        let (a, h) = (sdn(me.card, 1), sdn(me.card, 2));
                        buff_race(c, me.side, Races::BEAST, a, h);
                    }
                }),
                listens: ev::SPELL_CAST,
                ..E
            },
        ),
        // At the end of your turn, get a Cloning Conch.
        (
            "BG34_PreMadeChamp_047",
            Script {
                end_of_turn: Some(|c, me| give_n(c, me.side, "BG28_601", me.g() as usize)),
                ..E
            },
        ),
        // After you summon a minion in combat, get a copy of Deep Blues.
        (
            "BG34_PreMadeChamp_056",
            Script {
                on_event: Some(|c, me, e| {
                    if let Event::Summoned { side, .. } = e
                        && *side == me.side
                        && c.combat
                    {
                        give_n(c, me.side, "BG26_502t", me.g() as usize);
                    }
                }),
                listens: ev::SUMMONED,
                ..E
            },
        ),
        // After you play a Naga, give all your Naga +6/+10.
        (
            "BG34_PreMadeChamp_058",
            Script {
                on_event: Some(|c, me, e| {
                    if let Event::Played { side, played, .. } = e
                        && *side == me.side
                        && played.races.intersects(Races::NAGA)
                    {
                        let (a, h) = (sdn(me.card, 1), sdn(me.card, 2));
                        buff_race(c, me.side, Races::NAGA, a, h);
                    }
                }),
                listens: ev::PLAYED,
                ..E
            },
        ),
        // At the end of your turn, give your Beasts +2/+2 and deal 1 damage to them, three times.
        (
            "BG34_PreMadeChamp_090",
            Script {
                end_of_turn: Some(|c, me| {
                    let (a, h) = (sdn(me.card, 1), sdn(me.card, 2));
                    for _ in 0..3 * me.g() {
                        let beasts = c.friendly_where(me.side, |m| m.is(Races::BEAST));
                        for t in &beasts {
                            c.buff(*t, a, h);
                        }
                        for t in beasts {
                            c.damage(me.eid, t, 1);
                        }
                    }
                }),
                ..E
            },
        ),
        // Fill your hand with random Spellcraft spells.
        (
            "BG34_Treasure_950",
            sp(|c, me, _| {
                while c.player_ref(me.side).is_some_and(|p| p.hand.len() < 10) {
                    let Some(s) = random_card(c, |d| d.spellcraft_spell) else { break };
                    if c.give_card(me.side, s).is_none() {
                        break;
                    }
                }
            }),
        ),
        // Venomous. Immune while attacking.
        (
            "BG34_Treasure_990",
            Script {
                innate: Kw::VENOMOUS.union(Kw::IMMUNE_ATTACKING),
                ..E
            },
        ),
        // Also damages adjacent minions. Start of Combat: Double this minion's stats.
        (
            "BG34_Treasure_994",
            Script {
                innate: Kw::CLEAVE,
                start_of_combat: Some(|c, me| {
                    if let Some(m) = c.minion(me.eid) {
                        let (a, h) = (m.atk, m.max_hp);
                        // Normal doubles (+1x); golden triples (+2x).
                        c.buff(me.eid, a * me.g(), h * me.g());
                    }
                }),
                ..E
            },
        ),
        // After you cast a Spellcraft spell from hand on a minion, also cast a permanent copy on
        // this. (Twice per turn.) Event has no "from hand" bit; approximate by skipping self-casts
        // (the copy's target is self) and limiting via turn_data.
        (
            "BG34_Giant_678",
            Script {
                on_event: Some(|c, me, e| {
                    if let Event::SpellCast {
                        side,
                        card,
                        target,
                        data,
                        opt,
                        ..
                    } = e
                        && *side == me.side
                        && db().get(*card).spellcraft_spell
                        && *target != 0
                        && *target != me.eid
                        && c.on_board(me.eid)
                        && c.turn_data(me.side, me.card) < 2
                    {
                        let (card, data, opt) = (*card, *data, *opt);
                        c.add_turn_data(me.side, me.card, 1);
                        for _ in 0..me.g() {
                            c.you_cast(me.side, card, data, me.eid, opt);
                        }
                    }
                }),
                listens: ev::SPELL_CAST,
                ..E
            },
        ),
        // ---- 联动法术（cards-new-a QA：只注册随从会留下空脚本；金色 _Gt 也显式注册）----
        ("BG34_Giant_210t", tsp(TargetSpec::FriendlyOrTavern, spell_210)),
        ("BG34_Giant_210_Gt", tsp(TargetSpec::FriendlyOrTavern, spell_210)),
        ("BG34_Giant_212t", tsp(TargetSpec::FriendlyOrTavern, spell_212)),
        ("BG34_Giant_212_Gt", tsp(TargetSpec::FriendlyOrTavern, spell_212)),
        ("BG34_Giant_324t", tsp(TargetSpec::FriendlyOrTavern, spell_324)),
        ("BG34_Giant_324_Gt", tsp(TargetSpec::FriendlyOrTavern, spell_324)),
        ("BG26_502t", tsp(TargetSpec::FriendlyOrTavern, spell_deep_blues)),
        ("BG26_502_Gt", tsp(TargetSpec::FriendlyOrTavern, spell_deep_blues)),
        // Start of Combat: copy all friendly Rallies (except other Stoneshells).
        (
            "BG34_Giant_601",
            Script {
                start_of_combat: Some(|c, me| {
                    let stoneshell = db().normal_of(me.card);
                    let sources = c.friendly_where(me.side, |m| {
                        m.eid != me.eid && db().normal_of(m.card) != stoneshell
                    });
                    for src in sources {
                        c.copy_rally_from(me.eid, src);
                    }
                }),
                ..E
            },
        ),
        // ---- 以下由 cards-changed 的 tw3 负责（本文件不注册；避免 registry 重复）----
        // BG34_Giant_362 / 603 / 610 / 619 / 656
        // BG34_Treasure_902 / 966
        // 注：317/678 已按 lead 分配回到 tw2 本文件。
    ]
}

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
