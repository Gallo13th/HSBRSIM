#!/usr/bin/env python3
"""B15 V2：observed-offer coverage（只读流式扫 capture，不训练、不写回源）。

口径（docs/_history/B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM_V2.md §3/§4，
用户 2026-11-17 修正）：

- 目标 comp 的**必需阵容卡**只要在任意 train episode 的 shop/choice 里
  **可选**过（mask 合法）即算覆盖；不要求同局完成、不要求 keep/payoff/strict。
- shop 通道：``features[SLICE_SHOP + i*ITEM_F + ITEM_PRESENT]`` + ``mask[8+i]``；
  choice 通道：``features[SLICE_CHOICES + j*ITEM_F + ITEM_PRESENT]`` + ``mask[30+j]``。
- board/hand 只作 ``owned`` 次级证据，**永不**计入 coverage 分子。
- calibration fail-closed：C1/C2/C3/C5 违例、未知编码 -> 该通道/该局不进 admission。
- coverage 只是**下界**（没观察到 ≠ 不可能），输出显式 ``coverage_lower_bound``。

输出：``<out>/offer_index.jsonl``、``<out>/coverage.json``、``<out>/missing_report.csv``。

用法::

    HSBRSIM_BAN_TRINKETS=BG36_MagicItem_414 \
    python scripts/b15_offer_coverage.py \
      --replay artifacts/b15_replay_v4/replays.jsonl \
      --spec data/comp_bias_current_25.json \
      --out artifacts/b15_coverage_v1 --split train \
      --require-ban BG36_MagicItem_414
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sys
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from hsbg.az.train.observed_offers import (  # noqa: E402
    CHANNEL_CHOICE,
    CHANNEL_SHOP,
    COVERAGE_SCHEMA,
    LEVEL_SELECTABLE,
    MIN_COVERAGE_LEVEL,
    CardCatalog,
    comp_coverage,
    comp_requirements,
    episode_offer_evidence,
    normalize_code_map,
    parse_step,
    score_v2,
)
from hsbg.az.train.target_samples import step_sha256  # noqa: E402
from hsbg.az.train.comp_replay import split_of_group  # noqa: E402

BAN_TRINKET_SELF_BAN = "BG36_MagicItem_414"


def _abs(p: str) -> str:
    return p if os.path.isabs(p) else os.path.join(ROOT, p)


def _rel(p: str) -> str:
    try:
        return os.path.relpath(os.path.abspath(p), ROOT)
    except ValueError:
        return p


def _sha256_file(path: str, *, chunk: int = 8 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def _read_json(path: str) -> Any:
    with open(_abs(path), encoding="utf-8") as fh:
        return json.load(fh)


def _engine_tiers() -> Tuple[Dict[str, int], Dict[str, str]]:
    """引擎 ``data/bg_cards.json`` 的 ``id -> tech_level``（tier 兜底）。"""
    tiers: Dict[str, int] = {}
    names: Dict[str, str] = {}
    try:
        rows = _read_json("data/bg_cards.json")
    except (OSError, ValueError):
        return tiers, names
    for r in rows or []:
        if not isinstance(r, Mapping):
            continue
        sid = str(r.get("id", "") or "")
        if not sid:
            continue
        try:
            tiers[sid] = int(r.get("tech_level") or 0)
        except (TypeError, ValueError):
            pass
        names[sid] = str(r.get("name", "") or "")
    return tiers, names


def _engine_catalog() -> Dict[str, Any]:
    """当前引擎货架：``code(=cid+1) -> id/tier/in_pool``（编码/tier 唯一权威）。

    引擎不可用时返回空字典，调用方回退到 spec/bg_cards，并把 encoding 标 uncertain，
    绝不猜映射。
    """
    out: Dict[str, Any] = {"code_to_id": {}, "tier_of": {}, "in_pool": {},
                           "names": {}, "available": False}
    try:
        import hsbg_engine as _E  # noqa: PLC0415
        rows = json.loads(_E.catalog_json())
    except Exception:  # noqa: BLE001 - 引擎不可用 -> 回退，不猜
        return out
    out["available"] = True
    for r in rows or []:
        if not isinstance(r, Mapping):
            continue
        try:
            cid = int(r.get("cid"))
        except (TypeError, ValueError):
            continue
        if cid < 0:
            continue
        code = int(cid) + 1
        sid = str(r.get("id", "") or "")
        if sid:
            out["code_to_id"][code] = sid
        try:
            out["tier_of"][code] = int(r.get("tier") or 0)
        except (TypeError, ValueError):
            pass
        out["in_pool"][code] = bool(r.get("in_pool", False))
        out["names"][code] = str(r.get("name", "") or "")
    return out


def _pool_ids() -> set:
    out: set = set()
    for p in ("data/bg_pool_minions.json", "data/bg_tavern_spells.json",
              "data/bg_pool_spells.json"):
        try:
            rows = _read_json(p)
        except (OSError, ValueError):
            continue
        for r in rows or []:
            if isinstance(r, Mapping) and r.get("id"):
                out.add(str(r["id"]))
    return out


def _tier_of_code(code: int, catalog: CardCatalog,
                  engine_tiers: Mapping[str, int]) -> Optional[int]:
    sid = catalog.id_of(code)
    if not sid:
        return None
    if sid in engine_tiers:
        return int(engine_tiers[sid])
    # golden/base 兜底（spec 与引擎 id 后缀可能不同）
    for suf in ("_G", "_golden"):
        if sid.endswith(suf) and sid[:-len(suf)] in engine_tiers:
            return int(engine_tiers[sid[:-len(suf)]])
    return None


def _load_engine_report(path: str) -> Dict[str, Dict[str, Any]]:
    """读取既有 ``b15_replay_validate.py`` 报告：``episode_id -> engine 结果``。"""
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


def _bind_engine_report(path: str, replay_path: str, replay_sha: str) -> List[str]:
    """报告必须绑定到同一份 replay（manifest.replay_sha256 比对）。"""
    errs: List[str] = []
    if not path:
        return errs
    d = _read_json(path)
    man_path = str(d.get("manifest", "") or "")
    if not man_path or not os.path.isfile(man_path):
        errs.append("engine_report_manifest_missing")
        return errs
    try:
        man = json.load(open(man_path, encoding="utf-8"))
    except (OSError, ValueError):
        errs.append("engine_report_manifest_unreadable")
        return errs
    want = str(man.get("replay_sha256", "") or "")
    if want and replay_sha and want != replay_sha:
        errs.append("engine_report_replay_sha_mismatch")
    return errs


def _merge_evidence(union: Dict[int, Dict[str, Any]],
                    codes: Mapping[Any, Mapping[str, Any]]) -> None:
    for k, v in (codes or {}).items():
        try:
            code = int(k)
        except (TypeError, ValueError):
            continue
        lvl = int(v.get("level", 0) or 0)
        ex = int(v.get("executed", 0) or 0)
        chs = [str(x) for x in (v.get("channels") or [])]
        ft = int(v.get("first_turn", 0) or 0)
        step = union.get(code)
        if step is None:
            union[code] = {"level": lvl, "episodes": 0, "executed": ex,
                           "channels": chs, "first_turn": ft,
                           "n_steps": int(v.get("n_steps", 0) or 0)}
            step = union[code]
        else:
            step["level"] = max(int(step["level"]), lvl)
            step["executed"] = int(step["executed"]) + ex
            step["first_turn"] = min(int(step["first_turn"]), ft) if ft else int(
                step["first_turn"])
            step["n_steps"] = int(step["n_steps"]) + int(v.get("n_steps", 0) or 0)
            for c in chs:
                if c not in step["channels"]:
                    step["channels"].append(c)
        if lvl >= MIN_COVERAGE_LEVEL:
            step["episodes"] = int(step["episodes"]) + 1


def run_coverage(*, replay_path: str, spec_path: str, out_dir: str,
                 split: str = "train", ban_ids: Sequence[str] = (),
                 min_episodes: int = 20, max_episodes: int = 0,
                 engine_report: str = "", require_engine_verified: bool = False,
                 overrides: Optional[Mapping[str, str]] = None,
                 compute_sha: bool = True,
                 samples_path: str = "", steps_out: str = "",
                 quiet: bool = False) -> Dict[str, Any]:
    spec = _read_json(spec_path)
    cards = spec.get("cards") or {}
    comps = spec.get("comps") or {}
    catalog = CardCatalog(cards)
    engine = _engine_catalog()
    engine_tiers, _engine_names = _engine_tiers()
    code_to_id = dict(catalog.code_to_id())
    code_to_id.update({int(k): str(v) for k, v in engine["code_to_id"].items()})
    tiers_by_code: Dict[int, int] = {int(k): int(v)
                                     for k, v in engine["tier_of"].items()}
    in_pool_by_code: Dict[int, bool] = {int(k): bool(v)
                                        for k, v in engine["in_pool"].items()}
    pools = _pool_ids()
    ban_set = {str(b) for b in ban_ids if str(b).strip()}
    overrides = {str(k): str(v) for k, v in (overrides or {}).items()}

    t0 = time.time()
    replay_abs = _abs(replay_path)
    replay_size = os.path.getsize(replay_abs)
    replay_sha = _sha256_file(replay_abs) if compute_sha else ""
    report = _load_engine_report(engine_report)
    bind_errs = _bind_engine_report(engine_report, replay_abs, replay_sha)
    if bind_errs:
        raise ValueError(f"engine report 绑定失败: {bind_errs}")

    out_abs = _abs(out_dir)
    os.makedirs(out_abs, exist_ok=True)
    index_path = os.path.join(out_abs, "offer_index.jsonl")
    # B15 V2：可选地从**源 replay** 为给定 samples.jsonl 生成 step digest 侧车，
    # 供 TargetSampleDataset 装载时重算比对 step_sha256（不信任样本自报）。
    need_steps: Dict[str, set] = {}
    n_steps_needed = 0
    steps_path = _abs(steps_out) if steps_out else ""
    if samples_path:
        with open(_abs(samples_path), encoding="utf-8") as sfh:
            for line in sfh:
                line = line.strip()
                if not line:
                    continue
                row = json.loads(line)
                need_steps.setdefault(str(row.get("episode_id", "")),
                                      set()).add(str(row.get("step_id", "")))
        n_steps_needed = sum(len(v) for v in need_steps.values())
        if not steps_out:
            base, _ext = os.path.splitext(_abs(samples_path))
            steps_path = base + "_steps.jsonl"
    steps_fh = open(steps_path, "w", encoding="utf-8") if steps_path else None
    n_steps_digested = 0
    union: Dict[int, Dict[str, Any]] = {}
    comp_stats: Dict[str, Dict[str, Any]] = {
        cid: {"n_episodes_with_offer": 0, "n_episodes_with_owned": 0,
              "n_executed": 0, "n_offer_steps": 0, "n_owned_episodes": 0}
        for cid in comps
    }
    comp_req = {cid: comp_requirements(comp) for cid, comp in comps.items()}
    stats = {
        "episodes_total": 0, "episodes_admitted": 0, "episodes_rejected": 0,
        "episodes_not_train": 0, "episodes_engine_unverified": 0,
        "n_steps": 0, "n_offer_steps": 0,
        "shop_present_steps": 0, "choice_present_steps": 0,
        "shop_present_total": 0, "choice_present_total": 0,
        "unknown_code_hits": 0, "ban_offer_hits": 0,
        "view_mismatch_episodes": 0, "partial_episodes": 0,
        "missing_hash_steps": 0,
        "split_declared_mismatch": 0,
        "n_steps_digested": 0,
    }
    reject_reasons: Dict[str, int] = {}
    channels = {"shop": True, "choice": True, "gold": True}
    encoding_verified = True
    ban_clean = True
    unknown_codes: set = set()
    episodes_index: List[Dict[str, Any]] = []
    n_train = 0
    with open(replay_abs, encoding="utf-8", errors="replace") as fh, \
            open(index_path, "w", encoding="utf-8") as out:
        for ln, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            stats["episodes_total"] += 1
            if max_episodes and (stats["episodes_total"] - 1) >= int(max_episodes):
                stats["episodes_total"] -= 1
                break
            try:
                ep = json.loads(line)
            except json.JSONDecodeError:
                reject_reasons["json_decode"] = reject_reasons.get(
                    "json_decode", 0) + 1
                stats["episodes_rejected"] += 1
                continue
            eid = str(ep.get("episode_id", "") or "")
            gid = str(ep.get("group_id", ep.get("original_game_id", "")) or "")
            declared = str(ep.get("split", "") or "")
            # B15 V2：split 一律由 group hash 重算。v4 capture 全写 train 是采集
            # 默认值，不是证据；信任自报 split 会把 val/test 泄漏进 train。
            sp = split_of_group(gid)
            if declared and declared != sp:
                stats["split_declared_mismatch"] += 1
            eng = report.get(eid) if report else None
            if steps_fh is not None and eid in need_steps:
                wanted = need_steps[eid]
                for i, raw in enumerate(ep.get("steps") or []):
                    view = parse_step(raw, index=i)
                    sid = str(view.step_id)
                    if sid not in wanted:
                        continue
                    steps_fh.write(json.dumps({
                        "episode_id": eid, "step_id": view.step_id,
                        "step_sha256": step_sha256(raw),
                        "pre_state_hash": str(view.pre_state_hash or ""),
                    }, ensure_ascii=False, sort_keys=True) + "\n")
                    n_steps_digested += 1
            if require_engine_verified:
                if not report:
                    reject_reasons["engine_report_missing"] = reject_reasons.get(
                        "engine_report_missing", 0) + 1
                    stats["episodes_rejected"] += 1
                    stats["episodes_engine_unverified"] += 1
                    continue
                if not eng or not bool(eng.get("ok")):
                    reject_reasons["engine_unverified"] = reject_reasons.get(
                        "engine_unverified", 0) + 1
                    stats["episodes_rejected"] += 1
                    stats["episodes_engine_unverified"] += 1
                    continue
            steps = ep.get("steps") or []
            if eng is not None and int(eng.get("verified_steps", 0) or 0) != len(steps):
                reject_reasons["engine_verified_steps_mismatch"] = (
                    reject_reasons.get("engine_verified_steps_mismatch", 0) + 1)
                stats["episodes_rejected"] += 1
                continue
            ev = episode_offer_evidence(
                steps, ban_ids=ban_ids, code_to_id=code_to_id,
                require_provenance=False)
            flags = ev["flags"]
            stats["view_mismatch_episodes"] += int(bool(flags["view_mismatch"]))
            stats["partial_episodes"] += int(bool(ev.get("partial")))
            stats["missing_hash_steps"] += int(flags["missing_hash"])
            stats["shop_present_steps"] += int(flags["shop_present_steps"])
            stats["choice_present_steps"] += int(flags["choice_present_steps"])
            stats["shop_present_total"] += int(flags["shop_present_total"])
            stats["choice_present_total"] += int(flags["choice_present_total"])
            stats["choice_special_index_steps"] = int(
                stats.get("choice_special_index_steps", 0)
                + int(flags.get("choice_special_index_steps", 0)))
            stats["unknown_code_hits"] += int(len(flags["unknown_codes"]))
            stats["ban_offer_hits"] += int(len(flags["ban_offer"]))
            unknown_codes |= set(flags["unknown_codes"])
            if flags["ban_offer"]:
                ban_clean = False
            if not ev["ok"]:
                stats["episodes_rejected"] += 1
                for r in ev["errors"]:
                    reject_reasons[str(r)] = reject_reasons.get(str(r), 0) + 1
                if flags["shop_unverified"]:
                    channels["shop"] = False
                if flags["choice_unverified"]:
                    channels["choice"] = False
                if flags["gold_unverified"]:
                    channels["gold"] = False
                if flags["view_mismatch"]:
                    continue
                # 非结构性失败（如通道/资源）依旧不进 admission
                continue
            if sp != str(split):
                stats["episodes_not_train"] += 1
                continue
            stats["episodes_admitted"] += 1
            n_train += 1
            stats["n_steps"] += int(ev["n_steps"])
            stats["n_offer_steps"] += int(ev["n_offer_steps"])
            _merge_evidence(union, ev["codes"])
            owned = set(int(c) for c in (ev.get("owned_codes") or []))
            for cid, req in comp_req.items():
                st = comp_stats[cid]
                keys = {catalog.canonical_key(int(c))
                        for c in (set(req["lineup"]) | set(req["loop_buy"]))}
                offered = False
                for k, v in (ev["codes"] or {}).items():
                    code = int(k)
                    if int(v.get("level", 0)) < MIN_COVERAGE_LEVEL:
                        continue
                    if catalog.canonical_key(code) in keys:
                        offered = True
                        st["n_executed"] += int(v.get("executed", 0) or 0)
                if offered:
                    st["n_episodes_with_offer"] += 1
                    st["n_offer_steps"] += int(ev["n_offer_steps"])
                if any(catalog.canonical_key(c) in
                       {catalog.canonical_key(int(x)) for x in req["keep_core"]}
                       for c in owned):
                    st["n_episodes_with_owned"] += 1
            row = {
                "episode_id": eid, "group_id": gid, "split": sp,
                "n_steps": int(ev["n_steps"]),
                "n_offer_steps": int(ev["n_offer_steps"]),
                "codes": {str(k): {"level": int(v["level"]),
                                   "n_steps": int(v["n_steps"]),
                                   "first_turn": int(v["first_turn"]),
                                   "channels": list(v["channels"]),
                                   "executed": int(v["executed"])}
                          for k, v in sorted((ev["codes"] or {}).items())},
                "owned_codes": sorted(owned),
                "flags": {k: v for k, v in flags.items() if k != "unknown_codes"},
            }
            episodes_index.append(row)
            out.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
            if not quiet and stats["episodes_total"] % 25 == 0:
                print(f"[coverage] {stats['episodes_total']} episodes "
                      f"admitted={stats['episodes_admitted']} "
                      f"elapsed={time.time() - t0:.0f}s", flush=True)

    if steps_fh is not None:
        steps_fh.close()
    stats["n_steps_digested"] = int(n_steps_digested)
    if steps_path and n_steps_needed and n_steps_digested != n_steps_needed:
        raise ValueError(
            f"step digest 不完整：需要 {n_steps_needed}，生成 {n_steps_digested}"
            f"（样本引用了源 replay 中不存在的 step）")
    canon_evidence = normalize_code_map({
        int(c): {"level": int(v.get("level", 0)),
                 "episodes": int(v.get("episodes", 0) or 0),
                 "executed": int(v.get("executed", 0) or 0),
                 "channels": list(v.get("channels") or []),
                 "canonical": catalog.canonical_key(int(c))}
        for c, v in union.items()})
    channels_verified = bool(channels["shop"] and channels["choice"])
    if int(stats["choice_present_steps"]) <= 0:
        # M5：整 run choice present 全 0 -> 该通道 unverified，不把「没看到」写成「不存在」
        channels["choice"] = False
        channels_verified = False
    # M4：未知 code 以**当前引擎 catalog** 为准（spec 只有 139 张，不能用它判 unknown）
    if engine["available"]:
        unknown_engine = [int(c) for c in unknown_codes
                          if int(c) not in engine["code_to_id"]]
        stats["engine_catalog_available"] = True
        stats["unknown_codes_not_in_engine"] = len(unknown_engine)
        encoding_verified = bool(not unknown_engine
                                 and stats["unknown_code_hits"] == 0)
    else:
        stats["engine_catalog_available"] = False
        encoding_verified = False   # 无法核对编码 -> fail-closed，不猜映射

    comps_out: Dict[str, Any] = {}
    feasible: List[str] = []
    needs: List[str] = []
    blockers: List[str] = []
    for cid, comp in comps.items():
        req = comp_req[cid]
        tier_map: Dict[int, int] = {}
        pool_map: Dict[int, bool] = {}
        for c in req["lineup"]:
            code = int(c)
            t = tiers_by_code.get(code)
            if t is None:
                t = _tier_of_code(code, catalog, engine_tiers)
            if t is not None:
                tier_map[code] = int(t)
            if code in in_pool_by_code:
                pool_map[code] = bool(in_pool_by_code[code])
            else:
                sid = catalog.id_of(code)
                pool_map[code] = (sid in pools) if pools else True
        cov = comp_coverage(
            comp, canon_evidence, comp_id=str(cid), catalog=catalog,
            observed_codes=[c for c, v in union.items()
                            if int(v.get("level", 0)) >= MIN_COVERAGE_LEVEL],
            channels_verified=channels_verified,
            encoding_verified=encoding_verified, ban_clean=ban_clean,
            gold_verified=bool(channels["gold"]),
            tier_of=tier_map,
            pool_ok=pool_map, banned_ids=sorted(ban_set),
            min_episodes_required=1,
            override=(cid in overrides), override_reason=overrides.get(cid, ""))
        st = comp_stats[cid]
        st["n_train_episodes"] = int(n_train)
        core_tiers = [tier_map[int(c)] for c in req["keep_core"]
                      if int(c) in tier_map]
        mean_core_tier = (sum(core_tiers) / len(core_tiers)) if core_tiers else 0.0
        if cov["coverage_status"].startswith("feasible"):
            score, parts = score_v2(
                n_executed_target=int(st["n_executed"]),
                n_episodes_with_offer=int(st["n_episodes_with_offer"]),
                n_train=int(n_train),
                n_episodes_with_owned=int(st["n_episodes_with_owned"]),
                mean_core_tier=float(mean_core_tier),
                n_core=len(req["keep_core"]),
                grade=str(comp.get("grade", "")))
            cov["score"] = score
            cov["score_parts"] = parts
            feasible.append(str(cid))
        else:
            cov["score"] = None
            cov["score_parts"] = {}
            (blockers if cov["coverage_status"] == "spec_blocker"
             else needs).append(str(cid))
        cov.update({
            "n_train_episodes": int(n_train),
            "n_episodes_with_target_offer": int(st["n_episodes_with_offer"]),
            "n_episodes_with_owned": int(st["n_episodes_with_owned"]),
            "n_offer_take": int(st["n_executed"]),
            "n_steps_with_target_offer": int(st["n_offer_steps"]),
            "mean_core_tier": round(float(mean_core_tier), 4),
            "engine_tier_of": {int(c): tier_map.get(int(c)) for c in req["lineup"]},
            "card_names": {int(c): str((catalog.meta(int(c)) or {}).get("name", ""))
                           for c in req["lineup"]},
        })
        comps_out[str(cid)] = cov
    feasible.sort(key=lambda c: (-float(comps_out[c].get("score") or 0.0), str(c)))
    ordered = {c: comps_out[c] for c in
               (feasible + sorted(needs) + sorted(blockers))}
    missing_distinct = len({m["code"] for c in needs
                            for m in comps_out[c]["missing_required"]})
    missing_instances = sum(len(comps_out[c]["missing_required"]) for c in needs)
    coverage = {
        "schema": COVERAGE_SCHEMA,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "generator": "scripts/b15_offer_coverage.py",
        "replay": _rel(replay_abs),
        "replay_sha256": replay_sha,
        "replay_bytes": int(replay_size),
        "spec_path": _rel(spec_path),
        "spec_sha256": _sha256_file(_abs(spec_path)),
        "split": str(split),
        "split_source": "split_of_group(group_id)",
        "steps_file": (_rel(steps_path) if steps_path else ""),
        "steps_sha256": (_sha256_file(steps_path)
                         if steps_path and os.path.isfile(steps_path) else ""),
        "n_steps_digested": int(n_steps_digested),
        "ban_ids": list(ban_ids),
        "engine_report": _rel(engine_report) if engine_report else "",
        "engine_report_bound": bool(engine_report and not bind_errs),
        "stats": {**stats, "reject_reasons": dict(sorted(reject_reasons.items())),
                  "n_train_episodes": int(n_train),
                  "codes_observed": len(union),
                  "codes_with_canonical": len(canon_evidence),
                  "codes_selectable": sum(
                      1 for v in union.values()
                      if int(v.get("level", 0)) >= MIN_COVERAGE_LEVEL),
                  "codes_selectable_in_spec": sum(
                      1 for c, v in union.items()
                      if int(v.get("level", 0)) >= MIN_COVERAGE_LEVEL
                      and int(c) in catalog.cards),
                  "spec_cards": len(catalog.cards)},
        "channels": {
            "shop": {"verified": bool(channels["shop"]),
                     "present_steps": int(stats["shop_present_steps"]),
                     "present_total": int(stats["shop_present_total"])},
            "choice": {"verified": bool(channels["choice"]),
                       "present_steps": int(stats["choice_present_steps"]),
                       "present_total": int(stats["choice_present_total"]),
                       "no_choice_present": bool(
                           stats["choice_present_steps"] == 0)},
            "gold": {"verified": bool(channels["gold"])},
            "verified": bool(channels_verified),
        },
        "encoding": {"verified": bool(encoding_verified),
                     "uncertain": bool(not encoding_verified),
                     "unknown_codes": sorted(int(c) for c in unknown_codes)[:500]},
        "ban_clean": bool(ban_clean),
        "coverage_lower_bound": True,
        "overrides": dict(overrides),
        "comps": ordered,
        "summary": {
            "feasible": feasible,
            "needs_offer_capture": sorted(needs),
            "spec_blocker": sorted(blockers),
            "n_feasible": len(feasible),
            "n_needs_offer_capture": len(needs),
            "n_spec_blocker": len(blockers),
            "missing_distinct_cards": int(missing_distinct),
            "missing_comp_instances": int(missing_instances),
        },
        "notes": [
            "coverage 是下界：没观察到 ≠ 不可能；不用池里存在冒充可玩。",
            "不要求同局完成/keep/payoff/strict_success（2026-11-17 用户口径）。",
            "board/hand 只作 owned 次级证据，不计入 coverage 分子。",
            "channel calibration fail-closed：任一 episode 违反即整通道 unverified。",
        ],
    }
    cov_path = os.path.join(out_abs, "coverage.json")
    with open(cov_path, "w", encoding="utf-8") as fh:
        json.dump(coverage, fh, ensure_ascii=False, indent=2, sort_keys=True)
    # missing_report.csv
    csv_path = os.path.join(out_abs, "missing_report.csv")
    with open(csv_path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["comp", "comp_name", "grade", "code", "card_id", "card_name",
                    "tier", "channels_seen", "reason"])
        for cid in sorted(needs) + sorted(blockers):
            c = comps_out[cid]
            for m in c["missing_required"]:
                w.writerow([cid, c["name"], c["grade"], m["code"], m["id"],
                            m["name"], "" if m["tier"] is None else m["tier"],
                            "|".join(m["channels"]), m["reason"]])
    elapsed = time.time() - t0
    print(f"[coverage] replay={_rel(replay_abs)} sha={replay_sha[:12]}… "
          f"episodes={stats['episodes_admitted']}/{stats['episodes_total']} "
          f"train={n_train} steps={stats['n_steps']} "
          f"feasible={len(feasible)} needs={len(needs)} blockers={len(blockers)} "
          f"missing_distinct={missing_distinct} elapsed={elapsed:.0f}s")
    print(f"[coverage] -> {cov_path}")
    return coverage


def _parse_ban(arg: str) -> List[str]:
    return [x.strip() for x in str(arg or "").split(",") if x.strip()]


def main() -> int:
    ap = argparse.ArgumentParser(description="B15 observed-offer coverage（只读）")
    ap.add_argument("--replay", required=True, help="capture replays.jsonl（单行一局）")
    ap.add_argument("--spec", default="data/comp_bias_current_25.json")
    ap.add_argument("--out", required=True)
    ap.add_argument("--split", default="train",
                    choices=["train", "val", "test", "evaluation", "any"])
    ap.add_argument("--require-ban", default=BAN_TRINKET_SELF_BAN)
    ap.add_argument("--min-episodes", type=int, default=20,
                    help="每套 comp 建议的最少目标可选局数（只报告，不作硬门）")
    ap.add_argument("--max-episodes", type=int, default=0)
    ap.add_argument("--engine-report", default="",
                    help="b15_replay_validate.py 的 validate.json（引擎已验证证据）")
    ap.add_argument("--require-engine-verified", action="store_true",
                    help="只接受 engine report 中 ok 且步数一致的 episode")
    ap.add_argument("--override", nargs="*", default=[],
                    help="Lead 书面 override：comp=reason（写进 coverage 留痕）")
    ap.add_argument("--no-sha", action="store_true",
                    help="跳过 replay sha256（仅快速试跑；正式报告不要用）")
    ap.add_argument("--samples", default="",
                    help="可选：为该 samples.jsonl 生成 step digest 侧车，"
                         "供 TargetSampleDataset 装载时重算比对 step_sha256")
    ap.add_argument("--steps-out", default="",
                    help="step digest 输出路径（默认 <samples>_steps.jsonl）")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()
    ban_ids = _parse_ban(args.require_ban)
    if not ban_ids:
        print("[coverage][error] --require-ban 不能为空（BG36_MagicItem_414 必禁）",
              file=sys.stderr)
        return 2
    overrides: Dict[str, str] = {}
    for item in args.override or []:
        k, _, v = str(item).partition("=")
        if k.strip():
            overrides[k.strip()] = v.strip()
    split = "any" if args.split == "any" else str(args.split)
    try:
        cov = run_coverage(
            replay_path=args.replay, spec_path=args.spec, out_dir=args.out,
            split=split, ban_ids=ban_ids,
            min_episodes=int(args.min_episodes),
            max_episodes=int(args.max_episodes),
            engine_report=str(args.engine_report or ""),
            require_engine_verified=bool(args.require_engine_verified),
            overrides=overrides, compute_sha=not bool(args.no_sha),
            samples_path=str(args.samples or ""),
            steps_out=str(args.steps_out or ""),
            quiet=bool(args.quiet))
    except (OSError, ValueError) as exc:
        print(f"[coverage][error] {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
