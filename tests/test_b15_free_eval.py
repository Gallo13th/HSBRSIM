"""B15 free 协议单测：硬 force / comp_buy / comp_plan 冲突必须 fail-fast。"""

from __future__ import annotations

import os
import sys
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT, os.path.join(ROOT, "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

from hsbg.az.train.upgrade_action_bias import resolve_upgrade_bias_config  # noqa: E402
from run_comp_curriculum import _check_free_protocol  # noqa: E402


def test_free_protocol_rejects_hard_force():
    errs = _check_free_protocol({"HSBRSIM_FORCE_UPGRADE": "1"})
    assert errs and "强制升本" in errs[0]


def test_free_protocol_rejects_comp_conflicts():
    assert _check_free_protocol({"HSBRSIM_COMP_BUY_BIAS": "2"})
    assert _check_free_protocol({"HSBRSIM_COMP_PLAN_MODE": "must"})
    assert _check_free_protocol({"HSBRSIM_COMP_PLAN_W": "0.6"})
    assert _check_free_protocol({"HSBRSIM_COMP_PLAN_W": "not-a-number"})


def test_free_protocol_accepts_clean_config():
    assert _check_free_protocol({
        "HSBRSIM_FORCE_UPGRADE": "0",
        "HSBRSIM_COMP_BUY_BIAS": "0",
        "HSBRSIM_COMP_PLAN_MODE": "soft",
        "HSBRSIM_COMP_PLAN_W": "0.5",
    }) == []


def test_free_upgrade_bias_w0_beats_env():
    env = {"HSBRSIM_UPGRADE_BIAS_W": "0.5"}
    cfg = resolve_upgrade_bias_config(
        SimpleNamespace(upgrade_bias_w=0.0), env=env)
    assert cfg.w == 0.0
