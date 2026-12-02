"""卡牌下标映射：旧卡表 index ↔ card id ↔ 新卡表 index。

背景
----
引擎/模型侧的 ``cards[]`` 是稠密数组：``cards[i] = CardId.idx() + 1``，0 = 空槽；
``CardId`` 是卡表**位置**（0 基）。跨数据版本下标不可复用（``docs/DATA.md`` §4），
必须按 ``card_id`` 重新映射。本模块是 37.2 迁移的集中入口：

1. 卡表路径常量 + 解析（``data/p2_372/cards_372.json`` 优先；缺失时显式回退旧表并告警）；
2. 构建/读写/校验 ``index_map.json``（schema ``hsbg.card_index_map.v1``）；
3. 给 checkpoint 重排提供纯 numpy 函数（不依赖 torch）：
   ``remap_embedding_rows`` / ``remap_class_rows`` / ``remap_obs_vector``；
4. ``--self-test``：旧表对旧表必须恒等（验证排序/下标/空槽语义）。

用法::

    python -m hsbg.az.train.card_index_map --self-test
    python -m hsbg.az.train.card_index_map \
        --old rust/crates/hsbg-engine/data/cards.json \
        --new data/p2_372/cards_372.json \
        --out data/p2_372/index_map.json

注意：``data/p2_372/cards_372.json`` 由 data-372 交付；未落地前本模块只做工具与自检，
**不要**提前写 ``data/``。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import warnings
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

__all__ = [
    "SCHEMA",
    "REPO_ROOT",
    "CARD_TABLE_372",
    "CARD_TABLE_LEGACY",
    "OLD_ENGINE_CARD_TABLE",
    "DEFAULT_INDEX_MAP_PATH",
    "resolve_card_table_path",
    "load_cards",
    "build_index_map",
    "save_index_map",
    "load_index_map",
    "validate_index_map",
    "new_row_sources",
    "remap_embedding_rows",
    "remap_class_rows",
    "remap_obs_vector",
    "checkpoint_remap_plan",
]

SCHEMA = "hsbg.card_index_map.v1"

#: 仓库根：hsbg/az/train/card_index_map.py -> parents[0]=train, 1=az, 2=hsbg, 3=repo
REPO_ROOT = Path(__file__).resolve().parents[3]
#: 37.2 模型输入表（data-372 交付后存在）。
CARD_TABLE_372 = REPO_ROOT / "data" / "p2_372" / "cards_372.json"
#: 旧模型输入表（37.0.0，冻结；与旧引擎 id/顺序一致）。
CARD_TABLE_LEGACY = REPO_ROOT / "data" / "p2" / "cards_37.json"
#: 旧引擎卡表（37.0.2.256589；checkpoint 的旧下标以它为准）。
OLD_ENGINE_CARD_TABLE = (
    REPO_ROOT / "rust" / "crates" / "hsbg-engine" / "data" / "cards.json"
)
#: 映射表默认产物（属于 data-372 写范围；本模块只在被要求时写）。
DEFAULT_INDEX_MAP_PATH = REPO_ROOT / "data" / "p2_372" / "index_map.json"

_WARNED: set[str] = set()


def _warn_once(message: str) -> None:
    if message in _WARNED:
        return
    _WARNED.add(message)
    warnings.warn(message, RuntimeWarning, stacklevel=3)


def resolve_card_table_path(
    path: Optional[Any] = None,
    *,
    prefer_new: bool = True,
    allow_legacy_fallback: bool = True,
) -> Tuple[str, str]:
    """解析模型卡表路径 -> ``(path, source)``。

    ``source``：``"explicit"`` / ``"env"`` / ``"37.2"`` / ``"37.0.0-legacy"``。

    顺序：
    1. ``path`` 显式给出：必须存在，否则 ``FileNotFoundError``；
    2. 环境变量 ``HSBRSIM_CARD_TABLE``（同样必须存在）；
    3. ``data/p2_372/cards_372.json``（37.2）；
    4. ``data/p2/cards_37.json``（37.0.0，回退时发一次 RuntimeWarning）；
    5. 都没有 -> ``FileNotFoundError``，错误信息列出全部候选。

    ``allow_legacy_fallback=False`` 时第 4 步会被跳过（训练/评测强制新表时用）。
    """
    if path is not None:
        p = Path(path)
        if not p.is_file():
            raise FileNotFoundError(f"卡表不存在（显式路径）: {p}")
        return str(p), "explicit"

    env = os.environ.get("HSBRSIM_CARD_TABLE", "").strip()
    if env:
        p = Path(env)
        if not p.is_file():
            raise FileNotFoundError(f"HSBRSIM_CARD_TABLE 指向的卡表不存在: {p}")
        return str(p), "env"

    candidates: List[Tuple[str, Path]] = []
    if prefer_new:
        candidates.append(("37.2", CARD_TABLE_372))
        if allow_legacy_fallback:
            candidates.append(("37.0.0-legacy", CARD_TABLE_LEGACY))
    else:
        candidates.append(("37.0.0-legacy", CARD_TABLE_LEGACY))
        candidates.append(("37.2", CARD_TABLE_372))
    for source, p in candidates:
        if p.is_file():
            if source == "37.0.0-legacy":
                _warn_once(
                    f"[card-table] 未找到 37.2 卡表 {CARD_TABLE_372}，回退旧表 "
                    f"{p}（37.0.0）。37.2 表落地后请设置 HSBRSIM_CARD_TABLE 或重建。")
            return str(p), source
    raise FileNotFoundError(
        "找不到卡表：请由 data-372 生成 data/p2_372/cards_372.json，或显式传路径/"
        "HSBRSIM_CARD_TABLE。候选: " + ", ".join(str(p) for _, p in candidates))


def load_cards(path: Any) -> Tuple[List[str], List[Dict[str, Any]], str]:
    """读卡表 -> ``(ids, cards, sha256)``；``ids`` 顺序 = 引擎下标。"""
    raw = Path(path).read_bytes()
    payload = json.loads(raw.decode("utf-8"))
    cards = payload["cards"] if isinstance(payload, dict) else payload
    if not isinstance(cards, list):
        raise ValueError(f"{path}: 卡表不是数组（无 cards）")
    ids: List[str] = []
    for i, card in enumerate(cards):
        cid = card.get("id") if isinstance(card, dict) else None
        if not isinstance(cid, str) or not cid:
            raise ValueError(f"{path}: 第 {i} 条卡没有字符串 id")
        ids.append(cid)
    if len(ids) != len(set(ids)):
        dup = sorted({x for x in ids if ids.count(x) > 1})[:5]
        raise ValueError(f"{path}: 卡 id 重复（前 5 个 {dup}）")
    return ids, cards, hashlib.sha256(raw).hexdigest()


def build_index_map(old_path: Any, new_path: Any) -> Dict[str, Any]:
    """构建映射表 JSON（schema ``hsbg.card_index_map.v1``）。"""
    old_ids, _old_cards, old_sha = load_cards(old_path)
    new_ids, _new_cards, new_sha = load_cards(new_path)
    old_pos = {cid: i for i, cid in enumerate(old_ids)}
    new_pos = {cid: i for i, cid in enumerate(new_ids)}

    rows: List[Dict[str, Any]] = []
    shifts: List[int] = []
    removed = 0
    for i, cid in enumerate(old_ids):
        j = new_pos.get(cid)
        if j is None:
            removed += 1
        else:
            shifts.append(j - i)
        rows.append({
            "old_index": i,
            "old_obs_index": i + 1,
            "card_id": cid,
            "new_index": j,
            "new_obs_index": (j + 1) if j is not None else None,
            "status": "kept" if j is not None else "removed",
            "shift": (j - i) if j is not None else None,
        })

    new_rows: List[Dict[str, Any]] = []
    added = 0
    for j, cid in enumerate(new_ids):
        i = old_pos.get(cid)
        if i is None:
            added += 1
        new_rows.append({
            "new_index": j,
            "new_obs_index": j + 1,
            "card_id": cid,
            "old_index": i,
            "old_obs_index": (i + 1) if i is not None else None,
            "status": "kept" if i is not None else "added",
        })

    kept = len(shifts)
    moved = sum(1 for s in shifts if s)
    stats = {
        "old_count": len(old_ids),
        "new_count": len(new_ids),
        "old_n_cards": len(old_ids) + 1,
        "new_n_cards": len(new_ids) + 1,
        "kept": kept,
        "moved": moved,
        "moved_frac": round(moved / kept, 6) if kept else 0.0,
        "removed": removed,
        "added": added,
        "shift_min": min(shifts) if shifts else None,
        "shift_max": max(shifts) if shifts else None,
        "shift_mean": round(sum(shifts) / len(shifts), 3) if shifts else None,
        "shift_median": (sorted(shifts)[len(shifts) // 2] if shifts else None),
        "old_ids_at_or_above_4096": sum(1 for i in range(len(old_ids)) if i >= 4096),
        "new_ids_at_or_above_4096": sum(1 for i in range(len(new_ids)) if i >= 4096),
        "cardid_base_capacity": 4096,
    }
    return {
        "schema": SCHEMA,
        "old": {"path": str(old_path), "sha256": old_sha, "count": len(old_ids)},
        "new": {"path": str(new_path), "sha256": new_sha, "count": len(new_ids)},
        "stats": stats,
        "rows": rows,
        "new_rows": new_rows,
    }


def save_index_map(mapping: Dict[str, Any], out: Any) -> None:
    p = Path(out)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(
        json.dumps(mapping, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8")
    tmp.replace(p)


def load_index_map(path: Any) -> Dict[str, Any]:
    mapping = json.loads(Path(path).read_text(encoding="utf-8"))
    validate_index_map(mapping)
    return mapping


def validate_index_map(mapping: Dict[str, Any]) -> None:
    """结构/自洽校验；坏表抛 ``ValueError``（不静默接受）。"""
    if mapping.get("schema") != SCHEMA:
        raise ValueError(f"index_map schema 非法: {mapping.get('schema')!r}")
    rows = mapping.get("rows")
    new_rows = mapping.get("new_rows")
    if not isinstance(rows, list) or not isinstance(new_rows, list):
        raise ValueError("index_map 缺 rows/new_rows")
    old_ids = [r["card_id"] for r in rows]
    new_ids = [r["card_id"] for r in new_rows]
    if old_ids != list(dict.fromkeys(old_ids)):
        raise ValueError("index_map.rows 的 card_id 重复/乱序")
    if new_ids != list(dict.fromkeys(new_ids)):
        raise ValueError("index_map.new_rows 的 card_id 重复/乱序")
    if sorted(r["new_index"] for r in rows if r["new_index"] is not None) != \
            sorted(r["new_index"] for r in new_rows if r["old_index"] is not None):
        raise ValueError("index_map 的 kept 集合在 rows/new_rows 两侧不一致")


def new_row_sources(mapping: Dict[str, Any]) -> np.ndarray:
    """返回新 embedding 行的来源（长度 = ``new_n_cards``）。

    ``out[new_obs_index] = old_obs_index``；空槽 ``out[0] = 0``；新增卡 = ``-1``
    （调用方可替换成自己的初始化策略，例如同 kind+tier 均值）。
    """
    n_new = int(mapping["stats"]["new_n_cards"])
    out = np.full(n_new, -1, dtype=np.int64)
    out[0] = 0
    for r in mapping["new_rows"]:
        if r["old_obs_index"] is not None:
            out[int(r["new_obs_index"])] = int(r["old_obs_index"])
    return out


def remap_embedding_rows(
    rows: Any,
    mapping: Dict[str, Any],
    *,
    fill: float = 0.0,
    added_rows: Optional[Any] = None,
) -> np.ndarray:
    """按 id 重排 ``card_id`` embedding 行（含空槽 0）。

    ``rows`` 形状 ``(N_old, D)``（第 0 行 = 空槽）；返回 ``(N_new, D)``。
    新增卡行默认填 ``fill``；``added_rows`` 给 ``(n_added, D)`` 时按新表中
    出现顺序覆盖新增行（供“同 kind+tier 均值”等策略使用）。
    """
    arr = np.asarray(rows)
    if arr.ndim != 2:
        raise ValueError(f"embedding rows 必须是二维，得到 {arr.shape}")
    n_new = int(mapping["stats"]["new_n_cards"])
    out = np.full((n_new, arr.shape[1]), float(fill), dtype=arr.dtype)
    out[0] = arr[0]                      # 空槽固定继承旧空槽（通常是 0）
    add_idx: List[int] = []
    for r in mapping["new_rows"]:
        j = int(r["new_obs_index"])
        if r["old_obs_index"] is not None:
            out[j] = arr[int(r["old_obs_index"])]
        else:
            add_idx.append(j)
    if added_rows is not None:
        extra = np.asarray(added_rows)
        if extra.shape != (len(add_idx), arr.shape[1]):
            raise ValueError(
                f"added_rows 形状 {extra.shape} != {(len(add_idx), arr.shape[1])}")
        for k, j in enumerate(add_idx):
            out[j] = extra[k]
    return out


def remap_class_rows(
    rows: Any,
    mapping: Dict[str, Any],
    *,
    fill: float = 0.0,
) -> np.ndarray:
    """按 id 重排 0 基 class 行（``card_head``，无空槽）。

    ``rows`` 形状 ``(N_old_cards, D)``；返回 ``(N_new_cards, D)``。
    """
    arr = np.asarray(rows)
    if arr.ndim != 2:
        raise ValueError(f"class rows 必须是二维，得到 {arr.shape}")
    n_new = int(mapping["stats"]["new_count"])
    out = np.full((n_new, arr.shape[1]), float(fill), dtype=arr.dtype)
    for r in mapping["new_rows"]:
        if r["old_index"] is not None:
            out[int(r["new_index"])] = arr[int(r["old_index"])]
    return out


def remap_obs_vector(
    values: Any,
    mapping: Dict[str, Any],
    *,
    fill: float = 0.0,
) -> np.ndarray:
    """按 id 重排以观测下标（1..N）索引的向量（含空槽 0）。"""
    arr = np.asarray(values)
    if arr.ndim != 1:
        raise ValueError(f"obs vector 必须是一维，得到 {arr.shape}")
    n_new = int(mapping["stats"]["new_n_cards"])
    out = np.full((n_new,), float(fill), dtype=arr.dtype)
    for r in mapping["new_rows"]:
        if r["old_obs_index"] is not None:
            out[int(r["new_obs_index"])] = arr[int(r["old_obs_index"])]
    return out


def checkpoint_remap_plan(mapping: Dict[str, Any]) -> Dict[str, Any]:
    """给 checkpoint 重排调用方的摘要（不 import torch）。

    返回 ``embedding_row_source``（长度 ``new_n_cards``；0 = 新增/空槽）、
    ``class_row_source``（长度 ``new_count``；-1 = 新增卡）、容量与新表元信息。
    """
    validate_index_map(mapping)
    n_new_cards = int(mapping["stats"]["new_n_cards"])
    emb = new_row_sources(mapping)
    cls = np.full((int(mapping["stats"]["new_count"]),), -1, dtype=np.int64)
    for r in mapping["new_rows"]:
        if r["old_index"] is not None:
            cls[int(r["new_index"])] = int(r["old_index"])
    return {
        "schema": SCHEMA,
        "old": dict(mapping.get("old") or {}),
        "new": dict(mapping.get("new") or {}),
        "stats": dict(mapping.get("stats") or {}),
        "embedding_row_source": emb.tolist(),
        "class_row_source": cls.tolist(),
        "n_old_n_cards": int(mapping["stats"]["old_n_cards"]),
        "n_new_n_cards": n_new_cards,
        "added_cards": int(mapping["stats"]["added"]),
        "removed_cards": int(mapping["stats"]["removed"]),
    }


def _self_test() -> int:
    if not OLD_ENGINE_CARD_TABLE.is_file():
        print(f"[self-test] SKIP：找不到旧引擎卡表 {OLD_ENGINE_CARD_TABLE}")
        return 0
    m = build_index_map(OLD_ENGINE_CARD_TABLE, OLD_ENGINE_CARD_TABLE)
    s = m["stats"]
    if not (s["moved"] == 0 and s["removed"] == 0 and s["added"] == 0
            and s["shift_max"] == 0):
        print(f"[self-test] FAIL：旧表对旧表不是恒等映射: {s}")
        return 1
    plan = checkpoint_remap_plan(m)
    src = plan["embedding_row_source"]
    if src != list(range(len(src))):
        print("[self-test] FAIL：embedding_row_source 非恒等")
        return 1
    print(f"[self-test] OK：{s['old_count']} 张卡恒等映射，N_CARDS={s['old_n_cards']}")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="卡牌下标映射工具（37.0.2 → 37.2）")
    ap.add_argument("--old", default=str(OLD_ENGINE_CARD_TABLE),
                    help="旧卡表（默认引擎 37.0.2 cards.json）")
    ap.add_argument("--new", default=str(CARD_TABLE_372),
                    help="新卡表（默认 data/p2_372/cards_372.json）")
    ap.add_argument("--out", default=None,
                    help="输出 index_map.json（默认 data/p2_372/index_map.json）")
    ap.add_argument("--self-test", action="store_true",
                    help="旧表对旧表恒等自检（不需要新表）")
    ap.add_argument("--print-plan", action="store_true",
                    help="只打印 checkpoint 重排摘要，不写文件")
    args = ap.parse_args(argv)
    if args.self_test:
        return _self_test()
    new_path = Path(args.new)
    if not new_path.is_file():
        ap.error(f"新卡表不存在: {new_path}（等 data-372 交付 data/p2_372/cards_372.json）")
    mapping = build_index_map(args.old, args.new)
    print(json.dumps(mapping["stats"], ensure_ascii=False, indent=1))
    s = mapping["stats"]
    if s["new_n_cards"] > s["cardid_base_capacity"]:
        print(f"[WARN] N_CARDS={s['new_n_cards']} > CardId 基下标容量 "
              f"{s['cardid_base_capacity']}；需确认引擎侧 CardId 已扩容")
    if args.print_plan:
        plan = checkpoint_remap_plan(mapping)
        print(json.dumps({k: plan[k] for k in (
            "n_old_n_cards", "n_new_n_cards", "added_cards", "removed_cards")},
            ensure_ascii=False, indent=1))
        return 0
    out = args.out or str(DEFAULT_INDEX_MAP_PATH)
    save_index_map(mapping, out)
    print(f"[ok] 写出 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
