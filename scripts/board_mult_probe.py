#!/usr/bin/env python3
"""what-if 探针：如果 learner 的战团每个回合都是自然强度的 k 倍，它对人类强度的对手能打到什么名次。

回答两件事：战团强度（Σ攻+血）到底换不换得来名次；要多少倍才能把名次推到与人类中位对手打平。
结果与读法见 ``docs/DECISIONS.md`` D-20261124-15（2026-11-25：对人类中位的对手，×1.5 时名次 4.60 ≈ 打平）。

做法：对手与修正口径的 7 席阶梯逐项相同（evaluation split 的 p75 盘面、p=0.9、full、ban 饰品、每局重播种、
注入前清掉待定选择）。learner 每个回合按下 EndTurn 之前，把战团上每个随从重设成「自然属性 × k」：
按 eid 记账，新上场的随从按当前属性 × k，已经在场的随从先把这个回合里自然长出来的增量加到自然属性上，
再整体乘 k；通过 state_json → 改 → from_json 写回（精确存取）。「自然属性」是在 k=1 的世界里它自己会有的属性，
所以这个探针量的是「同一个策略、战团更强」的下限——策略看到的观测也跟着变了，不是「策略学会了买更好的随从」。

注意只放大新上场随从的基础属性是不够的（第一版就这样做错了）：learner 的强度大部分来自后来的法术和增益，
那些增量不会被放大，名义上的 ×3 实际只有约 1.4 倍。输出里的 ``realized_mult_p50`` 是实现倍数的核对。

用法（每个点建议 4 个进程、每个 320 局，seed 不重叠，便于同 seed 配对）::

  PYTHONPATH=rust/python:. HSBRSIM_BAN_TRINKETS=BG36_MagicItem_414 \
  python scripts/board_mult_probe.py runs/x/model.pt 1.5 1.0 320 520000 cuda:0 [rows.json]

参数：``<ckpt> <k> <level> <games> <seed_base> <device> [rows.json]``。``level`` 是对手相对人类中位强度的倍数。
输出一行 ``RESULT {json}``；给了 ``rows.json`` 时另存逐局名次（配对用）。
"""
import json
import os
import random
import statistics as S
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.chdir(ROOT)
os.environ.pop("HSBRSIM_COMP_PLAN_ONLY", None)
os.environ.setdefault("HSBRSIM_BAN_TRINKETS", "BG36_MagicItem_414")

import hsbg_engine as E  # noqa: E402
from hsbg.env.action_space_std import A_END  # noqa: E402
from hsbg.az.train.common import mask_from_bytes  # noqa: E402
from hsbg.az.train.game_rules import game_config_json  # noqa: E402
from hsbg.az.train.human_board_pool import HumanBoardStats, inject_turn, load_pool  # noqa: E402
from hsbg.az.train.learner_strength import load_table  # noqa: E402
from hsbg.az.train.model import load_checkpoint  # noqa: E402
from hsbg.az.train.ppo import CollectConfig, PPOEvaluator, PPOSelfPlayPolicy  # noqa: E402

CK, MULT, LEVEL, NGAMES, SEED, DEV = (sys.argv[1], float(sys.argv[2]), float(sys.argv[3]), int(sys.argv[4]),
                                      int(sys.argv[5]), sys.argv[6])
OUT_ROWS = sys.argv[7] if len(sys.argv) > 7 else ""
FLOOR = 5.0
pool = load_pool("data/real_library/library_real_quasi_full.jsonl", sample="p75", splits=("evaluation",))
human, _ = load_table("data/human_reference_p50.json")
targets = {t: max(FLOOR, 1.0 * v) * LEVEL for t, v in human.items()}
model, meta = load_checkpoint(CK, device=DEV)
ev = PPOEvaluator(model, device=DEV, norm_mean=meta.get("norm_mean"), norm_std=meta.get("norm_std"))
cfg = CollectConfig(games=1, seed=SEED, opponent="bot", behavior="net", max_steps=20000, move_guard=False)
policy = PPOSelfPlayPolicy(model, device=DEV, config=cfg, eval_fn=ev, seed=SEED, move_model=False)


