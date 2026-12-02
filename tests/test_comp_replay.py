"""B15 replay schema / 课程 / 工具链单测（设计 §6/§7/§11）。"""

from __future__ import annotations

import json
import os
import sys

import numpy as np
from hsbg.az.train.common import OBS_CARDS, OBS_FLOATS  # noqa: E402
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT, os.path.join(ROOT, "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

from hsbg.az.train.comp_curriculum import (  # noqa: E402
    CurriculumState,
    evaluate_gates,
    forgetting_gate,
    behavior_gate,
    probe_evidence_sha256,
    wilson_interval,
    wilson_lower,
)
from hsbg.az.train.comp_plan_bias import CompPlanSpec  # noqa: E402
from hsbg.az.train.comp_replay import (  # noqa: E402
    BAN_TRINKET_DEFAULT,
    ReplayBCConfig,
    ReplayDataset,
    ReplaySampler,
    load_manifest,
    sha256_file,
    split_of_group,
    validate_episode,
    validate_manifest,
)
from hsbg.az.train.version_lock import (  # noqa: E402
    layout_hash as _layout_hash,
    AGENTS_BASELINE,
    RUNTIME_BASELINE,
)
from hsbg.env.action_space_std import A_BUY, A_END, N_ACTIONS  # noqa: E402
from hsbg.env.obs_std import (  # noqa: E402
    GLOBAL_FIELD_INDEX,
    GLOBAL_FIELD_SCALE,
    N_BOARD,
    N_HAND,
)

SPEC = os.path.join(ROOT, "data", "comp_bias_current_25.json")


def _require_engine_372() -> None:
    """build() 会写版本块；引擎尚未换到 37.2 时 fail-closed 属预期中间态。"""
    from hsbg.az.train.version_lock import version_lock_report
    actual = version_lock_report()["actual_game_version"]
    if actual != RUNTIME_BASELINE:
        pytest.skip(
            f"引擎侧尚未到 {RUNTIME_BASELINE}（当前 {actual or '不可用'}）："
            f"build_version_block fail-closed 属预期中间态")


# ══════════════════════════════════════════════════════════════════════
# 合成 replay episode
# ══════════════════════════════════════════════════════════════════════
def _features(turn: int, tier: int = 4) -> np.ndarray:
    f = np.zeros(OBS_FLOATS, dtype=np.float32)
    f[int(GLOBAL_FIELD_INDEX["turn"])] = turn / GLOBAL_FIELD_SCALE["turn"]
    f[int(GLOBAL_FIELD_INDEX["tier"])] = tier / GLOBAL_FIELD_SCALE["tier"]
    f[int(GLOBAL_FIELD_INDEX["health"])] = 30.0 / GLOBAL_FIELD_SCALE["health"]
    f[int(GLOBAL_FIELD_INDEX["gold"])] = 10.0 / GLOBAL_FIELD_SCALE["gold"]
    return f


def _mask(action: int = int(A_END), *, buy_slot: int = -1) -> np.ndarray:
    m = np.zeros(N_ACTIONS, dtype=bool)
    m[int(A_END)] = True
    if buy_slot >= 0:
        m[int(A_BUY) + int(buy_slot)] = True
    return m


def _step(turn: int, board, *, group: str, action: int = int(A_END),
          mask=None, shop=None, cost=None, gold_before=10.0, gold_after=10.0,
          health=30.0, events=None, accepted=True) -> dict:
    m = _mask(action, buy_slot=(0 if shop else -1)) if mask is None else mask
    return {
        "step_id": int(turn),
        "turn": int(turn),
        "health": float(health),
        "gold": float(gold_after),
        "gold_before": float(gold_before),
        "gold_after": float(gold_after),
        "cost": cost,
        "action": int(action),
        "mask": np.asarray(m, dtype=bool).tolist(),
        "features": _features(turn).tolist(),
        "cards": np.zeros(124, dtype=np.int64).tolist(),
        "visible": {"board": list(board), "shop": list(shop or []),
                    "hand": [],
                    "shop_cost": ([float(cost)] if cost is not None else []),
                    "events": list(events or [])},
        "events": list(events or []),
        "state_json": f"state-{group}-{turn}",
        "executed": True,
        "accepted": bool(accepted),
        "origin": "raw",
        "pre_state_hash": f"{group}-{turn}",
        "post_state_hash": f"{group}-{turn + 1}",
    }


def _episode(eid: str, group: str, board, *, split: str = "train",
             quality: str = "trajectory_replayable",
             steps=None, engine_verified: bool = True,
             clean: bool = True) -> dict:
    st = steps if steps is not None else [
        _step(12, board, group=group),
        {**_step(15, board, group=group), "pre_state_hash": f"{group}-13"},
    ]
    return {
        "schema": "hsbg.comp_replay.v1",
        "episode_id": eid,
        "run_id": "test_run",
        "original_game_id": group,
        "group_id": group,
        "worker": 0,
        "seat": 0,
        "seed": 1,
        "start_turn": 1,
        "end_turn": 15,
        "terminated": True,
        "truncated": False,
        "split": split,
        "clean_verified": bool(clean),
        "learner_owned": True,
        "episode_success": True, "outcome": "success",
        "quality_level": quality,
        "card_encoding": "spec_code",
        "build_number": RUNTIME_BASELINE,
        "engine_verified": bool(engine_verified),
        "source": {
            "path": "synthetic", "sha256": "0" * 64, "row": 1,
            "extractor_version": "test",
            "ban_ids": [BAN_TRINKET_DEFAULT],
            "original_split": split,
            "build_number": RUNTIME_BASELINE,
            "layout_hash": _layout_hash(),
            "verified_by": ("engine" if engine_verified else ""),
        },
        "steps": st,
    }


def _strict_steps(group: str, board, *, health15: float = 30.0,
                  accepted: bool = True) -> list:
    """一条能通过 strict_success 的同局合法链（买 -> 持有 -> payoff -> t15）。"""
    target = int(board[0])
    steps = [
        _step(1, [], group=group, shop=[target], cost=3.0,
              gold_before=10.0, gold_after=10.0, accepted=accepted),
        _step(2, [], group=group, action=int(A_BUY),
              shop=[target], cost=3.0, gold_before=10.0, gold_after=7.0,
              accepted=accepted),
        {**_step(12, board, group=group, accepted=accepted),
         "events_source": "engine",
         "events": [{"kind": "payoff", "card": target, "source": "engine"}]},
        _step(13, board, group=group, accepted=accepted),
        _step(15, board, group=group, health=health15, accepted=accepted),
    ]
    for i in range(1, len(steps)):
        steps[i]["pre_state_hash"] = steps[i - 1]["post_state_hash"]
    return steps


def _strict_episode(eid: str, group: str, board, **kw) -> dict:
    step_kw = {k: v for k, v in kw.items() if k in ("health15", "accepted")}
    ep_kw = {k: v for k, v in kw.items()
             if k in ("split", "quality", "engine_verified", "clean")}
    return _episode(eid, group, board,
                    steps=_strict_steps(group, board, **step_kw), **ep_kw)


def _fake_verify(ep, ban_ids=None, **_kw):
    ok = bool(ep.get("engine_verified", True))
    return {"ok": ok,
            "verified_steps": (len(ep.get("steps") or []) if ok else 0),
            "skipped_no_state": (0 if ok else len(ep.get("steps") or [])),
            "errors": ([] if ok else ["not_verified"])}


def _pick_comp(spec: CompPlanSpec):
    """找一套能用 3 张受益者核心 + 放大器构造结构成功的 comp。"""
    for cid, comp in spec.comps.items():
        keep = set(int(x) for x in comp["keep"]) - set(
            int(x) for x in (comp.get("econ") or []))
        amps = set(int(x) for x in (comp.get("amplifiers") or []))
        ben = dict(comp.get("beneficiary") or {})
        kind, val = str(ben.get("kind", "")), str(ben.get("value", ""))
        need = int(ben.get("min_count", 0) or 0)
        if need <= 0 or not amps:
            continue
        chosen = []
        for c in sorted(keep):
            ok = ((kind == "race" and val in spec.races_of(c))
                  or (kind == "mechanic" and val in spec.mech_of(c))
                  or (kind == "card" and c in set(spec.name_codes.get(val, []))))
            if ok:
                chosen.append(c)
        if len(chosen) < max(3, need):
            continue
        board = chosen[:max(3, need)]
        if not (set(board) & amps):
            board.append(sorted(amps)[0])
        if len(board) > N_BOARD:
            continue
        return cid, comp, board
    return None, None, None


def _write_capture(path, episodes) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        for ep in episodes:
            fh.write(json.dumps(ep, ensure_ascii=False) + "\n")


def _version_block() -> dict:
    return {
        "schema": "hsbg.version_lock.v1",
        "runtime_baseline": RUNTIME_BASELINE,
        "agents_baseline": AGENTS_BASELINE,
        "expected_runtime": RUNTIME_BASELINE,
        "actual_game_version": RUNTIME_BASELINE,
        "actual_rules_version": "37.2.0",
        "catalog_hash": "c" * 64,
        "rules_hash": "r" * 64,
        "layout_hash": _layout_hash(),
        "banned_trinkets": [BAN_TRINKET_DEFAULT],
        "conflict": True,
        "conflict_note": "test",
    }


def _manifest(episodes, comps=None, *, build_number: str = RUNTIME_BASELINE,
              version=None) -> dict:
    return {
        "schema": "hsbg.comp_replay.manifest.v1",
        "ban_ids": [BAN_TRINKET_DEFAULT],
        "build_number": str(build_number),
        "version": dict(version or _version_block()),
        "replay_file": "replays.jsonl",
        "replay_sha256": "",
        "comps": dict(comps or {}),
        "curriculum": {},
    }


def _write_manifest(tmp_path, episodes, comps=None, **kw):
    replay = tmp_path / "replays.jsonl"
    _write_capture(replay, episodes)
    m = _manifest(episodes, comps, **kw)
    m["replay_sha256"] = sha256_file(str(replay))
    mp = tmp_path / "manifest.json"
    mp.write_text(json.dumps(m), encoding="utf-8")
    return m, mp


# ══════════════════════════════════════════════════════════════════════
# schema / 校验
# ══════════════════════════════════════════════════════════════════════
def test_validate_episode_ok_and_rejections():
    spec = CompPlanSpec(SPEC)
    cid, _comp, board = _pick_comp(spec)
    if cid is None:
        pytest.skip("25 套 spec 中没有可合成结构成功路径")
    ep = _episode("e1", "g1", board)
    rep = validate_episode(ep)
    assert rep["ok"], rep["errors"]
    assert rep["stats"]["steps"] == 2
    # action 不在 mask 内
    bad = json.loads(json.dumps(ep))
    bad["steps"][0]["mask"] = [False] * N_ACTIONS
    assert any("不在 mask" in e for e in validate_episode(bad)["errors"])
    # ban 污染（字符串 card_id）
    bad2 = json.loads(json.dumps(ep))
    bad2["steps"][0]["visible"]["board"] = [BAN_TRINKET_DEFAULT]
    assert any("ban" in e for e in validate_episode(bad2)["errors"])
    # 缺 ban 元数据
    bad3 = json.loads(json.dumps(ep))
    bad3["source"]["ban_ids"] = []
    assert any("ban" in e for e in validate_episode(bad3)["errors"])
    # features 维度错
    bad4 = json.loads(json.dumps(ep))
    bad4["steps"][0]["features"] = [0.0] * 10
    assert any("features" in e for e in validate_episode(bad4)["errors"])


def test_validate_manifest_group_split_conflict(tmp_path):
    ep1 = _episode("e1", "same", [1], split="train")
    ep2 = _episode("e2", "same", [1], split="val")
    _m, mp = _write_manifest(tmp_path, [ep1, ep2])
    rep = validate_manifest(load_manifest(str(mp)), manifest_path=str(mp),
                            require_trajectory=True)
    assert not rep["ok"]
    assert any("跨 split" in e for e in rep["errors"])


def test_validate_manifest_hash_mismatch(tmp_path):
    ep = _episode("e1", "g1", [1])
    replay = tmp_path / "replays.jsonl"
    _write_capture(replay, [ep])
    m = _manifest([ep])
    m["replay_sha256"] = "deadbeef"
    mp = tmp_path / "manifest.json"
    mp.write_text(json.dumps(m), encoding="utf-8")
    rep = validate_manifest(load_manifest(str(mp)), manifest_path=str(mp))
    assert any("sha256" in e for e in rep["errors"])


def test_validate_manifest_rejects_agents_baseline_and_missing_state(tmp_path):
    ep = _episode("e1", "g1", [1], quality="trajectory_replayable")
    ep["build_number"] = AGENTS_BASELINE
    m, mp = _write_manifest(tmp_path, [ep], build_number=AGENTS_BASELINE)
    rep = validate_manifest(load_manifest(str(mp)), manifest_path=str(mp),
                            require_trajectory=True)
    assert any("冒充" in e or AGENTS_BASELINE in e for e in rep["errors"])
    # 缺 state_json（trajectory 级）必须 fail-closed
    ep2 = _episode("e2", "g2", [1], quality="trajectory_replayable")
    ep2["steps"][0]["state_json"] = None
    mp2 = tmp_path / "m2"
    mp2.mkdir()
    _m2, mp2p = _write_manifest(mp2, [ep2])
    rep2 = validate_manifest(load_manifest(str(mp2p)), manifest_path=str(mp2p),
                             require_trajectory=True)
    assert any("state_json" in e for e in rep2["errors"])


# ══════════════════════════════════════════════════════════════════════
# 分组 split / 采样
# ══════════════════════════════════════════════════════════════════════
def test_split_of_group_deterministic_and_disjoint():
    assert split_of_group("g1") == split_of_group("g1")
    counts = {"train": 0, "val": 0, "test": 0}
    for i in range(2000):
        counts[split_of_group(f"game-{i}")] += 1
    assert 0.75 < counts["train"] / 2000 < 0.85
    assert 0.05 < counts["val"] / 2000 < 0.15
    assert 0.05 < counts["test"] / 2000 < 0.15


def test_load_dataset_only_train_and_episode_balanced_weights(tmp_path):
    spec = CompPlanSpec(SPEC)
    cid, _comp, board = _pick_comp(spec)
    episodes = [_episode(f"e{i}", f"g{i}", board) for i in range(4)]
    for _ep in episodes:
        _ep["comp_id"] = str(cid)
    m, mp = _write_manifest(tmp_path, episodes, comps={cid: {
        "candidate_status": "needs_capture",
        "replay_episode_ids": [f"e{i}" for i in range(4)]}})
    # 默认 split=train 且 strict=True；显式 train 数据可载入
    ds = ReplayDataset.from_manifest(str(mp))
    assert len(ds) == 8 and len(ds.episodes) == 4
    assert set(str(x) for x in ds.split) == {"train"}
    w = ds.sample_weights()
    assert w.sum() == pytest.approx(1.0)
    assert np.allclose(w, 0.125)
    idx = ds.sample_indices(np.random.default_rng(0), 4)
    assert idx.shape == (4,) and (idx < len(ds)).all()
    # val/test 行永不进 train
    with pytest.raises(ValueError):
        ReplayDataset.from_manifest(str(mp), split="val")
    # target_comp 真过滤（active 命中；未知 comp 不能回退到全量）
    ds_c = ReplayDataset.from_manifest(str(mp), target_comp=str(cid),
                                       require_ready_target=False)
    assert len(ds_c) == 8
    with pytest.raises(ValueError):
        ReplayDataset.from_manifest(str(mp), target_comp="does-not-exist")


def test_replay_sampler_active_mastered_general():
    n = 30
    one = np.zeros((1, N_ACTIONS), bool)
    one[0, 0] = True
    ds = ReplayDataset(
        features=np.zeros((n, OBS_FLOATS), np.float32),
        cards=np.zeros((n, 124), np.int16),
        masks=np.tile(one, (n, 1)), actions=np.zeros(n, np.int64),
        episode_ids=np.arange(n, dtype=np.int32),
        groups=np.array([f"g{i}" for i in range(n)], object),
        split=np.array(["train"] * n, object),
        quality=np.array(["trajectory_replayable"] * n, object),
        origin=np.array(["historical"] * n, object),
        comp_ids=np.array(["01"] * 10 + ["02"] * 10 + [""] * 10, object),
        episodes=[{} for _ in range(n)])
    smp = ReplaySampler()
    idx = smp.sample_indices(ds, np.random.default_rng(0), 10,
                             active_comp="01", mastered=["02"])
    comps = [str(ds.comp_ids[i]) for i in idx]
    assert comps.count("01") >= 4 and comps.count("02") >= 2
    # 首套没有 mastered：active 50% + general 50%
    idx0 = smp.sample_indices(ds, np.random.default_rng(0), 10,
                              active_comp="01", mastered=[])
    comps0 = [str(ds.comp_ids[i]) for i in idx0]
    assert "01" in comps0 and "" in comps0


# ══════════════════════════════════════════════════════════════════════
# replay BC 独立步（torch 可选）
# ══════════════════════════════════════════════════════════════════════
def test_replay_bc_loss_and_step():
    try:
        import torch  # noqa: F401
    except BaseException as exc:  # noqa: BLE001 - 环境缺 CUDA libs 时跳过
        pytest.skip(f"torch 不可用: {type(exc).__name__}: {exc}")
    import torch
    from hsbg.az.train.comp_replay import replay_bc_loss, replay_bc_step
    model = torch.nn.Linear(OBS_FLOATS, N_ACTIONS)
    bm = _mask()
    bm[1] = True   # 至少两个合法动作，CE 才非退化（单动作 mask CE 恒 0）
    batch = {
        "features": np.zeros((8, OBS_FLOATS), np.float32),
        "cards": np.zeros((8, 124), np.int64),
        "masks": np.tile(bm, (8, 1)),
        "actions": np.zeros(8, np.int64),
    }

    def fwd(m, x, c, mask):
        return m(x), None, None

    loss, stats = replay_bc_loss(model, batch, weights=np.ones(8), forward=fwd)
    assert np.isfinite(float(loss))
    assert stats["replay_bc_n"] == 8.0
    ds = ReplayDataset(
        features=batch["features"], cards=batch["cards"].astype(np.int16),
        masks=batch["masks"], actions=batch["actions"],
        episode_ids=np.array([0, 0, 1, 1, 2, 2, 3, 3], np.int32),
        groups=np.array(["a"] * 8, object),
        split=np.array(["train"] * 8, object),
        quality=np.array(["trajectory_replayable"] * 8, object),
        origin=np.array(["historical"] * 8, object),
        comp_ids=np.array(["01"] * 8, object),
        episodes=[{}, {}, {}, {}])
    opt = torch.optim.SGD(model.parameters(), lr=0.1)
    out = replay_bc_step(model, ds, opt, np.random.default_rng(0),
                         config=ReplayBCConfig(coef=0.004, batch_size=8),
                         ppo_grad_norm=1.0, ppo_update_norm=1.0,
                         forward=fwd, progress=0.5)
    assert out["step_taken"] is True
    assert out["replay_bc_update_norm"] > 0.0
    assert out["replay_bc_update_budget"] == pytest.approx(0.1)
    # 缺 PPO 更新量 -> fail-closed，不靠梯度 clip 猜
    out2 = replay_bc_step(model, ds, opt, np.random.default_rng(0),
                          config=ReplayBCConfig(coef=0.004, batch_size=8),
                          ppo_grad_norm=1.0, ppo_update_norm=0.0,
                          forward=fwd, progress=0.5)
    assert out2["step_taken"] is False
    # curriculum 进度：warmup 从 0 升温，free 阶段降低
    cfg = ReplayBCConfig(coef=0.004)
    assert cfg.coef_at(0.0) == 0.0
    assert cfg.coef_at(0.05) == pytest.approx(0.002)
    assert cfg.coef_at(0.5) == pytest.approx(0.004)
    assert cfg.coef_at(0.9) == pytest.approx(0.0005)
    out0 = replay_bc_step(model, ds, opt, np.random.default_rng(0),
                          config=ReplayBCConfig(coef=0.0), forward=fwd)
    assert out0["step_taken"] is False
    # 参数更新量超过 PPO 的 10% -> 回滚该步（不是靠梯度 clip 冒充）
    out_rev = replay_bc_step(
        model, ds, opt, np.random.default_rng(0),
        config=ReplayBCConfig(coef=0.004, batch_size=8),
        ppo_grad_norm=1.0, ppo_update_norm=1e-9, forward=fwd, progress=0.5)
    assert out_rev["step_taken"] is False
    assert out_rev["replay_bc_revert_reason"] == "update_ratio_exceeded"
    # BC 后 anchor KL 超限 -> 回滚
    anchor = torch.nn.Linear(OBS_FLOATS, N_ACTIONS)
    with torch.no_grad():
        anchor.weight.zero_()
        anchor.bias.zero_()
        anchor.bias[1] = 100.0   # 与当前策略明显不同的 anchor -> KL 超限
    out_kl = replay_bc_step(
        model, ds, opt, np.random.default_rng(0),
        config=ReplayBCConfig(coef=0.004, batch_size=8, max_anchor_kl=1e-9),
        ppo_grad_norm=1.0, ppo_update_norm=1.0, forward=fwd,
        anchor_model=anchor, progress=0.5)
    assert out_kl["step_taken"] is False
    assert out_kl["replay_bc_revert_reason"] == "anchor_kl_exceeded"


# ══════════════════════════════════════════════════════════════════════
# 课程状态机 / gate
# ══════════════════════════════════════════════════════════════════════
def _ready_comp(name="c1", score=0.5, comp_id="01"):
    return {"comp": comp_id, "name": name, "candidate_status": "replay_ready",
            "score": score, "success_episodes": 20, "val_episodes": 20,
            "complete_rate": 1.0, "illegal": 0, "ban_hits": 0, "eligible_n": 20,
            "strict_success_lobbies": 20, "games": 320, "panel_free": True,
            "bot_only": True, "clean": True, "evidence_verified": True,
            "continue_until_turn": 15, "max_turns": 15,
            "checkpoint_sha256": "ck",
            "seed_base": 1000, "engine_verified": True,
            "encoding_uncertain": False}


def _binding(comp="01", **kw):
    b = {"comp": comp, "spec_sha256": "s" * 8, "checkpoint_sha256": "ck",
         "seed_bases": [1000, 9000], "manifest_sha256": "m" * 8,
         "evidence_source": "test"}
    b.update(kw)
    return b


def _bound_probe(comp="00", *, n=100, sb=50, sa=48, seed=730000,
                 ckpt="ck", report="r" * 64):
    """真实绑定的 forgetting probe（CI=Wilson(counts)，hash 绑定全部证据）。"""
    p = {"comp": comp, "eligible_n": n,
         "successes_before": sb, "successes_after": sa,
         "success_rate_before": sb / n, "success_rate_after": sa / n,
         "probe_seed": seed, "checkpoint_sha256": ckpt,
         "report_sha256": report,
         "ci95_before": wilson_interval(sb, n),
         "ci95_after": wilson_interval(sa, n)}
    p["probe_sha256"] = probe_evidence_sha256(p)
    return p


def _good_gate_kwargs(comp_id="01"):
    spec = CompPlanSpec(SPEC)
    cid, _comp, board = _pick_comp(spec)
    return dict(
        comp=_ready_comp(comp_id=comp_id),
        binding=_binding(comp_id), active_comp=comp_id,
        expect_spec_sha="s" * 8, expect_checkpoint_sha="ck",
        learning={"bc_nll_start": 1.0, "bc_nll_end": 0.8, "anchor_kl": 0.01,
                  "nan": False, "checkpoint_sha256": "ck",
                  "spec_sha256": "s" * 8},
        behavior={"eligible_n": 20, "strict_success_lobbies": 20, "games": 320,
                  "panel_free": True, "bot_only": True, "clean": True,
                  "evidence_verified": True, "continue_until_turn": 15,
                  "max_turns": 15, "checkpoint_sha256": "ck",
                  "seed_base": 1000, "spec_sha256": "s" * 8},
        stability={"mean_rank_diff_ub95": 0.2, "top4_diff_lb95": -0.01,
                   "survive_t15_diff_lb95": -0.01, "strength_t15_ratio": 0.95,
                   "checkpoint_sha256": "ck", "spec_sha256": "s" * 8,
                   "panels": [
                       {"games": 320, "seed_base": 1000,
                        "checkpoint_sha256": "ck", "bot_only": True,
                        "panel_free": True, "continue_until_turn": 15,
                        "max_turns": 15, "clean": True, "eligible_n": 20,
                        "strict_success_lobbies": 20},
                       {"games": 320, "seed_base": 9000,
                        "checkpoint_sha256": "ck", "bot_only": True,
                        "panel_free": True, "continue_until_turn": 15,
                        "max_turns": 15, "clean": True, "eligible_n": 20,
                        "strict_success_lobbies": 20}]},
        forgetting=[_bound_probe("00", n=4000, sb=2000, sa=1990)],
        mastered=["00"],
        upgrade_baseline={"pi0_upgrade": 0.05, "tier5_t12_ratio": 0.40,
                          "health_guard_ok": True, "rank_guard_ok": True},
        upgrade_arm={"pi0_upgrade": 0.08, "tier5_t12_ratio": 0.55,
                     "health_guard_ok": True, "rank_guard_ok": True})


def test_curriculum_plan_requires_ready():
    st = CurriculumState()
    st.plan({"01": {"candidate_status": "needs_capture"}})
    assert st.state == "data_repair" and st.active_comp == ""
    st2 = CurriculumState()
    st2.plan({"01": _ready_comp("a", 0.2, "01"),
              "02": _ready_comp("b", 0.5, "02")})
    assert st2.active_comp == "02" and st2.state == "replay_ready"
    assert st2.order[0] == "02"


def test_curriculum_gate_fail_never_advances_and_rollback():
    st = CurriculumState()
    comps = {"01": _ready_comp("a", 0.5, "01"), "02": _ready_comp("b", 0.1, "02")}
    st.plan(comps)
    st.record_gate({"all_pass": False, "failed": ["behavior"],
                    "insufficient": [], "binding": _binding("01")}, comps=comps)
    assert st.state == "active_mixed"
    assert st.active_comp == "01"          # 不自动切下一套
    st.record_gate({"all_pass": False, "failed": ["data"],
                    "insufficient": [], "binding": _binding("01")}, comps=comps)
    assert st.state == "data_repair"
    # 回退记录仍保留路径；真实恢复由 RollbackSnapshot 测试覆盖
    st.mark_rollback(model="m.pt", trainer="t.pt", rng="r.json",
                     curriculum_manifest="m.json", reason="rank_drop")
    assert st.rollback["model"] == "m.pt"


def test_curriculum_gate_binding_mismatch_rejected():
    st = CurriculumState()
    comps = {"01": _ready_comp("a", 0.5, "01"), "02": _ready_comp("b", 0.1, "02")}
    st.plan(comps)
    st.record_gate({"all_pass": True, "failed": [], "insufficient": [],
                    "binding": _binding("02")}, comps=comps)
    assert st.state != "mastered" and st.active_comp == "01"
    assert st.last_gate.get("binding_errors")


def test_curriculum_gate_pass_and_allow_next():
    st = CurriculumState()
    comps = {"01": _ready_comp("a", 0.5, "01"), "02": _ready_comp("b", 0.1, "02")}
    st.plan(comps)
    st.record_gate({"all_pass": True, "failed": [], "insufficient": [],
                    "binding": _binding("01")}, comps=comps)
    assert st.state == "mastered" and st.active_comp == "01"
    st2 = CurriculumState()
    st2.plan(comps)
    st2.record_gate({"all_pass": True, "failed": [], "insufficient": [],
                     "binding": _binding("01")}, comps=comps, allow_next=True)
    assert st2.active_comp == "02" and st2.state == "active_bootstrap"
    # 未 mastered 时禁止 activate 下一套
    st3 = CurriculumState()
    st3.plan(comps)
    with pytest.raises(ValueError):
        st3.activate("02", comps=comps)


def test_gates_all_pass_and_insufficient():
    kw = _good_gate_kwargs()
    gate = evaluate_gates(**kw)
    assert gate["all_pass"], gate
    ins = evaluate_gates(comp={"candidate_status": "needs_capture"},
                         binding={}, active_comp="")
    assert ins["all_pass"] is False
    assert isinstance(ins["insufficient"], list) and ins["insufficient"]


def test_behavior_gate_rejects_20_game_fake_pass():
    comp = _ready_comp()
    comp.update({"games": 20, "eligible_n": 20, "strict_success_lobbies": 20})
    g = behavior_gate(comp)
    assert not g["ok"]
    assert any("games" in r for r in g["reasons"])
    comp2 = _ready_comp()
    comp2.update({"bot_only": False})
    assert not behavior_gate(comp2)["ok"]


def test_forgetting_gate_n0_and_mastered_coverage():
    assert not forgetting_gate([{"comp": "00", "success_rate_before": 0.5,
                                 "success_rate_after": 0.5, "eligible_n": 0}],
                               mastered=["00"])["ok"]
    # 首套无旧 comp 必须显式例外；不是静默 pass
    g0 = forgetting_gate([], mastered=[], first_comp=True)
    assert g0["ok"] and g0.get("exception") == "no_old_comp_exception"
    # 缺 mastered probe -> fail
    assert not forgetting_gate([], mastered=["00"])["ok"]


def test_upgrade_bias_schedule_last_quarter_free():
    assert CurriculumState.upgrade_bias_w(0.0) == 0.5
    assert CurriculumState.upgrade_bias_w(0.5) == 0.25
    assert CurriculumState.upgrade_bias_w(0.75) == 0.0
    assert CurriculumState.upgrade_bias_w(1.0) == 0.0
    assert wilson_lower(0, 0) == 0.0
    assert 0.0 < wilson_lower(10, 20) < 0.5


# ══════════════════════════════════════════════════════════════════════
# 工具链端到端：capture -> build -> manifest -> dataset/validate
# ══════════════════════════════════════════════════════════════════════
def test_build_pipeline_end_to_end(tmp_path):
    _require_engine_372()
    from b15_build_comp_replay import build
    spec = CompPlanSpec(SPEC)
    cid, _comp, board = _pick_comp(spec)
    if cid is None:
        pytest.skip("25 套 spec 中没有可合成结构成功路径")
    episodes = ([_strict_episode(f"e{i}", f"g{i}", board) for i in range(20)]
                + [_strict_episode(f"v{i}", f"vg{i}", board, split="val")
                   for i in range(20)])
    cap = tmp_path / "capture.jsonl"
    _write_capture(cap, episodes)
    out = tmp_path / "out"
    inv = {"schema": "hsbg.replay_inventory.v1", "episodes": [], "files": [],
           "stats": {}}
    res = build(inv, SPEC, out_dir=str(out), ban_ids=[BAN_TRINKET_DEFAULT],
                strict_clean=True, no_synthetic=True,
                captures=[str(cap)], engine_verify=_fake_verify)
    comp = res["comps"][cid]
    assert comp["candidate_status"] == "replay_ready", comp
    assert comp["success_episodes"] == 20
    assert comp["strict_success_lobbies"] == 20
    assert comp["engine_verified"] is True
    assert comp["score"] is not None
    m = load_manifest(str(out / "manifest.json"))
    assert m["curriculum"]["active_comp"] == cid
    assert m["curriculum"]["state"] == "replay_ready"
    assert m["version"]["runtime_baseline"] == RUNTIME_BASELINE
    rep = validate_manifest(m, manifest_path=str(out / "manifest.json"))
    assert rep["ok"], rep["errors"]
    ds = ReplayDataset.from_manifest(str(out / "manifest.json"))
    assert len(ds) == 100 and len(ds.episodes) == 20
    assert set(str(x) for x in ds.split) == {"train"}
    curve = json.loads((out / "tempo_curve.json").read_text(encoding="utf-8"))
    assert curve["n_games"] == 20
    assert curve["min_games"] == 30


def test_b5_structural_pass_is_not_strict_success():
    from b15_build_comp_replay import Catalog, evaluate_capture_episode
    spec = CompPlanSpec(SPEC)
    cid, comp, board = _pick_comp(spec)
    if cid is None:
        pytest.skip("无合成路径")
    ep = _strict_episode("e1", "g1", board)
    # 删掉 t15 与 payoff/buy 证据：盘面结构仍可能成立，但 strict 必须 False
    ep["steps"] = [s for s in ep["steps"] if int(s["turn"]) < 15]
    for s in ep["steps"]:
        s["events"] = []
        s["visible"]["events"] = []
        if int(s.get("action", 0)) == int(A_BUY):
            s["action"] = int(A_END)
    info = evaluate_capture_episode(ep, comp, Catalog(spec), spec)
    assert info["structural_pass"] is True
    assert info["strict_success"] is False
    assert info["success"] is False
    assert info["survived_t15"] is False


def test_build_rejects_unverified_and_unknown_encoding(tmp_path):
    _require_engine_372()
    from b15_build_comp_replay import build
    spec = CompPlanSpec(SPEC)
    cid, _comp, board = _pick_comp(spec)
    if cid is None:
        pytest.skip("无合成路径")
    eps = [_strict_episode(f"e{i}", f"g{i}", board, engine_verified=False)
           for i in range(20)]
    cap = tmp_path / "capture.jsonl"
    _write_capture(cap, eps)
    res = build({"schema": "hsbg.replay_inventory.v1", "episodes": []}, SPEC,
                out_dir=str(tmp_path / "out"), ban_ids=[BAN_TRINKET_DEFAULT],
                strict_clean=True, no_synthetic=True, captures=[str(cap)],
                engine_verify=_fake_verify)
    assert res["comps"][cid]["candidate_status"] != "replay_ready"


def test_inventory_scan_review_file(tmp_path):
    from b15_replay_inventory import scan_file
    p = tmp_path / "games_meta.jsonl"
    row = {
        "game_id": "g1", "seed": 1, "rank": 2, "illegal_actions": 0,
        "comp_review": {
            "snapshots": {"5": {"turn": 5, "tier": 3, "health": 30,
                                "gold": 7, "board": [549, 117], "hand": [],
                                "shop": []}},
            "actions": [{"turn": 0, "a": 31, "tier": 1, "health": 30,
                         "gold": 0, "board": []}],
            "final": {"turn": 13, "tier": 5, "health": -1, "gold": 0,
                      "board": [549, 117]},
        },
    }
    p.write_text(json.dumps(row) + "\n", encoding="utf-8")
    rec = scan_file(str(p), max_rows=10, ban_ids=[BAN_TRINKET_DEFAULT])
    assert rec["kinds"].get("review_meta") == 1
    assert len(rec["episodes"]) == 1
    ep = rec["episodes"][0]
    assert ep["quality_level"] == "owned_only"
    assert 549 in ep["board_card_nums"]
    assert "missing_engine_mask" in ep["rejection_reason"]


def test_run_comp_curriculum_resolve(tmp_path):
    _require_engine_372()
    from b15_build_comp_replay import build
    import run_comp_curriculum as rcc
    spec = CompPlanSpec(SPEC)
    cid, _comp, board = _pick_comp(spec)
    if cid is None:
        pytest.skip("25 套 spec 中没有可合成结构成功路径")
    cap = tmp_path / "capture.jsonl"
    _write_capture(cap, [_strict_episode(f"e{i}", f"g{i}", board)
                         for i in range(20)])
    out = tmp_path / "out"
    build({"schema": "hsbg.replay_inventory.v1", "episodes": []}, SPEC,
          out_dir=str(out), ban_ids=[BAN_TRINKET_DEFAULT], strict_clean=True,
          no_synthetic=True, captures=[str(cap)], engine_verify=_fake_verify)
    m = load_manifest(str(out / "manifest.json"))
    st = CurriculumState.load(str(out / "curriculum.json"))
    res = rcc.resolve(m, st, progress=0.1, out_dir=str(out), python_exe="python",
                      minutes=1.0, games=2)
    assert res["status"] == "ready"
    argv = res["command_argv"]
    assert "--forced-upgrade" in argv and argv[argv.index("--forced-upgrade") + 1] == "0"
    assert "--comp-buy-bias" in argv and argv[argv.index("--comp-buy-bias") + 1] == "0"
    assert "--move-guard" in argv and argv[argv.index("--move-guard") + 1] == "0"
    assert "--replay-manifest" in argv
    assert res["env"]["HSBRSIM_BAN_TRINKETS"] == BAN_TRINKET_DEFAULT
    # 全 free 尾段：progress>=0.75 自动清掉 comp/upgrade/keep
    res_ft = rcc.resolve(m, st, progress=0.8, out_dir=str(out),
                         python_exe="python", minutes=1.0, games=2,
                         comp_plan_w=0.5, comp_plan_keep_w=0.2)
    assert res_ft["free_tail"] is True
    assert res_ft["upgrade_bias_w"] == 0.0
    argv_ft = res_ft["command_argv"]
    assert argv_ft[argv_ft.index("--comp-plan-w") + 1] == "0.0"
    assert argv_ft[argv_ft.index("--comp-plan-keep-w") + 1] == "0.0"
    # 非 ready -> 不生成命令
    m2 = dict(m)
    m2["comps"] = {k: {**v, "candidate_status": "needs_capture"}
                   for k, v in dict(m["comps"]).items()}
    st2 = CurriculumState()
    st2.plan(m2["comps"])
    res2 = rcc.resolve(m2, st2, progress=0.1, out_dir=str(out),
                       python_exe="python", minutes=1.0, games=2)
    assert res2["status"] == "insufficient" and "command" not in res2
