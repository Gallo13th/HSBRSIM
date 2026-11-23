#!/usr/bin/env python3
"""B15 一条命令跑完「盘点 → 候选/replay → 校验」的最小工具链（不训练）。

等价于依次执行::

    python scripts/b15_replay_inventory.py ...
    python scripts/b15_build_comp_replay.py ...
    python scripts/b15_replay_validate.py ...

只写 ``--out`` 目录；不覆写历史 runs/artifacts。

用法::

    python scripts/build_comp_replay_curriculum.py \
      --roots runs/b15_lowpressure_300m_v2 runs/b15_lowpressure_300m \
              artifacts/b15_curriculum data/real_library \
      --spec data/comp_bias_current_25.json \
      --out artifacts/b15_replay_v1 --strict-clean --no-synthetic
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _run(cmd, *, check=True):
    print("[pipeline] " + " ".join(cmd), flush=True)
    return subprocess.run(cmd, cwd=ROOT, check=check)


def main() -> int:
    ap = argparse.ArgumentParser(description="B15 comp replay 课程数据流水线")
    ap.add_argument("--roots", nargs="+", default=[
        "runs/b15_lowpressure_300m_v2", "runs/b15_lowpressure_300m",
        "artifacts/b15_curriculum", "data/real_library"])
    ap.add_argument("--spec", default="data/comp_bias_current_25.json")
    ap.add_argument("--out", required=True)
    ap.add_argument("--capture", nargs="*", default=[])
    ap.add_argument("--strict-clean", action="store_true")
    ap.add_argument("--no-synthetic", action="store_true")
    ap.add_argument("--skip-inventory", action="store_true",
                    help="复用 <out>/inventory.json")
    ap.add_argument("--skip-validate", action="store_true")
    ap.add_argument("--replay-engine", action="store_true",
                    help="校验阶段用当前 Rust 引擎重放带 state_json 的 step")
    ap.add_argument("--require-ready", action="store_true")
    ap.add_argument("--ban-trinkets", default="BG36_MagicItem_414")
    args = ap.parse_args()
    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)
    py = sys.executable
    inv_path = os.path.join(out, "inventory.json")
    if not args.skip_inventory:
        cmd = [py, "scripts/b15_replay_inventory.py",
               "--roots", *args.roots, "--out", inv_path,
               "--ban-trinkets", str(args.ban_trinkets)]
        r = _run(cmd, check=False)
        if r.returncode != 0:
            return r.returncode
    elif not os.path.isfile(inv_path):
        print(f"[pipeline][error] --skip-inventory 但 {inv_path} 不存在",
              file=sys.stderr)
        return 2
    cmd = [py, "scripts/b15_build_comp_replay.py",
           "--inventory", inv_path, "--spec", str(args.spec),
           "--out", out, "--ban-trinkets", str(args.ban_trinkets)]
    if args.strict_clean:
        cmd.append("--strict-clean")
    if args.no_synthetic:
        cmd.append("--no-synthetic")
    if args.capture:
        cmd += ["--capture", *args.capture]
    if args.require_ready:
        cmd.append("--require-ready")
    r = _run(cmd, check=False)
    if r.returncode != 0:
        return r.returncode
    if not args.skip_validate:
        cmd = [py, "scripts/b15_replay_validate.py",
               "--manifest", os.path.join(out, "manifest.json"),
               "--out", os.path.join(out, "validate.json"),
               "--require-ban", str(args.ban_trinkets),
               "--allow-empty"]
        if args.strict_clean:
            cmd.append("--require-clean")
        if args.replay_engine:
            cmd.append("--replay-engine")
        r = _run(cmd, check=False)
        if r.returncode != 0:
            return r.returncode
    print(f"[pipeline] done -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
