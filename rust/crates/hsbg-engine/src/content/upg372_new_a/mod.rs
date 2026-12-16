//! 37.2.0 新入池随从批 A：ABERRATION / BEAST / DEMON / DRAGON / ELEMENTAL（35 张）。
//!
//! 数值来源：`data/p2_372/cards_372.json`。金色实例的 `Me::card` 是金色卡（registry 让金色
//! 解析到普通卡脚本），因此数字一律优先读 `db().get(me.card).script_data[i]`；卡面里
//! "twice"/"2 copies" 这类把整套效果重复的文字用 `me.g()` 循环。纯关键词卡以 `E` 注册
//! （关键字由数据进 `CardDef.kw`），脚本只为把卡标记成已实现。
//!
//! 新系统依赖（由 engine-372 提供，均已落地）：Mission 用 `Ctx::mission_advance` /
//! `mission_left`，临时亡语用 `Ctx::give_temp_deathrattle`，全局种族加成用
//! `Ctx::bump_race_bonus`，本局英雄累计受伤由 `bonus_of` 直接读 `damage_taken_total`，
//! 下一张 Battlecry 折扣用 `Ctx::discount_next_battlecry`。

#![allow(unused_imports)]

use super::*;

/// 4 张 Elemental Invocation（BG37_890..893）。
const INVOCATIONS: [&str; 4] = ["BG37_890", "BG37_891", "BG37_892", "BG37_893"];
/// 37.2 新 token：Growing Ooze（弃牌成长/不可三连由 upg372_sys 的 SYS-OOZE 脚本负责）。
const GROWING_OOZE: &str = "BG36_305";
/// Goldrinn's Blessing（新酒馆法术，由 upg372_spells 实现）。
const GOLDRINNS_BLESSING: &str = "BG37_320";
/// Command the Elements（新酒馆法术：获得全部 4 张 Invocation）。
const COMMAND_ELEMENTS: &str = "BG37_894";
/// Echoing Roar（回归酒馆法术）。
const ECHOING_ROAR: &str = "BG28_814";
/// Tavern Dish Banana（+2/+2 酒馆法术）。
const TAVERN_DISH: &str = "BG28_897";
/// U'cha 的 Monkey token。
const MONKEY: &str = "BG37_330t";
/// Dragonstorm（新酒馆法术，由 upg372_spells 实现）。
const DRAGONSTORM: &str = "BG37_311";

/// `script_data[i]` 的当前卡（金色卡自带金色数值）。
fn num(me: Me, i: usize) -> i32 {
    db().get(me.card).script_data.get(i).copied().unwrap_or(0)
}

/// `script_data[i]` of a displayed card (`Script::shown` 里 `Shown::card`)。
fn num_of(card: CardId, i: usize) -> i32 {
    db().get(card).script_data.get(i).copied().unwrap_or(0)
}

/// 37.2 的 Bonus Keyword 个数（`Kw::BONUS`：Stealth 已换成 Resilient）。
/// 注意 `content::BONUS_KWS` 仍保留旧集合，本批不依赖它。
fn distinct_bonus_keywords(c: &Ctx, side: Side) -> i32 {
    Kw::BONUS
        .iter()
        .filter(|k| {
            c.boards[side]
                .iter()
                .any(|m| m.alive() && m.kw.has(**k))
        })
        .count() as i32
}

/// "Get a random Elemental Invocation"（按酒馆等级；金色由调用方乘 me.g()）。
fn random_invocation(c: &mut Ctx, side: Side, n: i32) {
    let tier = c.tier(side);
    for _ in 0..n.max(0) {
        if let Some(s) = c.random_spell(|d| d.tier <= tier && INVOCATIONS.contains(&d.id.as_str()))
        {
            c.give_card(side, s);
        }
    }
}

/// 召唤 `n` 个指定身材的 token（死亡位置）；token 本身用普通形态（身材由效果设定）。
fn summon_stats(c: &mut Ctx, me: Me, token: &str, atk: i32, hp: i32, n: usize) {
    let pos = if me.pos == 0 && c.on_board(me.eid) {
        c.pos_right_of(me.eid)
    } else {
        me.pos
    };
    let mut at = pos;
    for _ in 0..n {
        if c.board_full(me.side) {
            break;
        }
        let mut m = c.new_minion(me.side, cid(token));
        m.set_stats(atk.max(0), hp.max(1));
        if c.summon(me.side, at, m).is_some() {
            at += 1;
        }
    }
}

