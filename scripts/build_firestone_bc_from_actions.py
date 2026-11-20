#!/usr/bin/env python3
"""Build BC JSONL from Firestone parsed actions + replay index metadata.

Input : data/firestone_replays/firestone_1000_actions.jsonl.gz
        data/firestone_replays/index.json
Output: data/firestone_bc/bc_samples_firestone1000.jsonl.gz
"""
from __future__ import annotations

import argparse
import gzip
import json
import os


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--actions", default="data/firestone_replays/firestone_1000_actions.jsonl.gz")
    ap.add_argument("--index", default="data/firestone_replays/index.json")
    ap.add_argument("--out", default="data/firestone_bc/bc_samples_firestone1000.jsonl.gz")
    args = ap.parse_args()

    idx = json.load(open(args.index, "r", encoding="utf-8"))
    meta = {}
    for row in idx:
        rid = str(row.get("reviewId") or "")
        if not rid:
            continue
        meta[rid] = {
            "mmr": row.get("playerRank"),
            "hero": row.get("playerCardId"),
            "placement": row.get("mainPlacement") if row.get("mainPlacement") is not None else 1,
            "build": row.get("buildNumber"),
            "archetype": row.get("bgsCompArchetype"),
        }
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    n = kept = 0
    missing = 0
    with gzip.open(args.actions, "rt", encoding="utf-8") as fi, \
            gzip.open(args.out, "wt", encoding="utf-8") as fo:
        for line in fi:
            n += 1
            try:
                r = json.loads(line)
            except Exception:
                continue
            gid = str(r.get("game_id") or "")
            m = meta.get(gid)
            if m is None:
                missing += 1
                continue
            if r.get("action_index") is None:
                continue
            r["mmr"] = m["mmr"]
            r["hero"] = m["hero"]
            r["placement"] = m["placement"]
            r["build_number"] = r.get("build_number") or m["build"]
            r["archetype"] = m["archetype"]
            for src, dst in (("shop_cards", "shop_pos"),
                             ("hand_cards", "hand_pos"),
                             ("board_cards", "board_pos")):
                cards = r.get(src) or []
                r[dst] = list(range(len(cards)))
            fo.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")
            kept += 1
    print(f"[bc-build] actions={n} kept={kept} missing_meta={missing} out={args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
