//! 37.2 池覆盖守卫：池内每一张卡都必须有脚本或纯关键词文本（`script::implemented`），
//! 英雄必须技能可解析。默认 `#[ignore]`：全量补全过程中用来列缺口；
//! 全部实现后去掉 ignore，作为交付门禁。
//!
//! 运行：
//! `cargo test --release -p hsbg-engine --test upg372_pool_guard -- --ignored --nocapture`

use hsbg_engine::cards::{CardKind, db};
use hsbg_engine::script;

fn pool_of(c: &hsbg_engine::cards::CardDef) -> Vec<&'static str> {
    let mut v = Vec::new();
    if c.pools.minion {
        v.push("minion");
    }
    if c.pools.tier7 {
        v.push("tier7");
    }
    if c.pools.spell {
        v.push("spell");
    }
    if c.pools.trinket {
        v.push("trinket");
    }
    if c.pools.timewarp {
        v.push("timewarp");
    }
    if c.pools.hero {
        v.push("hero");
    }
    v
}

/// 37.2 引擎设计之外的 3 张卡（已在 docs/UPGRADE_37_2_0.md / rust/FORK.md 登记）：
/// - BG34_Treasure_902 / 966：上一局 warband 的跨局快照（训练/批量模拟无「上一局」语义）
/// - BG37_Giant_910：猜测对手隐藏 warband 的 UI 交互（引擎无猜测/提交交互）
const DESIGN_GAPS: [&str; 4] = [
    "BG34_Treasure_902",
    "BG34_Treasure_966",
    "BG37_Giant_910",
    "BG37_Giant_910_G",
];

fn is_design_gap(id: &str) -> bool {
    DESIGN_GAPS.contains(&id)
}

#[test]
fn every_pool_card_is_implemented() {
    let d = db();
    let mut missing_minion = Vec::new();
    let mut missing_spell = Vec::new();
    let mut missing_trinket = Vec::new();
    let mut missing_timewarp = Vec::new();
    let mut missing_hero = Vec::new();
    let mut totals = std::collections::BTreeMap::new();
    for c in d.iter() {
        let pools = pool_of(c);
        if pools.is_empty() {
            continue;
        }
        for p in &pools {
            *totals.entry(*p).or_insert(0usize) += 1;
        }
        let is_minion = c.kind == CardKind::Minion;
        let is_spell = matches!(c.kind, CardKind::TavernSpell | CardKind::Spell);
        let is_trinket = matches!(c.kind, CardKind::TrinketLesser | CardKind::TrinketGreater);
        let is_hero = c.kind == CardKind::Hero;
        let tag = format!("{} [{}]", c.id, pools.join(","));
        if is_hero {
            // 英雄本身是数据；可玩性取决于技能有脚本。
            let ok = c
                .hero_power
                .is_some_and(|hp| script::script(hp).is_some());
            if !ok {
                missing_hero.push(format!("{tag} hero_power={:?}", c.hero_power.map(|h| d.get(h).id.clone())));
            }
            continue;
        }
        if c.pools.timewarp {
            if !script::implemented(c.cid) && !is_design_gap(&c.id) {
                missing_timewarp.push(tag.clone());
            }
        } else if is_trinket && !script::implemented(c.cid) && !is_design_gap(&c.id) {
            missing_trinket.push(tag.clone());
        } else if is_minion && !script::implemented(c.cid) && !is_design_gap(&c.id) {
            missing_minion.push(tag.clone());
        } else if is_spell && !script::implemented(c.cid) && !is_design_gap(&c.id) {
            missing_spell.push(tag.clone());
        }
    }
    println!("pool totals: {totals:?}");
    for (name, list) in [
        ("missing minions", &missing_minion),
        ("missing spells", &missing_spell),
        ("missing trinkets", &missing_trinket),
        ("missing timewarp", &missing_timewarp),
        ("missing heroes", &missing_hero),
    ] {
        println!("\n{name}: {} total", list.len());
        for x in list {
            println!("  {x}");
        }
    }
    assert!(
        missing_minion.is_empty()
            && missing_spell.is_empty()
            && missing_trinket.is_empty()
            && missing_timewarp.is_empty()
            && missing_hero.is_empty(),
        "37.2 pool coverage incomplete"
    );
}
