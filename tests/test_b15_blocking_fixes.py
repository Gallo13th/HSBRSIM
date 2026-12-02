"""B15 终审 B1–B9 反例回归：真实 BC / 泄漏 / guard / validator / gate / free /
capture / rollback / 版本锁。

这些用例针对 Astra 终审明确列出的“假通过”路径；任何一条退化都应失败。
"""

from __future__ import annotations

import json
import os
import sys
from types import SimpleNamespace

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT, os.path.join(ROOT, "scripts"),
          os.path.dirname(os.path.abspath(__file__))):
    if p not in sys.path:
        sys.path.insert(0, p)

from hsbg.az.train.comp_curriculum import (  # noqa: E402
    CurriculumState,
    RollbackSnapshot,
    behavior_gate,
    forgetting_gate,
    probe_evidence_sha256,
    wilson_interval,
)
from hsbg.az.train.comp_replay import (  # noqa: E402
    BAN_TRINKET_DEFAULT,
    ReplayBCConfig,
    ReplayDataset,
    replay_bc_step,
    validate_episode,
    validate_manifest,
)
from hsbg.az.train.replay_capture import ReplayCapture  # noqa: E402
from hsbg.az.train.upgrade_action_bias import (  # noqa: E402
    TempoCurve,
    UpgradeActionBias,
    UpgradeBiasConfig,
    resolve_upgrade_bias_config,
)
from hsbg.az.train.version_lock import (  # noqa: E402
    AGENTS_BASELINE,
    RUNTIME_BASELINE,
    manifest_version_errors,
    version_lock_report,
)
from hsbg.env.action_space_std import A_BUY, A_END, A_UPGRADE, N_ACTIONS  # noqa: E402
from hsbg.env.obs_std import (  # noqa: E402
    GLOBAL_FIELD_INDEX,
    GLOBAL_FIELD_SCALE,
    MINION_ATK,
    MINION_F,
    MINION_HP,
    MINION_PRESENT,
    OBS_FLOATS,
    SLICE_BOARD,
)

SPEC = os.path.join(ROOT, "data", "comp_bias_current_25.json")


# ══════════════════════════════════════════════════════════════════════
# 公共构造
# ══════════════════════════════════════════════════════════════════════
def _set_global(f, name, value):
    f[int(GLOBAL_FIELD_INDEX[name])] = float(value) / float(
        GLOBAL_FIELD_SCALE.get(name, 1.0) or 1.0)


def _features(*, turn=6, tier=3, health=30, gold=20, upgrade_cost=7,
              board=((30, 30), (32, 32), (28, 28), (29, 29))):
    f = np.zeros(OBS_FLOATS, dtype=np.float32)
    _set_global(f, "turn", turn)
    _set_global(f, "tier", tier)
    _set_global(f, "health", health)
    _set_global(f, "gold", gold)
    _set_global(f, "upgrade_price", upgrade_cost)
    base = int(SLICE_BOARD.start)
    for i, (atk, hp) in enumerate(list(board)[:7]):
        off = base + i * int(MINION_F)
        f[off + int(MINION_PRESENT)] = 1.0
        f[off + int(MINION_ATK)] = float(atk)
        f[off + int(MINION_HP)] = float(hp)
    return f


def _mask(upgrade=True, end=True, extra=True):
    m = np.zeros(N_ACTIONS, dtype=bool)
    m[int(A_END)] = bool(end)
    m[int(A_UPGRADE)] = bool(upgrade)
    if extra:
        m[1] = True
    return m


def _curve():
    return TempoCurve.fit([(f"g{i}", 6, 3, 100.0) for i in range(30)])


def _bias():
    return UpgradeActionBias(UpgradeBiasConfig(w=0.5), tempo_curve=_curve())


def _version_block():
    return {
        "schema": "hsbg.version_lock.v1",
        "runtime_baseline": RUNTIME_BASELINE,
        "agents_baseline": AGENTS_BASELINE,
        "agents_baseline_outdated": True,
        "expected_runtime": RUNTIME_BASELINE,
        "actual_game_version": RUNTIME_BASELINE,
        "actual_rules_version": "37.2.0",
        "catalog_hash": "c" * 64,
        "rules_hash": "r" * 64,
        "layout_hash": "l" * 64,
        "banned_trinkets": [BAN_TRINKET_DEFAULT],
        "conflict": False,
        "conflict_note": "test",
    }


def _manifest(tmp_path, episodes, *, build_number=RUNTIME_BASELINE, version=None):
    replay = tmp_path / "replays.jsonl"
    with open(replay, "w", encoding="utf-8") as fh:
        for ep in episodes:
            fh.write(json.dumps(ep) + "\n")
    from hsbg.az.train.comp_replay import sha256_file
    m = {
        "schema": "hsbg.comp_replay.manifest.v1",
        "ban_ids": [BAN_TRINKET_DEFAULT],
        "build_number": str(build_number),
        "version": dict(version or _version_block()),
        "replay_file": "replays.jsonl",
        "replay_sha256": sha256_file(str(replay)),
        "comps": {},
        "curriculum": {},
    }
    mp = tmp_path / "manifest.json"
    mp.write_text(json.dumps(m), encoding="utf-8")
    return m, mp


