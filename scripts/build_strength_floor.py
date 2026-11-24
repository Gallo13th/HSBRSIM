#!/usr/bin/env python3
"""生成跑步机的绝对下限表：旧封顶世界里人类席的**实际**强度（按回合）。

动机（``DECISIONS.md`` D-20261124-05 的启动前证据、``CURRENT_STATE.md`` §8 第 14 条）：纯跑步机的目标取
learner 自己的回合末强度中位数，是自指的，训练到均衡时名次信号里不含「把整体水平抬高」的成分。给表加一个
绝对下限之后，learner 低于下限的回合里对手不跟着变弱，高于下限才跟着走。

下限取什么：旧封顶（SOTA 的训练世界）里人类席注入后的强度。那一侧的规则是「只缩不放」：
注入的战团 = min(库里 p75 档的战团, 1.15 × B13 的 p90[回合])。所以「封顶表的值」在早期回合高于实际对手
（库里的战团本来就在上限之下，没被缩）。这里对每个回合从同一份库、同一档分位抽样，套同一个封顶函数，
取**封顶后强度的中位数**，作为该回合的下限。这样 learner 在下限以下时的世界与旧封顶世界同难度。

用法::

  python scripts/build_strength_floor.py              # 写 data/relative_world_floor_cap115.json
  python scripts/build_strength_floor.py --check      # 重算，要求与已有文件的 turns 与稳定的 meta 逐项相等

产物是 ``{"schema", "version", "turns": {"3": 18.0, …}, "meta": {…}}``，可以直接给
``train_entity_sync.py --human-board-strength-floor``（``StrengthTreadmill(floor=…)``）。
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import random
import sys
from typing import Any, Dict, List, Optional

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from hsbg.az.train.human_board_pool import _cap_human_board, load_pool  # noqa: E402
from hsbg.az.train.learner_strength import save_table  # noqa: E402

DEFAULT_OUT = "data/relative_world_floor_cap115.json"
DEFAULT_CAP = "data/b13_model_p90.json"
DEFAULT_LIB = "data/real_library/library_real_quasi_full.jsonl"
CAP_ENV = "HSBRSIM_HUMAN_BOARD_CAP_JSON"
_CAP_ENVS = (CAP_ENV, "HSBRSIM_HUMAN_BOARD_CAP_FACTOR", "HSBRSIM_HUMAN_BOARD_CAP_FLOOR")

#: ``--check`` 时参与比对的 meta 键（created_at 与库文件的大小 / 哈希以外的内容）
STABLE_META_KEYS = ("kind", "generator", "definition", "cap", "library_path", "sample",
                    "per_turn_stats")


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build(*, cap_path: str = DEFAULT_CAP, lib_path: str = DEFAULT_LIB, sample: str = "p75",
          per_turn: int = 4000, seed: int = 20261124) -> Dict[str, Any]:
    """对每个回合抽样并套封顶，返回可直接 ``json.dump`` 的文档。"""
    cap_path = os.path.join(ROOT, cap_path) if not os.path.isabs(cap_path) else cap_path
    lib_path = os.path.join(ROOT, lib_path) if not os.path.isabs(lib_path) else lib_path
    for p in (cap_path, lib_path):
        if not os.path.isfile(p):
            raise SystemExit(f"[strength-floor] 文件不存在: {p}")
    # 封顶的三个环境变量：与 eval_sota_panel.sh / baseline_sota.json 的白名单相同。
    # 只在本函数内生效（结束时还原），不污染调用方进程的环境。
    _saved = {k: os.environ.get(k) for k in _CAP_ENVS}
    os.environ[CAP_ENV] = cap_path
    os.environ.setdefault("HSBRSIM_HUMAN_BOARD_CAP_FACTOR", "1.15")
    os.environ.setdefault("HSBRSIM_HUMAN_BOARD_CAP_FLOOR", "5.0")
    factor = float(os.environ["HSBRSIM_HUMAN_BOARD_CAP_FACTOR"])
    floor = float(os.environ["HSBRSIM_HUMAN_BOARD_CAP_FLOOR"])
    return _build_turns(cap_path, lib_path, sample, per_turn, seed, factor, floor, _saved)


def _build_turns(cap_path: str, lib_path: str, sample: str, per_turn: int, seed: int,
                 factor: float, floor: float, _saved: Dict[str, Optional[str]]) -> Dict[str, Any]:
    try:
        return _build_turns_inner(cap_path, lib_path, sample, per_turn, seed, factor, floor)
    finally:
        for k, v in _saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _build_turns_inner(cap_path: str, lib_path: str, sample: str, per_turn: int, seed: int,
                       factor: float, floor: float) -> Dict[str, Any]:
    with open(cap_path, "r", encoding="utf-8") as f:
        p90 = {int(k): float(v) for k, v in (json.load(f).get("p90") or {}).items() if v is not None}
    cap_turns = sorted(p90)
    pool = load_pool(lib_path, sample=sample)
    if pool is None:
        raise SystemExit(f"[strength-floor] 库载入失败: {lib_path}")
    rng = random.Random(int(seed))
    turns: Dict[int, float] = {}
    per: Dict[str, Any] = {}
    for t in cap_turns:
        after: List[float] = []
        before: List[float] = []
        scaled = 0
        for _ in range(int(per_turn)):
            payload = pool.sample_payload(int(t), rng=rng)
            if payload is None:
                continue
            rows = payload.get("board_flat") or []
            board = [[int(r[0]), int(r[1]), int(r[2])] for r in rows]
            if not board:
                continue
            ev = _cap_human_board(board, None, int(t))
            if ev is None:
                raise SystemExit("[strength-floor] 封顶没有生效（环境变量没设上？）")
            before.append(float(ev["before"]))
            after.append(float(ev["after"]))
            scaled += int(ev["scale"] < 1.0)
        if not after:
            continue
        med = float(np.median(after))
        turns[int(t)] = float(round(med, 1))
        per[str(t)] = {
            "n": len(after), "cap": round(max(floor, p90[int(t)] * factor), 1),
            "raw_p50": float(np.median(before)), "capped_p50": med, "capped_mean": float(np.mean(after)),
            "scaled_share": scaled / len(after)}
    doc = {
        "schema": "hsbg.relative_world_strength_table",
        "version": 1,
        "turns": {str(t): v for t, v in sorted(turns.items())},
        "meta": {
            "kind": "relative_world_floor_table",
            "generator": "scripts/build_strength_floor.py",
            "created_at": datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "definition": (f"floor[t] = 旧封顶世界里人类席注入后强度的中位数：从库的 {sample} 档抽 {per_turn} 条，"
                           f"套 min(原战团, {factor:g} × B13 p90[t])（下限 {floor:g}）后取中位数"),
            "cap": {"path": os.path.relpath(cap_path, ROOT), "sha256": sha256_of(cap_path),
                    "factor": factor, "floor": floor},
            "library_path": os.path.relpath(lib_path, ROOT),
            "library_bytes": os.path.getsize(lib_path),
            "sample": sample, "per_turn": int(per_turn), "seed": int(seed),
            "per_turn_stats": per,          # 固定 seed 的抽样结果：--check 逐项比对
        },
    }
    return doc


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cap-table", default=DEFAULT_CAP)
    ap.add_argument("--library", default=DEFAULT_LIB)
    ap.add_argument("--sample", default="p75", help="库里的分位档（与基线的 --human-board-sample 相同）")
    ap.add_argument("--per-turn", type=int, default=4000)
    ap.add_argument("--seed", type=int, default=20261124)
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--check", action="store_true", help="重算并与已有文件比较，不写文件")
    a = ap.parse_args(argv)
    doc = build(cap_path=a.cap_table, lib_path=a.library, sample=a.sample, per_turn=a.per_turn, seed=a.seed)
    out_path = os.path.join(ROOT, a.out)
    if a.check:
        if not os.path.isfile(out_path):
            print(f"[strength-floor] 不存在: {a.out}", file=sys.stderr)
            return 1
        old = json.load(open(out_path, encoding="utf-8"))
        ok = old.get("turns") == doc["turns"] and all(
            old.get("meta", {}).get(k) == doc["meta"].get(k) for k in STABLE_META_KEYS)
        if ok:
            print(f"[strength-floor] OK：{a.out} 与重算结果一致（{len(doc['turns'])} 个回合）")
            return 0
        print(f"[strength-floor] 与重算结果不一致：{a.out}", file=sys.stderr)
        if old.get("turns") != doc["turns"]:
            print("  turns 不同", file=sys.stderr)
        for k in STABLE_META_KEYS:
            if old.get("meta", {}).get(k) != doc["meta"].get(k):
                print(f"  meta.{k} 不同", file=sys.stderr)
        return 1
    save_table(out_path, doc["turns"], meta={k: v for k, v in doc["meta"].items()})
    print(f"[strength-floor] 已写出 {a.out}（{len(doc['turns'])} 个回合）")
    for t, v in sorted((int(k), x) for k, x in doc["turns"].items()):
        st = doc["meta"]["per_turn_stats"][str(t)]
        print(f"  t{t:<3d} 下限 {v:8.1f}   封顶 {st['cap']:8.1f}   原始中位 {st['raw_p50']:8.1f}   "
              f"被缩的比例 {100.0 * st['scaled_share']:5.1f}%   n={st['n']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
