#!/usr/bin/env python3
"""生成「以人类强度为参照」的参考表 ``data/human_reference_p50.json``。

来源是 ``data/real_library/strength_calibration.json``（真实 10k+ MMR 玩家的观测，回合结束时的战团，
强度 = 战团上随从的 Σ(攻击 + 生命)），取每个回合的**中位数**（``real.p50``）。

评测里的用法（``scripts/eval_ladder.py``）::

  python scripts/eval_ladder.py --reference-table data/human_reference_p50.json \\
      --reference-factor 1.0 --levels 0.25,0.5,1,2 ...

此时对手的目标强度 = level × 人类中位数[回合]，``L50`` 就是「learner 与人类高手战团强度的几倍打成平手」。
字段名沿用 ``p90`` 是因为参考表的读取方（``quality_monitor._load_cap_table``）认这个键；
这里的值是中位数，不是 90 分位。

用法::

  python scripts/build_human_reference.py            # 写出（覆盖）
  python scripts/build_human_reference.py --check    # 用同一份来源重算，要求与已有文件逐项相等
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import sys
from typing import Any, Dict, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = "data/real_library/strength_calibration.json"
OUT = "data/human_reference_p50.json"
QUANTILE = "p50"


def build() -> Dict[str, Any]:
    src = os.path.join(ROOT, SRC)
    if not os.path.isfile(src):
        raise SystemExit(f"[human-ref] 来源不存在: {SRC}")
    with open(src, "r", encoding="utf-8") as f:
        cal = json.load(f)
    meta_in = cal.get("_meta") or {}
    turns: Dict[str, float] = {}
    per: Dict[str, Any] = {}
    for k in sorted((k for k in cal if str(k).isdigit()), key=int):
        real = (cal[k] or {}).get("real") or {}
        v = real.get(QUANTILE)
        if v is None:
            continue
        turns[str(int(k))] = float(v)
        per[str(int(k))] = {"count": int(real.get("count", 0)),
                            **{q: float(real[q]) for q in ("p50", "p75", "p90") if real.get(q) is not None}}
    return {
        "schema": "hsbg.human_board_reference",
        "version": 1,
        "p90": turns,
        "meta": {
            "kind": "human_board_reference",
            "generator": "scripts/build_human_reference.py",
            "definition": f"p90[turn] = {QUANTILE} of Σ(attack+health) over board, real players, "
                          f"stage = {meta_in.get('stage_real')}",
            "source": SRC,
            "source_sha256": hashlib.sha256(open(src, "rb").read()).hexdigest(),
            "population": (meta_in.get("real") or {}).get("source"),
            "rows_used": (meta_in.get("real") or {}).get("rows_used"),
            "per_turn": per,
            "note": "字段名 p90 是参考表读取方认的键；这里的值是中位数",
        },
    }


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="重算并与已有文件比较，不写文件")
    ap.add_argument("--out", default=OUT)
    a = ap.parse_args(argv)
    doc = build()
    out_path = os.path.join(ROOT, a.out)
    if a.check:
        if not os.path.isfile(out_path):
            print(f"[human-ref] 不存在: {a.out}", file=sys.stderr)
            return 1
        old = json.load(open(out_path, encoding="utf-8"))
        if old == doc:
            print(f"[human-ref] OK：{a.out} 与来源一致（{len(doc['p90'])} 个回合）")
            return 0
        print(f"[human-ref] 与来源不一致：{a.out}", file=sys.stderr)
        if old.get("p90") != doc["p90"]:
            print("  p90 不同", file=sys.stderr)
        for k in set(old.get("meta", {})) | set(doc["meta"]):
            if old.get("meta", {}).get(k) != doc["meta"].get(k):
                print(f"  meta.{k} 不同", file=sys.stderr)
        return 1
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"[human-ref] 已写出 {a.out}（{len(doc['p90'])} 个回合；"
          f"生成于 {datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}）")
    for t, v in sorted(doc["p90"].items(), key=lambda kv: int(kv[0])):
        print(f"  t{int(t):<3d} 人类 p50 {v:10.1f}   n={doc['meta']['per_turn'][t]['count']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
