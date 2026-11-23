#!/usr/bin/env python3
"""B15 W-off 阵容验收（human-board 训练分布版）。

用 `quality_monitor` 在训练同分布（5 human boards）下打 96 局，dump 每局 learner
最后盘面，再用 current comp_bias 评分；这是比 `top2_lineups`（纯 bot）更贴近训练的
W-off 检查。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections import Counter
from typing import Any, Dict, List

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT,):
    if p not in sys.path:
        sys.path.insert(0, p)

from hsbg.az.train.ppo import CollectConfig  # noqa: E402
from hsbg.az.train.comp_plan_bias import CompPlanBias  # noqa: E402

# free/ban 协议的唯一定义在 hsbg.az.train.free_protocol（launcher 也复用）
from hsbg.az.train.free_protocol import (  # noqa: E402
    BAN_TRINKET_REQUIRED,
    FREE_REMOVE_ENV,
    FREE_ZERO_ENV,
    apply_free_profile,
    resolve_required_bans,
)


def _codes(board: List[Any]) -> List[int]:
    out = []
    for x in board:
        if isinstance(x, dict):
            c = x.get("card")
            if c is None:
                c = x.get("cid")
            if c is None:
                continue
            out.append(int(c) + 1)
        elif isinstance(x, int):
            out.append(int(x) + 1)
        elif isinstance(x, str) and x.strip().isdigit():
            out.append(int(x) + 1)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ckpt", required=True)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--games", type=int, default=96)
    ap.add_argument("--device", default="cuda:3")
    ap.add_argument("--out", default="")
    ap.add_argument("--human-boards", default="data/real_library/library_real_quasi_full.jsonl")
    ap.add_argument("--human-p", type=float, default=0.9)
    ap.add_argument("--human-seats", type=int, default=5)
    ap.add_argument("--min-per-comp", type=int, default=0)
    ap.add_argument("--w", type=float, default=0.0)
    ap.add_argument("--keep-w", type=float, default=0.0)
    ap.add_argument("--mode", default="soft")
    ap.add_argument("--spec", default=os.environ.get(
        "HSBRSIM_COMP_PLAN_SPEC", "data/comp_bias_current.json"))
    ap.add_argument("--accept-min-keep", type=int, default=2)
    ap.add_argument("--accept-mode", choices=("any", "benefit", "amp", "benefit_or_amp"),
                    default="benefit_or_amp")
    ap.add_argument("--accept-min-qual", type=int, default=12)
    ap.add_argument("--judge", choices=("strict", "relaxed"), default="strict")
    ap.add_argument("--ban-trinkets", default=None,
                    help="显式 ban 列表；空串/缺固定必禁 ID 一律 fail-fast")
    # ── B15 free / replay 课程评测口径 ────────────────────────────────
    ap.add_argument("--seed-base", type=int, default=520000)
    ap.add_argument("--free", action="store_true",
                    help="全 free：不强制升本、comp W/keep=0、只按引擎合法 mask")
    ap.add_argument("--manifest", default="",
                    help="comp replay manifest；用于 ban/要求 clean 与 tempo curve")
    ap.add_argument("--target-comp", default="",
                    help="目标 comp id（仅记录/报告，不改变评分器）")
    ap.add_argument("--require-clean", action="store_true",
                    help="manifest ban 必须含 BG36_MagicItem_414，否则失败")
    ap.add_argument("--upgrade-bias-w", type=float, default=None,
                    help="评测期升本 soft bias 强度（None=env/默认；0=关闭）")
    ap.add_argument("--upgrade-bias-tempo-curve", default=None)
    args = ap.parse_args()
    qout = os.path.join("runs", "b15_human_eval", args.tag + ".json")
    os.makedirs(os.path.dirname(qout), exist_ok=True)
    env = dict(os.environ)
    env.pop("HSBRSIM_COMP_PLAN_ONLY", None)   # ONLY 只用于训练；评测看全量
    try:
        # 固定必禁 ID：用户输入/继承 env 都必须包含它，空值 fail-fast。
        # 显式空字符串不能静默回退 env（B7）
        _raw_ban = (args.ban_trinkets if args.ban_trinkets is not None
                    else os.environ.get("HSBRSIM_BAN_TRINKETS",
                                        BAN_TRINKET_REQUIRED))
        bans = resolve_required_bans(_raw_ban)
    except ValueError as exc:
        print(f"[b15-human][error] {exc}", file=sys.stderr)
        return 2
    env["HSBRSIM_BAN_TRINKETS"] = ",".join(bans)
    env["HSBRSIM_COMP_PLAN_W"] = str(float(args.w))
    env["HSBRSIM_COMP_PLAN_KEEP_W"] = str(float(args.keep_w))
    env["HSBRSIM_COMP_PLAN_MODE"] = str(args.mode)
    env["HSBRSIM_COMP_PLAN_SPEC"] = args.spec
    tempo_curve = str(args.upgrade_bias_tempo_curve or "")
    if args.manifest:
        with open(args.manifest, encoding="utf-8") as fh:
            man = json.load(fh)
        mban = [str(x) for x in (man.get("ban_ids") or [])]
        base = os.path.dirname(os.path.abspath(args.manifest))
        if args.require_clean and BAN_TRINKET_REQUIRED not in mban:
            print(f"[b15-human][error] manifest ban_ids={mban} 缺少固定必禁 "
                  f"{BAN_TRINKET_REQUIRED}（--require-clean）", file=sys.stderr)
            return 2
        if args.require_clean:
            ver = man.get("version") or {}
            if not ver:
                print("[b15-human][error] --require-clean 要求 manifest.version "
                      "版本锁块", file=sys.stderr)
                return 2
            if str(man.get("build_number", "")) == "37.0.0.255790":
                print("[b15-human][error] manifest 仍标 AGENTS 文档基线 "
                      "255790，不能冒充当前运行时通过", file=sys.stderr)
                return 2
        if not tempo_curve and man.get("tempo_curve"):
            tempo_curve = os.path.join(base, str(man["tempo_curve"]))
    if BAN_TRINKET_REQUIRED not in env["HSBRSIM_BAN_TRINKETS"].split(","):
        print(f"[b15-human][error] 必须 ban {BAN_TRINKET_REQUIRED}", file=sys.stderr)
        return 2
    if args.free:
        # 全 free：清掉全部行为改写（含 inherited HSBRSIM_COMP_BUY_BIAS）；
        # 显式 0 压过 env；不再继承 force=1 / move_guard / rerank。
        # B15 V2 A 项：free 允许**同时**开启 soft 升本 bias（它不是硬强制）；
        # 下面在 apply_free_profile 之后显式回填 upgrade bias，顺序不能反。
        apply_free_profile(env)
    else:
        # 兼容旧行为：W-off 只关 comp 偏置；强制升本规则默认保留。
        env.setdefault("HSBRSIM_FORCE_UPGRADE", "1")
        env.setdefault("HSBRSIM_FORCE_UPGRADE_MAX_TIER", "5")
    if args.upgrade_bias_w is not None:
        env["HSBRSIM_UPGRADE_BIAS_W"] = str(float(args.upgrade_bias_w))
    if tempo_curve:
        env["HSBRSIM_UPGRADE_BIAS_TEMPO_CURVE"] = tempo_curve
    # A 项 arm 必须有真实 tempo 曲线；缺曲线时组件会保守返回 missing，
    # 等于跑了假的 upgrade bias（A3/A4 必然 insufficient）。fail-fast。
    if args.upgrade_bias_w not in (None, 0.0) and not tempo_curve:
        print("[b15-human][error] upgrade bias w>0 需要 --upgrade-bias-tempo-curve "
              "或 --manifest（含 tempo_curve）；否则 bias 会被保守关闭",
              file=sys.stderr)
        return 2
    cmd = [sys.executable, "scripts/quality_monitor.py",
           "--checkpoint", args.ckpt, "--device", args.device,
           "--games", str(args.games), "--seed-base", str(int(args.seed_base)),
           "--human-boards", args.human_boards,
           "--human-board-seats", str(args.human_seats),
           "--human-board-p", str(args.human_p),
           "--human-board-fidelity", "full", "--human-board-sample", "p75",
           "--human-board-set-tier", "1", "--dump-boards", "1",
           "--out", qout]
    if args.free:
        cmd += ["--move-guard", "0"]
    if args.upgrade_bias_w is not None:
        cmd += ["--upgrade-bias-w", str(float(args.upgrade_bias_w))]
    if tempo_curve:
        cmd += ["--upgrade-bias-tempo-curve", tempo_curve]
    print("[b15-human] run:", " ".join(cmd), flush=True)
    subprocess.run(cmd, env=env, check=True)
    d = json.load(open(qout, encoding="utf-8"))
    cp = CompPlanBias(CollectConfig(comp_plan_w=2.0,
                                   comp_plan_spec=args.spec))
    names = {str(k): str(v.get("name")) for k, v in cp.spec.comps.items()}
    by = Counter()
    qual = Counter()
    rqual = Counter()
    pay = Counter()
    amp = Counter()
    rows = []
    for b in d.get("boards") or []:
        codes = _codes(b.get("board") or [])
        if not codes:
            continue
        m = cp.final_metrics(codes) or {}
        cid = str(m.get("comp") or "")
        if not cid:
            continue
        name = names.get(cid, cid)
        k3 = int(m.get("keep_hits", 0)) >= 3
        ben = bool(m.get("benefit_ok"))
        by[name] += 1
        if k3 and ben:
            qual[name] += 1
        if k3 and ben and bool(m.get("amp")):
            pay[name] += 1
        if bool(m.get("amp")):
            amp[name] += 1
        _k = int(m.get("keep_hits", 0))
        _ok = _k >= args.accept_min_keep and (
            args.accept_mode == "any" or
            (args.accept_mode == "benefit" and ben) or
            (args.accept_mode == "amp" and bool(m.get("amp"))) or
            (args.accept_mode == "benefit_or_amp" and (ben or bool(m.get("amp")))))
        if _ok:
            rqual[name] += 1
        rows.append({"name": name, "keep": int(m.get("keep_hits", 0)),
                     "benefit": int(m.get("benefit", 0)), "benefit_ok": ben,
                     "amp": bool(m.get("amp")), "qualified": bool(k3 and ben),
                     "relaxed_qualified": bool(_ok)})
    all_names = sorted(names.values())
    lines = [f"# B15 W-off human-board 验收（{args.tag}）", "",
             f"- ckpt: `{args.ckpt}`", f"- games: {len(rows)}", "",
             "| comp | 出现 | keep≥3&benefit | keep≥2&(benefit|amp) | payoff_proxy | amp |",
             "|---|---:|---:|---:|---:|---:|"]
    for n in all_names:
        lines.append(f"| {n} | {by.get(n,0)} | {qual.get(n,0)} | {rqual.get(n,0)} | {pay.get(n,0)} | {amp.get(n,0)} |")
    bad = [n for n in all_names if qual.get(n, 0) < args.min_per_comp]
    rbad = [n for n in all_names if rqual.get(n, 0) < args.accept_min_qual]
    lines += ["", "## 判定", ""]
    if args.min_per_comp > 0:
        lines.append(f"- strict {'未达标' if bad else '全部达标'}（min_per_comp={args.min_per_comp}）")
        if bad:
            lines.append("- strict 未达标：" + "、".join(bad))
        else:
            lines.append(f"- strict 全部 {len(all_names)} 套达标")
    lines.append(f"- relaxed keep≥{args.accept_min_keep}&{args.accept_mode}："
                 f"{len(all_names)-len(rbad)}/{len(all_names)} 套 qual≥{args.accept_min_qual}")
    if rbad:
        lines.append("- relaxed 未达标：" + "、".join(rbad))
    out = args.out or os.path.join("runs", "b15_accept", f"b15_human_woff_{args.tag}.md")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    open(out, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    # ── A3–A6 验收所需的面板证据与标量（来自 quality_monitor 的真实输出）──
    _scalar_keys = (
        "mean_rank", "top4", "win", "games", "upgrades_total",
        "upgrades_per_game_mean", "games_zero_upgrade_ratio",
        "tier_ge3_t12_ratio", "tier_ge3_t15_ratio",
        "tier_ge4_ratio", "tier_ge4_turn_ratio", "tier_ge4_t15_ratio",
        "tier_ge5_t12", "tier_ge5_t15",
        "health_p50_t8", "health_p50_t12", "survive_t12_ratio",
        "survive_t15_ratio", "tier_p50_t12", "tier_p50_t15", "max_tier_p50",
    )
    _summary = {k: d.get(k) for k in _scalar_keys if k in d}
    payload = {
        "tag": args.tag, "rows": rows, "by": by, "qualified": qual,
        "relaxed_qualified": rqual, "spec": args.spec,
        "payoff": pay, "amp": amp,
        # 明确的面板协议字段（A3–A6 / behavior_gate_v2 只认这三个真值）
        "panel_free": bool(d.get("panel_free", bool(args.free))),
        "bot_only": bool(d.get("bot_only", False)),
        "clean": bool(d.get("clean", False)),
        "ban_ids": list(d.get("ban_ids") or []),
        "ban_hits": int(d.get("ban_hits", 0) or 0),
        "free_mode": bool(args.free),
        "upgrade_bias_w": (None if args.upgrade_bias_w is None
                           else float(args.upgrade_bias_w)),
        "checkpoint": args.ckpt,
        "seed_base": int(args.seed_base),
        "games": int(d.get("games", len(rows)) or 0),
        "panel_source": qout,
    }
    payload.update(_summary)
    for _k in ("upgrades_per_game", "alive_turns", "placements"):
        if _k in d:
            payload[_k] = list(d[_k])
    json.dump(payload, open(out + ".json", "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print("\n".join(lines))
    print(f"[b15-human] wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
