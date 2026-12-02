"""B15 版本锁：唯一授权基线 **37.2.0.258741**，并锁实际 rules/layout/build。

2026-12-02 项目所有者批准「37.2.0.258741 全量忠实升级」（替换 37.0.2.256589）。
本模块据此：

1. 常量化**唯一授权**运行时基线；任何其它版本（包括旧的 256589/255790）都 fail-closed；
2. 从引擎读出实际 catalog/rules/layout，生成可写进 manifest 的 ``version`` 块；
3. 校验 manifest 版本块与当前运行时**逐项一致**；未知版本/缺 hash/版本不符一律拒绝，
   不接受“实现自行认可”的模糊通过。

注意：``AGENTS_BASELINE`` 保留为**历史文档基线**（37.0.2.256589），用于明确拒绝旧版本，
不再作为可接受基线。
"""

from __future__ import annotations

import hashlib
import json
import os
from typing import Any, Dict, List, Mapping, Optional, Sequence

__all__ = [
    "AGENTS_BASELINE",
    "AUTHORIZED_RUNTIME_BASELINES",
    "BASELINE_CONFLICT_NOTE",
    "RULES_VERSION",
    "RUNTIME_BASELINE",
    "build_version_block",
    "catalog_hash",
    "engine_version_info",
    "layout_hash",
    "manifest_version_errors",
    "rules_hash",
    "version_lock_report",
]

#: 历史文档基线（37.0.2）；**不再授权**，只用于明确拒绝。
AGENTS_BASELINE = "37.0.2.256589"
#: 唯一授权运行时基线（2026-12-02 所有者批准 37.2 全量升级；实测 ``data_info()``）。
RUNTIME_BASELINE = "37.2.0.258741"
#: 允许的运行时集合：只有所有者/Lead 授权的这一版；新增必须改代码/文档并由 Lead 批准。
AUTHORIZED_RUNTIME_BASELINES: tuple = (RUNTIME_BASELINE,)
RULES_VERSION = "37.2.0"
BASELINE_CONFLICT_NOTE = (
    "2026-12-02 所有者批准唯一基线 37.2.0.258741（替换历史 37.0.2.256589）。"
    "旧 256589/255790 仅作为历史文档基线保留并被显式拒绝，不再构成 conflict。"
    "conflict 只表示实际运行时与授权基线不一致。"
)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_json(obj: Any) -> str:
    return _sha256_bytes(
        json.dumps(obj, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":")).encode("utf-8"))


def engine_version_info(engine: Any = None) -> Dict[str, Any]:
    """读引擎 ``data_info()``；引擎不可用 -> ``{"available": False, ...}``。

    ``n_actions`` / ``obs_floats`` / ``obs_cards`` 优先取 ``data_info()`` 的键；
    引擎的 ``data_info()`` 只有 4 个键（cards/game_version/rules_version/n_cards），
    此时回退到模块级常量 ``N_ACTIONS`` / ``OBS_FLOATS`` / ``OBS_CARDS``，
    让 ``rules_hash`` 真的绑定动作/观测形状（2026-12 修复：旧实现这里恒为 0）。
    """
    try:
        if engine is None:
            import hsbg_engine as engine  # type: ignore  # noqa: PLC0415
        info = dict(engine.data_info())

        def _shape(name: str) -> int:
            value = int(info.get(name, 0) or 0)
            if value:
                return value
            try:
                return int(getattr(engine, name.upper(), 0) or 0)
            except Exception:  # noqa: BLE001 - 测试替身可能没有模块常量
                return 0

        return {
            "available": True,
            "game_version": str(info.get("game_version", "") or ""),
            "server_rules_version": str(info.get("server_rules_version", "") or ""),
            "cards": int(info.get("cards", 0) or 0),
            "n_cards": int(info.get("n_cards", 0) or 0),
            "n_actions": _shape("n_actions"),
            "obs_floats": _shape("obs_floats"),
            "obs_cards": _shape("obs_cards"),
            "error": "",
        }
    except Exception as exc:  # noqa: BLE001 - 引擎缺失是合法开发环境
        return {"available": False, "game_version": "", "server_rules_version": "",
                "cards": 0, "n_cards": 0, "n_actions": 0, "obs_floats": 0,
                "obs_cards": 0, "error": f"{type(exc).__name__}: {exc}"}