def _episode(eid, group, *, split="train", with_state=True, action=0,
             mask=None, accepted=True):
    f = _features(turn=5)
    m = _mask() if mask is None else mask
    st = {
        "step_id": 0, "turn": 5, "health": 30,
        "action": int(action), "mask": np.asarray(m).tolist(),
        "features": f.tolist(), "cards": np.zeros(124, np.int64).tolist(),
        "visible": {"board": [], "shop": [], "hand": []},
        "executed": True, "accepted": bool(accepted), "origin": "raw",
        "state_json": "state" if with_state else None,
        "pre_state_hash": f"{group}-0", "post_state_hash": f"{group}-1",
    }
    return {
        "schema": "hsbg.comp_replay.v1", "episode_id": eid,
        "run_id": "r", "original_game_id": group, "group_id": group,
        "worker": 0, "seat": 0, "seed": 1, "start_turn": 1, "end_turn": 15,
        "terminated": True, "truncated": False, "split": split,
        "clean_verified": True, "learner_owned": True,
        "episode_success": True, "outcome": "success",
        "quality_level": "trajectory_replayable",
        "card_encoding": "spec_code", "build_number": RUNTIME_BASELINE,
        "engine_verified": True,
        "source": {"path": "t", "sha256": "0" * 64, "row": 1,
                   "ban_ids": [BAN_TRINKET_DEFAULT],
                   "build_number": RUNTIME_BASELINE,
                   "verified_by": "engine", "original_split": split},
        "steps": [st],
    }


# ══════════════════════════════════════════════════════════════════════
# B1：真实模型 + trainer 的小型 BC update（不是 mock loss）
# ══════════════════════════════════════════════════════════════════════
def test_b1_real_model_trainer_bc_update_does_not_crash():
    try:
        import torch  # noqa: F401
    except BaseException as exc:  # noqa: BLE001
        pytest.skip(f"torch 不可用: {exc}")
    from hsbg.az.train.model import build_net
    from hsbg.az.train.ppo import PPOConfig
    from hsbg.az.train.ppo_trainer import PPOTrainer
    torch.manual_seed(0)
    model = build_net(hidden=32, arch="tiny")
    trainer = PPOTrainer(model, PPOConfig(device="cpu", lr=1e-3))
    n = 8
    m = _mask()
    ds = ReplayDataset(
        features=np.zeros((n, OBS_FLOATS), np.float32),
        cards=np.zeros((n, 124), np.int16),
        masks=np.tile(m, (n, 1)), actions=np.zeros(n, np.int64),
        episode_ids=np.arange(n, dtype=np.int32),
        groups=np.array(["a"] * n, object),
        split=np.array(["train"] * n, object),
        quality=np.array(["trajectory_replayable"] * n, object),
        origin=np.array(["historical"] * n, object),
        comp_ids=np.array(["01"] * n, object),
        episodes=[{} for _ in range(n)])
    # 默认 forward 必须解析到 ppo.forward_model（B1：entity_model 无该函数）
    out = replay_bc_step(model, ds, trainer.optimizer,
                         np.random.default_rng(0),
                         config=ReplayBCConfig(coef=0.004, batch_size=n),
                         ppo_grad_norm=1.0, ppo_update_norm=1.0,
                         progress=0.5)
    assert out["step_taken"] is True, out
    assert out["replay_bc_update_norm"] > 0.0
    assert np.isfinite(out["replay_bc_loss"])


# ══════════════════════════════════════════════════════════════════════
# B2：train/val/test 泄漏 + 分组 split
# ══════════════════════════════════════════════════════════════════════
def test_b2_train_val_test_no_leakage(tmp_path):
    eps = [_episode("tr", "g_train", split="train"),
           _episode("va", "g_val", split="val"),
           _episode("te", "g_test", split="test")]
    _m, mp = _manifest(tmp_path, eps)
    tr = ReplayDataset.from_manifest(str(mp), split="train")
    va = ReplayDataset.from_manifest(str(mp), split="val")
    te = ReplayDataset.from_manifest(str(mp), split="test")
    assert {str(x) for x in tr.groups} == {"g_train"}
    assert {str(x) for x in va.groups} == {"g_val"}
    assert {str(x) for x in te.groups} == {"g_test"}
    assert set(str(x) for x in tr.split) == {"train"}


def test_b2_rollback_restores_model_optimizer_rng_curriculum(tmp_path):
    try:
        import torch
    except BaseException as exc:  # noqa: BLE001
        pytest.skip(f"torch 不可用: {exc}")
    model = torch.nn.Linear(4, 3)
    opt = torch.optim.Adam(model.parameters(), lr=0.01)
    rng = np.random.default_rng(123)
    cur = CurriculumState(state="active_bootstrap", active_comp="01",
                          mastered=["00"], comp_decisions=1000.0)
    snap = RollbackSnapshot.capture(str(tmp_path / "snap"), model=model,
                                    optimizer=opt, rng=rng, curriculum=cur,
                                    reason="test")
    w0 = model.weight.detach().clone()
    r0 = rng.integers(0, 2 ** 31)
    with torch.no_grad():
        model.weight.add_(5.0)
    model(torch.ones(1, 4)).sum().backward()
    opt.step()
    cur.active_comp = "02"
    cur.comp_decisions = 999999.0
    got = snap.restore(model=model, optimizer=opt, rng=rng, curriculum=cur)
    assert torch.allclose(model.weight, w0)
    assert cur.active_comp == "01" and cur.mastered == ["00"]
    assert cur.comp_decisions == pytest.approx(1000.0)
    assert rng.integers(0, 2 ** 31) == r0   # RNG 状态被恢复到 capture 时刻
    assert got["active_comp"] == "01"


