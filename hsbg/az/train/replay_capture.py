"""真实 replay capture：在**当前引擎**上按 pre/apply/post 三步落盘。

设计 §4.1/§6：历史 review/obs 不能补造购买轨迹；要得到可验证 replay，必须在
``game.step()`` 前保存 pre-state，step 后记录 accepted/post_state_hash/资源变化。
本模块只做 capture，不做训练，也不信任自报 clean：

- 每个 step 都带 ``state_json``（验证端专用；actor 不读全局隐藏状态）；
- **pre** 的 features/cards/mask/shop 全部来自同一时刻的原始观测（``game.observe``），
  购买解释只用 pre shop；post 的可见信息单独存 ``pre_visible``/``post_visible``，
  不再用 post 的 shop 解释 pre 动作（B4）；
- ``accepted``/``executed`` 由调用方在 ``game.step()`` 成功返回后写入，必须是 bool；
- ``clean_verified`` 永远写 False；只有 ``b15_build_comp_replay`` 的引擎验证器
  能把它升级成 True（B4/B5）；
- 默认关闭（``capture_dir`` 为空时完全不构造/不写文件，逐位等价旧路径）。
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Any, Dict, List, Mapping, Optional

import numpy as np

from hsbg.env.obs_std import (
    GLOBAL_FIELD_INDEX,
    GLOBAL_FIELD_SCALE,
    ITEM_COST,
    ITEM_F,
    ITEM_PRESENT,
    MINION_F,
    MINION_PRESENT,
    N_BOARD,
    N_HAND,
    N_SHOP,
    SLICE_BOARD,
    SLICE_CARD_BOARD,
    SLICE_CARD_HAND,
    SLICE_CARD_SHOP,
    SLICE_HAND,
    SLICE_SHOP,
)

__all__ = ["ReplayCapture", "state_hash"]


def state_hash(state: str) -> str:
    return hashlib.sha256(str(state).encode("utf-8")).hexdigest()


def _raw(features: np.ndarray, name: str) -> Optional[float]:
    try:
        i = int(GLOBAL_FIELD_INDEX[name])
        v = float(features[i]) * float(GLOBAL_FIELD_SCALE.get(name, 1.0) or 1.0)
        return v if np.isfinite(v) else None
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def _codes(cards: np.ndarray, features: np.ndarray, *, card_start: int,
           float_start: int, n: int, stride: int) -> List[int]:
    """按 present 位取卡牌 code；slots 不压缩，空槽省略但保留原始 cost 位置。"""
    out: List[int] = []
    for i in range(int(n)):
        off = int(float_start) + i * int(stride)
        if off + int(MINION_PRESENT) >= features.size:
            break
        if float(features[off + int(MINION_PRESENT)]) <= 0.0:
            continue
        ci = int(card_start) + i
        if 0 <= ci < cards.size:
            code = int(cards[ci])
            if code > 0:
                out.append(code)
    return out


class ReplayCapture:
    """按 (game_id, seat) 缓冲一条 episode 的逐步 replay。"""

    def __init__(self, out_dir: str, *, run_id: str = "capture",
                 split: str = "train", build_number: str = "",
                 rules_hash: str = "", ban_ids: Optional[List[str]] = None,
                 save_state_json: bool = True) -> None:
        self.out_dir = os.path.abspath(out_dir)
        self.run_id = str(run_id)
        self.split = str(split or "train")
        self.build_number = str(build_number)
        self.rules_hash = str(rules_hash)
        self.catalog_hash = ""
        self.layout_hash = ""
        try:
            from .version_lock import (catalog_hash as _cat_hash,
                                       layout_hash as _layout_hash)  # noqa: PLC0415
            self.catalog_hash = str(_cat_hash() or "")
            self.layout_hash = str(_layout_hash() or "")
        except Exception:  # noqa: BLE001
            self.catalog_hash = ""
        if not self.rules_hash:
            try:
                from .version_lock import rules_hash as _rules_hash  # noqa: PLC0415
                self.rules_hash = str(_rules_hash() or "")
            except Exception:  # noqa: BLE001
                pass
        self.ban_ids = [str(x) for x in (ban_ids or [])]
        self.save_state_json = bool(save_state_json)
        self._episodes: Dict[tuple, Dict[str, Any]] = {}
        self._pending: Dict[tuple, Dict[str, Any]] = {}
        self.n_steps = 0
        self.n_episodes = 0
        self.n_written_bytes = 0
        #: 诊断：未 finalize / 动作不匹配等（不静默丢局）
        self.n_finalize_missing = 0
        self.n_action_mismatch = 0
        #: 引擎结构化事件是否可用（当前 PyO3 未暴露 take_events -> False）
        self.events_hook = False
        os.makedirs(self.out_dir, exist_ok=True)
        self.path = os.path.join(self.out_dir, "captures.jsonl")

    @staticmethod
    def _key(game_id: Any, seat: Any) -> tuple:
        try:
            return (int(game_id), int(seat or 0))
        except (TypeError, ValueError):
            return (id(game_id), int(seat or 0))

    @staticmethod
    def _visible_from_obs(features: Any, cards: Any) -> Dict[str, Any]:
        """pre 可见信息全部来自**同一时刻原始观测**（不是 post player_json）。"""
        f = np.asarray(features, dtype=np.float32).reshape(-1)
        c = np.asarray(cards).reshape(-1).astype(np.int64)
        out: Dict[str, Any] = {}
        out["board"] = _codes(c, f, card_start=int(SLICE_CARD_BOARD.start),
                              float_start=int(SLICE_BOARD.start),
                              n=int(N_BOARD), stride=int(MINION_F))
        out["hand"] = _codes(c, f, card_start=int(SLICE_CARD_HAND.start),
                             float_start=int(SLICE_HAND.start),
                             n=int(N_HAND), stride=int(ITEM_F))
        shop: List[int] = []
        costs: List[Optional[float]] = []
        for i in range(int(N_SHOP)):
            off = int(SLICE_SHOP.start) + i * int(ITEM_F)
            if off + int(ITEM_PRESENT) >= f.size:
                break
            if float(f[off + int(ITEM_PRESENT)]) <= 0.0:
                continue
            ci = int(SLICE_CARD_SHOP.start) + i
            code = int(c[ci]) if 0 <= ci < c.size else 0
            if code <= 0:
                continue
            shop.append(code)
            cv = float(f[off + int(ITEM_COST)])
            costs.append(cv if np.isfinite(cv) and cv >= 0.0 else None)
        out["shop"] = shop
        out["shop_cost"] = costs
        for k in ("health", "gold", "tier", "turn"):
            v = _raw(f, k)
            if v is not None:
                out[k] = v
        return out

    @staticmethod
    def _visible_from_game(game: Any, seat: int) -> Dict[str, Any]:
        """post 资源/盘面（最终仍以引擎 player_json 的己方可见字段为准）。"""
        out: Dict[str, Any] = {}
        try:
            pj = json.loads(game.player_json(int(seat)))
        except Exception:  # noqa: BLE001
            pj = {}
        for k in ("health", "gold", "tier"):
            if k in pj:
                out[k] = pj.get(k)
        for field in ("board", "hand", "shop"):
            vals = pj.get(field) or []
            codes: List[int] = []
            costs: List[Optional[float]] = []
            for x in vals:
                if not isinstance(x, Mapping):
                    continue
                try:
                    code = int(x.get("card") or 0) + 1
                except (TypeError, ValueError):
                    code = 0
                if code <= 0:
                    continue
                codes.append(code)
                if field == "shop":
                    try:
                        cost = float(x.get("cost"))
                        costs.append(cost if np.isfinite(cost) and cost >= 0 else None)
                    except (TypeError, ValueError):
                        costs.append(None)
            out[field] = codes
            if field == "shop":
                out["shop_cost"] = costs
        return out

    def pre_step(self, game: Any, seat: int, *, features: Any, cards: Any,
                 mask: Any, action: int, turn: Optional[int] = None,
                 game_id: Any = None) -> None:
        """在 ``game.step()`` 之前保存 pre-state 与将要执行的 action。"""
        gid_raw = (game_id if game_id is not None
                   else getattr(game, "seed", id(game)))
        key = self._key(gid_raw, seat)
        try:
            state = game.state_json()
        except Exception:  # noqa: BLE001
            state = ""
        try:
            gid = int(gid_raw)
        except (TypeError, ValueError):
            gid = int(id(game))
        ep = self._episodes.get(key)
        if ep is None:
            ep = {
                "schema": "hsbg.comp_replay.v1",
                "episode_id": f"{self.run_id}:{gid}:{seat}:{int(time.time() * 1000)}",
                "run_id": self.run_id,
                "original_game_id": str(gid),
                "group_id": f"{self.run_id}:{gid}",
                "worker": int(getattr(game, "worker", 0) or 0),
                "seat": int(seat),
                "seed": int(gid),
                "split": self.split,
                "quality_level": "executed_verified",
                # clean 必须由引擎验证器决定；capture 自报 False
                "clean_verified": False,
                "learner_owned": True,
                "card_encoding": "spec_code",
                "build_number": self.build_number,
                "source": {
                    "path": os.path.abspath(self.path),
                    "sha256": "",
                    "row": 0,
                    "extractor_version": "replay_capture/v2",
                    "build_number": self.build_number,
                    "rules_hash": self.rules_hash,
                    "catalog_hash": self.catalog_hash,
                    "layout_hash": self.layout_hash,
                    "ban_ids": list(self.ban_ids),
                    "original_split": self.split,
                    "verified_by": "",
                    "reconstruction_status": "captured_unverified",
                },
                "steps": [],
            }
            self._episodes[key] = ep
        f = np.asarray(features, dtype=np.float32).reshape(-1)
        c = np.asarray(cards).reshape(-1)
        self._pending[key] = {
            "turn": int(turn if turn is not None else getattr(game, "turn", 0) or 0),
            "state": state,
            "pre_hash": state_hash(state) if state else None,
            "features": f.tolist(),
            "cards": c.astype(np.int64).tolist(),
            "mask": np.asarray(mask, dtype=bool).reshape(-1).tolist(),
            "action": int(action),
            # pre 可见信息全部来自 pre 观测（B4：shop/slot/cost 必须对应 pre）
            "visible": self._visible_from_obs(f, c),
        }

    def post_step(self, game: Any, seat: int, action: int, *,
                  accepted: bool = True, game_id: Any = None) -> None:
        """``game.step()`` 返回后写 post hash / 资源变化 / accepted（bool）。"""
        gid_raw = (game_id if game_id is not None
                   else getattr(game, "seed", id(game)))
        key = self._key(gid_raw, seat)
        pre = self._pending.pop(key, None)
        if pre is None:
            self.n_finalize_missing += 1
            return
        if int(action) != int(pre["action"]):
            # 记录的动作与实际执行不一致：真实 accepted=False，不静默改成 True
            self.n_action_mismatch += 1
            accepted = False
        try:
            post = game.state_json()
        except Exception:  # noqa: BLE001
            post = ""
        vis_before = pre.get("visible") or {}
        vis_after = self._visible_from_game(game, seat)
        _events = self._take_events(game)
        gb = vis_before.get("gold")
        ga = vis_after.get("gold")
        a = int(action)
        cost: Optional[float] = None
        try:
            if a == 3 or (8 <= a < 16):
                # Upgrade/Buy 的实际扣金由引擎结算；cost 只做守恒交叉验证
                if gb is not None and ga is not None:
                    cost = float(gb) - float(ga)
        except (TypeError, ValueError):
            cost = None
        step = {
            "schema": "hsbg.comp_replay.step.v1",
            "step_id": len(self._episodes[key]["steps"]),
            "turn": int(pre.get("turn", 0) or 0),
            "phase": str(getattr(game, "phase", "") or ""),
            "features": pre["features"],
            "cards": pre["cards"],
            "mask": pre["mask"],
            "action": a,
            "executed": True,
            "accepted": bool(accepted is True),
            "origin": "raw",
            "state_json": pre["state"] if self.save_state_json else None,
            "pre_state_hash": pre.get("pre_hash"),
            "post_state_hash": state_hash(post) if post else None,
            "gold_before": gb,
            "gold_after": ga,
            "gold": ga,
            "cost": cost,
            "health": vis_after.get("health"),
            "tier": vis_after.get("tier"),
            # 保留 pre 可见信息（购买解释用），post 信息单独字段
            "visible": dict(vis_before),
            "pre_visible": dict(vis_before),
            "post_visible": dict(vis_after),
            "visible_post": dict(vis_after),
        }
        if _events is not None:
            # 只有引擎结构化事件才算证据（builder 只接受 source=engine 的 payoff）
            step["events"] = _events
            step["events_source"] = "engine"
        self._episodes[key]["steps"].append(step)
        self.n_steps += 1

    def _take_events(self, game: Any) -> Optional[List[Dict[str, Any]]]:
        """读取引擎自上次调用以来的结构化事件；当前 PyO3 **未暴露**该接口。

        需要的 hook（B5）：``hsbg_engine.Game.take_events() -> list[dict]``，每项至少
        ``{"kind": "Bought|Discovered|DeathrattleTriggered|BattlecryTriggered|...",
        "side": int, "card": int, "eid": int}``。capture 把它原样写进 step.events，
        builder 只认 ``source="engine"`` 且绑定目标卡/comp 的 payoff 事件。当前引擎
        没有该接口时返回 ``None``（不伪造），因此 strict_success 只能为 0。
        """
        for name in ("take_events", "drain_events"):
            fn = getattr(game, name, None)
            if not callable(fn):
                continue
            try:
                raw = fn()
            except Exception:  # noqa: BLE001 - 事件不可得就不写，不能补造
                return None
            out: List[Dict[str, Any]] = []
            for ev in raw or []:
                if isinstance(ev, Mapping):
                    item = {str(k): v for k, v in ev.items()}
                else:
                    item = {"kind": str(ev)}
                item.setdefault("source", "engine")
                out.append(item)
            self.events_hook = True
            return out
        return None

    def meta(self, *, requested_games: Optional[int] = None) -> Dict[str, Any]:
        """capture 完整性诊断；调用方据此 fail-closed（requested != episodes 即失败）。"""
        out: Dict[str, Any] = {
            "path": os.path.abspath(self.path),
            "n_episodes": int(self.n_episodes),
            "n_steps": int(self.n_steps),
            "n_written_bytes": int(self.n_written_bytes),
            "n_finalize_missing": int(self.n_finalize_missing),
            "n_action_mismatch": int(self.n_action_mismatch),
            "events_hook": bool(self.events_hook),
        }
        if requested_games is not None:
            out["requested_games"] = int(requested_games)
            out["complete"] = bool(
                int(self.n_episodes) == int(requested_games)
                and int(self.n_finalize_missing) == 0)
        return out

    def finalize(self, game: Any, seat: int, *, rank: int = 0,
                 terminated: bool = True, truncated: bool = False,
                 game_id: Any = None) -> Optional[str]:
        """结束一条 episode：补终局字段并 append JSONL；返回 episode_id。"""
        gid_raw = (game_id if game_id is not None
                   else getattr(game, "seed", id(game)))
        key = self._key(gid_raw, seat)
        ep = self._episodes.pop(key, None)
        self._pending.pop(key, None)
        if not ep or not ep.get("steps"):
            self.n_finalize_missing += 1
            return None
        ep["end_turn"] = int(max((int(s.get("turn", 0) or 0)
                                  for s in ep["steps"]), default=0))
        ep["start_turn"] = int(min((int(s.get("turn", 0) or 0)
                                    for s in ep["steps"]), default=0))
        ep["terminated"] = bool(terminated)
        ep["truncated"] = bool(truncated)
        ep["rank"] = int(rank or 0)
        # 真实局长度：决策 span 必须覆盖 1..15（缺步的 capture 由 builder 判 invalid）
        ep["n_steps"] = int(len(ep["steps"]))
        # 局末真实 state：learner 最后一步之后 bot/战斗仍会推进，最后 post 未必终局；
        # 终局只能由 finalize 时刻的引擎 state 证明（B4）。
        try:
            fin_state = game.state_json()
        except Exception:  # noqa: BLE001
            fin_state = ""
        ep["final_state_json"] = fin_state if (fin_state and self.save_state_json) else None
        ep["final_state_hash"] = state_hash(fin_state) if fin_state else None
        ep["final_game_over"] = bool(game.is_over()) if hasattr(game, "is_over") else None
        # 全大厅动作级别重放尚未采集（只采 learner 决策）；不能自称 trajectory_replayable
        ep["hall_actions_recorded"] = False
        ep["hall_chain_complete"] = False
        line = json.dumps(ep, ensure_ascii=False, sort_keys=True) + "\n"
        # 多进程 worker 共用同一 capture 文件：整行必须独占写，否则 13MB 级
        # JSONL 会交错损坏（B4：320 局应≈320 条可解析 episode）。
        with open(self.path, "a", encoding="utf-8") as fh:
            try:
                import fcntl  # noqa: PLC0415
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                fh.write(line)
                fh.flush()
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except ImportError:  # pragma: no cover - 非 POSIX
                fh.write(line)
        self.n_episodes += 1
        self.n_written_bytes += len(line.encode("utf-8"))
        return str(ep.get("episode_id", ""))
