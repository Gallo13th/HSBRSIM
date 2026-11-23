//! 重播种的字段级回归（PyO3 `Game.reseed(seed)` = `rng = Rng::new(seed); seed = seed`）。
//!
//! 引擎 crate 没有单独的 `reseed` 方法：`Game.seed` 与 `Game.rng` 都是公开字段，绑定层只是
//! 同时改这两个字段。本文件直接改字段，钉死这套语义（Python 侧 `tests/test_rust_engine_ext.py`
//! 再走 `Game.reseed()` 接口验一遍）：
//!
//! 1. 改完之后 `state_json` 的 `seed` 与 `rng.s` 正是新的那一个，存档往返不变；
//! 2. 两份副本设成同样的 `seed` / `rng` 后各自续局到终局，逐位相同；
//! 3. 没重播种的原局不受影响：副本怎么续局，原局 `state_json` 逐字节不变；
//! 4. 重播种副本的续局与原局不同（未重播种的副本复制了真实对局的 RNG 状态，会逐位复现原局）；
//! 5. `seed` 不只是装饰：同样的 `rng`、不同的 `seed`，`rat_king_type()` 可以不同 ——
//!    所以重播种必须两个字段一起改。

use hsbg_engine::RulesConfig;
use hsbg_engine::bot;
use hsbg_engine::engine::{Game, Phase};
use hsbg_engine::rng::Rng;
use hsbg_engine::types::Races;

/// 绑定层 `reseed` 的逐字实现。
fn reseed(g: &mut Game, seed: u64) {
    g.rng = Rng::new(seed);
    g.seed = seed;
}

/// 用引擎 bot 把一局推进到「第 `turn` 回合及以后、0 号座位需要行动」的招募阶段决策点。
fn decision_point(seed: u64, turn: u32) -> Game {
    let mut g = Game::new(seed, RulesConfig::default());
    let mut guard = 0;
    while !g.is_over() && guard < 20_000 {
        guard += 1;
        if g.turn >= turn && g.phase == Phase::Recruit && g.needs_action(0) {
            return g;
        }
        let mut acted = false;
        for p in 0..8usize {
            if g.needs_action(p) {
                assert!(bot::play_turn(&mut g, p), "seed {seed}：座位 {p} 卡死");
                acted = true;
            }
        }
        if !acted {
            break;
        }
    }
    panic!("seed {seed} 没有打到第 {turn} 回合的决策点");
}

/// 用引擎 bot 把一局打到终局，返回终局的 `state_json`（含 `seed` 与 `rng.s`）。
fn play_out(mut g: Game) -> String {
    let mut guard = 0;
    while !g.is_over() && g.stopped_reason.is_none() && guard < 20_000 {
        guard += 1;
        for p in 0..8usize {
            if g.needs_action(p) {
                assert!(bot::play_turn(&mut g, p), "座位 {p} 卡死");
            }
        }
    }
    assert_eq!(g.phase, Phase::GameOver, "没有正常结束");
    serde_json::to_string(&g).unwrap()
}

/// 终局里「对局本身」的部分：去掉 `seed` 与 `rng.s` 之后的 `state_json`。比较续局是否相同时
/// 用它，免得只是种子字段不同就把「不同」判出来。
fn outcome(json: &str) -> serde_json::Value {
    let mut v: serde_json::Value = serde_json::from_str(json).unwrap();
    if let Some(obj) = v.as_object_mut() {
        obj.remove("seed");
        obj.remove("rng");
    }
    v
}

#[test]
fn reseeded_fields_round_trip_through_state_json() {
    let mut g = decision_point(520_004, 4);
    reseed(&mut g, 99);
    let s = serde_json::to_string(&g).unwrap();
    let v: serde_json::Value = serde_json::from_str(&s).unwrap();
    assert_eq!(v["seed"], 99u64);
    assert_eq!(v["rng"], serde_json::to_value(Rng::new(99)).unwrap());
    let back: Game = serde_json::from_str(&s).unwrap();
    assert_eq!(back.seed, 99);
    assert_eq!(back.rng, Rng::new(99));
    assert_eq!(serde_json::to_string(&back).unwrap(), s);
    // 存档读回后续局逐位相同
    assert_eq!(play_out(back), play_out(g));
}

