"""B15 第三轮终审剩余 blocking 的定向回归（v3 → 修复后）。

覆盖：
- B4：mask 字符串 ``"0"`` 不得被 bool 当真；``game.view()`` 异常不得吞掉；
  缺 accepted/state/cards/资源/ban 必须拒绝；
- B8：NaN 参数差值不能被 ``_param_update_norm`` 归零；
- B6：forgetting CI 必须绑定真实 probe/report（hash/checkpoint/seed/count）。
"""

from __future__ import annotations

import hashlib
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
    forgetting_gate,
    probe_evidence_sha256,
    wilson_interval,
)
from hsbg.az.train.comp_replay import (  # noqa: E402
    BAN_TRINKET_DEFAULT,
    validate_episode,
)
from hsbg.env.action_space_std import A_BUY, A_END, N_ACTIONS  # noqa: E402
from tests.test_b15_blocking_fixes import _episode  # noqa: E402


def test_mask_string_zero_not_truthy_fail_closed():
    mask = np.zeros(N_ACTIONS, dtype=bool)
    mask[int(A_END)] = True
    as_str = np.where(mask, "1", "0").tolist()   # "0" 在 bool() 下是 True
    ep = _episode("m", "g", mask=as_str, action=int(A_END))
    rep = validate_episode(ep, require_ban_meta=False)
    assert not rep["ok"]
    assert any("mask" in e and "dtype" in e for e in rep["errors"]), rep["errors"]
    # 同一动作用真实 bool mask -> 通过（对照）
    ep2 = _episode("m2", "g2", mask=mask.tolist(), action=int(A_END))
    rep2 = validate_episode(ep2, require_ban_meta=False)
    assert rep2["ok"], rep2["errors"]
    # 数值 0/1 允许，其它数值拒绝
    ep3 = _episode("m3", "g3", mask=[2] + [0] * (N_ACTIONS - 1), action=0)
    assert not validate_episode(ep3, require_ban_meta=False)["ok"]


def test_validate_rejects_missing_ban_and_resources():
    ep = _episode("b", "g")
    rep = validate_episode(ep, ban_ids=[])
    assert not rep["ok"] and any("ban" in e for e in rep["errors"])
    buy = _episode("r", "g2", action=int(A_BUY))
    buy["steps"][0].pop("gold_before", None)
    rep2 = validate_episode(buy, require_ban_meta=False)
    assert not rep2["ok"] and any("gold" in e for e in rep2["errors"])


class _ViewBoomEngine:
    """最小 fake Engine：仅用于证明 view 异常必须 fail-closed。"""

    @staticmethod
    def data_info():
        return {"game_version": "37.0.2.256589",
                "server_rules_version": "37.0.2", "cards": 3983,
                "n_actions": N_ACTIONS, "obs_floats": OBS_FLOATS, "obs_cards": OBS_CARDS}

    @staticmethod
    def card_static():
        return 0, b"\x00"

    class Game:
        _ep = None

        @classmethod
        def from_json(cls, _s):
            return cls()

        def state_json(self):
            return self._ep["steps"][0]["state_json"]

        def observe(self, _seat):
            st = self._ep["steps"][0]
            return (np.asarray(st["features"], np.float32).tobytes(),
                    np.asarray(st["cards"], np.int32).tobytes())

        def legal_mask(self, _seat):
            st = self._ep["steps"][0]
            return np.asarray(st["mask"], np.uint8).tobytes()

        def view(self, _seat):
            raise RuntimeError("view boom")

        def step(self, _seat, _a):  # pragma: no cover - view 已先失败
            pass


def test_engine_validator_view_exception_is_not_swallowed(monkeypatch):
    import b15_replay_validate as V

    mask = np.zeros(N_ACTIONS, dtype=np.uint8)
    mask[int(A_END)] = 1
    state = json.dumps({"turn": 5, "cfg": {}}, sort_keys=True)
    st = {
        "turn": 5, "action": int(A_END), "mask": mask.tolist(),
        "features": np.zeros(OBS_FLOATS, np.float32).tolist(),
        "cards": np.zeros(124, np.int64).tolist(),
        "accepted": True, "state_json": state,
        "pre_state_hash": hashlib.sha256(state.encode()).hexdigest(),
        "post_state_hash": "x",
    }
    ep = {"episode_id": "e", "seat": 0, "steps": [st],
          "build_number": "37.0.2.256589",
          "source": {"ban_ids": [BAN_TRINKET_DEFAULT]}}
    _ViewBoomEngine.Game._ep = ep

    monkeypatch.setattr("hsbg.az.train.common.load_engine",
                        lambda: _ViewBoomEngine, raising=False)
    r = V.engine_replay_episode(ep, ban_ids=[BAN_TRINKET_DEFAULT],
                                require_complete_state=False)
    assert not r["ok"]
    assert any("game.view()" in e for e in r["errors"]), r["errors"]