def scale_board(g, applied):
    """seat 0 战团上每个随从放大到「自然属性的 MULT 倍」（按 eid 记账）。返回 (新对局或 None, 放大前强度, 放大后强度)。

    每个回合末都做：新上场的随从按当前属性 × MULT；已经在场的随从，先把这个回合里自然长出来的增量
    （当前属性 − 上次放大后的属性）加到「自然属性」上，再把整体重设成 自然属性 × MULT。
    也就是不管后来被加了多少增益，回合末（进战斗时）都是自然属性的 MULT 倍。
    """
    st = json.loads(g.state_json())
    board = st["players"][0].get("board") or []
    if not board:
        return None, 0, 0
    before = sum(int(m["atk"]) + int(m["hp"]) for m in board)
    changed = False
    for m in board:
        eid = int(m["eid"])
        atk, hp = int(m["atk"]), int(m["hp"])
        if eid in applied:
            (la, lh, mu), nat = applied[eid], applied[eid + 0.5]
        else:
            la, lh, mu, nat = atk, hp, 1.0, (float(atk), float(hp))
        nat = (nat[0] + (atk - la), nat[1] + (hp - lh))
        new_a, new_h = int(round(nat[0] * MULT)), int(round(nat[1] * MULT))
        applied[eid] = (new_a, new_h, MULT)
        applied[eid + 0.5] = nat
        if (new_a, new_h) != (atk, hp):
            f = 1.0
            m["atk"], m["hp"] = new_a, new_h
            m["max_hp"] = int(round(int(m.get("max_hp") or hp) * (new_h / hp) if hp else new_h))
            changed = True
    if not changed:
        return None, before, before
    after = sum(int(m["atk"]) + int(m["hp"]) for m in board)
    return E.Game.from_json(json.dumps(st)), before, after


place, surv12, str12, str10, wins, maxstr, realized = [], [], [], [], 0, [], {}
for gi in range(NGAMES):
    seed = SEED + gi
    g = E.Game(seed=int(seed), config_json=game_config_json())
    policy.reset()
    policy.reseed(int(seed) * 1000003 + 5)
    hb_rng = random.Random(int(seed) * 1000003 + 17)
    applied = {}
    last_turn, seen10, seen12, mx, s10, s12 = -1, False, False, 0, 0, 0
    steps = 0
    while not g.is_over() and steps < 20000:
        turn_now = int(g.turn)
        if turn_now != last_turn:
            last_turn = turn_now
            if turn_now >= 1:
                inject_turn(g, pool, turn_now, seats_count=7, p=0.9, rng=hb_rng, learner_seat=0,
                            stats=HumanBoardStats(fidelity="full"), set_tier=True, fidelity="full", fast_inject=False,
                            strength_table=targets, resolve_pending=3)
            pj = json.loads(g.player_json(0))
            if int(pj.get("health") or 0) > 0:
                b = pj.get("board") or []
                s = sum(int(m["atk"]) + int(m["hp"]) for m in b)
                mx = max(mx, s)
                nat = sum(applied.get(int(m["eid"]) + 0.5, (0.0, 0.0))[0] + applied.get(int(m["eid"]) + 0.5, (0.0, 0.0))[1] for m in b)
                if nat > 0 and MULT != 1.0 and int(turn_now) in (10, 12):
                    realized.setdefault(int(turn_now), []).append(s / nat)
                if turn_now == 10:
                    seen10, s10 = True, s
                if turn_now == 12:
                    seen12, s12 = True, s
        if not g.needs_action(0):
            for p in range(1, 8):
                if g.needs_action(p):
                    g.bot_play(p)
                    steps += 1
                    break
            continue
        mask = mask_from_bytes(g.legal_mask(0))
        dec = policy.decide(g, 0)
        a = int(dec.action)
        if not (0 <= a < mask.size and bool(mask[a])):
            a = int(max((i for i in range(mask.size) if mask[i]), default=0))
        if a == A_END and MULT != 1.0:
            g2, _b, _a = scale_board(g, applied)
            if g2 is not None:
                g = g2
        g.step(0, a)
        steps += 1
    if g.is_over():
        pl = int(g.placements()[0])
        place.append(pl)
        wins += int(pl == 1)
        surv12.append(int(seen12))
        if seen12:
            str12.append(s12)
        if seen10:
            str10.append(s10)
        maxstr.append(mx)

out = {"k": MULT, "level": LEVEL, "games": len(place), "mean_rank": S.mean(place),
       "se_rank": S.stdev(place) / len(place) ** 0.5 if len(place) > 1 else 0.0,
       "top4": sum(1 for p in place if p <= 4) / len(place), "win": wins / len(place),
       "survive12": S.mean(surv12),
       "str10_p50": S.median(str10) if str10 else None, "str12_p50": S.median(str12) if str12 else None,
       "max_strength_p50": S.median(maxstr), "seed_base": SEED,
       "realized_mult_p50": {str(t): S.median(v) for t, v in sorted(realized.items())}}
if OUT_ROWS:
    with open(OUT_ROWS, "w", encoding="utf-8") as f:
        json.dump({"placements": place, "seeds": [SEED + i for i in range(len(place))]}, f)
print("RESULT " + json.dumps(out))