#[test]
fn copies_reseeded_alike_continue_identically() {
    let g = decision_point(520_000, 6);
    let mut a = g.clone();
    let mut b = g.clone();
    reseed(&mut a, 7_777);
    reseed(&mut b, 7_777);
    // 起点：两份副本逐字节相同
    let ja = serde_json::to_string(&a).unwrap();
    assert_eq!(ja, serde_json::to_string(&b).unwrap());
    // 续局到终局：逐位相同（含终局的 RNG 状态）
    let (ra, rb) = (play_out(a), play_out(b));
    assert_eq!(ra, rb);
    let va: serde_json::Value = serde_json::from_str(&ra).unwrap();
    assert_eq!(va["seed"], 7_777u64);
}

#[test]
fn reseeded_copy_does_not_replay_the_originals_future() {
    let g = decision_point(520_001, 6);
    let original = play_out(g.clone());
    // 未重播种的副本带着真实对局的 RNG 状态：逐位复现原局的未来（旧行为，保持不变）。
    assert_eq!(play_out(g.clone()), original);
    // 重播种的副本：随机数不再取自真实对局的未来 ⇒ 终局（含 RNG 状态）不同。
    let mut a = g.clone();
    let mut b = g.clone();
    reseed(&mut a, 1);
    reseed(&mut b, 2);
    let (ra, rb) = (play_out(a), play_out(b));
    let (oa, ob, oo) = (outcome(&ra), outcome(&rb), outcome(&original));
    assert_ne!(oa, ob, "不同的种子应给出不同的续局");
    assert!(
        oa != oo || ob != oo,
        "重播种的副本不应复现原局的未来（去掉 seed / rng 之后终局仍逐位相同）"
    );
}

#[test]
fn reseeding_a_copy_leaves_the_original_untouched() {
    let mut g = decision_point(520_002, 6);
    let before = serde_json::to_string(&g).unwrap();
    for s in 0..8u64 {
        let mut c = g.clone();
        reseed(&mut c, s);
        let _ = play_out(c);
    }
    // 原局（含 RNG 状态）逐字节不变，并且照常可以续局。
    assert_eq!(serde_json::to_string(&g).unwrap(), before);
    assert!(bot::play_turn(&mut g, 0));
    assert_ne!(serde_json::to_string(&g).unwrap(), before);
    assert!(!g.is_over());
}

#[test]
fn seed_field_decides_rat_king_apart_from_the_rng_stream() {
    // `rat_king_type` 只读 `seed`，不读随机流：同一个 rng、不同的 seed 可以给出不同的类型。
    let g = decision_point(520_003, 3);
    assert!(
        g.rat_king_type().is_some(),
        "默认大厅有种族，鼠王类型应有定义"
    );
    let mut seen: Vec<(u64, Option<Races>)> = vec![];
    for s in 0..64u64 {
        let mut c = g.clone();
        c.seed = s;
        assert_eq!(c.rng, g.rng, "只改 seed：随机流一字不动");
        let ty = c.rat_king_type();
        if !seen.iter().any(|(_, t)| *t == ty) {
            seen.push((s, ty));
        }
    }
    assert!(
        seen.len() >= 2,
        "64 个 seed 只出现 {} 种鼠王类型，无法说明 seed 字段参与机制",
        seen.len()
    );
    // 反过来：换掉随机流不改变它。
    let (s, ty) = seen[0];
    let mut c = g.clone();
    c.seed = s;
    c.rng = Rng::new(12345);
    assert_eq!(c.rat_king_type(), ty);
}
