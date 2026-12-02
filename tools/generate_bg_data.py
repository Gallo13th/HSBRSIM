#!/usr/bin/env python
"""Regenerate all data/bg_*.json files from hsdata/CardDefs.xml.

Usage:
    python tools/generate_bg_data.py                    # 默认 37.0.0（原地 data/）
    python tools/generate_bg_data.py --dry-run          # print stats only
    python tools/generate_bg_data.py --tag 258741 --out data/bg_372
    HSBRSIM_HSDATA_XML=reversed/hsdata_258741/CardDefs.Bacon.xml \
        python tools/generate_bg_data.py --out data/bg_372

Produces: data/bg_cards.json, bg_pool_minions.json, bg_pool_spells.json,
          bg_heroes.json, bg_hero_powers.json, bg_trinkets.json,
          bg_anomalies.json, bg_quest_rewards.json, bg_tavern_spells.json,
          bg_dark_gifts.json, bg_summary.json, pool_minion_texts.json

v3 changes (37.2.0.258741 / S15):
  - `--tag TAG`：从 reversed/hsdata_<TAG>/ 解析 XML/README；`--out DIR` 指定输出目录，
    默认仍是 data/（旧数据原地行为不变）。
  - 从 XML LocString 的 <zhCN> 导出 name_zh/text_zh（新池 76/76 有中文）。
  - 导出 BACON_TIMEWARPED(4503) timewarped，258741 共 505 张。
  - 导出 37.2 新机制：KEYWORD_RESILIENT(4983) resilient、BACON_MISSION(4607) mission、
    BACON_OLD_GOD(4744) old_god、BACON_OVERRIDE_BG_COST(2437) override_bg_cost、
    TAG_SCRIPT_DATA_NUM_6(2921) script_data_num_6、BACON_SUBSET_ABERRATION(4757)
    subset_aberration、END_OF_TURN_TRIGGER(3744) end_of_turn_trigger、AURA(362) aura。
  - 修复 STEALTH：XML tag 是 191（旧映射误写 19）。
  - `--dry-run` 只打印，不写任何文件。

v2 changes (S14 / 36.2 refactor):
  - Always export TAG_SCRIPT_DATA_NUM_1..5 as script_data_num_1..5 (card text
    {0}/{1} template parameters were previously dropped except for Avenge —
    root cause of 16+ stale numeric literals in card scripts).
  - Export Activate keyword (INTERACTABLE_OBJECT 4089 + cost 4090).
  - Export Dark Gifts (tag 4855=1, 43 spell entities) to bg_dark_gifts.json.
  - Export BACON_EVOLUTION_CARD_ID (2519) token-generation links
    (e.g. Lurking Lionfish -> Fishbait, Bilgewater Breakout -> Lockbox).
  - Export BACON subset flags (chromadrake subsets etc.).
  - Export SPELL_SCHOOL (1635) for spells.
  - Export LITERALLY_UNPLAYABLE (1020) for hand-sitting tokens (Lockbox).
"""

import argparse
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
HSDATA_XML = Path(os.environ.get(
    "HSBRSIM_HSDATA_XML", str(ROOT / "reversed" / "hsdata_255790" / "CardDefs.Bacon.xml")))
HSDATA_README = Path(os.environ.get(
    "HSBRSIM_HSDATA_README", str(HSDATA_XML.parent / "README.md")))

