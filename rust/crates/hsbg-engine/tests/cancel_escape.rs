//! `legal_mask` 的 `A_CANCEL` 逃生口：只对「付费饰品单一个都买不起」放行。
//!
//! 契约：`legal_mask` 允许的动作一定被 `apply` 接受。2026-11-08 的空 mask 死锁修复把条件
//! 写成了「任何待选只要一个选项都点不了就放行 `A_CANCEL`」，而 `recruit.rs::cancel` 只对
//! 付费饰品单返回 `Ok`，其余一律报 `nothing to cancel` —— 英雄选择等无可选项的待选于是出现
//! 「mask 说合法、`apply` 报错」（`cards_diagnostics.rs` 自 2026-11-16 起失败的根因）。
//! 2026-11-23 把逃生口收窄成与 `cancel` 逐字对应，本文件把两侧钉死：
//!
//! 1. 非饰品的「无可选项」待选 → mask 如实全 False，`apply(Cancel)` 报错（两侧一致）；
//! 2. 付费饰品单全买不起（常规单与替换单）→ mask 含 `A_CANCEL`，且 `apply` 成功、该单被移除；
//! 3. 买得起的 / 免费的饰品单、恒有「离开」项的 Timewarp → 不放行 `A_CANCEL`；
//! 4. 可取消的目标选择（法术 / 英雄技能 / 激活）照旧放行；
//! 5. 全 bot 对局里每个待选决策点：mask 允许的每个动作在副本上都被 `apply` 接受。

use hsbg_engine::RulesConfig;
use hsbg_engine::actions::{A_CANCEL, A_CHOOSE, Action, N_ACTIONS};
use hsbg_engine::bot;
use hsbg_engine::cards::{CardId, CardKind, cid, db};
use hsbg_engine::engine::{Game, Phase};
use hsbg_engine::state::{Continuation, Item, Pending};

/// 一个受支持的反事实配置：大厅里没有任何可选英雄（全部被禁）。此时每个座位的
/// `HeroSelect` 选项为空 —— 与 `cards_diagnostics.rs` 同一构造。
fn empty_hero_lobby() -> RulesConfig {
    RulesConfig {
        num_players: 2,
        guaranteed_heroes: vec![],
        hero_bans: db()
            .iter()
            .filter(|c| c.kind == CardKind::Hero)
            .map(|c| c.id.clone())
            .collect(),
        record_log: false,
        ..RulesConfig::default()
    }
}

/// 过了英雄选择的一局（每个座位选 0 号英雄），第 1 回合招募阶段。
fn recruit_game(seed: u64) -> Game {
    let mut g = Game::new(seed, RulesConfig::default());
    for p in 0..8 {
        g.apply(p, Action::Choose(0)).unwrap();
    }
    assert_eq!(g.phase, Phase::Recruit);
    assert_eq!(g.turn, 1);
    g
}

/// 一张有正费用的饰品（本大厅饰品宇宙里的第一张）。
fn dear_trinket(g: &Game) -> CardId {
    *g.trinket_universe
        .iter()
        .find(|t| db().get(**t).cost > 0)
        .expect("饰品宇宙里应有有费用的饰品")
}

/// 契约检查：`p` 的 mask 里允许的每个动作（含 `A_CANCEL`）在局面副本上都被 `apply` 接受。
/// 原局面不被改动。返回 mask 供各用例继续断言。
fn check_mask_matches_apply(g: &Game, p: usize, what: &str) -> Vec<bool> {
    let mask = g.legal_mask(p);
    assert_eq!(mask.len(), N_ACTIONS);
    let mut h = g.clone();
    assert_eq!(
        mask[A_CANCEL],
        h.apply(p, Action::Cancel).is_ok(),
        "{what}: mask 与 apply 对 A_CANCEL 不一致"
    );
    for (a, ok) in mask.iter().enumerate() {
        if *ok {
            let mut h = g.clone();
            let r = h.apply_index(p, a);
            assert!(r.is_ok(), "{what}: mask 允许动作 {a}，apply 却拒绝：{r:?}");
        }
    }
    mask
}

