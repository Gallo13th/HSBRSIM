#!/usr/bin/env python3
"""训练基线的渲染与校验：唯一数据源是基线清单（默认 ``data/baseline_sota.json``）。

基线 = SOTA 权重 + 产生它的那条完整命令 + 训练期环境变量 + 评测口径。
命令逐字取自 SOTA run 的 ``BLOCK_INFO.txt``，本脚本只负责：

- ``render``：按清单里的命令生成下一块的命令，只允许改写 ``allowed_overrides`` 里的参数；
- ``check``：校验清单里各文件的 sha256，并确认渲染结果与清单命令只差允许的参数；
- ``env``：输出训练期环境变量（launcher 直接 source 这份输出）。

另有一份清单时用 ``--manifest`` 指定，规则相同（2026-11-28 起仓库里只有 SOTA 这一份：试跑臂的派生清单已删，
见 ``docs/DECISIONS.md``）。

用法::

    python scripts/baseline.py check                 # 哈希 + 命令一致性
    python scripts/baseline.py check --no-hashes     # 只查命令一致性
    python scripts/baseline.py check --manifest <另一份清单.json>
    python scripts/baseline.py render --json --out runs/x --seed 99993
    python scripts/baseline.py env
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from typing import Dict, List, Optional, Sequence

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_MANIFEST = os.path.join(ROOT, "data", "baseline_sota.json")

#: render/check 的命令行选项（argparse dest）-> 基线命令里的参数名
ARG_TO_FLAG = {
    "checkpoint": "--checkpoint",
    "trainer_state": "--trainer-state",
    "frozen_opponent": "--frozen-opponent",
    "out": "--out",
    "seed": "--seed",
    "stop_decisions": "--stop-at-decisions",
    "minutes": "--minutes",
    "device": "--device",
    "gpus": "--gpus",
    "processes": "--processes",
    "threads": "--threads",
    "eval_device": "--eval-device",
}


def load_manifest(path: Optional[str] = None) -> dict:
    with open(path or DEFAULT_MANIFEST, encoding="utf-8") as f:
        m = json.load(f)
    if m.get("schema") != "hsbg.baseline.v1":
        raise SystemExit(f"未知的 manifest schema: {m.get('schema')!r}")
    return m


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_command(tokens: Sequence[str]) -> List[List[str]]:
    """把命令 token 切成 ``[[flag, value, ...], ...]``。

    以 ``--`` 开头的 token 开启一个新参数，其后的非 ``--`` token 都是它的值
    （空字符串也是值，例如 fresh optimizer 时的 ``--trainer-state ""``）。
    """
    out: List[List[str]] = []
    for tok in tokens:
        if tok.startswith("--"):
            out.append([tok])
        elif out:
            out[-1].append(tok)
        else:
            raise ValueError(f"命令以裸值开头: {tok!r}")
    return out


ENTRY = "scripts/train_entity_sync.py"


def render(manifest: dict, overrides: Dict[str, str]) -> List[str]:
    """返回完整命令 token：``[入口脚本, --flag, value, ...]``（不含解释器路径）。"""
    allowed = set(manifest["recipe"]["allowed_overrides"])
    bad = sorted(set(overrides) - allowed)
    if bad:
        raise SystemExit(f"这些参数不在基线的 allowed_overrides 里: {bad}")
    base = manifest["recipe"]["command"]
    if base[0] != ENTRY:
        raise SystemExit(f"清单命令的入口不是 {ENTRY}: {base[0]!r}")
    cmd: List[str] = [ENTRY]
    for group in parse_command(base[1:]):
        flag = group[0]
        if flag in overrides:
            cmd += [flag, overrides[flag]]
        else:
            cmd += group
    return cmd


def diff_flags(a: Sequence[str], b: Sequence[str]) -> List[str]:
    """返回两条命令里取值不同的参数名（两条命令都以入口脚本路径开头）。"""
    da = {g[0]: tuple(g[1:]) for g in parse_command(a[1:])}
    db = {g[0]: tuple(g[1:]) for g in parse_command(b[1:])}
    return sorted(k for k in set(da) | set(db) if da.get(k) != db.get(k))


def check(manifest: dict, overrides: Dict[str, str], hashes: bool = True) -> List[str]:
    """返回问题列表；空列表表示通过。"""
    problems: List[str] = []
    base = manifest["recipe"]["command"]
    # 1) 不带覆盖时，渲染结果必须与清单逐 token 相同
    if render(manifest, {}) != list(base):
        problems.append("render({}) 与 manifest 的 command 不一致")
    # 2) 带覆盖时，只允许 allowed_overrides 里的参数不同
    changed = diff_flags(base, render(manifest, overrides))
    outside = sorted(set(changed) - set(manifest["recipe"]["allowed_overrides"]))
    if outside:
        problems.append(f"覆盖影响到了基线参数: {outside}")
    # 3) 文件哈希
    if hashes:
        for section in ("files", "inputs"):
            for name, ent in manifest[section].items():
                path = os.path.join(ROOT, ent["path"])
                if not os.path.exists(path):
                    problems.append(f"{section}.{name}: 文件不存在: {ent['path']}")
                elif sha256_of(path) != ent["sha256"]:
                    problems.append(f"{section}.{name}: sha256 不符: {ent['path']}")
    return problems


def env_lines(manifest: dict) -> List[str]:
    env = manifest["recipe"]["env"]
    return [f"{k}={env[k]['value']}" for k in sorted(env)]


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("render", "check", "env"):
        s = sub.add_parser(name)
        s.add_argument("--manifest", default=None, help="默认 data/baseline_sota.json")
        if name == "env":
            continue
        s.add_argument("--json", action="store_true", help="render：输出 JSON 数组")
        s.add_argument("--no-hashes", action="store_true", help="check：跳过 sha256 校验")
        s.add_argument("--out", default=None)
        s.add_argument("--seed", default=None)
        s.add_argument("--stop-decisions", default=None)
        s.add_argument("--minutes", default=None)
        s.add_argument("--checkpoint", default=None)
        s.add_argument("--trainer-state", default=None, help="路径；传空字符串表示 fresh optimizer")
        s.add_argument("--frozen-opponent", default=None)
        s.add_argument("--device", default=None)
        s.add_argument("--gpus", default=None)
        s.add_argument("--processes", default=None)
        s.add_argument("--threads", default=None)
        s.add_argument("--eval-device", default=None)
    a = ap.parse_args(argv)
    m = load_manifest(a.manifest)
    if a.cmd == "env":
        for line in env_lines(m):
            print(line)
        return 0
    overrides = {ARG_TO_FLAG[k]: v for k, v in vars(a).items() if k in ARG_TO_FLAG and v is not None}
    cmd = render(m, overrides)
    if a.cmd == "render":
        if a.json:
            print(json.dumps(cmd, ensure_ascii=False))
        else:
            import shlex
            print("python " + " ".join(shlex.quote(t) for t in cmd))
        return 0
    problems = check(m, overrides, hashes=not a.no_hashes)
    for p in problems:
        print("[baseline][FAIL] " + p)
    if not problems:
        shown = a.manifest or os.path.relpath(DEFAULT_MANIFEST, ROOT)
        print(f"[baseline] OK：命令与 {shown} 一致"
              + ("，文件哈希全部相符" if not a.no_hashes else "（未校验哈希）"))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