# ══════════════════════════════════════════════════════════════════════
# B3：guard 历史自愈 / damage_stop 同回合保持 / NaN 不崩
# ══════════════════════════════════════════════════════════════════════
def test_b3_history_self_heals_even_when_early_guards_block():
    comp = _bias()
    c = np.zeros(124, np.int64)
    # t1: turn_window 提前返回，但生命必须已观察
    r1 = comp.bias(_features(turn=1, tier=1), c, _mask(), game_id=1, seat=0,
                   tempo_ratio=1.2)
    assert r1.reason == "turn_window"
    # t2: reserve_gold 提前返回；历史仍写入
    r2 = comp.bias(_features(turn=2, tier=2, gold=9, upgrade_cost=7), c,
                   _mask(), game_id=1, seat=0, tempo_ratio=1.2)
    assert r2.reason == "reserve_gold"
    # t3: 有 t2 历史 -> 不应 missing_history；用显式 tempo 绕过 bin
    r3 = comp.bias(_features(turn=5, tier=2), c, _mask(), game_id=1, seat=0,
                   tempo_ratio=1.2)
    assert r3.reason not in ("missing_history",)
    assert r3.reason == "applied"


def test_b3_damage_stop_persists_whole_turn():
    comp = _bias()
    c = np.zeros(124, np.int64)
    assert comp.bias(_features(turn=1, tier=1, health=40), c, _mask(),
                     game_id=2, seat=0, tempo_ratio=1.2).reason == "turn_window"
    r = comp.bias(_features(turn=2, tier=2, health=30), c, _mask(),
                  game_id=2, seat=0, tempo_ratio=1.2)
    assert r.reason == "damage_stop" and r.damage == pytest.approx(10.0)
    # 同回合第二次调用（生命没再变）仍必须 damage_stop，不能 dm=0 恢复
    r2 = comp.bias(_features(turn=2, tier=2, health=30), c, _mask(),
                   game_id=2, seat=0, tempo_ratio=1.2)
    assert r2.reason == "damage_stop" and r2.damage == pytest.approx(10.0)


def test_b3_nan_validated_before_int_cast_and_note_execution_only_after_accept():
    comp = _bias()
    f = _features()
    f[int(GLOBAL_FIELD_INDEX["turn"])] = np.nan
    r = comp.bias(f, np.zeros(124, np.int64), _mask(), game_id=3, seat=0,
                  tempo_ratio=1.2)
    assert r.reason == "bad_features"      # 不抛 ValueError
    # 决定动作不计数；只有 accepted 执行后才占 quota
    comp.note_execution(int(A_UPGRADE), game_id=4, seat=0, turn=6,
                        accepted=False)
    assert comp.stats().get("upgrade_bias_executed", 0.0) == 0.0
    comp.note_execution(int(A_UPGRADE), game_id=4, seat=0, turn=6,
                        accepted=True)
    assert comp.stats().get("upgrade_bias_executed", 0.0) == 1.0


# ══════════════════════════════════════════════════════════════════════
# B4/B9：validator fail-closed（空 ban / 缺 state / 坏 action / 版本）
# ══════════════════════════════════════════════════════════════════════
def test_b4_validator_bad_action_and_missing_state_fail_closed(tmp_path):
    ep = _episode("e", "g", action=-1)
    rep = validate_episode(ep, require_trajectory=True)
    assert not rep["ok"] and any("越界" in e for e in rep["errors"])
    ep2 = _episode("e2", "g2")
    ep2["steps"][0]["action"] = 99999
    rep2 = validate_episode(ep2, require_trajectory=True)
    assert not rep2["ok"] and any("越界" in e for e in rep2["errors"])
    ep3 = _episode("e3", "g3", with_state=False)
    rep3 = validate_episode(ep3, require_trajectory=True)
    assert not rep3["ok"] and any("state_json" in e for e in rep3["errors"])


def test_b4_empty_ban_and_agents_baseline_rejected(tmp_path):
    from b15_replay_validate import audit_manifest
    from hsbg.az.train.comp_replay import load_manifest
    _m, mp = _manifest(tmp_path, [_episode("e", "g")])
    m = load_manifest(str(mp))
    errs = audit_manifest(m, {"stats": {}}, require_clean=True,
                          require_ban=[])
    assert any("不能为空" in e for e in errs)
    m2 = dict(m)
    m2["build_number"] = AGENTS_BASELINE
    errs2 = audit_manifest(m2, {"stats": {}}, require_clean=True,
                           require_ban=[BAN_TRINKET_DEFAULT])
    # ``AGENTS_BASELINE`` 现在是历史 37.0.2.256589；manifest_version_errors 会拒绝它。
    assert any(AGENTS_BASELINE in e for e in errs2)