#[test]
fn hero_choice_without_options_is_an_all_false_mask_not_a_cancel() {
    // 真实路径：`Game::new` 在没有可选英雄的大厅里发出空的英雄选择单。
    let cfg = empty_hero_lobby();
    let mut g = Game::new(4601, cfg);
    assert!(matches!(
        g.players[0].pending.last(),
        Some(Pending::HeroSelect { options }) if options.is_empty()
    ));
    assert!(g.needs_action(0));
    let mask = check_mask_matches_apply(&g, 0, "空英雄选择");
    assert!(
        mask.iter().all(|v| !*v),
        "无可选项的英雄选择：mask 应如实全 False，而不是放行一个会被拒绝的 A_CANCEL"
    );
    assert!(g.apply(0, Action::Cancel).is_err());
    assert!(g.apply(0, Action::Choose(0)).is_err());
}

#[test]
fn choice_without_options_is_an_all_false_mask() {
    let source = cid("BG25_001");
    let menus: Vec<(&str, Pending)> = vec![
        ("HeroSelect", Pending::HeroSelect { options: vec![] }),
        (
            "Discover",
            Pending::Discover {
                source,
                options: vec![],
            },
        ),
        (
            "Target(battlecry)",
            Pending::Target {
                options: vec![],
                cont: Continuation::Battlecry {
                    eid: 0,
                    opt: 0,
                    played: None,
                },
            },
        ),
        (
            "HeroPowerChoice",
            Pending::HeroPowerChoice {
                options: vec![],
                slot: 0,
            },
        ),
        (
            "Quest",
            Pending::Quest {
                options: vec![],
                types: vec![],
            },
        ),
        (
            "Trinket(free)",
            Pending::Trinket {
                options: vec![],
                free: true,
                replace: None,
            },
        ),
    ];
    for (name, menu) in menus {
        let mut g = recruit_game(4700);
        g.players[0].pending = vec![menu];
        assert!(g.needs_action(0), "{name}");
        let mask = check_mask_matches_apply(&g, 0, name);
        assert!(
            mask.iter().all(|v| !*v),
            "{name}: 无可选项的待选 mask 应全 False"
        );
        // 选项 0 同样不被接受（`choose` 越界报错，不会 panic）。
        assert!(g.apply(0, Action::Choose(0)).is_err(), "{name}");
        assert_eq!(
            g.players[0].pending.len(),
            1,
            "{name}: 被拒绝的动作不改动局面"
        );
    }
}

#[test]
fn unaffordable_paid_trinket_menu_offers_a_cancel_that_succeeds() {
    // 常规单与替换单（Kiri's Eclipse / 龙头杖等「替换一个饰品」的付费单）都要放行：
    // `cancel` 对两者都走 `drop_unaffordable_trinket_offers`。
    for replace in [None, Some(cid("BG30_MagicItem_703"))] {
        let mut g = recruit_game(4701);
        let dear = dear_trinket(&g);
        g.players[0].gold = 0;
        g.players[0].pending = vec![Pending::Trinket {
            options: vec![dear],
            free: false,
            replace,
        }];
        let what = if replace.is_some() {
            "买不起的付费替换单"
        } else {
            "买不起的付费常规单"
        };
        let mask = check_mask_matches_apply(&g, 0, what);
        assert!(mask[A_CANCEL], "{what}: 必须给出 A_CANCEL 逃生口");
        assert!(!mask[A_CHOOSE], "{what}: 买不起的选项不合法");
        let r = g.apply(0, Action::Cancel);
        assert!(r.is_ok(), "{what}: apply(A_CANCEL) 应成功：{r:?}");
        assert!(g.players[0].pending.is_empty(), "{what}: 该单应被放弃");
        // 放弃后该座照常行动（不会再卡死）。
        assert!(g.needs_action(0));
        assert!(
            g.legal_mask(0).iter().any(|v| *v),
            "{what}: 放弃后必须有合法动作"
        );
    }
}

