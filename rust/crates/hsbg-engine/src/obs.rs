//! Fixed-size observation encoding for RL (from one player's point of view).
//!
//! Output: `floats` (f32 features) and `cards` (i32 card indices for embedding tables, 0 = empty
//! slot, otherwise `CardId + 1`). Only information visible to the player is encoded: opponents
//! contribute public summaries and the warband this player saw in its last combat against them
//! (`Game::known_board`), never hands or boards it did not fight.
//!
//! fork 另加 [`observe_privileged`]（布局 v1）：训练侧 critic 的**特权**输入，带全部对手的真实
//! 战团 / 手牌 / 饰品 / 奥秘与共享卡池余量。**不得用于策略决策** —— 它含 learner 看不到的信息。

use crate::actions::{N_BOARD, N_CHOICE, N_HAND, N_SHOP};
use crate::cards::{CardId, db};
use crate::engine::{Game, Phase};
use crate::state::{Item, Minion, Pending};
use crate::types::{Kw, PlayerId, Races};

pub const MINION_F: usize = 8 + Kw::NAMES.len() + Races::COUNT;
/// Item header: present, is-minion, cost, locked, temporary, Choose-One-combined, frozen
/// (Tavern: frozen; hand: dies if played this turn, Tomb Turning), kept from last turn
/// (Tavern), marked (Tavern: Darkmoon Ticket; hand: linked group).
pub const ITEM_F: usize = 9 + MINION_F;
pub const GLOBAL_F: usize = 42 + Races::COUNT;
/// Active Quests shown (present, progress / goal each).
pub const N_QUESTS: usize = 3;
pub const QUEST_F: usize = 2;
/// Secrets in play shown: a player holds at most 5 (the Hearthstone limit; Akazamzarak's
/// four plus one from a trinket).
pub const N_SECRETS: usize = crate::state::MAX_SECRETS;
pub const OPP_F: usize = 9;
pub const N_OPP: usize = 7;
/// Opponent warband memory (last seen boards, 7 minions each).
pub const OPP_BOARD_F: usize = N_OPP * N_BOARD * MINION_F;
pub const PENDING_KINDS: usize = 9;

pub const OBS_FLOATS: usize = GLOBAL_F
    + N_QUESTS * QUEST_F
    + PENDING_KINDS
    + N_BOARD * MINION_F
    + N_HAND * ITEM_F
    + N_SHOP * ITEM_F
    + N_CHOICE * ITEM_F
    + N_OPP * OPP_F
    + OPP_BOARD_F;
/// hero, hero powers, Deity, source of the pending choice, board, hand, shop, choices, owned
/// trinkets (8), Quests with their Rewards, owned Rewards, Secrets, opponent heroes, opponent
/// last boards.
pub const OBS_CARDS: usize = 1
    + crate::actions::N_POWERS
    + 2
    + 3 * N_QUESTS
    + N_SECRETS
    + N_BOARD
    + N_HAND
    + N_SHOP
    + N_CHOICE
    + 8
    + N_OPP
    + N_OPP * N_BOARD;

// ─── 特权观测（fork 新增；布局登记在 docs/ENGINE.md）──────────────────────────
// 训练侧 critic 的输入，**不得用于策略决策**。长度、分段顺序、归一化一变就给 `PRIV_VERSION`
// 加一；下游按这些常量切片，不要在别处抄数字。

/// 特权观测布局的版本号。
pub const PRIV_VERSION: u32 = 1;
/// 全局段：酒馆等级 1..7 各等级随从的「卡池剩余 / 初始」、酒馆法术的「剩余 / 初始」、存活人数 / 8。
pub const PRIV_GLOBAL_F: usize = 7 + 1 + 1;
/// 每个对手的头部 16 维：存在、存活、血量 / 40、护甲 / 20、等级 / 6、金币 / 10、手牌数 / 10、
/// 战团数 / 7、是下个对手、是上个对手、名次 / 8、饰品数 / 8、上场胜、上场负、
/// 待选种类 / 9（编号同 `observe` 的 one-hot）、奥秘数 / 5。
pub const PRIV_OPP_HEAD_F: usize = 16;
/// 每个对手的浮点段：头部 + 当前战团（`N_BOARD × MINION_F`）+ 当前手牌（`N_HAND × ITEM_F`）。
pub const PRIV_OPP_F: usize = PRIV_OPP_HEAD_F + N_BOARD * MINION_F + N_HAND * ITEM_F;
/// 特权观测的浮点维数：`PRIV_GLOBAL_F + N_OPP × PRIV_OPP_F`。
pub const PRIV_FLOATS: usize = PRIV_GLOBAL_F + N_OPP * PRIV_OPP_F;
/// 每个对手的卡牌下标数：英雄、`N_POWERS` 个英雄技能、战团、手牌、饰品（最多 8）、奥秘。
pub const PRIV_OPP_CARDS: usize = 1 + crate::actions::N_POWERS + N_BOARD + N_HAND + 8 + N_SECRETS;
/// 特权观测的卡牌维数：`N_OPP × PRIV_OPP_CARDS`。
pub const PRIV_CARDS: usize = N_OPP * PRIV_OPP_CARDS;

