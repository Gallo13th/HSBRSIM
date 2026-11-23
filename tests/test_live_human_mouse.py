"""Human-like pointer trajectory tests for the live UI driver."""
from __future__ import annotations

import random

from hsbg.live.config import load_config
from hsbg.live.human_mouse import human_drag_path, minimum_jerk, trajectory_stats
from hsbg.live.wininput import InputController


def test_minimum_jerk_endpoints_and_midpoint():
    assert minimum_jerk(0.0) == 0.0
    assert minimum_jerk(1.0) == 1.0
    assert abs(minimum_jerk(0.5) - 0.5) < 1e-12
    # velocity is zero at both ends
    assert minimum_jerk(1e-4) < 1e-8
    assert 1.0 - minimum_jerk(1 - 1e-4) < 1e-8


def test_human_drag_is_timed_exact_endpoints_and_curved():
    rng = random.Random(7)
    pts = human_drag_path((100, 200), (500, 260), rng=rng, duration=0.42, steps=28)
    assert pts[0][:2] == (100, 200)
    assert pts[-1][:2] == (500, 260)
    assert len(pts) == 29
    assert abs(sum(p[2] for p in pts) - 0.42) < 1e-6
    assert all(p[2] >= 0.0 for p in pts)
    stats = trajectory_stats(pts)
    assert stats["path_px"] > 400.0  # includes a small bow, not a straight 400px
    # Delay profile is not constant: the middle moves faster than the ends.
    delays = [p[2] for p in pts[1:]]
    assert max(delays) > 2.0 * min(delays)


def test_controller_drag_records_humanized_dry_run():
    cfg = load_config("hsbg/live/config.json")
    ctl = InputController(cfg, dry_run=True, logger=lambda _m: None)
    op = ctl.drag((0.30, 0.20), (0.30, 0.90), duration=0.35, note="test")
    assert op["humanized"] is True
    assert op["trajectory"]["n"] >= 20
    assert op["trajectory"]["duration"] == 0.35
    assert op["trajectory"]["path_px"] > 0
