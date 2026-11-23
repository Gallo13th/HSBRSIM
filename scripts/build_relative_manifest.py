#!/usr/bin/env python3
"""由 ``data/baseline_sota.json`` 派生「相对对手世界」的训练清单 ``data/baseline_relative_world.json``。

派生规则是**机械的**：拿 SOTA 清单的 ``recipe.command``，按下面 :data:`DIFF` 列出的参数改、加、删，
其余 token 原样保留；环境变量去掉 legacy 封顶的三个变量（它们与目标强度模式互斥），其余不变。
所以这份清单与 SOTA 配方的差别就是 :data:`DIFF` 里那几行，一目了然，不用逐 token 对。

依据 ``docs/DECISIONS.md`` D-20261123-07（方向）与 D-20261124-05（本清单与 W1 的预注册）。
操作见 ``docs/TRAINING.md`` §1。

用法::

  python scripts/build_relative_manifest.py            # 写出清单（覆盖）
  python scripts/build_relative_manifest.py --check    # 用同一套规则重算，要求与已有文件逐项相等
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import Any, Dict, List, Optional, Sequence

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from scripts.baseline import parse_command, sha256_of  # noqa: E402

SOTA_MANIFEST = "data/baseline_sota.json"
OUT_MANIFEST = "data/baseline_relative_world.json"
CREATED = "2026-11-24"

#: 对 SOTA 命令的改动：``flag -> {"new": [值…], "why": 理由}``；``new=None`` 表示删掉这个参数。
#: 顺序即写进 ``diff_from_sota`` 的顺序；新增参数追加在命令末尾。
DIFF: Dict[str, Dict[str, Any]] = {
    # ── 预算：一个 stage = 100M decisions ─────────────────────────────────────────
    "--stop-at-decisions": {"new": ["100000000"], "why": "stage 预算 100M decisions（块级可覆盖）"},
    "--minutes": {"new": ["1440"], "why": "兜底时长 24 h：按 SOTA 的 2,732 decisions/s 约 10.2 h，留 2.3 倍余量"},
    "--iterations": {"new": ["20000"], "why": "iteration 上限抬高到不构成约束（100M 约 2,600 个 iteration）"},
    "--max-updates": {"new": ["2200"],
                      "why": "学习率按 iteration 线性退火到 lr_min_ratio（0.5）：设成计划的 iteration 数，"
                             "stage 末正好退到 1.5e-6；SOTA 的 20000 在 100M 里只退 6%。相对世界里每局约 240 个"
                             "决策（1M 冒烟实测 4.6 万/iteration），100M 约 2,170 个 iteration，取略小的 2200"},
    "--keep-snapshots": {"new": ["30"],
                         "why": "保留全部快照（每 100 个 iteration 一个），20M / 50M 的点要在训练后评测；"
                                "只影响落盘，不影响学习"},
    # ── 相对对手世界 ───────────────────────────────────────────────────────────
    "--human-board-split": {"new": ["train,calibration"],
                            "why": "训练只用 train / calibration 的盘面；evaluation 留给判定面板"},
    "--human-board-strength-table": {"new": ["data/relative_world_init_table.json"],
                                     "why": "目标强度模式（跑步机）：初值取 SOTA 面板的回合末强度中位数，"
                                            "之后每个 iteration 用 learner 自己的 batch 更新；与 legacy 封顶互斥"},
    "--human-board-strength-halflife": {"new": ["10"], "why": "表的指数滑动半衰期（iteration）"},
    "--human-board-strength-max-step": {"new": ["0.1"], "why": "单次更新的相对限幅 ±10%"},
    "--human-board-strength-min-games": {"new": ["50"], "why": "某回合样本局数不足时沿用旧值"},
    "--human-board-strength-pool-iters": {"new": ["4"],
                                           "why": "汇集最近 4 个 iteration 的局再取中位数（192 局/iteration 时"
                                                  "t17 单轮只有约 31 局）；PPO 的 iteration 大小不变"},
    "--human-board-strength-cold-start": {"new": ["4"],
                                          "why": "冷启动：前 4 次更新（窗口填满之前）样本足够的回合直接取训练 batch "
                                                 "的中位数。初值表来自评测面板（贪心策略、2 席 bot），SOTA 在训练世界里 "
                                                 "t12–t16 的回合末强度比它高 30%–50%，靠指数滑动要几十个 iteration 才追上"},
    "--human-board-seat-multipliers": {"new": ["0.7,0.9,1.1,1.3,1.5"],
                                       "why": "5 个人类席的目标强度倍率：2 弱 3 强，均值 1.1"},
    "--human-board-seat-mult-shuffle": {"new": ["1"],
                                        "why": "每个对局随机置换一次倍率的顺序：注入名单固定是座位 3–7，"
                                               "不置换就等于「座位 3 永远最弱、座位 7 永远最强」"},
    "--frozen-seats-use-checkpoint": {"new": ["0"],
                                      "why": "显式写出 as-trained 行为：2 席网络席位由 learner 当前权重驱动，"
                                             "且从第 2 个 iteration 起每回合只按 EndTurn（D-20261124-01）；"
                                             "W1 不改这一项"},
}

#: 从环境变量里去掉的（与目标强度模式互斥）。
ENV_REMOVE = ("HSBRSIM_HUMAN_BOARD_CAP_JSON", "HSBRSIM_HUMAN_BOARD_CAP_FACTOR",
              "HSBRSIM_HUMAN_BOARD_CAP_FLOOR")

#: 清单 ``files`` / ``inputs`` 里保留 SOTA 清单的哪些条目，以及新增的条目。
#: ``files`` 的键保持 ``sota_model``：launcher 用它当默认的起点权重（CK）。
KEEP_FILES = {"sota_model": ("sota_model", "起点权重（SOTA；stage 的默认 CK，也是冻结席位的默认 checkpoint）")}
KEEP_INPUTS = ("human_boards", "human_boards_eval_default", "cap_table", "sota_pool",
               "card_text_table", "engine_cards", "eval_v2_panel_520000", "eval_v2_panel_522560",
               "eval_v2_panel_525120", "eval_v2_ladder")
INPUT_ROLE_OVERRIDE = {
    "cap_table": "固定阶梯的参考表（目标 = level × 1.15 × p90[turn]）；只用于评测，训练不用",
}
NEW_INPUTS = {
    "strength_init_table": ("data/relative_world_init_table.json",
                            "跑步机的初始目标强度表（scripts/build_strength_init.py 生成）"),
}

_INT_RE = re.compile(r"^[+-]?\d+$")


def _typed(v: str) -> Any:
    """命令行里的一个值 → int / float / str（与 SOTA 清单 ``recipe.args`` 的写法一致；非有限数保持字符串）。"""
    if _INT_RE.match(v):
        return int(v)
    try:
        f = float(v)
    except ValueError:
        return v
    return f if f == f and abs(f) != float("inf") else v


def args_of(command: Sequence[str]) -> Dict[str, Any]:
    """命令 token → ``{参数名: 值}``（重复的参数后者覆盖前者，与 argparse 的行为一致）。"""
    out: Dict[str, Any] = {}
    for group in parse_command(list(command)[1:]):
        vals = group[1:]
        out[group[0][2:].replace("-", "_")] = _typed(vals[0]) if len(vals) == 1 else [_typed(x) for x in vals]
    return out


def file_entry(path: str, role: str) -> Dict[str, Any]:
    return {"path": path, "sha256": sha256_of(os.path.join(ROOT, path)),
            "bytes": os.path.getsize(os.path.join(ROOT, path)), "role": role}


def build(sota_path: str = SOTA_MANIFEST) -> Dict[str, Any]:
    sota = json.load(open(os.path.join(ROOT, sota_path), encoding="utf-8"))
    recipe = sota["recipe"]
    groups = parse_command(list(recipe["command"])[1:])

    removed: List[Dict[str, Any]] = []
    changed: List[Dict[str, Any]] = []
    new_groups: List[List[str]] = []
    for flag, spec in DIFF.items():
        old = next((list(g[1:]) for g in groups if g[0] == flag), None)
        if spec["new"] is None:
            if old is None:
                raise SystemExit(f"{flag} 不在 SOTA 命令里，无法删除")
            removed.append({"flag": flag, "old": old, "why": spec["why"]})
        elif old is None:
            new_groups.append([flag, *spec["new"]])
            changed.append({"flag": flag, "old": None, "new": list(spec["new"]), "why": spec["why"],
                            "kind": "added"})
        else:
            changed.append({"flag": flag, "old": old, "new": list(spec["new"]), "why": spec["why"],
                            "kind": "changed"})
    out_groups: List[List[str]] = []
    for g in groups:
        spec = DIFF.get(g[0])
        if spec is None:
            out_groups.append(list(g))
        elif spec["new"] is not None:
            out_groups.append([g[0], *spec["new"]])       # 删除的参数不输出
    out_groups += new_groups
    command = [recipe["command"][0], *[t for g in out_groups for t in g]]

    env = {k: dict(v) for k, v in recipe["env"].items() if k not in ENV_REMOVE}
    env_unset = list(recipe.get("env_unset") or [])
    env_unset += [k for k in ENV_REMOVE if k not in env_unset]
    cmd_args = args_of(command)
    if args_of(recipe["command"]).get("games") != cmd_args.get("games"):
        raise SystemExit("派生规则改动了 --games：相对对手世界不应改变 PPO 的 iteration 大小")

    files = {}
    for old_key, (new_key, role) in KEEP_FILES.items():
        e = dict(sota["files"][old_key])
        e["role"] = role
        files[new_key] = e
    inputs = {}
    for key in KEEP_INPUTS:
        e = dict(sota["inputs"][key])
        if key in INPUT_ROLE_OVERRIDE:
            e["role"] = INPUT_ROLE_OVERRIDE[key]
        inputs[key] = e
    for key, (path, role) in NEW_INPUTS.items():
        inputs[key] = file_entry(path, role)

    v2 = sota.get("eval_v2") or {}
    lad = (v2.get("ladder") or {})
    return {
        "schema": "hsbg.baseline.v1",
        "created": CREATED,
        "name": "relative_world",
        "summary": (
            "SOTA 配方 + 相对对手世界：训练时 5 个人类席的目标强度 = 倍率 × learner 近期的回合末强度中位数"
            "（跑步机），训练盘面只用 train,calibration；PPO 的优化器设置与 iteration 大小（192 局）不变；"
            "学习率在一个 stage 内线性退火到一半。一个 stage = 100M decisions，从 SOTA 权重以 fresh optimizer 起训"),
        "decision": "docs/DECISIONS.md D-20261123-07（方向）、D-20261124-05（本清单与 W1 的预注册）",
        "derived_from": {
            "path": sota_path,
            "rule": "recipe.command 按 diff_from_sota 逐项改动，其余 token 原样保留"
                    "（scripts/build_relative_manifest.py）",
            "diff_from_sota": {
                "removed": removed, "changed": changed,
                "env_removed": [{"name": k, "old": recipe["env"][k]["value"]}
                                for k in ENV_REMOVE if k in recipe["env"]]},
        },
        "files": files,
        "inputs": inputs,
        "recipe": {
            "source": f"由 {sota_path} 的 recipe.command 派生",
            "command": command,
            "args": cmd_args,
            "allowed_overrides": list(recipe["allowed_overrides"]),
            "fixed_note": "allowed_overrides 之外的参数不得改动；要改配方就新建一份 manifest 并在 DECISIONS.md 登记。",
            "env": env,
            "env_unset": env_unset,
            "entry_script": dict(recipe.get("entry_script") or {}),
            "block_defaults": {"stop_at_decisions": cmd_args["stop_at_decisions"],
                               "minutes": cmd_args["minutes"]},
        },
        "block_defaults_note": (
            "launcher（scripts/train_baseline.sh）在没有给 STOP_DECISIONS / MINUTES 时取 block_defaults；"
            "SOTA 清单没有这个字段，沿用脚本里的 10M / 1200"),
        "eval": {
            "protocol": "v2（docs/EVAL_PANELS.md §1；D-20261124-02）",
            "holdout_panel": {
                "script": "scripts/eval_panel_sharded.py",
                "args": ("--games 2560 --seed-base 520000 --shards 64 --human-board-split evaluation "
                         "--compare runs/eval_v2/d0_520000/panel.json"),
                "strength": "旧封顶语义（cap1.15，只缩不放）——与训练世界无关的固定尺子",
            },
            "ladder": {
                "script": "scripts/eval_ladder.py",
                "args": "--levels 0.5,1,2,4 --compare runs/eval_v2/d0_ladder/ladder.json",
                "reference": str(lad.get("reference") or ""),
            },
            "sota_reference": {"holdout": dict(v2.get("pooled") or {}),
                               "L50": lad.get("L50"), "L50_ci95": lad.get("L50_ci95")},
            "note": "训练里的名次在跑步机下按构造停在 4.5 附近，不能当进度；进度只看固定阶梯与留出集面板",
        },
        "known_issues": [
            {"id": "frozen-seats-are-mirrors",
             "decision": "docs/DECISIONS.md D-20261124-01",
             "summary": "本清单显式写 --frozen-seats-use-checkpoint 0：2 席网络席位的行为与 SOTA 训练时相同——"
                        "由 learner 当前权重驱动，且策略对象不 reset、回合动作计数跨局累加，从第 2 个 iteration "
                        "起每回合只按 EndTurn（等于两席空壳）。让网络席位真的下场打是另一项改动，尚未做"},
        ],
    }


def _report_diff(old: Any, new: Any, path: str, out: List[str]) -> None:
    """逐层列出两份 JSON 不同的键（最多下钻三层）。"""
    if isinstance(old, dict) and isinstance(new, dict) and path.count("/") <= 3:
        for k in sorted(set(old) | set(new)):
            if old.get(k) != new.get(k):
                _report_diff(old.get(k), new.get(k), f"{path}/{k}", out)
        return
    out.append(path)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="重算并与已有清单逐项比较，不写文件")
    ap.add_argument("--out", default=OUT_MANIFEST)
    a = ap.parse_args(argv)
    doc = build()
    out_path = os.path.join(ROOT, a.out)
    if a.check:
        if not os.path.isfile(out_path):
            print(f"[relative-manifest] 不存在: {a.out}", file=sys.stderr)
            return 1
        old = json.load(open(out_path, encoding="utf-8"))
        if old == doc:
            print(f"[relative-manifest] OK：{a.out} 与派生规则一致（{len(doc['recipe']['command'])} 个 token）")
            return 0
        bad: List[str] = []
        _report_diff(old, doc, "", bad)
        print(f"[relative-manifest] 与派生规则不一致：{a.out}", file=sys.stderr)
        for b in bad[:40]:
            print(f"  {b}", file=sys.stderr)
        return 1
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"[relative-manifest] 已写出 {a.out}（{len(doc['recipe']['command'])} 个 token；"
          f"改动 {len(doc['derived_from']['diff_from_sota']['changed'])} 项，"
          f"环境变量去掉 {len(ENV_REMOVE)} 项）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