def test_b9_version_lock_and_manifest_fields():
    rep = version_lock_report()
    assert rep["runtime_baseline"] == RUNTIME_BASELINE
    assert rep["agents_baseline"] == AGENTS_BASELINE
    actual = rep["actual_game_version"]
    if not actual:
        pytest.skip("引擎不可用：版本锁只能做静态常量断言")
    if actual != RUNTIME_BASELINE:
        # M1 Python 侧已切到 37.2；引擎数据/版本尚未落地，fail-closed 是预期中间态。
        pytest.skip(
            f"引擎侧尚未到 {RUNTIME_BASELINE}（当前 {actual}）："
            f"版本锁 fail-closed 属预期中间态，M0/M1 engine 落地后本用例转正")
    # 引擎已是 37.2：旧 AGENTS 历史基线要被如实记录/拒绝，但不再算 conflict。
    assert rep["conflict"] is False
    assert rep["agents_baseline_outdated"] is True
    assert rep["ok"] is True
    m = {"build_number": AGENTS_BASELINE, "version": {}}
    assert manifest_version_errors(m, require=True)


def test_b8_per_comp_progress_and_free_tail_not_global_cum():
    cur = CurriculumState(budget={"max_decisions_per_comp": 1000,
                                  "min_free_tail_frac": 0.25})
    assert cur.progress() == 0.0
    cur.add_decisions(100)
    assert cur.progress() == pytest.approx(0.1) and not cur.free_tail()
    cur.add_decisions(800)
    assert cur.progress() == pytest.approx(0.9) and cur.free_tail()


# ══════════════════════════════════════════════════════════════════════
# B6：20 局假通过 / forgetting n=0 反例
# ══════════════════════════════════════════════════════════════════════
def _ready_comp(**kw):
    c = {"candidate_status": "replay_ready", "success_episodes": 20,
         "val_episodes": 20, "complete_rate": 1.0, "illegal": 0,
         "ban_hits": 0, "eligible_n": 20, "strict_success_lobbies": 20,
         "games": 320, "panel_free": True, "bot_only": True, "clean": True,
         "evidence_verified": True, "continue_until_turn": 15,
         "checkpoint_sha256": "ck", "seed_base": 1000,
         "engine_verified": True, "encoding_uncertain": False}
    c.update(kw)
    return c


def test_b6_behavior_gate_20_games_fake_pass_fails():
    g = behavior_gate(_ready_comp(games=20))
    assert not g["ok"] and any("games" in r for r in g["reasons"])
    # 20/20 但非 bot-only / 非 t15 / 非 clean 也不能 pass
    for kw in ({"bot_only": False}, {"continue_until_turn": 12},
               {"clean": False}, {"evidence_verified": False}):
        assert not behavior_gate(_ready_comp(**kw))["ok"]


def test_b6_forgetting_gate_n0_and_first_comp_exception():
    assert not forgetting_gate(
        [{"comp": "00", "success_rate_before": 0.5,
          "success_rate_after": 0.5, "eligible_n": 0}], mastered=["00"])["ok"]
    exc = forgetting_gate([], mastered=[], first_comp=True)
    assert exc["ok"] and exc["exception"] == "no_old_comp_exception"
    assert not forgetting_gate([], mastered=["00"])["ok"]


# ══════════════════════════════════════════════════════════════════════
# B7：free 继承 COMP_BUY_BIAS / 空 ban 反例
# ══════════════════════════════════════════════════════════════════════
def test_b7_free_profile_clears_inherited_comp_buy_bias():
    from b15_comp_eval_human import apply_free_profile, resolve_required_bans
    env = {"HSBRSIM_COMP_BUY_BIAS": "1", "HSBRSIM_FORCE_UPGRADE": "1",
           "HSBRSIM_COMP_PLAN_W": "0.5", "HSBRSIM_COMP_PLAN_ONLY": "01",
           "HSBRSIM_UPGRADE_BIAS_W": "0.5", "HSBRSIM_COMP_RERANK_K": "3"}
    apply_free_profile(env)
    assert env["HSBRSIM_COMP_BUY_BIAS"] == "0"
    assert env["HSBRSIM_FORCE_UPGRADE"] == "0"
    assert env["HSBRSIM_COMP_PLAN_W"] == "0"
    assert env["HSBRSIM_UPGRADE_BIAS_W"] == "0"
    assert env["HSBRSIM_COMP_RERANK_K"] == "0"
    assert "HSBRSIM_COMP_PLAN_ONLY" not in env
    with pytest.raises(ValueError):
        resolve_required_bans("")
    assert resolve_required_bans(BAN_TRINKET_DEFAULT) == [BAN_TRINKET_DEFAULT]


def test_b7_comp_buy_explicit_zero_beats_env(monkeypatch):
    from hsbg.az.train.comp_buy import CompBuyBias
    monkeypatch.setenv("HSBRSIM_COMP_BUY_BIAS", "1")
    # None = 未设置 -> env fallback（旧行为兼容）
    b_env = CompBuyBias(SimpleNamespace(comp_buy_bias=None))
    assert b_env.mode == 1.0 and b_env.explicit is False
    # 显式 0 -> 压过 env（free 协议）
    b0 = CompBuyBias(SimpleNamespace(comp_buy_bias=0.0))
    assert b0.enabled is False and b0.explicit is True and b0.mode == 0.0


