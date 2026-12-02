//! 37.2 新卡一致性审计（QA 清单，不是实现门禁的替代品）。
//!
//! 目标：给 Lead 一份可核查的清单——
//! 1) 37.2 **新入池**卡（相对 37.0.x 冻结基线 `data/p2/cards_37.json` 的新 id；基线文件
//!    缺失时退回 `BG37_*`/`BGFYM_*` 前缀口径）都必须有脚本（`script::implemented`，
//!    纯数据卡以 `E` 注册也算），否则必须在显式 `KNOWN_GAPS` 白名单里且写明原因。
//! 2) 带 `shown` 钩子的新卡：初始状态 shown 序列必须与卡面英文文本里的数字序列一致
//!    （普通与金色分别比）；同时报告与中文文本/`script_data` 的不一致，供人工核查。
//!
//! 只做自动化能可靠判断的部分：不猜 `{0}` 占位语义（p2_372 数据文本是已展开的数字）。
//!
//! 运行：`cargo test --release -p hsbg-engine --test upg372_audit -- --nocapture`

use std::collections::BTreeSet;
use std::path::PathBuf;

use hsbg_engine::actions::Action;
use hsbg_engine::cards::{CardDef, CardId, CardKind, db};
use hsbg_engine::debug::text_numbers;
use hsbg_engine::script::{self, script, Shown};
use hsbg_engine::{Game, RulesConfig};

/// 新池卡的显式已知缺口白名单：`(卡 id, 原因)`。
///
/// 规则：
/// - 缺口卡修好后应从这里删掉（测试会打印 stale 提示，但不因此失败）；
/// - 出现不在白名单里的新缺口时，覆盖断言失败。
const KNOWN_GAPS: &[(&str, &str)] = &[
    (
        "BG37_HERO_301",
        "英雄技能 BG37_HERO_301p 尚无脚本（upg372_heroes / task-14 未完成）",
    ),
    (
        "BG37_Giant_170",
        "on_sell 时 Me 不带被卖随从的 atk/hp/kw，Sold 事件也没有 keywords（engine 无字段）；upg372_tw3 BLOCKED",
    ),
    (
        "BG37_Giant_231",
        "AURA『给属性的酒馆法术费用 -1』需要 src 的价格规则钩子（upg372_tw3 BLOCKED）",
    ),
    (
        "BG37_Giant_233",
        "AURA『Tier 2 以下酒馆随从改为 Bounty』需要商店填充替换规则（src；upg372_tw3 BLOCKED）",
    ),
    (
        "BG37_Giant_307",
        "『get a random Chromadrake and trigger its Battlecry』需要触发刚入手牌的 Battlecry（engine 无）",
    ),
    (
        "BG37_Giant_402",
        "AURA『酒馆战吼随从费用 -1』需要 src 的价格规则钩子（upg372_tw3 BLOCKED）",
    ),
    (
        "BG37_Giant_523",
        "自身本局 AURA『每弃一张牌 +4/+4』需要 engine::bonus_of 按 card id 应用（src；upg372_tw3 BLOCKED）",
    ),
    (
        "BG37_Giant_825",
        "『摧毁友方随从获得其亡语（直到下回合）』的 give_temp_deathrattle 只接卡 id，记不住被献祭实例（engine 无）",
    ),
    (
        "BG37_Giant_887",
        "时光扭曲法术『Your Refreshes this turn will occasionally be helpful』语义未公开，无脚本",
    ),
    (
        "BG37_Giant_910",
        "『Activate (0): Guess which minion is in your next opponent's warband』需要猜测/提交交互（engine 无）",
    ),
];

fn is_pool_card(d: &CardDef) -> bool {
    d.pools.minion
        || d.pools.tier7
        || d.pools.spell
        || d.pools.trinket
        || d.pools.timewarp
        || d.pools.hero
}

fn pool_names(d: &CardDef) -> Vec<&'static str> {
    let mut v = Vec::new();
    if d.pools.minion {
        v.push("minion");
    }
    if d.pools.tier7 {
        v.push("tier7");
    }
    if d.pools.spell {
        v.push("spell");
    }
    if d.pools.trinket {
        v.push("trinket");
    }
    if d.pools.timewarp {
        v.push("timewarp");
    }
    if d.pools.hero {
        v.push("hero");
    }
    v
}

/// 37.0.x 冻结基线的卡 id 集合（`data/p2/cards_37.json`）。
/// 找不到时返回 None（测试退回前缀口径，并在报告里注明）。
fn old_baseline_ids() -> Option<BTreeSet<String>> {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../data/p2/cards_37.json");
    let text = std::fs::read_to_string(path).ok()?;
    let v: serde_json::Value = serde_json::from_str(&text).ok()?;
    let cards = v.get("cards")?.as_array()?;
    Some(
        cards
            .iter()
            .filter_map(|c| c.get("id")?.as_str().map(str::to_string))
            .collect(),
    )
}

