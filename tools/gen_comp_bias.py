#!/usr/bin/env python3
"""把 `data/comp_exec.json`（31 套阵容的人工可执行规格）编译成训练期偏置用的
`data/comp_bias.json`。

## 为什么需要这一层

`hsbg/az/train/comp_plan_bias.py` 在采集/训练时按**卡编码**判断"这张卡属于哪套阵容、
该不该留/买/卖"。人工规格里的卡名必须一次性编译成：
- 卡编码（**cid + 1**，与观测 cards 数组、`data/comp_cards.json`、`comp_buy.py`
  的 `card_id + 1` 约定一致）；
- 角色（keep / buy / econ / amp）与所属阵容；
- 机制标签（亡语 / 战吼 / 回合结束 / 磁力 / 进击 / 酒馆法术，从 `text_zh` 关键词检测）；
- 每套阵容的循环（购买件、保留件、阶段窗口）与不可用卡说明。

## 输入 / 输出

- 输入：`data/comp_exec.json`（唯一规格来源；31 套）。
  `grade`（S/A/B 分级）不在 comp_exec 里，按 id 从 `data/comp_plans.json` 读取
  （该文件是 HSBG.md 的逐条形式化，31 套齐全）；缺失时写 null。
- 卡池：`hsbg_engine.catalog_json()`；只接受 `in_pool=True` 的卡。
  - `keep` / `econ` / `amplifiers` 只收 `kind='minion'`；
  - `loops[].buy` 允许 `kind in ('minion', 'tavern_spell')`（酒馆法术可买可施放）。
  - 解析不到的卡名（含"名字在 catalog 里但 kind 不允许"）进 `unresolved`，
    不伪造、不写进 codes。
- 输出：`data/comp_bias.json`，确定性渲染：
  `json.dumps(sort_keys=True, indent=1, ensure_ascii=False)` + 末尾换行，
  重复运行字节一致。

## 用法

    PYTHONPATH=rust/python:. /opt/conda/bin/python tools/gen_comp_bias.py \
        --write data/comp_bias.json
    # 幂等校验：产物与当前输入不一致 → 返回非 0（过期/缺失）
    PYTHONPATH=rust/python:. /opt/conda/bin/python tools/gen_comp_bias.py --check
    # 输入路径可配
    ... tools/gen_comp_bias.py --json data/comp_exec.json --write /tmp/x.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (os.path.join(ROOT, "rust", "python"), ROOT):
    if _p and _p not in sys.path:
        sys.path.insert(0, _p)

import hsbg_engine as E  # noqa: E402

DEFAULT_SRC = os.path.join(ROOT, "data", "comp_exec.json")
DEFAULT_OUT = os.path.join(ROOT, "data", "comp_bias.json")
DEFAULT_PLANS = os.path.join(ROOT, "data", "comp_plans.json")

#: 机制关键词（检测顺序即输出顺序；与 scripts/check_comp_exec.py 的 MECHANICS 一致）
MECH_KEYWORDS: Tuple[str, ...] = ("亡语", "战吼", "回合结束", "磁力", "进击", "酒馆法术")
#: 三张乘算放大器 → 其放大的受益机制（从 text_zh 检测，检测不到时用预期值兜底）
AMP_EXPECTED: Tuple[Tuple[str, str], ...] = (
    ("提图斯·瑞文戴尔", "亡语"),
    ("达卡莱附魔师", "回合结束"),
    ("布莱恩·铜须", "战吼"),
)
#: 角色固定顺序（与 schema 样例一致，确定性）
ROLE_ORDER: Tuple[str, ...] = ("keep", "buy", "econ", "amp")
#: 允许的 kind 集合
MINION_KINDS: Tuple[str, ...] = ("minion",)
LOOP_BUY_KINDS: Tuple[str, ...] = ("minion", "tavern_spell")
#: 顶层阵容数（data/comp_exec.json 约定 31 套）
N_COMPS = 31


# --------------------------------------------------------------------------- #
# catalog
# --------------------------------------------------------------------------- #
def load_catalog() -> List[dict]:
    """引擎 catalog（cid 0 基；卡编码 = cid + 1）。"""
    return json.loads(E.catalog_json())


def name_index(catalog: Sequence[dict]) -> Dict[str, List[dict]]:
    """name_zh → catalog 条目列表（含不可用/重复项，解析时再过滤）。"""
    idx: Dict[str, List[dict]] = {}
    for card in catalog:
        nm = (card.get("name_zh") or "").strip()
        if nm:
            idx.setdefault(nm, []).append(card)
    return idx


def mech_of(card: dict) -> List[str]:
    """从 text_zh 关键词检测机制标签（固定顺序、去重）。"""
    text = card.get("text_zh") or ""
    return [kw for kw in MECH_KEYWORDS if kw in text]


def _resolve(idx: Dict[str, List[dict]], name: str,
             kinds: Sequence[str]) -> Tuple[Optional[dict], str]:
    """卡名 → 卡池内的 catalog 条目。

    只接受 ``in_pool=True`` 且 ``kind`` 在 ``kinds`` 内的条目；多个候选时取
    cid 最小者（确定性），并在 reason 里说明。返回 (card|None, reason)。
    """
    cands = [c for c in (idx.get(name) or [])
             if c.get("in_pool") and c.get("kind") in kinds]
    if not cands:
        # 给出人可读的未解析原因（只用于打印，不写进 JSON）
        allc = idx.get(name) or []
        pool = [c for c in allc if c.get("in_pool")]
        if not allc:
            return None, "catalog 无此 name_zh"
        if not pool:
            return None, "catalog 有该名但 in_pool=False"
        return None, "kind=%s 不在允许集合 %s" % (
            "/".join(sorted({str(c.get("kind")) for c in pool})), "/".join(kinds))
    cands.sort(key=lambda c: int(c["cid"]))
    reason = ""
    if len(cands) > 1:  # pragma: no cover - 当前卡池内同名的 in_pool 卡唯一
        reason = "同名 in_pool 候选 %d 个，取 cid 最小" % len(cands)
    return cands[0], reason


# --------------------------------------------------------------------------- #
# grade（comp_exec 无分级，从 comp_plans.json 按 id 补充）
# --------------------------------------------------------------------------- #
def load_grades(path: str) -> Dict[str, Any]:
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            plans = json.load(f)
    except (OSError, ValueError):
        return {}
    rows = plans.get("plans") if isinstance(plans, dict) else plans
    out: Dict[str, Any] = {}
    for row in rows or []:
        if isinstance(row, dict) and row.get("id") is not None:
            out[str(row["id"])] = row.get("grade")
    return out


# --------------------------------------------------------------------------- #
# 编译
# --------------------------------------------------------------------------- #
class Compiler:
    def __init__(self, catalog: Sequence[dict]) -> None:
        self.catalog = list(catalog)
        self.idx = name_index(self.catalog)
        self.by_code: Dict[int, dict] = {int(c["cid"]) + 1: c for c in self.catalog}
        self.cards: Dict[int, dict] = {}
        self.unresolved: List[dict] = []
        self.notes: List[str] = []

    # -- 单张卡 -------------------------------------------------------------
    def add_card(self, card: dict, role: str, comp_id: str) -> int:
        """把解析后的卡登记进 cards 表（code = cid + 1），返回 code。"""
        code = int(card["cid"]) + 1
        entry = self.cards.get(code)
        if entry is None:
            entry = {
                "name": card.get("name_zh") or "",
                "id": card.get("id") or "",
                "kind": card.get("kind") or "",
                "tier": card.get("tier"),
                "races": list(card.get("races") or []),
                "mech": mech_of(card),
                "roles": [],
                "comps": [],
            }
            self.cards[code] = entry
        if role not in entry["roles"]:
            entry["roles"].append(role)
        if comp_id not in entry["comps"]:
            entry["comps"].append(comp_id)
        return code

    def resolve_list(self, names: Optional[Iterable[str]], kinds: Sequence[str],
                     comp_id: str, field: str) -> List[int]:
        """卡名列表 → 排序去重的 code 列表；解析失败进 unresolved。"""
        codes: List[int] = []
        for raw in names or []:
            name = str(raw)
            card, why = _resolve(self.idx, name, kinds)
            if card is None:
                self.unresolved.append({"comp": comp_id, "field": field, "name": name})
                self.notes.append("未解析 %s/%s %s（%s）" % (comp_id, field, name, why))
                continue
            if why:
                self.notes.append("%s/%s %s（%s）" % (comp_id, field, name, why))
            codes.append(self.add_card(card, _role_of(field), comp_id))
        return sorted(set(codes))

    # -- 一套阵容 -----------------------------------------------------------
    def build_comp(self, raw: dict, grade: Any) -> dict:
        comp_id = str(raw["id"])
        loops = []
        keep_all: set = set()
        for loop in raw.get("loops") or []:
            buy = self.resolve_list(loop.get("buy"), LOOP_BUY_KINDS, comp_id, "loops.buy")
            keep = self.resolve_list(loop.get("keep"), MINION_KINDS, comp_id, "loops.keep")
            keep_all.update(keep)
            phase = [int(x) for x in (loop.get("phase") or [0, 0])]
            if len(phase) != 2:  # pragma: no cover - comp_exec 已自检
                raise ValueError("套号 %s：loop.phase 必须是 [a,b]，实际 %r"
                                 % (comp_id, loop.get("phase")))
            loops.append({
                "name": str(loop.get("name") or ""),
                "phase": phase,
                "buy": buy,
                "keep": keep,
                "play_then_sell": bool(loop.get("play_then_sell")),
            })
        beneficiary = raw.get("beneficiary") or {}
        start_window = raw.get("start_window")
        if start_window is not None:
            start_window = {
                "deadline_turn": int(start_window["deadline_turn"]),
                "why": str(start_window.get("why") or ""),
            }
        unavailable = [{"name": str(u.get("name") or ""),
                        "reason": str(u.get("reason") or "")}
                       for u in (raw.get("unavailable") or [])]
        return {
            "name": str(raw.get("name") or ""),
            "grade": grade,
            "beneficiary": {
                "kind": str(beneficiary.get("kind") or ""),
                "value": beneficiary.get("value"),
                "min_count": int(beneficiary.get("min_count") or 1),
            },
            "keep": sorted(keep_all),
            "econ": self.resolve_list(raw.get("econ"), MINION_KINDS, comp_id, "econ"),
            "amplifiers": self.resolve_list(raw.get("amplifiers"), MINION_KINDS,
                                            comp_id, "amplifiers"),
            "loops": loops,
            "start_window": start_window,
            "keep_max_slots": int(raw.get("keep_max_slots") or 7),
            "unavailable": unavailable,
        }

    # -- amp_mech -----------------------------------------------------------
    def build_amp_mech(self) -> Dict[str, Optional[str]]:
        out: Dict[str, Optional[str]] = {}
        for name, expected in AMP_EXPECTED:
            card, why = _resolve(self.idx, name, MINION_KINDS)
            detected = None
            if card is not None:
                hits = mech_of(card)
                detected = hits[0] if hits else None
                # 只需登记放大器本身（roles 由阵容字段决定；这里不额外加 amp 角色）
            if detected is None:
                detected = expected
            elif detected != expected:  # pragma: no cover - 当前卡池文本一致
                self.notes.append("amp_mech %s 文本检测=%s，预期=%s，以文本为准"
                                  % (name, detected, expected))
            if why:
                self.notes.append("amp_mech %s（%s）" % (name, why))
            out[name] = detected
        return out

    # -- 全部 ---------------------------------------------------------------
    def build(self, raw_comps: Sequence[dict], grades: Dict[str, Any]) -> dict:
        if not isinstance(raw_comps, list) or len(raw_comps) != N_COMPS:
            raise ValueError("期望 %d 套阵容，实际 %r"
                             % (N_COMPS, len(raw_comps) if isinstance(raw_comps, list)
                                else type(raw_comps).__name__))
        ids = [str(c.get("id")) for c in raw_comps]
        if len(set(ids)) != len(ids):
            raise ValueError("阵容 id 重复：%r" % ids)
        comps: Dict[str, dict] = {}
        for raw in raw_comps:
            comp_id = str(raw["id"])
            comps[comp_id] = self.build_comp(raw, grades.get(comp_id))
        amp_mech = self.build_amp_mech()
        # cards：键按 code 升序，roles/comps 规范化排序；保证确定性
        cards_out: Dict[str, dict] = {}
        for code in sorted(self.cards):
            entry = self.cards[code]
            entry["roles"] = [r for r in ROLE_ORDER if r in entry["roles"]]
            entry["comps"] = sorted(entry["comps"])
            cards_out[str(code)] = entry
        comps_out = {cid: comps[cid] for cid in comps}  # 保持 comp_exec 顺序
        return {
            "source": "data/comp_exec.json（31 套阵容人工可执行规格）",
            "version": 1,
            "amp_mech": amp_mech,
            "cards": cards_out,
            "comps": comps_out,
            "unresolved": self.unresolved,
        }


def _role_of(field: str) -> str:
    if field == "loops.buy":
        return "buy"
    if field == "loops.keep":
        return "keep"
    if field == "econ":
        return "econ"
    if field == "amplifiers":
        return "amp"
    raise ValueError("未知字段 %r" % field)  # pragma: no cover


def build_spec(src_path: str = DEFAULT_SRC, plans_path: str = DEFAULT_PLANS) -> dict:
    """读入 comp_exec.json → 返回 comp_bias 的 dict（纯函数式，无副作用）。"""
    with open(src_path, encoding="utf-8") as f:
        raw_comps = json.load(f)
    catalog = load_catalog()
    compiler = Compiler(catalog)
    spec = compiler.build(raw_comps, load_grades(plans_path))
    # 把编译期提示挂在函数对象上，供 main 打印（不污染 JSON）
    build_spec.last_notes = list(compiler.notes)  # type: ignore[attr-defined]
    return spec


def render(spec: dict) -> str:
    """确定性渲染：sort_keys + indent=1 + ensure_ascii=False + 末尾换行。"""
    return json.dumps(spec, sort_keys=True, indent=1, ensure_ascii=False) + "\n"


def summarize(spec: dict) -> List[str]:
    comps = spec.get("comps") or {}
    cards = spec.get("cards") or {}
    unresolved = spec.get("unresolved") or []
    role_count = {r: 0 for r in ROLE_ORDER}
    kind_count: Dict[str, int] = {}
    for entry in cards.values():
        kind_count[entry.get("kind", "")] = kind_count.get(entry.get("kind", ""), 0) + 1
        for role in entry.get("roles") or []:
            role_count[role] = role_count.get(role, 0) + 1
    lines = [
        "[comp_bias] 阵容 %d 套；卡 %d 张（%s）；角色计数 %s"
        % (len(comps), len(cards),
           "，".join("%s=%d" % (k, v) for k, v in sorted(kind_count.items())),
           "，".join("%s=%d" % (r, role_count.get(r, 0)) for r in ROLE_ORDER)),
        "[comp_bias] 循环 %d 个；unresolved %d 条%s"
        % (sum(len(c.get("loops") or []) for c in comps.values()), len(unresolved),
           ("：" + "，".join("%s/%s/%s" % (u["comp"], u["field"], u["name"])
                            for u in unresolved)) if unresolved else ""),
    ]
    return lines


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="把 data/comp_exec.json 编译成 data/comp_bias.json（确定性）")
    ap.add_argument("--json", default=DEFAULT_SRC, metavar="SRC",
                    help="输入 comp_exec.json 路径（默认 %s）" % DEFAULT_SRC)
    ap.add_argument("--plans", default=DEFAULT_PLANS, metavar="PLANS",
                    help="comp_plans.json 路径（grade 来源，默认 %s）" % DEFAULT_PLANS)
    ap.add_argument("--write", nargs="?", const=DEFAULT_OUT, default=None, metavar="OUT",
                    help="写出产物（省略路径时写 %s）" % DEFAULT_OUT)
    ap.add_argument("--check", nargs="?", const=DEFAULT_OUT, default=None, metavar="OUT",
                    help="幂等校验：产物与当前输入不一致/缺失时返回非 0（省略路径时查 %s）"
                         % DEFAULT_OUT)
    return ap.parse_args(argv)


def _read_bytes(path: str) -> Optional[bytes]:
    try:
        with open(path, "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parse_args(argv)
    try:
        spec = build_spec(args.json, args.plans)
    except (OSError, ValueError, KeyError) as exc:
        print("[comp_bias] 构建失败：%s" % exc, file=sys.stderr)
        return 2

    for line in summarize(spec):
        print(line)
    for note in getattr(build_spec, "last_notes", []) or []:
        print("[comp_bias] 注意：%s" % note)

    payload = render(spec).encode("utf-8")
    do_write = args.write is not None
    do_check = args.check is not None
    if not do_write and not do_check:  # 裸调用 = 写默认产物
        args.write = DEFAULT_OUT
        do_write = True

    if do_write:
        out = args.write or DEFAULT_OUT
        parent = os.path.dirname(os.path.abspath(out))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(out, "wb") as f:
            f.write(payload)
        print("[comp_bias] 写出 %s（%d 字节）" % (out, len(payload)))

    rc = 0
    if do_check:
        out = args.check or DEFAULT_OUT
        current = _read_bytes(out)
        if current is None:
            print("[comp_bias] --check 失败：%s 不存在（请先 --write）" % out,
                  file=sys.stderr)
            rc = 1
        elif current != payload:
            print("[comp_bias] --check 失败：%s 已过期（当前 %d 字节，期望 %d 字节；"
                  "请重新 --write）" % (out, len(current), len(payload)), file=sys.stderr)
            rc = 1
        else:
            print("[comp_bias] --check OK：%s 与当前输入逐字节一致（%d 字节）"
                  % (out, len(payload)))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