// ------------------------------------------------------------------ 共享效果

/// "Get a (random) Growing Ooze"：1 只普通（金色文字说的是数量翻倍，由调用方乘）。
fn get_ooze(c: &mut Ctx, me: Me) {
    give_n(c, me.side, GROWING_OOZE, me.g() as usize);
}

/// "Get a Goldrinn's Blessing"。
fn get_blessing(c: &mut Ctx, me: Me) {
    give_n(c, me.side, GOLDRINNS_BLESSING, me.g() as usize);
}

/// "Get an Echoing Roar"。
fn get_echoing_roar(c: &mut Ctx, me: Me) {
    give_n(c, me.side, ECHOING_ROAR, me.g() as usize);
}

/// "Get a random Elemental Invocation"。
fn get_invocation(c: &mut Ctx, me: Me) {
    random_invocation(c, me.side, me.g());
}

/// Battlecry and Deathrattle 共用的 "Get a random Elemental Invocation"。
fn battlecry_invocation(c: &mut Ctx, me: Me, _t: EntityId) {
    get_invocation(c, me);
}

// ------------------------------------------------------------------ Mission / 新系统

/// Mission 卡面的两组数字：目标与 "(N left!)"。
fn mission_numbers(c: &Ctx, sh: &crate::script::Shown) -> Vec<i32> {
    let goal = c.mission_goal_of(sh.card).max(0);
    let left = sh
        .minion
        .map(|m| (goal - m.mission_progress).max(0))
        .unwrap_or(goal);
    vec![goal, left]
}

/// "Get 1 (2) random Golden Demons"（金色随从按惯例带 Triple Reward）。
fn get_golden_demon(c: &mut Ctx, me: Me) {
    let tier = c.tier(me.side);
    for _ in 0..me.g() {
        let Some(card) = c.random_minion(|d| {
            d.races.intersects(Races::DEMON) && d.tier <= tier && d.golden.is_some()
        }) else {
            continue;
        };
        let mut m = c.new_minion(me.side, db().golden_of(card));
        m.triple_reward = true;
        c.take_pool_copy(&mut m);
        c.add_to_hand(me.side, Item::Minion(m));
    }
}

/// Loti 的卡面数字：目标、(文字里的 "Tier 7")、(N left!)。
fn loti_numbers(c: &Ctx, sh: &crate::script::Shown) -> Vec<i32> {
    let mut v = mission_numbers(c, sh);
    v.insert(1, 7);
    v
}

/// "Get 1 (2) random Tier 7 minions"。
fn get_tier7(c: &mut Ctx, me: Me) {
    for _ in 0..me.g() {
        if let Some(x) = c.random_minion(|d| d.pools.tier7) {
            c.give_card(me.side, x);
        }
    }
}

/// Cunning Chameleon: consume the Discovered minion and copy its Deathrattle (the card whose
/// script carries it, incl. attached/gained ones) onto the source, until next turn.
fn copy_deathrattle_pick(
    c: &mut Ctx,
    side: Side,
    source: CardId,
    pick: Item,
) -> Option<Item> {
    let target = take_transform_target(c, side, source)?;
    let Item::Minion(m) = &pick else { return None };
    let drs: Vec<CardId> = std::iter::once(m.card)
        .chain(m.attached.iter().copied())
        .chain(m.gained_dr.iter().copied())
        .filter(|card| script(*card).is_some_and(|s| s.deathrattle.is_some()))
        .collect();
    for dr in drs {
        c.give_temp_deathrattle(target, dr);
    }
    None
}