# ── Correct XML enumID mappings ──
TAG = {
    "CARDNAME": 185,
    "CARDTEXT": 184,
    "HEALTH": 45,
    "ATK": 47,
    "COST": 48,
    "CARDRACE": 200,
    "CARD_SET": 183,
    "CARDTYPE": 202,
    "RARITY": 203,
    "ARMOR": 292,
    "HERO_POWER": 380,          # type=Card, refs hero power by DBF ID
    "TECH_LEVEL": 1440,
    "BACON_TRIPLE_UPGRADE_MINION_ID": 1429,
    "BACON_TRIPLED_BASE_MINION_ID": 1471,
    "BACON_HERO_CAN_BE_DRAFTED": 1491,
    "IS_BACON_POOL_MINION": 1456,
    "IS_BACON_POOL_SPELL": 3081,
    "BACON_SKIN": 2038,
    "BACON_SKIN_PARENT_ID": 2039,
    "BACON_COMPANION_ID": 2130,
    "BACON_SPELLCRAFT_ID": 2359,
    "BACON_TIMEWARPED": 4503,
    "BACON_BUDDY": 2154,
    "BACON_SUBSET_DRAGON": 1591,
    "BACON_SUBSET_MURLOC": 1592,
    "BACON_SUBSET_DEMON": 1593,
    "BACON_SUBSET_BEAST": 1594,
    "BACON_SUBSET_MECH": 1595,
    "BACON_SUBSET_PIRATE": 1596,
    "BACON_SUBSET_ELEMENTALS": 1688,
    "BACON_SUBSET_QUILLBOAR": 1845,
    "BACON_SUBSET_NAGA": 2272,
    "BACON_SUBSET_UNDEAD": 2347,
    "IS_BACON_DUOS_EXCLUSIVE": 3166,
    "BACON_TRINKET": 3407,
    "BACON_IS_MAGIC_ITEM_DISCOVER": 3565,
    "BACON_IS_POTENTIAL_TRINKET": 3705,
    "BACON_COSTS_HEALTH_TO_BUY": 2911,
    "BACON_SELL_VALUE": 1587,
    "BACON_HERO_POWER_ACTIVATED": 1398,
    "BACON_QUESTS_ACTIVE": 2468,
    "BACON_RALLY": 4204,
    "START_OF_COMBAT": 1531,
    "AVENGE": 2129,
    "TAG_SCRIPT_DATA_NUM_1": 2,   # parameter {0} in card text
    "TAG_SCRIPT_DATA_NUM_2": 3,   # parameter {1} in card text
    "TAG_SCRIPT_DATA_NUM_3": 2889,  # parameter {2} (Beetle 族等四参数卡)
    "TAG_SCRIPT_DATA_NUM_4": 2919,  # parameter {3}
    "TAG_SCRIPT_DATA_NUM_5": 2920,  # parameter {4}（Bubble Crown 等）
    # Keyword tags (XML-authoritative — only set if card itself has the keyword)
    "WINDFURY": 189,
    "TAUNT": 190,
    "DIVINE_SHIELD": 194,
    "DEATHRATTLE": 217,
    "BATTLECRY": 218,
    "POISONOUS": 363,
    "MAGNETIC": 849,
    "REBORN": 1085,
    "VENOMOUS": 2853,
    # S14 additions
    "INTERACTABLE_OBJECT": 4089,           # Activate keyword
    "INTERACTABLE_OBJECT_COST": 4090,      # Activate gold cost
    "IS_DARK_GIFT": 4855,                  # 43 Dark Gift spell entities
    "BACON_EVOLUTION_CARD_ID": 2519,       # token generation link
    "BACON_CARD_DBID_REWARD": 2673,        # 任务奖励的 {0} 指向卡（dbf id）
    "SPELL_SCHOOL": 1635,
    "LITERALLY_UNPLAYABLE": 1020,
    # 任务系统（2026-09-18）: 任务卡本体标志（公告 token `BG24_Quest_Bob`
    # / `BG33_Anomaly_008_Quest` 无 2466）+ 完成基线值（enumID 535）。
    # 基线值 = wiki 各卡页 "New baseline requirement" 的当前值（项目所有者
    # 权威序: wiki 详细说明 > 卡面自然语言; 逐卡 URL/oldid 见
    # `docs/agents/QUEST_DEFERRED_SPEC.md`）。
    "QUEST": 2466,
    "QUEST_PROGRESS_TOTAL": 535,
    # ── 37.2.0.258741 新机制（S15；XML 实测 id/值见 docs/UPGRADE_37_2_0.md）──
    "KEYWORD_RESILIENT": 4983,            # 布尔：Resilient 关键词（10 张）
    "BACON_MISSION": 4607,                # 布尔：Mission 任务（30 张）
    "BACON_OLD_GOD": 4744,                # 布尔：Old God（6 张）
    "BACON_OVERRIDE_BG_COST": 2437,       # Int：酒馆购买价覆盖（2 张）
    "TAG_SCRIPT_DATA_NUM_6": 2921,        # 第 6 个脚本参数（44 张）
    "BACON_SUBSET_ABERRATION": 4757,      # 布尔：ABERRATION 关联族 subset（70 张）
    "END_OF_TURN_TRIGGER": 3744,          # 布尔：回合结束触发（260 张）
    "AURA": 362,                          # 布尔：光环（178 张）
}