/// 37.2 新入池卡的普通形态（去重；金色由 registry 解析到普通脚本）。
fn new_pool_cards() -> (Vec<CardId>, bool) {
    let old = old_baseline_ids();
    let mut out = BTreeSet::new();
    for d in db().iter() {
        if !is_pool_card(d) || d.normal.is_some() {
            continue;
        }
        let is_new = match &old {
            Some(o) => !o.contains(&d.id),
            None => d.id.starts_with("BG37_") || d.id.starts_with("BGFYM_"),
        };
        if is_new {
            out.insert(d.cid);
        }
    }
    (out.into_iter().collect(), old.is_some())
}

/// 一个只用于 shown 的干净 Game（与 `tests/shown.rs` 同口径：选定英雄后清掉 pending）。
fn shown_game() -> Game {
    let mut g = Game::new(1, RulesConfig::default());
    for p in 0..g.players.len() {
        if matches!(
            g.players[p].pending.last(),
            Some(hsbg_engine::state::Pending::HeroSelect { .. })
        ) {
            g.apply(p, Action::Choose(0)).unwrap();
        }
        g.players[p].pending.clear();
    }
    g
}

/// 估算某张卡在初始状态下的 `shown` 数字（没有 shown 钩子返回 None）。
fn fresh_shown(g: &mut Game, card: CardId, golden: bool) -> Option<Vec<i32>> {
    let f = script(card).and_then(|s| s.shown)?;
    let kind = db().get(card).kind;
    let minion = (kind == CardKind::Minion).then(|| g.with_recruit(0, |c| c.new_minion(0, card)));
    Some(g.with_recruit(0, |c| {
        let sh = Shown {
            side: 0,
            card,
            golden,
            minion: minion.as_ref(),
            data: 0,
        };
        f(c, &sh)
    }))
}

fn is_e_only(card: CardId) -> bool {
    script(card).is_some_and(|s| {
        s.battlecry.is_none()
            && s.deathrattle.is_none()
            && s.start_of_combat.is_none()
            && s.rally.is_none()
            && s.avenge.is_none()
            && s.on_sell.is_none()
            && s.hand_start_of_combat.is_none()
            && s.start_of_turn.is_none()
            && s.end_of_turn.is_none()
            && s.activate.is_none()
            && s.persistent_event.is_none()
            && s.on_fill_shop.is_none()
            && s.on_event.is_none()
            && s.on_attach.is_none()
            && s.spell.is_none()
            && s.hero_power.is_none()
            && s.scheduled.is_none()
            && s.on_create.is_none()
            && s.followup.is_none()
            && s.after_attack.is_none()
            && s.on_stats.is_none()
            && s.on_merge.is_none()
            && s.discover_pick.is_none()
            && s.offer_ok.is_none()
            && s.shown.is_none()
    })
}

