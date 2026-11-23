"""训练基线（``data/baseline_sota.json`` + ``scripts/baseline.py`` + ``scripts/train_baseline.sh``）契约测试。

保证三件事：
1. 清单里的命令就是 SOTA run 记录的那条命令（入口、342 项参数）；
2. 渲染只允许改写 ``allowed_overrides``，其余参数一律取基线值；
3. 清单里各文件的 sha256 与磁盘一致（文件不在本机时跳过），launcher 的 ``--check`` 能通过。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from scripts import baseline  # noqa: E402

MANIFEST = os.path.join(ROOT, "data", "baseline_sota.json")


@pytest.fixture(scope="module")
def manifest():
    return baseline.load_manifest(MANIFEST)


def test_manifest_shape(manifest):
    assert manifest["schema"] == "hsbg.baseline.v1"
    cmd = manifest["recipe"]["command"]
    assert cmd[0] == baseline.ENTRY
    assert len(manifest["recipe"]["args"]) == 342
    assert len(cmd) > 500
    # 基线配方的几个关键取值，写死在这里防止清单被悄悄改掉
    args = manifest["recipe"]["args"]
    assert args["sims"] == 0 and args["lockstep"] == 1
    assert args["frozen_seats"] == 2 and args["opponent"] == "bot"
    assert args["move_guard"] == 0 and args["anchor_beta"] == 0 and args["anchor_iterations"] == 0
    assert args["human_board_seats"] == 5 and args["human_board_sample"] == "p75"
    assert args["human_board_fidelity"] == "full" and args["human_board_p"] == 0.9
    assert args["forced_upgrade"] == 0 and args["comp_buy_bias"] == 0 and args["comp_plan_w"] == 0
    assert args["bc_coef"] == 0 and args["dpo_coef"] == 0 and args["pi_coef"] == 0
    assert args["lr"] == 3e-06 and args["lam"] == 0.995 and args["clip"] == 0.2


def test_env_pins_cap_and_ban(manifest):
    env = {k: v["value"] for k, v in manifest["recipe"]["env"].items()}
    assert env["HSBRSIM_BAN_TRINKETS"] == "BG36_MagicItem_414"
    assert env["HSBRSIM_HUMAN_BOARD_CAP_JSON"] == "data/b13_model_p90.json"
    assert env["HSBRSIM_HUMAN_BOARD_CAP_FACTOR"] == "1.15"
    # 每一项都要写明证据等级
    for name, ent in manifest["recipe"]["env"].items():
        assert ent["evidence"], name


def test_render_without_overrides_is_manifest_command(manifest):
    assert baseline.render(manifest, {}) == manifest["recipe"]["command"]


def test_render_overrides_touch_only_allowed_flags(manifest):
    over = {
        "--checkpoint": "runs/x/model.pt", "--trainer-state": "", "--frozen-opponent": "a.pt,b.pt",
        "--out": "runs/y", "--seed": "7", "--stop-at-decisions": "1000000", "--minutes": "60",
        "--device": "cuda:3", "--gpus": "0,1", "--processes": "8", "--threads": "2", "--eval-device": "cuda:4",
    }
    cmd = baseline.render(manifest, over)
    assert cmd[0] == baseline.ENTRY
    changed = set(baseline.diff_flags(manifest["recipe"]["command"], cmd))
    # 只有取值真的变了的覆盖项才会出现在差异里（本例中 --trainer-state 本来就是空串）
    assert changed == set(over) - {"--trainer-state"}
    got = {g[0]: tuple(g[1:]) for g in baseline.parse_command(cmd[1:])}
    for flag, value in over.items():
        assert got[flag] == (value,)
    # fresh optimizer 时 --trainer-state 后面跟的是空字符串，而不是把参数吞掉
    i = cmd.index("--trainer-state")
    assert cmd[i + 1] == "" and cmd[i + 2].startswith("--")


def test_render_rejects_flags_outside_allowed_list(manifest):
    with pytest.raises(SystemExit):
        baseline.render(manifest, {"--anchor-beta": "0.5"})


def test_check_command_consistency_without_hashes(manifest):
    assert baseline.check(manifest, {}, hashes=False) == []
    assert baseline.check(manifest, {"--out": "runs/z", "--seed": "1"}, hashes=False) == []


def _files_present(manifest):
    return all(os.path.exists(os.path.join(ROOT, e["path"]))
               for section in ("files", "inputs") for e in manifest[section].values())


def test_check_file_hashes(manifest):
    if not _files_present(manifest):
        pytest.skip("基线权重或本地输入不在这台机器上（runs/、*.jsonl 未入库）")
    assert baseline.check(manifest, {}, hashes=True) == []


def test_cli_check(manifest):
    if not _files_present(manifest):
        pytest.skip("基线权重或本地输入不在这台机器上")
    r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "baseline.py"), "check"],
                       capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0, r.stdout + r.stderr


def test_launcher_check_and_dry_run(manifest):
    bash = shutil.which("bash")
    if bash is None or not _files_present(manifest):
        pytest.skip("没有 bash，或基线文件不在这台机器上")
    sh = os.path.join(ROOT, "scripts", "train_baseline.sh")
    r = subprocess.run([bash, sh, "--check"], capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0, r.stdout + r.stderr
    env = dict(os.environ, OUT="runs/_baseline_dry_run", SEED="1", STOP_DECISIONS="1000000",
               HSBRSIM_FORCE_UPGRADE="1", HSBG_TIER_UPGRADE_DISCOUNT="5")
    # dry-run 不创建目录、不训练；继承来的 HSBRSIM_FORCE_UPGRADE=1 必须被白名单覆盖回 0
    r = subprocess.run([bash, sh, "--dry-run"], capture_output=True, text=True, cwd=ROOT, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "HSBRSIM_FORCE_UPGRADE=0" in r.stdout
    assert "--anchor-beta 0 " in r.stdout.replace("\\", "")
    assert not os.path.exists(os.path.join(ROOT, "runs", "_baseline_dry_run"))
    with open(MANIFEST, encoding="utf-8") as f:
        assert json.load(f)["recipe"]["command"][0] == baseline.ENTRY
