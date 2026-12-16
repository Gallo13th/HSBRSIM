//! 37.2.0 新卡脚本：Timewarped Tavern 第一批（`upg372_tw`）。
//!
//! 只放 `runs/upgrade_372/engine/card_map.json::timewarped.cards` 里本批的脚本；由
//! Lead 统一注册。每张卡对应 `tests/upg372_tw.rs` 里的至少一条真实引擎路径用例。

#![allow(unused_imports)]

use super::*;

const BANANA: &str = "BG28_897";
const PLANT: &str = "BG_UNG_999t2t1";
const DRAGONSTORM: &str = "BG37_311";
const CORRUPTED_COIN: &str = "BG36_303";
const COMMAND_ELEMENTS: &str = "BG37_894";

fn give_n_of(c: &mut Ctx, me: Me, card: &str) {
    give_n(c, me.side, card, me.g() as usize);
}

/// Prophet of the Boar: get a Blood Gem and play `n` on this.
fn prophet_gem(c: &mut Ctx, me: Me) {
    give_n(c, me.side, BLOOD_GEM, me.g() as usize);
    gems_on(c, me.side, me.eid, me.g());
}

/// Flat Tusk: this plays `g` Blood Gem(s) on all your Quilboar.
fn flat_tusk(c: &mut Ctx, me: Me) {
    let q: Vec<EntityId> = c.friendly_where(me.side, |m| m.is(Races::QUILBOAR));
    for t in q {
        gems_on(c, me.side, t, me.g());
    }
}

/// Gem Smuggler: this plays 2 (golden 4) Blood Gems on all your other minions.
fn gem_smuggler(c: &mut Ctx, me: Me) {
    let n = 2 * me.g();
    let others: Vec<EntityId> = c
        .friendly(me.side)
        .into_iter()
        .filter(|e| *e != me.eid)
        .collect();
    for t in others {
        gems_on(c, me.side, t, n);
    }
}

/// Bubblebot: neighbours get Divine Shield; neighbours that already have it take 2 (golden 3)
/// extra hits.
fn bubblebot(c: &mut Ctx, me: Me) {
    let extra = if me.golden { 3 } else { 2 };
    for n in c.neighbors(me.eid) {
        let shielded = c
            .minion(n)
            .is_some_and(|m| m.alive() && m.has(Kw::DIVINE_SHIELD));
        if shielded {
            if let Some(m) = c.minion_mut(n) {
                m.shield_max = m.shield_max.saturating_add(extra);
                m.shield_hits = m.shield_hits.saturating_add(extra);
            }
        } else {
            c.give_kw(n, Kw::DIVINE_SHIELD);
        }
    }
}

fn assistant(c: &mut Ctx, me: Me) {
    c.add_fodder(me.side, me.g() as u8, 3);
}

fn avalanche(c: &mut Ctx, me: Me, t: EntityId) {
    if t == 0 {
        return;
    }
    let Some((s, i)) = c.locate(t) else { return };
    if s != me.side {
        return;
    }
    let Some(m) = c.boards[s].get(i).cloned() else {
        return;
    };
    let (a, h, kw) = (m.atk, m.hp, m.bonus_kw);
    c.sell_minion(s, i);
    let k = me.g();
    c.buff(me.eid, a * k, h * k);
    for x in Kw::BONUS {
        if kw.has(x) {
            c.give_kw(me.eid, x);
        }
    }
}

fn clan_trainer(c: &mut Ctx, me: Me) {
    let mut v: Vec<(EntityId, i32, i32)> = c
        .friendly(me.side)
        .into_iter()
        .filter_map(|e| c.minion(e).map(|m| (e, m.atk, m.hp)))
        .collect();
    v.sort_by_key(|(_, a, _)| *a);
    let f = if me.golden { 3 } else { 2 };
    for (e, a, h) in v.into_iter().take(2) {
        c.buff(e, a * (f - 1), h * (f - 1));
    }
}

fn timewarp_discover(c: &mut Ctx, me: Me, major: bool, cost: i32, minions_only: bool) {
    for _ in 0..me.g() {
        let cands = super::timewarp::discover_cards(c, me.side, major, cost, 3, minions_only);
        if cands.is_empty() {
            break;
        }
        let options: Vec<Item> = cands
            .into_iter()
            .map(|x| {
                if db().get(x).is_minion() {
                    Item::Minion(c.new_minion(me.side, x))
                } else {
                    Item::spell(x)
                }
            })
            .collect();
        c.offer_discover(me.side, me.card, options);
    }
}

fn endurer(c: &mut Ctx, me: Me, e: &Event) {
    let Event::GemPlayed { side, target } = e else {
        return;
    };
    if *side != me.side {
        return;
    }
    let limit = 3 * me.g();
    if c.minion(me.eid).is_none_or(|m| m.counter >= limit) {
        return;
    }
    c.counter_perm(me.side, me.eid, 1);
    c.give_kw_temp(*target, Kw::RESILIENT);
}

fn voidpriest(c: &mut Ctx, me: Me, e: &Event) {
    let Event::Discarded { side, card, .. } = e else {
        return;
    };
    if *side != me.side {
        return;
    }
    let limit = 3 * me.g();
    if c.minion(me.eid).is_none_or(|m| m.counter >= limit) {
        return;
    }
    c.counter_perm(me.side, me.eid, 1);
    c.give_card(me.side, *card);
}

fn replicator(c: &mut Ctx, me: Me) {
    let Some(p) = c.owner[me.side] else { return };
    let n = 2 * me.g() as usize;
    let hids: Vec<EntityId> = c.g.players[p]
        .hand
        .iter()
        .rev()
        .take(n)
        .map(|h| h.hid)
        .collect();
    let mut discarded = 0;
    for hid in hids {
        if crate::recruit::discard_card(c, me.side, hid).is_some() {
            discarded += 1;
        }
    }
    if discarded > 0 {
        let card = if me.golden {
            cid("BG37_515_G")
        } else {
            cid("BG37_515")
        };
        let m = c.new_minion(me.side, card);
        c.summon(me.side, me.pos, m);
    }
}