fn card_index(c: CardId) -> i32 {
    c.idx() as i32 + 1
}

fn push_minion(f: &mut Vec<f32>, m: Option<&Minion>) {
    let Some(m) = m else {
        f.extend(std::iter::repeat_n(0.0, MINION_F));
        return;
    };
    f.push(1.0);
    f.push(m.atk as f32 / 10.0);
    f.push(m.hp as f32 / 10.0);
    f.push(m.max_hp as f32 / 10.0);
    f.push(m.tier as f32 / 6.0);
    f.push(m.golden as u8 as f32);
    f.push(m.attached.len() as f32 / 3.0);
    f.push(m.shield_hits as f32 / 3.0);
    for i in 0..Kw::NAMES.len() {
        f.push((m.kw.0 >> i & 1) as f32);
    }
    for i in 0..Races::COUNT {
        f.push((m.races.0 >> i & 1) as f32);
    }
}

fn push_item(f: &mut Vec<f32>, it: Option<&Item>, cost: i32, locked: u8, flags: [bool; 5]) {
    let [temp, comb, frozen, kept, marked] = flags.map(|b| b as u8 as f32);
    let head = |minion: f32| {
        [
            1.0,
            minion,
            cost as f32 / 5.0,
            locked as f32,
            temp,
            comb,
            frozen,
            kept,
            marked,
        ]
    };
    match it {
        None => f.extend(std::iter::repeat_n(0.0, ITEM_F)),
        Some(Item::Minion(m)) => {
            f.extend(head(1.0));
            push_minion(f, Some(m));
        }
        Some(Item::Spell { card, data }) => {
            f.extend(head(0.0));
            f.push(1.0);
            f.push(*data as f32 / 6.0);
            f.push(0.0);
            f.push(0.0);
            f.push(db().get(*card).tier as f32 / 6.0);
            f.extend(std::iter::repeat_n(0.0, MINION_F - 5));
        }
    }
}

/// The card that opened the pending choice (the Discover's source, the spell or minion
/// waiting for a target, the Choose One card); None for offers that have no source card.
fn pending_source(g: &Game, p: PlayerId) -> Option<CardId> {
    use crate::state::Continuation as C;
    let pl = &g.players[p];
    let minion = |eid: u32| pl.board.iter().find(|m| m.eid == eid).map(|m| m.card);
    match pl.pending.last()? {
        Pending::Discover { source, .. } => Some(*source),
        Pending::ChooseOne { card, .. } => Some(*card),
        Pending::Target { cont, .. } => match cont {
            C::Battlecry { eid, .. } | C::Activate { eid } => minion(*eid),
            C::Spell { card, .. } | C::Followup { card, .. } => Some(*card),
            C::AttachedBattlecry { card, .. } => Some(*card),
            C::HandSpell { hid, .. } => pl
                .hand
                .iter()
                .find(|h| h.hid == *hid)
                .map(|h| h.item.card()),
            C::HeroPower { slot, .. } => pl.powers.get(*slot as usize).map(|h| h.card),
        },
        _ => None,
    }
}

/// The kind of the top pending choice, 0 = none (`observe`'s one-hot over `PENDING_KINDS` and
/// the privileged observation's scalar share this numbering).
fn pending_kind(top: Option<&Pending>) -> usize {
    match top {
        None => 0,
        Some(Pending::HeroSelect { .. }) => 1,
        Some(Pending::Discover { .. }) => 2,
        Some(Pending::ChooseOne { .. }) => 3,
        Some(Pending::Target { .. }) => 4,
        Some(Pending::HeroPowerChoice { .. }) => 5,
        Some(Pending::Trinket { .. }) => 6,
        Some(Pending::Quest { .. }) => 7,
        Some(Pending::Timewarp { .. }) => 8,
    }
}

/// A hand card's five flags for `push_item`: temporary, Choose-One-combined, dies if played this
/// turn (Tomb Turning's Undead, engine `Minion::doomed_turn`, client enchantment BG34_888e — a
/// hand card is never frozen, the slot says it dies instead), kept (Tavern only: false here),
/// marked (hand: linked group).
fn hand_flags(g: &Game, h: &crate::state::HandCard) -> [bool; 5] {
    let doomed = h
        .item
        .as_minion()
        .is_some_and(|m| m.doomed_turn != 0 && m.doomed_turn == g.turn);
    [h.temporary, h.combined, doomed, false, h.group != 0]
}

pub struct Observation {
    pub floats: Vec<f32>,
    pub cards: Vec<i32>,
}

pub fn observe(g: &Game, p: PlayerId) -> Observation {
    observe_view(g, p, g.players[p].sees_all_boards)
}

