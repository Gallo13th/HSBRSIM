#!/usr/bin/env python3
"""生成「人类形状」的训练基准表：人类强度表（``data/human_reference_p50.json``）乘一个起点倍数。

动机（``DECISIONS.md`` D-20261124-14）：现行训练世界的基准表是旧封顶世界里对手的实际强度，形状不对——
t8 比人类中位数高、t10 以后远低于人类中位数（t14 是 1/13.6），靠棘轮在对数插值里往人类表靠。
更直接的做法是基准表就取人类表本身乘 ``ℓ0``：每个回合的形状与人类曲线相同，只有整体水平是参数。
配合同一张人类表当棘轮的上端，参考表 = (人类表 × ℓ0)^(1−s) × 人类表^s = 人类表 × ℓ0^(1−s)：
``s`` 从 0 走到 1，倍数从 ``ℓ0`` 走到 1。

用法::

  python scripts/build_human_shape_table.py               # 写 data/human_shape_base_l60.json（ℓ0 = 0.6）
  python scripts/build_human_shape_table.py --check       # 重算，要求与已有文件逐项相等

产物是 ``{"schema", "version", "turns", "meta"}``（``hsbg.az.train.learner_strength.save_table`` 的格式），
可以直接给 ``train_entity_sync.py --human-board-strength-table``。
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import sys
from typing import Any, Dict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from hsbg.az.train.learner_strength import load_table, save_table  # noqa: E402

HUMAN_TABLE = "data/human_reference_p50.json"
STABLE_META_KEYS = ("kind", "generator", "definition", "source", "source_sha256", "base_level")


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build(*, human_path: str = HUMAN_TABLE, base_level: float = 0.6) -> Dict[str, float]:
    """人类表 × ``base_level``（逐回合）；人类表里没有的回合不出现（注入时退到最近的回合）。"""
    path = os.path.join(ROOT, human_path) if not os.path.isabs(human_path) else human_path
    if not os.path.isfile(path):
        raise SystemExit(f"[human-shape] 文件不存在: {path}")
    if not (0.0 < float(base_level) <= 1.0):
        raise SystemExit(f"[human-shape] base_level 需要在 (0, 1]，得到 {base_level!r}")
    table, _meta = load_table(path)                 # 接受 hsbg.human_board_reference（数值在 p90 键下）
    return {int(t): float(round(v * float(base_level), 1)) for t, v in sorted(table.items())}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--human-table", default=HUMAN_TABLE)
    ap.add_argument("--base-level", type=float, default=0.6, help="起点倍数 ℓ0（人类表的几倍）")
    ap.add_argument("--out", default="")
    ap.add_argument("--check", action="store_true", help="重算并与已有文件比较，不写文件")
    a = ap.parse_args(argv)
    turns = build(human_path=a.human_table, base_level=a.base_level)
    human_abs = os.path.join(ROOT, a.human_table) if not os.path.isabs(a.human_table) else a.human_table
    tag = ("l%02d" % round(100 * a.base_level)) if abs(100 * a.base_level - round(100 * a.base_level)) < 1e-9 \
        else ("l%s" % str(a.base_level).replace(".", "p"))
    meta = {
        "kind": "human_shape_base_table",
        "generator": "scripts/build_human_shape_table.py",
        "created_at": datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "definition": (f"turns[t] = 人类强度表 × {a.base_level:g}：10k+ MMR 玩家回合末战团 Σ(攻击 + 生命) 的中位数乘起点倍数；"
                       "棘轮的上端是同一张人类表（倍数 1.0）"),
        "source": os.path.relpath(human_abs, ROOT) if human_abs.startswith(ROOT) else human_abs,
        "source_sha256": sha256_of(human_abs),
        "base_level": float(a.base_level),
    }
    out = os.path.join(ROOT, a.out or f"data/human_shape_base_{tag}.json")
    if a.check:
        if not os.path.isfile(out):
            print(f"[human-shape] 不存在: {os.path.relpath(out, ROOT)}", file=sys.stderr)
            return 1
        old = json.load(open(out, encoding="utf-8"))
        old_turns = {int(k): float(v) for k, v in (old.get("turns") or {}).items()}
        ok = old_turns == turns and all(old.get("meta", {}).get(k) == meta[k] for k in STABLE_META_KEYS)
        if ok:
            print(f"[human-shape] OK：{os.path.relpath(out, ROOT)} 与重算结果一致（{len(turns)} 个回合）")
            return 0
        print(f"[human-shape] 与重算结果不一致：{os.path.relpath(out, ROOT)}", file=sys.stderr)
        return 1
    save_table(out, turns, meta=meta)
    print(f"[human-shape] 已写出 {os.path.relpath(out, ROOT)}（{len(turns)} 个回合）")
    for t, v in sorted(turns.items()):
        if t in (3, 6, 8, 9, 10, 12, 14, 16):
            print(f"  t{t:<3d} {v:9.1f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
