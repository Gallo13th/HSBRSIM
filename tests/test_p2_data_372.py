"""P2 数据层测试：37.2.0.258741 → `data/p2_372/`（M0 数据基座）。

覆盖（task-4 验收项）：
- MANIFEST/meta 版本：37.2.0.258741 / 37.2.0 / at_baseline 37.0.2.256589；
- 卡数 4293（mapped 4005 + compat 288），N_CARDS=4294；id 唯一且有序；
- 池计数：minion 255 / tier7 12 / hero 120 / spell 77 / trinket 234 / timewarp 505；
- timewarp：505 = 456 随从 + 49 法术，全部进 pools.timewarp；bg_summary 的
  timewarped.pool_minions/pool_spells = 456/49；
- 37.2 新 schema 字段：mission/deity/bg_cost/script_data；keywords 不含
  BACON_MISSION/BACON_OLD_GOD/BACON_OVERRIDE_BG_COST；RESILIENT 在 keywords；
- 新卡/回归池：added 310、removed 0、入池 67/9、老卡回池 41/4、出池 110/9；
- BGDUO 135 张 pools 全空、reachable=false；
- 中文表 card_zhcn_372.json：4293 条，新池 76 张中文名/文非空；
- index_map：old 3983 → id → new 4293，moved 3434、197 张越界；
- 旧冻结表（data/bg_*.json、data/p2/cards_37.json）sha256 字节不变；
- `--check` 幂等 + 篡改负路径；两次 `--out` 运行 byte-identical。

不跑网络/模型/Rust；纯标准库 + 本机 Python。
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
BG372 = DATA / "bg_372"
P2 = DATA / "p2_372"
GEN = ROOT / "tools" / "p2_data" / "gen_carddb_372.py"
OLD_CARDS = ROOT / "rust" / "crates" / "hsbg-engine" / "data" / "cards.json"

CLIENT_VERSION = "37.2.0.258741"
SERVER_PATCH = "37.2.0"
AT_BASELINE = "37.0.2.256589"

EXPECTED_TOTAL = 4293
EXPECTED_MAPPED = 4005
EXPECTED_COMPAT = 288
EXPECTED_SKIPPED = 122
EXPECTED_N_CARDS = 4294
EXPECTED_POOLS = {
    "minion": 256,
    "tier7": 12,
    "hero": 120,
    "spell": 77,
    "trinket": 234,
    "timewarp": 505,
}
EXPECTED_TIMEWARP = {"total": 505, "minions": 456, "spells": 49}
EXPECTED_NEW_FIELDS = {
    "mission": 30,
    "deity": 6,
    "bg_cost": 2,
    "script_data": 1650,
    "resilient_keyword": 10,
}
EXPECTED_DUOS_EXCLUSIONS = ["BG31_242", "BG31_243", "BG31_244"]
EXPECTED_TURNOVER = {
    "minion": {"out": 110, "brand_new_in": 67, "reentry_in": 41},
    "spell": {"out": 9, "brand_new_in": 9, "reentry_in": 4},
}
FORBIDDEN_KEYWORDS = {"BACON_MISSION", "BACON_OLD_GOD", "BACON_OVERRIDE_BG_COST"}

#: 冻结的 37.0.0 表 sha256（本任务不允许变化）
OLD_SHA = {
    "data/bg_anomalies.json": "2dbb2e0a674961cae2ead9a1947d25d02d8b97bbc05d67284824007ccf5a6677",
    "data/bg_cards.json": "a066afce04b6bcf6788495eb2eb7d6b02dc6fb173dc5759d79e244a4e7f0656a",
    "data/bg_dark_gifts.json": "d9897200d89a23e4317e169ae7265b037b27bb91a53f3450f3f23e344874307d",
    "data/bg_heroes.json": "7384fbf762d04aae1b95c562aab96c94c74a9eef49734c532084d906f17e52cd",
    "data/bg_hero_powers.json": "9ca9a17ab8711e6441bb847bdc9c0c5f23ae4b9d29130a7f6d308560e46b2dc7",
    "data/bg_pool_minions.json": "b5a61dbda8920e58af4ccea06c21849d47fedf4343659993f75e76d37dcfb760",
    "data/bg_pool_spells.json": "bfc1c909f45ac9be9466be42c85441c45352e1eb48878fb11b42450a197eface",
    "data/bg_quest_rewards.json": "1f730a9141813da73f0d37214e75402dc2649d5b49a2c415588f8765f37be239",
    "data/bg_summary.json": "647564c04f34d04ac4e6b8bba0d06c8d2574530acdfc029fac50402318a2f123",
    "data/bg_tavern_spells.json": "1585e48b238135878214ebd241b16145d4919fc8e5c00ace6ced21e62be73f34",
    "data/bg_trinkets.json": "9b78ae654013ac3fff8e7d354a3cbfebdc7eba28afd89b672d3afd584667a2f7",
    "data/pool_minion_texts.json": "8804b7610624ad5f8d34e81505ec2692c89e35640092a23754623bb0ba5ed04a",
    "data/p2/cards_37.json": "26e40386c923b90515d8c9b26ae211be02c0741e64798e8b6e46addfa6ed6a55",
}
OLD_CARDS_SHA = "7a02d10794cf80c56fa77b1dd235d49b892c8d3e31c2cf56887f696e2cf922a6"


# ---------------------------------------------------------------------------
# helpers / fixtures
# ---------------------------------------------------------------------------

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_cards_file(path: Path) -> tuple[dict, list[dict]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    head = json.loads(lines[0].replace(',"cards":[', "}"))
    cards = []
    for line in lines[1:]:
        if line.strip() in ("}", "]}", ""):
            continue
        cards.append(json.loads(line.rstrip(",")))
    return head, cards


def run_generator(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(GEN), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=300,
    )


@pytest.fixture(scope="module")
def manifest() -> dict:
    path = P2 / "MANIFEST.json"
    assert path.is_file(), f"缺少产物 {path}（先运行生成器）"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def cards_payload() -> tuple[dict, list[dict]]:
    path = P2 / "cards_372.json"
    assert path.is_file(), f"缺少产物 {path}"
    return load_cards_file(path)


@pytest.fixture(scope="module")
def cards(cards_payload) -> list[dict]:
    return cards_payload[1]


@pytest.fixture(scope="module")
def by_id(cards) -> dict[str, dict]:
    return {c["id"]: c for c in cards}


# ---------------------------------------------------------------------------
# 1) meta / 计数
# ---------------------------------------------------------------------------

def test_manifest_meta_version(manifest):
    meta = manifest["meta"]
    assert meta["client_version"] == CLIENT_VERSION
    assert meta["server_patch"] == SERVER_PATCH
    assert meta["at_baseline"] == f"{AT_BASELINE} (37.0.2)"
    assert meta["count"] == EXPECTED_TOTAL
    assert meta["mapped_count"] == EXPECTED_MAPPED
    assert meta["compat_count"] == EXPECTED_COMPAT
    assert meta["n_cards"] == EXPECTED_N_CARDS
    assert meta["bg_data_dir"] == "data/bg_372"


def test_cards_file_meta(cards_payload):
    head, _cards = cards_payload
    assert head["meta"]["client_version"] == CLIENT_VERSION
    assert head["meta"]["server_patch"] == SERVER_PATCH
    assert head["meta"]["count"] == EXPECTED_TOTAL


def test_cards_count_and_order(cards):
    ids = [c["id"] for c in cards]
    assert len(ids) == EXPECTED_TOTAL
    assert len(set(ids)) == EXPECTED_TOTAL
    assert ids == sorted(ids)


def test_kind_counts(manifest):
    counts = manifest["counts"]
    assert counts["mapped"] == EXPECTED_MAPPED
    assert counts["compat"] == EXPECTED_COMPAT
    assert counts["skipped_37_only"] == EXPECTED_SKIPPED
    assert counts["skipped_by_reason"] == {"anomaly": 108, "ui_button": 14}
    assert counts["by_kind"] == {
        "minion": 2880,
        "spell": 297,
        "hero": 145,
        "hero_power": 178,
        "trinket_lesser": 200,
        "trinket_greater": 220,
        "tavern_spell": 229,
        "quest": 24,
        "quest_reward": 73,
        "dark_gift": 47,
    }


# ---------------------------------------------------------------------------
# 2) 池子
# ---------------------------------------------------------------------------

def test_pool_counts(manifest, cards):
    counts = manifest["counts"]["pools"]
    assert counts == EXPECTED_POOLS
    actual = {
        pool: sum(1 for c in cards if pool in c["pools"])
        for pool in EXPECTED_POOLS
    }
    assert actual == EXPECTED_POOLS


def test_timewarp_505(manifest, cards):
    tw = [c for c in cards if "timewarp" in c["pools"]]
    assert len(tw) == EXPECTED_TIMEWARP["total"]
    assert manifest["timewarp"]["source_tag"] == 4503
    assert manifest["timewarp"]["source_count"] == 505
    assert manifest["timewarp"]["pool_count"] == 505
    assert manifest["checks"]["timewarp"]["missing"] == []
    assert manifest["checks"]["timewarp"]["not_pooled"] == []

    summary = json.loads((BG372 / "bg_summary.json").read_text(encoding="utf-8"))
    tws = summary["timewarped"]
    assert tws["total"] == 505
    assert tws["minions"] == 456
    assert tws["spells"] == 49
    assert tws["pool_minions"] == 456
    assert tws["pool_spells"] == 49
    # timewarped 卡本身不带普通池标记
    assert tws["in_minion_pool"] == 0
    assert tws["in_spell_pool"] == 0


def test_duos_exclusions(manifest, by_id):
    assert manifest["pool_scope"]["excluded_duos_only"]["ids"] == EXPECTED_DUOS_EXCLUSIONS
    for cid in EXPECTED_DUOS_EXCLUSIONS:
        entry = by_id[cid]
        assert entry["pools"] == []
        assert entry["reachable"] is False


def test_bgduo_all_empty(manifest, cards):
    duo = [c for c in cards if "BGDUO" in c["id"]]
    assert len(duo) == 135
    assert all(not c["pools"] for c in duo)
    assert all(c["reachable"] is False for c in duo)
    assert manifest["checks"]["bgduo"]["total_in_table"] == 135
    assert manifest["checks"]["bgduo"]["bad_pool_or_reachable"] == []


def test_naga_policy_recorded(manifest, by_id):
    naga = manifest["pool_scope"]["naga"]
    assert naga["decision"] == "official_pool_tag_D7"
    assert naga["official_pool_tag_ids"] == ["BG31_330"]
    assert naga["excluded_ids"] == []
    entry = by_id["BG31_330"]
    assert entry["pools"] == ["minion"]
    assert entry["reachable"] is True
    assert entry["races"] == ["NAGA", "DEMON"]
    assert entry["tier"] == 1
    assert manifest["counts"]["pools"]["minion"] == 256


def test_trinket_pool_source(manifest):
    trinket = manifest["pool_scope"]["trinket"]
    assert trinket["pool_count"] == 234
    assert "37.0.2" in trinket["source"]


# ---------------------------------------------------------------------------
# 3) 37.2 新 schema 字段
# ---------------------------------------------------------------------------

def test_new_schema_field_counts(manifest):
    assert manifest["counts"]["new_schema_fields"] == EXPECTED_NEW_FIELDS


def test_mission_field(by_id):
    c = by_id["BG37_400"]
    assert c["mission"] is True
    assert c["script_data"] == [1, 2, 1, 0, 0, 0]
    assert "BACON_MISSION" not in c["keywords"]
    assert by_id["BG37_001"]["mission"] is True
    assert by_id["BG37_001"]["script_data"] == [5, 5, 0, 0, 0, 0]


def test_deity_field(by_id):
    assert by_id["BGFYM_000"]["deity"] == 4      # C'Thun
    assert by_id["BGFYM_011"]["deity"] == 4      # Y'Shaarj
    assert by_id["BGFYM_009"]["deity"] == 3      # N'Zoth
    assert by_id["BGFYM_000"]["script_data"] == [4, 0, 0, 0, 0, 0]
    assert "BACON_OLD_GOD" not in by_id["BGFYM_000"]["keywords"]


def test_bg_cost_field(by_id):
    c = by_id["BG37_238"]
    assert c["bg_cost"] == 2
    assert c["cost"] == 2
    assert "BACON_OVERRIDE_BG_COST" not in c["keywords"]


def test_resilient_keyword(by_id):
    for cid in ("BG37_005", "BG37_006", "BG37_008"):
        assert "RESILIENT" in by_id[cid]["keywords"]
    assert "RESILIENT" not in by_id["BG37_007"]["keywords"]


def test_no_forbidden_bacon_keywords(cards):
    bad = [
        (c["id"], k) for c in cards for k in c["keywords"] if k in FORBIDDEN_KEYWORDS
    ]
    assert bad == []


def test_script_data_shape(cards):
    for c in cards:
        if "script_data" in c:
            assert isinstance(c["script_data"], list)
            assert len(c["script_data"]) == 6, c["id"]
            assert all(isinstance(x, int) and x >= 0 for x in c["script_data"])


def test_new_cards_have_script_data(manifest, by_id):
    for cid in manifest["counts"]["new_vs_at_37_0_2"]["added"]:
        assert "script_data" in by_id[cid], cid
        assert len(by_id[cid]["script_data"]) == 6


# ---------------------------------------------------------------------------
# 4) 新卡 / 回归池
# ---------------------------------------------------------------------------

def test_added_and_removed(manifest, by_id):
    nv = manifest["counts"]["new_vs_at_37_0_2"]
    assert nv["added_count"] == 310
    assert nv["removed_count"] == 0
    assert len(nv["added"]) == 310
    assert nv["removed"] == []
    for cid in ("BG37_005", "BG37_001", "BG37_311", "BG37_400",
                "BG37_HERO_300", "BG37_HERO_301p"):
        assert cid in by_id, cid


def test_pool_turnover(manifest, by_id):
    t = manifest["counts"]["pool_turnover"]
    # bg_cards 新增 306（387 新 BG 卡 − 59 附魔 − 22 BGDUO；池内新卡仍是 67+9）
    assert t["new_bg_cards"] == 306
    for key in ("minion", "spell"):
        for field, expected in EXPECTED_TURNOVER[key].items():
            assert t[key][field] == expected, (key, field)
    assert len(t["reentry_minion_ids"]) == 41
    assert len(t["reentry_spell_ids"]) == 4
    assert len(t["out_minion_ids"]) == 110
    assert len(t["out_spell_ids"]) == 9
    for cid in t["reentry_minion_ids"]:
        assert "minion" in by_id[cid]["pools"], cid
    for cid in t["reentry_spell_ids"]:
        assert "spell" in by_id[cid]["pools"], cid


def test_script_ids_all_resolve(manifest):
    assert manifest["checks"]["ok"] is True
    assert manifest["script_ids"]["missing"] == []
    assert manifest["script_ids"]["counts"]["union"] > 0


# ---------------------------------------------------------------------------
# 5) 中文 / index_map
# ---------------------------------------------------------------------------

def test_card_zhcn(cards):
    zh = json.loads((P2 / "card_zhcn_372.json").read_text(encoding="utf-8"))
    assert len(zh) == EXPECTED_TOTAL
    assert all("n" in v and "t" in v for v in zh.values())
    # 新池 67+9 张中文名/文本必须非空
    for c in cards:
        if "minion" in c["pools"] or "spell" in c["pools"]:
            if c["id"].startswith("BG37_"):
                assert zh[c["id"]]["n"], c["id"]
                assert zh[c["id"]]["t"], c["id"]


def test_index_map(manifest):
    im = json.loads((P2 / "index_map.json").read_text(encoding="utf-8"))
    assert im["schema"] == "hsbg.card_index_map.v1"
    assert im["old"]["count"] == 3983
    assert im["new"]["count"] == EXPECTED_TOTAL
    assert im["old"]["sha256"] == OLD_CARDS_SHA
    assert len(im["rows"]) == 3983
    assert len(im["new_rows"]) == EXPECTED_TOTAL
    stats = im["stats"]
    assert stats["added"] == 310
    assert stats["removed"] == 0
    assert stats["moved"] == 3434
    assert stats["new_ids_at_or_above_4096"] == 197
    assert stats["new_n_cards"] == EXPECTED_N_CARDS
    # 新表 sha 必须指向 cards_372.json 本体
    assert im["new"]["sha256"] == sha256_file(P2 / "cards_372.json")


# ---------------------------------------------------------------------------
# 6) 旧冻结表不变 / 可复现
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("rel,expected", sorted(OLD_SHA.items()))
def test_old_frozen_tables_unchanged(rel, expected):
    path = ROOT / rel
    assert path.is_file(), path
    assert sha256_file(path) == expected, f"{rel} 被改动"


def test_generator_repeat_runs_byte_identical(tmp_path_factory):
    out1 = tmp_path_factory.mktemp("p2_372_run1")
    out2 = tmp_path_factory.mktemp("p2_372_run2")
    for out in (out1, out2):
        result = run_generator("--out", str(out))
        assert result.returncode == 0, result.stderr + result.stdout
    names = ["cards_372.json", "MANIFEST.json", "index_map.json", "card_zhcn_372.json"]
    for name in names:
        assert (out1 / name).read_bytes() == (out2 / name).read_bytes(), name
        assert (out1 / name).read_bytes() == (P2 / name).read_bytes(), name


def test_check_passes_on_committed_outputs():
    result = run_generator("--check")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "byte-identical" in result.stdout


def test_check_fails_on_tampered_output(tmp_path):
    for name in ("cards_372.json", "MANIFEST.json", "index_map.json", "card_zhcn_372.json"):
        shutil.copy2(P2 / name, tmp_path / name)
    (tmp_path / "cards_372.json").write_text('{"meta":{},"cards":[]}\n', encoding="utf-8")
    result = run_generator("--check", "--out", str(tmp_path))
    assert result.returncode != 0
    assert "不一致" in result.stdout or "FAILED" in result.stdout


def test_manifest_outputs_sha256(manifest):
    for name, expected in manifest["outputs_sha256"].items():
        assert sha256_file(P2 / name) == expected, name