/// The observation with the opponents' warbands in a given view (`Game::board_shown`).
pub fn observe_view(g: &Game, p: PlayerId, all: bool) -> Observation {
    let pl = &g.players[p];
    let mut f: Vec<f32> = Vec::with_capacity(OBS_FLOATS);
    let mut c: Vec<i32> = Vec::with_capacity(OBS_CARDS);

    // ---- global
    let alive = g.alive_count();
    f.extend([
        g.turn as f32 / 20.0,
        (g.phase == Phase::HeroSelect) as u8 as f32,
        (g.phase == Phase::GameOver) as u8 as f32,
        alive as f32 / 8.0,
        pl.alive as u8 as f32,
        pl.health as f32 / 40.0,
        pl.armor as f32 / 20.0,
        pl.gold as f32 / 10.0,
        pl.max_gold_bonus as f32 / 5.0,
        pl.gold_next_turn as f32 / 5.0,
        pl.tier as f32 / 6.0,
        g.upgrade_price(p) as f32 / 10.0,
        g.refresh_price(p) as f32 / 2.0,
        g.minion_price(p) as f32 / 3.0,
        pl.free_refreshes as f32 / 3.0,
        pl.is_frozen() as u8 as f32,
        g.hero_power_usable(p, 0) as u8 as f32,
        g.hero_power_price(p, 0).unwrap_or(0) as f32 / 5.0,
        pl.powers.first().map_or(0, |h| h.uses_game) as f32 / 5.0,
        g.hero_power_usable(p, 1) as u8 as f32,
        g.hero_power_price(p, 1).unwrap_or(0) as f32 / 5.0,
        pl.powers.get(1).map_or(0, |h| h.uses_game) as f32 / 5.0,
        g.can_dark_gift(p) as u8 as f32,
        pl.dark_gift_uses as f32 / 3.0,
        pl.trinkets.len() as f32 / 2.0,
        pl.deity.as_ref().map(|d| d.atk).unwrap_or(0) as f32 / 10.0,
        pl.deity.as_ref().map(|d| d.hp).unwrap_or(0) as f32 / 10.0,
        pl.stats.won_last as u8 as f32,
        pl.stats.lost_last as u8 as f32,
        pl.stats.spell_atk as f32 / 5.0,
        pl.stats.spell_hp as f32 / 5.0,
        pl.stats.gem_atk as f32 / 5.0,
        pl.stats.gem_hp as f32 / 5.0,
        pl.board.len() as f32 / 7.0,
        pl.hand.len() as f32 / 10.0,
        pl.deity.is_some() as u8 as f32,
        pl.hand_queue.len() as f32 / 5.0,
        pl.next_is_ghost as u8 as f32,
        pl.stats.tavern_atk as f32 / 10.0,
        pl.stats.tavern_hp as f32 / 10.0,
        pl.effects.len() as f32 / 5.0,
        // Chronum to spend in an open Timewarp visit, else the Chronum saved for the next.
        match pl.pending.last() {
            Some(Pending::Timewarp { chronum, .. }) => *chronum,
            _ => pl.chronum_saved,
        } as f32
            / 4.0,
    ]);
    for i in 0..Races::COUNT {
        f.push((g.lobby_races.0 >> i & 1) as f32);
    }

    // ---- active Quests
    for i in 0..N_QUESTS {
        match pl.quests.get(i) {
            Some(q) => f.extend([1.0, q.progress as f32 / q.goal.max(1) as f32]),
            None => f.extend([0.0; QUEST_F]),
        }
    }
    // ---- pending choice
    let kind = pending_kind(pl.pending.last());
    for i in 0..PENDING_KINDS {
        f.push((i == kind) as u8 as f32);
    }

    c.push(pl.hero.map(card_index).unwrap_or(0));
    for slot in 0..crate::actions::N_POWERS {
        c.push(pl.powers.get(slot).map(|h| card_index(h.card)).unwrap_or(0));
    }
    c.push(pl.deity.as_ref().map(|d| card_index(d.card)).unwrap_or(0));
    c.push(pending_source(g, p).map(card_index).unwrap_or(0));
    for i in 0..N_QUESTS {
        let q = pl.quests.get(i);
        c.push(q.map(|q| card_index(q.card)).unwrap_or(0));
        c.push(q.map(|q| card_index(q.reward)).unwrap_or(0));
        c.push(pl.rewards.get(i).map(|r| card_index(*r)).unwrap_or(0));
    }
    for i in 0..N_SECRETS {
        c.push(pl.secrets.get(i).map(|x| card_index(*x)).unwrap_or(0));
    }

    // ---- board
    for i in 0..N_BOARD {
        let m = pl.board.get(i);
        push_minion(&mut f, m);
        c.push(m.map(|m| card_index(m.card)).unwrap_or(0));
    }
    // ---- hand
    for i in 0..N_HAND {
        let h = pl.hand.get(i);
        // Playing a hand card costs nothing, and the client reports 0 for a card in hand: the cost
        // float of a hand item is 0 (which the client never fed).
        push_item(
            &mut f,
            h.map(|h| &h.item),
            0,
            h.map(|h| h.locked).unwrap_or(0),
            h.map(|h| hand_flags(g, h)).unwrap_or_default(),
        );
        c.push(h.map(|h| card_index(h.item.card())).unwrap_or(0));
    }
    // ---- shop (Silas Darkmoon's tickets are kept on his power)
    let silas = crate::cardid!("TB_BaconShop_HP_101");
    let tickets: &[i32] = pl.power_of(silas).map_or(&[], |h| &h.values);
    for i in 0..N_SHOP {
        let s = pl.shop.get(i);
        // The price this card would cost now (per-card overrides and discounts included).
        let cost = g.slot_price(p, i).map_or(0, |x| x.0);
        let flags = s.map_or([false; 5], |s| {
            [
                false,
                false,
                s.frozen,
                s.kept,
                tickets.contains(&(s.sid as i32)),
            ]
        });
        push_item(&mut f, s.map(|s| &s.item), cost, 0, flags);
        c.push(s.map(|s| card_index(s.item.card())).unwrap_or(0));
    }
    // ---- pending options
    let mut opts: Vec<(Option<Item>, i32, i32)> = vec![];
    match pl.pending.last() {
        Some(Pending::HeroSelect { options }) | Some(Pending::HeroPowerChoice { options, .. }) => {
            for h in options {
                opts.push((None, card_index(*h), 0));
            }
        }
        Some(Pending::Discover { options, .. }) => {
            for it in options {
                opts.push((Some(it.clone()), card_index(it.card()), 0));
            }
        }
        Some(Pending::ChooseOne { card, .. }) => {
            opts.push((None, card_index(*card), 0));
            opts.push((None, card_index(*card), 0));
        }
        Some(Pending::Target { options, .. }) => {
            for e in options {
                let found = pl
                    .board
                    .iter()
                    .find(|m| m.eid == *e)
                    .map(|m| Item::Minion(m.clone()))
                    .or_else(|| pl.shop.iter().find(|s| s.sid == *e).map(|s| s.item.clone()))
                    .or_else(|| pl.hand.iter().find(|h| h.hid == *e).map(|h| h.item.clone()));
                let ci = found.as_ref().map(|i| card_index(i.card())).unwrap_or(0);
                opts.push((found, ci, 0));
            }
        }
        Some(Pending::Trinket { options, .. }) => {
            for t in options {
                opts.push((
                    Some(Item::spell(*t)),
                    card_index(*t),
                    g.trinket_price(p, *t),
                ));
            }
        }
        Some(Pending::Quest { options, .. }) => {
            // Card slot = the reward; the quest's goal stands in for the cost.
            for (q, r) in options {
                opts.push((
                    Some(Item::spell(*r)),
                    card_index(*r),
                    crate::content::quest_goal(g.lobby_races, *q, *r),
                ));
            }
        }
        Some(Pending::Timewarp { options, .. }) => {
            // The cards with their Chronum cost, then the "leave" option (present, no card).
            for (it, cost) in options {
                opts.push((Some(it.clone()), card_index(it.card()), *cost));
            }
            opts.push((None, 0, 0));
        }
        None => {}
    }
    for i in 0..N_CHOICE {
        let o = opts.get(i);
        let item = o.and_then(|(it, _, _)| it.as_ref());
        if o.is_some() && item.is_none() {
            let mut v = vec![1.0];
            v.extend(std::iter::repeat_n(0.0, ITEM_F - 1));
            f.extend(v);
        } else {
            push_item(&mut f, item, o.map(|x| x.2).unwrap_or(0), 0, [false; 5]);
        }
        c.push(o.map(|x| x.1).unwrap_or(0));
    }
    // ---- owned trinkets
    for i in 0..8 {
        c.push(pl.trinkets.get(i).map(|t| card_index(*t)).unwrap_or(0));
    }
    // ---- opponents (public info)
    let others: Vec<PlayerId> = (1..g.players.len())
        .map(|k| (p + k) % g.players.len())
        .take(N_OPP)
        .collect();
    for i in 0..N_OPP {
        match others.get(i).map(|o| &g.players[*o]) {
            Some(o) if g.phase == Phase::HeroSelect && !all => {
                f.extend([
                    1.0,
                    o.alive as u8 as f32,
                    1.0,
                    0.0,
                    1.0 / 6.0,
                    0.0,
                    0.0,
                    0.0,
                    0.0,
                ]);
                c.push(0);
            }
            Some(o) => {
                f.extend([
                    1.0,
                    o.alive as u8 as f32,
                    o.health as f32 / 40.0,
                    o.armor as f32 / 20.0,
                    o.tier as f32 / 6.0,
                    g.board_shown(p, o.id, all).0.len() as f32 / 7.0,
                    o.placement as f32 / 8.0,
                    (pl.last_opponent == Some(o.id)) as u8 as f32,
                    (pl.next_opponent == Some(o.id)) as u8 as f32,
                ]);
                c.push(o.hero.map(card_index).unwrap_or(0));
            }
            None => {
                f.extend(std::iter::repeat_n(0.0, OPP_F));
                c.push(0);
            }
        }
    }
    for i in 0..N_OPP {
        // Only what this player saw in its last combat against the opponent.
        let board = others.get(i).map(|o| g.board_shown(p, *o, all).0);
        for j in 0..N_BOARD {
            let m = board.and_then(|b| b.get(j));
            push_minion(&mut f, m);
            c.push(m.map(|m| card_index(m.card)).unwrap_or(0));
        }
    }
    debug_assert_eq!(f.len(), OBS_FLOATS);
    debug_assert_eq!(c.len(), OBS_CARDS);
    Observation {
        floats: f,
        cards: c,
    }
}