def test_param_update_norm_nan_is_nan_not_zero():
    torch = pytest.importorskip("torch")
    from hsbg.az.train.comp_replay import _param_snapshot, _param_update_norm
    model = torch.nn.Linear(4, 3)
    snap = _param_snapshot(model)
    with torch.no_grad():
        model.weight[0, 0] = float("nan")
    v = _param_update_norm(model, snap)
    assert not np.isfinite(v)


def test_replay_bc_step_reverts_on_nonfinite_update(monkeypatch):
    torch = pytest.importorskip("torch")
    import hsbg.az.train.comp_replay as C
    from hsbg.az.train.comp_replay import ReplayBCConfig, ReplayDataset, replay_bc_step
    model = torch.nn.Linear(OBS_FLOATS, N_ACTIONS)
    opt = torch.optim.Adam(model.parameters(), lr=1e-3)
    m = np.zeros(N_ACTIONS, bool)
    m[:8] = True
    n = 4
    ds = ReplayDataset(
        features=np.zeros((n, OBS_FLOATS), np.float32),
        cards=np.zeros((n, 124), np.int16), masks=np.tile(m, (n, 1)),
        actions=np.zeros(n, np.int64), episode_ids=np.arange(n, dtype=np.int32),
        groups=np.array(["a"] * n, object), split=np.array(["train"] * n, object),
        quality=np.array(["trajectory_replayable"] * n, object),
        origin=np.array(["historical"] * n, object),
        comp_ids=np.array(["01"] * n, object), episodes=[{} for _ in range(n)])
    monkeypatch.setattr(C, "_param_update_norm", lambda _m, _s: float("nan"))
    out = replay_bc_step(model, ds, opt, np.random.default_rng(0),
                         config=ReplayBCConfig(coef=0.004, batch_size=n),
                         ppo_grad_norm=1.0, ppo_update_norm=1.0, progress=0.5,
                         forward=lambda mm, xx, cc, mk: mm(xx))
    assert out["step_taken"] is False
    assert out["replay_bc_revert_reason"] == "nonfinite_update"


def _probe(comp="00", *, n=4000, sb=2000, sa=1990, seed=730000,
           ckpt="ck", report="r" * 64):
    p = {"comp": comp, "eligible_n": n,
         "successes_before": sb, "successes_after": sa,
         "success_rate_before": sb / n, "success_rate_after": sa / n,
         "probe_seed": seed, "checkpoint_sha256": ckpt,
         "report_sha256": report,
         "ci95_before": wilson_interval(sb, n),
         "ci95_after": wilson_interval(sa, n)}
    p["probe_sha256"] = probe_evidence_sha256(p)
    return p


def test_forgetting_ci_must_bind_report_probe_content():
    good = _probe()
    g = forgetting_gate([good], mastered=["00"])
    assert g["ok"], g
    # 换 checkpoint 但沿用旧 probe hash -> 失配
    forged = dict(good, checkpoint_sha256="other")
    assert not forgetting_gate([forged], mastered=["00"])["ok"]
    # 换 seed 但沿用旧 hash -> 失配
    forged2 = dict(good, probe_seed=1)
    assert not forgetting_gate([forged2], mastered=["00"])["ok"]
    # 缺 report hash -> 不 pass
    no_report = dict(good)
    no_report.pop("report_sha256")
    assert not forgetting_gate([no_report], mastered=["00"])["ok"]
    # 任意数值 CI（不来自计数）-> 不 pass
    fake_ci = dict(good)
    fake_ci["ci95_after"] = [0.40, 0.45]
    assert not forgetting_gate([fake_ci], mastered=["00"])["ok"]


def test_forgetting_report_file_hash_bound(tmp_path):
    report = tmp_path / "report.json"
    report.write_text('{"ok": true}', encoding="utf-8")
    h = hashlib.sha256(report.read_bytes()).hexdigest()
    p = _probe(report=h)
    p["report_path"] = str(report)
    p["probe_sha256"] = probe_evidence_sha256(p)
    assert forgetting_gate([p], mastered=["00"])["ok"]
    report.write_text('{"ok": false}', encoding="utf-8")
    assert not forgetting_gate([p], mastered=["00"])["ok"]
