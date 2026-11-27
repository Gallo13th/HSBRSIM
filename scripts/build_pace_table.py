#!/usr/bin/env python3
"""生成「人类节奏」第一阶段的两张强度表（``DECISIONS.md`` D-20261124-20）。

背景（D-20261124-19）：人类 10k+ 玩家 t8 到五本、t9–t10 到六本，强度集中在几张五、六本的随从上；
learner 停在三本。按人类节奏强制升本（``2:2,4:3,6:4,8:5,10:6``）之后，现行权重在现行对手表里 t9 就死了一半
（平均名次 6.5）：升本回合之外它买得不够，早期的战团撑不住。第一阶段把对手表换成「这个权重在人类节奏曲线下的
回合末强度中位数」乘一个倍数——t9 及以前 0.8（让它大多能活到 t10），t10 起 1.15（晚期的战斗有争夺）。
表是固定的，不随 learner 更新：变强有持久的回报。

剖面的来源（只在这里用一次，所以写成常量）：起点权重 ``runs/fr_stage_100m/snapshots/step_000461/model.pt`` +
人类节奏曲线，在现行基准表（``data/relative_world_floor_cap115.json``）的世界里采 768 局（seed 771001；
两个网络对手席换成引擎 bot），逐回合取活着的局的回合末强度中位数。

**第二阶段**（D-20261124-23）：第一阶段的块里 learner 在 t9–t12 多活了 8–12 个百分点，早期的对手（自己强度的 0.8 倍）却从没逼过它——
按人类节奏升本的 learner 在修正口径的 L1 阶梯上 t8–t9 就被筛掉。第二阶段把 t9 及以前的对手换成「人类中位数 × ``--early-human``」（默认 1.0），
t10 起不变（还是第一阶段的表）；晚期的尺子（late 阶梯）也不变，读数与第一阶段逐项可比。

用法::

  python scripts/build_pace_table.py                     # 写 data/pace_stage1_base.json 与 data/human_late_from10.json
  python scripts/build_pace_table.py --check             # 重算，要求与已有文件逐项相等
  python scripts/build_pace_table.py --variant stage2                   # 写 data/pace_stage2_base.json（早期 = 人类中位数 × 1.0）
  python scripts/build_pace_table.py --variant stage2 --check

``data/pace_stage1_base.json`` 是训练的基准表（``hsbg.az.train.learner_strength.save_table`` 的格式，
给 ``train_entity_sync.py --human-board-strength-table``）；``data/human_late_from10.json`` 是这一阶段的评测参照
（与 ``data/human_reference_p50.json`` 同一个 schema）：t9 及以前取第一阶段的表（早期不筛人），t10 起取人类中位数——
量的是「活到晚期的 learner 在人类强度的对手面前能撑多久、强度差多少」。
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

#: 起点权重在人类节奏曲线下的回合末强度中位数（见模块说明）。t17 起沿用 t16。
PROFILE: Dict[int, float] = {1: 5.0, 2: 5.0, 3: 14.0, 4: 18.0, 5: 41.0, 6: 57.0, 7: 123.0, 8: 181.0, 9: 366.0,
                             10: 487.0, 11: 701.0, 12: 1049.0, 13: 1364.0, 14: 1909.0, 15: 2197.0, 16: 2506.0}
LAST_TURN = 20
SPLIT_TURN = 10
EARLY_FACTOR = 0.8
LATE_FACTOR = 1.15
FLOOR = 5.0
HUMAN_TABLE = "data/human_reference_p50.json"
BASE_OUT = "data/pace_stage1_base.json"
LATE_OUT = "data/human_late_from10.json"
STAGE2_OUT = "data/pace_stage2_base.json"
#: 第二阶段早期对手的倍数（人类中位数 × 它）：t9 及以前。1.0 = 与修正口径的 7 席人类阶梯的早期相同——
#: 这样第二阶段的尺子就是那把阶梯本身（late 参照表与它逐项重合）。推理期探针（D-20261124-23）：D-20261124-22 在 30M 处的
#: 权重在这个世界里活到 t10 / t12 的局 68% / 38%（第一阶段的表里 86% / 57%）。
STAGE2_EARLY_HUMAN = 1.0
STABLE_META_KEYS = ("kind", "generator", "definition", "profile", "split_turn", "early_factor", "late_factor",
                    "floor", "human_table", "human_table_sha256")


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def stage1_table() -> Dict[int, float]:
    """``turns[t] = 剖面[t] × (t < 10 ? 0.8 : 1.15)``，下限 5；t0 = 5。"""
    out = {0: FLOOR}
    for t in range(1, LAST_TURN + 1):
        base = PROFILE.get(t, PROFILE[max(PROFILE)])
        factor = EARLY_FACTOR if t < SPLIT_TURN else LATE_FACTOR
        out[t] = round(max(FLOOR, base * factor), 1)
    return out


def stage2_table(early_human: float, human_path: str = HUMAN_TABLE) -> Dict[int, float]:
    """第二阶段的基准表：t < 10 取人类中位数 × ``early_human``（下限 5），t ≥ 10 与第一阶段的表相同。
    人类表里没有的早期回合（t0）沿用第一阶段的表。"""
    path = os.path.join(ROOT, human_path) if not os.path.isabs(human_path) else human_path
    human, _meta = load_table(path)
    base = stage1_table()
    if not (0.0 < float(early_human) <= 1.0):
        raise SystemExit(f"[pace] early_human 需要在 (0, 1]，得到 {early_human!r}")
    return {t: (round(max(FLOOR, float(human[t]) * float(early_human)), 1) if (t < SPLIT_TURN and t in human)
                  else float(base[t]))
            for t in sorted(base)}


def late_reference(human_path: str = HUMAN_TABLE) -> Dict[int, float]:
    """评测参照：t < 10 取第一阶段的表，t ≥ 10 取人类表（人类表里没有的回合沿用第一阶段表里的值）。"""
    path = os.path.join(ROOT, human_path) if not os.path.isabs(human_path) else human_path
    human, _meta = load_table(path)
    base = stage1_table()
    return {t: (float(base[t]) if t < SPLIT_TURN else float(human.get(t, base[t]))) for t in sorted(base)}


def _meta(human_abs: str) -> Dict[str, Any]:
    return {
        "kind": "pace_stage1",
        "generator": "scripts/build_pace_table.py",
        "profile": {str(t): v for t, v in sorted(PROFILE.items())},
        "profile_source": ("起点权重 runs/fr_stage_100m/snapshots/step_000461/model.pt + 强制升本曲线 2:2,4:3,6:4,8:5,10:6，"
                           "在 data/relative_world_floor_cap115.json 的世界里 768 局（seed 771001；两个网络对手席换成引擎 bot），"
                           "活着的局的回合末战团 Σ(攻击 + 生命) 中位数（D-20261124-19 的探针）"),
        "split_turn": SPLIT_TURN, "early_factor": EARLY_FACTOR, "late_factor": LATE_FACTOR, "floor": FLOOR,
        "human_table": os.path.relpath(human_abs, ROOT) if human_abs.startswith(ROOT) else human_abs,
        "human_table_sha256": sha256_of(human_abs),
    }


def main_stage2(a, human_abs: str) -> int:
    turns = stage2_table(a.early_human, a.human_table)
    meta = {**_meta(human_abs), "kind": "pace_stage2", "early_human": float(a.early_human),
            "definition": (f"turns[t] = t < {SPLIT_TURN} ? 人类中位数[t] × {a.early_human:g}（下限 {FLOOR:g}）"
                           f" : 第一阶段的表[t]：人类节奏第二阶段训练世界的基准表（D-20261124-23）")}
    out = os.path.join(ROOT, STAGE2_OUT)
    if a.check:
        if not os.path.isfile(out):
            print(f"[pace] 不存在: {os.path.relpath(out, ROOT)}", file=sys.stderr)
            return 1
        old = json.load(open(out, encoding="utf-8"))
        old_turns = {int(k): float(v) for k, v in (old.get("turns") or {}).items()}
        keys = STABLE_META_KEYS + ("early_human",)
        ok = old_turns == turns and all(old.get("meta", {}).get(k) == meta[k] for k in keys)
        print(("[pace] OK：" if ok else "[pace] 不一致：") + os.path.relpath(out, ROOT))
        return 0 if ok else 1
    save_table(out, turns, meta=meta)
    print(f"[pace] 已写出 {os.path.relpath(out, ROOT)}（{len(turns)} 个回合）: "
          + " ".join("t%d=%g" % (t, turns[t]) for t in (3, 6, 8, 9, 10, 11, 12, 13, 14, 16)))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--human-table", default=HUMAN_TABLE)
    ap.add_argument("--check", action="store_true", help="重算并与已有文件比较，不写文件")
    ap.add_argument("--variant", default="stage1", choices=("stage1", "stage2"),
                    help="stage1 = 第一阶段的表 + late 参照（默认）；stage2 = 早期的对手换成人类中位数 × --early-human")
    ap.add_argument("--early-human", type=float, default=STAGE2_EARLY_HUMAN,
                    help="第二阶段 t9 及以前对手的倍数（人类中位数 × 它；默认 1.0）")
    a = ap.parse_args(argv)
    human_abs = os.path.join(ROOT, a.human_table) if not os.path.isabs(a.human_table) else a.human_table
    if not os.path.isfile(human_abs):
        raise SystemExit(f"[pace] 文件不存在: {human_abs}")
    if a.variant == "stage2":
        return main_stage2(a, human_abs)
    base = stage1_table()
    late = late_reference(a.human_table)
    meta = _meta(human_abs)
    base_meta = {**meta, "definition": (f"turns[t] = 剖面[t] × (t < {SPLIT_TURN} ? {EARLY_FACTOR:g} : {LATE_FACTOR:g})，下限 {FLOOR:g}："
                                        "人类节奏第一阶段训练世界的基准表（固定，不随 learner 更新）")}
    late_meta = {**meta, "definition": (f"p90[t] = t < {SPLIT_TURN} ? 第一阶段的表[t] : 人类中位数[t]："
                                        "人类节奏第一阶段的评测参照（早期不筛人，t10 起是人类强度）")}
    base_path, late_path = os.path.join(ROOT, BASE_OUT), os.path.join(ROOT, LATE_OUT)
    if a.check:
        ok = True
        for path, turns, m in ((base_path, base, base_meta), (late_path, late, late_meta)):
            if not os.path.isfile(path):
                print(f"[pace] 不存在: {os.path.relpath(path, ROOT)}", file=sys.stderr)
                ok = False
                continue
            old = json.load(open(path, encoding="utf-8"))
            key = "turns" if "turns" in old else "p90"
            old_turns = {int(k): float(v) for k, v in (old.get(key) or {}).items()}
            same = old_turns == turns and all(old.get("meta", {}).get(k) == m[k] for k in STABLE_META_KEYS)
            print(("[pace] OK：" if same else "[pace] 不一致：") + os.path.relpath(path, ROOT))
            ok = ok and same
        return 0 if ok else 1
    save_table(base_path, base, meta=base_meta)
    with open(late_path, "w", encoding="utf-8") as f:
        json.dump({"schema": "hsbg.human_board_reference", "version": 1,
                   "p90": {str(t): float(v) for t, v in sorted(late.items())},
                   "meta": {**late_meta, "created_at": datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")}},
                  f, ensure_ascii=False, indent=2)
        f.write("\n")
    for path, turns in ((base_path, base), (late_path, late)):
        print(f"[pace] 已写出 {os.path.relpath(path, ROOT)}（{len(turns)} 个回合）: "
              + " ".join("t%d=%g" % (t, turns[t]) for t in (3, 6, 8, 9, 10, 11, 12, 13, 14, 16)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
