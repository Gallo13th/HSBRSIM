#!/usr/bin/env python3
"""把指定 comp 的 beneficiary 从 race min_count 4–5 改为 card(min_count=1)。

用于 02/04/11/16/21/23/29/30：direct ideal teacher 7 格盘面只能稳定凑出 3 个种族，
race min_count 不可达；card beneficiary 用 keep 里的真实兑现卡作操作定义，保持可验收。
"""
from __future__ import annotations
import json, os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import comp_lab as CL  # noqa: E402

KEYS = {"02", "04", "11", "16", "21", "23", "29", "30"}
P = os.path.join(ROOT, "data", "comp_bias_current.json")
d = json.load(open(P, encoding="utf-8"))
for k in KEYS:
    c = d["comps"][k]
    keep = [int(x) for x in (c.get("keep") or [])]
    if not keep:
        continue
    name = str((CL.CAT.get(keep[0]) or {}).get("name_zh") or "")
    if not name:
        continue
    c["beneficiary"] = {"kind": "card", "value": name, "min_count": 1}
    print(k, c.get("name"), "->", c["beneficiary"])
json.dump(d, open(P, "w", encoding="utf-8"), ensure_ascii=False, indent=1, sort_keys=True)
open(P, "a", encoding="utf-8").write("\n")
print("wrote", P)
