//! 37.2.0 回归池与依赖卡脚本（`upg372_ret`）。
//!
//! 37.0.2 数据里存在、但引擎此前未实现（`implemented() == false`）的卡；它们在 37.2 重新进池，
//! 或者被 37.2 新卡依赖（Echoing Roar / Sanctify / Ancestral Automaton / Recurring Nightmare 等）。
//! 由 cards-ret 角色维护；注册入口在 `content/mod.rs::all_scripts`。
//!
//! 文本与数值以 37.2.0.258741 官方卡面为准（普通卡 base 数值 + 金色 `me.g()`）。
//! 依赖 37.2 新系统的卡单独列出（见各段注释与 tests/upg372_ret.rs 的 blocked 说明）。

#![allow(unused_imports)]

use super::*;

use crate::script::{Hook, minion_has};

// ---------------------------------------------------------------------------- helpers

/// 场上随从的种族并集（"a type you don't control" 用）。
fn controlled_types(c: &Ctx, side: Side) -> Races {
    c.boards[side]
        .iter()
        .filter(|m| m.alive())
        .fold(Races::NONE, |a, m| a.union(m.races))
}

/// 给 `side` 所有随从各打 `times` 颗 Blood Gem。
fn gems_on_all(c: &mut Ctx, side: Side, times: i32) {
    let targets = c.friendly(side);
    for _ in 0..times {
        for &t in &targets {
            if c.on_board(t) {
                c.play_gem(side, t);
            }
        }
    }
}

/// 该随从当前拥有的不同 Bonus Keyword 数（Earthsong Shaman 的 "repeat for each"）。
fn own_bonus_keywords(c: &Ctx, eid: EntityId) -> i32 {
    let kw = c.minion(eid).map_or(Kw::NONE, |m| m.kw);
    BONUS_KWS.iter().filter(|k| kw.has(**k)).count() as i32
}

/// 一张随机 Magnetic 的种族随从（Scrap Scraper / Clunker Junker）。
fn is_magnetic_mech(d: &crate::cards::CardDef) -> bool {
    d.races.intersects(Races::MECH) && d.mech.has(Mech::MAGNETIC)
}

const NIGHTMARE: &str = "BG26_055";

// ---------------------------------------------------------------------------- scripts