def catalog_hash(engine: Any = None) -> str:
    """卡表内容 hash（``card_static()`` 原始字节；不可用 -> 空串）。

    catalog 是跨版本复用数字 card id 的唯一边界；hash 只用于**同一运行时**的
    manifest 绑定，不是跨版本兼容承诺。
    """
    try:
        if engine is None:
            import hsbg_engine as engine  # type: ignore  # noqa: PLC0415
        _ncols, raw = engine.card_static()
        return _sha256_bytes(bytes(raw))
    except Exception:  # noqa: BLE001
        return ""


def rules_hash(engine: Any = None,
               ban_ids: Optional[Sequence[str]] = None) -> str:
    """实际 rules hash：版本 + 真实 ban 列表 + 动作/观测形状。

    旧实现只 hash ``server_rules_version`` 字符串，无法绑定 ban 或布局；这里把
    实际生效的 ban（``BG36_MagicItem_414``）与 layout 一起纳入，manifest 无法用
    同一个版本号掩盖不同规则。
    """
    info = engine_version_info(engine)
    if not info["available"] or not info["server_rules_version"]:
        return ""
    bans = [str(x) for x in (ban_ids or []) if str(x).strip()]
    if ban_ids is None:
        raw = (os.environ.get("HSBRSIM_BAN_TRINKETS", "") or "").strip()
        bans = [x.strip() for x in raw.split(",") if x.strip()]
    return _sha256_json({
        "game_version": str(info.get("game_version", "") or ""),
        "server_rules_version": str(info["server_rules_version"]),
        "banned_trinkets": sorted(bans),
        "n_actions": int(info.get("n_actions", 0) or 0),
        "obs_floats": int(info.get("obs_floats", 0) or 0),
        "obs_cards": int(info.get("obs_cards", 0) or 0),
    })


def layout_hash() -> str:
    """观测布局 hash（32 项 layout + 形状常量）；跨版本布局漂移即失配。"""
    try:
        from hsbg.env.obs_std import (LAYOUT, OBS_CARDS, OBS_FLOATS)  # noqa: PLC0415
        items = [list(x) if isinstance(x, (list, tuple)) else x for x in LAYOUT]
        return _sha256_json({"layout": items, "obs_floats": int(OBS_FLOATS),
                             "obs_cards": int(OBS_CARDS)})
    except Exception:  # noqa: BLE001
        return ""


