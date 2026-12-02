"""learner 回合末战团强度 → 人类席的目标强度表（「相对对手世界」的训练用跑步机，Part A）。

依据：``docs/DECISIONS.md`` D-20261123-07、D-20261124-01/02/04，``docs/RL_FORMALIZATION.md`` §2、§17。

**跑步机**：第 k 个人类席在回合 τ 的目标强度 = ``m_k × A[τ]``。``A[τ]`` 是 learner 近期在回合 τ 的
**回合末**战团强度中位数，跨 iteration 指数滑动。本模块是纯函数（CPU，只依赖 numpy）：

1. :func:`eot_strength_by_game`：从一个 :class:`~hsbg.az.train.ppo.PPOBatch` 解出每局、每回合的回合末强度；
2. :func:`update_table_eot`：按回合取中位数，与上一轮的表做指数滑动（单步限幅、最少样本局数）；
   样本可以来自多个 iteration（跨 iteration 汇集，让表的样本量与 iteration 大小解耦）。
   :func:`update_table` 是单个 batch 的便捷入口；
3. :func:`save_table` / :func:`load_table` / :func:`table_for_inject`：表的落盘与交给
   :func:`~hsbg.az.train.human_board_pool.inject_turn` 之前的规范化。

**口径**（强度的定义与 ``scripts/quality_monitor.py`` 面板的 ``by_turn[].ours_p50`` 相同，时点不同）：

- 强度 = learner 战团 ``Σ(atk + hp)``。从标准观测的己方战团块 ``features[SLICE_BOARD]``（N_BOARD × MINION_F）解码：
   每个随从的第 0 维是存在位，第 1 / 2 维是 ``atk/10`` / ``hp/10``（``rust/crates/hsbg-engine/src/obs.rs``
   的 ``push_minion``）；与 ``ppo.log_strength_from_features``、``sandbox_rollout.sigmas_from_features``
   同一块、同一公式。解码值与同一时刻 ``player_json`` 的 ``Σ(atk+hp)`` 逐个决策相等；
- 回合末 = learner 在该回合**最后一个决策**时刻的战团（决策前的观测）。回合 ≥ 1 时最后一个决策
   都是 EndTurn（含触顶强制的那些；只有 turn 0 的选英雄不是）。它与面板量的「回合 τ+1 起点」不是
   同一个时点：战团构成相同，但回合结束 / 开始时触发的成长效果发生在其后。SOTA 实测（32 局）：
   逐点相等 39%、下回合起点更高 56%、更低 5%；逐回合中位数差 0–12%（下回合起点偏高）。
   初始表（``scripts/build_strength_init.py``）取的是面板的回合起点，所以相对这里量到的回合末略偏高；
- record 的 features 若被输入标准化过（``PPOSelfPlayPolicy._finish`` 在 ``norm_mean`` 非 None 时写
  ``(f − mean) / std``），先反归一化再解码（SOTA 权重没有归一化统计，features 就是原始编码）。

**局内顺序**（:func:`eot_strength_by_game` 的前提）：``PPOBatch`` 里没有「局内第几步」字段，回合末
靠数组顺序判定——同一 ``(game_id, seat)`` 的记录必须连续，且 ``turns`` 在其内单调不减。现行链路满足：
lockstep 按「局 → 决策先后」返回 records，``build_batch_from_arrays`` 只做名次过滤（保序）与按
``game_id*256+seat`` 的**稳定**排序，各 worker 的数组在父进程里按 shard 顺序拼接。不满足时抛
``ValueError``（宁可报错，也不把被打乱的 batch 当成回合末）。
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from typing import Any, Dict, List, Mapping, Optional, Tuple

import numpy as np

from hsbg.env.obs_std import MINION_F, N_BOARD, OBS_FLOATS, SLICE_BOARD

#: 落盘文件的标识（``load_table`` 校验）。
TABLE_SCHEMA = "hsbg.relative_world_strength_table"
#: 人类强度参考表的标识（``data/human_reference_p50.json``；``load_table`` 认这个 schema 下的 ``p90`` 键）。
HUMAN_REFERENCE_SCHEMA = "hsbg.human_board_reference"
TABLE_VERSION = 1

#: 训练用跑步机的座位乘数 ``m_k``（``CollectConfig.human_board_seat_multipliers``）。
#: 按座位在本轮抽取名单（排除 learner 与被镜像占用的座位）里的序号循环取；没被注入的座位
#: （掷骰没过 / 采样失败 / 被引擎拒绝）不改变后面座位的乘数。
#: 名单怎么来（``collect_ppo_lockstep`` 里的 ``_maybe_human_board``）：
#: - 采集传了对手策略（训练入口的 ``--frozen-opponent``：网络席位或 comp 脚本席）且 ``frozen_seats>0``：
#:   ``frozen_set`` 是座位 1..frozen_seats，名单显式取其余全部非 learner 座位。基线（``frozen_seats=2``）
#:   就是座位 3–7（升序），座位 3+i 用 ``m_i``；
#: - 没有对手策略（``seats_arg=None``）：名单是每回合从不 learner 的 7 席里不放回抽的
#:   ``human_board_seats`` 席（升序），序号相对这一回合的名单而言，座位 1、2 也可能被抽中。
DEFAULT_SEAT_MULTIPLIERS: Tuple[float, ...] = (0.7, 0.9, 1.1, 1.3, 1.5)

#: legacy 封顶的环境变量（与目标强度模式互斥）。
CAP_ENV = "HSBRSIM_HUMAN_BOARD_CAP_JSON"

#: 一张表里最多允许多少个回合（防手误：把别的 JSON 当成表加载）。
_MAX_TURNS = 4096


# ────────────────────────── 解码 ──────────────────────────


def _norm_vec(value: Any, name: str) -> np.ndarray:
    """归一化统计向量取战团块那一段（长度必须是整条观测）。"""
    arr = np.asarray(value, dtype=np.float64).reshape(-1)
    if arr.size != OBS_FLOATS or not np.isfinite(arr).all():
        raise ValueError(
            f"{name} 非法：需要长度 {OBS_FLOATS} 的有限向量，得到 shape={np.shape(value)}")
    return arr[SLICE_BOARD]


def board_strength_from_features(features: Any, *, norm_mean: Any = None,
                                 norm_std: Any = None) -> np.ndarray:
    """``features[n, 3317]`` → 每条记录**决策时刻** learner 战团的 ``Σ(atk+hp)``（float64，整数值）。

    ``norm_mean`` 非 None 表示 features 是标准化过的，先按 ``f = x·std + mean`` 反归一化
    （``norm_std`` 为 None 时 record 写入的是 ``f − mean``，与 ``PPOSelfPlayPolicy._finish`` 同一规则）。
    """
    arr = np.asarray(features)
    if arr.ndim == 1:
        arr = arr[None, :]
    if arr.ndim != 2 or arr.shape[1] != OBS_FLOATS:
        raise ValueError(f"features 需要是 [n, {OBS_FLOATS}]，得到 shape={arr.shape}")
    b = arr[:, SLICE_BOARD].astype(np.float64)
    if norm_mean is not None:
        # record 写的是 (f − mean) / std → 反解 f = x·std + mean（先乘 std，再加 mean）
        if norm_std is not None:
            b *= _norm_vec(norm_std, "norm_std")
        b += _norm_vec(norm_mean, "norm_mean")
    m = b.reshape(arr.shape[0], N_BOARD, MINION_F)
    present = m[:, :, 0] > 0.5
    sig = ((m[:, :, 1] + m[:, :, 2]) * present).sum(axis=1) * 10.0
    return np.rint(sig)


def _episode_blocks(game_ids: np.ndarray, seats: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """按 ``(game_id, seat)`` 把数组切成**连续**块；同一键出现在多个块里说明 batch 被重排过。

    返回 ``(块起点下标, 每块的键)``。键与 ``build_batch_from_arrays`` 的排序键相同（``game_id*256+seat``）。
    """
    key = game_ids.astype(np.int64) * np.int64(256) + seats.astype(np.int64)
    starts = np.flatnonzero(np.r_[True, key[1:] != key[:-1]])
    if np.unique(key[starts]).size != starts.size:
        raise ValueError(
            "batch 里同一局（game_id, seat）的记录不连续：数组被打乱过，无法按顺序判定回合末"
            "（eot_strength_by_game 需要采集返回时的顺序）")
    return starts, key[starts]


def eot_strength_by_game(batch: Any, *, norm_mean: Any = None, norm_std: Any = None,
                         seat: int = 0) -> Dict[int, Dict[int, float]]:
    """每个 ``game_id``、每个回合：learner 在该回合**最后一个决策**时的战团 ``Σ(atk+hp)``。

    返回 ``{game_id: {turn: 强度}}``；该局没有决策的回合不出现。``seat`` 是 learner 的座位
    （训练里固定 0）。顺序前提见模块说明，不满足时抛 ``ValueError``。
    """
    game_ids = np.asarray(batch.game_ids).reshape(-1)
    if game_ids.size == 0:
        return {}
    turns = np.asarray(batch.turns).reshape(-1)
    seats = np.asarray(batch.seats).reshape(-1)
    if not (turns.size == seats.size == game_ids.size):
        raise ValueError("batch 的 game_ids / turns / seats 长度不一致")
    sig = board_strength_from_features(batch.features, norm_mean=norm_mean, norm_std=norm_std)
    if sig.size != game_ids.size:
        raise ValueError(f"features 有 {sig.size} 行，其它字段有 {game_ids.size} 行")
    keep = seats == int(seat)
    if not bool(keep.any()):
        return {}
    starts, keys = _episode_blocks(game_ids[keep], seats[keep])
    g_keep, t_keep, s_keep = game_ids[keep], turns[keep], sig[keep]
    bounds = np.r_[starts, g_keep.size]
    out: Dict[int, Dict[int, float]] = {}
    for bi, st in enumerate(starts.tolist()):
        en = int(bounds[bi + 1])
        t = t_keep[st:en]
        if en - st > 1 and bool((np.diff(t) < 0).any()):
            raise ValueError(
                f"game_id={int(keys[bi]) // 256} 的 turns 在数组里不是单调不减的"
                f"（{t[:12].tolist()}…）：batch 被打乱过，无法判定回合末")
        gid = int(keys[bi]) // 256
        per: Dict[int, float] = {}
        # 按数组顺序覆盖：同一回合后出现的记录是更晚的决策 → 留下的是回合内最后一个决策。
        for i in range(st, en):
            per[int(t_keep[i])] = float(s_keep[i])
        out[gid] = per
    return out


def turn_medians(eots: Any) -> Dict[int, Dict[str, Any]]:
    """一个或多个 iteration 的 ``{game: {turn: 强度}}`` → ``{turn: {"n": 局数, "median": 中位数}}``。

    给序列时中位数在所有 iteration 的局上一起取（样本单位是局）。各 iteration 的 ``game_id``
    可能重复，所以逐个映射取值，不按 ``game_id`` 合并。
    """
    iters = [eots] if isinstance(eots, Mapping) else list(eots or [])
    vals: Dict[int, List[float]] = {}
    for eot in iters:
        for per in eot.values():
            for t, v in per.items():
                vals.setdefault(int(t), []).append(float(v))
    return {t: {"n": len(v), "median": float(np.median(v))}
            for t, v in sorted(vals.items())}


# ────────────────────────── 表 ──────────────────────────


def table_for_inject(table: Any) -> Dict[int, float]:
    """目标强度表 → ``{int 回合: float 强度}``。

    接受整数或字符串键（``CollectConfig`` 经 JSON 往返后键会变成字符串）；值为数值的项保留，
    ``None`` 跳过（与 ``human_board_pool._norm_strength_table`` 同规则）。空表或非法值抛 ``ValueError``。
    """
    if not isinstance(table, Mapping):
        raise ValueError(f"强度表需要是 {{turn: 强度}} 的映射，得到 {type(table).__name__}")
    out: Dict[int, float] = {}
    for k, v in table.items():
        if v is None:
            continue
        try:
            t = int(k)
            fv = float(v)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"强度表[{k!r}] 非法: {v!r}") from exc
        if not math.isfinite(fv) or fv < 0.0:
            raise ValueError(f"强度表[{k!r}] 非法（需要有限且 ≥ 0）: {v!r}")
        out[t] = fv
    if not out:
        raise ValueError("强度表为空")
    if len(out) > _MAX_TURNS:
        raise ValueError(f"强度表有 {len(out)} 个回合，超过 {_MAX_TURNS}：多半是加载了别的文件")
    return out


def legacy_cap_conflict(strength_table: Any) -> Optional[str]:
    """目标强度表与 legacy 封顶环境变量同时存在时，返回说明互斥的错误文本；否则 ``None``。"""
    if strength_table is None:
        return None
    if str(os.environ.get(CAP_ENV, "") or "").strip():
        return (
            f"目标强度表（human_board_strength_table）与 legacy 封顶环境变量 {CAP_ENV} 互斥，"
            f"不能同时设置：前者把人类席战团双向缩放到「表值 × 系数 × 座位乘数」，后者按固定上限只缩不放，"
            f"同时给时封顶不会生效（{CAP_ENV}="
            f"{os.environ.get(CAP_ENV)!r}）。请 unset {CAP_ENV}"
            f"（以及 HSBRSIM_HUMAN_BOARD_CAP_FACTOR / _FLOOR）后再用目标强度表。")
    return None


def update_table_eot(prev: Any, eots: Any, *, halflife_iters: float = 10.0,
                     max_rel_change: float = 0.10, min_games: int = 50
                     ) -> Tuple[Dict[int, float], Dict[str, Any]]:
    """用一个或多个 iteration 的回合末强度更新目标强度表（逐回合指数滑动），返回 ``(新表, info)``。

    ``eots`` 是 :func:`eot_strength_by_game` 的结果（单个映射）或它们组成的序列（跨 iteration 汇集：
    让表的样本量与 PPO 的 iteration 大小解耦——192 局/iteration 时 t17 只剩约 31 局，单轮不够
    ``min_games=50``，几轮合起来才够）。各 iteration 的 ``game_id`` 可能重复，所以按序列逐个取值。

    - 每个回合取全部参与局上的回合末强度**中位数**（样本单位是局：每局每回合一个值）；
    - ``new = prev + α·(median − prev)``，``α = 1 − 0.5^(1/halflife_iters)``（默认 10 次更新半衰；
      跨 iteration 汇集时一次更新吃掉好几轮的样本，半衰期按「更新次数」而不是 iteration 数计）；
    - 单次变动限制在 ``prev × (1 ± max_rel_change)``；``prev`` 为 0 时相对限幅没有定义，
      不限幅（指数滑动这一步本身只有 ``α × median``）；
    - 该回合样本局数 < ``min_games``：沿用 ``prev``（``prev`` 里也没有时不进表，注入时退化到最近回合）；
    - ``prev`` 里没有的回合：直接取中位数（冷启动）；没有数据的回合原样沿用。

    ``info``（JSON 友好）：``alpha`` 等参数、``games``（参与的总局数）、``pool_iters``（参与的
    iteration 数），以及 ``turns[回合] = {n, median, prev, new, limited, status}``；``status`` 取
    ``updated`` / ``cold_start`` / ``kept_low_n`` / ``skipped_low_n`` / ``no_data``。
    """
    halflife = float(halflife_iters)
    if not math.isfinite(halflife) or halflife <= 0.0:
        raise ValueError(f"halflife_iters 需要是正数，得到 {halflife_iters!r}")
    rel = float(max_rel_change)
    if not math.isfinite(rel) or rel < 0.0:
        raise ValueError(f"max_rel_change 需要 ≥ 0，得到 {max_rel_change!r}")
    min_games = int(min_games)
    alpha = 1.0 - 0.5 ** (1.0 / halflife)
    base: Dict[int, float] = table_for_inject(prev) if prev else {}
    iters = [eots] if isinstance(eots, Mapping) else list(eots or [])
    med = turn_medians(iters)
    table = dict(base)
    turns_info: Dict[str, Dict[str, Any]] = {}
    for t in sorted(set(base) | set(med)):
        n = int(med[t]["n"]) if t in med else 0
        median: Optional[float] = float(med[t]["median"]) if t in med else None
        p: Optional[float] = base.get(t)
        rec: Dict[str, Any] = {"n": n, "median": median, "prev": p,
                               "new": p, "limited": False}
        if n < min_games:
            if p is None:
                rec["status"] = "skipped_low_n"
                turns_info[str(t)] = rec
                continue                    # 冷启动但样本不足：不进表
            rec["status"] = "kept_low_n" if t in med else "no_data"
        elif p is None:
            rec["new"], rec["status"] = median, "cold_start"
            table[t] = float(median)
        else:
            ema = p + alpha * (float(median) - p)
            new = ema
            if p > 0.0:
                new = min(max(ema, p * (1.0 - rel)), p * (1.0 + rel))
                rec["limited"] = bool(new != ema)
            rec["new"], rec["status"] = float(new), "updated"
            table[t] = float(new)
        turns_info[str(t)] = rec
    info: Dict[str, Any] = {
        "alpha": float(alpha), "halflife_iters": halflife, "max_rel_change": rel,
        "min_games": min_games, "games": int(sum(len(e) for e in iters)),
        "pool_iters": int(len(iters)), "turns": turns_info,
    }
    return table, info


def update_table(prev: Any, batch: Any, *, halflife_iters: float = 10.0,
                 max_rel_change: float = 0.10, min_games: int = 50,
                 norm_mean: Any = None, norm_std: Any = None,
                 seat: int = 0) -> Tuple[Dict[int, float], Dict[str, Any]]:
    """用一个 batch 更新表：等价于 ``update_table_eot(prev, [eot_strength_by_game(batch, …)])``。

    规则见 :func:`update_table_eot`。
    """
    eot = eot_strength_by_game(batch, norm_mean=norm_mean, norm_std=norm_std, seat=seat)
    return update_table_eot(prev, [eot], halflife_iters=halflife_iters,
                            max_rel_change=max_rel_change, min_games=min_games)


# ────────────────────────── 落盘 ──────────────────────────


def save_table(path: str, table: Any, meta: Optional[Mapping[str, Any]] = None) -> str:
    """原子写 ``{"schema", "version", "turns": {"8": 173.0, …}, "meta": {...}}``（临时文件再 ``os.replace``）。"""
    from .common import to_jsonable  # noqa: PLC0415 - 只在落盘时需要
    turns = table_for_inject(table)
    path = os.path.abspath(str(path))
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    doc = {
        "schema": TABLE_SCHEMA,
        "version": TABLE_VERSION,
        "turns": {str(t): float(v) for t, v in sorted(turns.items())},
        "meta": to_jsonable(dict(meta or {})),
    }
    fd, tmp = tempfile.mkstemp(prefix=f".{os.path.basename(path)}.", suffix=".tmp",
                               dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        # mkstemp 建的是 0600；换成普通 open() 会给的权限（或沿用已有文件的权限）
        try:
            mode = os.stat(path).st_mode & 0o777
        except OSError:
            um = os.umask(0)
            os.umask(um)
            mode = 0o666 & ~um
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def load_table(path: str) -> Tuple[Dict[int, float], Dict[str, Any]]:
    """读 :func:`save_table` 写的文件，返回 ``({int 回合: float 强度}, meta)``。

    也接受裸的 ``{turn: 强度}``（此时 ``meta`` 为空），以及人类强度参考表
    （``schema == "hsbg.human_board_reference"``，数值在 ``p90`` 键下；``scripts/build_human_reference.py`` 的产物，
    棘轮的上端用它）。旧封顶表 ``{"p90": {...}}``（如 ``data/b13_model_p90.json``）不是目标强度表，直接报错。
    """
    with open(str(path), "r", encoding="utf-8") as f:
        raw = json.load(f)
    if not isinstance(raw, dict):
        raise ValueError(f"强度表 {path} 需要是 JSON 对象，得到 {type(raw).__name__}")
    if "turns" in raw:
        turns_src = raw.get("turns")
        meta = raw.get("meta") if isinstance(raw.get("meta"), dict) else {}
    elif raw.get("schema") == HUMAN_REFERENCE_SCHEMA and isinstance(raw.get("p90"), dict):
        turns_src = raw["p90"]             # 人类强度参考表：评测的阶梯也读它（键名沿用 p90，值是中位数）
        meta = {"schema": raw["schema"], "kind": "human_board_reference",
                **({"source_meta": raw["meta"]} if isinstance(raw.get("meta"), dict) else {})}
    elif all(str(k).lstrip("-+").isdigit() for k in raw.keys()) and raw:
        turns_src, meta = raw, {}          # 裸的 {turn: 强度}
    else:
        raise ValueError(
            f"{path} 不是目标强度表（需要 {{\"turns\": {{回合: 强度}}, \"meta\": {{…}}}}）；"
            f"顶层键：{sorted(map(str, raw.keys()))[:8]}")
    table = table_for_inject(turns_src)
    return table, dict(meta)


__all__ = [
    "CAP_ENV", "DEFAULT_SEAT_MULTIPLIERS", "TABLE_SCHEMA", "TABLE_VERSION",
    "board_strength_from_features", "eot_strength_by_game", "legacy_cap_conflict",
    "load_table", "save_table", "table_for_inject", "turn_medians", "update_table",
    "update_table_eot",
]