def test_b7_ban_resolution_is_fail_closed():
    from b15_comp_eval_human import resolve_required_bans
    with pytest.raises(ValueError):
        resolve_required_bans("")
    with pytest.raises(ValueError):
        resolve_required_bans("OTHER_ID")
    assert resolve_required_bans(BAN_TRINKET_DEFAULT)


# ══════════════════════════════════════════════════════════════════════
# 真实 capture schema 往返（小型 fake Engine，但必须走 build 验证）
# ══════════════════════════════════════════════════════════════════════
class _FakeGame:
    """最小 fake Engine：state_json/player_json/view/legal_mask/step。"""

    def __init__(self, seed=1, target=2896):
        self.seed = seed
        self.turn = 10
        self._n = 0
        self.gold = 10
        self.health = 30
        self.target = int(target)
        self.board = []
        self.worker = 0

    def state_json(self):
        return json.dumps({"seed": self.seed, "turn": self.turn,
                           "gold": self.gold, "health": self.health,
                           "board": list(self.board), "n": self._n},
                          sort_keys=True)

    def player_json(self, seat):
        return json.dumps({
            "playstate": "recruit", "turn": self.turn, "gold": self.gold,
            "health": self.health, "tier": 3,
            "board": [{"card": c - 1} for c in self.board],
            "hand": [], "shop": [{"card": self.target - 1, "cost": 3}]})

    def view(self, seat):
        return json.dumps({"me": json.loads(self.player_json(seat))})

    def legal_mask(self, seat):
        m = bytearray(245)
        m[int(A_END)] = 1
        m[int(A_BUY)] = 1
        m[int(A_UPGRADE)] = 1
        return bytes(m)

    def step(self, seat, action):
        self._n += 1
        if int(action) == int(A_BUY):
            self.gold -= 3
            self.board.append(self.target)
        if int(action) == int(A_END):
            self.turn += 1


def test_capture_schema_roundtrip_through_build_and_validation(tmp_path):
    from b15_build_comp_replay import build
    from hsbg.az.train.comp_plan_bias import CompPlanSpec
    _vrep = version_lock_report()
    if _vrep["actual_game_version"] != RUNTIME_BASELINE:
        pytest.skip(
            f"引擎侧尚未到 {RUNTIME_BASELINE}（当前 "
            f"{_vrep['actual_game_version'] or '不可用'}）：build_version_block "
            f"fail-closed 属预期中间态，M0/M1 engine 落地后本用例转正")
    spec = CompPlanSpec(SPEC)
    from test_comp_replay import _pick_comp
    cid, comp, board = _pick_comp(spec)
    if cid is None:
        pytest.skip("无可用 comp")
    capdir = tmp_path / "captures"
    cap = ReplayCapture(str(capdir), run_id="rt", split="train",
                        build_number=RUNTIME_BASELINE,
                        ban_ids=[BAN_TRINKET_DEFAULT])
    g = _FakeGame(seed=7, target=int(board[0]))
    g.turn = 1
    g.board = list(board)
    g.health = 30
    m = _mask(upgrade=False, extra=False)
    m[int(A_BUY)] = True
    f = _features(turn=1)
    cards = np.zeros(124, np.int64)
    seq = [int(A_BUY)] + [int(A_END)] * 7
    for a in seq:
        cap.pre_step(g, 0, features=f, cards=cards, mask=m, action=a,
                     turn=int(g.turn), game_id=1)
        g.step(0, a)
        cap.post_step(g, 0, a, accepted=True, game_id=1)
    cap.finalize(g, 0, rank=1, terminated=True, truncated=False, game_id=1)
    caps = list(capdir.glob("*.jsonl"))
    assert caps
    # pre 可见信息必须与 post 分离，购买解释用 pre shop
    rec = json.loads(caps[0].read_text(encoding="utf-8").splitlines()[0])
    assert rec["steps"][0]["visible"] == rec["steps"][0]["pre_visible"]
    assert "post_visible" in rec["steps"][0]
    assert rec["steps"][0]["accepted"] is True

    def verifier(ep, ban_ids=None, **_kw):
        rep = validate_episode(ep, ban_ids=ban_ids or [BAN_TRINKET_DEFAULT],
                               require_ban_meta=False, require_trajectory=False)
        return {"ok": bool(rep["ok"]),
                "verified_steps": (len(ep["steps"]) if rep["ok"] else 0),
                "skipped_no_state": 0, "errors": rep["errors"]}

    res = build({"schema": "hsbg.replay_inventory.v1", "episodes": []}, SPEC,
                out_dir=str(tmp_path / "out"), ban_ids=[BAN_TRINKET_DEFAULT],
                strict_clean=True, no_synthetic=True,
                captures=[str(capdir)], engine_verify=verifier)
    mout = res["manifest"]
    assert mout["version"]["runtime_baseline"] == RUNTIME_BASELINE
    rep = validate_manifest(res["manifest"],
                            manifest_path=res["manifest_path"],
                            require_trajectory=False, require_clean=True)
    assert rep["ok"], rep["errors"]
    # 零 payoff/无严格成功：不得把 clean capture 冒充正向 BC（B2/B5）
    assert mout["stats"]["comps_replay_ready"] == 0
    with pytest.raises(ValueError, match="没有可训练 replay"):
        ReplayDataset.from_manifest(res["manifest_path"], split="train",
                                    require_success=True)


