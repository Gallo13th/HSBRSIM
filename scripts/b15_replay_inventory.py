#!/usr/bin/env python3
"""B15 历史 replay 只读盘点（design §4/§9）。

流式扫描历史 roots，产出 evidence manifest 级 inventory：

- 每个文件：路径、sha256、bytes、schema/kind、行数、availability 统计、拒绝原因；
- 每个 episode/机会：来源路径+sha+行号、原 game_id、seat、split、build、turn/step 数、
  **五级证据质量**、逐字段 availability、ban/provenance 状态；
- 只读历史 runs/artifacts/data，不覆写、不补造 mask/action/obs。

本脚本不训练、不生成 replay、不判断 comp 可行性（下一步由
``b15_build_comp_replay.py`` 做）。

用法::

    python scripts/b15_replay_inventory.py \
      --roots runs/b15_lowpressure_300m_v2 runs/b15_lowpressure_300m \
              artifacts/b15_curriculum data/real_library \
      --out artifacts/b15_replay_v1/inventory.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from collections import Counter, defaultdict
from typing import Any, Dict, Iterator, List, Optional, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from hsbg.az.train.comp_replay import (  # noqa: E402
    BAN_TRINKET_DEFAULT,
    QUALITY_RANK,
    REPLAY_SCHEMA,
    sha256_file,
    validate_episode,
)

SKIP_DIRS = {".git", "__pycache__", "node_modules", ".mypy_cache", ".pytest_cache"}
TEXT_EXT = {".jsonl", ".ndjson", ".json"}
MAX_FILE_BYTES = 4 << 30  # 4 GiB：更大的文件只做头部 sha，不逐行解析


def _iter_files(root: str) -> Iterator[str]:
    if os.path.isfile(root):
        yield os.path.abspath(root)
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for fn in sorted(filenames):
            if os.path.splitext(fn)[1].lower() in TEXT_EXT:
                yield os.path.join(dirpath, fn)


def _iter_rows(path: str) -> Iterator[Tuple[int, Any]]:
    """逐行 JSON/YAML 式读取；一行一对象（JSONL）；单 JSON 文件按整体读。"""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".json":
        try:
            with open(path, encoding="utf-8") as fh:
                obj = json.load(fh)
        except json.JSONDecodeError:
            # 扩展名是 .json 但实际是 JSONL：退回逐行解析
            with open(path, encoding="utf-8", errors="replace") as fh:
                for ln, line in enumerate(fh, 1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        yield ln, json.loads(line)
                    except json.JSONDecodeError:
                        yield ln, {"__parse_error__": line[:200]}
            return
        if isinstance(obj, list):
            for i, row in enumerate(obj, 1):
                yield i, row
        else:
            yield 1, obj
        return
    with open(path, encoding="utf-8", errors="replace") as fh:
        for ln, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                yield ln, json.loads(line)
            except json.JSONDecodeError:
                yield ln, {"__parse_error__": line[:200]}


def _kind_of(obj: Any) -> str:
    if not isinstance(obj, dict):
        return "non_object"
    if "__parse_error__" in obj:
        return "parse_error"
    sch = str(obj.get("schema", "") or "")
    if sch == REPLAY_SCHEMA or ("steps" in obj and "episode_id" in obj):
        return "replay_episode"
    if "comp_review" in obj:
        return "review_meta"
    if "human_state" in sch or sch == "hsbg.human_state_quasi_full":
        return "human_state"
    if "tags" in obj and "controller" in obj and "board" in obj:
        return "raw_obs"
    if "cards" in obj and "comps" in obj:
        return "comp_spec"
    if "boards" in obj or "games" in obj or "rows" in obj:
        return "eval_report"
    return "other_json"


def _review_episode(obj: Dict[str, Any], path: str, sha: str, row: int) -> Dict[str, Any]:
    cr = obj.get("comp_review") or {}
    snaps = cr.get("snapshots") or {}
    actions = cr.get("actions") or []
    shops = obj.get("shops") or cr.get("shops") or []
    board_seen = False
    offered_seen = False
    turns: List[int] = []
    board_nums: set = set()
    shop_nums: set = set()
    action_indices: List[int] = []
    for k, s in (snaps.items() if isinstance(snaps, dict) else enumerate(snaps)):
        if not isinstance(s, dict):
            continue
        try:
            turns.append(int(s.get("turn", k)))
        except (TypeError, ValueError):
            pass
        for x in (s.get("board") or []):
            try:
                board_nums.add(int(x))
            except (TypeError, ValueError):
                pass
        if s.get("board"):
            board_seen = True
        for x in (s.get("shop") or []):
            try:
                shop_nums.add(int(x))
            except (TypeError, ValueError):
                pass
        if s.get("shop"):
            offered_seen = True
    _final = cr.get("final") or {}
    if isinstance(_final, dict):
        for x in (_final.get("board") or []):
            try:
                board_nums.add(int(x))
            except (TypeError, ValueError):
                pass
        if _final.get("board"):
            board_seen = True
    if isinstance(shops, list):
        for sh in shops:
            if isinstance(sh, dict):
                for x in (sh.get("shop") or []):
                    try:
                        shop_nums.add(int(x))
                    except (TypeError, ValueError):
                        pass
                if sh.get("shop"):
                    offered_seen = True
    n_steps = len(actions) if isinstance(actions, list) else 0
    if isinstance(actions, list):
        for a in actions:
            if not isinstance(a, dict):
                continue
            try:
                action_indices.append(int(a.get("a")))
            except (TypeError, ValueError):
                pass
            for x in (a.get("board") or []):
                try:
                    board_nums.add(int(x))
                except (TypeError, ValueError):
                    pass
    availability = {
        "board": "observed" if board_seen else "unknown",
        "hand": "observed" if any(isinstance(s, dict) and "hand" in s
                                  for s in (snaps.values() if isinstance(snaps, dict)
                                            else snaps)) else "unknown",
        "shop": ("observed" if offered_seen else "unknown"),
        "mask": "unavailable",
        "action_pre_state": "unknown",
        "obs_features": "unavailable",
        "gold": "observed" if any(isinstance(s, dict) and "gold" in s
                                 for s in (snaps.values() if isinstance(snaps, dict)
                                           else snaps)) else "unknown",
    }
    reasons: List[str] = []
    if availability["mask"] == "unavailable":
        reasons.append("missing_engine_mask")
    if availability["obs_features"] == "unavailable":
        reasons.append("missing_step_obs")
    if n_steps <= 0:
        reasons.append("no_action_ledger")
    else:
        reasons.append("action_ledger_timing_unverified")
    if not offered_seen:
        reasons.append("empty_shop_unknown_or_zero_offer")
    quality = "owned_only" if board_seen else "offered_unknown_legal"
    if offered_seen and not board_seen:
        quality = "offered_unknown_legal"
    return {
        "episode_id": f"{os.path.basename(path)}#{row}",
        "source_path": os.path.relpath(path, ROOT),
        "source_sha256": sha,
        "row": int(row),
        "kind": "review_meta",
        "original_game_id": str(obj.get("game_id", "") or ""),
        "seat": obj.get("seat"),
        "split": str(obj.get("split", "") or ""),
        "split_source": "explicit" if obj.get("split") else "unknown",
        "build_number": obj.get("build_number"),
        "turns": int(max(turns) if turns else 0),
        "steps": int(n_steps),
        "quality_level": quality,
        "quality_rank": int(QUALITY_RANK.get(quality, -1)),
        "availability": availability,
        "board_card_nums": sorted(board_nums)[:64],
        "board_card_ids": [],
        "shop_card_nums": sorted(shop_nums)[:64],
        "action_indices": action_indices[:256],
        "clean_verified": False,
        "ban_ids": [],
        "rejection_reason": reasons,
        "rank": obj.get("rank"),
        "illegal_actions": obj.get("illegal_actions"),
    }


def _obs_board_evidence(obj: Dict[str, Any], kind: str) -> Tuple[List[int], List[str]]:
    """从 human/raw obs 抽 board 数字 card id 与字符串 card_id（只做持有证据）。"""
    nums: List[int] = []
    ids: List[str] = []
    if kind == "human_state":
        for x in (obj.get("board_detail") or []):
            if isinstance(x, dict):
                if "card" in x:
                    try:
                        nums.append(int(x["card"]))
                    except (TypeError, ValueError):
                        pass
                if x.get("card_id"):
                    ids.append(str(x["card_id"]))
        for x in (obj.get("hand") or []):
            if isinstance(x, dict):
                if "card" in x:
                    try:
                        nums.append(int(x["card"]))
                    except (TypeError, ValueError):
                        pass
                if x.get("card_id"):
                    ids.append(str(x["card_id"]))
    else:
        for x in (obj.get("board") or []):
            if isinstance(x, dict):
                if x.get("card_id"):
                    ids.append(str(x["card_id"]))
                if x.get("card"):
                    try:
                        nums.append(int(x["card"]))
                    except (TypeError, ValueError):
                        pass
        for x in (obj.get("known_hand") or []):
            if isinstance(x, dict) and x.get("card_id"):
                ids.append(str(x["card_id"]))
    return nums, ids


def _grouped_obs_episode(state: Dict[str, Any], key: str, path: str, sha: str,
                         kind: str) -> Dict[str, Any]:
    st = state[key]
    availability = dict(st.get("availability") or {})
    availability.setdefault("mask", "unavailable")
    availability.setdefault("obs_features", "unavailable")
    return {
        "episode_id": f"{os.path.basename(path)}::{key}",
        "source_path": os.path.relpath(path, ROOT),
        "source_sha256": sha,
        "row": int(st.get("first_row", 0)),
        "kind": kind,
        "original_game_id": str(key),
        "seat": st.get("controller"),
        "split": str(st.get("split", "") or ""),
        "split_source": "explicit" if st.get("split") else "unknown",
        "build_number": st.get("build_number"),
        "turns": int(st.get("max_turn", 0) or 0),
        "steps": int(st.get("states", 0) or 0),
        "quality_level": "owned_only",
        "quality_rank": int(QUALITY_RANK["owned_only"]),
        "availability": availability,
        "board_card_nums": sorted(int(x) for x in st.get("board_card_nums") or [])[:64],
        "board_card_ids": sorted(str(x) for x in st.get("board_card_ids") or [])[:64],
        "shop_card_nums": [],
        "action_indices": [],
        "clean_verified": False,
        "ban_ids": [],
        "rejection_reason": ["observation_only_no_action_mask",
                             "ban_provenance_unknown"],
        "states": int(st.get("states", 0) or 0),
    }


def scan_file(path: str, *, max_rows: int, ban_ids: List[str],
              max_bytes: int = 128 << 20) -> Dict[str, Any]:
    st = time.time()
    size = os.path.getsize(path)
    sha = sha256_file(path) if size <= MAX_FILE_BYTES else ""
    if size > int(max_bytes):
        return {
            "path": os.path.relpath(path, ROOT),
            "sha256": sha, "bytes": int(size),
            "kinds": {"too_large_skipped": 1}, "rows": 0,
            "parsed_rows": 0, "truncated": True, "episodes": [],
            "rejections": {"file_too_large": 1},
            "elapsed_s": round(time.time() - st, 3),
        }
    kind_counts: Counter = Counter()
    rows = 0
    parsed = 0
    episodes: List[Dict[str, Any]] = []
    obs_state: Dict[str, Dict[str, Any]] = {}
    rejection: Counter = Counter()
    truncated = False
    for row, obj in _iter_rows(path):
        rows += 1
        if rows > int(max_rows):
            truncated = True
            break
        kind = _kind_of(obj)
        kind_counts[kind] += 1
        if kind == "parse_error":
            rejection["json_parse_error"] += 1
            continue
        parsed += 1
        if kind == "review_meta":
            ep = _review_episode(obj, path, sha, row)
            for r in ep["rejection_reason"]:
                rejection[r] += 1
            episodes.append(ep)
        elif kind == "replay_episode":
            rep = validate_episode(obj, ban_ids=ban_ids, require_ban_meta=False)
            for e in rep["errors"]:
                rejection[e.split(":")[0]] += 1
            quality = str(obj.get("quality_level", "") or "")
            episodes.append({
                "episode_id": str(obj.get("episode_id", "") or f"{path}#{row}"),
                "source_path": os.path.relpath(path, ROOT),
                "source_sha256": sha,
                "row": int(row),
                "kind": "replay_episode",
                "original_game_id": str(obj.get("original_game_id", "") or ""),
                "seat": obj.get("seat"),
                "split": str(obj.get("split", "") or ""),
                "split_source": "explicit",
                "build_number": obj.get("build_number"),
                "turns": int(obj.get("end_turn", 0) or 0),
                "steps": int(rep["stats"].get("steps", 0)),
                "quality_level": quality,
                "quality_rank": int(QUALITY_RANK.get(quality, -1)),
                "availability": {"mask": "observed", "obs_features": "observed",
                                 "actions": "observed"},
                "clean_verified": bool(obj.get("clean_verified", False)),
                "ban_ids": list((obj.get("source") or {}).get("ban_ids") or []),
                "rejection_reason": list(rep["errors"]),
                "valid": bool(rep["ok"]),
            })
        elif kind in ("human_state", "raw_obs"):
            gid = str(obj.get("game_id", "") or "")
            avail = dict(obj.get("availability") or {})
            if kind == "raw_obs":
                avail = {"board": "observed", "known_hand": "observed",
                         "shop": "unavailable", "gold": "unavailable",
                         "mask": "unavailable", "obs_features": "observed"}
            cur = obs_state.get(gid)
            turn = 0
            for tk in ("turn", "tavern_tier"):
                if tk in obj:
                    try:
                        turn = max(turn, int(obj.get(tk, 0) or 0))
                    except (TypeError, ValueError):
                        pass
            _nums, _ids = _obs_board_evidence(obj, kind)
            if cur is None:
                obs_state[gid] = {
                    "first_row": row, "states": 1, "max_turn": turn,
                    "availability": avail, "split": obj.get("split", ""),
                    "build_number": obj.get("build_number"),
                    "controller": obj.get("controller"), "kind": kind,
                    "board_card_nums": set(_nums), "board_card_ids": set(_ids),
                }
            else:
                cur["states"] += 1
                cur["max_turn"] = max(int(cur.get("max_turn", 0)), turn)
                cur.setdefault("board_card_nums", set()).update(_nums)
                cur.setdefault("board_card_ids", set()).update(_ids)
                for k, v in avail.items():
                    if v in ("observed", "available"):
                        cur.setdefault("availability", {})[k] = v
            rejection["observation_only_no_action_mask"] += 1
        elif kind in ("other_json", "eval_report", "comp_spec", "non_object"):
            rejection[f"not_episode:{kind}"] += 1
    for gid, s in obs_state.items():
        episodes.append(_grouped_obs_episode(
            obs_state, gid, path, sha, str(s.get("kind", "raw_obs"))))
    return {
        "path": os.path.relpath(path, ROOT),
        "sha256": sha,
        "bytes": int(size),
        "kinds": dict(kind_counts),
        "rows": int(rows),
        "parsed_rows": int(parsed),
        "truncated": bool(truncated),
        "episodes": episodes,
        "rejections": dict(rejection),
        "elapsed_s": round(time.time() - st, 3),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="B15 历史 replay 只读盘点")
    ap.add_argument("--roots", nargs="+", default=[
        "runs/b15_lowpressure_300m_v2", "runs/b15_lowpressure_300m",
        "artifacts/b15_curriculum", "data/real_library"])
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-rows-per-file", type=int, default=200_000)
    ap.add_argument("--max-file-bytes", type=int, default=128 << 20,
                    help="超过该大小的文件只记录 sha/大小，不逐行解析（默认 128MiB）")
    ap.add_argument("--max-files", type=int, default=100_000)
    ap.add_argument("--ban-trinkets", default=BAN_TRINKET_DEFAULT)
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()
    ban_ids = [x.strip() for x in str(args.ban_trinkets or "").split(",") if x.strip()]
    if not ban_ids:
        print("[inventory][error] ban 列表不能为空（BG36_MagicItem_414 非可选）",
              file=sys.stderr)
        return 2

    files: List[Dict[str, Any]] = []
    episodes: List[Dict[str, Any]] = []
    missing_roots: List[str] = []
    n = 0
    for r in args.roots:
        if not os.path.exists(r):
            missing_roots.append(r)
            continue
        for path in _iter_files(r):
            n += 1
            if n > int(args.max_files):
                print(f"[inventory][warn] 超过 --max-files={args.max_files}，截断",
                      file=sys.stderr)
                break
            try:
                rec = scan_file(path, max_rows=int(args.max_rows_per_file),
                                ban_ids=ban_ids,
                                max_bytes=int(args.max_file_bytes))
            except OSError as exc:
                rec = {"path": os.path.relpath(path, ROOT), "error": str(exc),
                       "episodes": [], "kinds": {}, "rows": 0,
                       "rejections": {"os_error": 1}}
            files.append(rec)
            episodes.extend(rec.get("episodes") or [])
            if not args.quiet:
                print(f"[inventory] {rec['path']} rows={rec.get('rows', 0)} "
                      f"eps={len(rec.get('episodes') or [])}", flush=True)

    kind_files = Counter()
    for f in files:
        for k, v in (f.get("kinds") or {}).items():
            kind_files[k] += int(v)
    quality: Counter = Counter()
    rejection_all: Counter = Counter()
    covered_roots = []
    for r in args.roots:
        covered_roots.append({
            "root": os.path.abspath(r), "exists": os.path.exists(r),
            "files": sum(1 for f in files
                         if os.path.abspath(f["path"]).startswith(
                             os.path.abspath(r) + os.sep)),
        })
    for ep in episodes:
        quality[str(ep.get("quality_level", ""))] += 1
        for r in ep.get("rejection_reason") or []:
            rejection_all[str(r)] += 1
    inv = {
        "schema": "hsbg.replay_inventory.v1",
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "generator": "scripts/b15_replay_inventory.py",
        "roots": [os.path.abspath(r) for r in args.roots],
        "coverage": covered_roots,
        "missing_roots": missing_roots,
        "ban_ids": ban_ids,
        "files": files,
        "episodes": episodes,
        "stats": {
            "files": len(files),
            "rows": int(sum(f.get("rows", 0) for f in files)),
            "episodes": len(episodes),
            "by_kind": dict(kind_files),
            "quality": dict(quality),
            "rejections": dict(rejection_all),
            "episodes_with_mask": sum(
                1 for e in episodes
                if (e.get("availability") or {}).get("mask") == "observed"),
            "clean_verified": sum(1 for e in episodes
                                  if e.get("clean_verified")),
        },
    }
    out = os.path.abspath(args.out)
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    tmp = out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(inv, fh, ensure_ascii=False, indent=2, sort_keys=True)
    os.replace(tmp, out)
    print(f"[inventory] -> {out} files={inv['stats']['files']} "
          f"episodes={inv['stats']['episodes']} "
          f"with_mask={inv['stats']['episodes_with_mask']} "
          f"clean={inv['stats']['clean_verified']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