fn sergeant(c: &mut Ctx, me: Me) {
    let n = c.minion(me.eid).map_or(0, |m| m.counter);
    let h = 3 * me.g() * (1 + n);
    let others: Vec<EntityId> = c
        .friendly(me.side)
        .into_iter()
        .filter(|e| *e != me.eid)
        .collect();
    for t in others {
        c.buff(t, 0, h);
    }
}

fn sergeant_stats(c: &mut Ctx, me: Me) {
    if let Some(m) = c.minion_mut(me.eid) {
        if m.atk > m.peak_atk {
            m.counter += 1;
            m.peak_atk = m.atk;
        }
    }
}

fn sanctifier(c: &mut Ctx, me: Me) {
    let shields = c
        .friendly_where(me.side, |m| m.alive() && m.has(Kw::DIVINE_SHIELD))
        .len() as i32;
    for _ in 0..(1 + shields) * me.g() {
        c.you_cast(me.side, cid("BG33_817"), 0, 0, 0);
    }
}

fn sabercat(c: &mut Ctx, me: Me, e: &Event) {
    let Event::Died { side, card, .. } = e else {
        return;
    };
    if *side != me.side || !db().get(*card).mech.has(Mech::DEATHRATTLE) {
        return;
    }
    if let Some(p) = c.player(me.side) {
        p.stats.spell_atk = p.stats.spell_atk.saturating_add(me.g());
    }
}

fn tour_group(c: &mut Ctx, me: Me, e: &Event) {
    let Event::CardPlayed { side, card, .. } = e else {
        return;
    };
    if *side != me.side {
        return;
    }
    let tier = db().get(*card).tier;
    let k = 2 * me.g();
    let targets: Vec<EntityId> = c
        .friendly_where(me.side, |m| m.alive() && m.tier >= tier)
        .into_iter()
        .collect();
    for t in targets {
        c.buff(t, k, k);
    }
}

fn kthir(c: &mut Ctx, me: Me) {
    let Some(p) = c.owner[me.side] else { return };
    let hids: Vec<EntityId> = c.g.players[p].hand.iter().map(|h| h.hid).collect();
    let mut n = 0;
    for hid in hids {
        if crate::recruit::discard_card(c, me.side, hid).is_some() {
            n += 1;
        }
    }
    let k = 5 * me.g() * n;
    let targets: Vec<EntityId> = c.friendly(me.side);
    for t in targets {
        c.buff(t, k, k);
    }
}

fn spawn_nzoth(c: &mut Ctx, me: Me) {
    let Some((a, h)) = c.deathrattle_stats(me.side, me.eid) else {
        return;
    };
    let k = me.g();
    buff_deity(c, me.side, a * k, h * k);
}

fn offer_matching(
    c: &mut Ctx,
    me: Me,
    n: usize,
    golden: bool,
    pred: impl Fn(&crate::cards::CardDef) -> bool,
) {
    let cands: Vec<(CardId, u64)> =
        c.g.universe
            .iter()
            .copied()
            .filter(|x| pred(db().get(*x)))
            .map(|x| (x, c.g.pool.get(x) as u64))
            .collect();
    let options: Vec<Item> = c
        .weighted_distinct(cands, n)
        .into_iter()
        .map(|x| {
            let card = if golden { db().golden_of(x) } else { x };
            Item::Minion(c.new_minion(me.side, card))
        })
        .collect();
    if !options.is_empty() {
        c.offer_discover(me.side, me.card, options);
    }
}

const INVOCATIONS: [&str; 4] = [
    "BG22_HERO_001p_t1_s",
    "BG22_HERO_001p_t2_s",
    "BG22_HERO_001p_t3_s",
    "BG22_HERO_001p_t4_s",
];

fn outpourer(c: &mut Ctx, me: Me, e: &Event) {
    let Event::Played { side, eid, played } = e else {
        return;
    };
    if *side != me.side || !played.races.intersects(Races::ELEMENTAL) {
        return;
    }
    let Some(&spell) = c.g.rng.pick(&INVOCATIONS) else {
        return;
    };
    c.you_cast(me.side, cid(spell), 0, *eid, 0);
}

fn picky_eater(c: &mut Ctx, me: Me, t: EntityId) {
    if t == 0 {
        return;
    }
    let Some(kw) = c.consume(me.side, me.eid, t, me.g()) else {
        return;
    };
    for k in Kw::BONUS {
        if kw.has(k) {
            c.give_kw(me.eid, k);
        }
    }
}

fn scrapsmith(c: &mut Ctx, me: Me) {
    const GEMS: [&str; 3] = ["BG20_GEM_Taunt", "BG20_GEM_DivineShield", "BG20_GEM_Reborn"];
    for _ in 0..me.g() {
        if let Some(&g) = c.g.rng.pick(&GEMS) {
            c.give_card(me.side, cid(g));
        }
    }
}

fn rylak(c: &mut Ctx, me: Me) {
    for n in c.neighbors(me.eid) {
        for _ in 0..me.g() {
            c.trigger_battlecry_ext(me.side, n);
        }
    }
}

fn soldier(c: &mut Ctx, me: Me) {
    let Some((atk, hp, pak, php)) = c
        .minion(me.eid)
        .map(|m| (m.atk, m.hp, m.peak_atk, m.peak_hp))
    else {
        return;
    };
    let (da, dh) = (atk - pak, hp - php);
    if da != 0 || dh != 0 {
        if let Some(m) = c.minion_mut(me.eid) {
            m.peak_atk = atk;
            m.peak_hp = hp;
        }
        let k = me.g();
        buff_deity(c, me.side, da * k, dh * k);
    }
}

