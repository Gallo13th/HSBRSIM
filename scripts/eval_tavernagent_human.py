#!/usr/bin/env python3
"""Evaluate TavernAgent v0.3 on the B15 human-board cap panel.

TavernAgent's released policy has a compact action space; the shim supplies the
`agent_state` fields it expects from hsbg_engine views.  Seat 0 is TavernAgent,
other seats are engine bots with optional human-board injection.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TA = os.path.join(ROOT, "_incoming", "tavernagent")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, TA)

from hsbg.az.train.policies import Decision, Policy  # noqa: E402
from hsbg.az.train.human_board_pool import load_pool  # noqa: E402
from quality_monitor import _play  # noqa: E402
import tavernagent_inference as TI  # noqa: E402

# TavernAgent v0.3 was trained with one extra opponent feature column.
# The current engine view has 9; append a zero placeholder for compatibility.
for _cols in TI.GROUPS[5][1]:
    if len(_cols) == 9:
        _cols.append(TI.NUMERIC - 1)
if len(TI.GLOBAL_COLUMNS) == 94:
    TI.GLOBAL_COLUMNS.append(TI.NUMERIC - 1)


class _Proxy:
    def __init__(self, raw):
        self._raw = raw

    def __getattr__(self, name):
        return getattr(self._raw, name)

    def agent_state(self, seat: int) -> str:
        v = json.loads(self._raw.view(int(seat)))
        me = v.get("me") or {}
        mask = np.frombuffer(self._raw.legal_mask(int(seat)), dtype=np.uint8).astype(bool)
        mag = mask[126:196].reshape(10, 7)
        stats = me.get("stats") or {}
        keys = ("undead_atk", "undead_hp", "beetle_atk", "beetle_hp",
                "elem_give_atk", "elem_give_hp", "eternal_knight_deaths",
                "tavern_elemental_atk", "tavern_elemental_hp", "lobster_bonus")
        sv = [float(stats.get(k, 0) or 0) for k in keys]
        shop = me.get("shop") or []
        shc = []
        for item in shop[:8]:
            it = (item or {}).get("item") if isinstance(item, dict) else None
            it = it if isinstance(it, dict) else (item if isinstance(item, dict) else {})
            shc.append(bool(it.get("health_cost") or it.get("cost_health")))
        shc += [False] * (8 - len(shc))
        return json.dumps({
            "magnetize": mag.astype(int).tolist(),
            "gold": int(me.get("gold") or 0),
            "reward": None, "powers": [], "trinkets": [],
            "stats": sv, "protected": False,
            "shop_health_cost": shc,
            "shop_all_frozen": bool(me.get("frozen") or False),
        })


class TavernAgentPolicy(Policy):
    name = "tavernagent_v03"
    supports_pi = False

    def __init__(self, ckpt: str):
        self.pol = TI.Policy(ckpt)
        self.history = TI.History()
        self._last = None

    def reset(self) -> None:
        self.history = TI.History()
        self._last = None

    def decide(self, game, seat: int = 0) -> Decision:  # noqa: ANN001
        if int(seat) != 0:
            return Decision(int(game.bot_action(int(seat))), None, {"policy": "bot"})
        turn = int(game.turn)
        if turn == 0:
            mask = np.frombuffer(game.legal_mask(0), dtype=np.uint8).astype(bool)
            choices = [a for a in range(TI.A_CHOOSE_E, TI.A_CHOOSE_E + TI.N_CHOICE)
                       if mask[a]]
            a = choices[0] if choices else int(np.flatnonzero(mask)[0])
            self._last = (turn, a)
            return Decision(int(a), None, {"policy": self.name})
        proxy = _Proxy(game)
        x, c, mask, st = TI.observe(proxy, 0, self.history)
        if x.size < TI.N_FEATURES:
            x = np.pad(x, (0, TI.N_FEATURES - x.size))
        a = int(self.pol.act(x, c, mask))
        self._last = (turn, a)
        if a == TI.A_FREEZE:
            if not st.get("shop_all_frozen"):
                return Decision(int(TI.A_FREEZE), None, {"policy": self.name})
            return Decision(int(TI.A_END), None, {"policy": self.name})
        eng = int(TI.engine_action(a, st["magnetize"]))
        return Decision(eng, None, {"policy": self.name, "compact": a})

    def note_execution(self, action: int, *, seat: int = 0, turn: int = 0,
                       accepted: bool = True, game=None) -> None:  # noqa: ANN001
        if self._last is not None:
            self.history.turn, self.history.action = self._last


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--checkpoint", required=True)
    ap.add_argument("--games", type=int, default=96)
    ap.add_argument("--seed-base", type=int, default=520000)
    ap.add_argument("--out", required=True)
    ap.add_argument("--human-boards", default="data/real_library/library_real_quasi_full.jsonl")
    ap.add_argument("--human-board-p", type=float, default=0.9)
    ap.add_argument("--human-board-seats", type=int, default=5)
    ap.add_argument("--human-board-sample", default="p75")
    ap.add_argument("--human-board-fidelity", default="full")
    ap.add_argument("--max-steps", type=int, default=5000)
    args = ap.parse_args()
    pol = TavernAgentPolicy(args.checkpoint)
    pool = load_pool(args.human_boards, sample=args.human_board_sample)
    cfg = {"human_board_pool": pool, "human_board_p": float(args.human_board_p),
           "human_board_seats": int(args.human_board_seats),
           "human_board_sample": str(args.human_board_sample),
           "human_board_set_tier": True,
           "human_board_fidelity": str(args.human_board_fidelity),
           "human_board_fast_inject": True, "max_steps": int(args.max_steps)}
    rows = []
    t0 = time.time()
    for g in range(int(args.games)):
        r = _play(int(args.seed_base) + g, pol, cfg)
        if r:
            rows.append(r)
        if (g + 1) % 16 == 0:
            print(f"[ta] games={g+1}/{args.games} elapsed={time.time()-t0:.0f}s", flush=True)
    placements = [int(r["placement"]) for r in rows]
    out = {"checkpoint": args.checkpoint, "policy": "tavernagent_v03",
           "games": len(rows), "seed_base": int(args.seed_base),
           "placements": placements,
           "mean_rank": round(float(np.mean(placements)), 4) if placements else None,
           "top4": round(float(np.mean([p <= 4 for p in placements])), 4) if placements else None,
           "win": round(float(np.mean([p == 1 for p in placements])), 4) if placements else None,
           "elapsed_s": round(time.time() - t0, 1)}
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    json.dump(out, open(args.out, "w"), ensure_ascii=False, indent=2)
    print(json.dumps(out, ensure_ascii=False)[:500], flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
