#!/usr/bin/env python3
"""由评测面板生成「相对对手世界」的初始目标强度表（训练第 1 个 iteration 用）。

跑步机的 ``A[τ]`` 是 learner 在回合 τ 的**回合末**战团强度中位数（``hsbg/az/train/learner_strength.py``：
回合内最后一个决策时刻的战团）。训练的第 1 个 iteration 没有历史，所以用 SOTA 的面板给一个初值。
面板 ``by_turn`` 记的是**回合起点**的强度（``scripts/quality_monitor.py`` 在 learner 每回合第一次行动前读
一次 ``player_json``）。回合 τ 的回合末与回合 τ+1 的起点是同一副战团（引擎在新回合把它恢复到战斗前），
只差回合结束 / 开始时触发的成长效果，所以用后者当前者的近似：

    init[τ] = panel["by_turn"][τ+1]["ours_p50"]        最后一个回合用它自己的 ``ours_p50``

写进文件 ``meta`` 的口径：

- 来源：SOTA（block2）的留出集判定面板，旧封顶语义（cap 1.15）、每局重播种、2,560 局
  （``docs/EVAL_PANELS.md`` §2，``runs/eval_v2/d0_520000/panel.json``）；
- 幸存者偏差：回合 τ+1 的中位数只含活到 τ+1 的局，回合 τ 末被淘汰的局不在内；
- 高回合的样本局数很少（面板里 t20 只有 26 局、t22 只有 1 局），初值噪声大；跑步机启动后由 learner
  自己的 batch 按 ``update_table_eot`` 覆盖；
- 这是旧封顶世界里量到的 learner 强度，只当起点用，不是「对手应该多强」的结论。

只记在这里的实测备注（2026-11-24，SOTA、GPU、seed 5150；**不在** ``meta`` 里——
``data/relative_world_init_table.json`` 的 sha256 已被 ``data/baseline_relative_world.json`` 钉住，
重新生成会改写 ``created_at`` 从而改变哈希，要改 meta 得同步刷新那份清单）：

- 时点：面板的回合起点比跑步机量的回合末（EndTurn 那一刻）略高，32 局里逐回合中位数高 0–12%
  （回合结束 / 开始时的成长效果发生在最后一个决策之后）；
- 这是评测面板世界里的强度，不是训练世界里的。同一个 SOTA 在训练世界（2 席 learner 镜像 +
  5 席人类盘面、采样策略）里，t10 以后的回合末中位数明显高于这张表：32 局实测 t12 约 1,040–1,200
  （表 806.5）、t13 约 1,280–1,560（表 801）、t15 约 1,630–1,900（表 1,002）。跑步机起步时 t10 以后的
  对手比 learner 自己弱不少，表按每次更新最多 ±10% 追赶，高回合要几十个 iteration 才到位。
  要不要改用第一轮训练 batch 冷启动，由 Part B 决定。

用法::

  python scripts/build_strength_init.py runs/eval_v2/d0_520000/panel.json \\
      --out data/relative_world_init_table.json
  python scripts/build_strength_init.py runs/eval_v2/d0_520000/panel.json --check   # 幂等校验

``--check`` 用同一个面板重算，要求已有文件的 ``turns`` 与不随时间变化的 meta 字段逐项相等。
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import sys
from typing import Any, Dict, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from hsbg.az.train.learner_strength import (  # noqa: E402
    DEFAULT_SEAT_MULTIPLIERS, load_table, save_table)

DEFAULT_OUT = os.path.join("data", "relative_world_init_table.json")
#: 面板里取哪个分位当初值（与 ``docs/EVAL_PANELS.md`` 的口径一致）。
FIELD = "ours_p50"
#: 回合末 ≈ 下一回合起点：取 ``by_turn[τ + SHIFT]``。
SHIFT = 1
DEFINITION = (f"init[t] = panel.by_turn[t+{SHIFT}].{FIELD}；最后一个回合用它自己的 {FIELD}。"
              "面板的 by_turn 是回合起点强度，回合 t 的回合末 ≈ 回合 t+1 的起点。")
#: ``--check`` 时参与比对的 meta 键（``created_at`` 等随时间变化的键不比）。
STABLE_META_KEYS = ("kind", "generator", "definition", "field", "shift_turns", "panel",
                    "per_turn", "seat_multipliers")


def build_init(panel: Dict[str, Any], *, panel_path: str = "") -> Tuple[Dict[int, float], Dict[str, Any]]:
    """面板 JSON → ``(初始表, meta)``。"""
    by_turn = panel.get("by_turn")
    if not isinstance(by_turn, list) or not by_turn:
        raise SystemExit(f"面板里没有 by_turn（需要 scripts/quality_monitor.py 的输出）: {panel_path!r}")
    rows: Dict[int, Dict[str, Any]] = {}
    for r in by_turn:
        if not isinstance(r, dict) or "turn" not in r or r.get(FIELD) is None:
            raise SystemExit(f"面板 by_turn 的行缺 turn / {FIELD}: {r!r}")
        rows[int(r["turn"])] = r
    table: Dict[int, float] = {}
    per_turn: Dict[str, Dict[str, Any]] = {}
    for t in sorted(rows):
        src = t + SHIFT if (t + SHIFT) in rows else t
        table[t] = float(rows[src][FIELD])
        per_turn[str(t)] = {
            "value": float(rows[src][FIELD]),
            "source_turn": int(src),
            "n": int(rows[src].get("n", 0) or 0),
            # 本回合自己的行：回合起点的中位数与局数（核对「回合末≈下回合起点」时用）
            "own_start_value": float(rows[t][FIELD]),
            "own_n": int(rows[t].get("n", 0) or 0),
        }
    rel = os.path.relpath(panel_path, ROOT) if panel_path else ""
    if rel.startswith(".."):
        rel = os.path.abspath(panel_path)
    meta: Dict[str, Any] = {
        "kind": "relative_world_init_table",
        "generator": "scripts/build_strength_init.py",
        "created_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "definition": DEFINITION,
        "field": FIELD,
        "shift_turns": SHIFT,
        "panel": {
            "path": rel,
            "sha256": _sha256(panel_path) if panel_path and os.path.isfile(panel_path) else None,
            "checkpoint": panel.get("checkpoint"),
            "games": panel.get("games"),
            "seed_base": panel.get("seed_base"),
            "policy_rng": panel.get("policy_rng"),
            "human_board_split": panel.get("human_board_split"),
            "human_board": {k: (panel.get("human_board") or {}).get(k)
                            for k in ("seats", "p", "sample", "fidelity")},
            "cap": panel.get("cap"),
            "ban_ids": panel.get("ban_ids"),
        },
        "caveats": [
            "回合 τ+1 的中位数只含活到 τ+1 的局（幸存者偏差），初值略高于全部局的回合末中位数",
            "高回合样本局数很少（见 per_turn.n），初值噪声大，由 update_table 在训练中覆盖",
            "这是旧封顶世界里量到的 learner 强度，只当起点用",
        ],
        "per_turn": per_turn,
        "seat_multipliers": list(DEFAULT_SEAT_MULTIPLIERS),
    }
    return table, meta


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _check(out: str, table: Dict[int, float], meta: Dict[str, Any]) -> int:
    """已有文件与重算结果逐项比对；返回进程退出码。"""
    if not os.path.isfile(out):
        print(f"[strength-init] 缺文件: {out}（先生成）", file=sys.stderr)
        return 1
    have_t, have_m = load_table(out)
    problems = []
    if have_t != table:
        diff = sorted(set(table) | set(have_t))
        bad = [t for t in diff if have_t.get(t) != table.get(t)]
        problems.append(f"turns 不同: {bad[:12]}（共 {len(bad)} 个回合）")
    for k in STABLE_META_KEYS:
        if have_m.get(k) != meta.get(k):
            problems.append(f"meta.{k} 不同")
    if problems:
        print(f"[strength-init] 不一致: {out}", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    print(f"[strength-init] OK：{out} 与面板重算结果一致（{len(table)} 个回合，"
          f"panel sha256 {str((meta.get('panel') or {}).get('sha256'))[:12]}…）")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="由评测面板生成相对对手世界的初始目标强度表")
    ap.add_argument("panel", help="面板 JSON（scripts/quality_monitor.py / eval_panel_sharded.py 的输出）")
    ap.add_argument("--out", default=DEFAULT_OUT, help=f"输出路径（默认 {DEFAULT_OUT}）")
    ap.add_argument("--check", action="store_true",
                    help="不写文件：用同一个面板重算并与 --out 已有文件比对")
    args = ap.parse_args(argv)

    panel_path = str(args.panel)
    if not os.path.isfile(panel_path):
        raise SystemExit(f"面板不存在: {panel_path}")
    with open(panel_path, "r", encoding="utf-8") as f:
        panel = json.load(f)
    table, meta = build_init(panel, panel_path=panel_path)
    out = os.path.abspath(str(args.out))
    if args.check:
        return _check(out, table, meta)
    save_table(out, table, meta)
    rel = os.path.relpath(out, ROOT)
    print(f"[strength-init] 写入 {rel}：{len(table)} 个回合（{min(table)}–{max(table)}），"
          f"来源 {meta['panel']['path']}")
    for t in (1, 4, 8, 10, 12, 15):
        if t in table:
            print(f"  t{t:<3d} {table[t]:>9.1f}   (面板 by_turn[{meta['per_turn'][str(t)]['source_turn']}], "
                  f"n={meta['per_turn'][str(t)]['n']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