/// 训练侧 critic 的**特权**观测（fork 新增，布局 v1 = [`PRIV_VERSION`]）。**不得用于策略决策**：
/// 它带着 learner 看不到的信息。
///
/// 浮点段 [`PRIV_FLOATS`] = 4,440，依次：
///
/// 1. 全局 [`PRIV_GLOBAL_F`] = 9 维：酒馆等级 1..7 各等级随从在共享卡池里的「剩余 / 初始」
///    张数（初始为 0 填 0）、酒馆法术的「剩余 / 初始」（与 [`Game::spell_copies_left`] 同口径：
///    任何酒馆与手牌里的法术算已发出）、存活人数 / 8；
/// 2. `N_OPP` = 7 个对手，顺序与 [`observe`] 相同（`(p + k) % n`，k = 1..），每个
///    [`PRIV_OPP_F`] = 633 维：头部 [`PRIV_OPP_HEAD_F`] = 16 维（见常量的注释）、当前战团
///    `N_BOARD × MINION_F`、当前手牌 `N_HAND × ITEM_F`（cost 取卡表里的真实费用；learner 自己
///    的手牌在 `observe` 里记 0）。
///
/// 卡牌段 [`PRIV_CARDS`] = 231：每个对手 33 个 = 英雄、`N_POWERS` 个英雄技能、战团 7、手牌 10、
/// 饰品 8、奥秘 `N_SECRETS`；下标同样是 `CardId + 1`，空槽 0。
///
/// 不存在的座位整块填零。**不含**对手酒馆的内容（下一次商店）等属于未来的信息。纯函数：
/// 不改状态，不消耗随机数。
pub fn observe_privileged(g: &Game, p: PlayerId) -> Observation {
    let pl = &g.players[p];
    let mut f: Vec<f32> = Vec::with_capacity(PRIV_FLOATS);
    let mut c: Vec<i32> = Vec::with_capacity(PRIV_CARDS);

    // ---- 全局：共享卡池余量 + 存活人数
    for (remaining, initial) in minion_pool_by_tier(g) {
        f.push(pool_ratio(remaining, initial));
    }
    let (remaining, initial) = spell_pool(g);
    f.push(pool_ratio(remaining, initial));
    f.push(g.alive_count() as f32 / 8.0);

    // ---- 对手（真实状态；顺序同 observe）
    let others: Vec<PlayerId> = (1..g.players.len())
        .map(|k| (p + k) % g.players.len())
        .take(N_OPP)
        .collect();
    for o in others.iter().map(|o| &g.players[*o]) {
        f.extend([
            1.0,
            o.alive as u8 as f32,
            o.health as f32 / 40.0,
            o.armor as f32 / 20.0,
            o.tier as f32 / 6.0,
            o.gold as f32 / 10.0,
            o.hand.len() as f32 / 10.0,
            o.board.len() as f32 / 7.0,
            (pl.next_opponent == Some(o.id)) as u8 as f32,
            (pl.last_opponent == Some(o.id)) as u8 as f32,
            o.placement as f32 / 8.0,
            o.trinkets.len() as f32 / 8.0,
            o.stats.won_last as u8 as f32,
            o.stats.lost_last as u8 as f32,
            pending_kind(o.pending.last()) as f32 / 9.0,
            o.secrets.len() as f32 / 5.0,
        ]);
        c.push(o.hero.map(card_index).unwrap_or(0));
        for slot in 0..crate::actions::N_POWERS {
            c.push(o.powers.get(slot).map(|h| card_index(h.card)).unwrap_or(0));
        }
        // 当前战团
        for i in 0..N_BOARD {
            let m = o.board.get(i);
            push_minion(&mut f, m);
            c.push(m.map(|m| card_index(m.card)).unwrap_or(0));
        }
        // 当前手牌：cost 用卡表里的真实费用
        for i in 0..N_HAND {
            let h = o.hand.get(i);
            let cost = h.map_or(0, |h| db().get(h.item.card()).cost);
            push_item(
                &mut f,
                h.map(|h| &h.item),
                cost,
                h.map_or(0, |h| h.locked),
                h.map(|h| hand_flags(g, h)).unwrap_or_default(),
            );
            c.push(h.map(|h| card_index(h.item.card())).unwrap_or(0));
        }
        // 饰品（最多 8 个）、奥秘
        for i in 0..8 {
            c.push(o.trinkets.get(i).map(|t| card_index(*t)).unwrap_or(0));
        }
        for i in 0..N_SECRETS {
            c.push(o.secrets.get(i).map(|x| card_index(*x)).unwrap_or(0));
        }
    }
    // 不存在的对手：整块填零
    f.extend(std::iter::repeat_n(0.0, PRIV_FLOATS - f.len()));
    c.extend(std::iter::repeat_n(0, PRIV_CARDS - c.len()));
    debug_assert_eq!(f.len(), PRIV_FLOATS);
    debug_assert_eq!(c.len(), PRIV_CARDS);
    Observation {
        floats: f,
        cards: c,
    }
}

