#!/usr/bin/env python3
"""Parse the 52-game 12000 human replay archive into a compact event dataset.

Input: _incoming/12000/ (outer archive already extracted, nested AI复盘包.zip files)
Output: data/external/human_12000/{games,operations,choices,moves}.jsonl.gz + summary.json

The full timeline/Power state remains in the source package; this parser keeps the
decision-level records needed for behaviour analysis / BC joins.
"""
from __future__ import annotations

import argparse
import glob
import gzip
import json
import os
import re
import zipfile
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _rank(outcome: str) -> int | None:
    nums = [int(x) for x in re.findall(r"\d+", outcome or "")]
    return nums[0] if nums and 1 <= nums[0] <= 8 else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.path.join(ROOT, "_incoming", "12000"))
    ap.add_argument("--out", default=os.path.join(ROOT, "data", "external", "human_12000"))
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    paths = sorted(glob.glob(os.path.join(args.root, "*AI复盘包.zip")))
    games, ops, choices, moves = [], [], [], []
    action_counts = Counter()
    ranks = Counter()
    for p in paths:
        with zipfile.ZipFile(p) as z:
            names = set(z.namelist())
            m = json.loads(z.read("manifest.json").decode("utf-8")) if "manifest.json" in names else {}
            match = m.get("match") or {}
            gid = str(match.get("game_id") or os.path.basename(p).replace(".zip", ""))
            rank = _rank(m.get("outcome", ""))
            ranks[rank] += 1
            games.append({
                "game_id": gid,
                "package": os.path.basename(p),
                "hero": match.get("hero"),
                "date": match.get("date"),
                "rounds": match.get("rounds"),
                "rank": rank,
                "outcome": m.get("outcome"),
            })
            for fname, dst in (("data/operations.json", ops),
                               ("data/choices.json", choices),
                               ("data/moves.json", moves)):
                if fname not in names:
                    continue
                for ev in json.loads(z.read(fname)):
                    ev = dict(ev)
                    ev["game_id"] = gid
                    ev["source_package"] = os.path.basename(p)
                    dst.append(ev)
                    if fname.endswith("operations.json"):
                        action_counts[str(ev.get("action"))] += 1
    def write(name: str, rows: list) -> None:
        p = os.path.join(args.out, name)
        with gzip.open(p, "wt", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
        print(f"[12000] {name}: {len(rows)} -> {p}")
    write("games.jsonl.gz", games)
    write("operations.jsonl.gz", ops)
    write("choices.jsonl.gz", choices)
    write("moves.jsonl.gz", moves)
    summary = {
        "schema": "hsbg.human_12000.v1",
        "games": len(games),
        "operations": len(ops),
        "choices": len(choices),
        "moves": len(moves),
        "rank_counts": {str(k): int(v) for k, v in sorted(ranks.items(), key=lambda x: (x[0] is None, x[0]))},
        "action_counts": dict(action_counts.most_common()),
        "output_dir": os.path.abspath(args.out),
    }
    json.dump(summary, open(os.path.join(args.out, "summary.json"), "w"), ensure_ascii=False, indent=2)
    print(json.dumps(summary, ensure_ascii=False)[:1000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
