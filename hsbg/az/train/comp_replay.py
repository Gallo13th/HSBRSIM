"""comp replay schema v1：加载 / 校验 / 分组 split / episode 均衡采样 / masked BC。

设计见 ``docs/_history/B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM.md`` §6。本模块只做**数据与
损失**，不训练、不启动长任务：

- :func:`validate_episode` / :func:`validate_manifest`：schema、mask/action 合法性、
  ban 污染、资源守恒、分组 split、hash 链、版本锁；**失败即拒绝**（fail-closed）；
- :class:`ReplayDataset`：从 manifest 指向的 JSONL 载入可训练 step，训练默认只收
  ``split="train"``；按 ``group_id`` 分组 split（同一原局不跨 split）；可按
  ``target_comp`` 过滤；episode 均衡采样；
- :class:`ReplaySampler`：当前 comp 50% / 已 mastered 30% / 通用 20%；
- :func:`replay_bc_step`：独立的 masked CE 优化步（与 PPO 共享模型/优化器），
  梯度预算独立、**参数更新量**相对 PPO 上限 10%，并在 BC 后检查 anchor KL；
- :func:`tempo_samples_from_steps`：从可见 board 生成 turn/tier q50 拟合样本。

约束：
- 没有 torch 的机器仍可 import（torch 在损失函数内惰性导入）；
- 不读隐藏状态；``state_json`` 只允许验证端使用（本模块不把它写进特征）；
- 历史数据缺 mask/action/state 时**不补造**：缺字段直接判 invalid，不降级成 ready。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import os
from dataclasses import dataclass, field
from collections.abc import Mapping as _ABCMapping
from typing import Any, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from hsbg.az.train.common import N_ACTIONS, OBS_CARDS, OBS_FLOATS
from hsbg.az.train.version_lock import (
    AGENTS_BASELINE,
    RUNTIME_BASELINE,
    manifest_version_errors,
)
from hsbg.env.action_space_std import A_BUY, A_END, A_REFRESH, A_SELL, A_UPGRADE, N_SHOP
from hsbg.env.obs_std import (
    GLOBAL_FIELD_INDEX,
    GLOBAL_FIELD_SCALE,
    MINION_ATK,
    MINION_F,
    MINION_HP,
    MINION_PRESENT,
    SLICE_BOARD,
)

__all__ = [
    "BAN_TRINKET_DEFAULT",
    "QUALITY_LEVELS",
    "QUALITY_RANK",
    "REPLAY_SCHEMA",
    "ReplayBCConfig",
    "ReplayDataset",
    "ReplaySampler",
    "iter_replay_jsonl",
    "load_manifest",
    "load_replay_jsonl",
    "replay_bc_loss",
    "replay_bc_step",
    "sha256_file",
    "split_of_group",
    "tempo_samples_from_steps",
    "validate_episode",
    "validate_manifest",
]

REPLAY_SCHEMA = "hsbg.comp_replay.v1"
MANIFEST_SCHEMA = "hsbg.comp_replay.manifest.v1"
STEP_SCHEMA = "hsbg.comp_replay.step.v1"
BAN_TRINKET_DEFAULT = "BG36_MagicItem_414"

#: 设计 §4.1 的五级证据（从弱到强）
QUALITY_LEVELS: Tuple[str, ...] = (
    "owned_only",
    "offered_unknown_legal",
    "buyable_verified",
    "executed_verified",
    "trajectory_replayable",
)
QUALITY_RANK: Dict[str, int] = {q: i for i, q in enumerate(QUALITY_LEVELS)}

#: 可进 BC 的最低质量（设计 §4 第 5 级才完整可重放；执行级也可做单步 BC）
BC_MIN_QUALITY = "executed_verified"

#: 训练 split：只允许 train（val/test/evaluation 永不进梯度）
TRAIN_SPLIT = "train"


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _abs(base: str, p: str) -> str:
    if not p:
        return ""
    return p if os.path.isabs(p) else os.path.join(base, p)


def _finite(x: Any) -> bool:
    try:
        return bool(math.isfinite(float(x)))
    except (TypeError, ValueError):
        return False


def _iter_strings(obj: Any, *, _depth: int = 0) -> Iterator[str]:
    """递归产出 dict/list 里的字符串值（用于 ban 字符串核验）。"""
    if _depth > 12:
        return
    if isinstance(obj, dict):
        for v in obj.values():
            yield from _iter_strings(v, _depth=_depth + 1)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _iter_strings(v, _depth=_depth + 1)
    elif isinstance(obj, str):
        yield obj


def _scan_ban_obj(obj: Any, bans: Sequence[str], *, skip_key: str = "",
                  _depth: int = 0) -> List[str]:
    """递归查实际状态里的 ban ID；``skip_key``（rules.cfg）不算污染。"""
    hits: List[str] = []
    if _depth > 16:
        return hits
    if isinstance(obj, dict):
        for k, v in obj.items():
            if skip_key and str(k) == skip_key:
                continue
            hits.extend(_scan_ban_obj(v, bans, _depth=_depth + 1))
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            hits.extend(_scan_ban_obj(v, bans, _depth=_depth + 1))
    elif isinstance(obj, str):
        hits.extend(b for b in bans if b and b == obj)
    return hits


_BAN_RULE_RE = re.compile(r'"banned_trinkets"\s*:\s*\[[^\]]*\]')


def _state_may_contain_ban(state_text: str, bans: Sequence[str]) -> bool:
    """文本级快筛：ban 只出现在 rules ``banned_trinkets`` 时不算污染。

    320 局 capture 的 ``state_json`` 每步约 300KB；逐节点 Python 扫描 8 万步太慢，
    先用 C 级子串/正则判定，只有真正可疑才 JSON 解析 + ``_scan_ban_obj``。
    """
    if not isinstance(state_text, str) or not state_text:
        return False
    hit = [b for b in bans if b and b in state_text]
    if not hit:
        return False
    return any(b in _BAN_RULE_RE.sub('"banned_trinkets":[]', state_text)
               for b in hit)


def _banned_in_visible(step: Mapping[str, Any], bans: Sequence[str]) -> List[str]:
    """只在**可见/实际持有/恢复状态**里查 ban，不把 metadata 的 ban 列表当污染。

    ``state_json``/``view``/``player_json`` 是整段字符串：先按 JSON 解析并跳过
    ``cfg``（合法禁用列表），否则规则的 ban 列表会被误判为污染（B4/B7）。
    """
    hits: List[str] = []
    keys = ("visible", "board", "hand", "shop", "choices", "trinkets",
            "granted_trinkets", "buy", "card", "offer", "offers")
    for k in keys:
        if k not in step:
            continue
        vals = set(_iter_strings(step[k]))
        for b in bans:
            if b and b in vals:
                hits.append(f"{k}:{b}")
    # 整段状态/视图字符串：restore/grant/Orb 间接授予也要查
    for k in ("state_json", "pre_state_json", "post_state_json",
              "restored_state_json", "view", "player_json"):
        v = step.get(k)
        if not isinstance(v, str):
            continue
        if not _state_may_contain_ban(v, bans):
            continue
        try:
            obj = json.loads(v)
        except (TypeError, ValueError):
            obj = None
        if isinstance(obj, (dict, list, tuple)):
            found = _scan_ban_obj(obj, bans, skip_key="cfg")
        else:
            found = [b for b in bans if b and b in v]
        for b in found:
            hits.append(f"{k}:{b}")
    return hits


def _board_strength(features: Any, turn: int, tier: int) -> float:
    f = np.asarray(features, dtype=np.float32).reshape(-1)
    if f.size < OBS_FLOATS:
        return 0.0
    s = 0.0
    base = int(SLICE_BOARD.start)
    for i in range(7):
        off = base + i * int(MINION_F)
        if float(f[off + int(MINION_PRESENT)]) <= 0.0:
            continue
        s += max(0.0, float(f[off + int(MINION_ATK)])) \
            + max(0.0, float(f[off + int(MINION_HP)]))
    return float(s)


def _episode_comp_id(ep: Mapping[str, Any]) -> str:
    """episode 级 comp 归属；未见即空串（训练过滤会 fail-closed）。"""
    c = ep.get("comp")
    if isinstance(c, _ABCMapping):
        for k in ("target_id", "comp_id", "id", "comp"):
            if str(c.get(k, "") or "").strip():
                return str(c[k]).strip()
    for k in ("comp_id", "target_comp", "comp"):
        v = ep.get(k)
        if isinstance(v, (str, int)) and str(v).strip():
            return str(v).strip()
    return ""


def _episode_outcome(ep: Mapping[str, Any]) -> Optional[bool]:
    """显式成功/失败标签；None=未知（不能据此做正向 BC）。"""
    for k in ("episode_success", "success", "strict_success", "mastered"):
        if k in ep and ep.get(k) is not None:
            return bool(ep.get(k))
    out = str(ep.get("outcome", "") or "").lower()
    if out in ("success", "strict_success", "complete", "completed"):
        return True
    if out in ("failure", "fail", "failed", "aborted"):
        return False
    return None


# ══════════════════════════════════════════════════════════════════════
# 校验
# ══════════════════════════════════════════════════════════════════════
def _strict_mask(mask: Any, n_actions: int) -> tuple:
    """fail-closed mask 解析：只接受 bool 或数值 0/1；字符串/对象一律拒绝。

    旧实现 ``np.asarray(mask).astype(bool)`` 会把字符串 ``"0"`` 当成 True（B4）。
    返回 ``(bool_array_or_None, error_or_empty)``。
    """
    try:
        arr = np.asarray(mask)
    except (TypeError, ValueError) as exc:
        return None, f"mask 无法解析: {exc}"
    if arr.dtype.kind in ("U", "S", "O"):
        return None, f"mask dtype={arr.dtype} 非法（只允许 bool/0-1 数值，字符串不做真值转换）"
    arr = arr.reshape(-1)
    if arr.size != int(n_actions):
        return None, f"mask 维度 {arr.size} != {int(n_actions)}"
    if arr.dtype.kind == "b":
        return arr.astype(bool, copy=False), ""
    if arr.dtype.kind in ("i", "u"):
        if not np.isin(arr, (0, 1)).all():
            return None, "mask 含非 0/1 整数值"
        return arr.astype(bool), ""
    if arr.dtype.kind == "f":
        if not np.isfinite(arr).all():
            return None, "mask 含 NaN/Inf"
        if not np.isin(arr, (0.0, 1.0)).all():
            return None, "mask 含非 0/1 浮点值"
        return arr.astype(bool), ""
    return None, f"mask dtype={arr.dtype} 非法"


def validate_episode(ep: Mapping[str, Any], *,
                     ban_ids: Sequence[str] = (BAN_TRINKET_DEFAULT,),
                     require_ban_meta: bool = True,
                     require_trajectory: bool = False,
                     require_clean: bool = False,
                     require_resources: bool = True,
                     require_version: bool = False,
                     expected_runtime: str = RUNTIME_BASELINE) -> Dict[str, Any]:
    """单 episode schema/合法性校验；返回 ``{ok, errors, stats}``。

    fail-closed：缺 ``accepted``、缺 ``state_json``（trajectory 级）、缺资源字段的
    buy/upgrade、action 越界/不在 mask、ban 污染都会让 ``ok=False``。
    """
    errs: List[str] = []
    warns: List[str] = []
    if not [str(b) for b in ban_ids if str(b).strip()]:
        errs.append("ban_ids 为空（固定必禁 BG36_MagicItem_414 非可选）；缺 ban 证据必须拒绝")
    eid = str(ep.get("episode_id", "") or "")
    if not eid:
        errs.append("missing episode_id")
    if str(ep.get("schema", "") or "") not in ("", REPLAY_SCHEMA):
        errs.append(f"bad schema {ep.get('schema')!r}")
    for k in ("run_id", "original_game_id", "group_id", "seat", "split",
              "quality_level"):
        if k not in ep:
            errs.append(f"missing {k}")
    q = str(ep.get("quality_level", "") or "")
    if q and q not in QUALITY_RANK:
        errs.append(f"bad quality_level {q!r}")
    if require_trajectory and q != "trajectory_replayable":
        errs.append(f"quality_level={q!r} < trajectory_replayable")
    split = str(ep.get("split", "") or "")
    if split not in ("train", "val", "test", "evaluation", "unknown"):
        errs.append(f"bad split {split!r}")
    if split == "evaluation":
        warns.append("split=evaluation 只能作为 test")
    src = ep.get("source") or {}
    if require_ban_meta:
        bans = list((src.get("ban_ids") or []))
        for b in ban_ids:
            if b and b not in bans:
                errs.append(f"source.ban_ids 缺少 {b}")
    if require_clean:
        if not bool(ep.get("clean_verified", False)):
            errs.append("clean_verified=False")
        if str(src.get("verified_by", "") or "") != "engine":
            errs.append("clean 缺 engine 验证来源（source.verified_by!=engine）")
    if require_trajectory:
        if not str(src.get("path", "") or ""):
            errs.append("source.path 缺失（无法溯源）")
        if not str(src.get("sha256", "") or ""):
            errs.append("source.sha256 缺失（无法锁定源文件）")
        if "terminated" not in ep or "truncated" not in ep:
            errs.append("episode 缺 terminated/truncated（终局完整性未知）")
    # B2：无论是否 trajectory 级，原始 split=evaluation/test 都不能冒充 train/val
    orig = str(src.get("original_split", "") or "")
    if orig in ("evaluation", "test") and split in ("train", "val"):
        errs.append(f"原始 split={orig} 不能进 {split}")
    if require_version and str(ep.get("source", {}).get("build_number", "")
                               or "") == AGENTS_BASELINE \
            and str(expected_runtime) != AGENTS_BASELINE:
        errs.append(f"source.build_number={AGENTS_BASELINE} 不能冒充运行时")
    steps = ep.get("steps") or []
    if not isinstance(steps, list) or not steps:
        errs.append("steps 为空")
        steps = []
    n_ok = 0
    n_buys = 0
    for i, st in enumerate(steps):
        if not isinstance(st, _ABCMapping):
            errs.append(f"step[{i}] 不是对象")
            continue
        # 单 learner vs bot：两次 learner 决策之间有 bot/战斗动作，不能用
        # “pre==上一步 post”证明全大厅连续；逐步 state_json 自身才是验证基准。
        if require_trajectory and not st.get("pre_state_hash"):
            errs.append(f"step[{i}] 缺 pre_state_hash")
        if require_trajectory and not st.get("state_json"):
            errs.append(f"step[{i}] 缺 state_json（trajectory 级不可重放）")
        a = st.get("action")
        if a is None:
            errs.append(f"step[{i}] action 缺失")
            continue
        try:
            ai = int(a)
        except (TypeError, ValueError):
            errs.append(f"step[{i}] action 非整数")
            continue
        if ai < 0 or ai >= N_ACTIONS:
            errs.append(f"step[{i}] action 越界 {ai}")
            # 越界后**不得**再索引 mask
            continue
        # B4：executed/accepted 必须是**真实 bool True**（字符串/None 都不算）
        if st.get("executed") is not True:
            errs.append(f"step[{i}] executed 必须是 True（实际 apply 结果）")
        if "accepted" not in st:
            errs.append(f"step[{i}] 缺 accepted（必须由 apply 后真实结果写入）")
        elif st.get("accepted") is not True:
            errs.append(f"step[{i}] accepted 必须是 bool True，得到 {st.get('accepted')!r}")
        mask = st.get("mask")
        if mask is None:
            errs.append(f"step[{i}] mask 缺失")
        else:
            ma, merr = _strict_mask(mask, N_ACTIONS)
            if ma is None:
                errs.append(f"step[{i}] {merr}")
            elif not bool(ma[ai]):
                errs.append(f"step[{i}] action {ai} 不在 mask 内")
        feats = st.get("features")
        if feats is None:
            errs.append(f"step[{i}] features 缺失")
        else:
            fa = np.asarray(feats)
            if fa.reshape(-1).size != OBS_FLOATS:
                errs.append(f"step[{i}] features 维度 != {OBS_FLOATS}")
            elif not np.isfinite(fa.astype(np.float64)).all():
                errs.append(f"step[{i}] features 含 NaN/Inf")
        cards = st.get("cards")
        if cards is None:
            errs.append(f"step[{i}] cards 缺失")
        else:
            ca = np.asarray(cards).reshape(-1)
            if ca.size != OBS_CARDS:
                errs.append(f"step[{i}] cards 维度 != {OBS_CARDS}")
            elif not np.isfinite(ca.astype(np.float64)).all():
                errs.append(f"step[{i}] cards 含 NaN/Inf")
        hits = _banned_in_visible(st, ban_ids)
        if hits:
            errs.append(f"step[{i}] ban 污染: {hits}")
        # 资源守恒：buy/upgrade 的 cost+gold 必须齐全且有限（fail-closed）
        try:
            gb = st.get("gold_before")
            ga = st.get("gold_after")
            cost = st.get("cost")
            is_buy = ai == int(A_BUY) or A_BUY <= ai < A_BUY + N_SHOP
            if require_resources and (is_buy or ai == int(A_UPGRADE) or
                                      A_SELL <= ai < A_SELL + 7):
                if gb is None or ga is None or not (_finite(gb) and _finite(ga)):
                    errs.append(f"step[{i}] buy/upgrade 缺 finite gold_before/after")
                elif is_buy or ai == int(A_UPGRADE):
                    if cost is None or not _finite(cost):
                        errs.append(f"step[{i}] buy/upgrade 缺 finite cost")
                    else:
                        if abs((float(gb) - float(cost)) - float(ga)) > 1e-6:
                            errs.append(
                                f"step[{i}] 资源不守恒 gold {gb}-{cost}!={ga}")
                elif A_SELL <= ai < A_SELL + 7:
                    if float(ga) < float(gb) - 1e-6:
                        errs.append(f"step[{i}] sell 后金币反而下降")
            if is_buy:
                n_buys += 1
        except (TypeError, ValueError):
            errs.append(f"step[{i}] 资源字段非数值")
        n_ok += 1
    stats = {
        "steps": int(len(steps)),
        "valid_steps": int(n_ok),
        "quality_level": q,
        "quality_rank": int(QUALITY_RANK.get(q, -1)),
        "banned_hits": int(sum(1 for e in errs if "ban" in e)),
        "buys": int(n_buys),
        "clean_verified": bool(ep.get("clean_verified", False)),
    }
    return {"ok": not errs, "errors": errs, "warnings": warns, "stats": stats,
            "episode_id": eid}


def validate_manifest(manifest: Mapping[str, Any], *, manifest_path: str = "",
                      ban_ids: Sequence[str] = (BAN_TRINKET_DEFAULT,),
                      check_hashes: bool = True,
                      require_trajectory: bool = True,
                      require_clean: bool = False,
                      require_version: bool = True,
                      expected_runtime: str = RUNTIME_BASELINE,
                      engine: Any = None) -> Dict[str, Any]:
    """manifest + replay 文件级校验；返回可 JSON 化的报告（含 ``ok``）。"""
    base = os.path.dirname(os.path.abspath(manifest_path)) if manifest_path else ""
    errs: List[str] = []
    warns: List[str] = []
    if str(manifest.get("schema", "")) != MANIFEST_SCHEMA:
        errs.append(f"manifest.schema != {MANIFEST_SCHEMA}")
    errs.extend(manifest_version_errors(
        manifest, expected_runtime=expected_runtime, engine=engine,
        require=bool(require_version), check_hashes=bool(check_hashes),
        ban_ids=ban_ids))
    man_bans = [str(x) for x in (manifest.get("ban_ids") or [])]
    for b in ban_ids:
        if b and b not in man_bans:
            errs.append(f"manifest.ban_ids 缺少 {b}")
    _ver = manifest.get("version") or {}
    if isinstance(_ver, _ABCMapping):
        for b in ban_ids:
            if b and b not in [str(x) for x in (_ver.get("banned_trinkets") or [])]:
                errs.append(f"manifest.version.banned_trinkets 缺少 {b}")
    if not base:
        for k in ("replay_file", "tempo_curve"):
            p = str(manifest.get(k, "") or "")
            if p and not os.path.isabs(p):
                warns.append(f"{k} 是相对路径但未提供 manifest_path 基准")
    replay_path = _abs(base, str(manifest.get("replay_file", "") or ""))
    n_rows = 0
    episode_reports: List[Dict[str, Any]] = []
    seen_eid: Dict[str, int] = {}
    group_split: Dict[str, str] = {}
    outcome_by_id: Dict[str, Optional[bool]] = {}
    ban_hits = 0
    n_ok = 0
    if not replay_path or not os.path.isfile(replay_path):
        errs.append(f"replay_file 不存在: {replay_path!r}")
    else:
        if check_hashes:
            want = str(manifest.get("replay_sha256", "") or "")
            if want and sha256_file(replay_path) != want:
                errs.append("replay_sha256 不匹配")
        with open(replay_path, encoding="utf-8") as fh:
            for ln, line in enumerate(fh, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    ep = json.loads(line)
                except json.JSONDecodeError as exc:
                    errs.append(f"{replay_path}:{ln} JSON 解析失败: {exc}")
                    continue
                n_rows += 1
                ep.setdefault("_row", ln)
                rep = validate_episode(
                    ep, ban_ids=ban_ids, require_ban_meta=True,
                    require_trajectory=require_trajectory,
                    require_clean=require_clean,
                    expected_runtime=expected_runtime)
                eid = rep.get("episode_id") or f"row:{ep.get('_row')}"
                if eid in seen_eid:
                    rep["errors"].append(
                        f"episode_id 重复（首次 row {seen_eid[eid]}）")
                    rep["ok"] = False
                seen_eid[eid] = int(ep.get("_row", 0))
                # 只保留交叉校验需要的最小字段，避免把 29 GB episode 全留在内存
                outcome_by_id[eid] = _episode_outcome(ep)
                gid = str(ep.get("group_id", "") or "")
                sp = str(ep.get("split", "") or "")
                if gid and sp:
                    prev = group_split.get(gid)
                    if prev is not None and prev != sp:
                        rep["errors"].append(
                            f"同一 group {gid} 跨 split: {prev} vs {sp}")
                        rep["ok"] = False
                    group_split[gid] = "test" if sp == "evaluation" else sp
                if rep.get("stats", {}).get("banned_hits"):
                    ban_hits += int(rep["stats"]["banned_hits"])
                if not rep["ok"]:
                    errs.extend(f"{eid}: {e}" for e in rep["errors"])
                n_ok += int(bool(rep["ok"]))
                episode_reports.append(rep)
    # comp 完成度统计（manifest 自报的 comps 与 replay 行交叉）
    comp_reports: Dict[str, Any] = {}
    for cid, comp in dict(manifest.get("comps") or {}).items():
        ids = [str(x) for x in (comp.get("replay_episode_ids")
                                or comp.get("success_episode_ids") or [])]
        present = [i for i in ids if i in outcome_by_id]
        success_ids = [str(x) for x in (comp.get("success_episode_ids") or [])]
        not_strict = [i for i in success_ids
                      if not bool(outcome_by_id.get(i))]
        comp_reports[str(cid)] = {
            "candidate_status": str(comp.get("candidate_status", "") or ""),
            "claimed_episodes": len(ids),
            "present_episodes": len(present),
            "missing_episodes": len(ids) - len(present),
            "success_episodes_not_strict": len(not_strict),
        }
        if len(present) != len(ids):
            errs.append(f"comp {cid} 引用了不存在的 replay episode")
        if not_strict and str(comp.get("candidate_status", "")) == "replay_ready":
            errs.append(f"comp {cid} success_episode_ids 含未标记 success 的 episode")
        if str(comp.get("candidate_status", "")) == "replay_ready":
            if int(comp.get("success_episodes", 0) or 0) < 20:
                errs.append(f"comp {cid} replay_ready 但 success_episodes<20")
            if int(comp.get("strict_success_lobbies", 0) or 0) < 20:
                errs.append(f"comp {cid} replay_ready 但 strict_success_lobbies<20")
            if int(comp.get("val_episodes", 0) or 0) < 20:
                errs.append(f"comp {cid} replay_ready 但 val_episodes<20")
            if float(comp.get("complete_rate", 0.0) or 0.0) < 0.999999:
                errs.append(f"comp {cid} replay_ready 但 complete_rate<1")
            if int(comp.get("illegal", 0) or 0) != 0:
                errs.append(f"comp {cid} illegal!=0")
            if int(comp.get("ban_hits", 0) or 0) != 0:
                errs.append(f"comp {cid} ban_hits!=0")
            if not bool(comp.get("engine_verified", False)):
                errs.append(f"comp {cid} replay_ready 但无引擎验证")
            if bool(comp.get("encoding_uncertain", False)):
                errs.append(f"comp {cid} replay_ready 但 encoding_uncertain")
    stats = {
        "episodes": int(n_rows),
        "valid_episodes": int(n_ok),
        "invalid_episodes": int(n_rows - n_ok),
        "groups": int(len(group_split)),
        "ban_hits": int(ban_hits),
        "splits": {s: sum(1 for v in group_split.values() if v == s)
                   for s in ("train", "val", "test")},
    }
    return {
        "schema": "hsbg.comp_replay.validate.v1",
        "ok": not errs,
        "errors": errs,
        "warnings": warns,
        "stats": stats,
        "comps": comp_reports,
        "episodes": episode_reports,
    }


# ══════════════════════════════════════════════════════════════════════
# 载入 / split / 采样
# ══════════════════════════════════════════════════════════════════════
def split_of_group(group_id: Any, *, train: float = 0.8, val: float = 0.1) -> str:
    """按 group_id 的 sha1 稳定分 80/10/10（同原局不跨 split）。"""
    h = int(hashlib.sha1(str(group_id).encode("utf-8")).hexdigest()[:8], 16)
    u = h / float(0xFFFFFFFF)
    if u < float(train):
        return "train"
    if u < float(train) + float(val):
        return "val"
    return "test"


def load_manifest(path: str) -> Dict[str, Any]:
    with open(path, encoding="utf-8") as fh:
        m = json.load(fh)
    m["_path"] = os.path.abspath(path)
    m["_dir"] = os.path.dirname(os.path.abspath(path))
    return m


#: replay JSONL 解析缓存：320 局 ≈ 30GB，validate 会多次 load（manifest 校验 +
#: 引擎重放）；按 (abspath,size,mtime) 缓存，避免重复解析/读盘。
_REPLAY_CACHE: Dict[tuple, List[Dict[str, Any]]] = {}


def iter_replay_jsonl(path: str, *, skip_blank: bool = True
                      ) -> Iterator[Dict[str, Any]]:
    """**流式**逐行解析 replay JSONL（单行一局；不把 29 GB 全量读入内存）。

    B15 V2：训练/校验/coverage 都必须能在大文件上跑；需要全量列表的旧调用点
    仍可用 :func:`load_replay_jsonl`（显式选择，不作为默认）。
    """
    with open(path, encoding="utf-8") as fh:
        for ln, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                if skip_blank:
                    continue
                raise ValueError(f"{path}:{ln} 空行")
            try:
                yield json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{ln} JSON 解析失败: {exc}") from exc


def load_replay_jsonl(path: str) -> List[Dict[str, Any]]:
    """全量载入（**仅限小文件/显式兼容路径**；29 GB capture 请用流式）。"""
    try:
        ap = os.path.abspath(path)
        st = os.stat(ap)
        key = (ap, int(st.st_size), int(st.st_mtime_ns))
    except OSError:
        key = None
    if key is not None and key in _REPLAY_CACHE:
        return _REPLAY_CACHE[key]
    out: List[Dict[str, Any]] = list(iter_replay_jsonl(path))
    if key is not None:
        _REPLAY_CACHE[key] = out
    return out


@dataclass
class ReplayBCConfig:
    """replay BC 独立步配置（设计 §8：BC 0.001 起，上限 0.004）。"""

    coef: float = 0.001
    coef_max: float = 0.004
    batch_size: int = 128
    #: 额外 BC 对共享主干的梯度范数上限 = ratio * 本步 PPO 梯度范数
    grad_ratio: float = 0.10
    #: 小 PPO 梯度时的绝对上限（防 0 梯度把比例放大成无穷）
    abs_grad_cap: float = 1.0
    #: **参数更新量**上限 = update_ratio * PPO 本步参数更新量（真实回退校验）
    update_ratio: float = 0.10
    #: ppo_update_norm 缺失/<=0 时拒绝 BC step（fail-closed，不靠梯度 clip 猜）
    require_ppo_update_norm: bool = True
    #: BC 后 anchor KL 上限；超过则回滚本步（None=不做 anchor 检查）
    max_anchor_kl: float = 0.02
    min_quality: str = BC_MIN_QUALITY
    #: 按 episode 均衡（True，默认）还是按 step 数（False，仅对照）
    episode_balanced: bool = True
    #: 首 warmup_frac 窗口线性升温（设计 §8：首 10% 从 0 -> coef）
    warmup_frac: float = 0.10
    #: free consolidation 起点（>= 该进度后 BC 降到 coef_free）
    free_frac: float = 0.75
    coef_free: float = 0.0005

    def coef_at(self, progress: float) -> float:
        """课程进度 -> 本步实际 BC 系数（warmup 升温 / free 阶段降低）。"""
        p = max(0.0, min(1.0, float(progress)))
        if p < float(self.warmup_frac) and float(self.warmup_frac) > 0.0:
            return float(self.coef) * (p / float(self.warmup_frac))
        if p >= float(self.free_frac):
            return min(float(self.coef), float(self.coef_free))
        return float(self.coef)

    def validate(self) -> "ReplayBCConfig":
        if not _finite(self.coef) or float(self.coef) < 0.0:
            raise ValueError(f"replay_bc_coef 必须有限且 >= 0，得到 {self.coef!r}")
        if float(self.coef) > float(self.coef_max):
            raise ValueError(f"replay_bc_coef({self.coef}) 超过上限 {self.coef_max}")
        if float(self.grad_ratio) < 0.0:
            raise ValueError("grad_ratio 必须 >= 0")
        if not (0.0 < float(self.update_ratio) <= 1.0):
            raise ValueError("update_ratio 必须在 (0,1]")
        if float(self.max_anchor_kl) <= 0.0:
            raise ValueError("max_anchor_kl 必须 > 0（或显式关闭该检查）")
        if str(self.min_quality) not in QUALITY_RANK:
            raise ValueError(f"min_quality 非法: {self.min_quality!r}")
        return self


@dataclass
class ReplayDataset:
    """可训练 replay step 的 SoA 视图（按 group split 隔离）。"""

    features: np.ndarray
    cards: np.ndarray
    masks: np.ndarray
    actions: np.ndarray
    episode_ids: np.ndarray
    groups: np.ndarray
    split: np.ndarray
    quality: np.ndarray
    origin: np.ndarray
    comp_ids: np.ndarray
    episodes: List[Dict[str, Any]] = field(default_factory=list)
    meta: Dict[str, Any] = field(default_factory=dict)
    #: True（默认）= 每局总权重相同；False = 按 step 数（仅对照）
    episode_balanced: bool = True

    def __len__(self) -> int:
        return int(len(self.actions))

    # ── 载入 ─────────────────────────────────────────────────────────
    @classmethod
    def from_manifest(cls, manifest_path: str, *,
                      split: Optional[str] = TRAIN_SPLIT,
                      min_quality: str = BC_MIN_QUALITY,
                      target_comp: str = "",
                      mastered: Sequence[str] = (),
                      require_ready_target: bool = True,
                      allow_feasible_seed: bool = True,
                      require_success: bool = False,
                      check_hashes: bool = True,
                      strict: bool = True,
                      require_clean: bool = True,
                      expected_runtime: str = RUNTIME_BASELINE,
                      engine: Any = None) -> "ReplayDataset":
        """载入训练 step；默认**只收 split=train**，并在载入前完整校验。

        ``strict=True``：先跑 :func:`validate_manifest`，有任何 error 直接抛错，
        绝不把 invalid 数据静默降级成可训练。``split=None`` 仅供 schema 测试。

        B15 V2（用户 2026-11-17 口径）：

        - ``allow_feasible_seed=True``（默认）：``candidate_status=feasible_seed``
          也可载入；不再是 ``replay_ready`` 独占。
        - ``require_success=False``（默认）：不再用 ``_episode_outcome is True``
          过滤整局；只要 step 是 ``executed/accepted`` 且合法即可。旧 strict 路径
          可显式传 ``require_success=True``。
        """
        m = load_manifest(manifest_path)
        base = str(m["_dir"])
        if str(target_comp) and bool(require_ready_target):
            _c = dict(m.get("comps") or {}).get(str(target_comp)) or {}
            _ready = {"replay_ready"}
            if bool(allow_feasible_seed):
                _ready.add("feasible_seed")
            if str(_c.get("candidate_status", "")) not in _ready:
                raise ValueError(
                    f"target_comp={target_comp!r} status="
                    f"{_c.get('candidate_status')!r} 不在 {sorted(_ready)}，"
                    "拒绝把未就绪 comp 的 replay 载入训练")
        if strict:
            # B7：强制必禁 ID 是代码常量，不能由 manifest 自报列表替代/削减
            rep = validate_manifest(
                m, manifest_path=manifest_path,
                ban_ids=[BAN_TRINKET_DEFAULT],
                check_hashes=check_hashes,
                require_trajectory=(str(min_quality) == "trajectory_replayable"),
                require_clean=bool(require_clean),
                require_version=True, expected_runtime=expected_runtime,
                engine=engine)
            if not rep["ok"]:
                raise ValueError(
                    "replay manifest 校验失败（fail-closed）："
                    + "; ".join(rep["errors"][:8]))
        replay_path = _abs(base, str(m.get("replay_file", "") or ""))
        if not replay_path or not os.path.isfile(replay_path):
            raise FileNotFoundError(f"replay_file 不存在: {replay_path!r}")
        if check_hashes:
            want = str(m.get("replay_sha256", "") or "")
            if want and sha256_file(replay_path) != want:
                raise ValueError("replay_sha256 不匹配（拒绝加载被改写的 replay）")
        min_rank = QUALITY_RANK[str(min_quality)]
        success_ids = set()
        for _comp in dict(m.get("comps") or {}).values():
            success_ids.update(str(x) for x in (
                _comp.get("success_episode_ids") or []))
        feats: List[np.ndarray] = []
        cards: List[np.ndarray] = []
        masks: List[np.ndarray] = []
        acts: List[int] = []
        ep_ids: List[int] = []
        groups: List[str] = []
        splits: List[str] = []
        quals: List[str] = []
        origins: List[str] = []
        comps: List[str] = []
        eps: List[Dict[str, Any]] = []
        skipped = {"quality": 0, "split": 0, "bad_step": 0, "comp": 0,
                   "failed_episode": 0, "unconfirmed_episode": 0,
                   "original_split": 0}
        for ep in iter_replay_jsonl(replay_path):
            q = str(ep.get("quality_level", "") or "")
            if QUALITY_RANK.get(q, -1) < min_rank:
                skipped["quality"] += 1
                continue
            # B2：正向 BC 只收**明确成功**的轨迹；失败/未知一律不进正向动作 BC。
            # B15 V2：strict_success=0 的 feasible_seed 轨迹也要能训练 ——
            # require_success=False（默认）时只按 step 级 executed/accepted 过滤。
            if bool(require_success):
                outcome = _episode_outcome(ep)
                if outcome is not True:
                    skipped["failed_episode" if outcome is False
                            else "unconfirmed_episode"] += 1
                    continue
            src = ep.get("source") or {}
            orig = str(src.get("original_split", "") or "")
            gid = str(ep.get("group_id", ep.get("original_game_id", "")))
            declared = str(ep.get("split", "") or "")
            if declared == "evaluation":
                sp = "test"
            elif declared in ("train", "val", "test"):
                sp = declared
            else:
                sp = split_of_group(gid)
            # 默认训练只收 train；原始 evaluation/test 永不进 train/val（无需
            # require_trajectory 也生效，堵住“默认 loader 泄漏原 evaluation”）
            if orig in ("evaluation", "test") and sp in ("train", "val"):
                skipped["original_split"] += 1
                continue
            if split is not None and sp != str(split):
                skipped["split"] += 1
                continue
            ep_comp = _episode_comp_id(ep)
            _allowed_comps = {str(target_comp)} | {str(x) for x in mastered if x}
            if str(target_comp):
                if not ep_comp:
                    # 未知 comp 不能冒充 general/active
                    skipped["comp"] += 1
                    continue
                if ep_comp not in _allowed_comps:
                    # active + 已 mastered 可保留（30% 旧 comp 回放）；其它过滤
                    skipped["comp"] += 1
                    continue
            ep_ok_any = False
            for st in ep.get("steps") or []:
                if st.get("executed") is not True or st.get("accepted") is not True:
                    skipped["bad_step"] += 1
                    continue
                st_comp = str(st.get("comp_id", "") or "") or ep_comp
                if str(target_comp) and (not st_comp
                                         or st_comp not in _allowed_comps):
                    skipped["comp"] += 1
                    continue
                try:
                    f = np.asarray(st.get("features"), dtype=np.float32).reshape(-1)
                    c = np.asarray(st.get("cards"), dtype=np.int64).reshape(-1)
                    mk = np.asarray(st.get("mask"), dtype=bool).reshape(-1)
                    a = int(st.get("action"))
                except (TypeError, ValueError):
                    skipped["bad_step"] += 1
                    continue
                if not (0 <= a < N_ACTIONS) or (
                        f.size != OBS_FLOATS or c.size != OBS_CARDS
                        or mk.size != N_ACTIONS or not bool(mk[a])):
                    skipped["bad_step"] += 1
                    continue
                if (a == int(A_UPGRADE) and success_ids
                        and str(ep.get("episode_id", "")) not in success_ids):
                    # 坏升级/未完成轨迹的升级动作不复制；只留作离线诊断
                    skipped["unqualified_upgrade"] = skipped.get(
                        "unqualified_upgrade", 0) + 1
                    continue
                feats.append(f)
                cards.append(c)
                masks.append(mk)
                acts.append(a)
                ep_ids.append(len(eps))
                groups.append(gid)
                splits.append(sp)
                quals.append(q)
                origins.append(str(st.get("origin", "historical")))
                comps.append(st_comp)
                ep_ok_any = True
            if ep_ok_any:
                eps.append(ep)
        if not eps:
            raise ValueError(
                f"manifest 中没有可训练 replay episode（split={split!r}, "
                f"min_quality={min_quality}, target_comp={target_comp!r}, "
                f"skipped={skipped}）")
        ds = cls(
            features=np.stack(feats).astype(np.float32),
            cards=np.stack(cards).astype(np.int16),
            masks=np.stack(masks).astype(bool),
            actions=np.asarray(acts, dtype=np.int64),
            episode_ids=np.asarray(ep_ids, dtype=np.int32),
            groups=np.asarray(groups, dtype=object),
            split=np.asarray(splits, dtype=object),
            quality=np.asarray(quals, dtype=object),
            origin=np.asarray(origins, dtype=object),
            comp_ids=np.asarray(comps, dtype=object),
            episodes=eps,
            meta={"manifest": os.path.abspath(manifest_path),
                  "min_quality": str(min_quality), "target_comp": str(target_comp),
                  "split": str(split), "skipped": skipped,
                  "schema": str(m.get("schema", ""))},
        )
        return ds

    # ── 统计 / 采样 ──────────────────────────────────────────────────
    def episode_lengths(self) -> np.ndarray:
        counts = np.bincount(self.episode_ids,
                             minlength=max(1, len(self.episodes)))
        return counts.astype(np.float64)

    def sample_weights(self) -> np.ndarray:
        """每 step 的采样权重（episode 均衡时每局总权重相同）。"""
        counts = self.episode_lengths()
        per_step = np.zeros_like(counts)
        nz = counts > 0
        if nz.any():
            if self.episode_balanced:
                per_step[nz] = 1.0 / counts[nz]
            else:
                per_step[nz] = 1.0
        w = per_step[self.episode_ids]
        s = float(w.sum())
        return (w / s) if s > 0 else np.ones(len(self)) / max(len(self), 1)

    def sample_indices(self, rng: np.random.Generator,
                       batch_size: int) -> np.ndarray:
        n = min(int(batch_size), len(self))
        if n <= 0:
            return np.zeros(0, dtype=np.int64)
        p = self.sample_weights()
        return rng.choice(len(self), size=int(n), replace=len(self) < int(batch_size),
                          p=p).astype(np.int64)

    def summary(self) -> Dict[str, Any]:
        counts = self.episode_lengths()
        out = {
            "samples": int(len(self)),
            "episodes": int(len(self.episodes)),
            "groups": int(len(set(str(g) for g in self.groups))),
            "steps_per_episode_mean": float(counts.mean()) if counts.size else 0.0,
            "quality": {q: int((self.quality == q).sum()) for q in QUALITY_LEVELS},
            "split": {s: int((self.split == s).sum())
                      for s in sorted(set(str(x) for x in self.split))},
            "origin": {o: int((self.origin == o).sum())
                       for o in sorted(set(str(x) for x in self.origin))},
            "comps": {c: int((self.comp_ids == c).sum())
                      for c in sorted(set(str(x) for x in self.comp_ids))},
            "meta": dict(self.meta),
        }
        return out

    def tempo_samples(self) -> List[Dict[str, Any]]:
        """从可见 board 生成 tempo 拟合样本（只用于训练 split）。"""
        out: List[Dict[str, Any]] = []
        for i in range(len(self)):
            if str(self.split[i]) != "train":
                continue
            f = self.features[i]
            turn = int(round(float(f[int(GLOBAL_FIELD_INDEX["turn"])])
                             * float(GLOBAL_FIELD_SCALE["turn"])))
            tier = int(round(float(f[int(GLOBAL_FIELD_INDEX["tier"])])
                             * float(GLOBAL_FIELD_SCALE["tier"])))
            out.append({"game_id": str(self.groups[i]), "turn": turn,
                        "tier": tier,
                        "strength": _board_strength(f, turn, tier)})
        return out


class ReplaySampler:
    """课程采样：当前 comp 50% / 已 mastered 30% / 通用 20%。

    缺失的桶把配额重分配给仍有样本的桶（首套没有旧 comp -> 30% 给通用），
    绝不用别的 comp 冒充 active。
    """

    def __init__(self, *, active_frac: float = 0.50, mastered_frac: float = 0.30,
                 general_frac: float = 0.20) -> None:
        s = float(active_frac) + float(mastered_frac) + float(general_frac)
        if not (0.999 < s < 1.001):
            raise ValueError("采样比例之和必须为 1")
        self.active_frac = float(active_frac)
        self.mastered_frac = float(mastered_frac)
        self.general_frac = float(general_frac)

    @staticmethod
    def _bucket_masks(ds: ReplayDataset, active_comp: str,
                      mastered: Sequence[str]) -> Dict[str, np.ndarray]:
        comps = np.asarray([str(x) for x in ds.comp_ids], dtype=object)
        active = np.asarray([bool(active_comp) and c == str(active_comp)
                             for c in comps], dtype=bool)
        master_set = {str(x) for x in mastered if str(x)}
        master = np.asarray([c in master_set and not a
                             for c, a in zip(comps, active)], dtype=bool)
        general = ~(active | master)
        return {"active": active, "mastered": master, "general": general}

    def sample_indices(self, dataset: ReplayDataset, rng: np.random.Generator,
                       batch_size: int, *, active_comp: str = "",
                       mastered: Sequence[str] = ()) -> np.ndarray:
        n = min(int(batch_size), len(dataset))
        if n <= 0:
            return np.zeros(0, dtype=np.int64)
        masks = self._bucket_masks(dataset, active_comp, mastered)
        counts = {k: int(v.sum()) for k, v in masks.items()}
        quotas = {"active": self.active_frac, "mastered": self.mastered_frac,
                  "general": self.general_frac}
        # 缺失桶的配额**明确归给 general**（首套无旧 comp => 50:50 active:general，
        # 而不是把 50:20 按比例重归成 ~71:29）；general 也缺 -> 全给 active。
        avail = dict(quotas)
        moved = 0.0
        for k in ("active", "mastered"):
            if counts[k] <= 0:
                moved += avail[k]
                avail[k] = 0.0
        if counts["general"] <= 0:
            moved += avail["general"]
            avail["general"] = 0.0
        if moved > 0.0:
            # 设计 §7：首套没有旧 comp 时，mastered 的 30% 明确给 general（50:50）
            if counts["general"] > 0:
                avail["general"] += moved
            elif avail["active"] > 0.0:
                avail["active"] += moved
        avail = {k: v for k, v in avail.items() if v > 0.0}
        if not avail:
            return dataset.sample_indices(rng, n)
        total = sum(avail.values())
        alloc = {k: int(round(n * v / total)) for k, v in avail.items()}
        # 修正四舍五入误差
        while sum(alloc.values()) < n:
            k = max(avail, key=lambda x: counts[x])
            alloc[k] += 1
        while sum(alloc.values()) > n:
            k = max(alloc, key=lambda x: alloc[x])
            alloc[k] = max(0, alloc[k] - 1)
        base_w = dataset.sample_weights()
        out: List[np.ndarray] = []
        for k, m in masks.items():
            take = int(alloc.get(k, 0))
            if take <= 0 or not m.any():
                continue
            idx = np.flatnonzero(m)
            p = base_w[idx]
            p = p / p.sum() if p.sum() > 0 else None
            out.append(rng.choice(idx, size=take,
                                  replace=take > idx.size, p=p).astype(np.int64))
        if not out:
            return dataset.sample_indices(rng, n)
        idx_all = np.concatenate(out)
        rng.shuffle(idx_all)
        return idx_all.astype(np.int64)


def tempo_samples_from_steps(steps: Iterable[Mapping[str, Any]],
                             *, group_id: Any = "") -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for st in steps:
        f = st.get("features")
        if f is None:
            continue
        fa = np.asarray(f, dtype=np.float32).reshape(-1)
        if fa.size != OBS_FLOATS:
            continue
        turn = int(round(float(fa[int(GLOBAL_FIELD_INDEX["turn"])])
                         * float(GLOBAL_FIELD_SCALE["turn"])))
        tier = int(round(float(fa[int(GLOBAL_FIELD_INDEX["tier"])])
                         * float(GLOBAL_FIELD_SCALE["tier"])))
        out.append({"game_id": str(group_id), "turn": turn, "tier": tier,
                    "strength": _board_strength(fa, turn, tier)})
    return out


# ══════════════════════════════════════════════════════════════════════
# masked BC（torch 惰性）
# ══════════════════════════════════════════════════════════════════════
def _masked_log_softmax(logits: Any, mask: Any) -> Any:
    import torch  # noqa: PLC0415
    neg = torch.finfo(logits.dtype).min
    masked = torch.where(mask.bool(), logits, torch.full_like(logits, neg))
    return torch.log_softmax(masked, dim=-1)


def _default_forward():
    """惰性解析现有 forward 接口（B1：entity_model 没有 ``forward_model``）。"""
    from hsbg.az.train.ppo import forward_model  # noqa: PLC0415
    return forward_model


def replay_bc_loss(model: Any, batch: Dict[str, np.ndarray], *,
                   weights: Optional[np.ndarray] = None,
                   forward: Any = None) -> Tuple[Any, Dict[str, float]]:
    """masked CE（raw logits）——按 **episode 均衡** 权重归一。

    B15 V2：``label_kinds`` 里出现 ``preference`` 时立即报错 —— 成对偏好是 off-policy
    监督，必须走独立的 preference 损失，不得混进硬 CE（类型隔离）。
    """
    import torch  # noqa: PLC0415
    from hsbg.az.train.target_samples import assert_no_preference  # noqa: PLC0415

    assert_no_preference(batch)

    fwd = forward or _default_forward()
    dev = next(model.parameters()).device
    x = torch.from_numpy(np.ascontiguousarray(batch["features"])).to(dev)
    c = torch.from_numpy(np.ascontiguousarray(
        np.asarray(batch["cards"], dtype=np.int64))).to(dev)
    m = torch.from_numpy(np.ascontiguousarray(
        np.asarray(batch["masks"], dtype=bool))).to(dev)
    a = torch.from_numpy(np.ascontiguousarray(
        np.asarray(batch["actions"], dtype=np.int64))).to(dev)
    out = fwd(model, x, c, m)
    logits = out[0] if isinstance(out, (tuple, list)) else out
    logits = logits.float()
    logp = _masked_log_softmax(logits, m)
    nll = -logp.gather(1, a.unsqueeze(1)).squeeze(1)
    if weights is None:
        w = torch.ones_like(nll)
    else:
        w = torch.from_numpy(np.ascontiguousarray(
            np.asarray(weights, dtype=np.float32))).to(dev)
    loss = (nll * w).sum() / w.sum().clamp_min(1e-12)
    with torch.no_grad():
        pred = logp.argmax(dim=-1)
        top1 = float((pred == a).float().mean().cpu())
        legal = float(m.gather(1, a.unsqueeze(1)).float().mean().cpu())
    return loss, {"replay_bc_loss": float(loss.detach().cpu()),
                  "replay_bc_n": float(len(a)), "replay_bc_top1": top1,
                  "replay_bc_legal": legal}


def _param_snapshot(model: Any) -> Dict[str, Any]:
    return {name: p.detach().clone()
            for name, p in model.named_parameters() if p.requires_grad}


def _restore_params(model: Any, snap: Mapping[str, Any]) -> None:
    import torch  # noqa: PLC0415
    with torch.no_grad():
        for name, p in model.named_parameters():
            if name in snap:
                p.copy_(snap[name])


def _param_update_norm(model: Any, snap: Mapping[str, Any]) -> float:
    """参数更新 L2 范数；任何 NaN/Inf 差值必须返回 NaN（不能被 max(0,·) 归零）。

    旧实现 ``math.sqrt(max(0.0, total))``：``total=NaN`` 时 ``max`` 返回 0.0，
    NaN 更新会伪装成“零更新”绕过预算（B8 实测反例）。
    """
    total = 0.0
    for name, p in model.named_parameters():
        if name not in snap:
            continue
        d = (p.detach().float() - snap[name].float()).reshape(-1)
        if d.numel() == 0:
            continue
        if not bool(d.isfinite().all().item()):
            return float("nan")
        part = float(d.pow(2).sum().cpu())
        total += part
    if not math.isfinite(total) or total < 0.0:
        return float("nan")
    return float(math.sqrt(total))


def _anchor_kl(model: Any, anchor_model: Any, batch: Mapping[str, np.ndarray],
               forward: Any) -> Optional[float]:
    """masked KL(pi_anchor || pi_theta) 在当前 BC batch 上的均值（设计 §8 方向）。

    两个前向必须用**不同权重**（model / anchor_model）；trainer 侧 forward 若忽略
    传入的 model 就会退化成 KL=0（B8 反例）。
    """
    if anchor_model is None:
        return None
    import torch  # noqa: PLC0415
    dev = next(model.parameters()).device
    x = torch.from_numpy(np.ascontiguousarray(batch["features"])).to(dev)
    c = torch.from_numpy(np.ascontiguousarray(
        np.asarray(batch["cards"], dtype=np.int64))).to(dev)
    m = torch.from_numpy(np.ascontiguousarray(
        np.asarray(batch["masks"], dtype=bool))).to(dev)
    with torch.no_grad():
        lo = forward(model, x, c, m)
        la = forward(anchor_model, x, c, m)
        lo = (lo[0] if isinstance(lo, (tuple, list)) else lo).float()
        la = (la[0] if isinstance(la, (tuple, list)) else la).float()
        lp = _masked_log_softmax(lo, m)
        lq = _masked_log_softmax(la, m)
        # KL(q||p) = Σ q (log q − log p)，q=anchor
        kl = (lq.exp() * (lq - lp)).sum(dim=-1)
        val = float(kl.mean().detach().cpu())
        return val if math.isfinite(val) else None


def replay_bc_step(
    model: Any,
    dataset: ReplayDataset,
    optimizer: Any,
    rng: np.random.Generator,
    *,
    config: Optional[ReplayBCConfig] = None,
    ppo_grad_norm: float = 0.0,
    ppo_update_norm: float = 0.0,
    forward: Any = None,
    batch_size: Optional[int] = None,
    progress: float = 0.0,
    sampler: Optional[ReplaySampler] = None,
    active_comp: str = "",
    mastered: Sequence[str] = (),
    anchor_model: Any = None,
) -> Dict[str, Any]:
    """执行一次**独立** replay BC 优化步。

    - ``coef=0`` / 数据集为空 -> 不建图、不动 optimizer，返回 ``step_taken=False``；
    - ``progress``：课程进度（warmup 升温 / free 阶段降低，见 ``coef_at``）；
    - 梯度按 ``min(abs_grad_cap, grad_ratio * ppo_grad_norm)`` clip；
    - **参数更新量**必须 <= ``update_ratio * ppo_update_norm``；超过或 PPO 更新量
      未知 -> 回滚本步（不靠 Adam 的局部梯度 clip 冒充 10% 预算）；
    - 提供 ``anchor_model`` 时，BC 后 anchor KL > ``max_anchor_kl`` 也回滚本步。
    """
    cfg = (config or ReplayBCConfig()).validate()
    coef = cfg.coef_at(progress)
    if float(coef) <= 0.0 or len(dataset) == 0:
        return {"replay_bc_step": 0.0, "step_taken": False,
                "replay_bc_coef": float(coef)}
    if bool(cfg.require_ppo_update_norm) and not (
            _finite(ppo_update_norm) and float(ppo_update_norm) > 0.0):
        return {"replay_bc_step": 0.0, "step_taken": False,
                "replay_bc_coef": float(coef), "replay_bc_reverted": 1.0,
                "replay_bc_revert_reason": "missing_ppo_update_norm"}
    import torch  # noqa: PLC0415
    n = int(batch_size or cfg.batch_size)
    if sampler is not None:
        idx = sampler.sample_indices(dataset, rng, n, active_comp=active_comp,
                                     mastered=mastered)
    else:
        idx = dataset.sample_indices(rng, n)
    if idx.size == 0:
        return {"replay_bc_step": 0.0, "step_taken": False,
                "replay_bc_coef": float(coef)}
    if sampler is not None:
        # sampler 已按 comp/episode 均衡；这里不再乘 episode 权重，避免长局二次降权
        w = np.ones(len(idx), dtype=np.float32)
    else:
        w = dataset.sample_weights()[idx]
        if not cfg.episode_balanced:
            w = np.ones_like(w)
    batch = {"features": dataset.features[idx], "cards": dataset.cards[idx],
             "masks": dataset.masks[idx], "actions": dataset.actions[idx]}
    fwd = forward or _default_forward()
    import copy as _copy  # noqa: PLC0415
    snap = _param_snapshot(model)
    # B8：事务回退必须同时恢复 optimizer（Adam moments/step），否则被拒绝的 BC
    # 仍会污染后续 PPO 的 optimizer 状态。
    opt_snap = _copy.deepcopy(optimizer.state_dict())
    optimizer.zero_grad(set_to_none=True)
    loss, stats = replay_bc_loss(model, batch, weights=w, forward=fwd)
    (float(coef) * loss).backward()
    try:
        gnorm = float(torch.nn.utils.clip_grad_norm_(
            [p for p in model.parameters() if p.requires_grad],
            max_norm=float(cfg.abs_grad_cap)))
    except (RuntimeError, ValueError):
        gnorm = float("nan")
    cap = float(cfg.abs_grad_cap)
    if float(ppo_grad_norm) > 0.0 and math.isfinite(float(ppo_grad_norm)):
        cap = min(cap, max(1e-6, float(cfg.grad_ratio) * float(ppo_grad_norm)))
        torch.nn.utils.clip_grad_norm_(
            [p for p in model.parameters() if p.requires_grad], max_norm=cap)
    optimizer.step()
    update_norm = _param_update_norm(model, snap)
    budget = (float(cfg.update_ratio) * float(ppo_update_norm)
              if _finite(ppo_update_norm) and float(ppo_update_norm) > 0.0 else 0.0)
    reverted = False
    reason = ""
    if not math.isfinite(update_norm):
        # NaN/Inf 参数更新量：fail-closed（`>` 对 NaN 为 False，不能靠比较）
        reverted = True
        reason = "nonfinite_update"
    elif bool(cfg.require_ppo_update_norm) and update_norm > budget + 1e-12:
        reverted = True
        reason = "update_ratio_exceeded"
    anchor_kl = None
    if not reverted and anchor_model is not None and anchor_model is not model:
        anchor_kl = _anchor_kl(model, anchor_model, batch, fwd)
        if anchor_kl is None:
            reverted = True
            reason = "anchor_kl_nonfinite"
        elif anchor_kl > float(cfg.max_anchor_kl):
            reverted = True
            reason = "anchor_kl_exceeded"
    if reverted:
        _restore_params(model, snap)
        optimizer.load_state_dict(opt_snap)
        optimizer.zero_grad(set_to_none=True)
    stats.update({
        "replay_bc_step": 0.0 if reverted else 1.0,
        "step_taken": (not reverted),
        "replay_bc_reverted": 1.0 if reverted else 0.0,
        "replay_bc_revert_reason": reason,
        "replay_bc_coef": float(coef),
        "replay_bc_grad_norm": float(gnorm) if math.isfinite(gnorm) else float("nan"),
        "replay_bc_grad_cap": float(cap),
        "replay_bc_ppo_grad_norm": float(ppo_grad_norm),
        "replay_bc_update_norm": float(update_norm),
        "replay_bc_update_budget": float(budget),
        "replay_bc_ppo_update_norm": float(ppo_update_norm),
        "replay_bc_anchor_kl": (None if anchor_kl is None else float(anchor_kl)),
        "replay_bc_episodes": int(np.unique(dataset.episode_ids[idx]).size),
    })
    return stats


def _batch_from_sample_rows(dataset: Any, rows: Sequence[Mapping[str, Any]],
                            *, action_key: str) -> Dict[str, np.ndarray]:
    """把 TargetSampleDataset 行拼成前向 batch（features/cards/masks 保持真实）。"""
    idx = np.asarray([int(r["shard_row"]) for r in rows], dtype=np.int64)
    return {
        "features": np.asarray(dataset.features[idx], dtype=np.float32),
        "cards": np.asarray(dataset.cards[idx], dtype=np.int64),
        "masks": np.asarray(dataset.masks[idx], dtype=bool),
        "actions": np.asarray([int(r[action_key]) for r in rows], dtype=np.int64),
        "label_kinds": np.asarray([str(r["label_kind"]) for r in rows],
                                  dtype=object),
        "rows": idx,
    }


def target_replay_bc_step(
    model: Any,
    dataset: Any,
    optimizer: Any,
    rng: np.random.Generator,
    *,
    config: Optional[ReplayBCConfig] = None,
    preference_coef: float = 0.0005,
    preference_coef_max: float = 0.001,
    ppo_grad_norm: float = 0.0,
    ppo_update_norm: float = 0.0,
    forward: Any = None,
    batch_size: Optional[int] = None,
    progress: float = 0.0,
    sampler: Any = None,
    active_comp: str = "",
    mastered: Sequence[str] = (),
    anchor_model: Any = None,
) -> Dict[str, Any]:
    """B15 V2 目标条件 replay 优化步：executed CE + 独立 preference 损失。

    - batch 由 :class:`TargetSampleSampler` 按 50/30/20 与 ≤15%/≤30% 配额抽出；
      ``preference`` 与 ``executed`` **分开**构造，preference 永不进硬 CE；
    - ``lineup_frame`` 为 0 时 sampler 自动把 frame 配额并入 general（不报错）；
    - 护栏与 :func:`replay_bc_step` 相同：grad ratio / 参数更新比 / anchor KL /
      NaN 回滚；preference 系数上限 0.001。
    """
    from hsbg.az.train.target_samples import (  # noqa: PLC0415
        KIND_OFFER_PREFER,
        LABEL_EXECUTED,
        TargetSampleSampler,
        preference_loss,
    )
    cfg = (config or ReplayBCConfig()).validate()
    coef = cfg.coef_at(progress)
    if float(coef) <= 0.0 or len(dataset) == 0:
        return {"replay_bc_step": 0.0, "step_taken": False,
                "replay_bc_coef": float(coef)}
    pref_coef = float(preference_coef)
    if not _finite(pref_coef) or pref_coef < 0.0:
        raise ValueError(f"replay_preference_coef 必须有限且 >=0，得到 {pref_coef!r}")
    if pref_coef > float(preference_coef_max) + 1e-12:
        raise ValueError(
            f"replay_preference_coef({pref_coef}) 超过上限 {preference_coef_max}")
    if bool(cfg.require_ppo_update_norm) and not (
            _finite(ppo_update_norm) and float(ppo_update_norm) > 0.0):
        return {"replay_bc_step": 0.0, "step_taken": False,
                "replay_bc_coef": float(coef), "replay_bc_reverted": 1.0,
                "replay_bc_revert_reason": "missing_ppo_update_norm"}
    import torch  # noqa: PLC0415
    n = int(batch_size or cfg.batch_size)
    samp = sampler or TargetSampleSampler()
    pick = samp.sample(dataset.samples, rng, n, active_comp=active_comp,
                       mastered=mastered)
    rows = list(dataset.samples)
    ex_rows = [rows[int(i)] for i in np.asarray(pick.get("executed", []),
                                                dtype=np.int64)]
    pr_rows = [rows[int(i)] for i in np.asarray(pick.get("preference", []),
                                                dtype=np.int64)]
    if not ex_rows and not pr_rows:
        return {"replay_bc_step": 0.0, "step_taken": False,
                "replay_bc_coef": float(coef)}
    fwd = forward or _default_forward()
    import copy as _copy  # noqa: PLC0415
    snap = _param_snapshot(model)
    opt_snap = _copy.deepcopy(optimizer.state_dict())
    optimizer.zero_grad(set_to_none=True)
    parts: List[Any] = []
    stats: Dict[str, Any] = {}
    ce_val = None
    pref_val = None
    if ex_rows:
        eb = _batch_from_sample_rows(dataset, ex_rows, action_key="label_action")
        assert {str(x) for x in eb["label_kinds"]} == {LABEL_EXECUTED}
        ce, ce_stats = replay_bc_loss(model, eb, weights=None, forward=fwd)
        parts.append(float(coef) * ce)
        ce_val = float(ce_stats.get("replay_bc_loss", float("nan")))
        stats.update({k: v for k, v in ce_stats.items()
                      if k in ("replay_bc_top1", "replay_bc_legal")})
    if pr_rows and pref_coef > 0.0:
        pb = _batch_from_sample_rows(dataset, pr_rows,
                                     action_key="preferred_action")
        assert all(str(r["kind"]) == KIND_OFFER_PREFER for r in pr_rows)
        dev = next(model.parameters()).device
        x = torch.from_numpy(np.ascontiguousarray(pb["features"])).to(dev)
        c = torch.from_numpy(np.ascontiguousarray(
            np.asarray(pb["cards"], dtype=np.int64))).to(dev)
        mk = torch.from_numpy(np.ascontiguousarray(
            np.asarray(pb["masks"], dtype=bool))).to(dev)
        out = fwd(model, x, c, mk)
        logits = out[0] if isinstance(out, (tuple, list)) else out
        logp = _masked_log_softmax(logits.float(), mk)
        pa = torch.from_numpy(np.ascontiguousarray(
            np.asarray(pb["actions"], dtype=np.int64))).to(dev)
        da = torch.from_numpy(np.ascontiguousarray(
            np.asarray([int(r["dispreferred_action"]) for r in pr_rows],
                       dtype=np.int64))).to(dev)
        lp = logp.gather(1, pa.unsqueeze(1)).squeeze(1)
        ld = logp.gather(1, da.unsqueeze(1)).squeeze(1)
        pair = preference_loss(lp, ld, margin=0.5)
        parts.append(float(pref_coef) * pair)
        pref_val = float(pair.detach().cpu())
        stats["target_preference_acc"] = float(
            (lp > ld).float().mean().detach().cpu())
    if not parts:
        optimizer.zero_grad(set_to_none=True)
        return {"replay_bc_step": 0.0, "step_taken": False,
                "replay_bc_coef": float(coef)}
    loss = parts[0] if len(parts) == 1 else sum(parts)
    loss.backward()
    try:
        gnorm = float(torch.nn.utils.clip_grad_norm_(
            [p for p in model.parameters() if p.requires_grad],
            max_norm=float(cfg.abs_grad_cap)))
    except (RuntimeError, ValueError):
        gnorm = float("nan")
    cap = float(cfg.abs_grad_cap)
    if float(ppo_grad_norm) > 0.0 and math.isfinite(float(ppo_grad_norm)):
        cap = min(cap, max(1e-6, float(cfg.grad_ratio) * float(ppo_grad_norm)))
        torch.nn.utils.clip_grad_norm_(
            [p for p in model.parameters() if p.requires_grad], max_norm=cap)
    optimizer.step()
    update_norm = _param_update_norm(model, snap)
    budget = (float(cfg.update_ratio) * float(ppo_update_norm)
              if _finite(ppo_update_norm) and float(ppo_update_norm) > 0.0 else 0.0)
    reverted = False
    reason = ""
    if not math.isfinite(update_norm):
        reverted, reason = True, "nonfinite_update"
    elif bool(cfg.require_ppo_update_norm) and update_norm > budget + 1e-12:
        reverted, reason = True, "update_ratio_exceeded"
    anchor_kl = None
    if not reverted and anchor_model is not None and anchor_model is not model:
        ab = (_batch_from_sample_rows(dataset, ex_rows, action_key="label_action")
              if ex_rows else
              _batch_from_sample_rows(dataset, pr_rows,
                                      action_key="preferred_action"))
        anchor_kl = _anchor_kl(model, anchor_model, ab, fwd)
        if anchor_kl is None:
            reverted, reason = True, "anchor_kl_nonfinite"
        elif anchor_kl > float(cfg.max_anchor_kl):
            reverted, reason = True, "anchor_kl_exceeded"
    if reverted:
        _restore_params(model, snap)
        optimizer.load_state_dict(opt_snap)
        optimizer.zero_grad(set_to_none=True)
    q = samp.quotas(dataset.samples, n, active_comp=active_comp,
                    mastered=mastered)
    stats.update({
        "replay_bc_step": 0.0 if reverted else 1.0,
        "step_taken": (not reverted),
        "replay_bc_reverted": 1.0 if reverted else 0.0,
        "replay_bc_revert_reason": reason,
        "replay_bc_coef": float(coef),
        "replay_bc_loss": (None if ce_val is None else ce_val),
        "replay_bc_n": float(len(ex_rows)),
        "replay_bc_grad_norm": float(gnorm) if math.isfinite(gnorm) else float("nan"),
        "replay_bc_grad_cap": float(cap),
        "replay_bc_ppo_grad_norm": float(ppo_grad_norm),
        "replay_bc_update_norm": float(update_norm),
        "replay_bc_update_budget": float(budget),
        "replay_bc_ppo_update_norm": float(ppo_update_norm),
        "replay_bc_anchor_kl": (None if anchor_kl is None else float(anchor_kl)),
        "replay_preference_coef": float(pref_coef),
        "target_preference_n": int(len(pr_rows)),
        "target_preference_loss": (None if pref_val is None else pref_val),
        "target_sample_kind_fracs": {str(k): float(v) for k, v in
                                     (q.get("by_kind") or {}).items()},
        "target_preference_frac": float(q.get("preference_frac", 0.0)),
        "target_general_frac": float(q.get("general_frac", 0.0)),
        "target_lineup_frame_enabled": bool(q.get("frame_enabled", False)),
    })
    return stats
