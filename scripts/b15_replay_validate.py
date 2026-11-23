#!/usr/bin/env python3
"""B15 replay manifest 合法性 / 资源 / ban / 分组 split / 版本锁校验（design §9）。

只读 manifest 与 replay JSONL；``--replay-engine`` 用当前 Rust 引擎逐步重放
``state_json``（pre/apply/post + mask + 资源 + ban + restore 中间状态）。缺 state 的
旧数据只能记 ``skipped_no_state``；在 ``--require-clean`` 下这是**硬失败**，绝不
返回 ``ok=True, verified_steps=0``。

退出码：0=全部通过（或如实标注 needs_capture 且无硬错误）；1=存在硬失败。

用法::

    python scripts/b15_replay_validate.py \
      --manifest artifacts/b15_replay_v1/manifest.json \
      --replay-engine --require-ban BG36_MagicItem_414 --require-clean \
      --out artifacts/b15_replay_v1/validate.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
from collections.abc import Mapping as _ABCMapping
from typing import Any, Dict, List, Mapping, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import numpy as np  # noqa: E402

from hsbg.az.train.common import mask_from_bytes as _mask_from_bytes, obs_arrays as _obs_arrays  # noqa: E402
from hsbg.az.train.comp_curriculum import CurriculumState  # noqa: E402
from hsbg.az.train.comp_replay import (  # noqa: E402
    BAN_TRINKET_DEFAULT,
    MANIFEST_SCHEMA,
    _strict_mask,
    iter_replay_jsonl,
    load_manifest,
    sha256_file,
    split_of_group,
    validate_manifest,
)
from hsbg.az.train.version_lock import (  # noqa: E402
    AGENTS_BASELINE,
    RUNTIME_BASELINE,
    catalog_hash,
    engine_version_info,
    manifest_version_errors,
    rules_hash,
    version_lock_report,
)


def _hash_state(state: str) -> str:
    return hashlib.sha256(str(state).encode("utf-8")).hexdigest()


def _banned_text(haystack: str, bans: List[str]) -> List[str]:
    return [b for b in bans if b and b in haystack]


_BAN_RULE_RE = re.compile(r'"banned_trinkets"\s*:\s*\[[^\]]*\]')


def _state_may_contain_ban(state_text: str, bans: List[str]) -> bool:
    """文本级快速判定：ban ID 只出现在 rules ``banned_trinkets`` 时不算污染。

    320 局 × 每步 state（~300KB）逐节点 Python 扫描太慢；先用 C 级子串/正则
    判断，只有真正可疑才 ``json.loads`` + ``_scan_ban`` 精查。
    """
    if not isinstance(state_text, str) or not state_text:
        return False
    hit = [b for b in bans if b and b in state_text]
    if not hit:
        return False
    scrubbed = _BAN_RULE_RE.sub('"banned_trinkets":[]', state_text)
    return any(b in scrubbed for b in hit)


def _scan_ban(obj: Any, bans: List[str], *,
              skip_keys: Any = ("cfg", "config"),
              _depth: int = 0) -> List[str]:
    """递归查实际状态里的 ban ID；``skip_keys``（rules cfg/config）不算污染。"""
    hits: List[str] = []
    if _depth > 16:
        return hits
    if isinstance(obj, dict):  # 状态来自 json.loads：dict 快路径（避免 ABCMeta）
        for k, v in obj.items():
            if str(k) in skip_keys:
                continue
            hits.extend(_scan_ban(v, bans, skip_keys=skip_keys,
                                  _depth=_depth + 1))
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            hits.extend(_scan_ban(v, bans, skip_keys=skip_keys,
                                  _depth=_depth + 1))
    elif isinstance(obj, str):
        hits.extend(b for b in bans if b and b == obj)
    return hits


def engine_replay_episode(ep: Mapping[str, Any], *, ban_ids: List[str],
                          max_steps: int = 4000,
                          require_complete_state: bool = True,
                          expected_build: str = "") -> Dict[str, Any]:
    """用当前引擎重放；缺 state_json 的 step 在 required 模式下直接失败。"""
    try:
        from hsbg.az.train.common import load_engine  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"load_engine_failed: {exc}",
                "verified_steps": 0, "skipped_no_state": 0}
    try:
        E = load_engine()
        info = engine_version_info(E)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"engine_init_failed: {exc}",
                "verified_steps": 0, "skipped_no_state": 0}
    errors: List[str] = []
    if not [str(b) for b in ban_ids if str(b).strip()]:
        return {"ok": False, "error": "ban_ids_empty（固定必禁非可选）",
                "verified_steps": 0, "skipped_no_state": 0}
    rules_ban = []
    try:
        _sj0 = json.loads(ep.get("steps", [{}])[0].get("state_json") or "{}")
        rules_ban = [str(x) for x in (
            ((_sj0.get("cfg") or {}).get("banned_trinkets")) or [])]
    except (TypeError, ValueError):
        rules_ban = []
    for b in ban_ids:
        if b and b not in rules_ban:
            errors.append(f"实际 rules.banned_trinkets 缺 {b}（只能核验真实规则）")
    # 版本锁：manifest/source 自报 build 必须与当前运行时一致
    want_build = str(expected_build or ep.get("build_number", "")
                     or (ep.get("source") or {}).get("build_number", "") or "")
    if want_build:
        if str(want_build) == AGENTS_BASELINE and info.get("game_version") != AGENTS_BASELINE:
            errors.append(
                f"build_number={want_build} 是 AGENTS 文档基线，不能冒充运行时 "
                f"{info.get('game_version')}")
        elif str(want_build) != str(info.get("game_version", "")):
            errors.append(
                f"stale_build:{want_build}!={info.get('game_version')}")
    if require_complete_state:
        src = ep.get("source") or {}
        if not str(src.get("rules_hash", "") or ""):
            errors.append("source.rules_hash 缺失（版本锁）")
        else:
            cur_rules = rules_hash(E, ban_ids=ban_ids)
            if cur_rules and str(src["rules_hash"]) != cur_rules:
                errors.append("source.rules_hash 与当前引擎不一致")
        if not str(src.get("catalog_hash", "") or ""):
            errors.append("source.catalog_hash 缺失（catalog 锁）")
        else:
            cur_cat = catalog_hash(E)
            if cur_cat and str(src["catalog_hash"]) != cur_cat:
                errors.append("source.catalog_hash 与当前引擎不一致")
    verified = 0
    skipped = 0
    state = None
    for i, st in enumerate(ep.get("steps") or []):
        sj = st.get("state_json")
        if sj is None:
            if state is None:
                skipped += 1
                if require_complete_state:
                    errors.append(f"step[{i}] 缺 state_json（require-complete-state）")
                continue
        else:
            try:
                state = sj if isinstance(sj, str) else json.dumps(sj)
            except (TypeError, ValueError) as exc:  # noqa: BLE001
                errors.append(f"step[{i}] state_json 序列化失败: {exc}")
                break
        if state is None or not isinstance(state, str):
            skipped += 1
            if require_complete_state:
                errors.append(f"step[{i}] 无可用 state（require-complete-state）")
            continue
        try:
            sj_obj = json.loads(state)
        except json.JSONDecodeError:
            errors.append(f"step[{i}] state_json 不是合法 JSON")
            break
        # 中间/恢复状态 ban：跳过 rules.cfg（合法禁用列表），但 offer/grant/restore
        # /持有/实际授予都在其它字段里查（B4/B7）。先文本快筛，避免每步万级节点扫描。
        hits = (_scan_ban(sj_obj, ban_ids)
                if _state_may_contain_ban(state, ban_ids) else [])
        if hits:
            errors.append(f"step[{i}] 实际状态含 ban（offer/grant/restore）: {hits}")
            break
        try:
            game = E.Game.from_json(state)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"step[{i}] state 载入失败: {exc}")
            break
        try:
            seat = int(st.get("seat", ep.get("seat", 0)) or 0)
            a = int(st.get("action"))
            if a < 0 or a >= 245:
                errors.append(f"step[{i}] action 越界 {a}")
                break
            # pre_state_hash 必须存在且与 state_json 一致（缺 hash 不接受）
            pre = st.get("pre_state_hash")
            if not pre:
                errors.append(f"step[{i}] 缺 pre_state_hash")
                break
            got_pre = _hash_state(state)
            if str(pre) not in (got_pre, state):
                errors.append(f"step[{i}] pre_state_hash 与 state_json 不一致")
                break
            # 引擎 obs/cards/mask 与记录逐项一致（不是只查 action 合法）
            eng_f, eng_c = _obs_arrays(game.observe(seat))
            rec_f = st.get("features")
            rec_c = st.get("cards")
            if rec_f is None or rec_c is None:
                errors.append(f"step[{i}] 记录缺 features/cards")
                break
            if not np.array_equal(np.asarray(rec_f, dtype=np.float32).reshape(-1),
                                  eng_f):
                errors.append(f"step[{i}] features 与引擎 pre 观测不一致")
                break
            if not np.array_equal(np.asarray(rec_c).reshape(-1).astype(np.int32),
                                  eng_c):
                errors.append(f"step[{i}] cards 与引擎 pre 观测不一致")
                break
            eng_mask = _mask_from_bytes(game.legal_mask(seat))
            rec_mask = st.get("mask")
            if rec_mask is None:
                errors.append(f"step[{i}] 缺 mask")
                break
            rec_ma, m_err = _strict_mask(rec_mask, int(eng_mask.size))
            if rec_ma is None:
                errors.append(f"step[{i}] mask fail-closed: {m_err}")
                break
            if not np.array_equal(rec_ma, eng_mask):
                errors.append(f"step[{i}] mask 与引擎 legal_mask 不一致")
                break
            if not bool(eng_mask[a]):
                errors.append(f"step[{i}] action {a} 不在引擎 legal_mask 内")
                break
            if st.get("accepted") is not True:
                errors.append(f"step[{i}] accepted 不是 bool True（拒绝自报）")
                break
            # 实际视图/恢复状态里的 ban（含饰品授予/注入）；view 里合法 rules
            # cfg 不算污染，必须 JSON 解析后跳过 cfg。**view 读取异常不得吞掉**：缺
            # 恢复视图 = 缺证据，必须 fail-closed（B4）。
            try:
                _vtxt = game.view(seat)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"step[{i}] game.view() 失败（缺恢复视图）: "
                              f"{type(exc).__name__}: {exc}")
                break
            if not isinstance(_vtxt, str) or not _vtxt.strip():
                errors.append(f"step[{i}] game.view() 返回空/非字符串")
                break
            try:
                _vobj = json.loads(_vtxt)
            except (TypeError, ValueError) as exc:
                errors.append(f"step[{i}] game.view() 不是合法 JSON: {exc}")
                break
            vh = (_scan_ban(_vobj, ban_ids)
                  if _state_may_contain_ban(_vtxt, ban_ids) else [])
            if vh:
                errors.append(f"step[{i}] 可见/恢复视图含 ban: {vh}")
                break
            game.step(seat, a)
            post = game.state_json()
            want = st.get("post_state_hash")
            if not want:
                errors.append(f"step[{i}] 缺 post_state_hash")
                break
            got = _hash_state(post)
            if str(want) not in (got, post):
                errors.append(f"step[{i}] post_state_hash 不一致")
                break
            # post 也要查实际状态 ban（不能只查 pre）
            try:
                ph = (_scan_ban(json.loads(post), ban_ids)
                      if _state_may_contain_ban(post, ban_ids) else [])
                if ph:
                    errors.append(f"step[{i}] post 状态含 ban: {ph}")
                    break
            except json.JSONDecodeError:
                errors.append(f"step[{i}] post state_json 非法")
                break
            # 资源守恒（有字段时必须一致）
            gb, ga, cost = st.get("gold_before"), st.get("gold_after"), st.get("cost")
            if a in (3,) or 8 <= a < 16:
                if None in (gb, ga, cost):
                    errors.append(f"step[{i}] buy/upgrade 缺 gold_before/after/cost")
                    break
                try:
                    _gb, _ga, _cost = float(gb), float(ga), float(cost)
                except (TypeError, ValueError):
                    errors.append(f"step[{i}] 资源字段非数值")
                    break
                if not (math.isfinite(_gb) and math.isfinite(_ga)
                        and math.isfinite(_cost)):
                    errors.append(f"step[{i}] 资源字段含 NaN/Inf")
                    break
                if abs((_gb - _cost) - _ga) > 1e-6:
                    errors.append(f"step[{i}] buy/upgrade 资源不守恒")
                    break
            state = post
            verified += 1
        except Exception as exc:  # noqa: BLE001
            errors.append(f"step[{i}] step 执行失败: {type(exc).__name__}: {exc}")
            break
        if verified > int(max_steps):
            errors.append(f"超过 max_steps={max_steps}")
            break
    if verified > 0:
        # 终局必须由 finalize 时刻的真实 state 证明；最后 learner post 之后还有
        # bot/战斗，不能拿它冒充终局（B4）。
        fin = ep.get("final_state_json")
        fin_hash = ep.get("final_state_hash")
        want_term = ep.get("terminated")
        if require_complete_state and not fin:
            errors.append("缺 final_state_json（无法证明真实终局）")
        if fin:
            if not fin_hash or _hash_state(fin) != str(fin_hash):
                errors.append("final_state_hash 与 final_state_json 不一致")
            else:
                try:
                    last = E.Game.from_json(fin if isinstance(fin, str)
                                            else json.dumps(fin))
                    if want_term is not None and bool(want_term) != bool(
                            last.is_over()):
                        errors.append(
                            f"声明 terminated={want_term} 与 final state "
                            f"{last.is_over()} 不符")
                except Exception:  # noqa: BLE001
                    errors.append("final_state_json 无法载入以校验终局")
    ok = bool(not errors and verified > 0
              and (not require_complete_state or skipped == 0))
    return {"ok": bool(ok), "errors": errors, "verified_steps": int(verified),
            "skipped_no_state": int(skipped),
            "engine_game_version": str(info.get("game_version", "") or ""),
            "rules_version": str(info.get("server_rules_version", "") or "")}


def audit_manifest(m: Mapping[str, Any], report: Mapping[str, Any], *,
                   require_clean: bool,
                   require_ban: List[str],
                   engine: Any = None) -> List[str]:
    errs: List[str] = []
    bans = [str(x) for x in (m.get("ban_ids") or [])]
    if not require_ban:
        errs.append("--require-ban 不能为空（固定必禁 ID 非可选）")
    for b in require_ban:
        if b not in bans:
            errs.append(f"manifest.ban_ids 缺少 {b}")
    if str(m.get("schema", "")) != MANIFEST_SCHEMA:
        errs.append("manifest schema 非法")
    errs.extend(manifest_version_errors(m, engine=engine, require=True,
                                        ban_ids=require_ban))
    build = str(m.get("build_number", "") or "")
    if build == AGENTS_BASELINE:
        errs.append("manifest.build_number 仍是 AGENTS 文档基线 255790")
    # B9：build_number 必须等于授权运行时（不能只写“不是 255790”）
    if build != RUNTIME_BASELINE:
        errs.append(f"manifest.build_number={build!r} != 授权运行时 {RUNTIME_BASELINE}")
    # comp 自报 status 与计数/证据一致
    for cid, comp in dict(m.get("comps") or {}).items():
        status = str(comp.get("candidate_status", "") or "")
        n_lob = int(comp.get("strict_success_lobbies", 0) or 0)
        n_success = int(comp.get("success_episodes", 0) or 0)
        if status == "replay_ready":
            if n_lob < 20 or n_success < 20:
                errs.append(f"comp {cid} 标 replay_ready 但 success<20")
            if int(comp.get("val_episodes", 0) or 0) < 20:
                errs.append(f"comp {cid} replay_ready 但 val_episodes<20")
            cr = float(comp.get("complete_rate", 0.0) or 0.0)
            if cr < 0.999999:
                errs.append(f"comp {cid} replay_ready 但 complete_rate<1")
            if int(comp.get("illegal", 0) or 0) != 0:
                errs.append(f"comp {cid} illegal!=0")
            if int(comp.get("ban_hits", 0) or 0) != 0:
                errs.append(f"comp {cid} ban_hits!=0")
            if not bool(comp.get("engine_verified", False)):
                errs.append(f"comp {cid} replay_ready 但 engine_verified=False")
            if bool(comp.get("encoding_uncertain", False)):
                errs.append(f"comp {cid} replay_ready 但 encoding_uncertain=True")
        elif status == "feasible_seed":
            # B15 V2：observed_offer_coverage 达标即可（不再要求 >=5 成功大厅）。
            cov_ok = str(comp.get("coverage_status", "") or "").startswith(
                "feasible")
            if n_lob < 5 and not cov_ok:
                errs.append(f"comp {cid} 标 feasible_seed 但 lobby<5 且无 coverage 证据")
            if cov_ok:
                if float(comp.get("coverage_lineup", 0.0) or 0.0) < 0.999999:
                    errs.append(f"comp {cid} coverage_lineup<1")
                if not bool(comp.get("coverage_channels_verified", False)):
                    errs.append(f"comp {cid} coverage channels 未验证")
                if not bool(comp.get("coverage_encoding_verified", False)):
                    errs.append(f"comp {cid} coverage encoding 未验证")
                if not bool(comp.get("coverage_ban_clean", False)):
                    errs.append(f"comp {cid} coverage ban 不干净")
    # curriculum 状态一致
    cur = m.get("curriculum") or {}
    active = str(cur.get("active_comp", "") or "")
    if active:
        comp = (m.get("comps") or {}).get(active) or {}
        _st = str(comp.get("candidate_status", ""))
        _cov_ok = str(comp.get("coverage_status", "") or "").startswith("feasible")
        if _st == "replay_ready":
            pass
        elif _st == "feasible_seed" and _cov_ok:
            pass
        else:
            errs.append(f"active comp {active} 不是 replay_ready/feasible_seed(coverage)")
    if str(cur.get("state", "") or "") == "data_repair" and active:
        errs.append("data_repair 状态下不应有 active_comp")
    # replay episode 自洽
    if require_clean:
        for ep in iter_replay_jsonl(
                os.path.join(str(m.get("_dir", "")),
                             str(m.get("replay_file", "")))):
            if not bool(ep.get("clean_verified", False)):
                errs.append(
                    f"episode {ep.get('episode_id')} 未 clean_verified（--require-clean）")
                break
            if str((ep.get("source") or {}).get("verified_by", "")) != "engine":
                errs.append(
                    f"episode {ep.get('episode_id')} clean 来源不是 engine")
                break
    if int(report.get("stats", {}).get("invalid_episodes", 0) or 0) > 0:
        errs.append("存在 invalid episode")
    # 引擎验证必须**逐条**覆盖 replay episode；自报 clean/verified 不算证据
    eng = report.get("engine") or None
    n_eps = int(report.get("stats", {}).get("episodes", 0) or 0)
    if require_clean:
        if not eng:
            errs.append("--require-clean 但未运行 --replay-engine（拒绝自报 clean）")
        else:
            if int(eng.get("verified_episodes", 0) or 0) != n_eps:
                errs.append(
                    f"engine verified {eng.get('verified_episodes')}/{n_eps}，"
                    "未逐条验证")
    return errs


def _canonical_episode(ep: Mapping[str, Any]) -> bytes:
    """去掉**只由 resplit 变化**的字段后 canonical 化一局（内容绑定用）。

    B15 V2：v4/v5 只差 ``split``（以及重写时补的 ``source.original_split``），
    去掉这两个字段后序列必须逐局相等，才能把 v4 的 320 引擎报告绑定到 v5。
    """
    e = dict(ep)
    e.pop("split", None)
    src = e.get("source")
    if isinstance(src, Mapping):
        s = dict(src)
        s.pop("original_split", None)
        e["source"] = s
    return json.dumps(e, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def _replay_content_binding(path_a: str, path_b: str) -> Dict[str, Any]:
    """流式逐局比对两份 replay 的 canonical 内容（不整文件入内存）。"""
    h_a = hashlib.sha256()
    h_b = hashlib.sha256()
    n = 0
    steps_b: Dict[str, int] = {}
    mismatches: List[Dict[str, Any]] = []
    ga = iter_replay_jsonl(path_a)
    gb = iter_replay_jsonl(path_b)
    while True:
        try:
            a = next(ga)
        except StopIteration:
            a = None
        try:
            b = next(gb)
        except StopIteration:
            b = None
        if a is None and b is None:
            break
        if a is None or b is None:
            mismatches.append({"index": n, "reason": "episode_count"})
            break
        ca, cb = _canonical_episode(a), _canonical_episode(b)
        da = hashlib.sha256(ca).digest()
        db = hashlib.sha256(cb).digest()
        h_a.update(da)
        h_b.update(db)
        steps_b[str(b.get("episode_id", ""))] = int(len(b.get("steps") or []))
        if da != db and len(mismatches) < 5:
            mismatches.append({
                "index": n,
                "a_episode": str(a.get("episode_id", "")),
                "b_episode": str(b.get("episode_id", "")),
                "reason": "canonical_mismatch"})
        n += 1
    return {"equal": bool(not mismatches and n > 0),
            "n_episodes": int(n),
            "canonical_sha256_a": h_a.hexdigest(),
            "canonical_sha256_b": h_b.hexdigest(),
            "steps_b": steps_b,
            "mismatches": mismatches}


def _bind_manifest_engine(manifest_path: str, report_path: str,
                          binding: Mapping[str, Any]) -> None:
    """把 v5 引擎报告绑定写回 manifest（原子替换；只改 binding 字段）。"""
    with open(manifest_path, encoding="utf-8") as fh:
        m = json.load(fh)
    m["engine_report"] = os.path.relpath(
        os.path.abspath(report_path), os.path.dirname(os.path.abspath(
            manifest_path))) if report_path else ""
    m["engine_report_binding"] = dict(binding)
    tmp = manifest_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(m, fh, ensure_ascii=False, indent=2, sort_keys=True)
    os.replace(tmp, manifest_path)


def main() -> int:
    ap = argparse.ArgumentParser(description="B15 replay manifest 校验")
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--ban-trinkets", default=BAN_TRINKET_DEFAULT)
    ap.add_argument("--require-ban", nargs="*", default=None,
                    help="必须出现在 manifest/source 的 ban id（默认固定必禁 ID）")
    ap.add_argument("--require-clean", action="store_true",
                    help="clean_verified 必须由当前引擎逐条验证（不要求全大厅动作链）")
    ap.add_argument("--require-trajectory", action="store_true",
                    help="额外要求 quality=trajectory_replayable（全大厅动作链）")
    ap.add_argument("--replay-engine", action="store_true",
                    help="用当前 Rust 引擎逐步重放带 state_json 的 step")
    ap.add_argument("--max-engine-episodes", type=int, default=0,
                    help="0=全部；>0 只验证前 N 个（仍如实报告）")
    ap.add_argument("--reuse-engine-report", default="",
                    help="复用既有 320 引擎报告（需 --reuse-manifest；先证明内容等价）")
    ap.add_argument("--reuse-manifest", default="",
                    help="复用报告绑定的旧 manifest")
    ap.add_argument("--sample-engine", type=int, default=0,
                    help="在当前 replay 上分位抽样重放 N 局（真实 v5 引擎抽检）")
    ap.add_argument("--bind-manifest", default="",
                    help="验证后把 engine_report_binding 写回该 manifest")
    ap.add_argument("--allow-empty", action="store_true",
                    help="允许 0 可训练 episode（数据不足的合法结论）")
    ap.add_argument("--no-hash-check", action="store_true")
    ap.add_argument("--expected-runtime", default=RUNTIME_BASELINE)
    args = ap.parse_args()
    require_ban = ([x.strip() for x in (args.require_ban or [args.ban_trinkets])
                    if str(x).strip()])
    if not require_ban:
        print("[validate][error] ban 列表为空（固定必禁 ID 非可选）", file=sys.stderr)
        return 2
    if BAN_TRINKET_DEFAULT not in require_ban:
        print(f"[validate][error] 必须包含固定必禁 {BAN_TRINKET_DEFAULT}",
              file=sys.stderr)
        return 2
    engine = None
    try:
        import hsbg_engine as engine  # type: ignore  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        engine = None
    m = load_manifest(args.manifest)
    rep = validate_manifest(m, manifest_path=args.manifest,
                            ban_ids=require_ban,
                            check_hashes=not bool(args.no_hash_check),
                            require_trajectory=bool(args.require_trajectory),
                            require_clean=bool(args.require_clean),
                            require_version=True,
                            expected_runtime=str(args.expected_runtime),
                            engine=engine)
    errs: List[str] = list(rep.get("errors") or [])
    errs.extend(audit_manifest(m, rep, require_clean=False,
                               require_ban=require_ban, engine=engine))
    if engine is not None:
        vl = version_lock_report(engine, expected_runtime=str(args.expected_runtime))
        if not vl["ok"]:
            errs.extend(f"version_lock:{x}" for x in vl["problems"])
    else:
        vl = None
    if not args.allow_empty:
        n_eps = int(rep.get("stats", {}).get("episodes", 0) or 0)
        if n_eps == 0:
            errs.append("replay 文件为 0 episode（未传 --allow-empty）")
    engine_reports: List[Dict[str, Any]] = []
    engine_meta: Dict[str, Any] = {}
    if args.replay_engine or args.reuse_engine_report or args.sample_engine:
        base = str(m.get("_dir", ""))
        replay_path = os.path.join(base, str(m.get("replay_file", "")))
        if not os.path.isfile(replay_path):
            errs.append(f"replay_file 不存在: {replay_path}")
        cur_sha = sha256_file(replay_path) if os.path.isfile(replay_path) else ""
        if cur_sha and str(m.get("replay_sha256", "") or "") != cur_sha:
            errs.append("replay_sha256 与 manifest 不一致")
        n_steps_by_ep: Dict[str, int] = {}
        by_id: Dict[str, Dict[str, Any]] = {}
        # ── 1) 复用既有引擎报告：必须先证明内容等价（只差 split）────────
        if args.reuse_engine_report or args.reuse_manifest:
            rp = str(args.reuse_engine_report or "")
            rmp = str(args.reuse_manifest or "")
            if not rp or not rmp:
                errs.append("复用引擎报告需要同时给 --reuse-engine-report 与 "
                            "--reuse-manifest")
            else:
                reuse = json.load(open(rp, encoding="utf-8"))
                rm = load_manifest(rmp)
                rreplay = os.path.join(str(rm.get("_dir", "")),
                                       str(rm.get("replay_file", "")))
                rb_sha = sha256_file(rreplay)
                if str(rm.get("replay_sha256", "") or "") != rb_sha:
                    errs.append("复用 manifest 的 replay_sha256 与文件不一致")
                binding = _replay_content_binding(rreplay, replay_path)
                n_steps_by_ep = {str(k): int(v) for k, v in
                                 (binding.get("steps_b") or {}).items()}
                rreps = list((reuse.get("engine") or {}).get("reports") or [])
                n_reused = 0
                for rep_i in rreps:
                    eid = str(rep_i.get("episode_id", "") or "")
                    if not eid:
                        continue
                    item = dict(rep_i)
                    item["source"] = "reused_v4"
                    if eid in n_steps_by_ep and int(
                            rep_i.get("verified_steps", 0) or 0
                            ) != int(n_steps_by_ep[eid]):
                        item["ok"] = False
                        item["errors"] = list(item.get("errors") or []) + [
                            f"verified_steps={rep_i.get('verified_steps')}!="
                            f"{n_steps_by_ep[eid]}"]
                    by_id[eid] = item
                    n_reused += int(bool(item.get("ok"))
                                    and int(item.get("verified_steps", 0)) > 0)
                engine_meta["reuse"] = {
                    "report": os.path.abspath(rp),
                    "report_sha256": sha256_file(rp),
                    "manifest": os.path.abspath(rmp),
                    "replay_sha256": rb_sha,
                    "n_reports": len(rreps),
                    "n_reused_ok": int(n_reused),
                    "content_binding": {
                        "equal": bool(binding.get("equal")),
                        "n_episodes": int(binding.get("n_episodes", 0)),
                        "canonical_sha256_v4": binding.get(
                            "canonical_sha256_a"),
                        "canonical_sha256_v5": binding.get(
                            "canonical_sha256_b"),
                        "mismatches": binding.get("mismatches") or [],
                    },
                }
                if not binding.get("equal"):
                    errs.append(
                        "v5 replay 与 v4 报告内容不等价（不能复用 320 引擎报告）")
        # ── 2) 当前引擎抽样重放（v5 真实 replay，不加载整文件）─────────
        sample_n = int(args.sample_engine or 0)
        total_eps = int(rep.get("stats", {}).get("episodes", 0) or 0)
        if sample_n > 0 and os.path.isfile(replay_path):
            if total_eps <= 0:
                total_eps = sum(1 for _ in iter_replay_jsonl(replay_path))
            want = set()
            for j in range(min(sample_n, max(1, total_eps))):
                want.add(int(round(j * (total_eps - 1) / max(1, sample_n - 1)))
                         if sample_n > 1 else 0)
            n_replayed = 0
            for i, ep in enumerate(iter_replay_jsonl(replay_path)):
                eid = str(ep.get("episode_id", "") or "")
                n_steps_by_ep.setdefault(eid, len(ep.get("steps") or []))
                if i not in want:
                    continue
                r = engine_replay_episode(
                    ep, ban_ids=require_ban,
                    require_complete_state=bool(args.require_clean),
                    expected_build=str(m.get("build_number", "") or ""))
                by_id[eid] = {"episode_id": eid, "source": "v5_replay", **r}
                n_replayed += int(bool(r.get("ok"))
                                  and int(r.get("verified_steps", 0)) > 0)
            engine_meta["sampled_replay"] = {
                "n_requested": int(sample_n),
                "n_replayed_ok": int(n_replayed),
                "indices": sorted(int(x) for x in want),
            }
        # ── 3) 全量 v5 重放（--replay-engine，可选 --max-engine-episodes）──
        if args.replay_engine and os.path.isfile(replay_path):
            n_eng_ok = 0
            n_seen = 0
            for i, ep in enumerate(iter_replay_jsonl(replay_path)):
                if int(args.max_engine_episodes) > 0 and \
                        n_seen >= int(args.max_engine_episodes):
                    break
                n_seen += 1
                eid = str(ep.get("episode_id", "") or "")
                n_steps_by_ep.setdefault(eid, len(ep.get("steps") or []))
                r = engine_replay_episode(
                    ep, ban_ids=require_ban,
                    require_complete_state=bool(args.require_clean),
                    expected_build=str(m.get("build_number", "") or ""))
                by_id[eid] = {"episode_id": eid, "source": "v5_replay", **r}
                if r["ok"] and int(r.get("verified_steps", 0)) > 0:
                    n_eng_ok += 1
                elif not r["ok"]:
                    errs.append(
                        f"engine replay 失败 {eid}: {r.get('errors')}")
                if r["ok"] and int(r.get("skipped_no_state", 0)) > 0 \
                        and args.require_clean:
                    errs.append(f"engine replay 有 skipped step: {eid}")
            engine_meta["full_replay"] = {"episodes": int(n_seen)}
        engine_reports = list(by_id.values())
        n_verified = sum(
            1 for r in engine_reports
            if bool(r.get("ok")) and int(r.get("verified_steps", 0) or 0) > 0
            and (not n_steps_by_ep
                 or int(r.get("verified_steps", 0) or 0)
                 == int(n_steps_by_ep.get(str(r.get("episode_id")), -1))))
        rep["engine"] = {
            "episodes": int(total_eps),
            "verified_episodes": int(n_verified),
            "skipped_no_state_episodes": sum(
                1 for r in engine_reports
                if int(r.get("verified_steps", 0)) == 0
                and int(r.get("skipped_no_state", 0)) > 0),
            "n_steps_by_episode": dict(n_steps_by_ep),
            "binding": engine_meta,
            "reports": engine_reports,
        }
        # 引擎报告出来后重跑 audit：require-clean 必须逐条 verified
        errs.extend(audit_manifest(m, rep, require_clean=bool(args.require_clean),
                                   require_ban=require_ban, engine=engine))
    errs = list(dict.fromkeys(errs))
    out = {
        "schema": "hsbg.comp_replay.validate.v1",
        "manifest": os.path.abspath(args.manifest),
        "ok": not errs,
        "errors": errs,
        "warnings": list(rep.get("warnings") or []),
        "stats": rep.get("stats") or {},
        "comps": rep.get("comps") or {},
        "episodes": rep.get("episodes") or [],
        "engine": rep.get("engine") or None,
        "version_lock": vl,
    }
    if args.out:
        p = os.path.abspath(args.out)
        os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(out, fh, ensure_ascii=False, indent=2, sort_keys=True)
        print(f"[validate] -> {p}")
        if args.bind_manifest and out.get("engine"):
            e = out["engine"]
            b = dict(e.get("binding") or {})
            binding = {
                "manifest": os.path.abspath(args.bind_manifest),
                "replay_sha256": str(m.get("replay_sha256", "") or ""),
                "report": p,
                "report_sha256": sha256_file(p),
                "episodes": int(e.get("episodes", 0) or 0),
                "verified_episodes": int(e.get("verified_episodes", 0) or 0),
                "reused_from": dict(b.get("reuse") or {}),
                "sampled_replay": dict(b.get("sampled_replay") or {}),
                "content_binding": dict(
                    (b.get("reuse") or {}).get("content_binding") or {}),
            }
            _bind_manifest_engine(str(args.bind_manifest), p, binding)
            print(f"[validate] bound engine report -> {args.bind_manifest}")
    print(f"[validate] ok={out['ok']} episodes={out['stats'].get('episodes', 0)} "
          f"invalid={out['stats'].get('invalid_episodes', 0)} "
          f"groups={out['stats'].get('groups', 0)}")
    if errs:
        for e in errs[:20]:
            print(f"[validate][error] {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