fn mecherel(c: &mut Ctx, me: Me, e: &Event) {
    let Event::ShieldLost { side, eid, .. } = e else {
        return;
    };
    if *side == me.side
        && *eid != me.eid
        && c.minion(me.eid).is_some_and(|m| !m.has(Kw::DIVINE_SHIELD))
    {
        c.give_kw(me.eid, Kw::DIVINE_SHIELD);
    }
}

fn nightmare(c: &mut Ctx, me: Me) {
    let target = c
        .friendly_where(me.side, |m| {
            m.alive() && m.eid != me.eid && m.is(Races::UNDEAD)
        })
        .into_iter()
        .next();
    let Some(t) = target else { return };
    let dr = if me.golden {
        cid("BG37_Giant_822_G")
    } else {
        cid("BG37_Giant_822")
    };
    if let Some(m) = c.minion_mut(t) {
        m.gained_dr.push(dr);
    }
}

fn phalanx(c: &mut Ctx, me: Me) {
    let n = c.minion(me.eid).map_or(0, |m| m.counter);
    let k = 2 * me.g() * (1 + n);
    let mut types = Vec::new();
    for m in c.boards[me.side].iter().filter(|m| m.alive()) {
        for t in [
            Races::BEAST,
            Races::DEMON,
            Races::DRAGON,
            Races::ELEMENTAL,
            Races::MECH,
            Races::MURLOC,
            Races::NAGA,
            Races::PIRATE,
            Races::QUILBOAR,
            Races::UNDEAD,
            Races::ABERRATION,
        ] {
            if m.races.intersects(t) && !types.contains(&t) {
                types.push(t);
            }
        }
    }
    let mut used = Vec::new();
    for t in types {
        let pick = c
            .friendly_where(me.side, |m| m.alive() && m.is(t) && !used.contains(&m.eid))
            .into_iter()
            .next();
        if let Some(e) = pick {
            used.push(e);
            c.buff(e, k, k);
        }
    }
}

fn phalanx_play(c: &mut Ctx, me: Me, e: &Event) {
    if let Event::Played { side, played, .. } = e
        && *side == me.side
        && played.races.is_none()
        && let Some(m) = c.minion_mut(me.eid)
    {
        m.counter += 1;
    }
}

fn amalgam(c: &mut Ctx, me: Me, t: EntityId) {
    if t == 0 {
        return;
    }
    let Some(races) = c.minion(t).map(|m| m.races) else {
        return;
    };
    let race = target_type(c, races);
    for _ in 0..me.g() {
        offer_matching(c, me, 3, false, |d| {
            d.is_minion() && d.races.intersects(race)
        });
    }
}

fn rot(c: &mut Ctx, me: Me, e: &Event) {
    let Event::SpellCast { side, target, .. } = e else {
        return;
    };
    if *side != me.side || *target != me.eid {
        return;
    }
    if c.minion(me.eid).is_none_or(|m| m.counter >= 2) {
        return;
    }
    c.counter_perm(me.side, me.eid, 1);
    for _ in 0..me.g() {
        c.give_card(me.side, cid("BG36_305"));
    }
}

fn reflector(c: &mut Ctx, me: Me, e: &Event) {
    let Event::SpellCast {
        side,
        card,
        target,
        tavern: true,
        data,
        opt,
    } = e
    else {
        return;
    };
    if *side != me.side {
        return;
    }
    let Some((s, i)) = c.locate(*target) else {
        return;
    };
    if s != me.side || i == 0 {
        return;
    }
    let left = c.boards[s][i - 1].eid;
    for _ in 0..me.g() {
        c.you_cast(me.side, *card, *data, left, *opt);
    }
}

fn sr_tier(turn: u32) -> u8 {
    2 + turn.saturating_sub(1).min(4) as u8
}

fn shown_mission_left(c: &Ctx, sh: &crate::script::Shown, goal: i32) -> i32 {
    sh.minion
        .map_or(goal, |m| (c.mission_goal_of(m.card) - m.mission_progress).max(0))
}

fn sr_scout(c: &mut Ctx, me: Me) {
    let tier = sr_tier(c.g.turn);
    for _ in 0..me.g() {
        super::heroes_special::discover_with_gift(c, me.side, me.card, tier, tier);
    }
}

fn wallow(c: &mut Ctx, me: Me) {
    let race = c.most_common_race(me.side).unwrap_or(Races::NONE);
    let gifts = super::window_gifts(c);
    let cands: Vec<CardId> =
        c.g.universe
            .iter()
            .copied()
            .filter(|x| {
                let d = db().get(*x);
                d.is_minion() && d.tier >= 4 && d.races.intersects(race)
            })
            .collect();
    for _ in 0..me.g() {
        let options = super::gifted_options(c, me.side, &cands, 3, &gifts, race, false);
        c.offer_discover(me.side, me.card, options);
    }
}

fn cutlassier(c: &mut Ctx, me: Me, e: &Event) {
    let Event::CardAdded { side, .. } = e else {
        return;
    };
    if *side != me.side {
        return;
    }
    if c.mission_advance(me.eid, 1) {
        if let Some(p) = c.player(me.side) {
            p.stats.spell_atk = p.stats.spell_atk.saturating_add(5 * me.g());
            p.stats.spell_hp = p.stats.spell_hp.saturating_add(5 * me.g());
        }
    }
}

fn muscle(c: &mut Ctx, me: Me, e: &Event) {
    let Event::Magnetized { side, host, card } = e else {
        return;
    };
    if *side != me.side || *host != me.eid || !db().get(*card).races.intersects(Races::MECH) {
        return;
    }
    if c.mission_advance(me.eid, 1) {
        let Some((a, h)) = c.minion(me.eid).map(|m| (m.atk, m.hp)) else {
            return;
        };
        let f = if me.golden { 3 } else { 2 };
        c.buff(me.eid, a * (f - 1), h * (f - 1));
    }
}

