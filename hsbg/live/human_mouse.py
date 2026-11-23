"""Human-like pointer trajectories for the live UI driver.

The old live controller interpolated drags linearly with a constant sleep per
point, which looks robotic and makes game UIs register the drag differently.
This module provides a small, dependency-free generator with:

* minimum-jerk progress (zero velocity at both ends);
* a mild perpendicular bow;
* sub-pixel / 1-2 px jitter;
* randomized duration and point count;
* cumulative timestamps, so the backend can sleep between points instead of
  dividing the duration uniformly.

It is deliberately deterministic when `rng` is seeded, for tests.
"""
from __future__ import annotations

import math
import random
from typing import List, Sequence, Tuple

Point = Tuple[int, int]
TimedPoint = Tuple[int, int, float]


def minimum_jerk(t: float) -> float:
    """Minimum-jerk displacement for normalized time t in [0, 1]."""
    t = min(1.0, max(0.0, float(t)))
    return 10.0 * t**3 - 15.0 * t**4 + 6.0 * t**5


def human_drag_path(
    start: Sequence[float],
    end: Sequence[float],
    *,
    rng: random.Random | None = None,
    duration: float = 0.35,
    steps: int = 28,
    bow_px: float = 1.5,
    jitter_px: float = 0.6,
) -> List[TimedPoint]:
    """Return [(x, y, delay_since_previous_point), ...] for a human-like drag.

    The first point is the press point; the last is the release point.  Delays
    sum to `duration` (excluding the pre-press hover and post-release settle,
    which the controller owns).
    """
    rng = rng or random.Random()
    x0, y0 = float(start[0]), float(start[1])
    x1, y1 = float(end[0]), float(end[1])
    dx, dy = x1 - x0, y1 - y0
    dist = math.hypot(dx, dy)
    steps = max(12, min(48, int(steps)))
    duration = max(0.20, min(0.65, float(duration)))
    # Perpendicular unit vector for a subtle arc.  Keep it small: game drop
    # targets are slot-sized, not free canvas.
    if dist > 1e-6:
        nx, ny = -dy / dist, dx / dist
    else:
        nx, ny = 0.0, 0.0
    # Bow scales with distance but stays in the 0.5-2.5 px range.
    bow = min(2.5, max(0.5, float(bow_px))) * (1.0 if rng.random() < 0.5 else -1.0)
    bow *= min(1.0, dist / 120.0)
    pts: List[TimedPoint] = []
    prev_t = 0.0
    for i in range(steps + 1):
        u = i / steps
        s = minimum_jerk(u)
        # Slight lateral wobble, strongest in the middle of the motion.
        wobble = math.sin(math.pi * u) * bow
        jx = rng.uniform(-jitter_px, jitter_px)
        jy = rng.uniform(-jitter_px, jitter_px)
        x = x0 + dx * s + nx * wobble + jx
        y = y0 + dy * s + ny * wobble + jy
        if i == 0:
            x, y = x0, y0
        elif i == steps:
            x, y = x1, y1
        # Time is distributed by the jerk profile, but add a little timing
        # noise so identical drags never have identical event spacing.
        t = duration * (u + rng.uniform(-0.012, 0.012))
        t = max(prev_t, min(duration, t))
        if i == 0:
            t = 0.0
        if i == steps:
            t = duration
        pts.append((int(round(x)), int(round(y)), max(0.0, t - prev_t)))
        prev_t = t
    return pts


def trajectory_stats(points: Sequence[TimedPoint]) -> dict:
    """Small diagnostic used by tests/logs."""
    if len(points) < 2:
        return {"n": len(points), "duration": 0.0, "path_px": 0.0}
    path = 0.0
    for (x0, y0, _), (x1, y1, _) in zip(points, points[1:]):
        path += math.hypot(x1 - x0, y1 - y0)
    return {
        "n": len(points),
        "duration": round(sum(p[2] for p in points), 6),
        "path_px": round(path, 3),
    }
