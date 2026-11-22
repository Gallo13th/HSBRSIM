#!/usr/bin/env python3
"""Build a compact human state-action BC JSONL from the 52-game 12000 replays.

Uses timeline phase snapshots + operation_start patches to recover, for each
operation, the visible local board / hand / shop, gold, tier, health and the
human action.  Output matches the fields consumed by hsbg.az.train.bc_aux.
"""
from __future__ import annotations

import argparse
import glob
import gzip
import json
import os
import zipfile
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _merge_entities(dst: dict, add: dict) -> None:
    if isinstance(add, dict):
        for k, v in add.items():
            if isinstance(v, dict) and isinstance(dst.get(k), dict):
                dst[k].update(v)
            else:
                dst[k] = v


def _apply_patch(state: dict, patch: list) -> None:
    for p in patch or []:
        path = str(p.get("path") or "")
        val = p.get("value")
        op = p.get("op")
        if path == "/entities" and op in ("replace", "add"):
            _merge_entities(state.setdefault("entities", {}), val or {})
        elif path.startswith("/entities/"):
            eid = path.split("/", 2)[2]
            if op == "remove":
                state.get("entities", {}).pop(eid, None)
            else:
                cur = state.setdefault("entities", {}).setdefault(eid, {})
                if isinstance(val, dict):
                    cur.update(val)
                else:
                    state["entities"][eid] = val
        elif path in ("/context", "/gold") and op in ("replace", "add"):
            if isinstance(val, dict) and isinstance(state.get(path), dict):
                state[path].update(val)
            else:
                state[path] = val
        elif path.startswith("/") and "/" not in path[1:]:
            state[path[1:]] = val


def _ent_card(e: dict) -> str:
    return str(e.get("card_id") or "")


def _zone(e: dict) -> str:
    return str((e.get("tags") or {}).get("ZONE") or "")


def _ctrl(e: dict) -> int | None:
    try:
        return int((e.get("tags") or {}).get("CONTROLLER"))
    except Exception:
        return None


def _pos(e: dict) -> int:
    try:
        return int((e.get("tags") or {}).get("ZONE_POSITION") or 0)
    except Exception:
        return 0


def _kind(e: dict) -> str:
    return str(e.get("kind") or "")


def _minion_card(e: dict) -> bool:
    return _kind(e) == "MINION" or _kind(e) == "BATTLEGROUND_SPELL" or _kind(e) == "SPELL"


def _cards_from_ids(entities: dict, ids, cap: int) -> tuple[list[str], list[int]]:
    rows = []
    for eid in ids or []:
        e = entities.get(str(eid))
        if not isinstance(e, dict) or not _minion_card(e):
            continue
        cid = _ent_card(e)
        if cid:
            rows.append((_pos(e), cid))
    rows.sort(key=lambda x: (x[0], x[1]))
    cards = [c for _, c in rows[:cap]]
    return cards, list(range(len(cards)))


def _cards_for(entities: dict, ctrl: int, zone: str, cap: int) -> tuple[list[str], list[int]]:
    rows = []
    for e in entities.values():
        if _ctrl(e) != int(ctrl) or _zone(e) != zone or not _minion_card(e):
            continue
        cid = _ent_card(e)
        if cid:
            rows.append((_pos(e), cid))
    rows.sort(key=lambda x: (x[0], x[1]))
    cards = [c for _, c in rows[:cap]]
    return cards, list(range(len(cards)))


def _hero_and_stats(entities: dict, local: int, state: dict) -> tuple[str, int, int, int]:
    hero = ""
    tier = 1
    health = 30
    armor = 0
    heroes = state.get("heroes") or {}
    h = heroes.get("friendly") if isinstance(heroes, dict) else None
    if isinstance(h, dict):
        hero = str(h.get("card_id") or "")
        try:
            health = int(h.get("health") or 30)
            armor = int(h.get("armor") or 0)
        except Exception:
            pass
    if not hero:
        for e in entities.values():
            if _ctrl(e) != int(local):
                continue
            tags = e.get("tags") or {}
            if _kind(e) == "HERO":
                hero = _ent_card(e)
                try:
                    health = int(tags.get("HEALTH") or 30)
                    armor = int(tags.get("ARMOR") or 0)
                except Exception:
                    pass
                break
    g = state.get("gold") or {}
    if isinstance(g, dict):
        try:
            at = g.get("tags") or {}
            tier = int(at.get("PLAYER_TECH_LEVEL") or g.get("tier") or 1)
        except Exception:
            pass
    return hero, tier, health, armor