fn willbreaker(c: &mut Ctx, me: Me) {
    let tier = c.tier(me.side);
    let n = 3 * me.g() as usize;
    let cards: Vec<CardId> = (0..n)
        .filter_map(|_| c.random_spell(|d| d.tier <= tier))
        .collect();
    crate::recruit::give_linked_group(c, me.side, &cards, me.g() as u8);
}

fn hardlight(c: &mut Ctx, me: Me, e: &Event) {
    let Event::ShieldLost { side, amount, .. } = e else {
        return;
    };
    if *side == me.side {
        c.buff(me.eid, amount * me.g(), 0);
    }
}

fn tumor(c: &mut Ctx, me: Me, e: &Event) {
    let Event::Discarded {
        side,
        card,
        atk,
        hp,
        kw,
    } = e
    else {
        return;
    };
    if *side != me.side || !db().get(*card).is_minion() {
        return;
    }
    c.buff(me.eid, atk * me.g(), hp * me.g());
    for k in Kw::BONUS {
        if kw.has(k) {
            c.give_kw(me.eid, k);
        }
    }
}


fn duke_aura(st: &crate::state::PlayerStats, m: &Minion) -> (i32, i32) {
    let k = 4 * if m.golden { 2 } else { 1 } * st.cards_discarded;
    (k, k)
}

fn looter(c: &mut Ctx, me: Me) {
    let Some(p) = c.owner[me.side] else { return };
    let limit = if me.golden { 3 } else { 2 };
    let bounties = ["BG33_811", "BG33_812", "BG33_813", "BG33_814", "BG33_815"];
    let mut picks = Vec::new();
    for slot in &c.g.players[p].shop {
        let Item::Minion(m) = &slot.item else {
            continue;
        };
        if db().get(m.card).tier <= limit {
            let i = c.g.rng.below(bounties.len());
            picks.push((slot.sid, bounties[i]));
        }
    }
    for (sid, id) in picks {
        if let Some(slot) = c.g.players[p].shop.iter_mut().find(|s| s.sid == sid) {
            // The minion it replaces goes back to the pool.
            if let Item::Minion(m) = std::mem::replace(&mut slot.item, Item::spell(cid(id))) {
                c.g.pool.return_minion(&m);
            }
            slot.price = Some(2);
        }
    }
}

fn graverobber(c: &mut Ctx, me: Me, t: EntityId) {
    let Some((s, i)) = c.locate(t) else { return };
    if s != me.side || t == me.eid {
        return;
    }
    let m = c.boards[s][i].clone();
    c.destroy(t);
    c.resolve_deaths();
    c.give_temp_summon_deathrattle(
        me.eid,
        m.card,
        me.g() as u8,
        m.atk,
        m.hp,
        m.kw,
    );
}


fn traverser(c: &mut Ctx, me: Me) {
    for _ in 0..me.g() {
        let Some(&id) = c.g.rng.pick(&CHROMADRAKES) else {
            break;
        };
        c.trigger_battlecry_of_card(me.side, cid(id));
    }
}

