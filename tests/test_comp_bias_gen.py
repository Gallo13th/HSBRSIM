"""`tools/gen_comp_bias.py` 与 `data/comp_bias.json` 的契约测试。

验收点（对应 task-2）：
- 31 套阵容齐全；所有 codes 是 int 且能反查到 catalog（code = cid + 1，in_pool）；
- keep/econ/amplifiers 只含随从，loops.buy 允许酒馆法术；
- 04 的受益者是 ELEMENTAL、keep 含活化艾泽里特；
- 16 的 loop.buy 含闪亮的戒指（tavern_spell）；
- 30 的 amplifiers 含布莱恩·铜须 / 奥术守护者卡雷苟斯；
- amp_mech 三张放大器 → 受益机制；
- 输出确定性：重复渲染字节一致，``--write`` / ``--check`` 幂等，过期返回非 0。
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = os.path.join(ROOT, "tools", "gen_comp_bias.py")
BIAS_PATH = os.path.join(ROOT, "data", "comp_bias.json")
SRC_PATH = os.path.join(ROOT, "data", "comp_exec.json")

for _p in (os.path.join(ROOT, "rust", "python"), ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

MECH_KEYWORDS = ("亡语", "战吼", "回合结束", "磁力", "进击", "酒馆法术")
ROLE_ORDER = ("keep", "buy", "econ", "amp")
BUY_KINDS = ("minion", "tavern_spell")


# --------------------------------------------------------------------------- #
# fixtures / helpers
# --------------------------------------------------------------------------- #
@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("gen_comp_bias", TOOL)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.fixture(scope="module")
def bias():
    with open(BIAS_PATH, encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture(scope="module")
def catalog():
    import hsbg_engine as E  # 延迟导入：模块内已把 rust/python 加进 sys.path

    return json.loads(E.catalog_json())


@pytest.fixture(scope="module")
def by_cid(catalog):
    return {int(c["cid"]): c for c in catalog}


def _code_of(catalog, name):
    """名字 → catalog 里 in_pool 卡的最小 cid + 1（与生成器一致的选取规则）。"""
    cs = sorted([c for c in catalog if c.get("name_zh") == name and c.get("in_pool")],
                key=lambda c: int(c["cid"]))
    assert cs, "卡池里没有 in_pool 的 %r" % name
    return int(cs[0]["cid"]) + 1


def _all_codes(bias):
    """(comp, field, code) 三元组：覆盖所有 card 列表。"""
    out = []
    for comp_id, comp in bias["comps"].items():
        for field in ("keep", "econ", "amplifiers"):
            for code in comp[field]:
                out.append((comp_id, field, code))
        for loop in comp["loops"]:
            for field in ("buy", "keep"):
                for code in loop[field]:
                    out.append((comp_id, "loops." + field, code))
    return out


# --------------------------------------------------------------------------- #
# 顶层结构
# --------------------------------------------------------------------------- #
def test_top_level_structure(bias):
    assert sorted(bias) == ["amp_mech", "cards", "comps", "source", "unresolved", "version"]
    assert bias["version"] == 1
    assert "comp_exec.json" in bias["source"]
    assert isinstance(bias["cards"], dict) and bias["cards"]
    assert isinstance(bias["comps"], dict) and len(bias["comps"]) == 31
    assert isinstance(bias["unresolved"], list)


def test_all_31_comps_present(bias):
    expected = {"%02d" % i for i in range(1, 32)}
    assert set(bias["comps"]) == expected
    for comp_id, comp in bias["comps"].items():
        assert comp["name"], comp_id
        assert comp["grade"] in ("S", "A", "B"), (comp_id, comp["grade"])
        assert comp["keep_max_slots"] == 7
        assert isinstance(comp["loops"], list) and comp["loops"]
        for loop in comp["loops"]:
            assert isinstance(loop["name"], str) and loop["name"]
            assert isinstance(loop["phase"], list) and len(loop["phase"]) == 2
            assert all(isinstance(x, int) for x in loop["phase"])
            assert isinstance(loop["play_then_sell"], bool)
        assert comp["keep"] == sorted(
            {code for loop in comp["loops"] for code in loop["keep"]})
        assert isinstance(comp["unavailable"], list)
        for item in comp["unavailable"]:
            assert set(item) == {"name", "reason"}
            assert item["name"] and item["reason"]


def test_start_window(bias):
    for comp_id in ("13", "24", "25"):
        sw = bias["comps"][comp_id]["start_window"]
        assert sw is not None and set(sw) == {"deadline_turn", "why"}
        assert isinstance(sw["deadline_turn"], int) and sw["why"]
    assert bias["comps"]["13"]["start_window"]["deadline_turn"] == 6
    assert bias["comps"]["24"]["start_window"]["deadline_turn"] == 8
    assert bias["comps"]["25"]["start_window"]["deadline_turn"] == 4
    for comp_id, comp in bias["comps"].items():
        if comp_id not in ("13", "24", "25"):
            assert comp["start_window"] is None, comp_id


def test_beneficiary_schema(bias):
    for comp_id, comp in bias["comps"].items():
        b = comp["beneficiary"]
        assert set(b) == {"kind", "value", "min_count"}, comp_id
        assert b["kind"] in ("race", "mechanic", "card"), comp_id
        assert b["value"] and isinstance(b["min_count"], int) and b["min_count"] >= 1


# --------------------------------------------------------------------------- #
# codes 的合法性：int、cid+1、in_pool、kind 约束、角色/阵容归属
# --------------------------------------------------------------------------- #
def test_card_codes_reference_catalog(bias, catalog, by_cid):
    assert bias["cards"], "cards 不能为空"
    for code_str, entry in bias["cards"].items():
        code = int(code_str)
        assert str(code) == code_str, "cards 的键必须是规范十进制字符串"
        assert 0 <= code < len(catalog), code
        card = by_cid[code - 1]
        assert card["in_pool"], (code, card["name_zh"])
        assert entry["id"] == card["id"], code
        assert entry["name"] == card["name_zh"], code
        assert entry["kind"] == card["kind"], code
        assert entry["tier"] == card["tier"], code
        assert list(entry["races"]) == list(card.get("races") or []), code
        # mech 只能是关键词集合，且保持固定顺序
        assert [m for m in MECH_KEYWORDS if m in entry["mech"]] == entry["mech"], code
        assert set(entry["mech"]) <= set(MECH_KEYWORDS), code


def test_all_lists_use_valid_codes(bias, by_cid):
    for comp_id, field, code in _all_codes(bias):
        assert isinstance(code, int) and not isinstance(code, bool), (comp_id, field)
        assert str(code) in bias["cards"], (comp_id, field, code)
        card = by_cid[code - 1]
        assert card["in_pool"], (comp_id, field, code)
        if field in ("keep", "econ", "amplifiers", "loops.keep"):
            assert card["kind"] == "minion", (comp_id, field, code, card["name_zh"])
        else:  # loops.buy
            assert card["kind"] in BUY_KINDS, (comp_id, field, code, card["name_zh"])


def test_role_and_comp_membership(bias):
    role_of = {"keep": "keep", "econ": "econ", "amplifiers": "amp",
               "loops.buy": "buy", "loops.keep": "keep"}
    for comp_id, field, code in _all_codes(bias):
        entry = bias["cards"][str(code)]
        assert role_of[field] in entry["roles"], (comp_id, field, code)
        assert comp_id in entry["comps"], (comp_id, field, code)
    for code_str, entry in bias["cards"].items():
        assert entry["roles"] == [r for r in ROLE_ORDER if r in entry["roles"]], code_str
        assert entry["comps"] == sorted(entry["comps"]), code_str
        assert entry["roles"] and entry["comps"], code_str


# --------------------------------------------------------------------------- #
# task-2 点名的三套阵容
# --------------------------------------------------------------------------- #
def test_04_elemental_beneficiary_and_keep(bias, catalog):
    comp = bias["comps"]["04"]
    assert comp["name"] == "元素-活化艾泽里特"
    assert comp["beneficiary"]["kind"] == "race"
    assert comp["beneficiary"]["value"] == "ELEMENTAL"
    assert comp["beneficiary"]["min_count"] == 4
    code = _code_of(catalog, "活化艾泽里特")
    assert code in comp["keep"]
    assert code in {c for loop in comp["loops"] for c in loop["keep"]}
    assert bias["cards"][str(code)]["kind"] == "minion"
    assert "ELEMENTAL" in bias["cards"][str(code)]["races"]


def test_16_buys_tavern_spells(bias, catalog):
    comp = bias["comps"]["16"]
    assert comp["beneficiary"]["value"] == "MURLOC"
    ring = _code_of(catalog, "闪亮的戒指")
    oil = _code_of(catalog, "钻探原油")
    buys = {c for loop in comp["loops"] for c in loop["buy"]}
    assert ring in buys and oil in buys
    for code in (ring, oil):
        assert bias["cards"][str(code)]["kind"] == "tavern_spell"
    # 酒馆法术只允许出现在 loop.buy，不进 keep/econ/amplifiers/loops.keep
    keeps = {c for loop in comp["loops"] for c in loop["keep"]}
    assert ring not in keeps and oil not in keeps
    assert ring not in comp["keep"] and oil not in comp["keep"]


def test_30_amplifiers(bias, catalog):
    comp = bias["comps"]["30"]
    assert comp["beneficiary"]["value"] == "DRAGON"
    expected = {_code_of(catalog, "布莱恩·铜须"), _code_of(catalog, "奥术守护者卡雷苟斯")}
    assert expected <= set(comp["amplifiers"])
    for code in expected:
        entry = bias["cards"][str(code)]
        assert entry["kind"] == "minion"
        assert "amp" in entry["roles"]


def test_amp_mech(bias, catalog):
    assert bias["amp_mech"] == {
        "提图斯·瑞文戴尔": "亡语",
        "达卡莱附魔师": "回合结束",
        "布莱恩·铜须": "战吼",
    }
    # 映射必须来自 text_zh 关键词
    want = {"提图斯·瑞文戴尔": "亡语", "达卡莱附魔师": "回合结束",
            "布莱恩·铜须": "战吼"}
    for name, mech in want.items():
        card = [c for c in catalog if c.get("name_zh") == name and c.get("in_pool")][0]
        assert mech in (card.get("text_zh") or ""), name


# --------------------------------------------------------------------------- #
# unresolved / unavailable 的约定
# --------------------------------------------------------------------------- #
def test_unresolved_only_allowed_kind_victims(bias, catalog):
    for item in bias["unresolved"]:
        assert set(item) == {"comp", "field", "name"}
        assert item["comp"] in bias["comps"]
        assert item["field"] in ("econ", "amplifiers", "loops.buy", "loops.keep")
    # 37.2 轮换后 unresolved 会包含一批已退环境的卡；这里只锁三类历史条目仍然存在，
    # 以及「钻探原油」仍被 econ 拒绝、但通过 loop.buy 收录。
    want = {"comp": "16", "field": "econ", "name": "钻探原油"}
    assert want in bias["unresolved"], bias["unresolved"]
    card = [c for c in catalog if c.get("name_zh") == "钻探原油"][0]
    assert card["kind"] == "tavern_spell"
    # 它仍通过 16 的 loop.buy 被正确收录（不因为 econ 失败而丢掉）
    assert _code_of(catalog, "钻探原油") in {
        c for loop in bias["comps"]["16"]["loops"] for c in loop["buy"]}


def test_unavailable_preserved_not_invented(bias):
    comp01 = {u["name"]: u["reason"] for u in bias["comps"]["01"]["unavailable"]}
    assert "极性B-Box拳手" in comp01 and "in_pool=False" in comp01["极性B-Box拳手"]
    assert "魔鳍学徒" in {u["name"] for u in bias["comps"]["16"]["unavailable"]}
    assert "多彩幼龙" in {u["name"] for u in bias["comps"]["30"]["unavailable"]}
    # 不可用卡不能被伪造成 cards 条目
    unavailable = {u["name"] for comp in bias["comps"].values() for u in comp["unavailable"]}
    assert unavailable.isdisjoint({e["name"] for e in bias["cards"].values()})


# --------------------------------------------------------------------------- #
# 确定性 / --write / --check
# --------------------------------------------------------------------------- #
def test_deterministic_render(mod):
    a = mod.render(mod.build_spec(SRC_PATH))
    b = mod.render(mod.build_spec(SRC_PATH))
    assert a == b
    assert a.endswith("\n")
    with open(BIAS_PATH, "rb") as f:
        assert f.read() == a.encode("utf-8"), "data/comp_bias.json 已过期，请重新 --write"


def _run(*args):
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [os.path.join(ROOT, "rust", "python"), ROOT,
         env.get("PYTHONPATH", "")]).rstrip(os.pathsep)
    return subprocess.run([sys.executable, TOOL, *args], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=120)


def test_cli_write_check_lifecycle(tmp_path):
    out = tmp_path / "comp_bias.json"
    r = _run("--write", str(out))
    assert r.returncode == 0, r.stderr
    with open(BIAS_PATH, "rb") as f:
        assert out.read_bytes() == f.read()
    r = _run("--check", str(out))
    assert r.returncode == 0, r.stderr
    # 过期 → 非 0
    out.write_bytes(out.read_bytes() + b" ")
    r = _run("--check", str(out))
    assert r.returncode != 0
    assert "过期" in r.stderr
    # 重新 --write 后再 --check → 0
    assert _run("--write", str(out)).returncode == 0
    assert _run("--check", str(out)).returncode == 0
    # 缺失 → 非 0
    out.unlink()
    assert _run("--check", str(out)).returncode != 0


def test_cli_custom_json_path(tmp_path):
    src = tmp_path / "comp_exec.json"
    with open(SRC_PATH, "rb") as f:
        src.write_bytes(f.read())
    out = tmp_path / "out.json"
    r = _run("--json", str(src), "--write", str(out))
    assert r.returncode == 0, r.stderr
    with open(BIAS_PATH, "rb") as f:
        assert out.read_bytes() == f.read()