/// 共享卡池里一段的「剩余 / 初始」：初始为 0（这一段在大厅里没有牌）时填 0。
fn pool_ratio(remaining: u64, initial: u64) -> f32 {
    if initial == 0 {
        0.0
    } else {
        (remaining as f32 / initial as f32).clamp(0.0, 1.0)
    }
}

/// 酒馆等级 1..7 各等级随从在共享卡池里的（剩余, 初始）张数。只数大厅 `universe` 里的牌：
/// 初始 = 该等级每卡张数（与 `flow.rs::Game::new` 建池、`invariants::pool_balance` 同一算式），
/// 剩余 = `pool.counts`。
fn minion_pool_by_tier(g: &Game) -> [(u64, u64); 7] {
    let d = db();
    let mut out = [(0u64, 0u64); 7];
    for &card in &g.universe {
        let tier = d.get(card).tier;
        if !(1..=7).contains(&tier) {
            continue;
        }
        let i = usize::from(tier - 1);
        out[i].0 += u64::from(g.pool.get(card));
        out[i].1 += u64::from(g.cfg.pool_copies_by_tier[i.min(6)]);
    }
    out
}

/// 酒馆法术的（剩余, 初始）：对 `spell_universe` 里的每张法术取「该等级份数 − 任何酒馆与手牌
/// 里的份数」之和（与 [`Game::spell_copies_left`] 同一口径；打出、弃掉、刷掉的法术自行回池）。
fn spell_pool(g: &Game) -> (u64, u64) {
    // 一趟数完所有酒馆与手牌里的牌，再逐张法术取「总份数 − 在外份数」。
    let mut out = vec![0u64; db().len()];
    for pl in &g.players {
        for card in pl
            .shop
            .iter()
            .map(|s| s.item.card())
            .chain(pl.hand.iter().map(|h| h.item.card()))
        {
            out[card.idx()] += 1;
        }
    }
    let mut remaining = 0u64;
    let mut initial = 0u64;
    for &card in &g.spell_universe {
        let tier = usize::from(db().get(card).tier);
        if tier == 0 || tier > 7 {
            continue;
        }
        let total = u64::from(g.cfg.spell_copies_by_tier[tier.min(6) - 1]);
        initial += total;
        remaining += total.saturating_sub(out[card.idx()]);
    }
    (remaining, initial)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::actions::Action;
    use crate::bot;
    use crate::config::RulesConfig;

    /// 过了英雄选择的一局（每个座位选 0 号英雄），第 1 回合招募阶段。
    fn recruit_game(seed: u64, cfg: RulesConfig) -> Game {
        let mut g = Game::new(seed, cfg);
        for p in 0..g.players.len() {
            g.apply(p, Action::Choose(0)).unwrap();
        }
        assert_eq!(g.phase, Phase::Recruit);
        g
    }

    #[test]
    fn privileged_layout_constants() {
        // 布局 v1 的契约（docs/ENGINE.md「特权观测」）：数字一变就是布局变更。
        assert_eq!(PRIV_VERSION, 1);
        assert_eq!(MINION_F, 31);
        assert_eq!(ITEM_F, 40);
        assert_eq!(PRIV_GLOBAL_F, 9);
        assert_eq!(PRIV_OPP_HEAD_F, 16);
        assert_eq!(PRIV_OPP_F, 633);
        assert_eq!(PRIV_OPP_CARDS, 33);
        assert_eq!(PRIV_FLOATS, 4_440);
        assert_eq!(PRIV_CARDS, 231);
        let g = Game::new(1, RulesConfig::default());
        for p in 0..g.players.len() {
            let o = observe_privileged(&g, p);
            assert_eq!(o.floats.len(), PRIV_FLOATS);
            assert_eq!(o.cards.len(), PRIV_CARDS);
        }
    }

    #[test]
    fn privileged_is_deterministic_and_leaves_the_state_alone() {
        let mut g = recruit_game(2, RulesConfig::default());
        bot::play_turn(&mut g, 1);
        let before = serde_json::to_string(&g).unwrap();
        let a = observe_privileged(&g, 0);
        let b = observe_privileged(&g, 0);
        let c = observe(&g, 0);
        assert_eq!(a.floats, b.floats);
        assert_eq!(a.cards, b.cards);
        assert!(a.floats.iter().all(|x| x.is_finite()));
        assert!(
            a.cards
                .iter()
                .all(|&x| (0..db().len() + 1).contains(&(x as usize))),
            "卡牌下标必须是 CardId + 1（空槽 0）"
        );
        // 纯函数：状态（含随机流）逐字节不变
        assert_eq!(serde_json::to_string(&g).unwrap(), before);
        // 普通观测不受影响
        assert_eq!(c.floats.len(), OBS_FLOATS);
        assert_eq!(c.cards.len(), OBS_CARDS);
    }

    #[test]
    fn privileged_sees_opponent_warband_and_hand_that_observe_does_not() {
        let mut g = recruit_game(3, RulesConfig::default());
        bot::play_turn(&mut g, 1);
        assert!(
            !g.players[1].board.is_empty(),
            "1 号座位第 1 回合应买到随从"
        );
        // 手牌段从空开始（英雄开局给的牌与本用例无关）。
        g.players[1].hand.clear();
        let obs0 = observe(&g, 0);
        let priv0 = observe_privileged(&g, 0);

        // 改对手战团：learner 自己的状态没动，`observe` 逐位不变；特权观测的对手 0 块变了。
        g.players[1].board[0].add_stats(5, 5);
        let obs1 = observe(&g, 0);
        let priv1 = observe_privileged(&g, 0);
        assert_eq!(obs0.floats, obs1.floats, "observe 不含对手的当前战团");
        assert_eq!(obs0.cards, obs1.cards);
        assert_ne!(priv0.floats, priv1.floats, "特权观测应反映对手战团的变化");
        assert_eq!(priv0.cards, priv1.cards, "卡没换，卡牌段不变");
        let head = PRIV_GLOBAL_F + PRIV_OPP_HEAD_F;
        // 攻击 / 血量 / 最大血量各 +5（特征按 /10 存，即各 +0.5）
        for i in 1..4 {
            assert!(
                ((priv1.floats[head + i] - priv0.floats[head + i]) - 0.5).abs() < 1e-5,
                "特征 {}: {} -> {}",
                head + i,
                priv0.floats[head + i],
                priv1.floats[head + i]
            );
        }
        // 变化只落在对手 0 块里：全局段与其余 6 块逐位不变
        assert_eq!(priv0.floats[..PRIV_GLOBAL_F], priv1.floats[..PRIV_GLOBAL_F]);
        assert_eq!(
            priv0.floats[PRIV_GLOBAL_F + PRIV_OPP_F..],
            priv1.floats[PRIV_GLOBAL_F + PRIV_OPP_F..]
        );

        // 给对手一张手牌：`observe` 依旧不变，特权观测的手牌段与头部计数变了。
        g.with_recruit(1, |c| {
            c.give_card(0, crate::cards::cid("BG25_001")).unwrap();
        });
        assert!(!g.players[1].hand.is_empty());
        let obs2 = observe(&g, 0);
        let priv2 = observe_privileged(&g, 0);
        assert_eq!(obs1.floats, obs2.floats, "observe 不含对手手牌");
        assert_eq!(obs1.cards, obs2.cards);
        let base = PRIV_GLOBAL_F;
        assert_eq!(priv2.floats[base + 6], 1.0 / 10.0, "手牌数 / 10");
        assert_eq!(priv1.floats[base + 6], 0.0);
        let hand = base + PRIV_OPP_HEAD_F + N_BOARD * MINION_F;
        assert_eq!(priv2.floats[hand], 1.0, "手牌第 0 格：存在");
        assert_eq!(priv1.floats[hand], 0.0);
        // cost = 卡表里的真实费用 / 5
        assert_eq!(
            priv2.floats[hand + 2],
            db().get(crate::cards::cid("BG25_001")).cost as f32 / 5.0
        );
        assert_eq!(
            priv2.cards[1 + crate::actions::N_POWERS + N_BOARD],
            card_index(crate::cards::cid("BG25_001"))
        );
    }

    #[test]
    fn privileged_has_nothing_of_the_opponents_shops() {
        let mut g = recruit_game(4, RulesConfig::default());
        let shop_len = g.players[1].shop.len();
        assert!(shop_len > 0);
        let before = observe_privileged(&g, 0);
        // 拿走对手酒馆里的随从（直接改字段，`pool.counts` 不动）：特权观测逐位不变 ——
        // 对手的酒馆（下一次商店）不在观测里。
        g.players[1].shop.retain(|s| s.item.as_minion().is_none());
        assert!(
            g.players[1].shop.len() < shop_len,
            "第 1 回合的酒馆里应有随从"
        );
        let after = observe_privileged(&g, 0);
        assert_eq!(before.floats, after.floats);
        assert_eq!(before.cards, after.cards);
    }

    #[test]
    fn privileged_spell_ratio_follows_spell_copies_left() {
        // 酒馆法术没有 `pool.counts`：「剩余」= 等级份数 − 任何酒馆与手牌里的份数
        // （`Game::spell_copies_left` 的口径）。一张法术进了某个酒馆，全局段的比值就少一份。
        let mut g = recruit_game(8, RulesConfig::default());
        let spell = *g
            .spell_universe
            .iter()
            .find(|c| g.spell_copies_left(**c) > 0)
            .expect("应有还剩份数的酒馆法术");
        let (rem0, init) = spell_pool(&g);
        assert!(init > 0);
        let sid = g.alloc_eid();
        g.players[1]
            .shop
            .push(crate::state::ShopSlot::new(sid, Item::spell(spell)));
        let (rem1, init1) = spell_pool(&g);
        assert_eq!((rem0 - rem1, init1), (1, init));
        assert_eq!(observe_privileged(&g, 0).floats[7], pool_ratio(rem1, init1));
        assert_eq!(
            observe_privileged(&g, 0).floats[7],
            (rem0 - 1) as f32 / init as f32
        );
    }

    #[test]
    fn privileged_global_segment_tracks_the_shared_pool() {
        // 建池之后、发牌之前：各等级与法术的余量比只能是 1（该等级没有牌则是 0）。
        let at_start = observe_privileged(&Game::new(5, RulesConfig::default()), 0);
        for (i, x) in at_start.floats[..PRIV_GLOBAL_F - 1].iter().enumerate() {
            assert!(*x == 1.0 || *x == 0.0, "段 {i}: {x}");
        }
        assert_eq!(at_start.floats[PRIV_GLOBAL_F - 1], 1.0, "8 人存活 / 8");

        let g = recruit_game(5, RulesConfig::default());
        let o = observe_privileged(&g, 0);
        // 发过牌之后余量只会下降，且至少有一个等级确实下降了
        assert!(
            o.floats[..PRIV_GLOBAL_F - 1]
                .iter()
                .zip(&at_start.floats[..PRIV_GLOBAL_F - 1])
                .any(|(a, b)| a < b)
        );
        for i in 0..PRIV_GLOBAL_F - 1 {
            assert!(o.floats[i] <= at_start.floats[i] + 1e-7, "段 {i}");
        }
        // 与不变量检查同一口径：初始张数逐张相同，卡池剩余不超过「持有」
        let (held, initial) = crate::invariants::pool_balance(&g);
        let by_tier = minion_pool_by_tier(&g);
        assert_eq!(by_tier.iter().map(|x| x.1).sum::<u64>(), initial);
        assert!(by_tier.iter().map(|x| x.0).sum::<u64>() <= held);
        for (i, (rem, init)) in by_tier.into_iter().enumerate() {
            assert_eq!(o.floats[i], pool_ratio(rem, init));
        }
        let (rem, init) = spell_pool(&g);
        assert!(init > 0, "大厅里应有酒馆法术");
        assert_eq!(o.floats[7], pool_ratio(rem, init));
    }

    #[test]
    fn privileged_opponent_blocks_follow_the_observe_order_and_fill_gaps_with_zero() {
        // 2 人局：只有 1 个对手，其余 6 块全零
        let cfg = RulesConfig {
            num_players: 2,
            ..RulesConfig::default()
        };
        let g = recruit_game(6, cfg);
        let o = observe_privileged(&g, 0);
        let foe = &g.players[1];
        let base = PRIV_GLOBAL_F;
        assert_eq!(o.floats[base], 1.0, "存在");
        assert_eq!(o.floats[base + 1], 1.0, "存活");
        assert_eq!(o.floats[base + 2], foe.health as f32 / 40.0);
        assert_eq!(o.floats[base + 6], foe.hand.len() as f32 / 10.0);
        assert_eq!(o.floats[base + 7], foe.board.len() as f32 / 7.0);
        assert_eq!(
            o.floats[base + 13],
            pending_kind(foe.pending.last()) as f32 / 9.0
        );
        assert_eq!(o.floats[base + 15], foe.secrets.len() as f32 / 5.0);
        assert_eq!(o.cards[0], card_index(foe.hero.unwrap()));
        for i in 1..N_OPP {
            let fb = base + i * PRIV_OPP_F;
            assert!(o.floats[fb..fb + PRIV_OPP_F].iter().all(|x| *x == 0.0));
            let cb = i * PRIV_OPP_CARDS;
            assert!(o.cards[cb..cb + PRIV_OPP_CARDS].iter().all(|x| *x == 0));
        }

        // 8 人局：7 块都在，顺序 (p + k) % n，与 `observe` 的对手顺序一致
        let g8 = recruit_game(7, RulesConfig::default());
        let o8 = observe_privileged(&g8, 3);
        let plain = observe(&g8, 3);
        let opp_heroes_at = OBS_CARDS - N_OPP - N_OPP * N_BOARD;
        for k in 1..=N_OPP {
            let seat = (3 + k) % g8.players.len();
            let foe = &g8.players[seat];
            let fb = PRIV_GLOBAL_F + (k - 1) * PRIV_OPP_F;
            assert_eq!(o8.floats[fb], 1.0);
            assert_eq!(o8.floats[fb + 2], foe.health as f32 / 40.0);
            assert_eq!(
                o8.floats[fb + 14],
                pending_kind(foe.pending.last()) as f32 / 9.0
            );
            assert_eq!(
                o8.cards[(k - 1) * PRIV_OPP_CARDS],
                card_index(foe.hero.unwrap())
            );
            assert_eq!(
                o8.cards[(k - 1) * PRIV_OPP_CARDS],
                plain.cards[opp_heroes_at + k - 1],
                "对手 {k} 的英雄卡应与 observe 同序"
            );
        }
    }
}