# ── XML keyword tag → JSON field name ──
XML_KEYWORD_MAP = {
    189: "windfury", 190: "taunt", 194: "divine_shield",
    217: "deathrattle", 218: "battlecry", 363: "poisonous",
    849: "magnetic", 1085: "reborn", 2853: "venomous",
    1531: "start_of_combat", 4204: "rally",
    4089: "activate", 191: "stealth",   # 37.2 修正：旧值 19 不是 STEALTH
}

# ── Race DBF ID → internal name ──
DBF_RACE_NAMES = {
    11: "UNDEAD", 14: "MURLOC", 15: "DEMON", 17: "MECHANICAL",
    18: "ELEMENTAL", 20: "BEAST", 23: "PIRATE", 24: "DRAGON",
    26: "ALL", 43: "QUILBOAR", 92: "NAGA",
    126: "ABERRATION",   # 37.0 新增第 11 族（TAG_RACE 枚举值 126）
}

SUBSET_TAGS = {
    1591: "subset_dragon", 1592: "subset_murloc", 1593: "subset_demon",
    1594: "subset_beast", 1595: "subset_mech", 1596: "subset_pirate",
    1688: "subset_elemental", 1845: "subset_quilboar",
    2272: "subset_naga", 2347: "subset_undead",
    4757: "subset_aberration",   # 37.2 新增（70 张）
}

# ── 多类型身份标签（AC-3: CARDRACE ∪ per-race 布尔 tag）──
# 权威: `hsdata/RaceTagMap.xml`（每种族一个布尔 tag，enumID 见下）。随从的
# **类型身份集合** = `CARDRACE`（主类型）∪ 本表命中的额外类型。这些 tag
# **不是** `BACON_SUBSET_*`（后者是饰品的"关联随从类型"，用途不同——
# Whelp Smuggler `BG21_013` 有 `subset_dragon` 却无 DRAGON tag，AC-7）。
# 仅导出 BG 标准 11 族（BLOODELF/NERUBIAN 等艺术族不进酒馆类型系统）。
# RaceTagMap 含 `ABERRATION tag=4756`；BG 实体中
# 该 tag 0 命中（ABERRATION 只以 CARDRACE=126 出现），保留为数据契约对齐。
RACE_TAGS = {
    2522: "PIRATE", 2523: "DRAGON", 2534: "UNDEAD", 2536: "MURLOC",
    2537: "DEMON", 2539: "MECH", 2540: "ELEMENTAL", 2542: "BEAST",
    2546: "QUILBOAR", 2553: "NAGA", 4756: "ABERRATION",
}


def parse_carddefs(xml_path):
    """Parse CardDefs.xml and return list of raw card dicts."""
    print(f"Parsing {xml_path} ...")
    tree = ET.parse(str(xml_path))
    root = tree.getroot()
    cards = []
    for entity in root.findall("Entity"):
        cid = entity.get("CardID", "")
        if not cid:
            continue
        dbf_id = int(entity.get("ID", 0))
        tags = {}
        zh = {}
        for t in entity.findall("Tag"):
            enum_id = int(t.get("enumID", 0))
            t_name = t.get("name", "")
            t_type = t.get("type", "Int")
            value_str = t.get("value", "")

            if t_type == "Int":
                try:
                    value = int(value_str)
                except (ValueError, TypeError):
                    value = 0
            elif t_type == "LocString":
                en_us = t.find("enUS")
                value = en_us.text if en_us is not None and en_us.text else ""
                zh_cn = t.find("zhCN")
                zh[enum_id] = zh_cn.text if zh_cn is not None and zh_cn.text else ""
            elif t_type == "Card":
                try:
                    value = int(value_str)
                except (ValueError, TypeError):
                    value = 0
            elif t_type == "String":
                value = value_str
            else:
                value = value_str
            tags[enum_id] = value

        cards.append({"id": cid, "dbf_id": dbf_id, "tags": tags, "zh": zh})
    return cards


def tag(card, enum_id, default=None):
    """Get tag value by enumID."""
    return card["tags"].get(enum_id, default)


def has_tag(card, enum_id):
    """Check if tag exists and is truthy."""
    v = tag(card, enum_id)
    return v is not None and v != 0


def get_text(card, enum_id):
    """Get LocString text."""
    return tag(card, enum_id, "")