#[test]
fn menus_with_a_legal_option_have_no_cancel() {
    let mut g = recruit_game(4702);
    let t = dear_trinket(&g);

    // 买得起的付费饰品单：只能选，不能放弃。
    g.players[0].gold = 99;
    g.players[0].pending = vec![Pending::Trinket {
        options: vec![t],
        free: false,
        replace: None,
    }];
    let mask = check_mask_matches_apply(&g, 0, "买得起的付费饰品单");
    assert!(mask[A_CHOOSE] && !mask[A_CANCEL]);

    // 免费饰品单（Mystery Cube 的免费替换）：选项恒可选，不能放弃。
    g.players[0].gold = 0;
    g.players[0].pending = vec![Pending::Trinket {
        options: vec![t],
        free: true,
        replace: None,
    }];
    let mask = check_mask_matches_apply(&g, 0, "免费饰品单");
    assert!(mask[A_CHOOSE] && !mask[A_CANCEL]);

    // Timewarp：即使一张都买不起，「离开」项（下标 = 选项数）恒可选，不需要逃生口。
    g.players[0].pending = vec![Pending::Timewarp {
        options: vec![(Item::spell(source_card()), 5)],
        chronum: 0,
        major: false,
    }];
    let mask = check_mask_matches_apply(&g, 0, "Timewarp（买不起任何卡）");
    assert!(!mask[A_CHOOSE], "买不起的卡不合法");
    assert!(mask[A_CHOOSE + 1], "「离开」项恒合法");
    assert!(!mask[A_CANCEL]);

    // Choose One：两个模式恒合法（这里只看 mask，不在副本上结算一个拼出来的续接）。
    g.players[0].pending = vec![Pending::ChooseOne {
        card: source_card(),
        cont: Continuation::Spell {
            card: source_card(),
            data: 0,
            opt: 0,
        },
    }];
    let mask = g.legal_mask(0);
    assert!(mask[A_CHOOSE] && mask[A_CHOOSE + 1] && !mask[A_CANCEL]);
}

#[test]
fn cancellable_target_menu_keeps_its_cancel() {
    // 法术 / 英雄技能 / 激活的目标选择在选定目标前可以反悔：这条合法性来自
    // `cancellable()`，与逃生口无关，收窄后必须原样保留。
    for (name, cont) in [
        ("法术", Continuation::HandSpell { hid: 0, opt: 0 }),
        ("英雄技能", Continuation::HeroPower { opt: 0, slot: 0 }),
        ("激活", Continuation::Activate { eid: 0 }),
    ] {
        let mut g = recruit_game(4703);
        g.players[0].pending = vec![Pending::Target {
            options: vec![],
            cont,
        }];
        let mask = check_mask_matches_apply(&g, 0, name);
        assert!(mask[A_CANCEL], "{name}：可取消的目标选择应放行 A_CANCEL");
        assert!(g.apply(0, Action::Cancel).is_ok(), "{name}");
        assert!(g.players[0].pending.is_empty(), "{name}");
    }
}

#[test]
fn every_legal_action_of_a_pending_menu_is_accepted() {
    // 全 bot 对局里的每个待选决策点：mask 允许的每个动作都在副本上被 `apply` 接受
    // （`games.rs::random_play_keeps_invariants` 只抽样随机动作，这里逐个检查）。
    let mut checked = 0usize;
    for seed in 0..12u64 {
        let mut g = Game::new(seed, RulesConfig::default());
        let mut guard = 0;
        while !g.is_over() && g.stopped_reason.is_none() && guard < 20_000 {
            guard += 1;
            for p in 0..8usize {
                if !g.needs_action(p) {
                    continue;
                }
                if g.players[p].pending.last().is_some() {
                    check_mask_matches_apply(&g, p, &format!("seed {seed} turn {}", g.turn));
                    checked += 1;
                }
                assert!(
                    bot::play_turn(&mut g, p),
                    "seed {seed} turn {}：座位 {p} 需要动作，但没有被接受的动作",
                    g.turn
                );
            }
        }
        assert_eq!(g.phase, Phase::GameOver, "seed {seed} 没有正常结束");
    }
    // 每局至少 8 次英雄选择。
    assert!(checked >= 12 * 8, "只检查了 {checked} 个待选决策点");
}

/// 一个真实存在的卡 id（只用来填待选里的「来源卡」字段，不会被结算）。
fn source_card() -> CardId {
    cid("BG25_001")
}