pub fn scripts() -> Vec<(&'static str, Script)> {
    vec![
        // ============================================================= ABERRATION
        // Erupting Eyestalk: whenever you summon an Aberration, give this and your Deity
        // +2/+1 (golden +4/+2).
        (
            "BG37_050",
            Script {
                on_event: Some(|c, me, e| {
                    let Event::Summoned { side, eid } = e else {
                        return;
                    };
                    if *side != me.side
                        || *eid == me.eid
                        || !c.minion(*eid).is_some_and(|m| m.is(Races::ABERRATION))
                    {
                        return;
                    }
                    let (a, h) = (num(me, 0), num(me, 1));
                    c.buff(me.eid, a, h);
                    buff_deity(c, me.side, a, h);
                }),
                listens: ev::SUMMONED,
                ..E
            },
        ),
        // Faceless Necromancer: Reborn. Activate (0): Discard a card to give your left-most
        // Aberration Reborn until next turn (golden: the 2 left-most).
        (
            "BG37_512",
            Script {
                activate: Some((0, TargetSpec::Hand, |c, me, t| {
                    if crate::recruit::discard_card(c, me.side, t).is_none() {
                        return;
                    }
                    let targets: Vec<EntityId> = c.boards[me.side]
                        .iter()
                        .filter(|m| m.alive() && m.is(Races::ABERRATION))
                        .map(|m| m.eid)
                        .take(me.g() as usize)
                        .collect();
                    for x in targets {
                        c.give_kw_temp(x, Kw::REBORN);
                    }
                })),
                ..E
            },
        ),
        // Sickly Ooze: Rally: get 1 (2) Growing Oozes.
        (
            "BG37_521",
            Script {
                rally: Some(|c, me, _| get_ooze(c, me)),
                ..E
            },
        ),
        // Underrot Infestor: Deathrattle: summon two (four) 1/1 Tentacles and give them this
        // minion's Attack.
        (
            "BG37_051",
            Script {
                deathrattle: Some(|c, me| {
                    let a = c.deathrattle_stats(me.side, me.eid).map_or(0, |(a, _)| a);
                    let n = 2 * me.g() as usize;
                    let pos = if me.pos == 0 && c.on_board(me.eid) {
                        c.pos_right_of(me.eid)
                    } else {
                        me.pos
                    };
                    let mut at = pos;
                    for _ in 0..n {
                        if c.board_full(me.side) {
                            break;
                        }
                        let m = c.new_minion(me.side, cid(TENTACLE));
                        if let Some(e) = c.summon(me.side, at, m) {
                            c.buff(e, a, 0);
                            at += 1;
                        }
                    }
                }),
                ..E
            },
        ),
        // Vindictive Preacher: Avenge (3): give your Deity +7/+7 (golden +14/+14).
        (
            "BG37_054",
            Script {
                avenge: Some((3, 3, |c, me| {
                    let (a, h) = (num(me, 1), num(me, 2));
                    buff_deity(c, me.side, a, h);
                })),
                ..E
            },
        ),
        // Ominous Ooze: Battlecry and Deathrattle: get 1 (2) Growing Oozes.
        (
            "BG37_514",
            Script {
                battlecry: Some(|c, me, _| get_ooze(c, me)),
                deathrattle: Some(get_ooze),
                ..E
            },
        ),
        // Shambling Shadowfiend: Activate (0): discard a card and its neighbors; gain 1 (2)
        // Gold for each discarded.
        (
            "BG37_052",
            Script {
                activate: Some((0, TargetSpec::Hand, |c, me, t| {
                    let Some(p) = c.owner[me.side] else { return };
                    let hand = &c.g.players[p].hand;
                    let Some(i) = hand.iter().position(|h| h.hid == t) else {
                        return;
                    };
                    let mut hids = vec![t];
                    if i > 0 {
                        hids.push(hand[i - 1].hid);
                    }
                    if i + 1 < hand.len() {
                        hids.push(hand[i + 1].hid);
                    }
                    // 锁定的牌不能弃（discard_card 会拒绝），因此只有真正弃掉的才给金币。
                    let mut n = 0;
                    for hid in hids {
                        if crate::recruit::discard_card(c, me.side, hid).is_some() {
                            n += 1;
                        }
                    }
                    if n > 0 {
                        c.gain_gold(me.side, n * me.g());
                    }
                })),
                ..E
            },
        ),
        // Tainted Tormentor: whenever you summon an Aberration, give it +3 Attack; improved
        // (by the base) by each card discarded this game (golden +6).
        (
            "BG37_049",
            Script {
                on_event: Some(|c, me, e| {
                    let Event::Summoned { side, eid } = e else {
                        return;
                    };
                    if *side != me.side
                        || *eid == me.eid
                        || !c.minion(*eid).is_some_and(|m| m.is(Races::ABERRATION))
                    {
                        return;
                    }
                    let n = c.player_ref(me.side).map_or(0, |p| p.stats.cards_discarded);
                    let k = num(me, 0).saturating_mul(1 + n);
                    c.buff(*eid, k, 0);
                }),
                listens: ev::SUMMONED,
                // "Whenever you summon an Aberration, give it +3 Attack. (Improved by each
                // card you've discarded this game!)"
                shown: Some(|c, sh| {
                    let n = c.player_ref(sh.side).map_or(0, |p| p.stats.cards_discarded);
                    vec![num_of(sh.card, 0).saturating_mul(1 + n)]
                }),
                ..E
            },
        ),
        // Merciless Warden: Avenge (4): deal damage equal to this minion's Attack to the
        // highest-Health enemy minion (golden: twice).
        (
            "BG37_510",
            Script {
                avenge: Some((4, 4, |c, me| {
                    let Some(a) = c.minion(me.eid).map(|m| m.atk) else {
                        return;
                    };
                    for _ in 0..me.g() {
                        let keyed: Vec<(EntityId, i64)> = c.boards[1 - me.side]
                            .iter()
                            .filter(|m| m.alive())
                            .map(|m| (m.eid, m.hp as i64))
                            .collect();
                        if let Some(t) = c.pick_max(keyed) {
                            c.damage(me.eid, t, a);
                        }
                    }
                })),
                ..E
            },
        ),
        // ============================================================= BEAST
        // Young Mukla: Battlecry: get 2 (4) Tavern Dish Bananas.
        (
            "BG37_325",
            Script {
                battlecry: Some(|c, me, _| give_n(c, me.side, TAVERN_DISH, num(me, 0).max(0) as usize)),
                ..E
            },
        ),
        // Flying Monkey: Deathrattle: get 2 (4) Tavern Dish Bananas.
        (
            "BG37_326",
            Script {
                deathrattle: Some(|c, me| give_n(c, me.side, TAVERN_DISH, num(me, 0).max(0) as usize)),
                ..E
            },
        ),
        // Great Wolf Cub: Battlecry: get a (2) Goldrinn's Blessing(s).
        (
            "BG37_322",
            Script {
                battlecry: Some(|c, me, _| get_blessing(c, me)),
                ..E
            },
        ),
        // Great Direwolf: Rally: get a (2) Goldrinn's Blessing(s).
        (
            "BG37_327",
            Script {
                rally: Some(|c, me, _| get_blessing(c, me)),
                ..E
            },
        ),
        // U'cha the Mighty: Deathrattle: summon a 2/2 (4/4) Monkey, improved (by the base) by
        // each Tavern spell cast this game.
        (
            "BG37_330",
            Script {
                deathrattle: Some(|c, me| {
                    let n = c.player_ref(me.side).map_or(0, |p| p.stats.tavern_spells_cast);
                    let k = num(me, 0).saturating_mul(1 + n);
                    summon_stats(c, me, MONKEY, k, k, 1);
                }),
                // "Deathrattle: Summon a 2/2 Monkey. (Improved by each Tavern spell you've
                // cast this game!)"
                shown: Some(|c, sh| {
                    let n = c.player_ref(sh.side).map_or(0, |p| p.stats.tavern_spells_cast);
                    let k = num_of(sh.card, 0).saturating_mul(1 + n);
                    vec![k, k]
                }),
                ..E
            },
        ),
        // Ribbiting Magician: Avenge (4): your Tavern spells give an extra +1/+2 this game
        // (golden +2/+4).
        (
            "BG37_323",
            Script {
                avenge: Some((3, 3, |c, me| {
                    let (a, h) = (num(me, 1), num(me, 2));
                    c.bump_player_stat(me.side, |s| {
                        s.spell_atk = s.spell_atk.saturating_add(a);
                        s.spell_hp = s.spell_hp.saturating_add(h);
                    });
                })),
                ..E
            },
        ),
        // Cunning Chameleon: Activate (2): Discover a Deathrattle minion; copy its Deathrattle
        // until next turn (golden: two Discovers, each copied).
        (
            "BG37_321",
            Script {
                activate: Some((2, TargetSpec::None, |c, me, _| {
                    for _ in 0..me.g() {
                        offer_targeted_transform(c, me.side, me.card, me.eid, 3, |d| {
                            d.kind == crate::cards::CardKind::Minion
                                && d.mech.has(Mech::DEATHRATTLE)
                        });
                    }
                })),
                discover_pick: Some(copy_deathrattle_pick),
                ..E
            },
        ),
        // Loti, Devilsaur Form: Mission: once this deals 60 damage, get 1 (2) random Tier 7
        // minions.
        (
            "BG37_324",
            Script {
                on_event: Some(|c, me, e| {
                    let Event::Damaged { amount, source, .. } = e else {
                        return;
                    };
                    if *source != me.eid || *amount <= 0 {
                        return;
                    }
                    if c.mission_advance(me.eid, *amount) {
                        get_tier7(c, me);
                    }
                }),
                listens: ev::DAMAGED,
                shown: Some(loti_numbers),
                ..E
            },
        ),
        // Elder Moonbeast: whenever you cast a spell on this, your Beasts have +2/+2 this game
        // (golden +4/+4), wherever they are.
        (
            "BG37_328",
            Script {
                on_event: Some(|c, me, e| {
                    if !aimed_at_me(c, me, e) {
                        return;
                    }
                    let a = num(me, 0);
                    c.bump_race_bonus(me.side, Races::BEAST, a, a);
                }),
                listens: ev::SPELL_CAST,
                ..E
            },
        ),
        // ============================================================= DEMON
        // Hardy Felhound: Resilient only (keyword from the data).
        ("BG37_005", E),
        // Pain Promoter: +1/+2 (golden +2/+4) for each damage your hero has taken this game,
        // wherever this is (the aura lives in `bonus_of`; the script marks it implemented).
        ("BG37_007", E),
        // Imp-erial: Taunt, Resilient. Mission: once this is attacked 5 times, get 1 (2)
        // random Golden Demons.
        (
            "BG37_008",
            Script {
                on_event: Some(|c, me, e| {
                    let Event::Attacks { defender, .. } = e else {
                        return;
                    };
                    if *defender != me.eid {
                        return;
                    }
                    if c.mission_advance(me.eid, 1) {
                        get_golden_demon(c, me);
                    }
                }),
                listens: ev::ATTACKS,
                shown: Some(mission_numbers),
                ..E
            },
        ),
        // Nonchalant Napper: Resilient. Whenever this is attacked, get 1 (2) random Tavern
        // spells.
        (
            "BG37_006",
            Script {
                on_event: Some(|c, me, e| {
                    let Event::Attacks { defender, .. } = e else {
                        return;
                    };
                    if *defender != me.eid {
                        return;
                    }
                    let tier = c.tier(me.side);
                    for _ in 0..me.g() {
                        if let Some(s) = c.random_spell(|d| d.tier <= tier) {
                            c.give_card(me.side, s);
                        }
                    }
                }),
                listens: ev::ATTACKS,
                ..E
            },
        ),
        // ============================================================= DRAGON
        // Emerald Proto-Whelp: at the end of your turn, gain +1/+1 (golden +2/+2).
        (
            "BG28_590",
            Script {
                end_of_turn: Some(|c, me| c.buff(me.eid, num(me, 0), num(me, 1))),
                ..E
            },
        ),
        // Future Fighter: at the end of your turn, the next Battlecry minion(s) you buy cost
        // (1) less (golden: the next two).
        (
            "BG37_009",
            Script {
                end_of_turn: Some(|c, me| c.discount_next_battlecry(me.side, me.g())),
                ..E
            },
        ),
        // Timeless Mount: Deathrattle and Rally: get an (2) Echoing Roar(s).
        (
            "BG37_304",
            Script {
                deathrattle: Some(get_echoing_roar),
                rally: Some(|c, me, _| get_echoing_roar(c, me)),
                ..E
            },
        ),
        // Twilight Traverser: at the end of your turn, get 1 (2) random Chromadrakes.
        (
            "BG37_012",
            Script {
                end_of_turn: Some(|c, me| {
                    give_random_of(c, me.side, &CHROMADRAKES, me.g())
                }),
                ..E
            },
        ),
        // Scaled Sovereign: Activate (2): cast Dragonstorm (golden: twice). After you play a
        // Dragon, refresh this.
        (
            "BG37_011",
            Script {
                activate: Some((2, TargetSpec::None, |c, me, _| {
                    for _ in 0..me.g() {
                        c.you_cast(me.side, cid(DRAGONSTORM), 0, 0, 0);
                    }
                })),
                on_event: Some(|c, me, e| {
                    let Event::Played { side, played, .. } = e else {
                        return;
                    };
                    if *side != me.side
                        || played.source == me.eid
                        || !played.races.intersects(Races::DRAGON)
                    {
                        return;
                    }
                    if let Some(m) = c.minion_mut(me.eid) {
                        m.activations = 0;
                    }
                }),
                listens: ev::PLAYED,
                ..E
            },
        ),
        // ============================================================= ELEMENTAL
        // Driftaway Djinni: whenever a friendly minion gains a Bonus Keyword, gain +3/+4
        // (golden: twice).
        (
            "BG37_887",
            Script {
                on_event: Some(|c, me, e| {
                    let Event::KwGained { side, .. } = e else {
                        return;
                    };
                    if *side != me.side {
                        return;
                    }
                    let (a, h) = (num(me, 0), num(me, 1));
                    for _ in 0..me.g() {
                        c.buff(me.eid, a, h);
                    }
                }),
                listens: ev::KW_GAINED,
                ..E
            },
        ),
        // Crafty Cookfire: Mission: once friendly minions gain Bonus Keywords 8 times, get
        // 1 (2) Elemental(s) of Surprise.
        (
            "BG37_886",
            Script {
                on_event: Some(|c, me, e| {
                    let Event::KwGained { side, .. } = e else {
                        return;
                    };
                    if *side != me.side {
                        return;
                    }
                    if c.mission_advance(me.eid, 1) {
                        give_n(c, me.side, "BG26_175", me.g() as usize);
                    }
                }),
                listens: ev::KW_GAINED,
                shown: Some(mission_numbers),
                ..E
            },
        ),
        // Tsunami Surfer: at the end of your turn, get 1 (2) random Elemental Invocations.
        (
            "BG37_015",
            Script {
                end_of_turn: Some(get_invocation),
                ..E
            },
        ),
        // Effusive Dancer: Battlecry and Deathrattle: get 1 (2) random Elemental Invocations.
        (
            "BG37_016",
            Script {
                battlecry: Some(battlecry_invocation),
                deathrattle: Some(get_invocation),
                ..E
            },
        ),
        // Wave Watcher: at the end of your turn, give your Elementals +3/+3; repeat for each
        // different Bonus Keyword in your warband (golden: the base twice).
        (
            "BG37_883",
            Script {
                end_of_turn: Some(|c, me| {
                    let kws = distinct_bonus_keywords(c, me.side);
                    let (a, h) = (num(me, 0), num(me, 1));
                    for _ in 0..me.g().saturating_mul(1 + kws) {
                        for t in c.friendly_where(me.side, |m| m.is(Races::ELEMENTAL)) {
                            c.buff(t, a, h);
                        }
                    }
                }),
                ..E
            },
        ),
        // Desert Duelist: whenever a friendly minion gains a Bonus Keyword, give your minions
        // +6/+6 (golden: twice).
        (
            "BG37_888",
            Script {
                on_event: Some(|c, me, e| {
                    let Event::KwGained { side, .. } = e else {
                        return;
                    };
                    if *side != me.side {
                        return;
                    }
                    let (a, h) = (num(me, 0), num(me, 1));
                    for _ in 0..me.g() {
                        for t in c.friendly(me.side) {
                            c.buff(t, a, h);
                        }
                    }
                }),
                listens: ev::KW_GAINED,
                ..E
            },
        ),
        // Thunder Knight: when you sell this, get 1 (2) Command the Elements.
        (
            "BG37_013",
            Script {
                on_sell: Some(|c, me| give_n(c, me.side, COMMAND_ELEMENTS, me.g() as usize)),
                ..E
            },
        ),
        // Land Upheaver: Deathrattle: give your Elementals +2/+2, twice (golden); improved
        // (by the base) by each Elemental you played this game.
        (
            "BG37_014",
            Script {
                deathrattle: Some(|c, me| {
                    let n = c.player_ref(me.side).map_or(0, |p| p.stats.elementals_played);
                    let (a, h) = (num(me, 0).saturating_mul(1 + n), num(me, 1).saturating_mul(1 + n));
                    for _ in 0..me.g() {
                        for t in c.friendly_where(me.side, |m| m.is(Races::ELEMENTAL)) {
                            c.buff(t, a, h);
                        }
                    }
                }),
                // "Deathrattle: Give your Elementals +3/+2. (Improved by each Elemental you
                // played this game!)"
                shown: Some(|c, sh| {
                    let n = c.player_ref(sh.side).map_or(0, |p| p.stats.elementals_played);
                    vec![num_of(sh.card, 0).saturating_mul(1 + n), num_of(sh.card, 1).saturating_mul(1 + n)]
                }),
                ..E
            },
        ),
    ]
}