def build_card_info(card):
    """Extract standardized card info dict."""
    info = {
        "id": card["id"],
        "dbf_id": card["dbf_id"],
        "name": get_text(card, TAG["CARDNAME"]),
        "name_zh": card.get("zh", {}).get(TAG["CARDNAME"], ""),
        "card_set": tag(card, TAG["CARD_SET"], 0),
        "card_type": tag(card, TAG["CARDTYPE"], 0),
    }

    text = get_text(card, TAG["CARDTEXT"])
    if text:
        info["text"] = text
    text_zh = card.get("zh", {}).get(TAG["CARDTEXT"], "")
    if text_zh:
        info["text_zh"] = text_zh

    # Stats
    for key, tid in [("atk", TAG["ATK"]), ("health", TAG["HEALTH"]),
                     ("card_race", TAG["CARDRACE"]),
                     ("tech_level", TAG["TECH_LEVEL"]), ("rarity", TAG["RARITY"]),
                     ("armor", TAG["ARMOR"])]:
        v = tag(card, tid)
        if v is not None:
            info[key] = v

    # Cost: use explicit COST tag if present; 缺省——随从 3（购买价）、
    # 英雄技能 0（免费技能族无 COST tag，HIDE_COST 家族同; 2026-08-23
    # 修复: 原 CardDef 构造缺省 3 对技能是假值，批 hero_actives2 曾
    # 逐卡 cost_override 规避——现在数据层根治）
    cost = tag(card, TAG["COST"])
    if cost is not None:
        info["cost"] = cost
    elif tag(card, TAG["CARDTYPE"]) == 4:
        info["cost"] = 3  # default minion cost
    elif tag(card, TAG["CARDTYPE"]) == 10:
        info["cost"] = 0  # hero power without COST tag = free

    # ── Template parameters {0}/{1}/{2}/{3}: ALWAYS export when present ──
    # (Previously only exported for Avenge — caused 16+ stale numeric
    #  literals in hand-written card scripts.)
    n1 = tag(card, TAG["TAG_SCRIPT_DATA_NUM_1"])
    n2 = tag(card, TAG["TAG_SCRIPT_DATA_NUM_2"])
    n3 = tag(card, TAG["TAG_SCRIPT_DATA_NUM_3"])
    n4 = tag(card, TAG["TAG_SCRIPT_DATA_NUM_4"])
    n5 = tag(card, TAG["TAG_SCRIPT_DATA_NUM_5"])
    if n1 is not None and n1 != 0:
        info["script_data_num_1"] = n1
    if n2 is not None and n2 != 0:
        info["script_data_num_2"] = n2
    if n3 is not None and n3 != 0:
        info["script_data_num_3"] = n3
    if n4 is not None and n4 != 0:
        info["script_data_num_4"] = n4
    if n5 is not None and n5 != 0:
        info["script_data_num_5"] = n5

    # Triple
    triple_id = tag(card, TAG["BACON_TRIPLE_UPGRADE_MINION_ID"])
    if triple_id:
        info["triple_upgrade_id"] = triple_id
    triple_base = tag(card, TAG["BACON_TRIPLED_BASE_MINION_ID"])
    if triple_base:
        info["triple_base_id"] = triple_base

    # Hero-specific
    if tag(card, TAG["BACON_HERO_CAN_BE_DRAFTED"]):
        info["hero_draftable"] = True
    companion = tag(card, TAG["BACON_COMPANION_ID"])
    if companion:
        info["companion_id"] = companion
    # Hero → Hero Power 绑定（XML Tag380 = power 的 dbf id）
    hero_power = tag(card, TAG["HERO_POWER"])
    if hero_power:
        info["hero_power_dbf"] = hero_power

    # Spellcraft
    spellcraft = tag(card, TAG["BACON_SPELLCRAFT_ID"])
    if spellcraft:
        info["spellcraft_id"] = spellcraft

    # Health cost
    if tag(card, TAG["BACON_COSTS_HEALTH_TO_BUY"]):
        info["health_cost"] = True

    # Sell value override
    sell_value = tag(card, TAG["BACON_SELL_VALUE"])
    if sell_value:
        info["sell_value"] = sell_value

    # Avenge target — from XML tags
    if has_tag(card, TAG["AVENGE"]):
        info["avenge"] = True

    # ── 任务（Quest）: 本体标志 + 完成基线值（2026-09-18）──
    # `quest=1` 是任务卡本体的权威标志（CardDefs tag 2466）——公告
    # token（`BG24_Quest_Bob` / `BG33_Anomaly_008_Quest`，text "In 3
    # turns, choose one of three Quests!"）无此 tag，故引擎
    # **但引擎并不读取该字段**——`Game.quest_defs()` 的口径是
