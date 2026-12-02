#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把人类库 / comp 规格里的 37.0.2 卡下标迁移到 37.2（幂等）。

背景
----
37.2 换表后卡牌下标全变（old 3983 → new 4293）。本机 `data/real_library/*.jsonl`
的 `card`/`hero` 数值字段和 `data/comp_*.json` 的整数卡编码仍是旧 37.0.2 下标。
本工具按 `data/p2_372/index_map.json` 做 old→new 映射：

- 人类库：`board`（`[card,atk,hp]` 三元组或 dict）、`board_detail[].card`、
  `hand[].card`、`known_hand[].card`、`hero`；`*_card_id` 字符串保持不变。
- comp_bias*.json：`cards` 的 key（卡编码 = old_index+1）、`comps.*.{keep,econ,amplifiers}`、
  `loops[].{buy,keep}`（同为 old_index+1）。
- comp_cards.json：`comps[].core_ids`、`bias`/`bias_available`、`bias_ids`、
  `mult_ids`/`grow_ids`/`engine_ids`/`econ_ids`、`partners.*.*`（0-based old index）。

幂等：每个迁移过的库行写 `card_table_version`；comp 文件写顶层的
`card_table_version` + `card_index_map_sha256`。重复运行会跳过。备份只写一次
（`.bak`，若已存在不覆盖）。所有 unmapped/mismatch 显式计数，不静默丢弃。

用法
----
    python tools/migrate_human_library_372.py            # 默认 dry-run
    python tools/migrate_human_library_372.py --apply    # 写库（会先备份）
    python tools/migrate_human_library_372.py --check    # 校验已迁移且可解析
    python tools/migrate_human_library_372.py --only libs --apply
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INDEX_MAP = ROOT / "data" / "p2_372" / "index_map.json"
CARDS_372 = ROOT / "data" / "p2_372" / "cards_372.json"
LIB_DIR = ROOT / "data" / "real_library"
LIB_FILES = [
    "library_real_quasi_full.jsonl",
    "library_real_degraded.jsonl",
    "library_firestone_recent.jsonl",
]
COMP_BIAS = [
    "comp_bias.json",
    "comp_bias_current.json",
    "comp_bias_current_25.json",
]
COMP_CARDS = "comp_cards.json"
VERSION = "37.2.0.258741"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_cards_jsonl(path: Path) -> list[dict]:
    lines = path.read_text(encoding="utf-8").splitlines()
    cards = []
    for line in lines[1:]:
        if line.strip() in ("}", "]}", ""):
            continue
        cards.append(json.loads(line.rstrip(",")))
    return cards


def load_mapping() -> tuple[dict[int, dict], dict[int, str], str]:
    im = json.loads(INDEX_MAP.read_text(encoding="utf-8"))
    rows = im["rows"]
    by_old = {r["old_index"]: r for r in rows if r["status"] == "kept"}
    new_cards = load_cards_jsonl(CARDS_372)
    new_ids = {i: c["id"] for i, c in enumerate(new_cards)}
    return by_old, new_ids, im["new"]["sha256"]


def map_index(old: int | None, by_old: dict[int, dict], new_ids: dict[int, str],
              expected_id: str | None = None) -> tuple[int | None, str]:
    """返回 (new_index, status)；status: mapped / unmapped / mismatch。"""
    if old is None:
        return None, "unmapped"
    row = by_old.get(int(old))
    if row is None:
        return None, "unmapped"
    new = row["new_index"]
    if not isinstance(new, int) or new not in new_ids:
        return None, "unmapped"
    if expected_id and row["card_id"] != expected_id:
        return None, "mismatch"
    return new, "mapped"


