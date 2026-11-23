#!/usr/bin/env python3
"""B15 真实 replay capture（**不训练**）：加载 checkpoint，跑 N 局 bot 对局并按
pre/apply/post 落盘 ``captures.jsonl``；结束后校验 requested == episodes。

设计 §4.1：历史 review/obs 不能补造购买轨迹；必须由**当前引擎**逐决策记录
pre-state + action + post-state。本脚本只做采集，不建 optimizer、不 backward、不更新
权重；用于 B15 320 局真实 capture 证据。

用法::

    python scripts/b15_capture_replay.py \
      --checkpoint runs/b15_lowpressure_300m_v2/model.pt \
      --out artifacts/b15_capture_v4 --games 320 --seed 91001 \
      --ban-trinkets BG36_MagicItem_414 --device cpu

退出码：0=episodes==games 且无 finalize 丢失；1=数量/完整性不符（fail-closed）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from typing import Any, Dict, List, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import numpy as np  # noqa: E402

from hsbg.env.action_space_std import N_ACTIONS  # noqa: E402
from hsbg.az.train.comp_replay import BAN_TRINKET_DEFAULT, sha256_file  # noqa: E402


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class _BatchEvaluator:
    """把 checkpoint 包成 batch 前向；只采样动作，不产生任何训练状态。"""

    name = "capture_batch"

    def __init__(self, model: Any, device: str = "cpu",
                 norm_mean: Any = None, norm_std: Any = None) -> None:
        from hsbg.az.train.ppo import PPOEvaluator  # noqa: PLC0415
        self.ev = PPOEvaluator(model, device=device, norm_mean=norm_mean,
                               norm_std=norm_std)
        self.model = model
        self.device = self.ev.device

    def act_batch(self, features: np.ndarray, cards: np.ndarray,
                  mask: np.ndarray, temperature: float = 1.0,
                  seed: Optional[int] = None,
                  bias: Optional[np.ndarray] = None):
        from hsbg.az.train.ppo import (masked_log_softmax_np,  # noqa: PLC0415
                                       value_from_rank_logits_np)
        F = np.atleast_2d(np.asarray(features, np.float32))
        C = np.atleast_2d(np.asarray(cards, np.int64))
        M = np.atleast_2d(np.asarray(mask, bool))
        plog, rlog = self.ev.logits(F, C, M)
        logits = np.asarray(plog, np.float32)
        if bias is not None:
            logits = logits + np.atleast_2d(np.asarray(bias, np.float32))
        rng = np.random.default_rng(int(seed) if seed is not None else 0)
        acts = np.zeros(len(F), np.int64)
        lps = np.zeros(len(F), np.float32)
        for i in range(len(F)):
            # 逐行 masked softmax（masked_probs_np 会把 2D 批拍平 -> 错）
            lp = masked_log_softmax_np(logits[i], M[i], float(temperature))
            p = np.exp(lp).astype(np.float64)
            ssum = float(p.sum()) if np.isfinite(p).all() else 0.0
            if (not np.isfinite(p).all()) or ssum <= 0.0:
                # 与 _finish 的 empty-mask 语义一致：无法采样时记 0，
                # 由 collect 的合法掩码兜底；不伪造概率。
                acts[i] = 0
                lps[i] = 0.0
                continue
            p = p / ssum
            a = int(rng.choice(int(p.size), p=p))
            acts[i] = a
            lps[i] = float(np.log(max(float(p[a]), 1e-12)))
        vals = np.asarray(value_from_rank_logits_np(rlog), np.float32)
        return acts, lps, vals

    def __call__(self, features: np.ndarray, cards: np.ndarray,
                 mask: np.ndarray, seat: int = 0):
        from hsbg.az.train.ppo import masked_probs_np  # noqa: PLC0415
        plog, rlog = self.ev.logits(np.atleast_2d(np.asarray(features, np.float32)),
                                    np.atleast_2d(np.asarray(cards, np.int64)),
                                    np.atleast_2d(np.asarray(mask, bool)))
        prior = masked_probs_np(plog[0], np.asarray(mask, bool),
                                float(self.ev.temperature))
        prior = prior / max(float(prior.sum()), 1e-12)
        from hsbg.az.train.ppo import value_from_rank_logits_np  # noqa: PLC0415
        return prior.astype(np.float32), float(
            value_from_rank_logits_np(rlog[0])[0])

    def act(self, features, cards, mask, temperature: float = 1.0,
            seed=None, bias=None):
        a, lps, vals = self.act_batch(features, cards, mask, temperature,
                                      seed, bias)
        return int(a[0]), float(lps[0]), float(vals[0])

    def act_mu_pi(self, features, cards, mask, temperature: float = 1.0,
                  seed=None, timeout: float = 30.0, bias=None):
        a, lps, _lps_pi, vals = self.act_batch_mu_pi(
            features, cards, mask, temperature, seed, timeout, bias)
        return int(a[0]), float(lps[0]), float(_lps_pi[0]), float(vals[0])

    def act_batch_mu_pi(self, features, cards, mask, temperature: float = 1.0,
                        seed=None, timeout: float = 60.0, bias=None):
        acts, lps, vals = self.act_batch(features, cards, mask, temperature,
                                         seed, bias)
        return acts, lps, lps, vals


def _scan_capture(path: str) -> Dict[str, Any]:
    """流式扫描 JSONL：只读每行前 16KB 的 header 字段，不把 20GB 全解析成对象。"""
    n = 0
    ids: List[str] = []
    games: List[str] = []
    steps_total = 0
    hdr_re_id = re.compile(rb'"episode_id":\s*"([^"]*)"')
    hdr_re_gid = re.compile(rb'"original_game_id":\s*"([^"]*)"')
    hdr_re_steps = re.compile(rb'"n_steps":\s*(\d+)')
    with open(path, "rb") as fh:
        while True:
            line = fh.readline()
            if not line:
                break
            n += 1
            # episode 的 header 字段在 ``final_state_json`` 之后也可能出现（数组按
            # key 排序，steps 在最后）；所以整行扫描，不能只看前 16KB。
            m = hdr_re_id.search(line)
            ids.append(m.group(1).decode("utf-8", "replace") if m else "")
            m = hdr_re_gid.search(line)
            games.append(m.group(1).decode("utf-8", "replace") if m else "")
            m = hdr_re_steps.search(line)
            if m:
                steps_total += int(m.group(1))
    uniq = sorted({x for x in ids if x})
    ugames = sorted({x for x in games if x}, key=lambda x: int(x) if x.isdigit() else 0)
    return {"episodes": int(n), "unique_episode_ids": len(uniq),
            "duplicate_episode_ids": int(n - len(uniq)),
            "unique_games": len(ugames), "games": ugames,
            "n_steps": int(steps_total)}


def main() -> int:
    ap = argparse.ArgumentParser(description="B15 真实 capture（无训练）")
    ap.add_argument("--checkpoint", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--games", type=int, required=True)
    ap.add_argument("--seed", type=int, default=91001)
    ap.add_argument("--shard-games", type=int, default=40,
                    help="每次 lockstep 采集的局数（默认 40，等价 8 进程 ×40）")
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--max-steps", type=int, default=20000)
    ap.add_argument("--split", default="train")
    ap.add_argument("--run-id", default="b15capture")
    ap.add_argument("--ban-trinkets", default=BAN_TRINKET_DEFAULT)
    ap.add_argument("--expected-runtime", default="")
    args = ap.parse_args()
    games = int(args.games)
    if games <= 0:
        print("[capture][error] --games 必须 >0", file=sys.stderr)
        return 2
    bans = [x.strip() for x in str(args.ban_trinkets or "").split(",") if x.strip()]
    if not bans or BAN_TRINKET_DEFAULT not in bans:
        print(f"[capture][error] ban 必须包含 {BAN_TRINKET_DEFAULT}", file=sys.stderr)
        return 2
    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)
    cap_path = os.path.join(out, "captures.jsonl")
    if os.path.exists(cap_path):
        print(f"[capture][error] {cap_path} 已存在；真实 capture 必须新目录，"
              "禁止把旧文件当新局数", file=sys.stderr)
        return 2
    os.environ["HSBRSIM_BAN_TRINKETS"] = ",".join(bans)
    os.environ["HSBRSIM_RUN_ID"] = str(args.run_id)
    os.environ["HSBRSIM_REPLAY_SPLIT"] = str(args.split)

    import torch  # noqa: PLC0415,F401
    from hsbg.az.train.model import load_checkpoint  # noqa: PLC0415
    from hsbg.az.train.parallel_collect import collect_ppo_lockstep  # noqa: PLC0415
    from hsbg.az.train.ppo import CollectConfig  # noqa: PLC0415
    from hsbg.az.train.version_lock import (  # noqa: PLC0415
        catalog_hash, engine_version_info, layout_hash, rules_hash,
    )

    t0 = time.time()
    model, meta = load_checkpoint(str(args.checkpoint), device=str(args.device))
    model.eval()
    norm_mean = meta.get("norm_mean")
    norm_std = meta.get("norm_std")
    evaluator = _BatchEvaluator(model, device=str(args.device),
                                norm_mean=norm_mean, norm_std=norm_std)
    shard = max(1, int(args.shard_games))
    cap_metas: List[Dict[str, Any]] = []
    for g0 in range(0, games, shard):
        n_i = min(shard, games - g0)
        cfg = CollectConfig(
            games=n_i, seed=int(args.seed) + g0, opponent="bot",
            max_steps=int(args.max_steps), capture_replay_dir=out,
            game_id_offset=int(g0), fast_act=True, lockstep=True)
        _records, m = collect_ppo_lockstep(
            model, cfg, eval_fn=evaluator, device=str(args.device),
            seed=int(args.seed) + g0, games=n_i, gamemode="bot",
            norm_mean=norm_mean, norm_std=norm_std)
        cap_metas.append(dict(m.get("capture") or {}))
        print(f"[capture] shard g0={g0} games={n_i} "
              f"episodes={int(cap_metas[-1].get('n_episodes', 0))} "
              f"steps={int(cap_metas[-1].get('n_steps', 0))}", flush=True)

    scan = _scan_capture(cap_path) if os.path.isfile(cap_path) else {
        "episodes": 0, "unique_episode_ids": 0, "duplicate_episode_ids": 0,
        "unique_games": 0, "games": [], "n_steps": 0}
    finalize_missing = int(sum(int(c.get("n_finalize_missing", 0) or 0)
                               for c in cap_metas))
    action_mismatch = int(sum(int(c.get("n_action_mismatch", 0) or 0)
                              for c in cap_metas))
    complete = bool(scan["episodes"] == games
                    and scan["unique_episode_ids"] == games
                    and scan["unique_games"] == games
                    and finalize_missing == 0
                    and action_mismatch == 0)
    info = engine_version_info()
    summary = {
        "schema": "hsbg.b15.capture_summary.v1",
        "requested_games": int(games),
        "episodes": int(scan["episodes"]),
        "unique_episode_ids": int(scan["unique_episode_ids"]),
        "duplicate_episode_ids": int(scan["duplicate_episode_ids"]),
        "unique_games": int(scan["unique_games"]),
        "n_steps": int(scan["n_steps"]),
        "finalize_missing": finalize_missing,
        "action_mismatch": action_mismatch,
        "complete": complete,
        "captures": cap_path,
        "captures_sha256": (sha256_file(cap_path) if os.path.isfile(cap_path)
                            else ""),
        "checkpoint": os.path.abspath(str(args.checkpoint)),
        "checkpoint_sha256": sha256_file(str(args.checkpoint)),
        "seed": int(args.seed),
        "split": str(args.split),
        "shard_games": int(shard),
        "max_steps": int(args.max_steps),
        "ban_ids": bans,
        "game_version": str(info.get("game_version", "") or ""),
        "server_rules_version": str(info.get("server_rules_version", "") or ""),
        "rules_hash": rules_hash(ban_ids=bans),
        "catalog_hash": catalog_hash(),
        "layout_hash": layout_hash(),
        "elapsed_s": float(time.time() - t0),
        "note": ("真实引擎逐决策采集；未训练（无 optimizer/backward/权重更新）。"
                 "events_hook=false 表示引擎未暴露结构化事件，payoff 不可得 -> "
                 "strict_success 只能为 0。"),
        "events_hook": bool(any(bool(c.get("events_hook")) for c in cap_metas)),
    }
    with open(os.path.join(out, "capture_summary.json"), "w",
              encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=2, sort_keys=True)
    print(json.dumps({k: summary[k] for k in (
        "requested_games", "episodes", "unique_games", "n_steps",
        "finalize_missing", "complete", "captures_sha256")},
        ensure_ascii=False))
    if not complete:
        print("[capture][error] capture 不完整（fail-closed）", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