def _action(op: dict) -> tuple[str, int, str] | None:
    a = str(op.get("action") or "")
    src = op.get("source") or {}
    sub = op.get("subject") or {}
    tgt = op.get("target") or {}
    try:
        spos = int(src.get("position") or 0)
    except Exception:
        spos = 0
    try:
        tpos = int(tgt.get("position") or 0)
    except Exception:
        tpos = 0
    if a == "buy":
        cid = str(sub.get("card_id") or "")
        if 0 <= spos < 8 and cid:
            return a, 8 + spos, cid
    elif a == "sell":
        cid = str(src.get("card_id") or "")
        if 0 <= spos < 7 and cid:
            return a, 16 + spos, cid
    elif a == "refresh":
        return a, 1, ""
    elif a == "upgrade":
        return a, 3, ""
    elif a == "hero_power":
        if 0 <= spos < 2:
            return a, 4 + spos, str(src.get("card_id") or "")
    elif a in ("play_minion", "cast_spell"):
        cid = str(src.get("card_id") or "")
        if 0 <= spos < 10 and cid:
            hand = spos
            pos = tpos if 0 <= tpos < 8 else 0
            return a, 46 + hand * 8 + pos, cid
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.path.join(ROOT, "_incoming", "12000"))
    ap.add_argument("--out", default=os.path.join(ROOT, "data", "external", "human_12000",
                                                   "bc_samples.jsonl.gz"))
    ap.add_argument("--limit-games", type=int, default=0)
    args = ap.parse_args()
    paths = sorted(glob.glob(os.path.join(args.root, "*AI复盘包.zip")))
    if args.limit_games:
        paths = paths[:int(args.limit_games)]
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    n_games = n_ops = kept = 0
    action_counts = Counter()
    skipped = Counter()
    with gzip.open(args.out, "wt", encoding="utf-8") as out:
        for p in paths:
            with zipfile.ZipFile(p) as z:
                names = set(z.namelist())
                m = json.loads(z.read("manifest.json")) if "manifest.json" in names else {}
                match = m.get("match") or {}
                gid = str(match.get("game_id") or os.path.basename(p))
                local = int(match.get("local_player") or 1)
                shop = int(match.get("shop_player") or (local + 8))
                state = {"entities": {}, "context": {}, "gold": {}, "shop": [],
                         "trinkets": []}
                n_games += 1
                for line in z.open("data/timeline.jsonl"):
                    ev = json.loads(line)
                    if ev.get("encoding") == "snapshot" and isinstance(ev.get("state"), dict):
                        snap = ev["state"]
                        _merge_entities(state.setdefault("entities", {}),
                                        snap.get("entities") or {})
                        for k, v in snap.items():
                            if k != "entities":
                                state[k] = v
                    elif ev.get("encoding") == "patch":
                        _apply_patch(state, ev.get("patch") or [])
                    if ev.get("kind") != "operation_start":
                        continue
                    op = (ev.get("details") or {})
                    n_ops += 1
                    got = _action(op)
                    if got is None:
                        skipped[str(op.get("action"))] += 1
                        continue
                    atype, aid, card = got
                    ents = state.get("entities") or {}
                    hero, tier, health, armor = _hero_and_stats(ents, local, state)
                    board, bpos = _cards_from_ids(ents, state.get("board"), 7)
                    hand, hpos = _cards_from_ids(ents, state.get("hand"), 10)
                    shopc, spos = _cards_from_ids(ents, state.get("shop"), 8)
                    if not board:
                        board, bpos = _cards_for(ents, local, "PLAY", 7)
                    if not hand:
                        hand, hpos = _cards_for(ents, local, "HAND", 10)
                    if not shopc:
                        shopc, spos = _cards_for(ents, shop, "PLAY", 8)
                    gold = 0
                    try:
                        g = state.get("gold") or {}
                        gold = int((g.get("tags") or {}).get("RESOURCES")
                                   or g.get("resources") or 0)
                    except Exception:
                        gold = 0
                    atype = {"buy": "buy_minion", "refresh": "reroll",
                             "cast_spell": "play_spell"}.get(atype, atype)
                    row = {
                        "game_id": gid,
                        "turn": int(op.get("round") or ev.get("round") or 0),
                        "hero": hero,
                        "mmr": 10000,
                        "board_cards": board, "board_pos": bpos,
                        "hand_cards": hand, "hand_pos": hpos,
                        "shop_cards": shopc, "shop_pos": spos,
                        "gold": gold, "tier": tier,
                        "health": health, "armor": armor,
                        "action_type": atype, "action_index": aid,
                        "card_id": card,
                    }
                    out.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
                    kept += 1
                    action_counts[atype] += 1
    summary = {"games": n_games, "operations": n_ops, "kept": kept,
               "action_counts": dict(action_counts), "skipped": dict(skipped),
               "out": os.path.abspath(args.out)}
    print(json.dumps(summary, ensure_ascii=False)[:1200])
    json.dump(summary, open(os.path.join(os.path.dirname(args.out), "bc_summary.json"), "w"),
              ensure_ascii=False, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