def _map_row(row: dict, by_old: dict[int, dict], new_ids: dict[int, str],
             stats: dict) -> bool:
    """就地迁移一行；返回是否发生了改动。所有引用都必须映射成功才写版本标记。"""
    changed = False
    ok = True
    refs = stats["refs"]

    def bump(field: str, status: str) -> None:
        refs.setdefault(field, {"mapped": 0, "unmapped": 0, "mismatch": 0})
        refs[field][status] += 1
        if status != "mapped":
            nonlocal ok
            ok = False

    # board: [card, atk, hp] or {card: ...}
    for el in row.get("board") or []:
        if isinstance(el, list) and el:
            new, status = map_index(el[0], by_old, new_ids)
            bump("board", status)
            if new is not None and new != el[0]:
                el[0] = new
                changed = True
        elif isinstance(el, dict) and "card" in el:
            expected = el.get("card_id")
            new, status = map_index(el["card"], by_old, new_ids, expected)
            bump("board[].card", status)
            if new is not None and new != el["card"]:
                el["card"] = new
                changed = True

    # board_detail / hand / known_hand: dicts with card/card_id
    for key, field in (
        ("board_detail", "board_detail[].card"),
        ("hand", "hand[].card"),
        ("known_hand", "known_hand[].card"),
    ):
        for el in row.get(key) or []:
            if not isinstance(el, dict) or "card" not in el:
                continue
            expected = el.get("card_id")
            new, status = map_index(el["card"], by_old, new_ids, expected)
            bump(field, status)
            if new is not None and new != el["card"]:
                el["card"] = new
                changed = True

    # hero: numeric old base-hero index; hero_card_id is the (skin) string and stays.
    if row.get("hero") is not None:
        cid = row.get("hero_card_id")
        new, status = map_index(row["hero"], by_old, new_ids)
        if status == "mapped" and cid:
            new_id = new_ids[new]
            # The stored base hero must be the skin's base (e.g. TB_..._HERO_68 vs _SKIN_D).
            if not (cid == new_id or cid.startswith(new_id + "_")):
                status = "mismatch"
        bump("hero", status)
        if new is not None and new != row["hero"]:
            row["hero"] = new
            changed = True

    if ok and row.get("card_table_version") != VERSION:
        row["card_table_version"] = VERSION
        changed = True
    return changed


