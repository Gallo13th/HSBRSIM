#!/usr/bin/env python3
"""B15：历史证据 → 可行 comp 候选 → replay 数据集 / 课程配置（design §5/§6）。

输入 inventory（``b15_replay_inventory.py``）+ 25 套 spec + 可选 capture replay；
输出：

    <out>/manifest.json      replay schema v1 清单（episodes/comps/curriculum/hash/version）
    <out>/candidates.json    每套 comp 的 status/evidence/paths/cost/uncertainty/score
    <out>/replays.jsonl      被接受、带 source/ban/split 的 episode（可空）
    <out>/tempo_curve.json   turn/tier q50（仅 train split；<30 独立局 -> unknown）
    <out>/curriculum.json    逐套课程状态（data_repair 或 一个 active）

硬约束（B4/B5/B9）：

- 只认**已执行且经当前引擎验证**的路径；合法 offer 未购买只算 opportunity，不晋级；
- 空 shop 不当作 0 offer；unknown 编码不补零 mask/默认金币/伪动作，不能 ready；
- 旧 build/污染/缺 ban 的轨迹不用于训练 BC；
- ``structural_pass`` 与 ``strict_success`` 分离：strict 要求同局完整合法事件链、
  真实存活到 t15、至少两帧 keep>=2、payoff/机会；unknown 一律不 ready；
- 静态可达 ≠ replay_ready：不足 20 个不同 clean 成功训练大厅就标 ``needs_capture``；
- 版本锁：以实际运行时 ``37.0.2.256589`` 生成 manifest version 块，不按 255790 冒充。

本脚本不训练。用法::

    python scripts/b15_build_comp_replay.py \
      --inventory artifacts/b15_replay_v1/inventory.json \
      --spec data/comp_bias_current_25.json \
      --out artifacts/b15_replay_v1 --strict-clean --no-synthetic
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import time

import numpy as np
from collections import Counter, defaultdict
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from hsbg.az.train.comp_curriculum import CurriculumState  # noqa: E402
from hsbg.az.train.comp_plan_bias import CompPlanSpec  # noqa: E402
from hsbg.az.train.comp_replay import (  # noqa: E402
    BAN_TRINKET_DEFAULT,
    MANIFEST_SCHEMA,
    QUALITY_RANK,
    REPLAY_SCHEMA,
    sha256_file,
    split_of_group,
    tempo_samples_from_steps,
    validate_episode,
)
from hsbg.az.train.upgrade_action_bias import TempoCurve  # noqa: E402
from hsbg.az.train.version_lock import (  # noqa: E402
    RUNTIME_BASELINE,
    build_version_block,
)
from hsbg.env.action_space_std import (  # noqa: E402
    A_BUY,
    A_PLAY,
    A_UPGRADE,
    N_SHOP,
    N_HAND,
)
from hsbg.az.train.observed_offers import CardCatalog  # noqa: E402
from hsbg.az.train.target_samples import (  # noqa: E402
    build_comp_samples,
    build_step_digest,
    pack_samples,
)

SYNTHETIC_ORIGINS = {"synthetic", "synthetic_teacher", "interpolated",
                     "generated", "fake"}

#: 验证器签名：``(episode, ban_ids) -> {ok, verified_steps, skipped_no_state, errors}``
EngineVerify = Callable[..., Dict[str, Any]]


def _abs(p: str) -> str:
    return p if os.path.isabs(p) else os.path.join(ROOT, p)


def _rel(p: str) -> str:
    try:
        return os.path.relpath(os.path.abspath(p), ROOT)
    except ValueError:
        return p


def _read_json(p: str) -> Any:
    with open(_abs(p), encoding="utf-8") as fh:
        return json.load(fh)


def _iter_jsonl(p: str) -> Iterable[Tuple[int, Any]]:
    with open(_abs(p), encoding="utf-8", errors="replace") as fh:
        for ln, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                yield ln, json.loads(line)
            except json.JSONDecodeError:
                continue


def _load_engine_report(path: str) -> Dict[str, Dict[str, Any]]:
    """既有引擎验证报告（``b15_replay_validate.py``）：``episode_id -> 结果``。"""
    if not path:
        return {}
    d = _read_json(path)
    out: Dict[str, Dict[str, Any]] = {}
    for rep in ((d.get("engine") or {}).get("reports") or []):
        eid = str(rep.get("episode_id", "") or "")
        if eid:
            out[eid] = {k: rep.get(k) for k in
                        ("ok", "verified_steps", "skipped_no_state", "errors")}
    return out


def _bind_engine_report(report_path: str, *, replay_sha256: str = "",
                        captures: Sequence[str] = ()) -> Dict[str, Any]:
    """引擎报告必须绑定到同一份 replay（manifest.replay_sha256 比对）。"""
    d = _read_json(report_path)
    man_path = str(d.get("manifest", "") or "")
    if not man_path or not os.path.isfile(man_path):
        raise ValueError(f"engine report 缺少 manifest 绑定: {report_path}")
    man = _read_json(man_path)
    want = str(man.get("replay_sha256", "") or "")
    got = str(replay_sha256 or "")
    if not got and captures:
        got = sha256_file(_abs(captures[0]))
    if want and got and want != got:
        raise ValueError(
            f"engine report 绑定的 replay_sha256={want[:12]}… 与当前 capture "
            f"sha={got[:12]}… 不一致（拒绝复用别的验证报告）")
    return {"manifest": _rel(man_path), "replay_sha256": want or got}


def _report_engine_verify(report: Mapping[str, Mapping[str, Any]]
                          ) -> EngineVerify:
    """用既有引擎报告代替重跑引擎（步数必须逐局一致）。"""
    def verify(ep: Mapping[str, Any], **_kw: Any) -> Dict[str, Any]:
        eid = str(ep.get("episode_id", "") or "")
        n_steps = len(ep.get("steps") or [])
        rep = report.get(eid)
        if not rep:
            return {"ok": False, "verified_steps": 0, "skipped_no_state": 0,
                    "errors": ["engine_report_missing"]}
        ok = bool(rep.get("ok"))
        verified = int(rep.get("verified_steps", 0) or 0)
        skipped = int(rep.get("skipped_no_state", 0) or 0)
        errors: List[str] = []
        if not ok:
            errors = [str(x) for x in (rep.get("errors") or ["not_ok"])][:10]
        elif verified != n_steps:
            errors = [f"verified_steps={verified}!={n_steps}"]
            ok = False
        elif skipped:
            errors = [f"skipped_no_state={skipped}"]
            ok = False
        return {"ok": bool(ok), "verified_steps": verified,
                "skipped_no_state": skipped, "errors": errors}
    return verify


def _merge_coverage(comps_out: Dict[str, Dict[str, Any]],
                    coverage: Mapping[str, Any], *,
                    replay_sha256: str = "",
                    expected_split: str = "train",
                    expected_train_episodes: Optional[int] = None
                    ) -> Dict[str, Any]:
    """把 observed coverage 合进 candidates（**先校验绑定，再改状态**）。

    fail-closed：

    - coverage 的 ``replay_sha256`` 必须等于 manifest 将要写的 replay sha
      （v5 是 resplit 后的 replays.jsonl，不能拿 v4 的 coverage 冒充）；
    - coverage 的 ``split`` 必须是 ``train``（val/test 不得计入）；
    - coverage 的 ``stats.n_train_episodes`` 必须与 manifest 的真实 train 数一致。
    """
    if not coverage:
        return {}
    cov_sha = str(coverage.get("replay_sha256", "") or "")
    if replay_sha256 and cov_sha and cov_sha != str(replay_sha256):
        raise ValueError(
            f"coverage.replay_sha256={cov_sha[:12]}… != manifest replay "
            f"{str(replay_sha256)[:12]}…（拒绝把旧 replay 的 coverage 合进新数据）")
    cov_split = str(coverage.get("split", "") or "")
    if expected_split and cov_split and cov_split != str(expected_split):
        raise ValueError(
            f"coverage.split={cov_split!r} != {expected_split!r}"
            "（val/test 不得计入 train coverage）")
    cov_stats = dict(coverage.get("stats") or {})
    cov_train = int(cov_stats.get("n_train_episodes", 0) or 0)
    if expected_train_episodes is not None and cov_train and \
            int(cov_train) != int(expected_train_episodes):
        raise ValueError(
            f"coverage.n_train_episodes={cov_train} != manifest train "
            f"{int(expected_train_episodes)}（split 口径不一致）")
    cov_comps = dict(coverage.get("comps") or {})
    n_feasible = 0
    for cid, row in comps_out.items():
        c = dict(cov_comps.get(str(cid)) or {})
        if not c:
            continue
        status = str(c.get("coverage_status", "") or "")
        feasible = bool(status.startswith("feasible"))
        n_feasible += int(feasible)
        if feasible:
            if str(row.get("candidate_status", "")) != "replay_ready":
                row["candidate_status"] = "feasible_seed"
        elif status == "needs_offer_capture":
            # 真实 train split 下缺卡：必须从 feasible_seed 降回补采，不能保留绿灯
            row["candidate_status"] = "needs_offer_capture"
        elif status == "spec_blocker":
            row["candidate_status"] = "needs_capture"
        else:
            row["candidate_status"] = "needs_capture"
        row.update({
            "coverage_status": status,
            "coverage_core": c.get("coverage_core"),
            "coverage_lineup": c.get("coverage_lineup"),
            "coverage_plan": c.get("coverage_plan"),
            "coverage_lower_bound": bool(c.get("coverage_lower_bound", True)),
            "missing_required": list(c.get("missing_required") or []),
            "missing_plan_codes": list(c.get("missing_plan_codes") or []),
            "coverage_channels_verified": bool(c.get("channels_verified")),
            "coverage_encoding_verified": bool(c.get("encoding_verified")),
            "coverage_gold_verified": bool(c.get("gold_verified", True)),
            "coverage_ban_clean": bool(c.get("ban_clean")),
            "min_episodes_required_card": int(
                c.get("min_episodes_required_card") or 0),
            "n_episodes_with_target_offer": int(
                c.get("n_episodes_with_target_offer") or 0),
            "n_episodes_with_owned": int(c.get("n_episodes_with_owned") or 0),
            "n_offer_take": int(c.get("n_offer_take") or 0),
            "beneficiary_observed": dict(c.get("beneficiary") or {}),
            "coverage_score": c.get("score"),
            "coverage_override": bool(c.get("override")),
            "coverage_override_reason": str(c.get("override_reason") or ""),
            "coverage_n_train_episodes": int(c.get("n_train_episodes") or 0),
            "mean_core_tier": c.get("mean_core_tier"),
            "engine_tier_of": dict(c.get("engine_tier_of") or {}),
            "card_names": dict(c.get("card_names") or {}),
            "coverage_beneficiary": dict(c.get("beneficiary") or {}),
            "coverage_score_parts": dict(c.get("score_parts") or {}),
        })
        if not feasible:
            # 旧 strict/seed 分数不能继续当可行分（避免错误排序/绿灯）
            row["score"] = None
            row["score_reason"] = f"coverage:{status or 'unknown'}"
            row["replay_ready_blockers"] = (
                [f"coverage:{status or 'unknown'}"]
                + [f"missing:{m.get('code')}" for m in
                   (c.get("missing_required") or [])][:8])
        else:
            row["replay_ready_blockers"] = []
    return {"schema": str(coverage.get("schema", "")),
            "summary": dict(coverage.get("summary") or {}),
            "channels": dict(coverage.get("channels") or {}),
            "encoding": dict(coverage.get("encoding") or {}),
            "ban_clean": bool(coverage.get("ban_clean")),
            "coverage_lower_bound": bool(coverage.get("coverage_lower_bound", True)),
            "replay": str(coverage.get("replay", "") or ""),
            "replay_sha256": str(coverage.get("replay_sha256", "") or ""),
            "split": str(coverage.get("split", "") or ""),
            "split_source": str(coverage.get("split_source", "") or ""),
            "steps_file": str(coverage.get("steps_file", "") or ""),
            "steps_sha256": str(coverage.get("steps_sha256", "") or ""),
            "n_train_episodes": int(cov_train),
            "n_feasible": int(n_feasible)}


# ══════════════════════════════════════════════════════════════════════
# 证据编码 / comp 结构
# ══════════════════════════════════════════════════════════════════════
class Catalog:
    """spec code ↔ 字符串 card_id 映射（禁止跨版本硬编码数字 id）。"""

    def __init__(self, spec: CompPlanSpec) -> None:
        self.spec = spec
        self.id_to_codes: Dict[str, List[int]] = defaultdict(list)
        for code, meta in spec.cards.items():
            sid = str(meta.get("id", "") or "")
            if sid:
                self.id_to_codes[sid].append(int(code))
        self.name_to_codes = spec.name_codes

    def codes_from_ids(self, ids: Iterable[Any]) -> List[int]:
        out: List[int] = []
        for s in ids:
            for code in self.id_to_codes.get(str(s), []):
                out.append(int(code))
        return out

    def code_from_num(self, n: Any, *, assume_card_id: bool = True) -> Optional[int]:
        try:
            v = int(n)
        except (TypeError, ValueError):
            return None
        if not assume_card_id:
            return v
        # 历史 review 的 board 是 card id；spec code = cid+1
        return v + 1

    def canonical(self, code: Any) -> Tuple[str, int]:
        """canonical 去重键（golden/base 同实体）；返回 (key, 代表 code)。"""
        try:
            c = int(code)
        except (TypeError, ValueError):
            return ("", 0)
        meta = self.spec.cards.get(c) or {}
        sid = str(meta.get("id", "") or "")
        if not sid:
            return (f"code:{c}", c)
        low = sid.lower()
        for suf in ("_golden", "_gold", "_g"):
            if low.endswith(suf):
                sid = sid[: -len(suf)]
                low = sid.lower()
                break
        if low.startswith("golden_"):
            sid = sid[len("golden_"):]
        return (sid, c)


def _episode_board_codes(ep: Mapping[str, Any], cat: Catalog,
                         *, assume_card_id: bool = True) -> Tuple[List[int], bool]:
    """返回 (codes, encoding_uncertain)。优先字符串 card_id。"""
    ids = list(ep.get("board_card_ids") or [])
    if ids:
        return cat.codes_from_ids(ids), False
    nums = list(ep.get("board_card_nums") or [])
    codes = [c for c in (cat.code_from_num(n, assume_card_id=assume_card_id)
                         for n in nums) if c is not None]
    return codes, True


def _comp_requirements(comp: Mapping[str, Any]) -> Dict[str, Any]:
    keep_core = set(int(x) for x in (comp.get("keep") or [])) - set(
        int(x) for x in (comp.get("econ") or []))
    amps = set(int(x) for x in (comp.get("amplifiers") or []))
    loop_buy: set = set()
    for lp in comp.get("loops") or []:
        loop_buy |= set(int(x) for x in (lp.get("buy") or []))
    ben = dict(comp.get("beneficiary") or {})
    return {"keep_core": keep_core, "amps": amps, "loop_buy": loop_buy,
            "beneficiary": ben}


def _benefit_count(comp: Mapping[str, Any], board_codes: Sequence[int],
                   spec: CompPlanSpec) -> Tuple[int, int]:
    ben = dict(comp.get("beneficiary") or {})
    kind = str(ben.get("kind", "") or "")
    val = str(ben.get("value", "") or "")
    need = int(ben.get("min_count", 0) or 0)
    if kind == "race":
        n = sum(1 for c in board_codes if val in spec.races_of(int(c)))
    elif kind == "mechanic":
        n = sum(1 for c in board_codes if val in spec.mech_of(int(c)))
    elif kind == "card":
        codes = set(spec.name_codes.get(val, []))
        n = sum(1 for c in board_codes if int(c) in codes)
    else:
        n = 0
    return int(n), int(need)


# ══════════════════════════════════════════════════════════════════════
# capture replay 载入 / 规范化 / 引擎验证
# ══════════════════════════════════════════════════════════════════════
def _default_engine_verify() -> Optional[EngineVerify]:
    try:
        from b15_replay_validate import engine_replay_episode  # noqa: PLC0415
        return engine_replay_episode
    except Exception:  # noqa: BLE001
        return None


def _normalize_capture_episode(
        ep: Mapping[str, Any], *, ban_ids: List[str], strict_clean: bool,
        no_synthetic: bool, build_number: str = "",
        engine_verify: Optional[EngineVerify] = None,
        expected_runtime: str = RUNTIME_BASELINE) -> Tuple[Optional[Dict[str, Any]],
                                                          List[str]]:
    reasons: List[str] = []
    out = dict(ep)
    out.setdefault("schema", REPLAY_SCHEMA)
    out.setdefault("group_id", out.get("original_game_id", out.get("episode_id")))
    out.setdefault("run_id", "capture")
    out.setdefault("seat", 0)
    out.setdefault("worker", 0)
    out.setdefault("quality_level", "executed_verified")
    # split：未知时按 group hash 分 80/10/10；原始 split 另存 source.original_split
    declared_split = str(out.get("split", "") or "")
    if declared_split not in ("train", "val", "test", "evaluation"):
        out["split"] = split_of_group(out.get("group_id"))
    src = dict(out.get("source") or {})
    src.setdefault("original_split", declared_split or "unknown")
    out["source"] = src
    if build_number:
        got_build = out.get("build_number")
        if got_build not in (None, ""):
            if str(got_build) != str(build_number):
                reasons.append(f"stale_build:{got_build}!={build_number}")
        else:
            reasons.append("missing_build_number")
    # 版本锁：build/layout 必须与当前运行时一致（未知版本不接受）
    if str(out.get("build_number", "") or "") != str(expected_runtime):
        reasons.append(f"stale_build:{out.get('build_number')}!={expected_runtime}")
    try:
        from hsbg.az.train.version_lock import layout_hash as _layout_hash  # noqa: PLC0415
        _cur_layout = str(_layout_hash() or "")
    except Exception:  # noqa: BLE001
        _cur_layout = ""
    _src_layout = str(src.get("layout_hash", "") or "")
    if _cur_layout:
        if not _src_layout:
            reasons.append("missing_layout_hash")
        elif _src_layout != _cur_layout:
            reasons.append("stale_layout_hash")
    steps = out.get("steps") or []
    if not isinstance(steps, list) or not steps:
        return None, ["empty_steps"]
    # B4：capture 必须从局初开始；只有后段 step 的“残缺 capture”不能当可重放
    try:
        _turns = [int(st.get("turn", 0) or 0) for st in steps
                  if isinstance(st, Mapping)]
    except (TypeError, ValueError):
        _turns = []
    if not _turns or min(_turns) > 1:
        reasons.append(f"incomplete_capture:start_turn={min(_turns) if _turns else None}")
    norm_steps: List[Dict[str, Any]] = []
    for i, st in enumerate(steps):
        if not isinstance(st, dict):
            reasons.append(f"step[{i}]_not_object")
            continue
        s = dict(st)
        s.setdefault("step_id", i)
        s.setdefault("origin", "historical")
        # 关键：accepted/executed 必须由真实 apply 后捕获，禁止 builder 补 True。
        if "accepted" not in s:
            reasons.append("missing_accepted")
        if "executed" not in s:
            reasons.append("missing_executed")
        if no_synthetic and str(s.get("origin", "")).lower() in SYNTHETIC_ORIGINS:
            reasons.append("synthetic_step")
        norm_steps.append(s)
    out["steps"] = norm_steps
    # ban 元数据：不自动补；缺了就让 validate/source 失败（不能仅靠 CLI 声明 clean）
    src_bans = [str(x) for x in (src.get("ban_ids") or [])]
    for b in ban_ids:
        if b and b not in src_bans:
            reasons.append(f"missing_ban:{b}")
    src.setdefault("ban_ids", src_bans)
    src.update({
        "path": _rel(str(out.get("_source_path", ""))),
        "row": int(out.get("_row", 0) or 0),
        "sha256": str(out.get("_source_sha256", "") or ""),
        "extractor_version": "b15_build_comp_replay/v2",
        "build_number": str(out.get("build_number", "") or build_number),
    })
    out["source"] = src
    # 引擎验证：只有验证器明确 ok 才允许 clean/replayable/ready
    verify = engine_verify or _default_engine_verify()
    verified = False
    verr: List[str] = []
    if verify is None:
        reasons.append("engine_verify_unavailable")
    else:
        try:
            rep = verify(out, ban_ids=list(ban_ids))
        except Exception as exc:  # noqa: BLE001
            rep = {"ok": False, "errors": [f"{type(exc).__name__}: {exc}"],
                   "verified_steps": 0, "skipped_no_state": 0}
        verified = bool(rep.get("ok")) and int(rep.get("verified_steps", 0) or 0) == len(
            norm_steps) and int(rep.get("skipped_no_state", 0) or 0) == 0
        verr = [str(x) for x in (rep.get("errors") or [])]
        if not verified:
            reasons.extend(f"engine_verify:{x}" for x in (verr or ["not_ok"]))
        out["engine_verified"] = bool(verified)
        out["engine_verify"] = {
            "ok": bool(rep.get("ok")), "verified_steps": int(
                rep.get("verified_steps", 0) or 0),
            "skipped_no_state": int(rep.get("skipped_no_state", 0) or 0),
            "errors": verr[:20],
        }
    # quality 只能由验证结果决定；输入自报的高等级一律降级
    q = str(out.get("quality_level", "") or "executed_verified")
    if q not in QUALITY_RANK:
        reasons.append(f"bad_quality:{q}")
        q = "executed_verified"
    if verified:
        # 引擎验证通过 + state 完整 + **全大厅动作链** -> trajectory_replayable；
        # 只采 learner 决策的 capture 最高只能是 executed_verified（B4）。
        if all(bool(s.get("state_json")) for s in norm_steps) and bool(
                out.get("hall_actions_recorded", False)):
            q = "trajectory_replayable"
    elif QUALITY_RANK.get(q, 0) > QUALITY_RANK["executed_verified"]:
        q = "executed_verified"
        reasons.append("quality_downgraded_unverified")
    out["quality_level"] = q
    # clean_verified 只信引擎验证报告，不信输入自报
    if verified:
        out["clean_verified"] = True
        src["verified_by"] = "engine"
        src["reconstruction_status"] = "verified"
    else:
        out["clean_verified"] = False
        src["verified_by"] = ""
        src["reconstruction_status"] = "unverified"
        if strict_clean:
            reasons.append("not_clean_verified")
    out["source"] = src
    # 只采 learner 决策的 capture 允许 clean=executed_verified（state/mask/资源完整）；
    # trajectory_replayable 需要全大厅动作链，由 quality 单独限制（B4）。
    rep = validate_episode(out, ban_ids=ban_ids, require_ban_meta=False,
                           require_trajectory=False, require_clean=False)
    reasons.extend(rep["errors"])
    if reasons:
        return None, sorted(set(reasons))
    return out, []


def _load_inventory_replays(inv: Mapping[str, Any], *, ban_ids: List[str],
                            strict_clean: bool, no_synthetic: bool,
                            build_number: str = "",
                            engine_verify: Optional[EngineVerify] = None,
                            expected_runtime: str = RUNTIME_BASELINE,
                            ) -> Tuple[List[Dict[str, Any]], Counter]:
    by_source: Dict[Tuple[str, str], List[Mapping[str, Any]]] = defaultdict(list)
    for ep in inv.get("episodes") or []:
        if str(ep.get("kind", "")) != "replay_episode":
            continue
        by_source[(str(ep.get("source_path", "")),
                   str(ep.get("source_sha256", "") or ""))].append(ep)
    accepted: List[Dict[str, Any]] = []
    rejected: Counter = Counter()
    for (spath, _sha), refs in by_source.items():
        p = _abs(spath)
        if not os.path.isfile(p):
            rejected["source_missing"] += len(refs)
            continue
        _file_sha = sha256_file(p)
        want_rows = {int(r.get("row", 0) or 0) for r in refs}
        for ln, obj in _iter_jsonl(p):
            if ln not in want_rows:
                continue
            if not isinstance(obj, dict):
                rejected["not_object"] += 1
                continue
            obj.setdefault("_source_path", p)
            obj.setdefault("_source_sha256", _file_sha)
            obj.setdefault("_row", ln)
            ep, rs = _normalize_capture_episode(
                obj, ban_ids=ban_ids, strict_clean=strict_clean,
                no_synthetic=no_synthetic, build_number=build_number,
                engine_verify=engine_verify, expected_runtime=expected_runtime)
            if ep is None:
                for r in rs:
                    rejected[str(r).split(":")[0]] += 1
            else:
                accepted.append(ep)
    return accepted, rejected


def _load_extra_captures(paths: Sequence[str], *, ban_ids: List[str],
                         strict_clean: bool, no_synthetic: bool,
                         build_number: str = "",
                         engine_verify: Optional[EngineVerify] = None,
                         expected_runtime: str = RUNTIME_BASELINE,
                         ) -> Tuple[List[Dict[str, Any]], Counter]:
    accepted: List[Dict[str, Any]] = []
    rejected: Counter = Counter()
    for p in paths:
        if not os.path.exists(p):
            rejected["capture_path_missing"] += 1
            continue
        files = ([p] if os.path.isfile(p)
                 else [os.path.join(dp, fn) for dp, _d, fns in os.walk(p)
                       for fn in fns if fn.endswith((".jsonl", ".json"))])
        for fp in sorted(files):
            # 源文件 hash 每文件只算一次：320 局 capture ≈ 30GB，逐 episode 重算
            # 会变成 O(N·file_size)（B15 实测 10 分钟只读了 ~11 遍 29GB）。
            file_sha = sha256_file(fp)
            for ln, obj in _iter_jsonl(fp):
                if not isinstance(obj, dict) or "steps" not in obj:
                    continue
                obj.setdefault("_source_path", fp)
                obj.setdefault("_source_sha256", file_sha)
                obj.setdefault("_row", ln)
                ep, rs = _normalize_capture_episode(
                    obj, ban_ids=ban_ids, strict_clean=strict_clean,
                    no_synthetic=no_synthetic, build_number=build_number,
                    engine_verify=engine_verify,
                    expected_runtime=expected_runtime)
                if ep is None:
                    for r in rs:
                        rejected[str(r).split(":")[0]] += 1
                else:
                    accepted.append(ep)
    return accepted, rejected


# ══════════════════════════════════════════════════════════════════════
# 单 episode 结构/严格评估（只认可见信息）
# ══════════════════════════════════════════════════════════════════════
def _step_turn(st: Mapping[str, Any]) -> int:
    try:
        return int(st.get("turn", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _step_health(st: Mapping[str, Any]) -> Optional[float]:
    v = st.get("health")
    if v is None:
        vis = st.get("visible") or {}
        v = vis.get("health")
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _visible_codes(st: Mapping[str, Any], field: str, catalog: Catalog,
                   encoding: str) -> List[int]:
    # B4：购买/机会解释必须用 **pre** 可见信息；post 单独存 post_visible
    vis = st.get("pre_visible") or st.get("visible") or {}
    vals = vis.get(field) or st.get(field) or []
    out: List[int] = []
    for x in vals:
        if isinstance(x, dict):
            x = x.get("code", x.get("card_id", x.get("card")))
        if isinstance(x, str):
            if encoding == "spec_code":
                try:
                    out.append(int(x))
                    continue
                except ValueError:
                    pass
            out.extend(catalog.codes_from_ids([x]))
        else:
            try:
                n = int(x)
            except (TypeError, ValueError):
                continue
            out.append(n if encoding == "spec_code" else n + 1)
    return out


def _canonical_codes(codes: Sequence[int], catalog: Catalog) -> List[int]:
    """golden/base 同实体只保留一个代表 code（canonical 去重）。"""
    seen: Dict[str, int] = {}
    for c in codes:
        key, rep = catalog.canonical(c)
        if key and key not in seen:
            seen[key] = rep
    return list(seen.values())


def _step_legal(st: Mapping[str, Any], action: int) -> bool:
    mask = st.get("mask")
    if mask is None:
        return False
    try:
        m = list(mask)
        return 0 <= int(action) < len(m) and bool(m[int(action)])
    except (TypeError, ValueError):
        return False


def _offer_cost(st: Mapping[str, Any], slot: int) -> Optional[float]:
    """从可见 shop 的 cost 列表/字典取该 slot 的原始费用；unknown -> None。"""
    vis = st.get("visible") or {}
    costs = vis.get("shop_cost") or vis.get("shop_costs") or st.get("shop_cost")
    if isinstance(costs, Mapping):
        costs = [costs.get(str(slot)), costs.get(slot)]
    if isinstance(costs, (list, tuple)) and 0 <= slot < len(costs):
        v = costs[slot]
        try:
            f = float(v)
            return f if math.isfinite(f) and f >= 0 else None
        except (TypeError, ValueError):
            return None
    c = st.get("cost")
    try:
        f = float(c)
        return f if math.isfinite(f) and f >= 0 else None
    except (TypeError, ValueError):
        return None


def evaluate_capture_episode(ep: Mapping[str, Any], comp: Mapping[str, Any],
                             catalog: Catalog,
                             spec: CompPlanSpec,
                             comp_id: str = "") -> Dict[str, Any]:
    """从完整 step 链算 structural 与 strict 证据（不读隐藏状态）。

    两者必须分离：``structural_pass`` 只是弱旁栏；只有 ``strict_success`` 才能进入
    replay_ready 统计。strict 要求同局完整合法链、真实存活 t15、t12–t15 至少两帧
    keep>=2、真实购买/选择机会、payoff 事件。
    """
    req = _comp_requirements(comp)
    keep_core = req["keep_core"]
    amps = req["amps"]
    targets = keep_core | amps | req["loop_buy"]
    keep_keys = {catalog.canonical(c)[0] for c in keep_core}
    amp_keys = {catalog.canonical(c)[0] for c in amps}
    encoding = str(ep.get("card_encoding", "spec_code") or "spec_code")
    steps = sorted(ep.get("steps") or [], key=lambda s: (_step_turn(s),
                                                         int(s.get("step_id", 0) or 0)))
    buys: List[Dict[str, Any]] = []
    offered_t12 = False
    eligible_steps = 0
    max_turn = 0
    max_keep = 0
    keep_by_turn: Dict[int, int] = {}
    benefit_by_turn: Dict[int, Tuple[int, int]] = {}
    amp_seen = False
    alive = True
    health_seen: Dict[int, float] = {}
    complete_chain = True
    n_steps = 0
    illegal = 0
    payoff_events = 0
    target_buy_turns: List[int] = []
    payoff_turns: List[int] = []
    frame_ok: Dict[int, bool] = {}
    comp_tokens = {str(comp_id or ""), str(comp.get("name", "") or ""),
                   str(comp.get("id", "") or "")} - {""}
    events_source = str(ep.get("events_source", "") or "")
    for st in steps:
        turn = _step_turn(st)
        max_turn = max(max_turn, turn)
        n_steps += 1
        # B4/B5：accepted 必须是真实 bool True（字符串/0/None 一律拒绝）；
        # 旧实现 ``in (0, "0", ...)`` 会放过 "no"/"false " 等伪值。
        if st.get("accepted") is not True:
            complete_chain = False
        if st.get("pre_state_hash") is not None and n_steps > 1:
            pass  # 链连续性由 validate_episode 统一校验
        h = _step_health(st)
        if h is not None:
            health_seen[turn] = h
            if h <= 0:
                alive = False
        board = _visible_codes(st, "board", catalog, encoding)
        canon = _canonical_codes(board, catalog)
        keep_n = len({catalog.canonical(c)[0] for c in canon} & keep_keys)
        max_keep = max(max_keep, keep_n)
        keep_by_turn[turn] = max(keep_by_turn.get(turn, 0), keep_n)
        ben_n, ben_need = _benefit_count(comp, canon, spec)
        benefit_by_turn[turn] = (ben_n, ben_need)
        if ben_need > 0 and ben_n >= ben_need and target_buy_turns:
            achieved_after_buy = True
        amp_here = bool({catalog.canonical(c)[0] for c in canon} & amp_keys)
        amp_seen = amp_seen or amp_here
        # 同一有效完成帧：keep>=3 + benefit 达标 + amp 同时成立
        frame_ok[turn] = bool(keep_n >= 3 and ben_need > 0 and ben_n >= ben_need
                              and amp_here)
        try:
            a = int(st.get("action"))
        except (TypeError, ValueError):
            complete_chain = False
            continue
        if not _step_legal(st, a):
            illegal += 1
            complete_chain = False
        vis = st.get("pre_visible") or st.get("visible") or {}
        # B5：只接受 capture 从引擎结构化事件流落盘的 events（source=engine）。
        # 缺引擎事件 hook 时 events 不存在 -> payoff=0 -> strict_success 必为 False。
        events = st.get("events") if (
            str(st.get("events_source", "") or "") == "engine"
            or events_source == "engine") else []
        if isinstance(events, (list, tuple)):
            for ev in events:
                if not isinstance(ev, Mapping):
                    continue
                if str(ev.get("source", "") or "") != "engine":
                    continue
                # B5：只认显式 payoff；trigger/benefit/requires 只是结构事件
                kind = str(ev.get("kind", ev.get("type", "")) or "").lower()
                if kind != "payoff":
                    continue
                ev_comp = str(ev.get("comp", ev.get("comp_id", "")) or "")
                ev_code = ev.get("card", ev.get("code", ev.get("entity")))
                try:
                    ev_code_i = int(ev_code) if ev_code is not None else None
                except (TypeError, ValueError):
                    ev_code_i = None
                bound_comp = bool(ev_comp and ev_comp in comp_tokens)
                bound_entity = bool(ev_code_i is not None and any(
                    ev_code_i == int(c) for c in targets))
                if bound_comp or bound_entity:
                    payoff_events += 1
                    payoff_turns.append(turn)
        shop = _visible_codes(st, "shop", catalog, encoding)
        # 真实购买：action 在 mask 内 + slot 对应 shop 目标 + cost 已知且守恒
        if int(A_BUY) <= a < int(A_BUY) + int(N_SHOP):
            slot = a - int(A_BUY)
            code = shop[slot] if slot < len(shop) else None
            key = catalog.canonical(code)[0] if code is not None else ""
            cost = _offer_cost(st, slot)
            if key and key in {catalog.canonical(c)[0] for c in targets}:
                buys.append({"turn": turn, "code": int(code), "slot": int(slot),
                             "cost": cost, "action": int(a)})
                target_buy_turns.append(turn)
        # 合法机会：mask 允许该 buy slot、shop 中目标卡、费用 <= 可见 gold
        if turn <= 12:
            gold = st.get("gold")
            if gold is None:
                gold = vis.get("gold")
            try:
                gold_f = float(gold) if gold is not None else None
            except (TypeError, ValueError):
                gold_f = None
            for slot, code in enumerate(shop[:N_SHOP]):
                if catalog.canonical(code)[0] not in {
                        catalog.canonical(c)[0] for c in targets}:
                    continue
                if not _step_legal(st, int(A_BUY) + int(slot)):
                    continue
                cost = _offer_cost(st, slot)
                if cost is not None and gold_f is not None and cost <= gold_f:
                    offered_t12 = True
                    eligible_steps += 1
        if int(A_PLAY) <= a < int(A_PLAY) + int(4) * int(N_HAND):
            continue  # Play 只记录，不当作购买
    late_keep = [keep_by_turn.get(t, 0) for t in (12, 13, 14, 15)]
    sustained2 = sum(1 for n in late_keep if int(n) >= 2) >= 2
    # 真实存活到 t15：必须有 turn>=15 的可见生命且 >0；缺 health -> unknown，不算活
    survived = bool(alive and max_turn >= 15 and 15 in health_seen
                    and float(health_seen[15]) > 0.0)
    ben_snapshot = benefit_by_turn[max(benefit_by_turn)] if benefit_by_turn else (0, 0)
    ben_n, ben_need = ben_snapshot
    benefit_ok = bool(ben_need > 0 and ben_n >= ben_need)
    # 结构旁栏也必须来自**同一有效帧**（不能跨时点拼接 keep/benefit/amp）
    completed_frames = [t for t, ok in frame_ok.items() if ok]
    structural = bool(max_keep >= 3 and benefit_ok and amp_seen and completed_frames)
    # B5：删除“买过目标后 beneficiary 达标”的结构替代 fallback；零 payoff 事件
    # 一律 strict_success=False（只保留 structural_pass 旁栏）。
    payoff_ok = bool(payoff_events > 0)
    strict = bool(structural and complete_chain and survived and sustained2
                  and offered_t12 and buys and payoff_ok and bool(
                      ep.get("engine_verified", False)))
    return {
        "episode_id": str(ep.get("episode_id", "")),
        "group_id": str(ep.get("group_id", "")),
        "split": str(ep.get("split", "") or ""),
        "keep_unique": int(max_keep),
        "keep_by_turn": {int(k): int(v) for k, v in keep_by_turn.items()},
        "keep_late": [int(x) for x in late_keep],
        "benefit_n": int(ben_n), "benefit_need": int(ben_need),
        "benefit_ok": bool(benefit_ok), "amp_seen": bool(amp_seen),
        "sustained": bool(sustained2), "survived_t15": bool(survived),
        "health_t15": health_seen.get(15),
        "max_turn": int(max_turn), "buys": buys, "n_buys": len(buys),
        "eligible_steps": int(eligible_steps),
        "offered_t12": bool(offered_t12),
        "payoff_events": int(payoff_events), "payoff_ok": bool(payoff_ok),
        "payoff_turns": [int(t) for t in payoff_turns],
        "completed_frames": [int(t) for t in completed_frames],
        "complete_chain": bool(complete_chain), "illegal": int(illegal),
        "engine_verified": bool(ep.get("engine_verified", False)),
        "structural_pass": bool(structural),
        "strict_success": bool(strict),
        "success": bool(strict),
        "label": ("strict_success" if strict else (
            "structural_pass" if structural else "not_complete")),
    }


# ══════════════════════════════════════════════════════════════════════
# 主流程
# ══════════════════════════════════════════════════════════════════════
def build(inv: Mapping[str, Any], spec_path: str, *, out_dir: str,
          ban_ids: List[str], strict_clean: bool, no_synthetic: bool,
          captures: Sequence[str], min_success_lobbies: int = 20,
          min_seed_lobbies: int = 5, build_number: str = RUNTIME_BASELINE,
          engine_verify: Optional[EngineVerify] = None,
          expected_runtime: str = RUNTIME_BASELINE,
          engine: Any = None, coverage_path: str = "",
          engine_report: str = "", replay_sha256: str = "",
          resplit: bool = False, samples_comp: str = "",
          samples_out: str = "", samples_max_prefer: int = 32,
          samples_max_general: int = 8) -> Dict[str, Any]:
    if not ban_ids:
        raise ValueError("ban_ids 不能为空（BG36_MagicItem_414 非可选）")
    if BAN_TRINKET_DEFAULT not in ban_ids:
        raise ValueError(f"ban_ids 缺少固定必禁 {BAN_TRINKET_DEFAULT}")
    spec = CompPlanSpec(spec_path)
    catalog = Catalog(spec)
    verifier = engine_verify or _default_engine_verify()
    report_binding: Dict[str, Any] = {}
    report: Dict[str, Dict[str, Any]] = {}
    if engine_report:
        report = _load_engine_report(engine_report)
        if not report:
            raise ValueError(f"engine report 中没有可用 episode 结果: {engine_report}")
        report_binding = _bind_engine_report(
            engine_report, replay_sha256=str(replay_sha256 or ""),
            captures=captures)
        if engine_verify is not None:
            raise ValueError("engine_report 与 engine_verify 不能同时给（证据来源必须唯一）")
        verifier = _report_engine_verify(report)
    captured, rej_cap = _load_inventory_replays(
        inv, ban_ids=ban_ids, strict_clean=strict_clean,
        no_synthetic=no_synthetic, build_number=build_number,
        engine_verify=verifier, expected_runtime=expected_runtime)
    extra, rej_extra = _load_extra_captures(
        captures, ban_ids=ban_ids, strict_clean=strict_clean,
        no_synthetic=no_synthetic, build_number=build_number,
        engine_verify=verifier, expected_runtime=expected_runtime)
    rej_cap.update(rej_extra)
    # 去重（episode_id）
    seen: Dict[str, Dict[str, Any]] = {}
    dup = 0
    for ep in captured + extra:
        eid = str(ep.get("episode_id", "") or "")
        if not eid or eid in seen:
            dup += 1
            continue
        seen[eid] = ep
    episodes = list(seen.values())
    # B15 V2：v4 capture 的 split 全写 train 是采集默认值，不是证据；按 group hash
    # 重算 80/10/10，并断言同一 group 不跨 split（--resplit 显式开启）。
    resplit_stats: Dict[str, Any] = {}
    if resplit:
        changed = 0
        by_group: Dict[str, set] = {}
        for ep in episodes:
            gid = str(ep.get("group_id", ep.get("original_game_id", "")) or "")
            new_sp = split_of_group(gid)
            declared = str(ep.get("split", "") or "")
            if new_sp != declared:
                src = dict(ep.get("source") or {})
                src.setdefault("original_split", declared or "unknown")
                ep["source"] = src
                ep["split"] = new_sp
                changed += 1
            by_group.setdefault(gid, set()).add(str(ep.get("split", "")))
        cross = sorted(g for g, sps in by_group.items() if len(sps) > 1)
        if cross:
            raise ValueError(f"同一 group 跨 split（拒绝泄漏）: {cross[:5]}")
        counts: Dict[str, int] = {}
        for ep in episodes:
            sp = str(ep.get("split", ""))
            counts[sp] = counts.get(sp, 0) + 1
        resplit_stats = {"changed": int(changed), "counts": counts,
                         "groups": len(by_group)}
    evidence_eps = [e for e in (inv.get("episodes") or [])
                    if str(e.get("kind", "")) != "replay_episode"]

    comps_out: Dict[str, Any] = {}
    rows = []
    for cid, comp in spec.comps.items():
        req = _comp_requirements(comp)
        targets = req["keep_core"] | req["amps"] | req["loop_buy"]
        target_keys = {catalog.canonical(c)[0] for c in targets}
        evidence_ids: List[str] = []
        owned_ids: List[str] = []
        offered_ids: List[str] = []
        encoding_uncertain = False
        # 历史持有 / offer 证据（不进训练成功统计）
        for e in evidence_eps:
            sp = str(e.get("split", "") or "")
            if sp in ("test", "val", "evaluation"):
                continue
            codes, unc = _episode_board_codes(e, catalog)
            if unc and codes:
                encoding_uncertain = True
            if {catalog.canonical(c)[0] for c in codes} & {
                    catalog.canonical(c)[0] for c in req["keep_core"]}:
                owned_ids.append(str(e.get("episode_id", "")))
                evidence_ids.append(str(e.get("episode_id", "")))
            shop_nums = list(e.get("shop_card_nums") or [])
            shop_codes = {c for c in (catalog.code_from_num(n) for n in shop_nums)
                          if c is not None}
            if {catalog.canonical(c)[0] for c in shop_codes} & target_keys:
                offered_ids.append(str(e.get("episode_id", "")))
                evidence_ids.append(str(e.get("episode_id", "")))
        # 完整 replay 证据：只有 train（或未知但 group 分到 train）进入成功统计
        paths: List[Dict[str, Any]] = []
        success_eps: List[Dict[str, Any]] = []
        val_eps: List[Dict[str, Any]] = []
        eligible_eps: List[Dict[str, Any]] = []
        illegal_total = 0
        payoff_total = 0
        n_replay_candidates = 0
        n_chain_ok = 0
        n_chain_total = 0
        for ep in episodes:
            info = evaluate_capture_episode(ep, comp, catalog, spec, str(cid))
            # 把 strict 判定写回 episode，供 validate/dataset 的 success 交叉校验；
            # 该标签来自本局结构+引擎验证，不是输入自报。
            if info["strict_success"]:
                ep["episode_success"] = True
                ep["strict_success"] = True
                ep["outcome"] = "success"
                if not str(ep.get("comp_id", "") or ""):
                    # 首个严格成功的 comp 作为该 replay 的归属；dataset target 过滤用
                    ep["comp_id"] = str(cid)
            else:
                ep.setdefault("episode_success", False)
                ep.setdefault("outcome", "incomplete")
            sp = str(ep.get("split", "") or "")
            if not sp or sp == "unknown":
                sp = split_of_group(ep.get("group_id"))
            if sp in ("test", "evaluation"):
                continue
            n_chain_total += 1
            if str(ep.get("card_encoding", "") or "") in (
                    "", "unknown", "numeric_uncertain", "raw_card_id"):
                encoding_uncertain = True
            n_chain_ok += int(bool(info["complete_chain"])
                              and bool(info["engine_verified"]))
            illegal_total += int(info["illegal"])
            if sp == "val":
                # val 门要的是完整 val episode（不是把 val 成功混进训练成功）
                if info["complete_chain"] and info["engine_verified"]:
                    val_eps.append(info)
                continue
            if str(ep.get("quality_level", "")) in ("trajectory_replayable",
                                                    "executed_verified"):
                n_replay_candidates += 1
            payoff_total += int(info["payoff_events"])
            if info["offered_t12"] or info["buys"]:
                eligible_eps.append(info)
            if info["strict_success"]:
                success_eps.append(info)
                paths.append({
                    "episode_id": info["episode_id"],
                    "group_id": info["group_id"],
                    "steps": int(info["max_turn"]),
                    "keep_unique": info["keep_unique"],
                    "benefit_ok": info["benefit_ok"],
                    "sustained": info["sustained"],
                    "payoff_ok": info["payoff_ok"],
                    "cost": _sum_cost(info["buys"]),
                    "events": info["buys"],
                })
        success_ids = [e["episode_id"] for e in success_eps]
        val_ids = [e["episode_id"] for e in val_eps]
        # 独立大厅：同一个 group_id 只能算一次；episode 也按 id 去重
        success_lobbies = {e["group_id"] for e in success_eps}
        n_success = len(set(success_ids))
        n_lobbies = len(success_lobbies)
        n_eligible = len({e["group_id"] for e in eligible_eps})
        # complete_rate：所有候选 replay（含 val）中“完整合法链 + 引擎验证”的比例
        complete_rate = (float(n_chain_ok) / float(n_chain_total)
                         if n_chain_total > 0 else 0.0)
        # unknown 编码不能 ready/seed
        # 成功轨迹必须是 trajectory_replayable（全大厅动作链），仅 executed 不够
        _success_ids_set = {e["episode_id"] for e in success_eps}
        _success_traj = all(
            str(ep.get("quality_level", "")) == "trajectory_replayable"
            for ep in episodes if str(ep.get("episode_id", "")) in _success_ids_set)
        hard_ready = bool(
            n_lobbies >= int(min_success_lobbies) and n_success >= int(
                min_success_lobbies) and n_eligible >= int(min_success_lobbies)
            and complete_rate >= 0.999999 and illegal_total == 0
            and not encoding_uncertain and _success_traj)
        if hard_ready:
            status = "replay_ready"
        elif n_lobbies >= int(min_seed_lobbies):
            status = "feasible_seed"
        elif offered_ids:
            status = "opportunity_only"
        elif owned_ids:
            status = "observed_only"
        else:
            status = "needs_capture"
        if encoding_uncertain and status in ("replay_ready", "feasible_seed"):
            status = "needs_capture"
        cost = _mean_cost([p["cost"] for p in paths if p["cost"] is not None])
        uncertainty = {
            "replay_ready": 0.05, "feasible_seed": 0.35,
            "needs_offer_capture": 1.0, "opportunity_only": 0.7,
            "observed_only": 0.9, "needs_capture": 1.0,
            "spec_blocker": 1.0,
        }[status]
        if encoding_uncertain:
            uncertainty = min(1.0, uncertainty + 0.1)
        retention = (sum(1 for p in paths if p["sustained"]) / len(paths)
                     if paths else 0.0)
        score, score_reason = _score_comp(
            status=status, n_success=n_success, n_eligible=n_eligible,
            n_lobbies=n_lobbies, cost=cost, retention=retention,
            uncertainty=uncertainty)
        row = {
            "comp": str(cid),
            "name": str(comp.get("name", "")),
            "grade": str(comp.get("grade", "")),
            "candidate_status": status,
            "required_roles": {
                "keep_core": sorted(int(x) for x in req["keep_core"]),
                "amplifiers": sorted(int(x) for x in req["amps"]),
                "loop_buy": sorted(int(x) for x in req["loop_buy"]),
                "beneficiary": req["beneficiary"],
            },
            "evidence_episodes": len(set(evidence_ids)),
            "owned_episodes": len(set(owned_ids)),
            "offered_episodes": len(set(offered_ids)),
            "episode_ids": sorted(set(evidence_ids + success_ids + val_ids)),
            "replay_episode_ids": sorted(set(success_ids + val_ids)),
            "success_episode_ids": sorted(set(success_ids)),
            "val_episode_ids": sorted(set(val_ids)),
            "success_episodes": int(n_success),
            "val_episodes": int(len({e["group_id"] for e in val_eps})),
            "success_lobbies": int(n_lobbies),
            "eligible_n": int(n_eligible),
            "strict_success_lobbies": int(n_lobbies),
            # 行为门需要 320 大厅/bot-only/t15/clean 的**真实面板**；builder 只给
            # 数据侧大厅数，绝不把 eligible 冒充完整行为面板（gate 会 insufficient）。
            "games": int(len({str(e.get("group_id", ""))
                              for e in episodes if e.get("engine_verified")})),
            "panel_free": None,
            "bot_only": None,
            "clean": bool(n_chain_total > 0 and all(
                bool(e.get("clean_verified", False)) for e in episodes
                if e.get("engine_verified"))),
            "complete_rate": float(complete_rate),
            "illegal": int(illegal_total),
            "ban_hits": int(sum(1 for ep in episodes
                                if ep.get("_ban_hits", 0))),
            "engine_verified": bool(n_success > 0 and all(
                e["engine_verified"] for e in success_eps)),
            "payoff_events": int(payoff_total),
            "feasible_paths": paths,
            "cost": cost,
            "retention": float(retention),
            "encoding_uncertain": bool(encoding_uncertain),
            "uncertainty": float(uncertainty),
            "score": score,
            "score_reason": score_reason,
            "replay_ready_blockers": _blockers(
                status, n_lobbies, n_success, min_success_lobbies,
                complete_rate, encoding_uncertain),
        }
        comps_out[str(cid)] = row
        rows.append(row)
    rows.sort(key=_sort_key)
    coverage_block: Dict[str, Any] = {}
    # tempo 曲线：只拟合 train split；val/test/evaluation 不进入（B9）
    tempo_samples: List[Dict[str, Any]] = []
    tempo_groups: set = set()
    for ep in episodes:
        sp = str(ep.get("split", "") or "")
        if not sp or sp == "unknown":
            sp = split_of_group(ep.get("group_id"))
        if sp != "train":
            continue
        tempo_groups.add(str(ep.get("group_id", "")))
        tempo_samples.extend(tempo_samples_from_steps(
            ep.get("steps") or [], group_id=ep.get("group_id", "")))
    curve = TempoCurve.fit(tempo_samples, min_games=30, split="train",
                           source="capture_replay")
    os.makedirs(_abs(out_dir), exist_ok=True)
    ver_block = build_version_block(engine, expected_runtime=expected_runtime,
                                    ban_ids=ban_ids)
    tempo_path = os.path.join(_abs(out_dir), "tempo_curve.json")
    curve.save(tempo_path)
    # replays.jsonl
    replay_path = os.path.join(_abs(out_dir), "replays.jsonl")
    with open(replay_path, "w", encoding="utf-8") as fh:
        for ep in episodes:
            fh.write(json.dumps(ep, ensure_ascii=False, sort_keys=True) + "\n")
    replay_sha = sha256_file(replay_path)

    # ── 目标条件样本（只对指定 comp；executed/preference 分离）──────────
    samples_block: Dict[str, Any] = {}
    if samples_comp:
        cid = str(samples_comp)
        comp = (spec.comps or {}).get(cid)
        if comp is None:
            raise ValueError(f"samples comp {cid!r} 不在 spec")
        sample_catalog = CardCatalog(dict(spec.cards or {}))
        provenance = {
            "build_number": str(build_number),
            "rules_hash": str(ver_block.get("rules_hash", "") or ""),
            "catalog_hash": str(ver_block.get("catalog_hash", "") or ""),
            "layout_hash": str(ver_block.get("layout_hash", "") or ""),
            "ban_ids": list(ban_ids),
            "extractor_version": "b15_build_comp_replay/v3",
        }
        train_eps = [ep for ep in episodes
                     if str(ep.get("split", "")) == "train"]
        res = build_comp_samples(
            train_eps, comp, sample_catalog, comp_id=cid,
            provenance=provenance, max_prefer=int(samples_max_prefer),
            max_general=int(samples_max_general), split="train")
        index, arrays = pack_samples(res["samples"])
        sp = os.path.join(_abs(out_dir), samples_out or "samples.jsonl")
        shard = os.path.splitext(sp)[0] + "_shard.npz"
        np.savez_compressed(shard, **arrays)
        with open(sp, "w", encoding="utf-8") as fh:
            for row in index:
                fh.write(json.dumps(row, ensure_ascii=False,
                                    sort_keys=True) + "\n")
        samples_block = {
            "file": os.path.basename(sp),
            "shard": os.path.basename(shard),
            "sha256": sha256_file(sp),
            "shard_sha256": sha256_file(shard),
            "comp": cid,
            "n_train_episodes": int(len(train_eps)),
            "stats": dict(res["stats"]),
            "diag": dict(res["diag"]),
            "schema": "hsbg.comp_target_sample.v1",
        }
        # step digest 侧车：loader 用它重算比对 step_sha256 + 源 action + 数组 sha
        steps_path = os.path.join(_abs(out_dir), "samples_steps.jsonl")
        digest_rows = build_step_digest(index, arrays,
                                        replay_sha256=replay_sha)
        with open(steps_path, "w", encoding="utf-8") as fh:
            for row in digest_rows:
                fh.write(json.dumps(row, ensure_ascii=False,
                                    sort_keys=True) + "\n")
        samples_block["steps_file"] = os.path.basename(steps_path)
        samples_block["steps_sha256"] = sha256_file(steps_path)
        row = comps_out.get(cid)
        if row is not None:
            st = res["stats"]
            row["samples_n_total"] = int(st["n_samples_total"])
            row["samples_n_offer_take"] = int(st["n_offer_take"])
            row["samples_n_lineup_frame"] = int(st["n_lineup_frame"])
            row["samples_n_preference"] = int(st["n_preference"])
            row["samples_n_episodes"] = int(
                st.get("n_episodes_with_target_offer", 0))
            row["samples_path"] = os.path.basename(sp)
            row["samples_shard"] = os.path.basename(shard)
    # B15 V2：coverage 必须绑定到**这份** replay（sha + train split + train 数）
    if coverage_path:
        _n_train = sum(1 for ep in episodes
                       if str(ep.get("split", "")) == "train")
        coverage_block = _merge_coverage(
            comps_out, _read_json(coverage_path),
            replay_sha256=replay_sha, expected_split="train",
            expected_train_episodes=_n_train)
        rows.sort(key=_sort_key)
        for row in rows:
            if row.get("coverage_status", "").startswith("feasible") and \
                    row.get("score") is None:
                row["score"] = row.get("coverage_score")
                row["score_reason"] = "coverage_v2_score"
        # coverage 侧车（从源 replay 重算 step sha）也进 manifest，loader 用它
        _sf = str(coverage_block.get("steps_file", "") or "")
        if _sf:
            _sfp = _abs(_sf)
            if samples_block and os.path.isfile(_sfp):
                samples_block["steps_file"] = os.path.basename(_sfp)
                samples_block["steps_sha256"] = sha256_file(_sfp)
    # 课程（feasible_seed 可进课程；只有经过 gate 才 mastered）
    curr = CurriculumState()
    curr.plan(comps_out, allow_feasible_seed=True)
    curr.save(os.path.join(_abs(out_dir), "curriculum.json"))
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "generator": "scripts/b15_build_comp_replay.py",
        "spec_path": _rel(spec_path),
        "spec_sha256": sha256_file(_abs(spec_path)),
        "ban_ids": ban_ids,
        "build_number": str(build_number),
        "version": ver_block,
        "strict_clean": bool(strict_clean),
        "no_synthetic": bool(no_synthetic),
        "replay_file": "replays.jsonl",
        "replay_sha256": replay_sha,
        "coverage_file": (_rel(coverage_path) if coverage_path else ""),
        "coverage_sha256": (sha256_file(_abs(coverage_path))
                            if coverage_path else ""),
        "coverage": dict(coverage_block),
        "samples": dict(samples_block),
        "engine_report": (_rel(engine_report) if engine_report else ""),
        "engine_report_binding": dict(report_binding),
        "resplit": dict(resplit_stats),
        "tempo_curve": "tempo_curve.json",
        "tempo_curve_known": bool(curve.known),
        "tempo_curve_games": int(curve.n_games),
        "comps": comps_out,
        "curriculum": curr.to_dict(),
        "stats": {
            "episodes_captured": len(episodes),
            "episodes_from_inventory": len(captured),
            "episodes_from_extra": len(extra),
            "duplicate_episode_ids": int(dup),
            "rejected_capture": dict(rej_cap),
            "engine_verified_episodes": sum(
                1 for e in episodes if e.get("engine_verified")),
            "evidence_episodes": len(evidence_eps),
            "tempo_train_groups": len(tempo_groups),
            "comps_replay_ready": sum(
                1 for c in comps_out.values()
                if c["candidate_status"] == "replay_ready"),
            "comps_feasible_seed": sum(
                1 for c in comps_out.values()
                if c["candidate_status"] == "feasible_seed"),
            "comps_needs_capture": sum(
                1 for c in comps_out.values()
                if c["candidate_status"] == "needs_capture"),
            "comps_observed_only": sum(
                1 for c in comps_out.values()
                if c["candidate_status"] == "observed_only"),
            "comps_opportunity_only": sum(
                1 for c in comps_out.values()
                if c["candidate_status"] == "opportunity_only"),
            "comps_needs_offer_capture": sum(
                1 for c in comps_out.values()
                if c["candidate_status"] == "needs_offer_capture"),
            "replay_train_episodes": int(
                (coverage_block.get("n_train_episodes") or 0)),
            "coverage_replay_sha256": str(
                coverage_block.get("replay_sha256", "") or ""),
            "coverage_split_source": str(
                coverage_block.get("split_source", "") or ""),
            "encoding_uncertain_comps": sum(
                1 for c in comps_out.values() if c["encoding_uncertain"]),
            "coverage_feasible": int(coverage_block.get("n_feasible", 0)),
            "coverage_needs_offer_capture": len(
                (coverage_block.get("summary") or {}).get(
                    "needs_offer_capture") or []),
            "coverage_spec_blocker": len(
                (coverage_block.get("summary") or {}).get(
                    "spec_blocker") or []),
            "coverage_missing_distinct_cards": int(
                (coverage_block.get("summary") or {}).get(
                    "missing_distinct_cards") or 0),
            "coverage_lower_bound": True,
            "samples_total": int((samples_block.get("stats") or {}).get(
                "n_samples_total") or 0),
        },
        "notes": [
            "V2 可行性 = observed_offer_coverage：必需阵容卡在 train episode 的 "
            "shop/choice 里至少可选 1 次；不要求同局完成/strict_success。",
            "coverage 是下界（没观察到 != 不可能）；缺失卡逐张列出，不用池里存在冒充可玩。",
            "feasible_seed 可进课程；replay_ready 仍保留给 >=20 strict 成功大厅的旧路径。",
            "目标条件样本 executed/preference 分离：preference 不得进 replay_bc_loss。",
            "split 由 split_of_group 重算（--resplit）；同一 group 不跨 split。",
            "历史 review/obs 缺 mask/action/state 时只作为持有/offer 证据，不补造 BC。",
            "版本锁以实际运行时 37.0.2.256589 为准，不按 AGENTS 255790 冒充。",
        ],
    }
    manifest_path = os.path.join(_abs(out_dir), "manifest.json")
    with open(manifest_path, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2, sort_keys=True)
    cand_path = os.path.join(_abs(out_dir), "candidates.json")
    with open(cand_path, "w", encoding="utf-8") as fh:
        json.dump({"schema": "hsbg.comp_candidates.v1",
                   "created_at": manifest["created_at"],
                   "order": [r["comp"] for r in rows],
                   "comps": {r["comp"]: r for r in rows}},
                  fh, ensure_ascii=False, indent=2, sort_keys=True)
    return {"manifest": manifest, "manifest_path": manifest_path,
            "candidates_path": cand_path, "replay_path": replay_path,
            "tempo_path": tempo_path, "comps": comps_out,
            "coverage_path": (_abs(coverage_path) if coverage_path else ""),
            "samples_path": (os.path.join(_abs(out_dir), samples_out or
                                          "samples.jsonl")
                             if samples_comp else ""),
            "curriculum_path": os.path.join(_abs(out_dir), "curriculum.json")}


def _sum_cost(buys: Sequence[Mapping[str, Any]]) -> Optional[float]:
    vals = []
    for b in buys:
        c = b.get("cost")
        if c is None:
            return None
        try:
            vals.append(float(c))
        except (TypeError, ValueError):
            return None
    return float(sum(vals)) if vals else 0.0


def _mean_cost(vals: Sequence[Optional[float]]) -> Optional[float]:
    xs = [float(v) for v in vals if v is not None]
    return float(sum(xs) / len(xs)) if xs else None


def _score_comp(*, status: str, n_success: int, n_eligible: int,
                n_lobbies: int, cost: Optional[float], retention: float,
                uncertainty: float) -> Tuple[Optional[float], str]:
    if status != "replay_ready":
        return None, f"score only for replay_ready (status={status})"
    from hsbg.az.train.comp_curriculum import wilson_lower  # noqa: PLC0415
    lcb = wilson_lower(n_success, max(n_eligible, n_success))
    near = float(n_eligible) / (float(n_eligible) + 20.0)
    cost_norm = min(1.0, max(0.0, (float(cost) if cost is not None else 50.0)
                           / 100.0))
    score = (0.30 * lcb + 0.25 * min(float(n_success) / 50.0, 1.0)
             + 0.20 * near + 0.15 * (1.0 - cost_norm)
             + 0.10 * float(retention) - 0.20 * float(uncertainty))
    return round(float(score), 6), "ok"


def _blockers(status: str, n_lobbies: int, n_success: int, min_lobbies: int,
              complete_rate: float, encoding_uncertain: bool) -> List[str]:
    if status == "replay_ready":
        return []
    out = []
    if n_lobbies < min_lobbies:
        out.append(f"success_lobbies={n_lobbies}<{min_lobbies}")
    if n_success < min_lobbies:
        out.append(f"success_episodes={n_success}<{min_lobbies}")
    if complete_rate < 1.0:
        out.append("complete_mask_action_source_rate<1.0")
    if encoding_uncertain:
        out.append("card_encoding_uncertain")
    if status == "needs_capture":
        out.append("no_verified_offer_or_path")
    return out


def _sort_key(row: Mapping[str, Any]) -> Tuple[int, float, str, int]:
    rank = {"replay_ready": 0, "feasible_seed": 1, "needs_offer_capture": 2,
            "opportunity_only": 3, "observed_only": 4, "needs_capture": 5,
            "spec_blocker": 6}
    return (rank.get(str(row.get("candidate_status", "")), 9),
            -float(row.get("score") or 0.0),
            str(row.get("comp", "")), int(row.get("encoding_uncertain", 0)))


def merge_coverage_into_manifest(manifest_path: str, coverage_path: str, *,
                                 out_dir: str = "",
                                 notes: Optional[Sequence[str]] = None
                                 ) -> Dict[str, Any]:
    """**只更新 coverage/状态**，不重读 29 GB replay、不重写 replays.jsonl。

    用于 resplit 后按真实 train split 重算 coverage 的场景：coverage 必须绑定
    当前 manifest 的 replay sha、split=train、train episode 数一致，否则拒绝。
    """
    m = _read_json(manifest_path)
    base = os.path.dirname(os.path.abspath(manifest_path))
    replay_path = os.path.join(base, str(m.get("replay_file", "") or ""))
    if not os.path.isfile(replay_path):
        raise FileNotFoundError(f"manifest replay 不存在: {replay_path}")
    replay_sha = sha256_file(replay_path)
    want_sha = str(m.get("replay_sha256", "") or "")
    if want_sha and want_sha != replay_sha:
        raise ValueError(
            f"manifest.replay_sha256={want_sha[:12]}… != 实际 replay "
            f"{replay_sha[:12]}…（拒绝改写被替换的 replay）")
    cov = _read_json(coverage_path)
    rs = dict(m.get("resplit") or {})
    n_train = int((rs.get("counts") or {}).get("train", 0) or 0)
    if not n_train:
        n_train = int((m.get("samples") or {}).get("n_train_episodes", 0) or 0)
    comps = dict(m.get("comps") or {})
    block = _merge_coverage(
        comps, cov, replay_sha256=replay_sha, expected_split="train",
        expected_train_episodes=(n_train or None))
    for row in comps.values():
        if str(row.get("coverage_status", "")).startswith("feasible") and \
                row.get("score") is None:
            row["score"] = row.get("coverage_score")
            row["score_reason"] = "coverage_v2_score"
    m["comps"] = comps
    m["coverage"] = dict(block)
    m["coverage_file"] = _rel(coverage_path)
    m["coverage_sha256"] = sha256_file(_abs(coverage_path))
    sb = dict(m.get("samples") or {})
    _sf = str(block.get("steps_file", "") or "")
    if sb and _sf and os.path.isfile(_abs(_sf)):
        sb["steps_file"] = os.path.basename(_abs(_sf))
        sb["steps_sha256"] = sha256_file(_abs(_sf))
        m["samples"] = sb
    # 重新 plan：active 若被证据降级（feasible_seed -> needs_offer_capture），
    # 允许切到下一个真实 feasible_seed，而不是继续训练/报错。
    cur = dict(m.get("curriculum") or {})
    st = CurriculumState(
        state=str(cur.get("state", "inventory") or "inventory"),
        active_comp=str(cur.get("active_comp", "") or ""),
        order=[str(x) for x in (cur.get("order") or [])],
        budget=dict(cur.get("budget") or {}),
        history=list(cur.get("history") or []),
        last_gate=dict(cur.get("last_gate") or {}),
        rollback=dict(cur.get("rollback") or {}),
        mastered=[str(x) for x in (cur.get("mastered") or [])])
    st.plan(comps, allow_feasible_seed=True)
    m["curriculum"] = st.to_dict()
    # summary 统计
    stats = dict(m.get("stats") or {})
    stats.update({
        "coverage_feasible": int(block.get("n_feasible", 0)),
        "coverage_needs_offer_capture": len(
            (block.get("summary") or {}).get("needs_offer_capture") or []),
        "coverage_spec_blocker": len(
            (block.get("summary") or {}).get("spec_blocker") or []),
        "coverage_missing_distinct_cards": int(
            (block.get("summary") or {}).get("missing_distinct_cards") or 0),
        "coverage_replay_sha256": str(block.get("replay_sha256", "") or ""),
        "replay_train_episodes": int(block.get("n_train_episodes") or 0),
        "comps_replay_ready": sum(
            1 for c in comps.values()
            if c.get("candidate_status") == "replay_ready"),
        "comps_feasible_seed": sum(
            1 for c in comps.values()
            if c.get("candidate_status") == "feasible_seed"),
        "comps_needs_offer_capture": sum(
            1 for c in comps.values()
            if c.get("candidate_status") == "needs_offer_capture"),
        "comps_needs_capture": sum(
            1 for c in comps.values()
            if c.get("candidate_status") == "needs_capture"),
    })
    m["stats"] = stats
    m["notes"] = list(m.get("notes") or []) + [
        "coverage 由 v5 真实 train split 重算（split_of_group），"
        "replay_sha / split / n_train 三项绑定校验通过。"] + list(notes or [])
    target = os.path.join(_abs(out_dir), "manifest.json") if out_dir else \
        os.path.abspath(manifest_path)
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    tmp = target + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(m, fh, ensure_ascii=False, indent=2, sort_keys=True)
    os.replace(tmp, target)
    rows = sorted(comps.values(), key=_sort_key)
    with open(os.path.join(os.path.dirname(target), "candidates.json"),
              "w", encoding="utf-8") as fh:
        json.dump({"schema": "hsbg.comp_candidates.v1",
                   "created_at": m.get("created_at"),
                   "order": [str(r.get("comp")) for r in rows],
                   "comps": {str(r.get("comp")): r for r in rows}},
                  fh, ensure_ascii=False, indent=2, sort_keys=True)
    return {"manifest": m, "manifest_path": target,
            "coverage": block, "curriculum": st.to_dict()}


def write_samples_only(manifest_path: str, *, comp: str,
                       samples_out: str = "", samples_max_prefer: int = 32,
                       samples_max_general: int = 8, out_dir: str = "",
                       spec_path: str = "", quiet: bool = False
                       ) -> Dict[str, Any]:
    """只重建某套 comp 的目标 samples，**不重写/不重验 29 GB replay**。

    B15 V6 F1：读现有 manifest 绑定的 ``replays.jsonl``（单次流式通过，边读边算
    sha），只生成 samples/shard/digest，然后把 manifest 的 samples 块与 comp 的
    ``samples_n_*`` 绑到该 comp。旧 comp 的 samples 仅作为 ``samples_history``
    保留，不再冒充 active 的样本。
    """
    m = _read_json(manifest_path)
    base = os.path.dirname(os.path.abspath(manifest_path))
    replay = os.path.join(base, str(m.get("replay_file", "") or "replays.jsonl"))
    if not os.path.isfile(replay):
        raise FileNotFoundError(f"manifest replay 不存在: {replay}")
    want_sha = str(m.get("replay_sha256", "") or "")
    comps = dict(m.get("comps") or {})
    if str(comp) not in comps:
        raise ValueError(f"comp {comp!r} 不在 manifest")
    spec_p = str(spec_path or m.get("spec_path", "") or "")
    if not spec_p:
        raise ValueError("无法确定 spec（manifest.spec_path 为空）")
    spec = CompPlanSpec(spec_p)
    comp_obj = (spec.comps or {}).get(str(comp))
    if comp_obj is None:
        raise ValueError(f"comp {comp!r} 不在 spec")
    catalog = CardCatalog(dict(spec.cards or {}))
    ver = dict(m.get("version") or {})
    provenance = {
        "build_number": str(m.get("build_number", "") or ""),
        "rules_hash": str(ver.get("rules_hash", "") or ""),
        "catalog_hash": str(ver.get("catalog_hash", "") or ""),
        "layout_hash": str(ver.get("layout_hash", "") or ""),
        "ban_ids": list(m.get("ban_ids") or []),
        "extractor_version": "b15_build_comp_replay/v4",
    }
    holder: Dict[str, Any] = {"n_train": 0, "n_episodes": 0}

    def _stream() -> Iterable[Dict[str, Any]]:
        h = hashlib.sha256()
        with open(replay, "rb") as fh:
            for ln, line in enumerate(fh, 1):
                h.update(line)
                s = line.strip()
                if not s:
                    continue
                try:
                    ep = json.loads(s)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"{replay}:{ln} JSON 解析失败: {exc}") from exc
                holder["n_episodes"] = int(holder.get("n_episodes", 0)) + 1
                if str(ep.get("split", "") or "") == "train":
                    holder["n_train"] = int(holder.get("n_train", 0)) + 1
                yield ep
        holder["sha256"] = h.hexdigest()

    res = build_comp_samples(
        _stream(), comp_obj, catalog, comp_id=str(comp),
        provenance=provenance, max_prefer=int(samples_max_prefer),
        max_general=int(samples_max_general), split="train", quiet=quiet)
    replay_sha = str(holder.get("sha256", "") or "")
    if want_sha and replay_sha != want_sha:
        raise ValueError(
            f"manifest.replay_sha256={want_sha[:12]}… != 实际 replay "
            f"{replay_sha[:12]}…（拒绝为被替换的 replay 生成样本）")
    index, arrays = pack_samples(res["samples"])
    out = os.path.abspath(out_dir or base)
    os.makedirs(out, exist_ok=True)
    name = str(samples_out or f"samples_c{comp}.jsonl")
    sp = os.path.join(out, name)
    shard = os.path.splitext(sp)[0] + "_shard.npz"
    np.savez_compressed(shard, **arrays)
    with open(sp, "w", encoding="utf-8") as fh:
        for row in index:
            fh.write(json.dumps(row, ensure_ascii=False,
                                sort_keys=True) + "\n")
    steps_path = os.path.splitext(sp)[0] + "_steps.jsonl"
    digest_rows = build_step_digest(index, arrays, replay_sha256=replay_sha)
    with open(steps_path, "w", encoding="utf-8") as fh:
        for row in digest_rows:
            fh.write(json.dumps(row, ensure_ascii=False,
                                sort_keys=True) + "\n")
    block = {
        "file": os.path.basename(sp),
        "shard": os.path.basename(shard),
        "sha256": sha256_file(sp),
        "shard_sha256": sha256_file(shard),
        "comp": str(comp),
        "n_train_episodes": int(holder.get("n_train", 0)),
        "stats": dict(res["stats"]),
        "diag": dict(res["diag"]),
        "schema": "hsbg.comp_target_sample.v1",
        "steps_file": os.path.basename(steps_path),
        "steps_sha256": sha256_file(steps_path),
        "source_replay_sha256": replay_sha,
    }
    old = dict(m.get("samples") or {})
    hist = [dict(x) for x in (m.get("samples_history") or [])]
    if old and str(old.get("comp", "") or "") not in ("", str(comp)):
        archived = dict(old)
        archived["reason"] = (f"superseded_by_comp{comp}（旧 comp "
                              f"{old.get('comp')} 只作历史，不参与训练）")
        hist.append(archived)
    m["samples"] = block
    m["samples_history"] = hist
    row = dict(comps[str(comp)])
    st = res["stats"]
    row.update({
        "samples_n_total": int(st["n_samples_total"]),
        "samples_n_offer_take": int(st["n_offer_take"]),
        "samples_n_lineup_frame": int(st["n_lineup_frame"]),
        "samples_n_preference": int(st["n_preference"]),
        "samples_n_episodes": int(st.get("n_episodes_with_target_offer", 0)),
        "samples_path": os.path.basename(sp),
        "samples_shard": os.path.basename(shard),
        "samples_steps_file": os.path.basename(steps_path),
    })
    comps[str(comp)] = row
    m["comps"] = comps
    stats = dict(m.get("stats") or {})
    stats["samples_total"] = int(st["n_samples_total"])
    stats["samples_comp"] = str(comp)
    stats["samples_train_episodes"] = int(holder.get("n_train", 0))
    m["stats"] = stats
    cur = dict(m.get("curriculum") or {})
    stt = CurriculumState(
        state=str(cur.get("state", "inventory") or "inventory"),
        active_comp=str(cur.get("active_comp", "") or ""),
        order=[str(x) for x in (cur.get("order") or [])],
        budget=dict(cur.get("budget") or {}),
        history=list(cur.get("history") or []),
        last_gate=dict(cur.get("last_gate") or {}),
        rollback=dict(cur.get("rollback") or {}),
        mastered=[str(x) for x in (cur.get("mastered") or [])])
    stt.plan(comps, allow_feasible_seed=True)
    m["curriculum"] = stt.to_dict()
    m.setdefault("notes", [])
    if isinstance(m["notes"], list):
        m["notes"] = list(m["notes"]) + [
            f"comp {comp} 目标 samples 由现有 v5 replay 单次流式重建"
            f"（{st['n_samples_total']} 条，source action/mask sha 已进 digest）；"
            f"旧 comp {old.get('comp')} 样本仅存档在 samples_history。"]
    target = os.path.join(out, "manifest.json")
    tmp = target + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(m, fh, ensure_ascii=False, indent=2, sort_keys=True)
    os.replace(tmp, target)
    cand_path = os.path.join(out, "candidates.json")
    if os.path.isfile(cand_path):
        try:
            cand = _read_json(cand_path)
            cand["comps"] = {str(r.get("comp")): r
                            for r in sorted(comps.values(), key=_sort_key)}
            with open(cand_path, "w", encoding="utf-8") as fh:
                json.dump(cand, fh, ensure_ascii=False, indent=2,
                          sort_keys=True)
        except (OSError, ValueError):
            pass
    return {"manifest": m, "manifest_path": target, "samples_block": block,
            "stats": st, "replay_sha256": replay_sha,
            "n_train_episodes": int(holder.get("n_train", 0))}


def _runtime_build_default() -> str:
    info = None
    try:
        from hsbg.az.train.version_lock import engine_version_info  # noqa: PLC0415
        info = engine_version_info()
    except Exception:  # noqa: BLE001
        info = None
    if info and info.get("available") and info.get("game_version"):
        return str(info["game_version"])
    return str(RUNTIME_BASELINE)


def main() -> int:
    ap = argparse.ArgumentParser(description="B15 构建 comp replay 课程数据")
    ap.add_argument("--inventory", default="",
                    help="capture inventory（--merge-coverage 时可省略）")
    ap.add_argument("--spec", default="data/comp_bias_current_25.json")
    ap.add_argument("--out", default="")
    ap.add_argument("--merge-coverage", action="store_true",
                    help="只把 coverage 合进现有 manifest（不重读 replay）")
    ap.add_argument("--manifest", default="",
                    help="--merge-coverage 的目标 manifest")
    ap.add_argument("--capture", nargs="*", default=[],
                    help="额外 replay episode JSONL/目录（schema v1）")
    ap.add_argument("--strict-clean", action="store_true",
                    help="只接受引擎验证通过且 ban 元数据完整的 step")
    ap.add_argument("--no-synthetic", action="store_true",
                    help="拒绝 synthetic/interpolated origin")
    ap.add_argument("--ban-trinkets", default=BAN_TRINKET_DEFAULT)
    ap.add_argument("--build-number", default="",
                    help="capture replay 必须是当前 build（空=读实际引擎 data_info）")
    ap.add_argument("--min-success-lobbies", type=int, default=20)
    ap.add_argument("--min-seed-lobbies", type=int, default=5)
    ap.add_argument("--coverage", default="",
                    help="b15_offer_coverage.py 的 coverage.json（V2 可行性证据）")
    ap.add_argument("--engine-report", default="",
                    help="b15_replay_validate.py 的 validate.json（复用已验引擎证据）")
    ap.add_argument("--replay-sha256", default="",
                    help="capture replay sha（与 engine report 绑定；空=不比对）")
    ap.add_argument("--resplit", action="store_true",
                    help="按 split_of_group(group_id) 重算 80/10/10 split")
    ap.add_argument("--samples-comp", default="",
                    help="为哪套 comp 生成目标条件 samples.jsonl（空=不生成）")
    ap.add_argument("--samples-only", action="store_true",
                    help="只重建 --samples-comp 的 samples（读现有 replay，"
                         "不重写/不重验 29 GB；需 --manifest）")
    ap.add_argument("--samples-out", default="",
                    help="samples 文件名（默认 samples.jsonl；--samples-only "
                         "默认 samples_c<comp>.jsonl）")
    ap.add_argument("--samples-max-prefer", type=int, default=32,
                    help="每局 preference 样本上限（防长局垄断）")
    ap.add_argument("--samples-max-general", type=int, default=8,
                    help="每局 general 样本上限")
    ap.add_argument("--require-ready", action="store_true",
                    help="没有任何 replay_ready/feasible_seed 时返回非零")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()
    ban_ids = [x.strip() for x in str(args.ban_trinkets or "").split(",")
               if x.strip()]
    if not ban_ids:
        print("[build][error] ban 列表不能为空（BG36_MagicItem_414 非可选）",
              file=sys.stderr)
        return 2
    if BAN_TRINKET_DEFAULT not in ban_ids:
        print(f"[build][error] ban 列表缺少固定必禁 {BAN_TRINKET_DEFAULT}",
              file=sys.stderr)
        return 2
    build_number = str(args.build_number or "").strip() or _runtime_build_default()
    if args.samples_only:
        if not args.manifest or not args.samples_comp:
            print("[build][error] --samples-only 需要 --manifest 与 --samples-comp",
                  file=sys.stderr)
            return 2
        try:
            r = write_samples_only(
                str(args.manifest), comp=str(args.samples_comp),
                samples_out=str(args.samples_out or ""),
                samples_max_prefer=int(args.samples_max_prefer),
                samples_max_general=int(args.samples_max_general),
                out_dir=str(args.out or ""), spec_path=str(args.spec or ""),
                quiet=bool(args.quiet))
        except (OSError, ValueError) as exc:
            print(f"[build][error] {exc}", file=sys.stderr)
            return 1
        sb = r["samples_block"]
        print(f"[build] samples-only -> {r['manifest_path']}")
        print(f"[build] comp={args.samples_comp} "
              f"n_samples={sb['stats']['n_samples_total']} "
              f"take={sb['stats']['n_offer_take']} "
              f"preference={sb['stats']['n_preference']} "
              f"frame={sb['stats']['n_lineup_frame']} "
              f"train_eps={r['n_train_episodes']} "
              f"replay_sha={r['replay_sha256'][:12]}…")
        print(f"[build] files: {sb['file']} / {sb['shard']} / "
              f"{sb['steps_file']}")
        return 0
    if args.merge_coverage:
        if not args.manifest or not args.coverage:
            print("[build][error] --merge-coverage 需要 --manifest 与 --coverage",
                  file=sys.stderr)
            return 2
        try:
            r = merge_coverage_into_manifest(
                str(args.manifest), str(args.coverage),
                out_dir=str(args.out or ""))
        except (OSError, ValueError) as exc:
            print(f"[build][error] {exc}", file=sys.stderr)
            return 1
        m = r["manifest"]
        print(f"[build] merged coverage -> {r['manifest_path']}")
        print(f"[build] coverage feasible={m['stats']['coverage_feasible']} "
              f"needs_offer_capture={m['stats']['comps_needs_offer_capture']} "
              f"train={m['stats'].get('replay_train_episodes')} "
              f"active={r['curriculum'].get('active_comp')} "
              f"state={r['curriculum'].get('state')}")
        for row in sorted(m["comps"].values(), key=_sort_key):
            print(f"  comp {row['comp']:>2} status={row['candidate_status']:<20} "
                  f"cov_lineup={row.get('coverage_lineup')} "
                  f"offer_ep={row.get('n_episodes_with_target_offer')}")
        return 0
    if not args.inventory or not args.out:
        print("[build][error] 需要 --inventory 与 --out（或 --merge-coverage）",
              file=sys.stderr)
        return 2
    inv = _read_json(args.inventory)
    res = build(inv, args.spec, out_dir=args.out, ban_ids=ban_ids,
                strict_clean=bool(args.strict_clean),
                no_synthetic=bool(args.no_synthetic),
                captures=list(args.capture or []),
                min_success_lobbies=int(args.min_success_lobbies),
                min_seed_lobbies=int(args.min_seed_lobbies),
                build_number=build_number,
                coverage_path=str(args.coverage or ""),
                engine_report=str(args.engine_report or ""),
                replay_sha256=str(args.replay_sha256 or ""),
                resplit=bool(args.resplit),
                samples_comp=str(args.samples_comp or ""),
                samples_out=str(args.samples_out or "samples.jsonl"),
                samples_max_prefer=int(args.samples_max_prefer),
                samples_max_general=int(args.samples_max_general))
    m = res["manifest"]
    print(f"[build] -> {res['manifest_path']}")
    print(f"[build] build={m['build_number']} "
          f"runtime={m['version'].get('actual_game_version', '')} "
          f"replay_ready={m['stats']['comps_replay_ready']} "
          f"feasible_seed={m['stats']['comps_feasible_seed']} "
          f"needs_capture={m['stats']['comps_needs_capture']} "
          f"coverage_feasible={m['stats']['coverage_feasible']} "
          f"coverage_missing={m['stats']['coverage_missing_distinct_cards']} "
          f"captured_eps={m['stats']['episodes_captured']} "
          f"engine_verified={m['stats']['engine_verified_episodes']} "
          f"samples={m['stats']['samples_total']} "
          f"tempo_known={m['tempo_curve_known']}")
    print(f"[build] comps order: {m['curriculum'].get('order')}")
    print(f"[build] curriculum: {res['curriculum_path']}")
    if args.require_ready and (m["stats"]["comps_replay_ready"]
                               + m["stats"]["comps_feasible_seed"]) == 0:
        print("[build][error] --require-ready 但没有任何 replay_ready/"
              "feasible_seed comp", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