def version_lock_report(engine: Any = None,
                        *, expected_runtime: str = RUNTIME_BASELINE,
                        ban_ids: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """当前引擎 vs 唯一授权基线：未知/旧版本、rules/layout 不符都记 problem。"""
    info = engine_version_info(engine)
    actual = str(info.get("game_version", "") or "")
    expected = str(expected_runtime)
    authorized = expected in AUTHORIZED_RUNTIME_BASELINES
    matches_runtime = bool(actual) and actual == expected
    matches_agents = bool(actual) and actual == AGENTS_BASELINE
    problems: List[str] = []
    if not authorized:
        problems.append(f"unauthorized_runtime_baseline:{expected}")
    if not info["available"]:
        problems.append(f"engine_unavailable:{info['error']}")
    elif not actual:
        problems.append("engine_game_version_empty")
    elif not matches_runtime:
        problems.append(f"runtime_mismatch:{actual}!={expected}")
    if str(info.get("server_rules_version", "") or "") and \
            str(info["server_rules_version"]) != str(RULES_VERSION):
        problems.append(
            f"rules_mismatch:{info['server_rules_version']}!={RULES_VERSION}")
    # B9：``conflict`` 只表示“实际运行时与**授权**基线不一致”。AGENTS 历史文档
    # 基线 37.0.2.256589 已作废，与实际 37.2 不同不再是冲突（但会如实记录，
    # 且旧值仍会被 manifest_version_errors 拒绝）。
    conflict = bool(actual and not matches_runtime)
    return {
        "schema": "hsbg.version_lock.v1",
        "runtime_baseline": str(RUNTIME_BASELINE),
        "authorized_baselines": list(AUTHORIZED_RUNTIME_BASELINES),
        "agents_baseline": str(AGENTS_BASELINE),
        "agents_baseline_outdated": bool(actual and actual != str(AGENTS_BASELINE)),
        "expected_runtime": expected,
        "actual_game_version": actual,
        "actual_rules_version": str(info.get("server_rules_version", "") or ""),
        "matches_runtime": matches_runtime,
        "matches_agents_doc": matches_agents,
        "conflict": conflict,
        "conflict_note": BASELINE_CONFLICT_NOTE,
        "problems": problems,
        "ok": bool(not problems),
    }


def build_version_block(engine: Any = None,
                        *, expected_runtime: str = RUNTIME_BASELINE,
                        ban_ids: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """生成写进 manifest 的 ``version`` 块；未知运行时 -> 抛错（不写假数据）。

    ``engine=None`` 时会尝试导入 ``hsbg_engine``；仍不可用则 raise，避免 manifest
    写入空 actual 后又被当成“未知版本可接受”。
    """
    rep = version_lock_report(engine, expected_runtime=expected_runtime,
                              ban_ids=ban_ids)
    if not rep["actual_game_version"]:
        raise ValueError(
            "无法读取实际运行时版本（hsbg_engine 不可用）；拒绝写 manifest.version")
    if not rep["ok"]:
        raise ValueError(f"版本锁不通过：{rep['problems']}")
    return {
        "schema": "hsbg.version_lock.v1",
        "runtime_baseline": str(rep["runtime_baseline"]),
        "authorized_baselines": list(AUTHORIZED_RUNTIME_BASELINES),
        "agents_baseline": str(rep["agents_baseline"]),
        "expected_runtime": str(rep["expected_runtime"]),
        "actual_game_version": str(rep["actual_game_version"]),
        "actual_rules_version": str(rep["actual_rules_version"]),
        "agents_baseline_outdated": bool(rep.get("agents_baseline_outdated")),
        "catalog_hash": catalog_hash(engine),
        "rules_hash": rules_hash(engine, ban_ids=ban_ids),
        "layout_hash": layout_hash(),
        "banned_trinkets": sorted(str(x) for x in (
            ban_ids if ban_ids is not None else
            [x.strip() for x in (os.environ.get("HSBRSIM_BAN_TRINKETS", "") or "")
             .split(",") if x.strip()])),
        "conflict": bool(rep["conflict"]),
        "conflict_note": BASELINE_CONFLICT_NOTE,
    }


def manifest_version_errors(manifest: Mapping[str, Any], *,
                            expected_runtime: str = RUNTIME_BASELINE,
                            engine: Any = None,
                            require: bool = True,
                            check_hashes: bool = True,
                            ban_ids: Optional[Sequence[str]] = None) -> list:
    """校验 manifest 版本块；返回错误列表（空 = 通过）。"""
    errs: list = []
    ver = manifest.get("version")
    if not isinstance(ver, Mapping) or not ver:
        if require:
            errs.append("manifest.version 缺失（版本锁要求 runtime/catalog/rules hash）")
        return errs
    runtime = str(ver.get("runtime_baseline", "") or "")
    if require and not runtime:
        errs.append("manifest.version.runtime_baseline 为空")
    if runtime and runtime not in AUTHORIZED_RUNTIME_BASELINES:
        errs.append(
            f"manifest.version.runtime_baseline={runtime!r} 不是 Lead 授权基线 "
            f"{list(AUTHORIZED_RUNTIME_BASELINES)}")
    elif runtime and runtime != str(expected_runtime):
        errs.append(
            f"manifest.version.runtime_baseline={runtime!r} != 期望 {expected_runtime}")
    actual = str(ver.get("actual_game_version", "") or "")
    if require:
        for k in ("catalog_hash", "rules_hash", "layout_hash"):
            if not str(ver.get(k, "") or ""):
                errs.append(f"manifest.version.{k} 为空")
        if not actual:
            errs.append("manifest.version.actual_game_version 为空（未知版本不可接受）")
        elif actual != runtime:
            errs.append(
                f"manifest.version.actual_game_version={actual!r} != runtime={runtime!r}")
    build = str(manifest.get("build_number", "") or "")
    if build == AGENTS_BASELINE:
        errs.append(
            f"manifest.build_number={build} 是历史文档基线，不是授权运行时 "
            f"{RUNTIME_BASELINE}")
    elif require and build and runtime and build != runtime:
        errs.append(f"manifest.build_number={build!r} != runtime={runtime!r}")
    if engine is not None and check_hashes:
        cat = catalog_hash(engine)
        rul = rules_hash(engine, ban_ids=ban_ids)
        lay = layout_hash()
        if cat and str(ver.get("catalog_hash", "") or "") not in ("", cat):
            errs.append("manifest.version.catalog_hash 与当前引擎不一致")
        if rul and str(ver.get("rules_hash", "") or "") not in ("", rul):
            errs.append("manifest.version.rules_hash 与当前引擎不一致")
        if lay and str(ver.get("layout_hash", "") or "") not in ("", lay):
            errs.append("manifest.version.layout_hash 与当前观测布局不一致")
    return errs