# ══════════════════════════════════════════════════════════════════════
# 第二轮终审反例（逐条）
# ══════════════════════════════════════════════════════════════════════
def test_b2_default_loader_rejects_original_evaluation_and_null_accepted(tmp_path):
    ep = _episode("ev", "g_ev", split="train")
    ep["source"]["original_split"] = "evaluation"
    _m, mp = _manifest(tmp_path, [ep])
    # 默认 strict 校验直接拒绝；即使 strict=False，loader 也跳过原 evaluation
    with pytest.raises(ValueError):
        ReplayDataset.from_manifest(str(mp), require_success=True)
    with pytest.raises(ValueError, match="没有可训练 replay"):
        ReplayDataset.from_manifest(str(mp), strict=False, require_success=True)
    # accepted=null / 字符串 "True" 都不是真实 bool
    ep2 = _episode("e2", "g2")
    ep2["steps"][0]["accepted"] = None
    rep = validate_episode(ep2, require_trajectory=True)
    assert not rep["ok"] and any("accepted" in e for e in rep["errors"])
    ep3 = _episode("e3", "g3")
    ep3["steps"][0]["accepted"] = "True"
    assert not validate_episode(ep3, require_trajectory=True)["ok"]


def test_b2_unknown_outcome_not_positive_bc(tmp_path):
    ep = _episode("u", "g_u")
    ep.pop("episode_success", None)
    ep.pop("outcome", None)
    _m, mp = _manifest(tmp_path, [ep])
    # 默认 strict 校验直接拒绝；即使 strict=False，loader 也跳过原 evaluation
    with pytest.raises(ValueError):
        ReplayDataset.from_manifest(str(mp), require_success=True)
    with pytest.raises(ValueError, match="没有可训练 replay"):
        ReplayDataset.from_manifest(str(mp), strict=False, require_success=True)


def test_b2_plan_does_not_switch_active_or_clear_budget():
    comps = {"01": {"candidate_status": "replay_ready", "score": 1.0},
             "02": {"candidate_status": "replay_ready", "score": 2.0}}
    cur = CurriculumState(state="active_mixed", active_comp="01",
                          order=["01", "02"], comp_decisions=1.9e6)
    cur.plan(comps)
    assert cur.active_comp == "01" and cur.comp_decisions == pytest.approx(1.9e6)
    cur.activate("01", comps=comps)
    assert cur.comp_decisions == pytest.approx(1.9e6)   # 重复 activate 不清预算
    with pytest.raises(ValueError):
        cur.activate("02", comps=comps)                # 未过 gate 不切下一套


def test_b3_unknown_history_repeated_call_stays_unknown():
    comp = _bias()
    c = np.zeros(124, np.int64)
    f = _features(turn=6, health=30)
    r1 = comp.bias(f, c, _mask(), game_id=9, seat=0, tempo_ratio=1.2)
    r2 = comp.bias(f, c, _mask(), game_id=9, seat=0, tempo_ratio=1.2)
    assert r1.reason == "missing_history"
    assert r2.reason == "missing_history"            # 不能第二次就 applied
    assert r1.damage == 0.0 and r2.damage == 0.0


def test_b4_capture_pre_shop_from_obs_and_per_game_episodes(tmp_path):
    from hsbg.env.obs_std import (ITEM_COST, ITEM_PRESENT, SLICE_CARD_SHOP,
                                  SLICE_SHOP)

    f = _features(turn=3)
    cards = np.zeros(124, np.int64)
    shop_off = int(SLICE_SHOP.start)
    f[shop_off + int(ITEM_PRESENT)] = 1.0
    f[shop_off + int(ITEM_COST)] = 3.0
    cards[int(SLICE_CARD_SHOP.start)] = 2896
    mask = np.zeros(N_ACTIONS, bool)
    mask[int(A_BUY)] = True
    cap = ReplayCapture(str(tmp_path / "cap"), run_id="pre", build_number=RUNTIME_BASELINE,
                        ban_ids=[BAN_TRINKET_DEFAULT])
    for gid in (1, 2):
        g = _FakeGame(seed=gid)
        g.turn = 3
        cap.pre_step(g, 0, features=f, cards=cards, mask=mask,
                     action=int(A_BUY), turn=3, game_id=gid)
        g.step(0, int(A_BUY))
        cap.post_step(g, 0, int(A_BUY), accepted=True, game_id=gid)
        cap.finalize(g, 0, rank=1, terminated=False, truncated=True, game_id=gid)
    rows = [json.loads(x) for x in
            (tmp_path / "cap" / "captures.jsonl").read_text().splitlines()]
    assert len(rows) == 2                       # 每局一条，不能互相串
    st = rows[0]["steps"][0]
    assert st["visible"]["shop"] == [2896]
    assert st["visible"]["shop_cost"] == [3.0]
    # gold_before 来自 pre obs（GLOBAL gold 未设置 -> 0.0）；post 单独字段
    assert st["pre_visible"] == st["visible"]
    assert "post_visible" in st