pub fn scripts() -> Vec<(&'static str, Script)> {
    vec![
        // Timewarped Breakout: Battlecry, Deathrattle and Rally: get a Lockbox, or open yours
        // 1 (2) turn(s) sooner.
        (
            "BG37_Giant_230",
            Script {
                battlecry: Some(|c, me, _| lockbox_or_hasten(c, me.side, me.g())),
                deathrattle: Some(|c, me| lockbox_or_hasten(c, me.side, me.g())),
                rally: Some(|c, me, _| lockbox_or_hasten(c, me.side, me.g())),
                ..E
            },
        ),
        // Timewarped Fruit Vendor: Activate (0): get 3 (6) Tavern Dish Bananas.
        (
            "BG37_Giant_301",
            Script {
                activate: Some((0, TargetSpec::None, |c, me, _| {
                    give_n(c, me.side, BANANA, 3 * me.g() as usize)
                })),
                ..E
            },
        ),
        // Timewarped Prophet of the Boar: after you play a Quilboar, get a Blood Gem and play
        // another on this (golden: 2 and 2 more).
        (
            "BG37_Giant_815",
            Script {
                on_event: Some(|c, me, e| {
                    if let Event::Played { side, played, .. } = e
                        && *side == me.side
                        && played.races.intersects(Races::QUILBOAR)
                    {
                        prophet_gem(c, me);
                    }
                }),
                listens: ev::PLAYED,
                ..E
            },
        ),
        // Timewarped Amalgadon: Deathrattle: summon two (four) 1/1 Plants.
        (
            "BG37_Giant_900",
            Script {
                deathrattle: Some(|c, me| summon_n(c, me, PLANT, 2 * me.g() as usize, false)),
                ..E
            },
        ),
        // Timewarped Ball of Minions: Activate (3): give a different friendly minion this
        // minion's stats (golden: double).
        (
            "BG37_Giant_901",
            Script {
                activate: Some((3, TargetSpec::FriendlyOther, |c, me, t| {
                    if t == 0 {
                        return;
                    }
                    let Some((a, h)) = c.minion(me.eid).map(|m| (m.atk, m.hp)) else {
                        return;
                    };
                    let k = me.g();
                    c.buff(t, a * k, h * k);
                })),
                ..E
            },
        ),
        // Timewarped Bronze Gatekeeper: Magnetic, Resilient (keywords only).
        ("BG37_Giant_532", E),
        // Timewarped Converter: Deathrattle: Deity +4/+4 (+8/+8), improved by each discarded card.
        (
            "BG37_Giant_528",
            Script {
                deathrattle: Some(|c, me| {
                    let n = c.player_ref(me.side).map_or(0, |p| p.stats.cards_discarded);
                    let k = me.g() * (1 + n);
                    buff_deity(c, me.side, 4 * k, 4 * k);
                }),
                shown: Some(|c, sh| {
                    let n = c.player_ref(sh.side).map_or(0, |p| p.stats.cards_discarded);
                    let k = sh.g() * (1 + n);
                    vec![4 * k, 4 * k]
                }),
                ..E
            },
        ),
        // Timewarped Eye of Go'rath: Start of Combat: gain the stats (golden: double) of your Deity.
        (
            "BG37_Giant_534",
            Script {
                start_of_combat: Some(|c, me| {
                    let Some(d) = c.player_ref(me.side).and_then(|p| p.deity.clone()) else {
                        return;
                    };
                    let k = me.g();
                    c.buff(me.eid, d.atk * k, d.hp * k);
                }),
                ..E
            },
        ),
        // Timewarped Flat Tusk: whenever you spend 5 Gold, this plays a Blood Gem (golden: two)
        // on all your Quilboar.
        (
            "BG37_Giant_810",
            Script {
                on_event: Some(|c, me, e| gold_counter(c, me, e, 5, flat_tusk)),
                listens: ev::GOLD_SPENT,
                shown: Some(|_, sh| vec![5, (5 - sh.counter()).max(0)]),
                ..E
            },
        ),
        // Timewarped Gem Smuggler: Battlecry and Activate (0): this plays 2 (4) Blood Gems on
        // all your other minions.
        (
            "BG37_Giant_812",
            Script {
                battlecry: Some(|c, me, _| gem_smuggler(c, me)),
                activate: Some((0, TargetSpec::None, |c, me, _| gem_smuggler(c, me))),
                ..E
            },
        ),
        // Timewarped Mirror Mage: Activate (0): get a plain copy (golden: two) of a random
        // friendly minion that is not a Timewarped minion.
        (
            "BG37_Giant_826",
            Script {
                activate: Some((0, TargetSpec::None, |c, me, _| {
                    let picked = c
                        .random_friendly(me.side, |m| {
                            m.alive() && m.eid != me.eid && !db().get(m.card).pools.timewarp
                        })
                        .and_then(|e| c.minion(e).map(|m| db().normal_of(m.card)));
                    let Some(card) = picked else { return };
                    for _ in 0..me.g() {
                        c.give_card(me.side, card);
                    }
                })),
                ..E
            },
        ),
        // Timewarped Mosher: Activate (1): give another Demon +15 (+30) Health and Resilient.
        (
            "BG37_Giant_502",
            Script {
                activate: Some((
                    1,
                    TargetSpec::FriendlyRaceOther(Races::DEMON),
                    |c, me, t| {
                        if t == 0 {
                            return;
                        }
                        c.buff(t, 0, 15 * me.g());
                        c.give_kw(t, Kw::RESILIENT);
                    },
                )),
                ..E
            },
        ),
        // Timewarped Mount: Battlecry, Deathrattle and Rally: get a Dragonstorm (golden: 2).
        (
            "BG37_Giant_400",
            Script {
                battlecry: Some(|c, me, _| give_n_of(c, me, DRAGONSTORM)),
                deathrattle: Some(|c, me| give_n_of(c, me, DRAGONSTORM)),
                rally: Some(|c, me, _| give_n_of(c, me, DRAGONSTORM)),
                ..E
            },
        ),
        // Timewarped Nether Construct: Activate (1): double (golden: triple) the stats of
        // minions in the Tavern.
        (
            "BG37_Giant_831",
            Script {
                activate: Some((1, TargetSpec::None, |c, me, _| {
                    let f = if me.golden { 3 } else { 2 };
                    for t in c.tavern_minions(me.side) {
                        if let Some((a, h)) = c.find_any(t).map(|m| (m.atk, m.hp)) {
                            c.set_stats(t, a * f, h * f);
                        }
                    }
                })),
                ..E
            },
        ),
        // Timewarped Slinger: Battlecry: make another Murloc Golden (golden: two other Murlocs).
        (
            "BG37_Giant_801",
            Script {
                battlecry: Some(|c, me, _| {
                    for _ in 0..me.g() {
                        let Some(t) = c.random_friendly_other(me, |m| {
                            m.alive() && m.is(Races::MURLOC) && !m.golden
                        }) else {
                            break;
                        };
                        if let Some(m) = c.minion_mut(t) {
                            make_golden(m);
                        }
                    }
                }),
                ..E
            },
        ),
        // Timewarped Sweet Tooth: Battlecry and Deathrattle: get a Corrupted Coin (golden: 2).
        (
            "BG37_Giant_535",
            Script {
                battlecry: Some(|c, me, _| give_n_of(c, me, CORRUPTED_COIN)),
                deathrattle: Some(|c, me| give_n_of(c, me, CORRUPTED_COIN)),
                ..E
            },
        ),
        // Timewarped Thunder Knight: Battlecry and Deathrattle: get Command the Elements
        // (golden: 2).
        (
            "BG37_Giant_830",
            Script {
                battlecry: Some(|c, me, _| give_n_of(c, me, COMMAND_ELEMENTS)),
                deathrattle: Some(|c, me| give_n_of(c, me, COMMAND_ELEMENTS)),
                ..E
            },
        ),
        // Timewarped Bubblebot: Start of Combat: give adjacent minions Divine Shield. If any
        // already have it, it takes 2 more hits to break (golden: 3).
        (
            "BG37_Giant_172",
            Script {
                start_of_combat: Some(bubblebot),
                ..E
            },
        ),
        // Timewarped Assistant: Battlecry and Rally: add a Fodder (golden: 2) to your next
        // 3 Refreshes.
        (
            "BG37_Giant_304",
            Script {
                battlecry: Some(|c, me, _| assistant(c, me)),
                rally: Some(|c, me, _| assistant(c, me)),
                ..E
            },
        ),
        // Timewarped Contortionist: Rally: your Tavern spells give an extra +1/+1 (+2/+2) this
        // game.
        (
            "BG37_Giant_806",
            Script {
                rally: Some(|c, me, _| {
                    if let Some(p) = c.player(me.side) {
                        p.stats.spell_atk = p.stats.spell_atk.saturating_add(me.g());
                        p.stats.spell_hp = p.stats.spell_hp.saturating_add(me.g());
                    }
                }),
                ..E
            },
        ),
        // Timewarped Cub: Deathrattle: get a Goldrinn's Blessing (golden: 2).
        (
            "BG37_Giant_302",
            Script {
                deathrattle: Some(|c, me| give_n_of(c, me, "BG37_320")),
                ..E
            },
        ),
        // Timewarped Avalanche Caller: Activate (0): sell a friendly minion to gain its Bonus
        // Keywords and stats (golden: double).
        (
            "BG37_Giant_836",
            Script {
                activate: Some((0, TargetSpec::FriendlyOther, avalanche)),
                ..E
            },
        ),
        // Timewarped Clan Trainer: Activate (2): double (golden: triple) the stats of your two
        // lowest-Attack minions.
        (
            "BG37_Giant_891",
            Script {
                activate: Some((2, TargetSpec::None, |c, me, _| clan_trainer(c, me))),
                ..E
            },
        ),
        // Timewarped Morchie: Activate (4): Discover a 2-Cost minion from the Minor Timewarp
        // (golden: two).
        (
            "BG37_Giant_899",
            Script {
                activate: Some((4, TargetSpec::None, |c, me, _| {
                    timewarp_discover(c, me, false, 2, true)
                })),
                ..E
            },
        ),
        // Timewarped Murozond: Activate (0): Discover a 2-Cost card from the Major Timewarp
        // (golden: two).
        (
            "BG37_Giant_893",
            Script {
                activate: Some((0, TargetSpec::None, |c, me, _| {
                    timewarp_discover(c, me, true, 2, false)
                })),
                ..E
            },
        ),
        // Timewarped Tickatus: Activate (3): Discover a Tier 3 Darkmoon Prize (golden: two).
        (
            "BG37_Giant_897",
            Script {
                activate: Some((3, TargetSpec::None, |c, me, _| {
                    for _ in 0..me.g() {
                        super::darkmoon::discover_prize(c, me.side, me.card, 3);
                    }
                })),
                ..E
            },
        ),
        // Timewarped Endurer: after you play a Blood Gem on a minion, give it Resilient until
        // next turn. 3 (golden: 6) times per turn.
        (
            "BG37_Giant_811",
            Script {
                flags: flag::TURN_USES,
                on_event: Some(endurer),
                listens: ev::GEM_PLAYED,
                start_of_turn: Some(|c, me| {
                    if let Some(m) = c.minion_mut(me.eid) {
                        m.counter = 0;
                    }
                }),
                shown: Some(|_, sh| vec![(3 * sh.g() - sh.counter()).max(0)]),
                ..E
            },
        ),
        // Timewarped Voidpriest: after you discard a card, get a copy. 3 (golden: 6) times per
        // turn.
        (
            "BG37_Giant_529",
            Script {
                flags: flag::TURN_USES,
                on_event: Some(voidpriest),
                listens: ev::DISCARDED,
                start_of_turn: Some(|c, me| {
                    if let Some(m) = c.minion_mut(me.eid) {
                        m.counter = 0;
                    }
                }),
                shown: Some(|_, sh| vec![(3 * sh.g() - sh.counter()).max(0)]),
                ..E
            },
        ),
        // Timewarped Replicator: Deathrattle: discard your 2 (4) right-most cards to summon a
        // Timewarped Replicator.
        (
            "BG37_515",
            Script {
                deathrattle: Some(replicator),
                ..E
            },
        ),
        // Timewarped Sergeant: Deathrattle: give your other minions +3 (+6) Health; improves
        // permanently after this gains Attack.
        (
            "BG37_Giant_820",
            Script {
                deathrattle: Some(sergeant),
                on_stats: Some(sergeant_stats),
                on_create: Some(|m| m.peak_atk = m.atk),
                ..E
            },
        ),
        // Timewarped Sanctifier: at the end of your turn, cast Sanctify (golden: twice), repeated
        // for each friendly minion with Divine Shield.
        (
            "BG37_Giant_171",
            Script {
                end_of_turn: Some(sanctifier),
                ..E
            },
        ),
        // Timewarped Sabercat: whenever a friendly Deathrattle minion dies, your Tavern spells
        // give an extra +1 (+2) Attack this game.
        (
            "BG37_Giant_823",
            Script {
                on_event: Some(sabercat),
                listens: ev::DIED,
                ..E
            },
        ),
        // Timewarped Tour Group: whenever you play a card, give friendly minions of its Tier or
        // higher +2/+2 (+4/+4).
        (
            "BG37_Giant_902",
            Script {
                on_event: Some(tour_group),
                listens: ev::CARD_PLAYED,
                ..E
            },
        ),
        // Timewarped K'Thir: Activate (0): discard all cards in your hand; give your minions
        // +5/+5 (+10/+10) for each discarded.
        (
            "BG37_Giant_526",
            Script {
                activate: Some((0, TargetSpec::None, |c, me, _| kthir(c, me))),
                ..E
            },
        ),
        // Timewarped Engineer: Activate (3): trigger all friendly end of turn effects (golden:
        // twice).
        (
            "BG37_Giant_401",
            Script {
                activate: Some((3, TargetSpec::None, |c, me, _| {
                    c.run_board_hook(me.side, |s| s.end_of_turn, me.g() as u32, "Engineer")
                })),
                ..E
            },
        ),
        // Timewarped Spawn of N'Zoth: Deathrattle: give this minion's maximum stats to your
        // Deity (golden: double).
        (
            "BG37_Giant_531",
            Script {
                deathrattle: Some(spawn_nzoth),
                ..E
            },
        ),
        // Timewarped Outpourer: whenever you play an Elemental, cast a random Elemental
        // Invocation on it.
        (
            "BG37_Giant_835",
            Script {
                on_event: Some(outpourer),
                listens: ev::PLAYED,
                ..E
            },
        ),
        // Timewarped Cage Gnawer: whenever another friendly Beast attacks, cast Goldrinn's
        // Blessing (golden: twice) on it.
        (
            "BG37_Giant_303",
            Script {
                on_event: Some(|c, me, e| {
                    let Event::Attacks { side, attacker, .. } = e else {
                        return;
                    };
                    if *side != me.side
                        || *attacker == me.eid
                        || !c.minion(*attacker).is_some_and(|m| m.is(Races::BEAST))
                    {
                        return;
                    }
                    for _ in 0..me.g() {
                        c.you_cast(me.side, cid("BG37_320"), 0, *attacker, 0);
                    }
                }),
                listens: ev::ATTACKS,
                ..E
            },
        ),
        // Timewarped Clunker: Activate (2): Discover 3 (golden: 6) Magnetic Mechs.
        (
            "BG37_Giant_533",
            Script {
                activate: Some((2, TargetSpec::None, |c, me, _| {
                    for _ in 0..3 * me.g() {
                        offer_matching(c, me, 3, false, |d| {
                            d.is_minion()
                                && d.races.intersects(Races::MECH)
                                && d.kw.has(Kw::MAGNETIC)
                        });
                    }
                })),
                ..E
            },
        ),
        // Timewarped Deliverer: Activate (2): Discover a Golden Tier 4 minion (golden: two).
        (
            "BG37_Giant_232",
            Script {
                activate: Some((2, TargetSpec::None, |c, me, _| {
                    for _ in 0..me.g() {
                        offer_matching(c, me, 3, true, |d| d.is_minion() && d.tier == 4);
                    }
                })),
                ..E
            },
        ),
        // Timewarped Necromancer: Reborn. Activate (0): Discard a card to give your left-most
        // Aberration Reborn (golden: the 2 left-most).
        (
            "BG37_Giant_520",
            Script {
                activate: Some((0, TargetSpec::Hand, |c, me, t| {
                    if crate::recruit::discard_card(c, me.side, t).is_none() {
                        return;
                    }
                    let targets: Vec<EntityId> = c
                        .friendly_where(me.side, |m| m.alive() && m.is(Races::ABERRATION))
                        .into_iter()
                        .take(me.g() as usize)
                        .collect();
                    for e in targets {
                        c.give_kw_temp(e, Kw::REBORN);
                    }
                })),
                ..E
            },
        ),
        // Timewarped Reverber Drake: Activate (0): cast Echoing Roar on this and another
        // friendly minion (golden: twice each).
        (
            "BG37_Giant_306",
            Script {
                activate: Some((0, TargetSpec::FriendlyOther, |c, me, t| {
                    if t == 0 {
                        return;
                    }
                    for _ in 0..me.g() {
                        c.you_cast(me.side, cid("BG28_814"), 0, me.eid, 0);
                        c.you_cast(me.side, cid("BG28_814"), 0, t, 0);
                    }
                })),
                ..E
            },
        ),
        // Timewarped Picky Eater: Activate (0): choose a Tavern minion; consume it to gain its
        // Bonus Keywords and stats (golden: double stats).
        (
            "BG37_Giant_305",
            Script {
                activate: Some((0, TargetSpec::Tavern, picky_eater)),
                ..E
            },
        ),
        // Timewarped Scrapsmith: Battlecry and Deathrattle: get a Blood Gem that gives a
        // Quilboar Taunt, Divine Shield or Reborn (golden: 2).
        (
            "BG37_Giant_816",
            Script {
                battlecry: Some(|c, me, _| scrapsmith(c, me)),
                deathrattle: Some(|c, me| scrapsmith(c, me)),
                ..E
            },
        ),
        // Timewarped Rylak: Taunt. Deathrattle: trigger the Battlecries of adjacent minions
        // (golden: twice).
        (
            "BG37_Giant_300",
            Script {
                deathrattle: Some(rylak),
                ..E
            },
        ),
        // Timewarped Soldier: whenever this gains stats, also give them to your Deity (golden:
        // double).
        (
            "BG37_Giant_521",
            Script {
                on_stats: Some(soldier),
                on_create: Some(|m| {
                    m.peak_atk = m.atk;
                    m.peak_hp = m.hp;
                }),
                ..E
            },
        ),
        // Timewarped Terrorguard: after you cast a Tavern spell, add 2 (golden: 4) Fodders to
        // your next Refresh.
        (
            "BG37_Giant_503",
            Script {
                on_event: Some(|c, me, e| {
                    if let Event::SpellCast {
                        side, tavern: true, ..
                    } = e
                        && *side == me.side
                    {
                        c.add_fodder(me.side, (2 * me.g()) as u8, 1);
                    }
                }),
                listens: ev::SPELL_CAST,
                ..E
            },
        ),
        // Timewarped Mecherel: Divine Shield. After another friendly minion loses Divine
        // Shield, gain Divine Shield.
        (
            "BG37_181",
            Script {
                on_event: Some(mecherel),
                listens: ev::SHIELD_LOST,
                ..E
            },
        ),
        // Timewarped Nightmare: Deathrattle: give a different friendly Undead "Deathrattle:
        // summon a (Golden) Timewarped Nightmare".
        (
            "BG37_Giant_822",
            Script {
                deathrattle: Some(nightmare),
                ..E
            },
        ),
        // Timewarped Phalanx: Deathrattle: give a friendly minion of each type +2/+2 (golden:
        // +4/+4); improves after you play a minion with no type.
        (
            "BG37_Giant_894",
            Script {
                deathrattle: Some(phalanx),
                on_event: Some(phalanx_play),
                listens: ev::PLAYED,
                ..E
            },
        ),
        // Timewarped Amalgam of the Deep: Activate (1): choose another friendly minion;
        // Discover a (golden: 2) minion(s) of its type.
        (
            "BG37_Giant_911",
            Script {
                activate: Some((1, TargetSpec::FriendlyOther, amalgam)),
                ..E
            },
        ),
        // Timewarped Rot: after you cast a spell on this, get a Growing Ooze (golden: 2),
        // twice per turn.
        (
            "BG37_Giant_524",
            Script {
                flags: flag::TURN_USES,
                on_event: Some(rot),
                listens: ev::SPELL_CAST,
                start_of_turn: Some(|c, me| {
                    if let Some(m) = c.minion_mut(me.eid) {
                        m.counter = 0;
                    }
                }),
                shown: Some(|_, sh| {
                    let left = (2 - sh.counter()).max(0);
                    if sh.golden {
                        vec![2, left]
                    } else {
                        vec![left]
                    }
                }),
                ..E
            },
        ),
        // Timewarped Reflector: after you cast a Tavern spell on a friendly minion, this casts
        // it on the minion to the left of it (golden: twice).
        (
            "BG37_Giant_896",
            Script {
                on_event: Some(reflector),
                listens: ev::SPELL_CAST,
                ..E
            },
        ),
        // Timewarped Sr. Scout: when you sell this, Discover a Tier 2 minion with a Dark Gift
        // (golden: 2); the tier improves each turn.
        (
            "BG37_Giant_895",
            Script {
                on_sell: Some(sr_scout),
                shown: Some(|c, _| vec![sr_tier(c.g.turn) as i32]),
                ..E
            },
        ),
        // Timewarped Wallow: Activate (3): Discover a minion of your most common type from
        // Tier 4 or above with a Dark Gift (golden: 2).
        (
            "BG37_Giant_892",
            Script {
                activate: Some((3, TargetSpec::None, |c, me, _| wallow(c, me))),
                ..E
            },
        ),
        // Timewarped Cutlassier: Mission: add 15 cards to your hand; your Tavern spells then
        // give an extra +5/+5 (+10/+10) this game.
        (
            "BG37_516",
            Script {
                on_event: Some(cutlassier),
                listens: ev::CARD_ADDED,
                shown: Some(|c, sh| {
                    let sd = &db().get(sh.card).script_data;
                    let goal = sd.first().copied().unwrap_or(15);
                    let a = sd.get(2).copied().unwrap_or(5);
                    let h = sd.get(3).copied().unwrap_or(5);
                    vec![goal, a, h, shown_mission_left(c, sh, goal)]
                }),
                ..E
            },
        ),
        // Timewarped Muscle-o-Tron: Mission: Magnetize 3 Mechs to this to double (golden:
        // triple) this minion's stats.
        (
            "BG37_170",
            Script {
                on_event: Some(muscle),
                listens: ev::MAGNETIZED,
                shown: Some(|c, sh| {
                    vec![3, shown_mission_left(c, sh, 3)]
                }),
                ..E
            },
        ),
        // Timewarped Willbreaker: Activate (1): get 3 random Tavern spells (golden: 6); after
        // you cast one (golden: two), discard the rest.
        (
            "BG37_Giant_522",
            Script {
                activate: Some((1, TargetSpec::None, |c, me, _| willbreaker(c, me))),
                ..E
            },
        ),
        // Timewarped Hardlight: after a friendly Divine Shield prevents damage, gain that much
        // Attack (golden: twice).
        (
            "BG37_176",
            Script {
                on_event: Some(hardlight),
                listens: ev::SHIELD_LOST,
                ..E
            },
        ),
        // Timewarped Tumor: whenever you discard a minion, gain its Bonus Keywords and stats
        // (golden: double).
        (
            "BG37_Giant_525",
            Script {
                on_event: Some(tumor),
                listens: ev::DISCARDED,
                ..E
            },
        ),
        // Timewarped Duke: AURA +4/+4 (+8/+8) for each card discarded this game, wherever it is.
        (
            "BG37_Giant_523",
            Script {
                aura: Some(duke_aura),
                ..E
            },
        ),
        // Timewarped Looter: the Tavern offers a Bounty instead of each Tier 2 (golden: Tier 3)
        // or lower minion.
        (
            "BG37_Giant_233",
            Script {
                on_fill_shop: Some(looter),
                ..E
            },
        ),
        // Timewarped Graverobber: Activate (0): destroy another friendly minion to gain
        // "Deathrattle: Summon that minion" until next turn (golden: 2 copies).
        (
            "BG37_Giant_825",
            Script {
                activate: Some((0, TargetSpec::FriendlyOther, graverobber)),
                ..E
            },
        ),
        // Timewarped Concierge: Tavern spells that give stats cost (1) less (golden 2). The
        // price rule itself is in `recruit.rs::spell_price`.
        ("BG37_Giant_231", E),
        // Timewarped Future Fighter: Battlecry minions in the Tavern cost (1) less (golden 2).
        // The price rule itself is in `recruit.rs::slot_price`.
        ("BG37_Giant_402", E),
        // Timewarped Traverser: at the end of your turn, get a random Chromadrake and trigger
        // its Battlecry (golden: 2).
        (
            "BG37_Giant_307",
            Script {
                end_of_turn: Some(traverser),
                ..E
            },
        ),
    ]
}
