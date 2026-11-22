#!/usr/bin/env python3
"""Sample frozen opponents from the B15 SOTA pool.

Outputs a comma-separated checkpoint list suitable for
FROZEN_OPPONENT when FROZEN_SEATS=N.
"""
from __future__ import annotations

import argparse
import json
import random


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pool", default="data/sota_pool.json")
    ap.add_argument("--n", type=int, default=2)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--exclude", default="", help="comma-separated paths to exclude")
    args = ap.parse_args()
    d = json.load(open(args.pool, encoding="utf-8"))
    members = list(d.get("members") or [])
    ex = {x.strip() for x in args.exclude.split(",") if x.strip()}
    members = [m for m in members if str(m.get("checkpoint") or "") not in ex]
    rng = random.Random(int(args.seed))
    pick = rng.sample(members, min(int(args.n), len(members)))
    print(",".join(str(m["checkpoint"]) for m in pick))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