# `card_type==SPELL ∧ id 含 "quest" ∧ tag 535`；
# 20 张任务卡中仅 11 张带该标志，故任何"用 quest 标志筛任务卡"的写法都是错的。
    if has_tag(card, TAG["QUEST"]):
        info["quest"] = True
    quest_total = tag(card, TAG["QUEST_PROGRESS_TOTAL"])
    if quest_total:
        info["quest_progress_total"] = quest_total

    # ── S14: Activate keyword ──
    if has_tag(card, TAG["INTERACTABLE_OBJECT"]):
        info["activate"] = True
        activate_cost = tag(card, TAG["INTERACTABLE_OBJECT_COST"])
        if activate_cost:
            info["activate_cost"] = activate_cost

    # ── S14: Dark Gift flag ──
    if has_tag(card, TAG["IS_DARK_GIFT"]):
        info["dark_gift"] = True

    # ── S14: token evolution link (e.g. Lionfish -> Fishbait) ──
    evo = tag(card, TAG["BACON_EVOLUTION_CARD_ID"])
    if evo:
        info["evolution_card_id"] = evo

    # ── 任务奖励的 {0} 指向卡（XML 2673 BACON_CARD_DBID_REWARD）──
    # 奖励文本形如 "Discover a {0}" / "Get a {0}"，{0} 是**卡**而不是数值
    # （如 BG24_Reward_130 Ghastly Mask -> dbf 59707 = BGS_009 光牙执行者）。
    # 此前生成器未导出 → 5 张奖励只能 DEFERRED（2026-09-02）。
    reward_ref = tag(card, TAG["BACON_CARD_DBID_REWARD"])
    if reward_ref:
        info["reward_dbf_id"] = reward_ref

    # ── S13/S14: subset flags (Chromadrakes etc.) ──
    for enum_id, key in SUBSET_TAGS.items():
        if has_tag(card, enum_id):
            info[key] = True

    # ── 多类型身份: per-race 布尔 tag（AC-3）──
    # 只在命中时导出（单类型卡不产生该字段）——列表按 RaceTagMap 顺序
    # 稳定输出，供 `CardDef.races` 与 `CARDRACE` 取并集。
    race_tags = [name for enum_id, name in RACE_TAGS.items()
                 if has_tag(card, enum_id)]
    if race_tags:
        info["race_tags"] = race_tags

    # Spell school
    school = tag(card, TAG["SPELL_SCHOOL"])
    if school:
        info["spell_school"] = school

    # Literally unplayable (Lockbox-style hand tokens)
    if has_tag(card, TAG["LITERALLY_UNPLAYABLE"]):
        info["unplayable"] = True

    # ── 37.2.0 new mechanics (S15) ──
    if has_tag(card, TAG["KEYWORD_RESILIENT"]):
        info["resilient"] = True
    if has_tag(card, TAG["BACON_MISSION"]):
        info["mission"] = True
    if has_tag(card, TAG["BACON_OLD_GOD"]):
        info["old_god"] = True
    override_cost = tag(card, TAG["BACON_OVERRIDE_BG_COST"])
    if override_cost:
        info["override_bg_cost"] = override_cost
    n6 = tag(card, TAG["TAG_SCRIPT_DATA_NUM_6"])
    if n6 is not None and n6 != 0:
        info["script_data_num_6"] = n6
    if has_tag(card, TAG["END_OF_TURN_TRIGGER"]):
        info["end_of_turn_trigger"] = True
    if has_tag(card, TAG["AURA"]):
        info["aura"] = True
    if has_tag(card, TAG["BACON_TIMEWARPED"]):
        info["timewarped"] = True

    return info


def detect_xml_keywords(card):
    """Detect keyword flags from XML tags (authoritative source).
    Only returns keywords that the card ITSELF has, not effect-description keywords.
    """
    kw = {}
    for xml_enum, json_key in XML_KEYWORD_MAP.items():
        if card["tags"].get(xml_enum):
            kw[json_key] = True
    return kw


