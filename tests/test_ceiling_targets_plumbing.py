"""B14 route2 plumbing 回归：4 维 ceiling 目标必须穿过 worker→父进程的打包/合并。

背景：`pack_records_arrays` 曾只打包 `final_strength`，`final_tier/has_amp/growth`
在 worker 侧被丢掉；trainer 端 `build_batch_from_arrays` 拿不到 target，于是
ceiling 头第 1/2/3 行权重恒 0（B13、B14 control/treatment 都实测为 0）。
"""
from __future__ import annotations

import numpy as np
from hsbg.az.train.common import OBS_CARDS, OBS_FLOATS  # noqa: E402
import pytest

from hsbg.az.train.ppo import build_batch_from_arrays, pack_records_arrays

_TARGETS = ("final_strength", "final_tier", "final_has_amp", "final_growth")


def _rec(**over):
    r = {
        "features": np.zeros(OBS_FLOATS, np.float32),
        "cards": np.zeros(124, np.int16),
        "mask": np.zeros(274, bool),
        "action": 0, "old_logprob": 0.0, "value": 0.0,
        "seat": 0, "game_id": 0, "turn": 1, "rank": 1, "forced": False,
        "final_strength": 1.0, "final_tier": 0.8,
        "final_has_amp": 1.0, "final_growth": 0.5,
    }
    r.update(over)
    return r


def test_pack_keeps_all_ceiling_targets():
    out = pack_records_arrays([_rec(), _rec(action=1, final_has_amp=0.0)])
    for k in _TARGETS:
        assert k in out, f"pack_records_arrays 丢了 {k}"
    assert out["final_tier"].tolist() == pytest.approx([0.8, 0.8])
    assert out["final_has_amp"].tolist() == pytest.approx([1.0, 0.0])
    assert out["final_growth"].tolist() == pytest.approx([0.5, 0.5])


def test_pack_omits_targets_when_records_lack_them():
    """没有目标的旧记录不应凭空多出 target（保持默认字段集合与旧版一致）。"""
    r = _rec()
    for k in _TARGETS:
        r.pop(k)
    out = pack_records_arrays([r])
    # final_strength 是旧字段（一直存在）；新 3 个目标不应凭空出现
    for k in _TARGETS[1:]:
        assert k not in out


def test_build_batch_keeps_all_ceiling_targets():
    out = pack_records_arrays([_rec(), _rec(action=1, final_tier=0.5)])
    batch = build_batch_from_arrays(out, gamma=1.0, lam=0.95)
    assert batch.final_strength is not None
    assert batch.final_tier is not None
    assert np.allclose(batch.final_tier, [0.8, 0.5])
    assert batch.final_has_amp is not None
    assert batch.final_growth is not None


def test_pack_keeps_comp_aux_targets():
    """B15：comp aux 的 keep3/benefit_ok 目标要穿过 worker 打包到 batch。"""
    recs = [_rec(final_keep3=1.0, final_benefit_ok=1.0),
            _rec(action=1, final_keep3=0.0, final_benefit_ok=0.0)]
    out = pack_records_arrays(recs)
    assert "final_keep3" in out and "final_benefit_ok" in out
    batch = build_batch_from_arrays(out, gamma=1.0, lam=0.95)
    assert np.allclose(batch.final_keep3, [1.0, 0.0])
    assert np.allclose(batch.final_benefit_ok, [1.0, 0.0])
