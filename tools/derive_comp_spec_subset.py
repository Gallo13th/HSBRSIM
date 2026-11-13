#!/usr/bin/env python3
"""从 comp_bias spec 中裁剪子集（B2：排除 tier5 不可达套）。"""
from __future__ import annotations

import argparse
import json
import os
import sys


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", default="data/comp_bias_current.json")
    ap.add_argument("--out", required=True)
    ap.add_argument("--drop", default="", help="逗号分隔 comp id")
    args = ap.parse_args()
    raw = json.load(open(args.spec, encoding="utf-8"))
    comps = raw.get("comps") or {}
    drop = {x.strip() for x in str(args.drop).split(",") if x.strip()}
    missing = drop - set(comps)
    if missing:
        print(f"[subset] drop 不存在: {sorted(missing)}", file=sys.stderr)
    raw["comps"] = {k: v for k, v in comps.items() if k not in drop}
    os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
    json.dump(raw, open(args.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"[subset] {len(comps)} -> {len(raw['comps'])} comps -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