def detect_text_keywords(text):
    """Detect keyword flags from card text (fallback for text-only keywords).
    Does NOT detect keywords that have XML equivalents — those come from XML.
    """
    kw = {}
    if not text:
        return kw

    # Cleave — only detected via text (no known XML tag)
    if "Cleave" in text:
        kw["cleave"] = True

    # Choose One — text-only keyword (no XML tag)
    if "Choose One" in text:
        kw["choose_one"] = True

    # Avenge (N) or Avenge ({0}) — text-only keyword; threshold from num param
    m = re.search(r"Avenge\s*\((\d+)\)", text)
    if m:
        kw["avenge"] = int(m.group(1))
    elif "Avenge" in text:
        kw["avenge"] = True

    return kw


def extract_name(text):
    """Extract clean minion name from text."""
    if not text:
        return ""
    name = text.replace("[x]", "").strip()
    name = re.sub(r"<[^>]+>", "", name)
    name = name.replace("\n", " ").replace("\r", "")
    return name.strip()


def main(argv=None):
    parser = argparse.ArgumentParser(description="从 hsdata CardDefs.xml 生成 data/bg_*.json")
    parser.add_argument("--tag", help="官方 hsdata tag（如 258741），从 reversed/hsdata_<tag>/ 读 XML/README")
    parser.add_argument("--out", type=Path, default=None, help="输出目录（默认 data/）")
    parser.add_argument("--xml", type=Path, default=None, help="显式 XML 路径（优先级最高）")
    parser.add_argument("--dry-run", action="store_true", help="只打印计数，不写文件")
    args = parser.parse_args(argv)

    env_xml = os.environ.get("HSBRSIM_HSDATA_XML")
    if args.xml is not None:
        xml_path = args.xml
    elif env_xml:
        xml_path = Path(env_xml)
    elif args.tag:
        xml_path = ROOT / "reversed" / f"hsdata_{args.tag}" / "CardDefs.Bacon.xml"
    else:
        xml_path = HSDATA_XML
    readme_path = Path(os.environ.get(
        "HSBRSIM_HSDATA_README", str(xml_path.parent / "README.md")))
    out_dir = args.out if args.out is not None else DATA_DIR
    dry_run = args.dry_run

    if not xml_path.is_file():
        raise SystemExit(f"找不到 XML: {xml_path}")
    all_cards = parse_carddefs(xml_path)

    # Filter BG cards (CARD_SET == 1453)
    bg_cards = [c for c in all_cards if tag(c, TAG["CARD_SET"]) == 1453]
    print(f"  Total BG entities: {len(bg_cards)}")

    # Build card info for all BG cards
    cards_info = [build_card_info(c) for c in bg_cards]

    # Categorize
    heroes = []
    hero_powers = []
    pool_minions = []
    pool_spells = []
    all_spells = []
    trinkets = []
    anomalies = []
    quest_rewards = []
    dark_gifts = []
    bg_cards_full = []

    for idx, card in enumerate(bg_cards):
        info = cards_info[idx]
        ct = info.get("card_type", 0)
        cid = info["id"]

        # Skip duos, enchantments
        if "BGDUO" in cid:
            continue
        if ct == 6:  # Enchantment — skip
            continue

        entry = {k: v for k, v in info.items()}

        if ct == 3:  # Hero
            # Only draftable heroes, not skins
            if has_tag(card, TAG["BACON_HERO_CAN_BE_DRAFTED"]):
                heroes.append(entry)
        elif ct == 10:  # Hero Power
            hero_powers.append(entry)
        elif ct == 4:  # Minion
            # 全部随从（含金色版本体）都检测关键词——金色卡无
            # IS_BACON_POOL_MINION 标志，之前只在池分支检测导致金色
            # keywords 导出为空（G3: 金色磁力随从无法吸附的根因）
            text = info.get("text", "")
            kw = detect_xml_keywords(card)
            kw.update(detect_text_keywords(text))
            entry.update(kw)
            bg_cards_full.append(entry)
            # 当前版本 Naga 不在随从池（即使 CardDefs 仍有历史 pool tag）。
            if has_tag(card, TAG["IS_BACON_POOL_MINION"]):
                entry["bacon_pool_tag"] = True
                if entry.get("card_race") != 92:
                    entry["is_pool_minion"] = True
                    pool_minions.append(entry)
        elif ct == 42:  # Spell
            text = info.get("text", "")
            kw = detect_xml_keywords(card)
            kw.update(detect_text_keywords(text))
            entry.update(kw)
            bg_cards_full.append(entry)
            all_spells.append(entry)
            if has_tag(card, TAG["IS_BACON_POOL_SPELL"]):
                entry["bacon_pool_spell"] = True
                entry["is_pool_spell"] = True
                pool_spells.append(entry)
            # S14: Dark Gift definitions (tag 4855)
            if has_tag(card, TAG["IS_DARK_GIFT"]):
                entry["dark_gift"] = True
                dark_gifts.append(entry)
        elif ct == 5:  # Plain spell (tokens, Dark Gifts, buttons)
            if has_tag(card, TAG["IS_DARK_GIFT"]):
                bg_cards_full.append(entry)
                entry["dark_gift"] = True
                dark_gifts.append(entry)
            else:
                bg_cards_full.append(entry)
        elif ct == 44:  # Trinket
            entry["trinket"] = True
            trinkets.append(entry)
            bg_cards_full.append(entry)
        elif ct == 43:  # Anomaly
            anomalies.append(entry)
            bg_cards_full.append(entry)
        elif ct == 40:  # Quest Reward
            quest_rewards.append(entry)
            bg_cards_full.append(entry)
        else:
            # Players, etc. — still include in full catalog
            bg_cards_full.append(entry)

    # Stats
    tier_counts = Counter(m.get("tech_level", 0) for m in pool_minions)
    race_counts = Counter(
        DBF_RACE_NAMES.get(m.get("card_race"), "NONE") for m in pool_minions
    )
    spell_tier_counts = Counter(s.get("tech_level", 0) for s in pool_spells)
    activate_count = sum(1 for m in pool_minions if m.get("activate"))

    # 37.2 池标记原始口径（含 BGDUO/NAGA），供 p2 的池子决策与 MANIFEST 使用。
    raw_pool_minion_ids = {
        c["id"] for c in all_cards
        if tag(c, TAG["CARD_SET"]) == 1453 and has_tag(c, TAG["IS_BACON_POOL_MINION"])
    }
    raw_pool_spell_ids = {
        c["id"] for c in all_cards
        if tag(c, TAG["CARD_SET"]) == 1453 and has_tag(c, TAG["IS_BACON_POOL_SPELL"])
    }
    raw_minion_duos = [cid for cid in raw_pool_minion_ids if "BGDUO" in cid]
    raw_minion_naga = [
        cid for cid in raw_pool_minion_ids
        if tag(next(c for c in all_cards if c["id"] == cid), TAG["CARDRACE"]) == 92
    ]
    raw_spell_duos = [cid for cid in raw_pool_spell_ids if "BGDUO" in cid]

    # Read patch version from README
    version = "unknown"
    if readme_path.exists():
        for line in open(readme_path):
            if line.startswith("Version:"):
                version = line.split(":", 1)[1].strip()
                break

    summary = {
        "patch": version,
        "total_bg_cards": len(bg_cards_full),
        "pool_minions": {
            "count": len(pool_minions),
            "by_tier": {str(k): v for k, v in sorted(tier_counts.items())},
            "by_race": {k: v for k, v in sorted(race_counts.items())},
            "with_activate": activate_count,
        },
        "pool_spells": {
            "count": len(pool_spells),
            "by_tier": {str(k): v for k, v in sorted(spell_tier_counts.items())},
        },
        "dark_gifts": len(dark_gifts),
        "heroes": {"count": len(heroes)},
        "hero_powers": len(hero_powers),
        "tavern_spells": len(all_spells),
        "quest_rewards": len(quest_rewards),
        "anomalies": len(anomalies),
        "trinkets": len(trinkets),
        "timewarped": {
            "total": sum(1 for c in bg_cards_full if c.get("timewarped")),
            # 口径：timewarp 池在 p2 由 tag 4503 重算；这里按卡类型给 456/49。
            # timewarped 卡本身不携带 IS_BACON_POOL_MINION/SPELL（in_*_pool=0），
            # 旧字段名 pool_minions/pool_spells 表示“属于 timewarp 池的随从/法术”。
            "minions": sum(1 for c in bg_cards_full
                           if c.get("timewarped") and c.get("card_type") == 4),
            "spells": sum(1 for c in bg_cards_full
                          if c.get("timewarped") and c.get("card_type") == 42),
            "pool_minions": sum(1 for c in bg_cards_full
                                if c.get("timewarped") and c.get("card_type") == 4),
            "pool_spells": sum(1 for c in bg_cards_full
                               if c.get("timewarped") and c.get("card_type") == 42),
            "in_minion_pool": sum(1 for c in bg_cards_full
                                  if c.get("timewarped") and c.get("is_pool_minion")),
            "in_spell_pool": sum(1 for c in bg_cards_full
                                 if c.get("timewarped") and c.get("is_pool_spell")),
        },
        "new_mechanics": {
            "resilient": sum(1 for c in bg_cards_full if c.get("resilient")),
            "mission": sum(1 for c in bg_cards_full if c.get("mission")),
            "old_god": sum(1 for c in bg_cards_full if c.get("old_god")),
            "override_bg_cost": sum(1 for c in bg_cards_full if c.get("override_bg_cost")),
            "subset_aberration": sum(1 for c in bg_cards_full if c.get("subset_aberration")),
            "end_of_turn_trigger": sum(1 for c in bg_cards_full if c.get("end_of_turn_trigger")),
            "aura": sum(1 for c in bg_cards_full if c.get("aura")),
            "script_data_num_6": sum(1 for c in bg_cards_full if c.get("script_data_num_6")),
            "stealth": sum(1 for c in bg_cards_full if c.get("stealth")),
        },
        "raw_pool_flags": {
            "minion": {
                "raw": len(raw_pool_minion_ids),
                "duos_excluded": len(raw_minion_duos),
                "naga_excluded": len(raw_minion_naga),
                "effective": len(pool_minions),
            },
            "spell": {
                "raw": len(raw_pool_spell_ids),
                "duos_excluded": len(raw_spell_duos),
                "effective": len(pool_spells),
            },
        },
    }

    # pool_minion_texts
    minion_texts = {m["id"]: m.get("text", "") for m in pool_minions if m.get("text")}

    # Print summary
    print(f"\n{'='*60}")
    print(f"Patch: {version}")
    print(f"{'='*60}")
    print(f"Total exported:    {len(bg_cards_full)}")
    print(f"Pool minions:      {len(pool_minions)} (activate: {activate_count})")
    for t_str, c in sorted(summary["pool_minions"]["by_tier"].items()):
        print(f"  Tier {t_str}: {c}")
    print(f"Pool spells:       {len(pool_spells)}")
    for t_str, c in sorted(summary["pool_spells"]["by_tier"].items()):
        print(f"  Tier {t_str}: {c}")
    print(f"Dark Gifts:        {len(dark_gifts)}")
    print(f"Tavern spells:     {len(all_spells)}")
    print(f"Heroes (draftable):{len(heroes)}")
    print(f"Hero powers:       {len(hero_powers)}")
    print(f"Trinkets:          {len(trinkets)}")
    print(f"Anomalies:         {len(anomalies)}")
    print(f"Quest rewards:     {len(quest_rewards)}")
    print(f"Timewarped:        {summary['timewarped']['total']} "
          f"(minions {summary['timewarped']['minions']}, "
          f"spells {summary['timewarped']['spells']}; "
          f"in base pools {summary['timewarped']['in_minion_pool']}/"
          f"{summary['timewarped']['in_spell_pool']})")
    print(f"New mechanics:     {summary['new_mechanics']}")
    print(f"Output dir:        {out_dir}")

    if dry_run:
        print("\n[Dry run — no files written]")
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)

    def write_json(filename, data):
        path = out_dir / filename
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        print(f"  {filename}: {len(data) if isinstance(data, list) else 'dict'} entries")

    write_json("bg_cards.json", bg_cards_full)
    write_json("bg_pool_minions.json", pool_minions)
    write_json("bg_pool_spells.json", pool_spells)
    write_json("bg_heroes.json", heroes)
    write_json("bg_hero_powers.json", hero_powers)
    write_json("bg_trinkets.json", trinkets)
    write_json("bg_anomalies.json", anomalies)
    write_json("bg_quest_rewards.json", quest_rewards)
    write_json("bg_tavern_spells.json", all_spells)
    write_json("bg_dark_gifts.json", dark_gifts)
    write_json("bg_summary.json", summary)
    write_json("pool_minion_texts.json", minion_texts)

    print(f"\nDone. Generated JSON for patch {version}.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