/// 审计 1：新入池卡覆盖（implemented 或显式白名单）。
#[test]
fn new_pool_cards_are_implemented_or_known_gaps() {
    // 先触发一次 registry 构建（脚本重复注册会在这里 panic，属正确的早期失败）。
    let _ = script::implemented(db().iter().next().unwrap().cid);

    let (new_cards, used_baseline) = new_pool_cards();
    println!("\n==== 37.2 新卡一致性审计：池覆盖 ====");
    println!(
        "新入池卡（普通形态去重）: {} 张（口径：{}）",
        new_cards.len(),
        if used_baseline {
            "data/p2/cards_37.json 相对补集"
        } else {
            "前缀 BG37_/BGFYM_（基线文件缺失）"
        }
    );

    let mut by_kind = std::collections::BTreeMap::new();
    let mut by_pool = std::collections::BTreeMap::new();
    for &c in &new_cards {
        let d = db().get(c);
        *by_kind.entry(format!("{:?}", d.kind)).or_insert(0usize) += 1;
        for p in pool_names(d) {
            *by_pool.entry(p).or_insert(0usize) += 1;
        }
    }
    println!("按 kind: {by_kind:?}");
    println!("按 pool: {by_pool:?}");

    let known: std::collections::BTreeMap<&str, &str> = KNOWN_GAPS.iter().copied().collect();
    let mut missing: Vec<CardId> = Vec::new();
    let mut e_only: Vec<CardId> = Vec::new();
    let mut hero_power_gaps: Vec<CardId> = Vec::new();
    for &c in &new_cards {
        let d = db().get(c);
        if is_e_only(c) {
            e_only.push(c);
        }
        if d.kind == CardKind::Hero {
            // 英雄本身是数据；可玩性取决于技能有脚本。
            let ok = d
                .hero_power
                .is_some_and(|hp| script::script(hp).is_some());
            if !ok {
                hero_power_gaps.push(c);
                missing.push(c);
            }
            continue;
        }
        if !script::implemented(c) {
            missing.push(c);
        }
    }
    e_only.retain(|c| script(*c).is_some() && db().get(*c).kind != CardKind::Hero);

    println!(
        "覆盖: implemented {} / 缺口 {}（白名单 {}）",
        new_cards.len() - missing.len(),
        missing.len(),
        known.len()
    );
    if !hero_power_gaps.is_empty() {
        println!("英雄技能缺口:");
        for c in &hero_power_gaps {
            let d = db().get(*c);
            println!(
                "  - {} hero_power={}",
                d.id,
                d.hero_power.map_or("None".into(), |h| db().get(h).id.clone())
            );
        }
    }
    println!("缺口明细（白名单内为已知，★=未登记）:");
    let mut uncovered: Vec<CardId> = Vec::new();
    for c in &missing {
        let d = db().get(*c);
        let reason = known.get(d.id.as_str()).copied();
        if reason.is_none() {
            uncovered.push(*c);
        }
        println!(
            "  {} {} [{}] {}",
            if reason.is_some() { " " } else { "★" },
            d.id,
            pool_names(d).join(","),
            reason.unwrap_or("未登记原因")
        );
    }
    println!("E-only 注册（无行为钩子，纯数据卡；须人工确认合理）:");
    for c in &e_only {
        let d = db().get(*c);
        println!("  - {} [{}] {}", d.id, pool_names(d).join(","), d.text);
    }
    let stale: Vec<&&str> = KNOWN_GAPS
        .iter()
        .map(|(id, _)| id)
        .filter(|id| {
            let c = db().id(id);
            !missing.contains(&c)
        })
        .collect();
    if !stale.is_empty() {
        println!("stale 白名单（已实现/已不在缺口，可移除）: {stale:?}");
    }
    println!();

    assert!(
        new_cards.len() > 100,
        "新卡口径异常：只有 {} 张（基线/数据不对？）",
        new_cards.len()
    );
    assert!(
        uncovered.is_empty(),
        "有 {} 张新池卡既未实现也不在 KNOWN_GAPS：{:?}",
        uncovered.len(),
        uncovered
            .iter()
            .map(|c| db().get(*c).id.clone())
            .collect::<Vec<_>>()
    );
}

/// 审计 2：新卡 `shown` 初始数字 == 卡面文本数字（普通/金色分别比）。
#[test]
fn new_card_shown_numbers_match_printed_text() {
    let (new_cards, _) = new_pool_cards();
    let mut g = shown_game();
    let mut checked = 0usize;
    let mut mismatches: Vec<String> = Vec::new();
    let mut zh_mismatches: Vec<String> = Vec::new();
    let mut with_shown: Vec<CardId> = Vec::new();

    for &c in &new_cards {
        let d = db().get(c);
        // (评估用卡 id, 文本, 是否金色)
        let mut variants: Vec<(CardId, &str, &str, bool)> = vec![(d.cid, &d.text, &d.text_zh, false)];
        if let Some(gold) = d.golden {
            let gd = db().get(gold);
            variants.push((gold, &gd.text, &gd.text_zh, true));
        }
        for (card, text, text_zh, golden) in variants {
            let Some(shown) = fresh_shown(&mut g, card, golden) else {
                continue;
            };
            checked += 1;
            with_shown.push(card);
            let printed = text_numbers(text);
            if shown != printed {
                mismatches.push(format!(
                    "{} shown={shown:?} text={printed:?} script_data={:?} | {}",
                    db().get(card).id,
                    db().get(card).script_data,
                    text
                ));
            }
            let printed_zh = text_numbers(text_zh);
            if !printed_zh.is_empty() && shown != printed_zh {
                zh_mismatches.push(format!(
                    "{} shown={shown:?} text_zh={printed_zh:?}",
                    db().get(card).id
                ));
            }
        }
    }

    println!("\n==== 37.2 新卡一致性审计：shown 数字 ====");
    println!(
        "新卡 {} 张；带 shown 的评估 {} 次（{} 张卡）",
        new_cards.len(),
        checked,
        with_shown.len()
    );
    println!("英文文本不一致: {}", mismatches.len());
    for m in &mismatches {
        println!("  - {m}");
    }
    println!("中文文本数字与 shown 不一致（数据/i18n，供参考）: {}", zh_mismatches.len());
    for m in zh_mismatches.iter().take(20) {
        println!("  - {m}");
    }
    if zh_mismatches.len() > 20 {
        println!("  ... 还有 {} 条", zh_mismatches.len() - 20);
    }
    println!();

    assert!(
        mismatches.is_empty(),
        "{} 张新卡的 shown 与卡面英文数字不一致:\n{}",
        mismatches.len(),
        mismatches.join("\n")
    );
}