pub fn scripts() -> Vec<(&'static str, Script)> {
    vec![
        // ---------------------------------------------------------------- Mantid Queen
        // Venomous（数据关键词）。Start of Combat: 每个我方随从类型，+5/+5 并随机获得一个
        // Bonus Keyword（金色：每个类型重复两次）。
        (
            "BG22_402",
            Script {
                start_of_combat: Some(|c, me| {
                    let n = distinct_type_count(c, me.side);
                    for _ in 0..n {
                        for _ in 0..me.g() {
                            c.buff(me.eid, 5, 5);
                            give_random_bonus_keyword(c, me.eid);
                        }
                    }
                }),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Reef Explorer
        // Battlecry: Discover a minion of a type you don't control.
        // （金色：two minions）
        (
            "BG23_016",
            Script {
                battlecry: Some(|c, me, _| {
                    let owned = controlled_types(c, me.side);
                    let missing = Races(Races::ALL.0 & !owned.0);
                    if missing.is_none() {
                        return;
                    }
                    let tier = c.tier(me.side);
                    for _ in 0..me.g() {
                        c.discover_minion(me.side, me.card, 3, |d| {
                            d.tier <= tier && d.races.intersects(missing)
                        });
                    }
                }),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Nether Drake
        // At the end of your turn, give your Dragons +2/+2 and improve this.
        // 普通：base 2，每回合按 base 提升一次；金色：base 4，每回合提升两次（`flag::IMPROVES`
        // 的计数器以普通卡步长保存）。
        (
            "BG24_003",
            Script {
                end_of_turn: Some(|c, me| {
                    let counter = c.minion(me.eid).map_or(0, |m| m.counter);
                    let k = 2 * (me.g() + counter);
                    for e in c.friendly_where(me.side, |m| m.is(Races::DRAGON)) {
                        c.buff(e, k, k);
                    }
                    c.counter_perm(me.side, me.eid, me.g());
                }),
                flags: flag::IMPROVES,
                // "At the end of your turn, give your Dragons +2/+2 and improve this."
                shown: Some(|_, sh| {
                    let k = 2 * (sh.g() + sh.counter());
                    vec![k, k]
                }),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Peggy Sturdybone
        // Whenever a card is added to your hand, give another friendly Pirate +2/+2
        // （金色：twice）。
        (
            "BG25_032",
            Script {
                on_event: Some(|c, me, e| {
                    if !matches!(e, Event::CardAdded { side, .. } if *side == me.side) {
                        return;
                    }
                    for _ in 0..me.g() {
                        let Some(t) = c.random_friendly_other(me, |m| m.is(Races::PIRATE)) else {
                            return;
                        };
                        c.buff(t, 2, 2);
                    }
                }),
                listens: ev::CARD_ADDED,
                ..E
            },
        ),
        // ---------------------------------------------------------------- Scrap Scraper
        // Deathrattle: Get a random Magnetic Mech（金色：2 张）。
        (
            "BG26_148",
            Script {
                deathrattle: Some(|c, me| {
                    for _ in 0..me.g() {
                        let Some(x) = c.random_minion(is_magnetic_mech) else {
                            return;
                        };
                        c.give_card(me.side, x);
                    }
                }),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Moon-Bacon Jazzer
        // Battlecry: Your Blood Gems give an extra +1 Health this game
        // （金色：+2 Health）。
        (
            "BG26_159",
            Script {
                battlecry: Some(|c, me, _| {
                    if let Some(p) = c.player(me.side) {
                        p.stats.gem_hp = p.stats.gem_hp.saturating_add(me.g());
                    }
                }),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Prickly Piper
        // Deathrattle: Your Blood Gems give an extra +1 Attack this game
        // （金色：+2 Attack）。
        (
            "BG26_160",
            Script {
                deathrattle: Some(|c, me| {
                    if let Some(p) = c.player(me.side) {
                        p.stats.gem_atk = p.stats.gem_atk.saturating_add(me.g());
                    }
                }),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Manasaber
        // Deathrattle: Summon two 0/1 Cublings with Taunt
        // （金色：four 0/1 Cublings，token 本身不变金）。
        (
            "BG26_800",
            Script {
                deathrattle: Some(|c, me| {
                    summon_n(c, me, "BG26_800t", 2 * me.g() as usize, false)
                }),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Three Lil' Quilboar
        // Deathrattle: This plays 3 Blood Gems on all your Quilboar（金色：6 颗）。
        (
            "BG26_867",
            Script {
                deathrattle: Some(|c, me| {
                    let quils: Vec<EntityId> =
                        c.friendly_where(me.side, |m| m.is(Races::QUILBOAR));
                    for _ in 0..3 * me.g() {
                        for &t in &quils {
                            if c.on_board(t) {
                                c.play_gem(me.side, t);
                            }
                        }
                    }
                }),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Ignition Specialist
        // At the end of your turn, get 2 random Tavern spells（金色：4 张）。
        (
            "BG28_595",
            Script {
                end_of_turn: Some(|c, me| {
                    let tier = c.tier(me.side);
                    for _ in 0..2 * me.g() {
                        if let Some(s) =
                            c.random_spell(|d| d.tier <= tier && is_tavern_spell(d.cid))
                        {
                            c.give_card(me.side, s);
                        }
                    }
                }),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Free Travel Winner
        // Mission: Once this minion survives combat, get a Triple Reward
        // （金色：2 Triple Rewards）。
        // 存活判定：Start of Combat 在本体上记 counter=1（`counter_perm` 会把战斗内的改动
        // 回写到真实 warband）；下回合 Start of Turn 若 counter 仍为 1，说明它参战且活着
        // （死亡则随从已不在场），完成 Mission 并给 Triple Reward。
        // 时点：奖励在战斗结束后的下个回合开始时发放（引擎没有 combat-end 事件）。
        (
            "BG30_103",
            Script {
                start_of_combat: Some(|c, me| {
                    c.counter_perm(me.side, me.eid, 1);
                }),
                start_of_turn: Some(|c, me| {
                    let fought = match c.minion_mut(me.eid) {
                        Some(m) => std::mem::take(&mut m.counter) > 0,
                        None => return,
                    };
                    if !fought {
                        return;
                    }
                    if c.mission_advance(me.eid, 1) {
                        for _ in 0..me.g() {
                            give_triple_reward(c, me.side);
                        }
                    }
                }),
                // "Mission: Once this minion survives combat, get a Triple Reward."
                // （普通文本没有数字；金色文本是 "2 Triple Rewards"）
                shown: Some(|_, sh| {
                    if sh.golden { vec![2] } else { vec![] }
                }),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Catacomb Crasher
        // Whenever you would summon an excess minion, give your minions +2/+2 permanently
        // （金色：+4/+4）。引擎的 SYS-EXCESS 在召唤失败时发 `Event::SummonExcess`。
        (
            "BG30_129",
            Script {
                on_event: Some(|c, me, e| {
                    if !matches!(e, Event::SummonExcess { side, .. } if *side == me.side) {
                        return;
                    }
                    for t in c.friendly(me.side) {
                        c.buff(t, 2 * me.g(), 2 * me.g());
                    }
                }),
                listens: ev::SUMMON_EXCESS,
                ..E
            },
        ),
        // ---------------------------------------------------------------- Clunker Junker
        // Battlecry: Choose a friendly Mech. Discover a Mech to Magnetize to it
        // （金色：Discover 2 Mechs）。
        //
        // 目标由 battlecry_target 选；Discover 的选项过滤成 Magnetic Mech，选中后用
        // `discover_pick` 直接磁力贴到目标上（不进手牌），与 Timewarped Evolution 的
        // `offer_targeted_transform`/`take_transform_target` 同构。
        (
            "BG29_503",
            Script {
                battlecry: Some(|c, me, t| {
                    if c.minion(t).is_none() {
                        return;
                    }
                    for _ in 0..me.g() {
                        offer_targeted_transform(c, me.side, me.card, t, 3, is_magnetic_mech);
                    }
                }),
                battlecry_target: TargetSpec::FriendlyRace(Races::MECH),
                discover_pick: Some(|c, side, source, item| {
                    if let (Some(t), Item::Minion(m)) = (take_transform_target(c, side, source), item)
                    {
                        crate::recruit::magnetize_onto(c, side, t, m);
                    }
                    None
                }),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Reverber Drake
        // Battlecry: Cast Echoing Roar (BG28_814) on a friendly Dragon（金色：twice）。
        (
            "BG31_300",
            Script {
                battlecry: Some(|c, me, t| {
                    if c.minion(t).is_none() {
                        return;
                    }
                    for _ in 0..me.g() {
                        c.cast_spell(me.side, cid("BG28_814"), 0, t, 0);
                    }
                }),
                battlecry_target: TargetSpec::FriendlyRace(Races::DRAGON),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Efficient Engineer
        // Activate (1): Trigger another friendly minion's end of turn effects
        // （金色：twice）。
        (
            "BG31_301",
            Script {
                activate: Some((1, TargetSpec::FriendlyOther, |c, me, t| {
                    c.run_minion_hook(me.side, t, |s| s.end_of_turn, me.g() as u32, "end of turn");
                })),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Thundering Abomination
        // Whenever you summon an Undead, gain +2/+2 permanently（金色：+4/+4）。
        // "(+6/+6 if it doesn't fit!)"：召唤失败（超限）的亡灵走 `Event::SummonExcess`，
        // 给 +6/+6（金色 +12/+12）取代 +2/+2。
        (
            "BG30_124",
            Script {
                on_event: Some(|c, me, e| match e {
                    Event::Summoned { side, eid } => {
                        if *side != me.side || *eid == me.eid {
                            return;
                        }
                        if c.minion(*eid).is_some_and(|m| m.races.intersects(Races::UNDEAD)) {
                            c.buff(me.eid, 2 * me.g(), 2 * me.g());
                        }
                    }
                    Event::SummonExcess { side, card } => {
                        if *side != me.side {
                            return;
                        }
                        if db().get(*card).races.intersects(Races::UNDEAD) {
                            c.buff(me.eid, 6 * me.g(), 6 * me.g());
                        }
                    }
                    _ => {}
                }),
                listens: ev::SUMMONED | ev::SUMMON_EXCESS,
                ..E
            },
        ),
        // ---------------------------------------------------------------- Auto Assembler
        // Magnetic（数据）。Deathrattle: Summon an Ancestral Automaton
        // （金色：Golden Ancestral Automaton）。
        // 注：Automaton 的 "+3/+2 for each other Automaton summoned" 需要 SYS-ATTACHDEP 的全局
        // 计数 helper（当前引擎无字段），见汇报。
        (
            "BG32_172",
            Script {
                deathrattle: Some(|c, me| {
                    summon_n(c, me, "BG_TTN_401", 1, me.golden)
                }),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Apprentice of Sefin
        // At the end of your turn, gain +2/+2 and a random Bonus Keyword
        // （金色：+4/+4 和两个关键词）。
        (
            "BG32_332",
            Script {
                end_of_turn: Some(|c, me| {
                    c.buff(me.eid, 2 * me.g(), 2 * me.g());
                    for _ in 0..me.g() {
                        give_random_bonus_keyword(c, me.eid);
                    }
                }),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Fire-forged Evoker
        // Start of Combat: Give your Dragons +2/+2. Improves permanently after you cast a
        // Tavern spell（金色：+4/+4 起，每次施放提升两次）。
        (
            "BG32_822",
            Script {
                start_of_combat: Some(|c, me| {
                    let counter = c.minion(me.eid).map_or(0, |m| m.counter);
                    let k = 2 * (me.g() + counter);
                    for e in c.friendly_where(me.side, |m| m.is(Races::DRAGON)) {
                        c.buff(e, k, k);
                    }
                }),
                on_event: Some(|c, me, e| {
                    if matches!(e, Event::SpellCast { side, tavern: true, .. } if *side == me.side)
                    {
                        c.counter_perm(me.side, me.eid, me.g());
                    }
                }),
                listens: ev::SPELL_CAST,
                flags: flag::IMPROVES,
                // "Start of Combat: Give your Dragons +2/+2. Improves permanently after you
                // cast a Tavern spell."
                shown: Some(|_, sh| {
                    let k = 2 * (sh.g() + sh.counter());
                    vec![k, k]
                }),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Shadowdancer
        // Taunt（数据）。Deathrattle: Get a Staff of Enrichment（金色：2 张）。
        (
            "BG32_891",
            Script {
                deathrattle: Some(|c, me| give_n(c, me.side, "BG28_886", me.g() as usize)),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Dream Inquisitor
        // Whenever you cast a Tavern spell, deal 1 damage to your hero and give your Demons
        // +1/+1（金色：Demons 部分 twice，伤害仍为 1）。
        (
            "BG32_892",
            Script {
                on_event: Some(|c, me, e| {
                    if !matches!(e, Event::SpellCast { side, tavern: true, .. } if *side == me.side)
                    {
                        return;
                    }
                    c.hero_damage(me.side, 1);
                    for _ in 0..me.g() {
                        for d in c.friendly_where(me.side, |m| m.is(Races::DEMON)) {
                            c.buff(d, 1, 1);
                        }
                    }
                }),
                listens: ev::SPELL_CAST,
                ..E
            },
        ),
        // ---------------------------------------------------------------- Divine Sparkbot
        // Taunt, Divine Shield（数据）。Deathrattle: Get a Sanctify（金色：2 张）。
        (
            "BG33_809",
            Script {
                deathrattle: Some(|c, me| give_n(c, me.side, "BG33_817", me.g() as usize)),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Wizened Captain
        // Whenever you cast a Tavern spell, give your Pirates +3/+2（金色：twice）。
        (
            "BG33_826",
            Script {
                on_event: Some(|c, me, e| {
                    if !matches!(e, Event::SpellCast { side, tavern: true, .. } if *side == me.side)
                    {
                        return;
                    }
                    for _ in 0..me.g() {
                        for p in c.friendly_where(me.side, |m| m.is(Races::PIRATE)) {
                            c.buff(p, 3, 2);
                        }
                    }
                }),
                listens: ev::SPELL_CAST,
                ..E
            },
        ),
        // ---------------------------------------------------------------- Bloodsnout Warlord
        // Whenever a friendly Rally minion attacks, this plays 3 Blood Gems on all your
        // minions（金色：6 颗）。
        (
            "BG33_884",
            Script {
                on_event: Some(|c, me, e| {
                    let Event::Attacks { side, attacker, .. } = e else {
                        return;
                    };
                    if *side != me.side
                        || !c
                            .minion(*attacker)
                            .is_some_and(|m| minion_has(m, Hook::Rally))
                    {
                        return;
                    }
                    gems_on_all(c, me.side, 3 * me.g());
                }),
                listens: ev::ATTACKS,
                ..E
            },
        ),
        // ---------------------------------------------------------------- Hog Watcher
        // Battlecry: Get a Blood Gem that also gives a Quilboar Divine Shield
        // （金色：2 张）。
        (
            "BG33_888",
            Script {
                battlecry: Some(|c, me, _| {
                    give_n(c, me.side, "BG20_GEM_DivineShield", me.g() as usize)
                }),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Primitive Painter
        // After you play a card from Tier 3 or below, give your Murlocs +4/+4
        // （金色：+8/+8，一次）。
        (
            "BG33_893",
            Script {
                on_event: Some(|c, me, e| {
                    let Event::CardPlayed { side, card, .. } = e else {
                        return;
                    };
                    if *side != me.side || db().get(*card).tier == 0 || db().get(*card).tier > 3 {
                        return;
                    }
                    for m in c.friendly_where(me.side, |m| m.is(Races::MURLOC)) {
                        c.buff(m, 4 * me.g(), 4 * me.g());
                    }
                }),
                listens: ev::CARD_PLAYED,
                ..E
            },
        ),
        // ---------------------------------------------------------------- Junk Jouster
        // After you Magnetize a minion, give your minions +5/+5（金色：+10/+10）。
        (
            "BG34_175",
            Script {
                on_event: Some(|c, me, e| {
                    if !matches!(e, Event::Magnetized { side, .. } if *side == me.side) {
                        return;
                    }
                    for t in c.friendly(me.side) {
                        c.buff(t, 5 * me.g(), 5 * me.g());
                    }
                }),
                listens: ev::MAGNETIZED,
                ..E
            },
        ),
        // ---------------------------------------------------------------- Wintergrasp Ghoul
        // Deathrattle: Get a Tomb Turning（金色：2 张）。
        (
            "BG34_694",
            Script {
                deathrattle: Some(|c, me| give_n(c, me.side, "BG34_888", me.g() as usize)),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Deepwater Chieftain
        // Battlecry and Deathrattle: Get a Deepwater Clan（金色：2 张）。
        (
            "BG35_143",
            Script {
                battlecry: Some(|c, me, _| give_n(c, me.side, "BG35_149", me.g() as usize)),
                deathrattle: Some(|c, me| give_n(c, me.side, "BG35_149", me.g() as usize)),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Void Pup Trainer
        // Battlecry: Give minions in the Tavern from Tier 3 and below +3/+3 this game
        // （金色：+6/+6）。
        // 语义（Lead 裁决）：当前 + 本局之后进入酒馆的 Tier≤3 随从都 +3/+3 的全局 aura。
        // 引擎 37.2 的 `PlayerStats::{tavern_tier_max, tavern_tier_atk, tavern_tier_hp}` 表达
        // 它；`bump_player_stat` 会把增量同步到当前酒馆（以及棋盘/手牌）里的实例。
        (
            "BG35_152",
            Script {
                battlecry: Some(|c, me, _| {
                    c.buff_tavern_tier(me.side, 3, 3 * me.g(), 3 * me.g());
                }),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Earthsong Shaman
        // Windfury（数据）。At the end of your turn, this plays a Blood Gem on your minions.
        // Repeat for each Bonus Keyword this has（金色：每次 2 颗）。
        (
            "BG35_431",
            Script {
                end_of_turn: Some(|c, me| {
                    let n = 1 + own_bonus_keywords(c, me.eid);
                    gems_on_all(c, me.side, me.g() * n);
                }),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Bristleback Bully
        // Taunt（数据）。Deathrattle: Get a Blood Gem that also gives a Quilboar Taunt
        // （金色：2 张）。
        (
            "BG35_432",
            Script {
                deathrattle: Some(|c, me| give_n(c, me.side, "BG20_GEM_Taunt", me.g() as usize)),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Redtusk Thornraiser
        // At the end of your turn, get a Blood Gem that also gives a Quilboar Reborn
        // （金色：2 张）。
        (
            "BG35_433",
            Script {
                end_of_turn: Some(|c, me| {
                    give_n(c, me.side, "BG20_GEM_Reborn", me.g() as usize)
                }),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Kangor's Apprentice
        // Deathrattle: Summon plain copies of your first 2 Mechs that died this combat
        // （金色：first 4）。
        (
            "BGS_012",
            Script {
                deathrattle: Some(|c, me| {
                    let cards: Vec<CardId> = c.cs[me.side]
                        .dead
                        .iter()
                        .filter(|d| d.races.intersects(Races::MECH))
                        .map(|d| db().normal_of(d.card))
                        .take(2 * me.g() as usize)
                        .collect();
                    let mut pos = me.pos;
                    for card in cards {
                        c.summon_card(me.side, pos, card, 1);
                        pos += 1;
                    }
                }),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Deflect-o-Bot
        // Divine Shield（数据）。Whenever you summon a Mech during combat, gain +2 Attack
        // and Divine Shield（金色：+4 Attack）。
        (
            "BGS_071",
            Script {
                on_event: Some(|c, me, e| {
                    let Event::Summoned { side, eid } = e else {
                        return;
                    };
                    if !c.combat || *side != me.side {
                        return;
                    }
                    if !c
                        .minion(*eid)
                        .is_some_and(|m| m.races.intersects(Races::MECH))
                    {
                        return;
                    }
                    c.buff(me.eid, 2 * me.g(), 0);
                    c.give_kw(me.eid, Kw::DIVINE_SHIELD);
                }),
                listens: ev::SUMMONED,
                ..E
            },
        ),
        // ---------------------------------------------------------------- Monstrous Macaw
        // Rally: Trigger your left-most Deathrattle (except this minion's)
        // （金色：twice）。
        (
            "BGS_078",
            Script {
                rally: Some(|c, me, _| {
                    for _ in 0..me.g() {
                        let left = c.boards[me.side]
                            .iter()
                            .find(|m| {
                                m.alive()
                                    && m.eid != me.eid
                                    && minion_has(m, Hook::Deathrattle)
                            })
                            .map(|m| m.eid);
                        let Some(t) = left else { return };
                        c.trigger_deathrattles(me.side, t);
                    }
                }),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Gentle Djinni
        // Taunt（数据）。Deathrattle: Get a random Elemental（金色：2 张）。
        (
            "BGS_121",
            Script {
                deathrattle: Some(|c, me| {
                    let tier = c.tier(me.side);
                    for _ in 0..me.g() {
                        let Some(x) = c.random_minion(|d| {
                            d.races.intersects(Races::ELEMENTAL) && d.tier <= tier
                        }) else {
                            return;
                        };
                        c.give_card(me.side, x);
                    }
                }),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Alleycat
        // Battlecry: Summon a 1/1 Cat（金色：a 2/2 Cat = 普通 token 的金色形态）。
        (
            "BG_CFM_315",
            Script {
                battlecry: Some(|c, me, _| {
                    summon_n(c, me, "BG_CFM_315t", 1, me.golden)
                }),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Ancestral Automaton
        // Has +3/+2 for each other Ancestral Automaton you've summoned this game (wherever this
        // is)；金色 +6/+4。属性在 `engine::bonus_of` 用 `PlayerStats::automatons_summoned`
        // 计算（`Ctx::summon` 计数 + `bump_player_stat` 重算棋盘/手牌/酒馆），本卡只需注册
        // 脚本（与 Eternal Knight 的 `("BG25_008", E)` 同模式）。
        ("BG_TTN_401", E),
        // ---------------------------------------------------------------- Echoing Roar
        // Give a friendly minion "At the end of your turn, gain +3/+3."
        // 以 attached enchantment 形式实现（同 Darkmoon 的 Gruul Rules），数值固定 +3/+3。
        (
            "BG28_814",
            Script {
                spell: Some(|c, me, t| {
                    if let Some(m) = c.minion_mut(t) {
                        m.attached.push(me.card);
                    }
                }),
                spell_target: TargetSpec::Friendly,
                end_of_turn: Some(|c, me| c.buff(me.eid, 3, 3)),
                // "Give a friendly minion \"At the end of your turn, gain +3/+3.\""
                shown: Some(|_, sh| vec![3 * sh.g(), 3 * sh.g()]),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Sanctify
        // Give your minions with Divine Shield +4 Attack.
        (
            "BG33_817",
            Script {
                spell: Some(|c, me, _| {
                    for e in c.friendly_where(me.side, |m| m.has(Kw::DIVINE_SHIELD)) {
                        c.spell_buff(me, e, 4, 0);
                    }
                }),
                // "Give your minions with Divine Shield +4 Attack."
                shown: Some(|c, sh| vec![4 + c.spell_extra(sh.side).0]),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Recurring Nightmare
        // Deathrattle: Give a different friendly Undead "Deathrattle: Summon a Recurring
        // Nightmare."（金色：Summon a Golden Recurring Nightmare.）
        //
        // 数据里没有对应的 enchantment 卡 id，所以用 `Minion::gained_dr` 挂本卡（金色时挂
        // 金色 id，让被挂的亡语知道要召唤金色随从）。同一张卡的 `deathrattle` 钩子要区分两种
        // 身份：死的是 Nightmare 本体（自己的卡就是本卡）-> 给别的亡灵挂亡语；死的是被挂亡语
        // 的其它亡灵 -> 召唤一个 Nightmare。用"死亡记录/在场卡"判断。
        // TODO(engine-372)：等 engine 的"合成亡语描述符"helper 落地后，换成显式描述符，
        // 以修掉「一个 Nightmare 身上又挂了另一个 Nightmare 的亡语」时两次都走 grant 分支的
        // 边角情况（见汇报）。
        (
            NIGHTMARE,
            Script {
                deathrattle: Some(|c, me| {
                    let is_nightmare = match c.minion(me.eid) {
                        Some(m) => db().normal_of(m.card) == cid(NIGHTMARE),
                        None => c
                            .dead_record(me.side, me.eid)
                            .is_some_and(|d| db().normal_of(d.card) == cid(NIGHTMARE)),
                    };
                    if is_nightmare {
                        let Some(t) = c.random_friendly_other(me, |m| m.is(Races::UNDEAD)) else {
                            return;
                        };
                        let card = if me.golden {
                            db().golden_of(cid(NIGHTMARE))
                        } else {
                            cid(NIGHTMARE)
                        };
                        if let Some(m) = c.minion_mut(t) {
                            m.gained_dr.push(card);
                        }
                    } else {
                        // 被挂上的亡语：召唤一个 Recurring Nightmare。
                        summon_n(c, me, NIGHTMARE, 1, me.golden);
                    }
                }),
                ..E
            },
        ),
        // ---------------------------------------------------------------- Deepwater Clan
        // Give a minion +2/+2. Give your Murlocs +2/+2.
        (
            "BG35_149",
            Script {
                spell: Some(|c, me, t| {
                    if c.find_any(t).is_some() {
                        spell_buff(c, me, t, 2, 2);
                    }
                    for e in c.friendly_where(me.side, |m| m.is(Races::MURLOC)) {
                        spell_buff(c, me, e, 2, 2);
                    }
                }),
                spell_target: TargetSpec::Friendly,
                // "Give a minion +2/+2. Give your Murlocs +2/+2."
                shown: Some(|c, sh| {
                    let (a, h) = c.spell_extra(sh.side);
                    let (a, h) = (2 + a, 2 + h);
                    vec![a, h, a, h]
                }),
                ..E
            },
        ),
    ]
}
