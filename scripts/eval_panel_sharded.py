#!/usr/bin/env python3
"""分片评测面板：把 ``[seed_base, seed_base + games)`` 切成 K 段互不相交的 seed，起 K 个
``quality_monitor.py`` 子进程，全部结束后读回逐局行、按 seed 排序、调用 ``aggregate``，
写出与单进程**同构**的面板 JSON（docs/RL_FORMALIZATION.md §17 S0）。

为什么可以分片：``--policy-rng per_game`` 下每局的策略采样 RNG、人类盘面 RNG、引擎 RNG 都只由
该局的 seed 决定，单局结果与它在哪个进程、按什么顺序跑无关。``legacy``（整进程一条流）分片后
与单进程**不同构**，所以这里默认拒绝（``--policy-rng legacy`` 只在 ``--shards 1`` 时允许）。

用法::

  python scripts/eval_panel_sharded.py --checkpoint runs/x/model.pt \\
      --games 2560 --seed-base 520000 --shards 64 --devices cuda:0,cuda:1,cuda:2,cuda:3 \\
      --out-dir runs/eval_v2/x_520000 --compare runs/eval_v2/d0_520000/panel.json

``--preset holdout``（默认）：透传参数里没有 ``--human-boards`` 时补上留出集判定面板的标准对手参数
（:data:`HOLDOUT_ARGS`：5 席人类盘面 full p75 p0.9、ban 饰品、无搜索），并用评测盘面
（``--human-board-split evaluation``）。要完全自己给对手参数就加 ``--preset none``。

- 本脚本自己的参数之外，其余参数**原样透传**给 ``quality_monitor.py``
  （``--games`` / ``--seed-base`` / ``--out`` / ``--save-rows`` / ``--device`` 由本脚本管理）；
- 环境变量：先清掉继承的 ``HSBG_*`` / ``HSBRSIM_*``，再用 ``scripts/baseline.py env`` 的白名单；
  ``--cap none`` 在此基础上去掉 ``HSBRSIM_HUMAN_BOARD_CAP_*``（库内标准面板 / 目标强度模式用）；
- GPU：``--devices`` 轮流分配（第 i 个分片用第 ``i % len(devices)`` 块）；
- 产出（``--out-dir`` 下，``<tag>`` 默认 ``panel``）：
  ``<tag>.json``（合并面板 = 单进程完整输出 + ``shards`` + 可选 ``compare``）、
  ``<tag>.rows.jsonl``（按 seed 排序的逐局行）、``<tag>.env.json``（sidecar：命令、环境变量、
  分片、权重与代码哈希、引擎二进制哈希）、``<tag>.compare.json``、
  ``shards/shard_XX.{json,rows.jsonl,log}``（每个分片的完整输出与 stdout/stderr，失败可定位）。

``--compare REF.json``：按 seed 配对（要求 ``seed_base`` 相同且区间重叠），计算
Δrank = 候选 − 参照 的均值、标准差、bootstrap（默认 10,000 次，不低于 10,000）95% 双侧区间与
95% 单侧上界；同时报告 top4 / win / survive12 的配对差。预注册判定
（RL_FORMALIZATION §17 S0）：配对局数 ≥ ``--min-games``、Δrank 的 95% 单侧上界 < 0 且点估计
≤ ``--max-point`` 才算「通过」；配对局数不够写「样本不足」。
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import math
import os
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

QM = os.path.join("scripts", "quality_monitor.py")

#: 本脚本管理、不允许透传的 quality_monitor 参数
_MANAGED = ("--games", "--seed-base", "--out", "--save-rows")

#: 目标强度模式的参数（与 legacy 封顶互斥）
_STRENGTH_FLAGS = ("--human-board-strength-table", "--human-board-level")

#: bootstrap 次数下限（S0 预注册规则：≥ 10,000）
MIN_BOOTSTRAP = 10000

#: 留出集判定面板的标准对手参数（docs/EVAL_PANELS.md §1；与 SOTA 的 D0 面板、eval_sota_panel.sh 相同）。
#: ``--preset holdout``（默认）在透传参数里没有 ``--human-boards`` 时补上它们。
HOLDOUT_ARGS: Tuple[str, ...] = (
    "--human-boards", "data/real_library/library_real_quasi_full.jsonl",
    "--human-board-seats", "5", "--human-board-p", "0.9",
    "--human-board-fidelity", "full", "--human-board-sample", "p75",
    "--human-board-set-tier", "1", "--move-guard", "0", "--infer-search", "0")

#: 「预注册判定」只对这个口径生效：面板口径（:func:`panel_signature`）里这些项必须等于这些值，
#: 否则配对差照常报告，但不给出「通过 / 不通过」。
HOLDOUT_REQUIRED: Dict[str, Any] = {
    "human_board_on": True, "human_board_split": ["evaluation"], "cap_on": True,
    "strength_mode": "none", "policy_rng": "per_game", "search_enabled": False}

#: 代码来源哈希要记录的文件（评测结果依赖它们）
_CODE_FILES = (
    "scripts/quality_monitor.py", "scripts/eval_panel_sharded.py",
    "hsbg/az/train/human_board_pool.py", "hsbg/az/train/human_obs_full.py",
    "scripts/baseline.py",
)


# ────────────────────────── 工具 ──────────────────────────


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _file_sha(path: str) -> Optional[str]:
    return sha256_of(path) if path and os.path.isfile(path) else None


def shard_ranges(seed_base: int, games: int, k: int) -> List[Tuple[int, int]]:
    """把 ``[seed_base, seed_base + games)`` 切成 K 段**互不相交的连续区间**。

    返回 ``[(该分片的 seed_base, 局数), ...]``；前面的分片多拿一局（局数不能整除时）。
    """
    games = int(games)
    k = max(1, int(k))
    if games <= 0:
        raise SystemExit(f"--games 必须为正: {games}")
    k = min(k, games)
    base, extra = divmod(games, k)
    out: List[Tuple[int, int]] = []
    s = int(seed_base)
    for i in range(k):
        n = base + (1 if i < extra else 0)
        out.append((s, n))
        s += n
    return out


def _git_head() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
                              text=True, timeout=20).stdout.strip()
    except BaseException:  # noqa: BLE001
        return ""


# ────────────────────────── 环境变量 ──────────────────────────


def child_env(*, manifest: str, cap: str, engine_dir: str,
              threads: Optional[int]) -> Tuple[Dict[str, str], Dict[str, str]]:
    """子进程环境：清掉继承的 ``HSBG_*`` / ``HSBRSIM_*``，套 baseline 白名单。

    返回 ``(env, 白名单 dict)``。``cap="none"`` 时从白名单里去掉 ``HSBRSIM_HUMAN_BOARD_CAP_*``
    （目标强度模式必须用它：与 legacy 封顶互斥）。
    """
    from scripts import baseline
    env = {k: v for k, v in os.environ.items()
           if not (k.startswith("HSBG_") or k.startswith("HSBRSIM_"))}
    env.pop("CUDA_VISIBLE_DEVICES", None)     # --devices 用绝对卡号，与 eval_sota_panel.sh 一致
    white: Dict[str, str] = {}
    for line in baseline.env_lines(baseline.load_manifest(manifest)):
        k, _, v = str(line).partition("=")
        white[k] = v
    if cap == "none":
        white = {k: v for k, v in white.items()
                 if not k.startswith("HSBRSIM_HUMAN_BOARD_CAP_")}
    env.update(white)
    parts = [engine_dir if engine_dir else os.path.join(ROOT, "rust", "python"), ROOT]
    old = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(parts + ([old] if old else []))
    if threads:
        env["OMP_NUM_THREADS"] = str(int(threads))
        env["MKL_NUM_THREADS"] = str(int(threads))
    return env, white


# ────────────────────────── 分片执行 ──────────────────────────


def _tail(path: str, n: int = 40) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError as exc:
        return f"(读不到日志 {path}: {exc})"
    return "\n".join(lines[-n:])


def run_shards(a, passthrough: Sequence[str], env: Dict[str, str],
               engine_core: str = "") -> Dict[str, Any]:
    """起 K 个 quality_monitor 子进程并等待；返回合并所需的信息（失败时抛 SystemExit）。

    ``engine_core``：引擎二进制（``_core.abi3.so``）的路径；给了就在开跑前后各算一次 sha256，
    评测期间被替换（另一个进程重建了引擎）时报错，不让混着两个引擎的面板流出去。
    """
    ranges = shard_ranges(int(a.seed_base), int(a.games), int(a.shards))
    devices = [d.strip() for d in str(a.devices or "").split(",") if d.strip()]
    if not devices and a.device:
        devices = [str(a.device)]
    shard_dir = os.path.join(a.out_dir, "shards")
    os.makedirs(shard_dir, exist_ok=True)
    engine_begin = _file_sha(engine_core) if engine_core else None
    procs = []
    t0 = time.time()
    started = time.strftime("%Y-%m-%d %H:%M:%S")
    print(f"[sharded] {started} 启动 {len(ranges)} 个分片：games={a.games} "
          f"seed_base={a.seed_base} devices={devices or ['默认']} "
          f"policy_rng={a.policy_rng} cap={a.cap} threads={a.threads}"
          + (f" engine={engine_begin[:12]}" if engine_begin else ""), flush=True)
    for i, (s, n) in enumerate(ranges):
        tag = f"shard_{i:02d}"
        out_i = os.path.join(shard_dir, f"{tag}.json")
        rows_i = os.path.join(shard_dir, f"{tag}.rows.jsonl")
        log_i = os.path.join(shard_dir, f"{tag}.log")
        for p in (out_i, rows_i):
            if os.path.exists(p):      # 不让上一次的产物被误读
                os.remove(p)
        dev = devices[i % len(devices)] if devices else None
        cmd = [str(a.python), QM, *passthrough,
               "--seed-base", str(s), "--games", str(n),
               "--out", out_i, "--save-rows", rows_i,
               "--policy-rng", str(a.policy_rng)]
        if dev:
            cmd += ["--device", dev]
        log = open(log_i, "w", encoding="utf-8")
        p = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
        procs.append({"i": i, "tag": tag, "seed_base": s, "games": n, "device": dev,
                      "cmd": cmd, "out": out_i, "rows": rows_i, "log": log_i,
                      "log_fh": log, "proc": p, "t": time.time()})
    done = 0
    last_print = 0.0
    quiet = bool(int(getattr(a, "quiet", 0) or 0))
    while done < len(procs):
        time.sleep(5)
        now = time.time()
        done = 0
        for s in procs:
            if s["proc"].poll() is not None:
                done += 1
                if s.get("end") is None:      # 该分片自己的结束时刻（不是「最后一起看表」的时刻）
                    s["end"] = now
        if not quiet and now - last_print >= 30:
            print(f"[sharded] {time.strftime('%H:%M:%S')} 已结束 {done}/{len(procs)} "
                  f"（{now - t0:.0f}s）", flush=True)
            last_print = now
    for s in procs:
        s["log_fh"].close()
        s["rc"] = int(s["proc"].returncode)
        s["seconds"] = round(float(s.get("end") or time.time()) - s["t"], 2)
        s["ok"] = bool(s["rc"] == 0 and os.path.isfile(s["out"]) and os.path.isfile(s["rows"]))
    infos = []
    for s in procs:
        ok = s["ok"]
        infos.append({"index": s["i"], "seed_base": s["seed_base"], "games": s["games"],
                      "device": s["device"], "rc": s["rc"], "seconds": s["seconds"],
                      "out": os.path.relpath(s["out"], a.out_dir),
                      "rows": os.path.relpath(s["rows"], a.out_dir),
                      "log": os.path.relpath(s["log"], a.out_dir), "ok": bool(ok),
                      "command": s["cmd"]})
    failed = [s for s in procs if not s["ok"]]
    if failed:
        for s in failed:
            print(f"[sharded][FAIL] 分片 {s['tag']} rc={s['rc']} seed_base={s['seed_base']} "
                  f"games={s['games']} device={s['device']} 日志 {s['log']}", file=sys.stderr)
            print(_tail(s["log"]), file=sys.stderr)
        raise SystemExit(1)
    engine_end = _file_sha(engine_core) if engine_core else None
    print(f"[sharded] 全部分片结束：{time.time() - t0:.1f}s", flush=True)
    return {"ranges": ranges, "shards": infos, "shard_dir": shard_dir,
            "devices": devices, "seconds": round(time.time() - t0, 2), "started": started,
            "engine_sha256_begin": engine_begin, "engine_sha256_end": engine_end}


# ────────────────────────── 合并 ──────────────────────────


def merge_shards(a, run: Dict[str, Any], log=print) -> Tuple[dict, list, dict]:
    """读回各分片的行与输出，按 seed 排序后调用 aggregate；返回 ``(out, rows, ctx)``。"""
    import scripts.quality_monitor as Q
    rows: list = []
    outs: list = []
    for s in run["shards"]:
        with open(os.path.join(a.out_dir, s["out"]), "r", encoding="utf-8") as f:
            outs.append(json.load(f))
        rows.extend(Q.load_rows(os.path.join(a.out_dir, s["rows"])))
    shas = {str((o.get("engine") or {}).get("core_sha256") or "") for o in outs}
    if len(shas) != 1:
        raise SystemExit(f"[sharded] 各分片加载的引擎二进制不一致（评测期间引擎被重建？）：{shas}")
    sha0 = next(iter(shas))
    if run.get("engine_sha256_begin") and sha0 and run["engine_sha256_begin"] != sha0:
        raise SystemExit(f"[sharded] 分片加载的引擎与开跑前的不一致：开跑前 "
                         f"{run['engine_sha256_begin']}，分片 {sha0}")
    rebuilt = bool(run.get("engine_sha256_end") and sha0 and run["engine_sha256_end"] != sha0)
    if rebuilt:
        log(f"[sharded][warn] 引擎二进制在评测期间被重建（现在 {run['engine_sha256_end'][:12]}）；"
            f"本面板全部分片加载的是同一个二进制 {sha0[:12]}，结果有效但只对应它")
    seeds = [int(r["seed"]) for r in rows]
    if len(set(seeds)) != len(seeds):
        raise SystemExit("[sharded] 合并后的 seed 有重复（分片区间重叠？）")
    order = np.argsort(np.asarray(seeds, dtype=np.int64), kind="stable")
    rows = [rows[i] for i in order]
    want = set(range(int(a.seed_base), int(a.seed_base) + int(a.games)))
    got = {int(r["seed"]) for r in rows}
    missing = sorted(want - got)
    extra = sorted(got - want)
    if missing:
        log(f"[sharded][warn] 有 {len(missing)} 局没有产出（截断/未终局），面板只含已完成的局："
            f"{missing[:10]}{'…' if len(missing) > 10 else ''}")
    if extra:
        raise SystemExit(f"[sharded] 出现区间外的 seed: {extra[:10]}")
    ctx = outs[0]["aggregate_context"]
    out = Q.aggregate(rows, ctx)
    out["shards"] = {
        "k": len(run["shards"]), "games_requested": int(a.games),
        "games_finished": int(len(rows)), "missing_seeds": missing,
        "seed_ranges": [[int(s), int(s + n)] for s, n in run["ranges"]],
        "devices": [s["device"] for s in run["shards"]],
        "seconds": [s["seconds"] for s in run["shards"]],
        "wall_seconds": float(run["seconds"]),
        "started": run["started"],
        "policy_stats_from_shard": 0,
        "policy_rng": str(a.policy_rng),
        "exact": bool(a.policy_rng == "per_game"),
        "games_per_shard": [s["games"] for s in run["shards"]],
        "engine_core_sha256": sha0 or None,
        "engine_rebuilt_during_run": rebuilt,
    }
    return out, rows, ctx


def save_merged_rows(path: str, rows: list) -> int:
    import scripts.quality_monitor as Q
    return Q.save_rows(path, rows)


# ────────────────────────── 配对比较 ──────────────────────────


def panel_series(d: dict) -> Dict[str, Any]:
    """从面板 JSON 取逐局序列：``seeds / ranks / top4 / win / survive12``（缺失为 None）。"""
    pl = [int(x) for x in (d.get("placements") or [])]
    seeds = d.get("seeds")
    inferred = False
    if seeds is None:
        base = int(d.get("seed_base") or 0)
        seeds = [base + i for i in range(len(pl))]
        inferred = True
    seeds = [int(x) for x in seeds]
    if len(seeds) != len(pl):
        raise SystemExit(f"面板的 seeds 与 placements 长度不一致: {len(seeds)} vs {len(pl)}")
    alive = d.get("alive_turns")
    if alive is not None and len(alive) != len(pl):
        alive = None
    ranks = np.asarray(pl, dtype=np.int64)
    return {"seeds": seeds,
            "ranks": ranks,
            "top4": (ranks <= 4).astype(np.int64),
            "win": (ranks == 1).astype(np.int64),
            "survive12": (np.asarray(alive, dtype=np.int64) >= 12).astype(np.int64)
            if alive is not None else None,
            "seeds_inferred": inferred, "n": len(pl),
            "policy_rng": d.get("policy_rng"), "mean_rank": d.get("mean_rank")}


#: 指标名 -> panel_series 里的键
_SERIES_KEY = {"rank": "ranks", "top4": "top4", "win": "win", "survive12": "survive12"}


def paired_compare(cand: dict, ref: dict, *, bootstrap: int = 20000, seed: int = 20261123,
                   min_games: int = 2560, max_point: float = -0.10) -> dict:
    """同 seed 配对：Δ = 候选 − 参照（名次越小越好，负值 = 变好）。

    要求两个面板的 ``seed_base`` 相同且区间重叠；在公共 seed 上计算 Δrank 的均值、标准差、
    bootstrap 95% 双侧区间与 95% 单侧上界，以及 top4 / win / survive12 的配对差
    （四个指标用**同一组**重采样下标）。bootstrap 次数不低于 :data:`MIN_BOOTSTRAP`。
    判定（S0 预注册）：配对局数 ≥ ``min_games``（且两侧总局数都 ≥ ``min_games``）、
    Δrank 的 95% 单侧上界 < 0 且点估计 ≤ ``max_point`` 才「通过」，否则「不通过」；
    局数不够写「样本不足」。

    口径守卫：两个面板的口径（:func:`panel_signature`）不同时直接写「不可比」并返回，不给任何
    通过 / 不通过；口径相同但不是留出集判定面板（:data:`HOLDOUT_REQUIRED`）时数字照常报告，
    判定写「非判定口径」。
    """
    A = panel_series(cand)
    B = panel_series(ref)
    out: Dict[str, Any] = {
        "candidate": {"n": A["n"], "mean_rank": cand.get("mean_rank"), "top4": cand.get("top4"),
                      "win": cand.get("win"), "survive12": cand.get("survive_t12_ratio"),
                      "policy_rng": A["policy_rng"], "seeds_inferred": A["seeds_inferred"]},
        "reference": {"n": B["n"], "mean_rank": ref.get("mean_rank"), "top4": ref.get("top4"),
                      "win": ref.get("win"), "survive12": ref.get("survive_t12_ratio"),
                      "policy_rng": B["policy_rng"], "seeds_inferred": B["seeds_inferred"]},
        "bootstrap": int(max(MIN_BOOTSTRAP, int(bootstrap))), "bootstrap_seed": int(seed),
        "min_games": int(min_games), "max_point": float(max_point),
        "signature": {"candidate": panel_signature(cand), "reference": panel_signature(ref)},
    }
    _rw = rewrite_note(cand, ref)
    if _rw:
        out["rewrite"] = _rw
    mismatch = signature_mismatch(cand, ref)
    if mismatch:
        out["signature_mismatch"] = mismatch
        out["verdict"] = "不可比"
        out["reason"] = "两个面板的口径不同，配对差不是同一把尺子上的差：" + "；".join(
            f"{k} 候选 {m['candidate']!r} / 参照 {m['reference']!r}" for k, m in mismatch.items())
        return out
    if int(cand.get("seed_base") or 0) != int(ref.get("seed_base") or 0):
        raise SystemExit(f"配对比较要求 seed_base 相同：候选 {cand.get('seed_base')} vs "
                         f"参照 {ref.get('seed_base')}（不同 seed 的面板只能看未配对的均值差）")
    ai = {s: i for i, s in enumerate(A["seeds"])}
    bi = {s: i for i, s in enumerate(B["seeds"])}
    common = sorted(set(ai) & set(bi))
    n = len(common)
    out["n_paired"] = int(n)
    out["seed_overlap"] = [common[0], common[-1]] if common else None
    if n == 0:
        out.update(verdict="样本不足", reason="两个面板的 seed 区间没有重叠")
        return out
    ia = np.asarray([ai[s] for s in common], dtype=np.int64)
    ib = np.asarray([bi[s] for s in common], dtype=np.int64)
    diffs: Dict[str, Optional[np.ndarray]] = {}
    for m, sk in _SERIES_KEY.items():
        da, db = A[sk], B[sk]
        diffs[m] = None if (da is None or db is None) else (
            da[ia].astype(np.float64) - db[ib].astype(np.float64))
    B_ = int(out["bootstrap"])
    rng = np.random.default_rng(int(seed))
    step = max(1, (1 << 24) // max(1, n))          # 每块的重采样数（下标矩阵约 2^24 个元素）
    boots: Dict[str, List[np.ndarray]] = {m: [] for m in _SERIES_KEY}
    for s in range(0, B_, step):
        idx = rng.integers(0, n, size=(min(step, B_ - s), n))
        for m, d in diffs.items():
            if d is not None:
                boots[m].append(d[idx].mean(axis=1))
    metrics: Dict[str, Any] = {}
    for m, d in diffs.items():
        if d is None:
            metrics[m] = None
            continue
        a, b = A[_SERIES_KEY[m]][ia], B[_SERIES_KEY[m]][ib]
        boot = np.concatenate(boots[m])
        metrics[m] = {
            "cand_mean": float(a.mean()), "ref_mean": float(b.mean()),
            "delta": float(d.mean()),
            "std": float(d.std(ddof=1)) if n > 1 else None,
            "se": float(d.std(ddof=1) / math.sqrt(n)) if n > 1 else None,
            "ci95": [float(np.percentile(boot, 2.5)), float(np.percentile(boot, 97.5))],
            "upper95": float(np.percentile(boot, 95.0)),
            "boot_se": float(boot.std(ddof=1)),
            "better": int((d < 0).sum()), "worse": int((d > 0).sum()),
            "tie": int((d == 0).sum()),
        }
    out["metrics"] = metrics
    mr = metrics["rank"]
    out["delta_rank"] = mr["delta"]
    out["delta_rank_se"] = mr["se"]
    out["delta_rank_ci95"] = mr["ci95"]
    out["delta_rank_upper95"] = mr["upper95"]
    enough = (n >= int(min_games) and int(A["n"]) >= int(min_games)
              and int(B["n"]) >= int(min_games))
    out["enough_games"] = bool(enough)
    out["upper_below_zero"] = bool(mr["upper95"] < 0.0)
    out["point_ok"] = bool(mr["delta"] <= float(max_point))
    off = [k for k, v in HOLDOUT_REQUIRED.items() if out["signature"]["candidate"].get(k) != v]
    if off:
        out["holdout_caliber"] = False
        out["verdict"] = "非判定口径"
        out["reason"] = ("预注册的通过 / 不通过只对留出集判定面板生效（"
                         + "、".join(f"{k}={v!r}" for k, v in HOLDOUT_REQUIRED.items())
                         + "）；本面板不同的项：" + "、".join(off) + "。配对差照常报告")
        return out
    out["holdout_caliber"] = True
    if not enough:
        out["verdict"] = "样本不足"
        out["reason"] = (f"配对 {n} 局 < min_games {int(min_games)}"
                         + ("" if int(A["n"]) >= int(min_games) else f"；候选总局数 {A['n']}")
                         + ("" if int(B["n"]) >= int(min_games) else f"；参照总局数 {B['n']}"))
    elif out["upper_below_zero"] and out["point_ok"]:
        out["verdict"] = "通过"
        out["reason"] = "配对 Δrank 的 95% 单侧上界 < 0 且点估计 ≤ max_point"
    else:
        out["verdict"] = "不通过"
        why = []
        if not out["upper_below_zero"]:
            why.append(f"95% 单侧上界 {mr['upper95']:+.4f} ≥ 0")
        if not out["point_ok"]:
            why.append(f"点估计 {mr['delta']:+.4f} > max_point {float(max_point):+.2f}")
        out["reason"] = "；".join(why)
    return out


def _has_flag(passthrough: Sequence[str], flag: str) -> bool:
    return any(str(tok) == flag for tok in passthrough)


def apply_preset(a, passthrough: Sequence[str]) -> List[str]:
    """``--preset holdout``（默认）：透传参数里没有 ``--human-boards`` 时补上标准对手参数。

    不补的话对手全是引擎 bot，面板会好看得离谱（2026-11-24 实测：漏传这些参数的「留出集面板」
    名次 1.52、top4 99.3%，配对比较还给出「通过」）。显式给了 ``--human-boards``、或
    ``--preset none`` 时不补；``--preset none`` 又没有 ``--human-boards`` 时打一行醒目的警告。
    ``--human-board-split`` 没给时补 ``evaluation``（留出集）。
    """
    out = [str(x) for x in passthrough]
    preset = str(getattr(a, "preset", "holdout") or "holdout")
    if preset == "holdout" and not _has_flag(out, "--human-boards"):
        out = [*HOLDOUT_ARGS, *out]
        print(f"[sharded] 预设 holdout：补上标准对手参数（5 席人类盘面 full p75 p0.9；"
              f"{HOLDOUT_ARGS[1]}）", flush=True)
    elif not _has_flag(out, "--human-boards"):
        print("[sharded][warn] --preset none 且没有给 --human-boards：对手全是引擎 bot。"
              "这样的面板不能和留出集面板比（配对比较会写「不可比」或「非判定口径」）", flush=True)
    # 留出集：用了人类盘面而没说用哪些 split 时，默认只用评测盘面（与 D0 面板、固定阶梯相同）
    if preset == "holdout" and _has_flag(out, "--human-boards") \
            and not _has_flag(out, "--human-board-split"):
        out += ["--human-board-split", "evaluation"]
    return out


def _f4(x: Any) -> str:
    return "n/a" if x is None else f"{float(x):.4f}"


#: 面板口径里参与「可比性」检查的量：两个面板配对比较时必须相同
_SIG_KEYS = ("policy_rng", "human_board_on", "human_board_seats", "human_board_p",
             "human_board_sample", "human_board_fidelity", "human_board_split", "cap_on",
             "cap_json", "cap_factor", "strength_mode", "strength_level", "strength_factor",
             "strength_seat_multipliers", "strength_reference_table", "ban_ids", "move_guard",
             "search_enabled", "human_board_resolve_pending")


def panel_signature(d: dict) -> Dict[str, Any]:
    """面板 JSON 里决定「对手是谁、怎么打」的量（口径）。两个面板口径相同，配对差才是同一把尺子上的差。"""
    hb = d.get("human_board") or {}
    cap = d.get("cap") or {}
    st = d.get("strength") or {}
    cap_on = bool(cap.get("on"))
    ref = st.get("reference_table")
    return {
        "policy_rng": d.get("policy_rng"),
        "human_board_on": bool(hb.get("on")),
        "human_board_seats": hb.get("seats"),
        "human_board_p": hb.get("p"),
        "human_board_sample": hb.get("sample"),
        "human_board_fidelity": hb.get("fidelity"),
        "human_board_split": sorted(str(x) for x in (d.get("human_board_split") or [])),
        "cap_on": cap_on,
        "cap_json": cap.get("json") if cap_on else None,
        "cap_factor": cap.get("factor") if cap_on else None,
        "strength_mode": st.get("mode"),
        "strength_level": st.get("level"),
        "strength_factor": st.get("factor"),
        "strength_seat_multipliers": [float(x) for x in (st.get("seat_multipliers") or [])],
        "strength_reference_table": os.path.basename(str(ref)) if ref else None,
        "ban_ids": list(d.get("ban_ids") or []),
        "move_guard": bool(d.get("move_guard")),
        "search_enabled": bool((d.get("infer_search") or {}).get("search_enabled")),
        "human_board_resolve_pending": int(d.get("human_board_resolve_pending") or 0),
    }


def rewrite_note(cand: Optional[dict], ref: Optional[dict] = None) -> Optional[str]:
    """硬行为改写的口径（强制升本的曲线等）：候选或参照有一边 ``panel_free`` 为 false 时返回一句话，否则 None。

    它**不进** :func:`panel_signature`——带规则的策略对不带的参照比是合法的（规则是策略的一部分），
    但必须在输出里说清楚：2026-11-25 这一臂的起点阶梯就是因为分片评测没带上曲线、评成了另一个策略，
    靠面板里的 ``free_config`` 才看出来。
    """
    def one(name: str, d: Optional[dict]) -> Optional[str]:
        if not isinstance(d, dict) or bool(d.get("panel_free", True)):
            return None
        fc = d.get("free_config") or {}
        bits = []
        fu = str(fc.get("force_upgrade") or "").strip().lower()
        if fu not in ("", "0", "false", "off"):
            bits.append("强制升本 curve=" + str(fc.get("force_upgrade_curve") or "旧规则"))
        if str(fc.get("comp_plan_w") or "").strip() not in ("", "0"):
            bits.append("comp_plan_w=" + str(fc.get("comp_plan_w")))
        if bool(d.get("move_guard")):                 # 换位去抖守卫（D-20261124-23 起）：也是行为策略的一部分
            cap = d.get("move_cap")                   # 上限 0（不许换位，D-20261124-26）也是合法的值，不能当成「没给」
            bits.append("换位守卫 cap=" + str(int(3 if cap is None else cap)))
        return name + " panel_free=False（" + ("，".join(bits) if bits else "硬行为改写开") + "）"

    parts = [x for x in (one("候选", cand), one("参照", ref)) if x]
    return "行为改写：" + "；".join(parts) if parts else None


def signature_mismatch(cand: dict, ref: dict) -> Dict[str, Dict[str, Any]]:
    """两个面板口径不同的项：``{键: {"candidate": …, "reference": …}}``（空 = 可比）。"""
    a, b = panel_signature(cand), panel_signature(ref)
    return {k: {"candidate": a[k], "reference": b[k]} for k in _SIG_KEYS if a[k] != b[k]}


def format_compare(c: dict) -> str:
    """配对比较的一屏文本（stdout 用）。"""
    L = ["[compare] 同 seed 配对：Δ = 候选 − 参照（名次越小越好）",
         f"  配对局数 {c.get('n_paired')}"
         + (f"（seed 重叠 {c['seed_overlap'][0]}..{c['seed_overlap'][1]}）"
            if c.get("seed_overlap") else ""),
         f"  候选 rank {_f4(c['candidate'].get('mean_rank'))}（n={c['candidate'].get('n')}，"
         f"policy_rng={c['candidate'].get('policy_rng')}）",
         f"  参照 rank {_f4(c['reference'].get('mean_rank'))}（n={c['reference'].get('n')}，"
         f"policy_rng={c['reference'].get('policy_rng')}）"]
    if (c.get("signature") or {}).get("candidate"):
        s = c["signature"]["candidate"]
        L.append("  候选口径：人类盘面 {}（{} 席 p={} {} {}，split={}）；封顶 {}；目标强度 {}；搜索 {}".format(
            "开" if s.get("human_board_on") else "关（对手全是引擎 bot）", s.get("human_board_seats"),
            s.get("human_board_p"), s.get("human_board_sample"), s.get("human_board_fidelity"),
            s.get("human_board_split") or "全部", "开" if s.get("cap_on") else "关",
            s.get("strength_mode"), s.get("search_enabled")))
    if c.get("rewrite"):
        L.append("  " + str(c["rewrite"]))
    for m, v in (c.get("metrics") or {}).items():
        if v is None:
            L.append(f"  {m:9s}（面板缺逐局数据）")
            continue
        L.append(f"  Δ{m:8s} {v['delta']:+.4f}  se {v['se']:+.4f}  "
                 f"95% CI [{v['ci95'][0]:+.4f}, {v['ci95'][1]:+.4f}]  "
                 f"上界 {v['upper95']:+.4f}  (好/差/平 {v['better']}/{v['worse']}/{v['tie']})")
    if c.get("verdict"):
        L.append(f"  判定：{c['verdict']}（{c.get('reason', '')}）")
    return "\n".join(L)


# ────────────────────────── 主流程 ──────────────────────────


def write_sidecar(a, run: Dict[str, Any], white: Dict[str, str], passthrough: Sequence[str],
                  out: dict, engine_dir: str, manifest: str) -> dict:
    ck = str(out.get("checkpoint") or "")
    side = {
        "created": datetime.datetime.now().isoformat(timespec="seconds"),
        "tag": str(a.tag),
        "checkpoint": ck,
        "checkpoint_sha256": _file_sha(ck),
        "games": int(a.games), "seed_base": int(a.seed_base), "shard_count": int(a.shards),
        "policy_rng": str(a.policy_rng), "cap": str(a.cap),
        "preset": str(getattr(a, "preset", "holdout") or "holdout"),
        "env": dict(white),
        "python": str(a.python),
        "engine_dir": engine_dir or None,
        "engine": dict(out.get("engine") or {}),
        "manifest": str(manifest),
        "git_head": _git_head(),
        "code_sha256": {f: _file_sha(os.path.join(ROOT, f)) for f in _CODE_FILES},
        "passthrough": [str(x) for x in passthrough],
        "command_template": ([str(a.python), QM, *[str(x) for x in passthrough],
                              "--seed-base", "<S>", "--games", "<N>", "--out", "<OUT>",
                              "--save-rows", "<ROWS>", "--policy-rng", str(a.policy_rng),
                              "--device", "<D>"]),
        "shards": run["shards"],
        "wall_seconds": float(run["seconds"]),
        "started": run["started"],
    }
    path = os.path.join(a.out_dir, f"{a.tag}.env.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(side, f, ensure_ascii=False, indent=1)
    return side


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out-dir", required=True, help="输出目录")
    ap.add_argument("--tag", default="panel", help="输出文件名前缀（默认 panel）")
    ap.add_argument("--games", type=int, default=2560)
    ap.add_argument("--seed-base", type=int, default=520000)
    ap.add_argument("--shards", type=int, default=16, help="分片数 K（默认 16）")
    ap.add_argument("--devices", default="", help="逗号分隔的 GPU，轮流分配给各分片（如 cuda:0,cuda:1）")
    ap.add_argument("--device", default="", help="单个设备（所有分片共用；与 --devices 二选一）")
    ap.add_argument("--policy-rng", default="per_game", choices=("per_game", "legacy"),
                    help="默认 per_game（分片与单进程同构）；legacy 只允许 --shards 1")
    ap.add_argument("--cap", default="baseline", choices=("baseline", "none"),
                    help="baseline=白名单原样（legacy 封顶）；none=去掉 HSBRSIM_HUMAN_BOARD_CAP_*")
    ap.add_argument("--manifest", default=os.path.join(ROOT, "data", "baseline_sota.json"))
    ap.add_argument("--engine-dir", default="",
                    help="把该目录放到子进程 PYTHONPATH 最前面（固定引擎二进制，评测期间不受"
                         "重建影响）；空=用 rust/python")
    ap.add_argument("--threads", type=int, default=0,
                    help="每个分片的 OMP/MKL 线程数（0=max(1, CPU 数 // 分片数)，上限 8）")
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--quiet", type=int, default=0, choices=(0, 1), help="1=不打印进度")
    ap.add_argument("--compare", default="", help="参照面板 JSON（同 seed 配对）")
    ap.add_argument("--min-games", type=int, default=2560, help="预注册判定的最少配对局数")
    ap.add_argument("--max-point", type=float, default=-0.10, help="预注册判定的点估计上限")
    ap.add_argument("--bootstrap", type=int, default=20000, help="bootstrap 次数（不低于 10,000）")
    ap.add_argument("--boot-seed", type=int, default=20261123)
    ap.add_argument("--no-merged-rows", type=int, default=0, choices=(0, 1),
                    help="1=不写合并后的 <tag>.rows.jsonl（各分片的行仍在 shards/ 下）")
    ap.add_argument("--preset", default="holdout", choices=("holdout", "none"),
                    help="holdout（默认）= 透传参数里没有 --human-boards 时补上留出集判定面板的标准对手"
                         "参数，并用评测盘面；none=全部自己给（见 apply_preset）")
    a, rest = ap.parse_known_args(argv)
    passthrough = apply_preset(a, [str(x) for x in rest])
    for tok in passthrough:
        if tok in _MANAGED:
            ap.error(f"{tok} 由本脚本管理，不要透传")
        if tok in _STRENGTH_FLAGS and str(a.cap) == "baseline":
            ap.error(f"目标强度模式（{tok}）与 legacy 封顶互斥：加 --cap none")
    if str(a.policy_rng) == "legacy" and int(a.shards) != 1:
        ap.error("--policy-rng legacy 的采样随机数是整进程一条流，分片后与单进程不同构；"
                 "分片评测请用默认的 per_game（legacy 只允许 --shards 1）")
    if a.threads <= 0:
        a.threads = max(1, min(8, (os.cpu_count() or 8) // max(1, int(a.shards))))
    a.out_dir = os.path.abspath(a.out_dir)
    os.makedirs(a.out_dir, exist_ok=True)
    eng = str(a.engine_dir or "").strip()
    if eng and not os.path.isdir(eng):
        ap.error(f"--engine-dir 不存在: {eng}")
    engine_core = os.path.join(eng if eng else os.path.join(ROOT, "rust", "python"),
                               "hsbg_engine", "_core.abi3.so")
    env, white = child_env(manifest=str(a.manifest), cap=str(a.cap), engine_dir=eng,
                           threads=int(a.threads))
    run = run_shards(a, passthrough, env, engine_core)
    out, rows, ctx = merge_shards(a, run)
    out_path = os.path.join(a.out_dir, f"{a.tag}.json")
    if not int(a.no_merged_rows):
        save_merged_rows(os.path.join(a.out_dir, f"{a.tag}.rows.jsonl"), rows)
    if str(a.compare or "").strip():
        with open(a.compare, "r", encoding="utf-8") as f:
            ref = json.load(f)
        cmp = paired_compare(out, ref, bootstrap=int(a.bootstrap), seed=int(a.boot_seed),
                             min_games=int(a.min_games), max_point=float(a.max_point))
        out["compare"] = cmp
        with open(os.path.join(a.out_dir, f"{a.tag}.compare.json"), "w", encoding="utf-8") as f:
            json.dump(cmp, f, ensure_ascii=False, indent=1)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    write_sidecar(a, run, white, passthrough, out, eng, str(a.manifest))
    print(f"[sharded] 面板已写出：{out_path}（{out['games']} 局，{run['seconds']:.0f}s，"
          f"{out['games'] / max(1e-9, run['seconds']):.2f} 局/s）")
    print("              rank     top4      win      survive12")
    print("this      %8.4f %8.4f %8.4f %10.4f" % (out.get("mean_rank"), out.get("top4"),
                                                   out.get("win"), out.get("survive_t12_ratio")))
    sc = out.get("human_board_scaling") or {}
    rj = out.get("human_board_rejects") or {}
    rej = rj.get("rejected_share")
    print(f"[sharded] policy_rng={out.get('policy_rng')} split={out.get('human_board_split')} "
          f"strength={(out.get('strength') or {}).get('mode')} "
          f"cap_on={(out.get('cap') or {}).get('on')} scale_mode={sc.get('mode')} "
          f"scaled={sc.get('human_scale_count')} floored={sc.get('human_scale_floored')} "
          f"rejected_share={'n/a' if rej is None else format(rej, '.3f')} "
          f"engine={str((out.get('engine') or {}).get('core_sha256') or '')[:12]}")
    if out.get("compare"):
        print(format_compare(out["compare"]))
    print(f"[sharded] sidecar：{os.path.join(a.out_dir, a.tag + '.env.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