def migrate_library(path: Path, by_old: dict[int, dict], new_ids: dict[int, str],
                    apply: bool) -> dict:
    rows: list[dict] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                rows.append(json.loads(line))
    st = {
        "file": str(path),
        "rows": len(rows),
        "already_migrated_rows": 0,
        "migrated_rows": 0,
        "refs": {},
        "sha256_before": sha256_file(path),
        "sha256_after": None,
        "backup": None,
    }
    out = []
    changed_any = False
    for row in rows:
        if row.get("card_table_version") == VERSION:
            st["already_migrated_rows"] += 1
            out.append(row)
            continue
        before = len(json.dumps(row, sort_keys=True))
        changed = _map_row(row, by_old, new_ids, st)
        after = len(json.dumps(row, sort_keys=True))
        if changed or before != after:
            st["migrated_rows"] += 1
            changed_any = True
        out.append(row)
    if apply and changed_any:
        bak = path.with_suffix(path.suffix + ".bak")
        if not bak.exists():
            bak.write_bytes(path.read_bytes())
        st["backup"] = str(bak)
        tmp = path.with_suffix(path.suffix + ".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            for row in out:
                fh.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
        tmp.replace(path)
        st["sha256_after"] = sha256_file(path)
    elif apply:
        st["sha256_after"] = st["sha256_before"]
    return st


def _check_library(path: Path, by_old: dict[int, dict], new_ids: dict[int, str]) -> list[str]:
    problems: list[str] = []
    with path.open(encoding="utf-8") as fh:
        for i, line in enumerate(fh):
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("card_table_version") != VERSION:
                problems.append(f"{path.name}:{i+1}: 缺少 card_table_version")
                continue
            # Validate all numeric refs against cards_372.
            for el in row.get("board") or []:
                if isinstance(el, list) and el:
                    old = el[0]
                    if old not in new_ids:
                        problems.append(f"{path.name}:{i+1}: board 下标 {old} 不在新表")
                elif isinstance(el, dict) and "card" in el:
                    if el["card"] not in new_ids:
                        problems.append(f"{path.name}:{i+1}: board card 不在新表")
                    elif el.get("card_id") and new_ids[el["card"]] != el["card_id"]:
                        problems.append(f"{path.name}:{i+1}: board card_id 不符")
            for key in ("board_detail", "hand", "known_hand"):
                for el in row.get(key) or []:
                    if isinstance(el, dict) and el.get("card") is not None:
                        if el["card"] not in new_ids:
                            problems.append(f"{path.name}:{i+1}: {key} 下标不在新表")
                        elif el.get("card_id") and new_ids[el["card"]] != el["card_id"]:
                            problems.append(f"{path.name}:{i+1}: {key} card_id 不符")
            if row.get("hero") is not None:
                if row["hero"] not in new_ids:
                    problems.append(f"{path.name}:{i+1}: hero 下标不在新表")
                elif row.get("hero_card_id"):
                    hid = new_ids[row["hero"]]
                    cid = row["hero_card_id"]
                    if cid != hid and not cid.startswith(hid + "_"):
                        problems.append(f"{path.name}:{i+1}: hero_card_id 不符")
    return problems


# ---------------------------------------------------------------------------
# comp specs（整数卡编码）
# ---------------------------------------------------------------------------

def _map_code(code: int, by_old: dict[int, dict]) -> int | None:
    row = by_old.get(int(code) - 1)
    return (row["new_index"] + 1) if row else None


def _map_code_list(values, by_old: dict[int, dict], stats: dict, field: str) -> list:
    out = []
    for v in values or []:
        if not isinstance(v, int) or isinstance(v, bool):
            out.append(v)
            continue
        new = _map_code(v, by_old)
        stats.setdefault("refs", {}).setdefault(field, {"mapped": 0, "unmapped": 0})
        if new is None:
            stats["refs"][field]["unmapped"] += 1
            out.append(v)
        else:
            stats["refs"][field]["mapped"] += 1
            out.append(new)
    return out


def _map_index_list(values, by_old: dict[int, dict], stats: dict, field: str) -> list:
    out = []
    for v in values or []:
        if not isinstance(v, int) or isinstance(v, bool):
            out.append(v)
            continue
        row = by_old.get(v)
        stats.setdefault("refs", {}).setdefault(field, {"mapped": 0, "unmapped": 0})
        if row is None:
            stats["refs"][field]["unmapped"] += 1
            out.append(v)
        else:
            stats["refs"][field]["mapped"] += 1
            out.append(row["new_index"])
    return out


def migrate_comp_bias(path: Path, by_old: dict[int, dict], apply: bool,
                      map_sha: str) -> dict:
    raw = json.loads(path.read_text(encoding="utf-8"))
    st = {
        "file": str(path),
        "already_migrated": raw.get("card_table_version") == VERSION,
        "refs": {},
        "sha256_before": sha256_file(path),
        "sha256_after": None,
        "backup": None,
    }
    if st["already_migrated"]:
        st["sha256_after"] = st["sha256_before"]
        return st

    cards = {}
    for key, meta in (raw.get("cards") or {}).items():
        new = _map_code(int(key), by_old)
        if new is None:
            st["refs"].setdefault("cards.key", {"mapped": 0, "unmapped": 0})
            st["refs"]["cards.key"]["unmapped"] += 1
            continue
        st["refs"].setdefault("cards.key", {"mapped": 0, "unmapped": 0})
        st["refs"]["cards.key"]["mapped"] += 1
        cards[str(new)] = meta
    raw["cards"] = cards
    for comp in (raw.get("comps") or {}).values():
        for field in ("keep", "econ", "amplifiers"):
            if field in comp:
                comp[field] = _map_code_list(comp[field], by_old, st, f"comps.{field}")
        for loop in comp.get("loops") or []:
            for field in ("buy", "keep"):
                if field in loop:
                    loop[field] = _map_code_list(loop[field], by_old, st, f"loops.{field}")
    raw["card_table_version"] = VERSION
    raw["card_index_map_sha256"] = map_sha
    if apply:
        bak = path.with_suffix(".bak")
        if not bak.exists():
            bak.write_bytes(path.read_bytes())
        st["backup"] = str(bak)
        path.write_text(json.dumps(raw, ensure_ascii=False, indent=1) + "\n",
                        encoding="utf-8")
        st["sha256_after"] = sha256_file(path)
    return st


def migrate_comp_cards(path: Path, by_old: dict[int, dict], apply: bool,
                       map_sha: str) -> dict:
    raw = json.loads(path.read_text(encoding="utf-8"))
    st = {
        "file": str(path),
        "already_migrated": raw.get("card_table_version") == VERSION,
        "refs": {},
        "sha256_before": sha256_file(path),
        "sha256_after": None,
        "backup": None,
    }
    if st["already_migrated"]:
        st["sha256_after"] = st["sha256_before"]
        return st

    for comp in raw.get("comps") or []:
        if "core_ids" in comp:
            comp["core_ids"] = _map_index_list(
                comp["core_ids"], by_old, st, "comps.core_ids")
    for field in ("bias", "bias_available"):
        for cat, table in (raw.get(field) or {}).items():
            for name, vals in table.items():
                table[name] = _map_index_list(
                    vals, by_old, st, f"{field}.{cat}")
    for field in ("bias_ids", "mult_ids", "grow_ids", "engine_ids", "econ_ids"):
        if field in raw:
            raw[field] = _map_index_list(raw[field], by_old, st, field)
    for src, table in (raw.get("partners") or {}).items():
        for name, vals in table.items():
            table[name] = _map_index_list(vals, by_old, st, f"partners.{src}")
    raw["card_table_version"] = VERSION
    raw["card_index_map_sha256"] = map_sha
    if apply:
        bak = path.with_suffix(".bak")
        if not bak.exists():
            bak.write_bytes(path.read_bytes())
        st["backup"] = str(bak)
        path.write_text(json.dumps(raw, ensure_ascii=False, indent=1) + "\n",
                        encoding="utf-8")
        st["sha256_after"] = sha256_file(path)
    return st


def check_comp_bias(path: Path, by_old: dict[int, dict]) -> list[str]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    problems = []
    if raw.get("card_table_version") != VERSION:
        return [f"{path.name}: 缺少 card_table_version"]
    for key in (raw.get("cards") or {}):
        old_idx = int(key) - 1
        if old_idx not in by_old:
            problems.append(f"{path.name}: cards key {key} 不在 old map")
    for cid, comp in (raw.get("comps") or {}).items():
        for field in ("keep", "econ", "amplifiers"):
            for code in comp.get(field) or []:
                if not isinstance(code, int) or (code - 1) not in {
                    r["new_index"] for r in by_old.values()
                }:
                    problems.append(f"{path.name}: comp {cid} {field} {code} 不在新表")
                    break
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true", help="写回文件（先备份 .bak）")
    ap.add_argument("--check", action="store_true", help="只校验已迁移结果")
    ap.add_argument("--only", choices=["libs", "comps", "all"], default="all")
    ap.add_argument("--report", type=Path, default=None, help="把统计写成 JSON")
    args = ap.parse_args(argv)

    by_old, new_ids, map_sha = load_mapping()
    reports = {"version": VERSION, "index_map": str(INDEX_MAP),
               "index_map_sha256": map_sha, "libraries": [], "comp": []}

    if args.check:
        problems: list[str] = []
        if args.only in ("all", "libs"):
            for name in LIB_FILES:
                path = LIB_DIR / name
                if path.is_file():
                    problems.extend(_check_library(path, by_old, new_ids))
        if args.only in ("all", "comps"):
            for name in COMP_BIAS:
                path = ROOT / "data" / name
                if path.is_file():
                    problems.extend(check_comp_bias(path, by_old))
            path = ROOT / "data" / COMP_CARDS
            if path.is_file():
                raw = json.loads(path.read_text(encoding="utf-8"))
                if raw.get("card_table_version") != VERSION:
                    problems.append(f"{path.name}: 缺少 card_table_version")
        if problems:
            print("CHECK FAILED:")
            for p in problems[:30]:
                print(" -", p)
            return 1
        print(f"CHECK OK: {VERSION}，index_map({map_sha[:12]}…)，全部卡下标可解析")
        return 0

    if args.only in ("all", "libs"):
        for name in LIB_FILES:
            path = LIB_DIR / name
            if path.is_file():
                reports["libraries"].append(
                    migrate_library(path, by_old, new_ids, args.apply))
            else:
                reports["libraries"].append({"file": str(path), "missing": True})
    if args.only in ("all", "comps"):
        for name in COMP_BIAS:
            path = ROOT / "data" / name
            if path.is_file():
                reports["comp"].append(
                    migrate_comp_bias(path, by_old, args.apply, map_sha))
        path = ROOT / "data" / COMP_CARDS
        if path.is_file():
            reports["comp"].append(
                migrate_comp_cards(path, by_old, args.apply, map_sha))
    print(json.dumps(reports, ensure_ascii=False, indent=1))
    if args.report:
        args.report.write_text(json.dumps(reports, ensure_ascii=False, indent=1) + "\n",
                               encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