def test_b5_zero_payoff_not_strict_and_bound_payoff_passes():
    from b15_build_comp_replay import Catalog, evaluate_capture_episode
    from hsbg.az.train.comp_plan_bias import CompPlanSpec
    spec = CompPlanSpec(SPEC)
    catalog = Catalog(spec)
    from test_comp_replay import _pick_comp
    cid, comp, board = _pick_comp(spec)
    if cid is None:
        pytest.skip("无可用 comp")
    base = {
        "episode_id": "e", "group_id": "g", "split": "train",
        "card_encoding": "spec_code", "engine_verified": True,
        "steps": [
            {"turn": 2, "accepted": True, "action": int(A_BUY),
             "mask": _mask(extra=False).tolist(),
             "pre_visible": {"shop": [int(board[0])],
                             "shop_cost": [3.0], "gold": 10.0,
                             "board": [], "hand": []},
             "gold_before": 10.0, "gold_after": 7.0, "cost": 3.0},
            {"turn": 12, "accepted": True, "action": int(A_END),
             "mask": _mask(extra=False).tolist(),
             "pre_visible": {"board": [int(c) for c in board],
                             "shop": [], "hand": []},
             "health": 30.0},
            {"turn": 13, "accepted": True, "action": int(A_END),
             "mask": _mask(extra=False).tolist(),
             "pre_visible": {"board": [int(c) for c in board],
                             "shop": [], "hand": []},
             "health": 30.0},
            {"turn": 15, "accepted": True, "action": int(A_END),
             "mask": _mask(extra=False).tolist(),
             "pre_visible": {"board": [int(c) for c in board],
                             "shop": [], "hand": []},
             "health": 30.0},
        ]}
    # 零 payoff：即使买过目标、盘面达标，也不得 strict_success
    info = evaluate_capture_episode(base, comp, catalog, spec, cid)
    assert info["payoff_events"] == 0 and info["payoff_ok"] is False
    assert info["strict_success"] is False
    # 绑定到目标实体的 payoff 事件才可计入（且必须来自引擎事件流，不能自报）
    base2 = json.loads(json.dumps(base))
    base2["events_source"] = "engine"
    base2["steps"][2]["events_source"] = "engine"
    base2["steps"][2]["events"] = [{"kind": "payoff", "card": int(board[0]),
                                    "source": "engine"}]
    info2 = evaluate_capture_episode(base2, comp, catalog, spec, cid)
    assert info2["payoff_events"] == 1 and info2["payoff_ok"] is True
    # 无 engine 来源的 payoff 事件不得冒充（B5：不许补假事件）
    base3 = json.loads(json.dumps(base))
    base3["steps"][2]["events"] = [{"kind": "payoff", "card": int(board[0])}]
    info3 = evaluate_capture_episode(base3, comp, catalog, spec, cid)
    assert info3["payoff_events"] == 0 and info3["strict_success"] is False


def _bound_probe(comp="00", *, n=4000, sb=2000, sa=1990, seed=730000,
                 ckpt="ck", report="r" * 64):
    p = {
        "comp": comp, "eligible_n": n,
        "successes_before": sb, "successes_after": sa,
        "success_rate_before": sb / n, "success_rate_after": sa / n,
        "probe_seed": seed, "checkpoint_sha256": ckpt,
        "report_sha256": report,
        "ci95_before": wilson_interval(sb, n),
        "ci95_after": wilson_interval(sa, n),
    }
    p["probe_sha256"] = probe_evidence_sha256(p)
    return p


def test_b6_stability_panels_need_counts_and_forgetting_needs_ci():
    from hsbg.az.train.comp_curriculum import stability_gate
    g = stability_gate({
        "mean_rank_diff_ub95": 0.1, "top4_diff_lb95": 0.0,
        "survive_t15_diff_lb95": 0.0, "strength_t15_ratio": 1.0,
        "panels": [{"games": 320, "seed_base": 1,
                    "checkpoint_sha256": "ck", "bot_only": True,
                    "panel_free": True, "continue_until_turn": 15,
                    "max_turns": 15, "clean": True},
                   {"games": 320, "seed_base": 900,
                    "checkpoint_sha256": "ck", "bot_only": True,
                    "panel_free": True, "continue_until_turn": 15,
                    "max_turns": 15, "clean": True}]})
    assert not g["ok"]          # 无 eligible/严格成功计数 -> 不能 pass
    p = {"comp": "00", "success_rate_before": 0.5, "success_rate_after": 0.48,
         "eligible_n": 20, "probe_seed": 730000}
    assert forgetting_gate([p], mastered=["00"])["status"] == "insufficient"
    # 合法 CI 但缺 hash/checkpoint/计数 -> 不得 pass（B6：证据绑定）
    p2 = dict(p, ci95_before=[0.46, 0.50], ci95_after=[0.47, 0.52])
    assert not forgetting_gate([p2], mastered=["00"])["ok"]
    # 伪造 CI（与计数不一致）/缺 probe hash 仍拒绝
    p3 = _bound_probe()
    p3["ci95_after"] = [0.47, 0.52]
    assert not forgetting_gate([p3], mastered=["00"])["ok"]
    # 真实 Wilson + hash/checkpoint/seed 绑定才 pass
    p4 = _bound_probe()
    g2 = forgetting_gate([p4], mastered=["00"])
    assert g2["ok"], g2


