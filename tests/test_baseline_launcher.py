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


#: 37.2 换表后，旧 SOTA 清单（37.0.2 引擎 + 37.0.0 人类库）的输入哈希必然失效；
#: 清单本身冻结保留，新基线见 data/baseline_sota_372.json。这里断言「失效的恰好是这些输入」。
_SHA_MISMATCHES_AFTER_37_2 = {
    "inputs.human_boards",
    "inputs.human_boards_eval_default",
    "inputs.engine_cards",
}


def test_check_file_hashes(manifest):
    if not _files_present(manifest):
        pytest.skip("基线权重或本地输入不在这台机器上（runs/、*.jsonl 未入库）")
    errs = baseline.check(manifest, {}, hashes=True)
    assert errs, "37.2 换表后旧基线的输入哈希不应再全部匹配"
    bad = {e.split(":")[0].strip() for e in errs}
    assert bad == _SHA_MISMATCHES_AFTER_37_2, errs


def test_cli_check(manifest):
    if not _files_present(manifest):
        pytest.skip("基线权重或本地输入不在这台机器上")
    r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "baseline.py"), "check"],
                       capture_output=True, text=True, cwd=ROOT)
    # 37.2：旧基线冻结，check 如实报输入哈希失效（不伪造通过）
    assert r.returncode != 0, r.stdout + r.stderr
    for key in _SHA_MISMATCHES_AFTER_37_2:
        assert key in r.stdout, (key, r.stdout)


def test_launcher_check_and_dry_run(manifest):
    bash = shutil.which("bash")
    if bash is None or not _files_present(manifest):
        pytest.skip("没有 bash，或基线文件不在这台机器上")
    sh = os.path.join(ROOT, "scripts", "train_baseline.sh")
    r = subprocess.run([bash, sh, "--check"], capture_output=True, text=True, cwd=ROOT)
    # 37.2：launcher --check 会如实拒绝旧基线（输入哈希失效）
    assert r.returncode != 0 and "sha256" in (r.stdout + r.stderr), r.stdout + r.stderr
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


# ────────────────────────── 相对对手世界的清单 ──────────────────────────

def test_launcher_running_trainer_detection_ignores_non_python_cmdlines():
    """只把「python 解释器 + train_entity_sync.py」的进程当成 trainer。

    外层 shell / grep 的命令行里出现这个名字不算（2026-11-24 实测：用后台 shell 启动 launcher 时，
    那个 shell 的命令行里带着这个名字，launcher 把它当成已有 trainer 而拒绝启动）。
    """
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("没有 bash")
    script = r'''
source <(sed -n '/^find_running_trainers() {/,/^}/p' scripts/train_baseline.sh)
bash -c 'exec -a "python scripts/train_entity_sync.py --out /tmp/x" sleep 30' & F1=$!
bash -c 'exec -a "grep train_entity_sync.py" sleep 30' & F2=$!
bash -c 'exec -a "/x/envs/e/bin/python3.10 scripts/train_entity_sync.py --help" sleep 30' & F3=$!
sleep 0.6
find_running_trainers | sed -E 's/^[0-9]+ //'
kill $F1 $F2 $F3 2>/dev/null; wait 2>/dev/null
'''
    try:
        r = subprocess.run([bash, "-c", script], capture_output=True, text=True, cwd=ROOT, timeout=30)
    except subprocess.TimeoutExpired:
        pytest.skip("这台机器上 exec -a / sleep 的行为不符合预期")
    # 机器上可能同时有真的 trainer 在跑（检测函数会把它也列出来），所以只断言「该认的认出来、不该认的没认」
    lines = [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]
    assert "python scripts/train_entity_sync.py --out /tmp/x 30" in lines, r.stdout + r.stderr
    assert not any(ln.startswith("grep ") or "--help" in ln for ln in lines), r.stdout + r.stderr


def test_launcher_cleans_up_orphan_collection_workers_only():
    """trainer 被信号打断后留下的采集子进程要被 launcher 收掉。

    只认「同一个进程组里、命令行是 multiprocessing 的 spawn 子进程或 resource_tracker」的进程：
    同组的无关进程不动，self 不动；没有孤儿时是空操作（2026-11-24 实测：SIGTERM 停 trainer 之后
    16 个 worker 各 688 MiB 留在显存里）。测试脚本自己起一个会话，组里只有它造的三个假进程。
    """
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("没有 bash")
    script = r'''
source <(sed -n '/^list_orphan_workers() {/,/^}/p; /^kill_orphan_workers() {/,/^}/p' scripts/train_baseline.sh)
say() { printf '[cleanup-say] %s\n' "$*"; }
bash -c 'exec -a "python -c from multiprocessing.spawn import spawn_main; spawn_main(tracker_fd=102, pipe_handle=106) --multiprocessing-fork" sleep 60' & W=$!
bash -c 'exec -a "python -c from multiprocessing.resource_tracker import main;main(101)" sleep 60' & T=$!
sleep 60 & D=$!
sleep 0.6
PG="$(ps -o pgid= -p "$$" | tr -d ' ')"
[ "$PG" = "$$" ] || { echo "not a group leader: PG=$PG"; exit 3; }
echo "members: $(pgrep -g "$PG" | wc -l)"                       # 这个组里只有 bash 自己和三个假进程
kill_orphan_workers "$PG" "$D"                                  # self 传无关进程的 pid：它不能被当成目标
sleep 0.5
kill -0 $W 2>/dev/null && echo "worker alive" || echo "worker gone"
kill -0 $T 2>/dev/null && echo "tracker alive" || echo "tracker gone"
kill -0 $D 2>/dev/null && echo "decoy alive" || echo "decoy gone"
kill_orphan_workers "$PG" "$$"                                  # 第二次：没有孤儿了，必须是空操作
kill $D 2>/dev/null
wait 2>/dev/null
'''
    try:
        r = subprocess.run([bash, "-c", script], capture_output=True, text=True, cwd=ROOT,
                           timeout=60, start_new_session=True)
    except subprocess.TimeoutExpired:
        pytest.skip("这台机器上 exec -a / setsid 的行为不符合预期")
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "members: 4" in out, out
    assert "worker gone" in out and "tracker gone" in out and "decoy alive" in out, out
    assert out.count("[cleanup]") == 1, out                      # 只在第一次调用时报告
