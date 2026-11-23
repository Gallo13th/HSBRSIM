#!/usr/bin/env python3
"""特权 critic 离线检验的数据采集：SOTA 策略在**基线对手世界**里对局，逐决策落盘。

目的（``docs/RL_FORMALIZATION.md`` §17 的 S3）：给离线 critic 对比 (a) 仅观测 /
(b) 观测 + 特权紧凑特征 / (c) 观测 + DeepSets 提供一份带 ``Game.observe_privileged`` 的日志，
判断「critic 用全量信息」能把 ``Var(u − V)`` 降多少。本脚本只采集、不训练、不改任何权重。

对手世界取自 ``data/baseline_sota.json``：``scripts/train_entity_sync.py`` **自己的 argparse**
解析基线命令得到 args（含 argparse 默认值），再按 ``_collect_for`` 里 ``CollectConfig(...)`` 的
关键字（用 AST 从源码里读出来，不手抄）逐项转成 ``CollectConfig``。所以这里的世界与基线训练
的采集配置逐字段同源，而不是抄一遍常数。默认 = 2 席「冻结」网络 + 5 席人类盘面
（full、p75、p0.9、fast inject），环境变量用清单白名单（ban 饰品、cap1.15）。

⚠️ 「冻结席」在基线训练里的**实际**行为（2026-11-24 实测；两处都在我的写范围之外，没有改）：

1. **权重是 learner 的**。``process_pool._worker_main`` 把冻结对手建成
   ``PPOSelfPlayPolicy(om, eval_fn=evaluator, ...)``，而这个 ``evaluator`` 包着 **learner 模型**；
   ``--fast-act 1`` 时 ``decide()`` 走 ``self.eval_fn.act``，不读自己的权重 ``om``。
2. **从每个 worker 的第二局左右开始只会 EndTurn**。冻结策略对象的 ``game_id`` 永远是初值 0，
   且从不调用 ``reset()``，所以 ``_turn_counts[(0, seat, turn)]`` 在该 worker 的所有对局间累加；
   一旦超过 ``max_actions_per_turn``（40），之后的每个决策都被判成「回合动作数超限」而强制
   EndTurn——不买牌、不升本。SOTA run 的 ``history.jsonl``（第 0 行是头部，第 1 行才是 iter 0）里
   ``collect.frozen_decisions`` 是 iter 0 = 18,357，iter 1 起恒为约 4,100（≈ 每局 21 个 = 2 席 × 每回合 1 个）。

``--frozen-mode``：

- ``as_trained``（默认）：按上面两条原样复刻——冻结策略用共享的 learner 叶服务、不 reset。
  这是基线训练 iteration ≥ 2 之后数据的真实分布（5 席人类盘面 + 2 席空壳）。
- ``intended``：冻结策略用自己的权重前向（``eval_fn=None``），每局 ``reset()`` 并设 ``game_id``。
  这是「2 席冻结网络」的设计本意，用来对照两种世界里结论是否一致。

可复现性：**每个进程一次只推进一局**（``collect_ppo_lockstep(..., games=1)``），第 ``gi`` 局的
引擎种子与 learner 策略种子都是 ``seed_base + gi``，冻结策略每局重新播种；因此任一局都可以用
``--games``/``--processes`` 的任意划分单独重放。

落盘（``OUT`` 下）::

    shard_XX.npz    决策表：feat fp16[n,3227] card i16[n,124] mask bool[n,245] turn i16 game i32
                             row i16（局内第几个决策）logp f32 value f32 forced bool priv bool
                    特权表（该分片有特权局时）：pf fp16[np,4440] pc i16[np,231] prow i64（决策表行号）
    shard_XX.json   逐局元数据（名次、决策数、截断/非法、注入计数）
    manifest.json   局数 / 决策数 / 配置 / 权重 sha256 / 引擎 / 环境变量

用法::

    export PYTHONPATH=/tmp/hsbrsim_p2_site:rust/python:.    # 需要 Game.observe_privileged
    python scripts/collect_priv_log.py --check              # 只解析并打印对手世界
    python scripts/collect_priv_log.py --out runs/_priv_log --games 1000 --priv-games 300 \
        --processes 16 --gpu 7
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import hashlib
import json
import os
import sys
import time
from typing import Any, Dict, Iterator, List, Optional, Sequence, Set

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

#: 分片 npz 的键（离线脚本与测试用同一个表）
DECISION_KEYS = ("feat", "card", "mask", "turn", "game", "row", "logp", "value",
                 "forced", "priv")
PRIV_KEYS = ("pf", "pc", "prow")
#: 逐局元数据里从 lockstep meta 抄过来的计数键
_GAME_COUNT_KEYS = (
    "human_board_attempt", "human_board_applied", "human_board_rejected",
    "human_board_missing", "human_board_skipped_by_mirror", "human_board_errors",
    "human_board_pool_unbalanced", "human_board_tier_set",
    "human_board_full_applied", "human_board_hand_applied",
    "human_board_counters_applied", "human_board_payload_missing",
    "frozen_decisions", "forced_end_turns",
)
#: 聚批等待窗口（ms）。基线是 2.0（每 worker 12 局共享一次前向）；这里每进程只有一局、
#: 每次请求都要等满窗口，所以取小。纯调度参数，不改变采样分布。
LEAF_WAIT_MS = 0.2
_BATCH_SIZE = 64
_QUEUE_SIZE = 8192


# ══════════════════════════════════════════════════════════════════════════
# 1. 基线 args 与 CollectConfig（与训练入口同源）
# ══════════════════════════════════════════════════════════════════════════

class _ArgsCaptured(Exception):
    """把训练入口 argparse 的 Namespace 带出来（在训练开始前 unwind）。"""

    def __init__(self, ns: Any) -> None:
        super().__init__("args captured")
        self.ns = ns


def capture_baseline_args(manifest_path: str,
                          extra: Sequence[str] = ()) -> Dict[str, Any]:
    """用训练入口**自己的 argparse** 解析基线命令，返回与真实训练相同的 ``args``（dict）。

    做法：临时把 ``argparse.ArgumentParser.parse_args`` 换成「正常解析后立刻抛出携带 Namespace
    的异常」，再调用 ``train_entity_sync.main()``。它在 ``parse_args`` 之前只构造 parser，
    没有任何副作用，异常会在训练开始前 unwind。比手抄 342 个参数（以及没写进命令的
    argparse 默认值）可靠。``extra`` 是追加在命令末尾的额外参数（例如覆盖 ``--pipeline 0``）。
    """
    import argparse  # noqa: PLC0415

    with open(manifest_path, encoding="utf-8") as f:
        manifest = json.load(f)
    cmd = [str(t) for t in manifest["recipe"]["command"]]
    if cmd[0] != "scripts/train_entity_sync.py":
        raise ValueError(f"基线命令的入口不是训练入口: {cmd[0]!r}")
    from scripts import train_entity_sync as tes  # noqa: PLC0415

    orig = argparse.ArgumentParser.parse_args

    def _hook(self: Any, *a: Any, **k: Any) -> Any:
        ns = orig(self, *a, **k)
        raise _ArgsCaptured(ns)

    old_argv = sys.argv
    sys.argv = [cmd[0]] + cmd[1:] + [str(x) for x in extra]
    argparse.ArgumentParser.parse_args = _hook  # type: ignore[method-assign]
    try:
        tes.main()
    except _ArgsCaptured as cap:
        return dict(vars(cap.ns))
    finally:
        sys.argv = old_argv
        argparse.ArgumentParser.parse_args = orig  # type: ignore[method-assign]
    raise RuntimeError("train_entity_sync.main() 没有走到 parse_args（入口改过了？）")


def collect_config_keywords(entry_path: Optional[str] = None) -> List[str]:
    """从训练入口 ``_collect_for`` 里读出 ``CollectConfig(...)`` 的关键字参数名（AST，不执行）。"""
    import ast  # noqa: PLC0415

    path = entry_path or os.path.join(ROOT, "scripts", "train_entity_sync.py")
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "CollectConfig"):
            continue
        names = [kw.arg for kw in node.keywords]
        # 训练入口里只有一个 CollectConfig(...) 调用带这些采集世界字段
        if "frozen_opponent" in names and "human_boards" in names and "games" in names:
            return [n for n in names if n is not None]
    raise RuntimeError(f"{path} 里找不到 _collect_for 的 CollectConfig(...) 调用")


def _convert(value: Any, ftype: Any) -> Any:
    """argparse 值 -> ``CollectConfig`` 字段类型（``_collect_for`` 里的 ``int()/float()/bool(int())``）。"""
    import types  # noqa: PLC0415
    import typing  # noqa: PLC0415

    if isinstance(ftype, typing.ForwardRef):
        return value
    origin = typing.get_origin(ftype)
    if origin in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(ftype) if a is not type(None)]
        if value is None:
            return None
        if len(args) == 1:
            return _convert(value, args[0])
        return value
    if ftype is bool:
        return bool(int(value)) if isinstance(value, (int, float, np.integer, np.floating)) else bool(value)
    if ftype is int:
        return int(value)
    if ftype is float:
        return float(value)
    if ftype is str:
        return str(value)
    return value


def build_collect_cfg(args: Dict[str, Any], *, games: int = 1, seed: int = 0,
                      game_id_offset: int = 0) -> Dict[str, Any]:
    """按 ``_collect_for`` 的写法由基线 ``args`` 生成 ``CollectConfig`` 字段（返回 dict）。

    只支持基线这一类「没有 ramp / 课程 / 搜索混合」的配置；遇到需要按 iteration 求值的
    开关直接报错，而不是悄悄取一个近似值。
    """
    from hsbg.az.train.ppo import CollectConfig  # noqa: PLC0415

    import typing  # noqa: PLC0415

    hints = typing.get_type_hints(CollectConfig)
    fields = {f.name: f for f in dataclasses.fields(CollectConfig)}
    values: Dict[str, Any] = {}
    for name in collect_config_keywords():
        if name in ("games", "seed"):
            continue  # 调用方显式给
        if name in values:
            continue
        if name not in fields:
            raise RuntimeError(f"CollectConfig 没有字段 {name!r}（训练入口与 ppo.py 不同步？）")
        default = fields[name].default
        if name not in args:
            # _collect_for 用 getattr(args, name, 字面量)；args 没有这个属性时取 dataclass 默认
            values[name] = default
            continue
        values[name] = _convert(args[name], hints[name])
    # ── _collect_for 里不是「同名透传」的几项 ──────────────────────────────
    if str(args.get("mirror_p_ramp", "") or "").strip():
        raise NotImplementedError("mirror_p_ramp 按 iteration 求值，本脚本不支持")
    if str(args.get("human_board_ramp", "") or "").strip() or str(
            args.get("human_board_quantile_ramp", "") or "").strip():
        raise NotImplementedError("human-board ramp 按 iteration 求值，本脚本不支持")
    if int(args.get("dyn_curriculum", 0) or 0):
        raise NotImplementedError("dyn_curriculum 按 iteration 求值，本脚本不支持")
    values["human_board_p"] = float(args["human_board_p"])
    values["human_board_seats"] = int(args["human_board_seats"])
    values["human_board_sample"] = str(args["human_board_sample"])
    if float(args.get("seq_coef", 0.0) or 0.0) > 0.0 or str(args.get("seq_coef_ramp", "") or "").strip():
        raise NotImplementedError("seq 辅助任务需要采集侧标签，本脚本不支持")
    values["seq_aux"] = False
    if int(args.get("gold_curriculum", 0) or 0) or str(args.get("curriculum_stage", "none")) != "none":
        raise NotImplementedError("经济课程按累计 decisions 求值，本脚本不支持")
    values["curriculum_gold_mult"] = 1.0
    values["curriculum_stage"] = str(args.get("curriculum_stage", "none"))
    values["games"] = int(games)
    values["seed"] = int(seed)
    values["game_id_offset"] = int(game_id_offset)
    cfg = CollectConfig(**values)  # 构造一次：类型/取值错误在这里暴露
    return {k: v for k, v in cfg.__dict__.items()}


def world_summary(cfg: Dict[str, Any], args: Dict[str, Any],
                  frozen_mode: str = "as_trained") -> Dict[str, Any]:
    """对手世界的可读摘要（写进 manifest，也是 ``--check`` 的输出）。"""
    keys = ("opponent", "behavior", "fast_act", "max_actions_per_turn", "max_steps",
            "move_guard", "frozen_opponent", "frozen_seats", "human_boards",
            "human_board_p", "human_board_seats", "human_board_sample",
            "human_board_set_tier", "human_board_fidelity", "human_board_fast_inject",
            "shaping_coef", "forced_upgrade", "comp_buy_bias", "comp_plan_w",
            "tier_target_coef", "archetype_bias_coef", "behavior_mix_eps",
            "library_p", "trajectory_p", "mirror_seats", "mirror_p")
    out = {k: cfg[k] for k in keys}
    out["frozen_mode"] = str(frozen_mode)
    out["leaf_amp"] = str(cfg["leaf_amp"])
    out["leaf_compile"] = bool(cfg["leaf_compile"])
    out["leaf_wait_ms"] = float(LEAF_WAIT_MS)
    out["gamma"] = float(args.get("gamma", 1.0))
    return out


# ══════════════════════════════════════════════════════════════════════════
# 2. worker：逐局 lockstep 采集 + 特权观测
# ══════════════════════════════════════════════════════════════════════════

@contextlib.contextmanager
def capture_privileged(sink: List[Dict[str, Any]], *, enabled: bool) -> Iterator[None]:
    """在 learner 的每次批量决策之后、状态还没变时，记下每个决策点的特权观测。

    ``collect_ppo_lockstep`` 在 ``policy.decide_batch([...])`` 返回后才 ``game.step``，所以包装
    ``decide_batch``：调用原函数（状态不变）→ 对每个 ``(game, seat)`` 取 ``observe_privileged``。
    第 k 个待决策局对应 ``policy.records`` 的第 ``n0 + k`` 条（``_finish`` 每项恰好追加一条）。
    冻结席位走 ``decide()``（不是 ``decide_batch``），不受影响。
    """
    from hsbg.az.train.ppo import PPOSelfPlayPolicy  # noqa: PLC0415

    orig = PPOSelfPlayPolicy.decide_batch
    if not enabled:
        yield
        return

    def wrapped(self: Any, pairs: Sequence[Any]) -> List[Any]:
        n0 = len(self.records)
        out = orig(self, pairs)
        for k, item in enumerate(pairs):
            g, s = item[0], int(item[1])
            fb, cb = g.observe_privileged(s)
            sink.append({
                "rec": n0 + k,
                "pf": np.frombuffer(fb, dtype="<f4").copy(),
                "pc": np.frombuffer(cb, dtype="<i4").copy(),
            })
        return out

    PPOSelfPlayPolicy.decide_batch = wrapped  # type: ignore[method-assign]
    try:
        yield
    finally:
        PPOSelfPlayPolicy.decide_batch = orig  # type: ignore[method-assign]


def priv_game_indices(games: int, priv_games: int) -> Set[int]:
    """在 ``0..games-1`` 里均匀取 ``priv_games`` 个局号（记录特权观测的那些局）。"""
    n, k = int(games), int(priv_games)
    if k <= 0:
        return set()
    k = min(k, n)
    return {int(x) for x in np.unique(np.round(np.linspace(0, n - 1, k)).astype(np.int64))}


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _worker(payload: Dict[str, Any]) -> None:
    """一个常驻采集进程：加载 learner 与冻结对手，逐局推进，写一个分片。"""
    import torch  # noqa: PLC0415
    torch.set_num_threads(1)
    index = int(payload["index"])
    out_dir = str(payload["out"])
    npz_path = os.path.join(out_dir, f"shard_{index:02d}.npz")
    json_path = os.path.join(out_dir, f"shard_{index:02d}.json")

    def _dump(info: Dict[str, Any]) -> None:
        tmp = json_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(info, f, ensure_ascii=False, indent=1)
        os.replace(tmp, json_path)

    if payload.get("resume") and os.path.isfile(npz_path) and os.path.isfile(json_path):
        with open(json_path, encoding="utf-8") as f:
            old = json.load(f)
        if not old.get("error") and old.get("done_games") == len(payload["game_idx"]):
            return  # 已完成的分片不重跑
    info: Dict[str, Any] = {"worker": index, "done_games": 0, "error": None, "games": []}
    t_worker = time.time()
    try:
        from hsbg.az.train.batch_eval import BatchPPOEvaluator, BatchLeafServer  # noqa: PLC0415
        from hsbg.az.train.human_board_pool import load_pool  # noqa: PLC0415
        from hsbg.az.train.model import load_checkpoint  # noqa: PLC0415
        from hsbg.az.train.parallel_collect import collect_ppo_lockstep  # noqa: PLC0415
        from hsbg.az.train.ppo import CollectConfig, PPOSelfPlayPolicy  # noqa: PLC0415
        import hsbg_engine as E  # noqa: PLC0415

        if not hasattr(E.Game, "observe_privileged"):
            raise RuntimeError(
                f"当前 hsbg_engine（{getattr(E, '__file__', '?')}）没有 Game.observe_privileged；"
                "请把带该接口的构建放到 PYTHONPATH 最前面")
        gpu = int(payload["gpu"])
        cuda = bool(torch.cuda.is_available())
        device = f"cuda:{gpu}" if cuda else "cpu"
        if cuda:
            torch.cuda.set_device(gpu)
        model, meta = load_checkpoint(payload["checkpoint"], device=device)
        norm_mean, norm_std = meta.get("norm_mean"), meta.get("norm_std")
        if norm_mean is not None:
            raise RuntimeError(
                "checkpoint 带 norm_mean/norm_std：records 里是归一化后的特征，无法还原原始观测；"
                "本脚本只支持原始特征输入的 checkpoint")
        # 与 process_pool._worker_main 同样的叶服务（learner 模型；冻结对手也经它前向）
        server = BatchLeafServer(model, device=device, batch_size=_BATCH_SIZE,
                                 max_wait_ms=float(LEAF_WAIT_MS),
                                 queue_size=_QUEUE_SIZE,
                                 norm_mean=norm_mean, norm_std=norm_std)
        evaluator = BatchPPOEvaluator(server)
        try:
            base_cfg = CollectConfig(**payload["cfg"])
            server.evaluator.amp = str(base_cfg.leaf_amp)
            hpool = None
            if str(base_cfg.human_boards) and float(base_cfg.human_board_p) > 0.0:
                # 与 _worker_main 相同的加载入口（采样模式取自配置；cap 走环境变量）
                hpool = load_pool(base_cfg.human_boards, sample=str(base_cfg.human_board_sample))
                if hpool is None:
                    raise RuntimeError(f"人类盘面库不可用: {base_cfg.human_boards}")
            frozen_mode = str(payload.get("frozen_mode", "as_trained"))
            opp_pols: List[Any] = []
            for fpath in payload["frozen_opponents"]:
                om, ometa = load_checkpoint(fpath, device=device)
                # as_trained：与 _worker_main 逐字相同（eval_fn=共享的 learner 叶服务）
                # intended：eval_fn=None -> decide() 走 _net_predict，用自己的权重前向
                opp_pols.append(PPOSelfPlayPolicy(
                    om, device=device, config=base_cfg, search_fn=None,
                    search_config=None,
                    eval_fn=(evaluator if frozen_mode == "as_trained" else None),
                    engine_backend="auto",
                    seed=int(payload["opp_seed"]), norm_mean=ometa.get("norm_mean"),
                    norm_std=ometa.get("norm_std"), move_model=False))
            del om, ometa
            priv_set = set(int(x) for x in payload["priv_set"])
            cols: Dict[str, List[np.ndarray]] = {k: [] for k in
                                                 ("feat", "card", "mask", "turn", "game",
                                                  "row", "logp", "value", "forced", "priv")}
            pcols: Dict[str, List[np.ndarray]] = {"pf": [], "pc": [], "prow": []}
            log_every = int(payload["log_every"])
            for n_done, gi in enumerate(payload["game_idx"]):
                gi = int(gi)
                seed_g = int(payload["seed_base"]) + gi
                cfg = dataclasses.replace(base_cfg, games=1, seed=seed_g, game_id_offset=gi)
                for k, pol in enumerate(opp_pols):
                    pol.reseed(seed_g + 31 + 7919 * k)   # 每局重新播种 ⇒ 任一局可单独重放
                    if frozen_mode == "intended":
                        pol.reset()                      # 清掉跨局累加的回合计数
                        pol.game_id = gi
                want_priv = gi in priv_set
                sink: List[Dict[str, Any]] = []
                t_game = time.time()
                records, cmeta = _run_game(
                    capture_privileged, sink, want_priv, collect_ppo_lockstep,
                    model, cfg, evaluator, device, seed_g, norm_mean, norm_std,
                    hpool, opp_pols, payload)
                gmeta = dict((cmeta.get("games_meta") or [{}])[0] or {})
                valid = bool(records) and int(gmeta.get("truncated", 1) or 0) == 0 \
                    and int(gmeta.get("illegal_actions", 1) or 0) == 0 \
                    and int(gmeta.get("rank", 0) or 0) > 0
                row_info: Dict[str, Any] = {
                    "gi": gi, "seed": seed_g, "rank": int(gmeta.get("rank", 0) or 0),
                    "decisions": int(gmeta.get("decisions", 0) or 0),
                    "steps": int(gmeta.get("steps", 0) or 0),
                    "truncated": int(gmeta.get("truncated", 0) or 0),
                    "illegal": int(gmeta.get("illegal_actions", 0) or 0),
                    "records": int(len(records)), "priv": bool(want_priv),
                    "n_priv": int(len(sink)), "valid": valid,
                    "seconds": round(time.time() - t_game, 3),
                }
                for k in _GAME_COUNT_KEYS:
                    row_info[k] = int(cmeta.get(k, 0) or 0)
                info["games"].append(row_info)
                if not valid:
                    info["invalid_games"] = int(info.get("invalid_games", 0)) + 1
                    continue
                if want_priv and len(sink) != len(records):
                    raise RuntimeError(
                        f"局 {gi}: 特权观测条数 {len(sink)} != 决策条数 {len(records)}")
                base_n = len(cols["feat"])   # 本局第一条记录在决策表里的行号
                for r_i, rec in enumerate(records):
                    cols["feat"].append(np.asarray(rec["features"], dtype=np.float32))
                    cols["card"].append(np.asarray(rec["cards"]))
                    cols["mask"].append(np.asarray(rec["mask"], dtype=bool))
                    cols["turn"].append(np.asarray(int(rec["turn"]), dtype=np.int16))
                    cols["game"].append(np.asarray(gi, dtype=np.int32))
                    cols["row"].append(np.asarray(r_i, dtype=np.int16))
                    cols["logp"].append(np.asarray(float(rec["old_logprob"]), dtype=np.float32))
                    cols["value"].append(np.asarray(float(rec["value"]), dtype=np.float32))
                    cols["forced"].append(np.asarray(bool(rec.get("forced", False))))
                    cols["priv"].append(np.asarray(want_priv))
                for item in sink:
                    if not (0 <= int(item["rec"]) < len(records)):
                        raise RuntimeError(f"局 {gi}: 特权观测的记录下标越界 {item['rec']}")
                    pcols["pf"].append(np.asarray(item["pf"], dtype=np.float32))
                    pcols["pc"].append(np.asarray(item["pc"]))
                    pcols["prow"].append(np.asarray(base_n + int(item["rec"]), dtype=np.int64))
                info["done_games"] = n_done + 1
                if log_every > 0 and (n_done % log_every == 0 or n_done + 1 == len(payload["game_idx"])):
                    print(f"[priv-log w{index:02d}] game={gi} rank={row_info['rank']} "
                          f"decisions={row_info['decisions']} priv={int(want_priv)} "
                          f"{row_info['seconds']:.1f}s done={n_done + 1}/{len(payload['game_idx'])}",
                          flush=True)
        finally:
            server.close()
        arrays: Dict[str, np.ndarray] = {}
        for k in ("feat", "card", "mask", "turn", "game", "row", "logp", "value", "forced", "priv"):
            lst = cols[k]
            dtype = {"feat": np.float16, "card": np.int16, "mask": np.bool_, "turn": np.int16,
                     "game": np.int32, "row": np.int16, "logp": np.float32, "value": np.float32,
                     "forced": np.bool_, "priv": np.bool_}[k]
            if k == "feat":
                arrays[k] = (np.stack(lst).astype(np.float16) if lst
                             else np.zeros((0, int(payload["obs_floats"])), dtype=np.float16))
            elif k in ("card", "mask"):
                arrays[k] = np.stack(lst).astype(dtype) if lst else np.zeros(
                    (0, int(payload["obs_cards" if k == "card" else "n_actions"])), dtype=dtype)
            else:
                arrays[k] = (np.asarray(lst, dtype=dtype) if lst
                             else np.zeros((0,), dtype=dtype))
        if pcols["pf"]:
            arrays["pf"] = np.stack(pcols["pf"]).astype(np.float16)
            arrays["pc"] = np.stack(pcols["pc"]).astype(np.int16)
            arrays["prow"] = np.asarray(pcols["prow"], dtype=np.int64)
        # fp16 往返误差（特征与特权浮点各自的最大绝对误差）
        if cols["feat"]:
            f32 = np.stack(cols["feat"])
            info["feat_fp16_max_abs_err"] = float(np.abs(
                f32.astype(np.float16).astype(np.float32) - f32).max())
            del f32
        if pcols["pf"]:
            p32 = np.stack(pcols["pf"])
            info["priv_fp16_max_abs_err"] = float(np.abs(
                p32.astype(np.float16).astype(np.float32) - p32).max())
            del p32
        info["decisions"] = int(len(arrays["turn"]))
        info["priv_decisions"] = int(len(arrays.get("prow", ())))
        tmp = npz_path + ".tmp.npz"
        np.savez_compressed(tmp, **arrays)
        os.replace(tmp, npz_path)
        info["seconds"] = round(time.time() - t_worker, 1)
        _dump(info)
    except BaseException as exc:  # noqa: BLE001 - 失败原因写进分片 json，由主进程汇总
        import traceback  # noqa: PLC0415
        info["error"] = f"{type(exc).__name__}: {exc}"
        info["traceback"] = traceback.format_exc()
        _dump(info)
        return


def _run_game(capture_privileged: Any, sink: List[Dict[str, Any]], want_priv: bool,
              collect_ppo_lockstep: Any, model: Any, cfg: Any, evaluator: Any,
              device: str, seed_g: int, norm_mean: Any, norm_std: Any, hpool: Any,
              opp_pols: List[Any], payload: Dict[str, Any]) -> Any:
    with capture_privileged(sink, enabled=want_priv):
        return collect_ppo_lockstep(
            model, cfg, eval_fn=evaluator, device=device, seed=seed_g, games=1,
            gamemode=str(cfg.opponent), norm_mean=norm_mean, norm_std=norm_std,
            human_board_pool=hpool, human_board_p=float(cfg.human_board_p),
            human_board_seats=int(cfg.human_board_seats),
            human_board_sample=str(cfg.human_board_sample),
            human_board_set_tier=bool(cfg.human_board_set_tier),
            human_board_fidelity=str(cfg.human_board_fidelity),
            human_board_fast_inject=bool(cfg.human_board_fast_inject),
            gamma=float(payload["gamma"]),
            opponent_policy=(opp_pols[0] if opp_pols else None),
            opponent_policies=opp_pols, behavior_mix=None)


# ══════════════════════════════════════════════════════════════════════════
# 3. 读分片（离线脚本 / 测试用）
# ══════════════════════════════════════════════════════════════════════════

def list_shards(out_dir: str) -> List[str]:
    """已有的 ``shard_XX`` 前缀（npz 与 json 都在才算）。"""
    if not os.path.isdir(out_dir):
        return []
    out = []
    for name in sorted(os.listdir(out_dir)):
        if not name.startswith("shard_") or not name.endswith(".npz"):
            continue
        stem = name[:-4]
        if os.path.isfile(os.path.join(out_dir, stem + ".json")):
            out.append(stem)
    return out


def load_shards(out_dir: str) -> Dict[str, Any]:
    """合并全部分片：决策表（fp16 -> fp32 的 ``feat``/``pf``，其余原样）+ 逐局表。

    只取 ``valid`` 的局；返回 ``{"feat","card","mask","turn","game","row","logp","value",
    "forced","priv", "pf","pc","prow"（无特权局时为 None）, "games": 逐局 dict 列表,
    "invalid_games": int, "shards": [...]}``。决策按 ``(game, row)`` 稳定排序。
    """
    shards = list_shards(out_dir)
    if not shards:
        raise FileNotFoundError(f"{out_dir} 下没有分片（shard_XX.npz + .json）")
    parts: Dict[str, List[np.ndarray]] = {}
    games: List[Dict[str, Any]] = []
    invalid = 0
    row_offset = 0
    errors: List[str] = []
    for stem in shards:
        with open(os.path.join(out_dir, stem + ".json"), encoding="utf-8") as f:
            info = json.load(f)
        if info.get("error"):
            errors.append(f"{stem}: {info['error']}")
            continue
        games.extend(info.get("games") or [])
        invalid += int(info.get("invalid_games", 0) or 0)
        with np.load(os.path.join(out_dir, stem + ".npz"), allow_pickle=False) as z:
            n_rows = int(z["turn"].shape[0])
            for k in z.files:
                a = z[k]
                if k in ("feat", "pf"):
                    a = a.astype(np.float32)
                elif k == "prow":
                    a = a.astype(np.int64) + row_offset   # 分片内行号 -> 合并表行号
                parts.setdefault(k, []).append(a)
            row_offset += n_rows
    if errors:
        raise RuntimeError("有分片采集失败: " + " | ".join(errors))
    out: Dict[str, Any] = {k: np.concatenate(v, axis=0) for k, v in parts.items()}
    for k in DECISION_KEYS:
        if k not in out:
            raise KeyError(f"分片缺键 {k}")
    if "prow" not in out:
        out["pf"] = out["pc"] = out["prow"] = None
    order = np.lexsort((out["row"].astype(np.int64), out["game"].astype(np.int64)))
    if out["prow"] is not None:
        prow = out["prow"].astype(np.int64)
        if prow.size and (prow.min() < 0 or prow.max() >= len(order)):
            raise ValueError(f"特权表行号越界: max={int(prow.max())} n={len(order)}")
        if len(np.unique(prow)) != prow.size:
            raise ValueError("特权表行号有重复")
        # 每条带 priv 标记的决策都必须恰好有一条特权观测
        if int(out["priv"].sum()) != int(prow.size):
            raise ValueError(f"priv 标记数 {int(out['priv'].sum())} != 特权观测条数 {prow.size}")
        if prow.size and not bool(out["priv"][prow].all()):
            raise ValueError("特权观测落在了没有 priv 标记的决策上")
        if len(order):
            # 决策表重排后，特权表里的行号要跟着映射到新位置
            inv = np.empty(len(order), dtype=np.int64)
            inv[order] = np.arange(len(order), dtype=np.int64)
            out["prow"] = inv[prow]
    for k in DECISION_KEYS:
        out[k] = out[k][order]
    valid_games = [g for g in games if g.get("valid")]
    return dict(out, games=valid_games, all_games=games, invalid_games=int(invalid),
                shards=shards)


# ══════════════════════════════════════════════════════════════════════════
# 4. 主进程
# ══════════════════════════════════════════════════════════════════════════

def apply_baseline_env(manifest_path: str) -> Dict[str, str]:
    """与 ``train_baseline.sh`` 相同的环境处理：先清掉继承的 HSBG_*/HSBRSIM_*，再导出清单白名单。"""
    with open(manifest_path, encoding="utf-8") as f:
        manifest = json.load(f)
    for name in list(os.environ):
        if name.startswith(("HSBG_", "HSBRSIM_")):
            del os.environ[name]
    env = {k: str(v["value"]) for k, v in manifest["recipe"]["env"].items()}
    for k, v in env.items():
        os.environ[k] = v
    return env


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", default=os.path.join(ROOT, "data", "baseline_sota.json"))
    ap.add_argument("--out", default=os.path.join(ROOT, "runs", "_priv_log"))
    ap.add_argument("--games", type=int, default=1000)
    ap.add_argument("--priv-games", type=int, default=300)
    ap.add_argument("--processes", type=int, default=16)
    ap.add_argument("--gpu", type=int, default=7)
    ap.add_argument("--seed", type=int, default=20261124, help="第 gi 局的引擎/策略种子 = seed + gi")
    ap.add_argument("--checkpoint", default="", help="learner 权重；默认 = 清单里的 SOTA")
    ap.add_argument("--frozen-opponent", default="",
                    help="冻结席 checkpoint（逗号分隔）；默认 = --checkpoint（launcher 的做法）")
    ap.add_argument("--frozen-mode", choices=("as_trained", "intended"), default="as_trained",
                    help="冻结席按基线的实际行为（as_trained）还是设计本意（intended）驱动；见模块说明")
    ap.add_argument("--log-every", type=int, default=5)
    ap.add_argument("--no-resume", action="store_true", help="已完成分片也重跑")
    ap.add_argument("--force", action="store_true", help="OUT 非空时允许继续（配合 --no-resume 会先清空）")
    ap.add_argument("--check", action="store_true", help="只解析对手世界并打印，不采集")
    a = ap.parse_args(argv)

    with open(a.manifest, encoding="utf-8") as f:
        manifest = json.load(f)
    sota_path = manifest["files"]["sota_model"]["path"]
    ckpt = os.path.join(ROOT, a.checkpoint or sota_path)
    frozen = [os.path.join(ROOT, p.strip()) for p in
              (a.frozen_opponent or a.checkpoint or sota_path).split(",") if p.strip()]
    # 与 train_baseline.sh 相同的两项 allowed_overrides：起点权重与冻结对手（基线命令里记的是
    # block2 那一块的取值；launcher 默认把二者都换成当前 SOTA）
    extra = ["--checkpoint", os.path.relpath(ckpt, ROOT),
             "--frozen-opponent", ",".join(os.path.relpath(p, ROOT) for p in frozen)]
    args = capture_baseline_args(a.manifest, extra)
    cfg = build_collect_cfg(args)
    world = world_summary(cfg, args, a.frozen_mode)
    priv_set = sorted(priv_game_indices(a.games, a.priv_games))
    if a.check:
        print(json.dumps({"world": world, "checkpoint": ckpt, "frozen": frozen,
                          "games": a.games, "priv_games": len(priv_set),
                          "seed_base": a.seed}, ensure_ascii=False, indent=1))
        return 0
    for p in [ckpt] + frozen:
        if not os.path.isfile(p):
            print(f"[priv-log][error] 权重不存在: {p}", file=sys.stderr)
            return 2
    env = apply_baseline_env(a.manifest)
    os.makedirs(a.out, exist_ok=True)
    done = [s for s in list_shards(a.out)
            if not (json.load(open(os.path.join(a.out, s + ".json"), encoding="utf-8")).get("error"))]
    if done and a.no_resume:
        for s in list_shards(a.out):
            for ext in (".npz", ".json"):
                try:
                    os.remove(os.path.join(a.out, s + ext))
                except OSError:
                    pass
        done = []
    elif done and not a.force and len(done) != a.processes:
        pass  # 续跑：只补缺失/出错的分片
    print(f"[priv-log] world={json.dumps(world, ensure_ascii=False)}", flush=True)
    print(f"[priv-log] ckpt={ckpt} frozen={frozen} games={a.games} priv={len(priv_set)} "
          f"procs={a.processes} gpu={a.gpu} seed_base={a.seed} out={a.out}", flush=True)

    import multiprocessing as mp  # noqa: PLC0415
    import hsbg_engine as E  # noqa: PLC0415

    if not hasattr(E.Game, "observe_privileged"):
        print(f"[priv-log][error] hsbg_engine（{getattr(E, '__file__', '?')}）没有 "
              "Game.observe_privileged；请把带该接口的构建放到 PYTHONPATH 最前面",
              file=sys.stderr)
        return 2
    ctx = mp.get_context("spawn")
    procs = []
    t0 = time.time()
    for w in range(a.processes):
        payload = {
            "index": w, "gpu": a.gpu, "out": a.out,
            "checkpoint": ckpt, "frozen_opponents": frozen,
            "cfg": {k: v for k, v in cfg.items() if k not in ("games", "seed", "game_id_offset")},
            "game_idx": list(range(w, a.games, a.processes)),
            "seed_base": int(a.seed), "opp_seed": int(a.seed) + 31,
            "priv_set": priv_set, "gamma": float(args.get("gamma", 1.0)),
            "leaf_wait_ms": LEAF_WAIT_MS, "log_every": int(a.log_every),
            "frozen_mode": str(a.frozen_mode),
            "resume": (not a.no_resume),
            "obs_floats": int(E.OBS_FLOATS), "obs_cards": int(E.OBS_CARDS),
            "n_actions": int(E.N_ACTIONS),
        }
        p = ctx.Process(target=_worker, args=(payload,), name=f"priv-log-{w}", daemon=False)
        p.start()
        procs.append(p)
    failed = 0
    for p in procs:
        p.join()
        if p.exitcode != 0:
            failed += 1
    # ── 汇总 manifest ─────────────────────────────────────────────────────
    shards = list_shards(a.out)
    games: List[Dict[str, Any]] = []
    errors: List[str] = []
    decisions = priv_decisions = invalid = 0
    hb: Dict[str, int] = {}
    for stem in shards:
        with open(os.path.join(a.out, stem + ".json"), encoding="utf-8") as f:
            info = json.load(f)
        if info.get("error"):
            errors.append(f"{stem}: {info['error']}")
        games.extend(info.get("games") or [])
        decisions += int(info.get("decisions", 0) or 0)
        priv_decisions += int(info.get("priv_decisions", 0) or 0)
        invalid += int(info.get("invalid_games", 0) or 0)
        for k in _GAME_COUNT_KEYS:
            hb[k] = hb.get(k, 0) + sum(int(g.get(k, 0) or 0) for g in (info.get("games") or []))
    valid_games = [g for g in games if g.get("valid")]
    ranks = np.asarray([g["rank"] for g in valid_games], dtype=np.float64)
    git_head = ""
    try:
        import subprocess  # noqa: PLC0415
        git_head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                                  capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:  # noqa: BLE001
        git_head = ""
    out_manifest = {
        "schema": "hsbg.priv_log.v1",
        "created": time.strftime("%Y-%m-%d %H:%M:%S %z"),
        "git_head": git_head,
        "entry": os.path.relpath(os.path.abspath(__file__), ROOT),
        "baseline_manifest": os.path.relpath(os.path.abspath(a.manifest), ROOT),
        "weights": {"checkpoint": {"path": os.path.relpath(ckpt, ROOT), "sha256": _sha256(ckpt)},
                    "frozen_opponents": [{"path": os.path.relpath(p, ROOT), "sha256": _sha256(p)}
                                         for p in frozen]},
        "engine": {"file": str(getattr(E, "__file__", "?")),
                   "has_observe_privileged": bool(hasattr(E.Game, "observe_privileged")),
                   "game_version": str(E.game_version()),
                   "priv_floats": int(getattr(E, "PRIV_FLOATS", 0) or 0),
                   "priv_cards": int(getattr(E, "PRIV_CARDS", 0) or 0)},
        "env": env,
        "world": world,
        "seeds": {"base": int(a.seed), "game_gi": "base + gi（引擎与 learner 策略同种子）",
                  "frozen_policy": "base + gi + 31 + 7919·k"},
        "requested": {"games": int(a.games), "priv_games": int(len(priv_set)),
                      "processes": int(a.processes), "gpu": int(a.gpu),
                      "priv_game_indices": [int(x) for x in priv_set]},
        "games": int(len(valid_games)),
        "invalid_games": int(invalid),
        "truncated_games": int(sum(int(g.get("truncated", 0) or 0) for g in games)),
        "illegal_actions": int(sum(int(g.get("illegal", 0) or 0) for g in games)),
        "decisions": int(decisions),
        "priv_decisions": int(priv_decisions),
        "priv_games_with_log": int(sum(1 for g in valid_games if g.get("priv"))),
        "priv_games_expected": int(len(priv_set)),
        "mean_rank": (float(ranks.mean()) if ranks.size else None),
        "rank_histogram": ([int(x) for x in np.bincount(ranks.astype(int), minlength=9)[1:9]]
                           if ranks.size else None),
        "turns_per_game_p50": (float(np.median([g["decisions"] for g in valid_games]))
                               if valid_games else None),
        "human_board": hb,
        "frozen_decisions": int(sum(int(g.get("frozen_decisions", 0) or 0) for g in games)),
        "frozen_decisions_first_game_per_worker": [
            int((json.load(open(os.path.join(a.out, s + ".json"), encoding="utf-8")).get("games") or [{}])[0].get("frozen_decisions", 0) or 0)
            if os.path.isfile(os.path.join(a.out, s + ".json")) else None for s in shards],
        "frozen_note": (
            "as_trained：冻结席按基线的实际行为复刻——(1) 策略经共享的 learner 叶服务前向（权重是 learner 的）；"
            "(2) 策略对象不 reset、game_id 恒为 0，回合计数跨局累加，超过 max_actions_per_turn 后每个决策都被"
            "强制 EndTurn（不买牌）。每个 worker 只有最初几局是正常打法，之后是 2 席空壳。"
            if a.frozen_mode == "as_trained" else
            "intended：冻结席用自己的权重前向（eval_fn=None），每局 reset 并设 game_id；即「2 席冻结网络」的设计本意。"),
        "shards": [s for s in shards],
        "elapsed_s": round(time.time() - t0, 1),
        "errors": errors,
        "failed_workers": int(failed),
        "errors_note": ("有分片失败时请看对应 shard_XX.json 里的 traceback" if errors else ""),
    }
    with open(os.path.join(a.out, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(out_manifest, f, ensure_ascii=False, indent=1)
    ok = (not errors and not failed and invalid == 0 and len(valid_games) == a.games)
    print(f"[priv-log] done games={len(valid_games)}/{a.games} decisions={decisions} "
          f"priv_decisions={priv_decisions} invalid={invalid} mean_rank="
          f"{out_manifest['mean_rank'] if out_manifest['mean_rank'] is None else round(out_manifest['mean_rank'], 4)} "
          f"errors={len(errors)} failed_workers={failed} {time.time() - t0:.0f}s -> {a.out}",
          flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