def test_b7_free_protocol_is_complete_and_ban_strict(monkeypatch):
    from hsbg.az.train.free_protocol import (BAN_TRINKET_REQUIRED,
                                             apply_free_profile,
                                             free_profile_env,
                                             resolve_required_bans)
    env = {"HSBRSIM_COMP_BUY_BIAS": "1", "HSBRSIM_FORCE_UPGRADE": "1",
           "HSBRSIM_COMP_BUY_PARTNER": "1", "HSBRSIM_COMP_BUY_PARTNER_MODE": "must",
           "HSBRSIM_COMP_PLAN_ONLY": "01", "HSBRSIM_COMP_RERANK_K": "3",
           "HSBRSIM_COMP_STEP_REWARD": "1"}
    apply_free_profile(env)
    for k in ("HSBRSIM_COMP_BUY_BIAS", "HSBRSIM_FORCE_UPGRADE",
              "HSBRSIM_COMP_PLAN_W", "HSBRSIM_UPGRADE_BIAS_W",
              "HSBRSIM_COMP_RERANK_K", "HSBRSIM_COMP_BUY_PARTNER"):
        assert env[k] == "0"
    assert "HSBRSIM_COMP_PLAN_ONLY" not in env
    monkeypatch.setenv("HSBRSIM_BAN_TRINKETS", "OTHER")
    with pytest.raises(ValueError):
        free_profile_env()
    with pytest.raises(ValueError):
        resolve_required_bans("")
    assert resolve_required_bans(BAN_TRINKET_REQUIRED) == [BAN_TRINKET_REQUIRED]


def test_b8_bc_revert_restores_optimizer_and_anchor_kl_nonzero():
    try:
        import torch
    except BaseException as exc:  # noqa: BLE001
        pytest.skip(f"torch 不可用: {exc}")
    from hsbg.az.train.comp_replay import _anchor_kl
    torch.manual_seed(0)
    model = torch.nn.Linear(OBS_FLOATS, N_ACTIONS)
    opt = torch.optim.Adam(model.parameters(), lr=1e-2)
    x = torch.ones(2, OBS_FLOATS)
    model(x).sum().backward()
    opt.step()
    import copy as _copy
    before = _copy.deepcopy(opt.state_dict())
    n = 4
    m = np.zeros(N_ACTIONS, bool)
    m[:8] = True          # 多个合法动作，anchor KL 才能反映权重差异
    ds = ReplayDataset(
        features=np.random.RandomState(0).randn(n, OBS_FLOATS).astype(np.float32),
        cards=np.zeros((n, 124), np.int16),
        masks=np.tile(m, (n, 1)), actions=np.zeros(n, np.int64),
        episode_ids=np.arange(n, dtype=np.int32),
        groups=np.array(["a"] * n, object), split=np.array(["train"] * n, object),
        quality=np.array(["trajectory_replayable"] * n, object),
        origin=np.array(["historical"] * n, object),
        comp_ids=np.array(["01"] * n, object),
        episodes=[{} for _ in range(n)])
    out = replay_bc_step(model, ds, opt, np.random.default_rng(0),
                         config=ReplayBCConfig(coef=0.004, batch_size=n),
                         ppo_grad_norm=1.0, ppo_update_norm=1e-12,
                         progress=0.5,
                         forward=lambda mm, xx, cc, mk: mm(xx))
    assert out["step_taken"] is False      # 超预算被拒
    after = opt.state_dict()

    def _eq(a, b):
        if isinstance(a, dict):
            return set(a) == set(b) and all(_eq(a[k], b[k]) for k in a)
        if isinstance(a, torch.Tensor):
            return b is not None and torch.equal(a, b)
        return a == b

    assert _eq(before["state"], after["state"])
    # 不同权重 -> anchor KL 必非零（callback 不能忽略传入 model）
    anchor = torch.nn.Linear(OBS_FLOATS, N_ACTIONS)
    ak = _anchor_kl(model, anchor, {"features": ds.features[:2],
                                    "cards": ds.cards[:2],
                                    "masks": ds.masks[:2],
                                    "actions": ds.actions[:2]},
                    lambda mm, xx, cc, mk: mm(xx))
    assert ak is not None and abs(ak) > 1e-6


def test_b9_manifest_rejects_unknown_runtime_and_missing_layout():
    from hsbg.az.train.version_lock import manifest_version_errors
    good = _version_block()
    bad = dict(good, runtime_baseline="9.9.9", actual_game_version="9.9.9")
    m = {"build_number": "9.9.9", "version": bad}
    errs = manifest_version_errors(m, require=False)
    assert any("授权基线" in e for e in errs)
    v = dict(good)
    v.pop("layout_hash")
    assert any("layout_hash" in e for e in manifest_version_errors(
        {"build_number": RUNTIME_BASELINE, "version": v}))
