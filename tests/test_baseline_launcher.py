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


# ────────────────────────── 相对对手世界的清单 ──────────────────────────

REL_MANIFEST = os.path.join(ROOT, "data", "baseline_relative_world.json")


def _relative_files_present(rel: dict) -> bool:
    for section in ("files", "inputs"):
        for ent in rel[section].values():
            if not os.path.exists(os.path.join(ROOT, ent["path"])):
                return False
    return True


def test_relative_manifest_is_mechanically_derived_from_sota(manifest):
    """派生清单 = SOTA 命令 + diff_from_sota 列出的改动；PPO 的 iteration 大小不变；没有封顶环境变量。"""
    from scripts import build_relative_manifest as BRM
    if not os.path.isfile(REL_MANIFEST):
        pytest.skip("data/baseline_relative_world.json 还没有生成")
    rel = baseline.load_manifest(REL_MANIFEST)
    assert rel["schema"] == "hsbg.baseline.v1" and rel["derived_from"]["path"] == "data/baseline_sota.json"
    # 重算一遍与入库的文件逐项相同（--check 的同一逻辑）
    assert BRM.build() == rel
    sota_cmd, rel_cmd = manifest["recipe"]["command"], rel["recipe"]["command"]
    changed = set(baseline.diff_flags(sota_cmd, rel_cmd))
    listed = {c["flag"] for c in rel["derived_from"]["diff_from_sota"]["changed"]}
    assert changed == listed
    assert baseline.render(rel, {}) == list(rel_cmd)
    sota_args, rel_args = baseline.parse_command(sota_cmd[1:]), baseline.parse_command(rel_cmd[1:])
    get = lambda pairs, flag: next((g[1:] for g in pairs if g[0] == flag), None)  # noqa: E731
    # 优化器与 iteration 大小不变
    for flag in ("--games", "--minibatch", "--grad-accum", "--lr", "--clip", "--target-kl", "--lam",
                 "--gamma", "--entropy-coef", "--epochs", "--frozen-seats", "--human-board-seats",
                 "--human-board-p", "--human-board-sample", "--human-board-fidelity",
                 "--human-board-fast-inject"):
        assert get(sota_args, flag) == get(rel_args, flag), flag
    # 相对对手世界的关键取值
    assert get(rel_args, "--human-board-split") == ["train,calibration"]
    assert get(rel_args, "--human-board-strength-table") == ["data/relative_world_init_table.json"]
    assert get(rel_args, "--human-board-seat-multipliers") == ["0.7,0.9,1.1,1.3,1.5"]
    assert get(rel_args, "--human-board-seat-mult-shuffle") == ["1"]
    assert get(rel_args, "--human-board-strength-cold-start") == ["4"]
    assert get(rel_args, "--stop-at-decisions") == ["100000000"]
    assert get(rel_args, "--frozen-seats-use-checkpoint") == ["0"]
    # 封顶的三个环境变量不在清单里（与目标强度模式互斥），并登记为必须 unset
    env = set(rel["recipe"]["env"])
    assert not env & {"HSBRSIM_HUMAN_BOARD_CAP_JSON", "HSBRSIM_HUMAN_BOARD_CAP_FACTOR",
                      "HSBRSIM_HUMAN_BOARD_CAP_FLOOR"}
    assert set(manifest["recipe"]["env"]) - env == {
        "HSBRSIM_HUMAN_BOARD_CAP_JSON", "HSBRSIM_HUMAN_BOARD_CAP_FACTOR",
        "HSBRSIM_HUMAN_BOARD_CAP_FLOOR"}
    assert {"HSBRSIM_HUMAN_BOARD_CAP_JSON", "HSBRSIM_HUMAN_BOARD_CAP_FACTOR",
            "HSBRSIM_HUMAN_BOARD_CAP_FLOOR"} <= set(rel["recipe"]["env_unset"])
    assert rel["recipe"]["block_defaults"] == {"stop_at_decisions": 100000000, "minutes": 1440.0}
    assert rel["recipe"]["allowed_overrides"] == manifest["recipe"]["allowed_overrides"]


def test_relative_manifest_check_and_launcher_dry_run(manifest):
    rel = baseline.load_manifest(REL_MANIFEST)
    if not _relative_files_present(rel):
        pytest.skip("起点权重或本地输入不在这台机器上")
    assert baseline.check(rel, {}, hashes=True) == []
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("没有 bash")
    sh = os.path.join(ROOT, "scripts", "train_baseline.sh")
    env = dict(os.environ, MANIFEST="data/baseline_relative_world.json", OUT="runs/_relative_dry_run",
               SEED="210001", HSBRSIM_HUMAN_BOARD_CAP_FACTOR="9")
    r = subprocess.run([bash, sh, "--dry-run"], capture_output=True, text=True, cwd=ROOT, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    # 预算默认值来自清单；继承来的封顶变量被清掉（清单里没有它，也就不会再导出）
    assert "STOP_DECISIONS=100000000  MINUTES=1440" in r.stdout
    assert "HSBRSIM_HUMAN_BOARD_CAP" not in r.stdout
    flat = r.stdout.replace("\\", "")
    assert "--human-board-strength-table data/relative_world_init_table.json" in flat
    assert "--frozen-seats-use-checkpoint 0" in flat
    assert not os.path.exists(os.path.join(ROOT, "runs", "_relative_dry_run"))
    # 显式的 STOP_DECISIONS / MINUTES 优先于清单
    env.update(STOP_DECISIONS="1000000", MINUTES="30")
    r = subprocess.run([bash, sh, "--dry-run"], capture_output=True, text=True, cwd=ROOT, env=env)
    assert r.returncode == 0 and "STOP_DECISIONS=1000000  MINUTES=30" in r.stdout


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


def test_ratchet_manifest_extends_the_fixed_one_by_the_ratchet_flags_only(manifest):
    """棘轮清单 = fixed 的全部改动 + 5 个棘轮参数；两份清单都由 SOTA 机械派生。"""
    from scripts import build_relative_manifest as BRM
    rel_path = os.path.join(ROOT, "data", "baseline_ratchet.json")
    fixed_path = os.path.join(ROOT, "data", "baseline_fixed_reference.json")     # REL_MANIFEST 是跑步机清单
    if not (os.path.isfile(rel_path) and os.path.isfile(fixed_path)):
        pytest.skip("派生清单还没有生成")
    rat, fixed = baseline.load_manifest(rel_path), baseline.load_manifest(fixed_path)
    assert BRM.build(variant="ratchet") == rat and BRM.build(variant="fixed") == fixed
    assert rat["variant"] == "ratchet" and rat["recipe"]["allowed_overrides"] == manifest["recipe"]["allowed_overrides"]
    rc, fc = rat["recipe"]["command"], fixed["recipe"]["command"]
    changed = set(baseline.diff_flags(fc, rc))
    assert changed == {"--human-board-ratchet-table", "--human-board-ratchet-every",
                       "--human-board-ratchet-rank", "--human-board-ratchet-step",
                       "--human-board-ratchet-max-s"}
    get = lambda cmd, flag: next((g[1:] for g in baseline.parse_command(cmd[1:]) if g[0] == flag), None)  # noqa: E731
    assert get(rc, "--human-board-ratchet-table") == ["data/human_reference_p50.json"]
    assert get(rc, "--human-board-strength-halflife") == ["0"]            # 棘轮要求固定基准表
    assert rat["inputs"]["reference_table"]["path"] == "data/relative_world_floor_cap115.json"
    assert rat["inputs"]["human_reference"]["path"] == "data/human_reference_p50.json"
    # 人类表就是评测里「人类参照阶梯」的参考表：训练的上端与评测的尺子是同一条曲线
    href = json.load(open(os.path.join(ROOT, "data", "human_reference_p50.json"), encoding="utf-8"))
    assert href["p90"]["12"] == pytest.approx(4458.0) and href["p90"]["14"] == pytest.approx(21136.0)
    if _relative_files_present(rat):
        assert baseline.check(rat, {}, hashes=True) == []


def test_ratchet10_manifest_differs_from_ratchet_by_the_window_only(manifest):
    """ratchet10（现行）= ratchet，只把判定窗口从 20 轮改成 10 轮；评测阶梯是人类参照的 7 席版。"""
    from scripts import build_relative_manifest as BRM
    paths = {v: os.path.join(ROOT, "data", f"baseline_{v}.json") for v in ("ratchet", "ratchet10")}
    if not all(os.path.isfile(p) for p in paths.values()):
        pytest.skip("派生清单还没有生成")
    docs = {v: baseline.load_manifest(p) for v, p in paths.items()}
    for v, d in docs.items():
        assert BRM.build(variant=v) == d
        assert d["recipe"]["allowed_overrides"] == manifest["recipe"]["allowed_overrides"]
    rc = {v: d["recipe"]["command"] for v, d in docs.items()}
    assert set(baseline.diff_flags(rc["ratchet"], rc["ratchet10"])) == {"--human-board-ratchet-every"}
    get = lambda cmd, flag: next((g[1:] for g in baseline.parse_command(cmd[1:]) if g[0] == flag), None)  # noqa: E731
    assert get(rc["ratchet"], "--human-board-ratchet-every") == ["20"]
    assert get(rc["ratchet10"], "--human-board-ratchet-every") == ["10"]
    assert get(rc["ratchet10"], "--games") == ["768"]
    r10 = docs["ratchet10"]
    assert r10["inputs"] == docs["ratchet"]["inputs"] and r10["files"] == docs["ratchet"]["files"]
    assert r10["recipe"]["env"] == docs["ratchet"]["recipe"]["env"]
    lad = r10["eval"]["ladder"]["args"]
    assert "--reference-table data/human_reference_p50.json" in lad and "--human-board-seats 7" in lad
    assert "--compare runs/eval_v2/d0_human7/ladder.json" in lad
    if _relative_files_present(r10):
        assert baseline.check(r10, {}, hashes=True) == []


def test_ratchet10_floor30_manifest_differs_from_ratchet10_by_the_floor_only(manifest):
    """ratchet10_floor30（棘轮 stage 的第三段）= ratchet10 + s 的下限 0.30，只差一个参数。"""
    from scripts import build_relative_manifest as BRM
    names = ("ratchet10", "ratchet10_floor30")
    paths = {v: os.path.join(ROOT, "data", f"baseline_{v}.json") for v in names}
    if not all(os.path.isfile(p) for p in paths.values()):
        pytest.skip("派生清单还没有生成")
    docs = {v: baseline.load_manifest(p) for v, p in paths.items()}
    for v, d in docs.items():
        assert BRM.build(variant=v) == d
        assert d["recipe"]["allowed_overrides"] == manifest["recipe"]["allowed_overrides"]
    rc = {v: d["recipe"]["command"] for v, d in docs.items()}
    assert set(baseline.diff_flags(rc["ratchet10"], rc["ratchet10_floor30"])) == {"--human-board-ratchet-min-s"}
    get = lambda cmd, flag: next((g[1:] for g in baseline.parse_command(cmd[1:]) if g[0] == flag), None)  # noqa: E731
    assert get(rc["ratchet10_floor30"], "--human-board-ratchet-min-s") == ["0.30"]
    assert get(rc["ratchet10_floor30"], "--human-board-ratchet-every") == ["10"]
    assert get(rc["ratchet10_floor30"], "--human-board-ratchet-max-s") == ["1.0"]
    f30 = docs["ratchet10_floor30"]
    assert f30["inputs"] == docs["ratchet10"]["inputs"] and f30["files"] == docs["ratchet10"]["files"]
    assert f30["recipe"]["env"] == docs["ratchet10"]["recipe"]["env"] and f30["eval"] == docs["ratchet10"]["eval"]
    if _relative_files_present(f30):
        assert baseline.check(f30, {}, hashes=True) == []


def test_ratchet_f30_lr40_manifest_differs_from_floor30_by_lr_and_horizon_only(manifest):
    """ratchet_f30_lr40（学习率试跑）= ratchet10_floor30 + lr 4e-5 + 按块长设的退火，只差两个参数。"""
    from scripts import build_relative_manifest as BRM
    names = ("ratchet10_floor30", "ratchet_f30_lr40")
    paths = {v: os.path.join(ROOT, "data", f"baseline_{v}.json") for v in names}
    if not all(os.path.isfile(p) for p in paths.values()):
        pytest.skip("派生清单还没有生成")
    docs = {v: baseline.load_manifest(p) for v, p in paths.items()}
    for v, d in docs.items():
        assert BRM.build(variant=v) == d
    rc = {v: d["recipe"]["command"] for v, d in docs.items()}
    assert set(baseline.diff_flags(rc["ratchet10_floor30"], rc["ratchet_f30_lr40"])) == {"--lr", "--max-updates"}
    get = lambda cmd, flag: next((g[1:] for g in baseline.parse_command(cmd[1:]) if g[0] == flag), None)  # noqa: E731
    assert get(rc["ratchet_f30_lr40"], "--lr") == ["4e-5"] and get(rc["ratchet_f30_lr40"], "--max-updates") == ["180"]
    assert get(rc["ratchet_f30_lr40"], "--lr-min-ratio") == ["0.5"]
    assert get(rc["ratchet_f30_lr40"], "--human-board-ratchet-min-s") == ["0.30"]
    # 学习率 4e-5 配的退火长度是 180 个 iteration：按每步约 16.6 万个决策正好 30M
    lr40 = docs["ratchet_f30_lr40"]
    assert lr40["inputs"] == docs["ratchet10_floor30"]["inputs"] and lr40["eval"] == docs["ratchet10_floor30"]["eval"]
    if _relative_files_present(lr40):
        assert baseline.check(lr40, {}, hashes=True) == []


def test_ratchet_f30_lr30_manifest_differs_from_lr40_by_lr_only(manifest):
    """ratchet_f30_lr30（现行试跑）= ratchet_f30_lr40，只差学习率（4e-5 的冒烟偏热）。"""
    from scripts import build_relative_manifest as BRM
    names = ("ratchet_f30_lr40", "ratchet_f30_lr30")
    paths = {v: os.path.join(ROOT, "data", f"baseline_{v}.json") for v in names}
    if not all(os.path.isfile(p) for p in paths.values()):
        pytest.skip("派生清单还没有生成")
    docs = {v: baseline.load_manifest(p) for v, p in paths.items()}
    for v, d in docs.items():
        assert BRM.build(variant=v) == d
    rc = {v: d["recipe"]["command"] for v, d in docs.items()}
    assert set(baseline.diff_flags(rc["ratchet_f30_lr40"], rc["ratchet_f30_lr30"])) == {"--lr"}
    get = lambda cmd, flag: next((g[1:] for g in baseline.parse_command(cmd[1:]) if g[0] == flag), None)  # noqa: E731
    assert get(rc["ratchet_f30_lr30"], "--lr") == ["3e-5"] and get(rc["ratchet_f30_lr30"], "--max-updates") == ["180"]
    lr30 = docs["ratchet_f30_lr30"]
    assert lr30["inputs"] == docs["ratchet_f30_lr40"]["inputs"] and lr30["eval"] == docs["ratchet_f30_lr40"]["eval"]
    if _relative_files_present(lr30):
        assert baseline.check(lr30, {}, hashes=True) == []


def test_human_shape_manifest_differs_from_lr30_by_the_world_shape_only(manifest):
    """human_shape_lr30（现行试跑）= ratchet_f30_lr30 换成人类形状的世界：基准表、席位倍率、去掉 s 的下限、
    加 --human-board-resolve-pending；学习率与批量不变。"""
    from scripts import build_relative_manifest as BRM
    names = ("ratchet_f30_lr30", "human_shape_lr30")
    paths = {v: os.path.join(ROOT, "data", f"baseline_{v}.json") for v in names}
    if not all(os.path.isfile(p) for p in paths.values()):
        pytest.skip("派生清单还没有生成")
    docs = {v: baseline.load_manifest(p) for v, p in paths.items()}
    for v, d in docs.items():
        assert BRM.build(variant=v) == d
    rc = {v: d["recipe"]["command"] for v, d in docs.items()}
    assert set(baseline.diff_flags(rc["ratchet_f30_lr30"], rc["human_shape_lr30"])) == {
        "--human-board-strength-table", "--human-board-seat-multipliers", "--human-board-ratchet-min-s",
        "--human-board-resolve-pending"}
    get = lambda cmd, flag: next((g[1:] for g in baseline.parse_command(cmd[1:]) if g[0] == flag), None)  # noqa: E731
    h = rc["human_shape_lr30"]
    assert get(h, "--human-board-strength-table") == ["data/human_shape_base_l60.json"]
    assert get(h, "--human-board-seat-multipliers") == ["0.5,0.7,0.9,1.1,1.3"]
    assert get(h, "--human-board-ratchet-min-s") is None
    assert get(h, "--human-board-resolve-pending") == ["3"]
    assert get(h, "--human-board-ratchet-table") == ["data/human_reference_p50.json"]
    assert get(h, "--lr") == ["3e-5"] and get(h, "--max-updates") == ["180"]
    hs = docs["human_shape_lr30"]
    assert hs["inputs"]["shape_base"]["path"] == "data/human_shape_base_l60.json"
    assert "--human-board-resolve-pending 3" in hs["eval"]["ladder"]["args"]       # 修正口径的尺子
    if _relative_files_present(hs):
        assert baseline.check(hs, {}, hashes=True) == []


def test_shape_manifest_differs_from_lr30_by_the_shaping_flags_only(manifest):
    """ratchet_f30_lr30_shape（D-20261124-15 的 A/B 臂）= ratchet_f30_lr30 + 战团强度的势函数塑形 + 世界固定在 s = 0.30。"""
    from scripts import build_relative_manifest as BRM
    names = ("ratchet_f30_lr30", "ratchet_f30_lr30_shape")
    paths = {v: os.path.join(ROOT, "data", f"baseline_{v}.json") for v in names}
    if not all(os.path.isfile(p) for p in paths.values()):
        pytest.skip("派生清单还没有生成")
    docs = {v: baseline.load_manifest(p) for v, p in paths.items()}
    for v, d in docs.items():
        assert BRM.build(variant=v) == d
    rc = {v: d["recipe"]["command"] for v, d in docs.items()}
    assert set(baseline.diff_flags(rc["ratchet_f30_lr30"], rc["ratchet_f30_lr30_shape"])) == {
        "--shaping-coef", "--shaping-w-tier", "--human-board-ratchet-max-s"}
    get = lambda cmd, flag: next((g[1:] for g in baseline.parse_command(cmd[1:]) if g[0] == flag), None)  # noqa: E731
    sh = rc["ratchet_f30_lr30_shape"]
    assert get(sh, "--shaping-coef") == ["5e-4"] and get(sh, "--shaping-w-tier") == ["0.0"]
    assert get(sh, "--shaping-w-str") == ["1.0"] and get(sh, "--shaping-mode") == ["sigma"]
    # 塑形只开强度项：终局强度项、升本目标奖励、其它奖励项都是 0；名次效用系数不变
    for flag in ("--terminal-strength-coef", "--tier-target-coef", "--upgrade-reward", "--strength-reward-coef",
                 "--hightier-buy-reward", "--t5plus-stat-reward"):
        assert get(sh, flag) == ["0.0"], flag
    assert get(sh, "--rank-utility-coef") == ["1.0"] and get(sh, "--gamma") == ["1.0"]
    assert get(sh, "--human-board-ratchet-max-s") == ["0.30"] and get(sh, "--human-board-ratchet-min-s") == ["0.30"]
    # 起点权重、世界、学习率与 D-20261124-12 的块相同
    for flag in ("--human-board-strength-table", "--human-board-ratchet-min-s", "--human-board-seat-multipliers", "--lr", "--max-updates"):
        assert get(sh, flag) == get(rc["ratchet_f30_lr30"], flag), flag
    assert "--human-board-resolve-pending 3" in docs["ratchet_f30_lr30_shape"]["eval"]["ladder"]["args"]
    if _relative_files_present(docs["ratchet_f30_lr30_shape"]):
        assert baseline.check(docs["ratchet_f30_lr30_shape"], {}, hashes=True) == []
    # 第一版只跑了冒烟、没有通过：清单里写明已停用
    assert "已停用" in docs["ratchet_f30_lr30_shape"]["status"]


def test_direct_manifest_differs_from_shape_by_mode_and_credit_only(manifest):
    """ratchet_f30_lr30_direct（D-20261124-15 修订，现行试跑）= ratchet_f30_lr30_shape + Φ 取「拥有的强度」+ 直接记分。
    对 D-20261124-12 的块（对照）只多塑形一项、世界固定在 s = 0.30。"""
    from scripts import build_relative_manifest as BRM
    names = ("ratchet_f30_lr30", "ratchet_f30_lr30_shape", "ratchet_f30_lr30_direct")
    paths = {v: os.path.join(ROOT, "data", f"baseline_{v}.json") for v in names}
    if not all(os.path.isfile(p) for p in paths.values()):
        pytest.skip("派生清单还没有生成")
    docs = {v: baseline.load_manifest(p) for v, p in paths.items()}
    for v, d in docs.items():
        assert BRM.build(variant=v) == d
    rc = {v: d["recipe"]["command"] for v, d in docs.items()}
    assert set(baseline.diff_flags(rc["ratchet_f30_lr30_shape"], rc["ratchet_f30_lr30_direct"])) == {
        "--shaping-mode", "--shaping-credit"}
    assert set(baseline.diff_flags(rc["ratchet_f30_lr30"], rc["ratchet_f30_lr30_direct"])) == {
        "--shaping-coef", "--shaping-w-tier", "--human-board-ratchet-max-s", "--shaping-mode", "--shaping-credit"}
    get = lambda cmd, flag: next((g[1:] for g in baseline.parse_command(cmd[1:]) if g[0] == flag), None)  # noqa: E731
    d = rc["ratchet_f30_lr30_direct"]
    assert get(d, "--shaping-mode") == ["owned"] and get(d, "--shaping-credit") == ["direct"]
    assert get(d, "--shaping-coef") == ["5e-4"] and get(d, "--shaping-w-tier") == ["0.0"] and get(d, "--shaping-w-str") == ["1.0"]
    # 起点、世界、学习率、预算与第一版 / 对照相同
    for flag in ("--human-board-strength-table", "--human-board-ratchet-min-s", "--human-board-ratchet-max-s",
                 "--human-board-seat-multipliers", "--lr", "--max-updates", "--gamma"):
        assert get(d, flag) == get(rc["ratchet_f30_lr30_shape"], flag), flag
    for flag in ("--terminal-strength-coef", "--tier-target-coef", "--rank-utility-coef"):
        assert get(d, flag) == get(rc["ratchet_f30_lr30"], flag), flag
    assert "--human-board-resolve-pending 3" in docs["ratchet_f30_lr30_direct"]["eval"]["ladder"]["args"]
    if _relative_files_present(docs["ratchet_f30_lr30_direct"]):
        assert baseline.check(docs["ratchet_f30_lr30_direct"], {}, hashes=True) == []


def test_turn_manifest_differs_from_lr30_by_strength_reward_and_forced_curve(manifest):
    """ratchet_f30_lr30_turn（D-20261124-16 的第一次启动，已停用）= ratchet_f30_lr30 + 回合末强度奖励（level、λ=0.1）
    + 世界固定在 s = 0.30 + 按曲线强制升本（环境变量驱动，训练与评测同源）。逐决策的塑形与 tier-target 都不开。"""
    from scripts import build_relative_manifest as BRM
    names = ("ratchet_f30_lr30", "ratchet_f30_lr30_turn")
    paths = {v: os.path.join(ROOT, "data", f"baseline_{v}.json") for v in names}
    if not all(os.path.isfile(p) for p in paths.values()):
        pytest.skip("派生清单还没有生成")
    docs = {v: baseline.load_manifest(p) for v, p in paths.items()}
    for v, d in docs.items():
        assert BRM.build(variant=v) == d
    rc = {v: d["recipe"]["command"] for v, d in docs.items()}
    assert set(baseline.diff_flags(rc["ratchet_f30_lr30"], rc["ratchet_f30_lr30_turn"])) == {
        "--turn-strength-coef", "--turn-strength-mode", "--human-board-ratchet-max-s",
        "--forced-upgrade", "--forced-upgrade-max-tier"}
    get = lambda cmd, flag: next((g[1:] for g in baseline.parse_command(cmd[1:]) if g[0] == flag), None)  # noqa: E731
    t = rc["ratchet_f30_lr30_turn"]
    assert get(t, "--turn-strength-coef") == ["0.1"] and get(t, "--turn-strength-mode") == ["level"]
    assert "已停用" in docs["ratchet_f30_lr30_turn"]["status"]
    assert get(t, "--forced-upgrade") == ["1"] and get(t, "--forced-upgrade-max-tier") == ["6"]
    assert get(t, "--human-board-ratchet-max-s") == ["0.30"] and get(t, "--human-board-ratchet-min-s") == ["0.30"]
    for flag in ("--shaping-coef", "--tier-target-coef", "--terminal-strength-coef", "--upgrade-reward"):
        assert get(t, flag) == ["0.0"], flag
    for flag in ("--human-board-strength-table", "--human-board-seat-multipliers", "--lr", "--max-updates", "--gamma"):
        assert get(t, flag) == get(rc["ratchet_f30_lr30"], flag), flag
    doc = docs["ratchet_f30_lr30_turn"]
    env = doc["recipe"]["env"]
    assert env["HSBRSIM_FORCE_UPGRADE"]["value"] == "1"
    assert env["HSBRSIM_FORCE_UPGRADE_CURVE"]["value"] == "6:3,8:4,10:5,12:6"
    assert env["HSBRSIM_FORCE_UPGRADE_MAX_TIER"]["value"] == "6"
    assert "HSBRSIM_FORCE_UPGRADE_CURVE" not in doc["recipe"]["env_unset"]
    lad = doc["eval"]["ladder"]
    assert "--human-board-resolve-pending 3" in lad["args"]
    assert lad["env"] == {"HSBRSIM_FORCE_UPGRADE": "1", "HSBRSIM_FORCE_UPGRADE_CURVE": "6:3,8:4,10:5,12:6",
                          "HSBRSIM_FORCE_UPGRADE_MAX_TIER": "6"}
    # 分片评测靠清单白名单带上强制（继承的 HSBRSIM_* 会被清掉）：阶梯的命令必须指明这一份清单
    assert lad["manifest"] == "data/baseline_ratchet_f30_lr30_turn.json"
    assert any("--manifest" in n for n in doc["notes"])       # 评测命令要带 --manifest（eval_ladder 透传），见 notes
    # 这两份不采纳
    for v in ("ratchet_f30_lr30_direct", "human_shape_lr30"):
        p = os.path.join(ROOT, "data", f"baseline_{v}.json")
        if os.path.isfile(p):
            assert "不采纳" in baseline.load_manifest(p)["status"]
    # 残差口径的那一份：10M 处按预注册的规则停了
    p = os.path.join(ROOT, "data", "baseline_ratchet_f30_lr30_turnr.json")
    if os.path.isfile(p):
        assert "已停用" in baseline.load_manifest(p)["status"]


def test_owned3_manifest_is_direct_credit_plus_forced_curve_and_pricing(manifest):
    """ratchet_f30_lr30_owned3（D-20261124-18）= 直接记分第二版 + 按曲线强制升本
    + owned 口径的计价（法术记分价值 10、每金币折 1 强度、手牌折扣 0.5）。10M 处停了，已停用。"""
    from scripts import build_relative_manifest as BRM
    names = ("ratchet_f30_lr30", "ratchet_f30_lr30_direct", "ratchet_f30_lr30_owned3")
    paths = {v: os.path.join(ROOT, "data", f"baseline_{v}.json") for v in names}
    if not all(os.path.isfile(p) for p in paths.values()):
        pytest.skip("派生清单还没有生成")
    docs = {v: baseline.load_manifest(p) for v, p in paths.items()}
    for v, d in docs.items():
        assert BRM.build(variant=v) == d
    rc = {v: d["recipe"]["command"] for v, d in docs.items()}
    assert set(baseline.diff_flags(rc["ratchet_f30_lr30_direct"], rc["ratchet_f30_lr30_owned3"])) == {
        "--forced-upgrade", "--forced-upgrade-max-tier", "--shaping-hand-spell-value",
        "--shaping-gold-value", "--shaping-hand-factor"}
    get = lambda cmd, flag: next((g[1:] for g in baseline.parse_command(cmd[1:]) if g[0] == flag), None)  # noqa: E731
    t = rc["ratchet_f30_lr30_owned3"]
    assert get(t, "--shaping-coef") == ["5e-4"] and get(t, "--shaping-mode") == ["owned"]
    assert get(t, "--shaping-credit") == ["direct"] and get(t, "--shaping-w-tier") == ["0.0"]
    assert get(t, "--shaping-hand-spell-value") == ["10"] and get(t, "--shaping-gold-value") == ["1"]
    assert get(t, "--shaping-hand-factor") == ["0.5"]
    assert get(t, "--forced-upgrade") == ["1"] and get(t, "--forced-upgrade-max-tier") == ["6"]
    assert get(t, "--human-board-ratchet-max-s") == ["0.30"]
    for flag in ("--tier-target-coef", "--terminal-strength-coef", "--upgrade-reward"):
        assert get(t, flag) == ["0.0"], flag
    assert get(t, "--turn-strength-coef") is None            # 回合末强度项不开（取入口默认的 0）
    doc = docs["ratchet_f30_lr30_owned3"]
    assert doc["recipe"]["env"]["HSBRSIM_FORCE_UPGRADE_CURVE"]["value"] == "6:3,8:4,10:5,12:6"
    lad = doc["eval"]["ladder"]
    assert "--human-board-resolve-pending 3" in lad["args"]
    assert lad["manifest"] == "data/baseline_ratchet_f30_lr30_owned3.json"
    assert "已停用" in doc["status"]
    if _relative_files_present(doc):
        assert baseline.check(doc, {}, hashes=True) == []


def test_pace1_manifest_is_fixed_pace_world_with_human_curve_forced(manifest):
    """ratchet_pace1_lr30（D-20261124-20）：固定参考 × 倍率的世界，基准表换成人类节奏第一阶段的表，
    按人类节奏强制升本，没有棘轮、没有塑形（奖励只有终局名次），学习率 3e-5；评测带本清单、参照是 late 表。"""
    from scripts import build_relative_manifest as BRM
    names = ("fixed", "ratchet_f30_lr30", "ratchet_pace1_lr30")
    paths = {v: os.path.join(ROOT, "data", f"baseline_{v}.json") for v in names}
    if not all(os.path.isfile(p) for p in paths.values()):
        pytest.skip("派生清单还没有生成")
    docs = {v: baseline.load_manifest(p) for v, p in paths.items()}
    for v in names:
        assert BRM.build(variant=v) == docs[v]
    rc = {v: d["recipe"]["command"] for v, d in docs.items()}
    # 与对照（棘轮 s 固定 0.30）的差别：基准表、去掉棘轮的六个参数
    assert set(baseline.diff_flags(rc["ratchet_f30_lr30"], rc["ratchet_pace1_lr30"])) == {
        "--human-board-strength-table", "--human-board-ratchet-table", "--human-board-ratchet-every",
        "--human-board-ratchet-rank", "--human-board-ratchet-step", "--human-board-ratchet-max-s",
        "--human-board-ratchet-min-s"}
    # 与 fixed 的差别：基准表、学习率、退火长度、强制升级的两个参数（其余逐项相同）
    assert set(baseline.diff_flags(rc["fixed"], rc["ratchet_pace1_lr30"])) == {
        "--human-board-strength-table", "--lr", "--max-updates", "--forced-upgrade", "--forced-upgrade-max-tier"}
    get = lambda cmd, flag: next((g[1:] for g in baseline.parse_command(cmd[1:]) if g[0] == flag), None)  # noqa: E731
    t = rc["ratchet_pace1_lr30"]
    assert get(t, "--human-board-strength-table") == ["data/pace_stage1_base.json"]
    assert get(t, "--human-board-strength-halflife") == ["0"]                 # 表固定
    assert get(t, "--human-board-seat-multipliers") == ["0.7,0.9,1.1,1.3,1.5"]
    assert get(t, "--lr") == ["3e-5"] and get(t, "--max-updates") == ["180"]
    assert get(t, "--forced-upgrade") == ["1"] and get(t, "--forced-upgrade-max-tier") == ["6"]
    for flag in ("--shaping-coef", "--tier-target-coef", "--terminal-strength-coef", "--upgrade-reward"):
        assert get(t, flag) == ["0.0"], flag
    assert get(t, "--turn-strength-coef") is None
    doc = docs["ratchet_pace1_lr30"]
    assert doc["recipe"]["env"]["HSBRSIM_FORCE_UPGRADE_CURVE"]["value"] == "2:2,4:3,6:4,8:5,10:6"
    assert doc["recipe"]["env"]["HSBRSIM_FORCE_UPGRADE"]["value"] == "1"
    lad = doc["eval"]["ladder"]
    assert "--human-board-resolve-pending 3" in lad["args"]
    assert "--reference-table data/human_late_from10.json" in lad["args"]
    assert lad["manifest"] == "data/baseline_ratchet_pace1_lr30.json"
    assert lad["env"]["HSBRSIM_FORCE_UPGRADE_CURVE"] == "2:2,4:3,6:4,8:5,10:6"
    assert any("--manifest" in n for n in doc["notes"])
    if _relative_files_present(doc):
        assert baseline.check(doc, {}, hashes=True) == []


def test_pace1_e4_manifest_differs_from_pace1_by_the_entropy_coef_only(manifest):
    """ratchet_pace1_lr30_e4（D-20261124-22，现行试跑）：与 ratchet_pace1_lr30 只差 --entropy-coef（1e-3 → 1e-4）。
    世界、曲线、学习率、预算都相同；评测带本清单，参照与起点阶梯相同。"""
    from scripts import build_relative_manifest as BRM
    names = ("ratchet_pace1_lr30", "ratchet_pace1_lr30_e4")
    paths = {v: os.path.join(ROOT, "data", f"baseline_{v}.json") for v in names}
    if not all(os.path.isfile(p) for p in paths.values()):
        pytest.skip("派生清单还没有生成")
    docs = {v: baseline.load_manifest(p) for v, p in paths.items()}
    for v in names:
        assert BRM.build(variant=v) == docs[v]
    rc = {v: d["recipe"]["command"] for v, d in docs.items()}
    assert set(baseline.diff_flags(rc["ratchet_pace1_lr30"], rc["ratchet_pace1_lr30_e4"])) == {"--entropy-coef"}
    get = lambda cmd, flag: next((g[1:] for g in baseline.parse_command(cmd[1:]) if g[0] == flag), None)  # noqa: E731
    assert get(rc["ratchet_pace1_lr30_e4"], "--entropy-coef") == ["1e-4"]
    assert get(rc["ratchet_pace1_lr30"], "--entropy-coef") == ["0.001"]
    doc = docs["ratchet_pace1_lr30_e4"]
    assert doc["recipe"]["env"]["HSBRSIM_FORCE_UPGRADE_CURVE"]["value"] == "2:2,4:3,6:4,8:5,10:6"
    assert get(rc["ratchet_pace1_lr30_e4"], "--human-board-strength-table") == ["data/pace_stage1_base.json"]
    lad = doc["eval"]["ladder"]
    assert lad["manifest"] == "data/baseline_ratchet_pace1_lr30_e4.json"
    assert "--reference-table data/human_late_from10.json" in lad["args"]
    assert any("--manifest" in n for n in doc["notes"])
    if _relative_files_present(doc):
        assert baseline.check(doc, {}, hashes=True) == []


def test_pace2_manifest_is_pace1_e4_plus_move_guard_and_stage2_table(manifest):
    """ratchet_pace1e4_s2mg（D-20261124-23，现行试跑）：与 ratchet_pace1_lr30_e4 只差 --move-guard（0 → 1）
    和基准表（第一阶段 → 第二阶段：t9 及以前 = 人类中位数）；评测带本清单并透传换位守卫，尺子是修正口径的 7 席人类阶梯。"""
    from scripts import build_relative_manifest as BRM
    names = ("ratchet_pace1_lr30_e4", "ratchet_pace1e4_s2mg")
    paths = {v: os.path.join(ROOT, "data", f"baseline_{v}.json") for v in names}
    if not all(os.path.isfile(p) for p in paths.values()):
        pytest.skip("派生清单还没有生成")
    docs = {v: baseline.load_manifest(p) for v, p in paths.items()}
    for v in names:
        assert BRM.build(variant=v) == docs[v]
    rc = {v: d["recipe"]["command"] for v, d in docs.items()}
    assert set(baseline.diff_flags(rc["ratchet_pace1_lr30_e4"], rc["ratchet_pace1e4_s2mg"])) == {
        "--move-guard", "--human-board-strength-table"}
    get = lambda cmd, flag: next((g[1:] for g in baseline.parse_command(cmd[1:]) if g[0] == flag), None)  # noqa: E731
    t = rc["ratchet_pace1e4_s2mg"]
    assert get(t, "--move-guard") == ["1"] and get(t, "--move-cap") == ["3"] and get(t, "--move-repeat-limit") == ["2"]
    assert get(t, "--human-board-strength-table") == ["data/pace_stage2_base.json"]
    assert get(t, "--entropy-coef") == ["1e-4"] and get(t, "--human-board-strength-halflife") == ["0"]
    assert get(t, "--forced-upgrade") == ["1"] and get(t, "--shaping-coef") == ["0.0"]
    doc = docs["ratchet_pace1e4_s2mg"]
    assert doc["recipe"]["env"]["HSBRSIM_FORCE_UPGRADE_CURVE"]["value"] == "2:2,4:3,6:4,8:5,10:6"
    lad = doc["eval"]["ladder"]
    assert "--move-guard 1 --move-cap 3 --move-repeat-limit 2" in lad["args"]
    assert "--reference-table data/human_reference_p50.json --reference-factor 1.0" in lad["args"]
    assert "--human-board-resolve-pending 3" in lad["args"]
    assert lad["manifest"] == "data/baseline_ratchet_pace1e4_s2mg.json"
    assert any("--manifest" in n for n in doc["notes"])
    if _relative_files_present(doc):
        assert baseline.check(doc, {}, hashes=True) == []


def test_pace1_e0_manifest_differs_from_pace1_by_the_entropy_coef_only(manifest):
    """ratchet_pace1_lr30_e0（D-20261124-24，现行试跑）：与 ratchet_pace1_lr30 只差 --entropy-coef（1e-3 → 0）；
    不开换位守卫；世界、曲线、学习率不变；评测带本清单，尺子与参照同 D-20261124-21 / -22（late 阶梯）。"""
    from scripts import build_relative_manifest as BRM
    names = ("ratchet_pace1_lr30", "ratchet_pace1_lr30_e0")
    paths = {v: os.path.join(ROOT, "data", f"baseline_{v}.json") for v in names}
    if not all(os.path.isfile(p) for p in paths.values()):
        pytest.skip("派生清单还没有生成")
    docs = {v: baseline.load_manifest(p) for v, p in paths.items()}
    for v in names:
        assert BRM.build(variant=v) == docs[v]
    rc = {v: d["recipe"]["command"] for v, d in docs.items()}
    assert set(baseline.diff_flags(rc["ratchet_pace1_lr30"], rc["ratchet_pace1_lr30_e0"])) == {"--entropy-coef"}
    get = lambda cmd, flag: next((g[1:] for g in baseline.parse_command(cmd[1:]) if g[0] == flag), None)  # noqa: E731
    t = rc["ratchet_pace1_lr30_e0"]
    assert get(t, "--entropy-coef") == ["0"]
    assert get(t, "--move-guard") == ["0"]                      # 不开换位守卫：这一臂只改一个数
    assert get(t, "--human-board-strength-table") == ["data/pace_stage1_base.json"]
    assert get(t, "--forced-upgrade") == ["1"] and get(t, "--lr") == ["3e-5"]
    doc = docs["ratchet_pace1_lr30_e0"]
    assert doc["recipe"]["env"]["HSBRSIM_FORCE_UPGRADE_CURVE"]["value"] == "2:2,4:3,6:4,8:5,10:6"
    lad = doc["eval"]["ladder"]
    assert lad["manifest"] == "data/baseline_ratchet_pace1_lr30_e0.json"
    assert "--reference-table data/human_late_from10.json" in lad["args"]
    assert "--move-guard" not in lad["args"]
    assert any("--manifest" in n for n in doc["notes"])
    if _relative_files_present(doc):
        assert baseline.check(doc, {}, hashes=True) == []


def test_pace1_vtg_manifest_differs_from_e0_by_trunk_share_lr_move_guard_and_accum(manifest):
    """ratchet_pace1_vtg（D-20261124-26）：与 ratchet_pace1_lr30_e0 差五项——--value-trunk-grad（新增 1.5e-5）、
    --lr（3e-5 → 1e-5）、换位守卫（0 → 1、上限 0 = 不许换位）、--accum-iters（新增 4）、--max-updates（180 → 135，
    按真实的 Adam 步数退火）；世界、曲线、熵系数 0、768 局一个 iteration 都不变；
    评测带本清单并透传守卫，参照是带守卫的起点阶梯（与不带守卫的阶梯不可比）。"""
    from scripts import build_relative_manifest as BRM
    names = ("ratchet_pace1_lr30_e0", "ratchet_pace1_vtg")
    paths = {v: os.path.join(ROOT, "data", f"baseline_{v}.json") for v in names}
    if not all(os.path.isfile(p) for p in paths.values()):
        pytest.skip("派生清单还没有生成")
    docs = {v: baseline.load_manifest(p) for v, p in paths.items()}
    for v in names:
        assert BRM.build(variant=v) == docs[v]
    rc = {v: d["recipe"]["command"] for v, d in docs.items()}
    assert set(baseline.diff_flags(rc["ratchet_pace1_lr30_e0"], rc["ratchet_pace1_vtg"])) == {
        "--value-trunk-grad", "--lr", "--move-guard", "--move-cap", "--accum-iters", "--max-updates"}
    get = lambda cmd, flag: next((g[1:] for g in baseline.parse_command(cmd[1:]) if g[0] == flag), None)  # noqa: E731
    t = rc["ratchet_pace1_vtg"]
    assert get(t, "--value-trunk-grad") == ["1.5e-5"] and get(t, "--lr") == ["1e-5"]
    assert get(rc["ratchet_pace1_lr30_e0"], "--value-trunk-grad") is None          # 现状 = 默认的 1
    assert get(t, "--move-guard") == ["1"] and get(t, "--move-cap") == ["0"]        # 不许换位
    assert get(t, "--entropy-coef") == ["0"]
    assert get(t, "--human-board-strength-table") == ["data/pace_stage1_base.json"]
    assert get(t, "--forced-upgrade") == ["1"]
    assert get(t, "--accum-iters") == ["4"] and get(t, "--max-updates") == ["135"]
    assert get(rc["ratchet_pace1_lr30_e0"], "--accum-iters") is None and get(rc["ratchet_pace1_lr30_e0"], "--max-updates") == ["180"]
    assert get(t, "--games") == get(rc["ratchet_pace1_lr30_e0"], "--games") == ["768"]        # 一个 iteration 还是 768 局
    doc = docs["ratchet_pace1_vtg"]
    lad = doc["eval"]["ladder"]
    assert lad["manifest"] == "data/baseline_ratchet_pace1_vtg.json"
    assert "--move-guard 1 --move-cap 0" in lad["args"]                            # 守卫是命令行参数，要透传
    assert "--compare runs/eval_v2/pace1_start_latehuman_rp3_mg0/ladder.json" in lad["args"]
    assert lad["args"] != docs["ratchet_pace1_lr30_e0"]["eval"]["ladder"]["args"]
    assert any("--manifest" in n and "--move-guard 1 --move-cap 0" in n for n in doc["notes"])
    assert any("续训" in n for n in doc["notes"])
    if _relative_files_present(doc):
        assert baseline.check(doc, {}, hashes=True) == []


def test_pace1_vtg_cont_manifest_differs_from_vtg_by_the_anneal_length_only(manifest):
    """ratchet_pace1_vtg_cont（D-20261128-01）：与 ratchet_pace1_vtg 只差 --max-updates（135 → 435）与
    --resume-schedule-updates（新增 435）；世界、曲线、不许换位、累积、学习率都不变；参照是 D-26 跑满 60M 的阶梯。"""
    from scripts import build_relative_manifest as BRM
    names = ("ratchet_pace1_vtg", "ratchet_pace1_vtg_cont")
    paths = {v: os.path.join(ROOT, "data", f"baseline_{v}.json") for v in names}
    if not all(os.path.isfile(p) for p in paths.values()):
        pytest.skip("派生清单还没有生成")
    docs = {v: baseline.load_manifest(p) for v, p in paths.items()}
    for v in names:
        assert BRM.build(variant=v) == docs[v]
    rc = {v: d["recipe"]["command"] for v, d in docs.items()}
    assert set(baseline.diff_flags(rc["ratchet_pace1_vtg"], rc["ratchet_pace1_vtg_cont"])) == {
        "--max-updates", "--resume-schedule-updates"}
    get = lambda cmd, flag: next((g[1:] for g in baseline.parse_command(cmd[1:]) if g[0] == flag), None)  # noqa: E731
    t = rc["ratchet_pace1_vtg_cont"]
    assert get(t, "--max-updates") == ["435"] and get(t, "--resume-schedule-updates") == ["435"]
    assert get(rc["ratchet_pace1_vtg"], "--resume-schedule-updates") is None
    for flag in ("--value-trunk-grad", "--lr", "--accum-iters", "--entropy-coef", "--move-guard", "--move-cap",
                 "--human-board-strength-table", "--forced-upgrade", "--games"):
        assert get(t, flag) == get(rc["ratchet_pace1_vtg"], flag)
    doc = docs["ratchet_pace1_vtg_cont"]
    lad = doc["eval"]["ladder"]
    assert lad["manifest"] == "data/baseline_ratchet_pace1_vtg_cont.json"
    assert "--move-guard 1 --move-cap 0" in lad["args"]
    assert "--compare runs/eval_v2/pace1vtg_final_latehuman_rp3/ladder.json" in lad["args"]
    assert doc["recipe"]["env"]["HSBRSIM_FORCE_UPGRADE_CURVE"]["value"] == "2:2,4:3,6:4,8:5,10:6"
    assert any("TS" in n and "trainer 状态" in n for n in doc["notes"])
    if _relative_files_present(doc):
        assert baseline.check(doc, {}, hashes=True) == []


def test_pace1_vtg_cont_lr30_manifest_differs_from_cont_by_the_base_lr_only(manifest):
    """ratchet_pace1_vtg_cont_lr30（D-20261128-02）：与 ratchet_pace1_vtg_cont 只差 --lr 与 --resume-lr（1e-5 → 3e-5；带着
    trainer 状态时生效的是后者）；同一个起点（D-26 的 60M 权重 + trainer 状态）、退火长度（435）、世界、曲线、不许换位、累积都不变；
    参照同续跑。"""
    from scripts import build_relative_manifest as BRM
    names = ("ratchet_pace1_vtg_cont", "ratchet_pace1_vtg_cont_lr30")
    paths = {v: os.path.join(ROOT, "data", f"baseline_{v}.json") for v in names}
    if not all(os.path.isfile(p) for p in paths.values()):
        pytest.skip("派生清单还没有生成")
    docs = {v: baseline.load_manifest(p) for v, p in paths.items()}
    for v in names:
        assert BRM.build(variant=v) == docs[v]
    rc = {v: d["recipe"]["command"] for v, d in docs.items()}
    assert set(baseline.diff_flags(rc["ratchet_pace1_vtg_cont"], rc["ratchet_pace1_vtg_cont_lr30"])) == {"--lr", "--resume-lr"}
    get = lambda cmd, flag: next((g[1:] for g in baseline.parse_command(cmd[1:]) if g[0] == flag), None)  # noqa: E731
    t = rc["ratchet_pace1_vtg_cont_lr30"]
    assert get(t, "--lr") == ["3e-5"] and get(rc["ratchet_pace1_vtg_cont"], "--lr") == ["1e-5"]
    assert get(t, "--resume-lr") == ["3e-5"] and get(rc["ratchet_pace1_vtg_cont"], "--resume-lr") is None
    for flag in ("--value-trunk-grad", "--accum-iters", "--max-updates", "--resume-schedule-updates", "--entropy-coef",
                 "--move-guard", "--move-cap", "--human-board-strength-table", "--forced-upgrade", "--games"):
        assert get(t, flag) == get(rc["ratchet_pace1_vtg_cont"], flag)
    assert get(t, "--max-updates") == ["435"] and get(t, "--resume-schedule-updates") == ["435"]
    doc = docs["ratchet_pace1_vtg_cont_lr30"]
    lad = doc["eval"]["ladder"]
    assert lad["manifest"] == "data/baseline_ratchet_pace1_vtg_cont_lr30.json"
    assert "--move-guard 1 --move-cap 0" in lad["args"]
    assert "--compare runs/eval_v2/pace1vtg_final_latehuman_rp3/ladder.json" in lad["args"]
    assert any("TS" in n and "trainer 状态" in n for n in doc["notes"])
    assert any("--resume-lr" in n and "不生效" in n for n in doc["notes"])            # 续训时 --lr 不生效：换基准的是 --resume-lr
    assert any("0.03" in n and "步后 KL" in n for n in doc["notes"])                    # 这一看门狗的 KL 阈值随学习率的平方放大
    if _relative_files_present(doc):
        assert baseline.check(doc, {}, hashes=True) == []


def test_turnr_manifest_differs_from_turn_by_the_strength_term_only(manifest):
    """ratchet_f30_lr30_turnr（D-20261124-17，已停用）= 第一次启动的清单只换强度项：残差口径、λ=1.0。
    强制升本的曲线、世界、学习率都不变；评测带本清单。"""
    from scripts import build_relative_manifest as BRM
    names = ("ratchet_f30_lr30", "ratchet_f30_lr30_turn", "ratchet_f30_lr30_turnr")
    paths = {v: os.path.join(ROOT, "data", f"baseline_{v}.json") for v in names}
    if not all(os.path.isfile(p) for p in paths.values()):
        pytest.skip("派生清单还没有生成")
    docs = {v: baseline.load_manifest(p) for v, p in paths.items()}
    for v, d in docs.items():
        assert BRM.build(variant=v) == d
    rc = {v: d["recipe"]["command"] for v, d in docs.items()}
    assert set(baseline.diff_flags(rc["ratchet_f30_lr30_turn"], rc["ratchet_f30_lr30_turnr"])) == {
        "--turn-strength-coef", "--turn-strength-mode", "--turn-strength-target-std"}
    assert set(baseline.diff_flags(rc["ratchet_f30_lr30"], rc["ratchet_f30_lr30_turnr"])) == {
        "--turn-strength-coef", "--turn-strength-mode", "--turn-strength-target-std",
        "--human-board-ratchet-max-s", "--forced-upgrade", "--forced-upgrade-max-tier"}
    get = lambda cmd, flag: next((g[1:] for g in baseline.parse_command(cmd[1:]) if g[0] == flag), None)  # noqa: E731
    t = rc["ratchet_f30_lr30_turnr"]
    assert get(t, "--turn-strength-coef") == ["1.0"] and get(t, "--turn-strength-mode") == ["residual"]
    assert get(t, "--turn-strength-target-std") == ["0.25"]
    assert get(t, "--forced-upgrade") == ["1"] and get(t, "--forced-upgrade-max-tier") == ["6"]
    for flag in ("--shaping-coef", "--tier-target-coef", "--terminal-strength-coef", "--upgrade-reward"):
        assert get(t, flag) == ["0.0"], flag
    doc = docs["ratchet_f30_lr30_turnr"]
    assert doc["recipe"]["env"]["HSBRSIM_FORCE_UPGRADE_CURVE"]["value"] == "6:3,8:4,10:5,12:6"
    assert doc["recipe"]["env"]["HSBRSIM_FORCE_UPGRADE"]["value"] == "1"
    lad = doc["eval"]["ladder"]
    assert "--human-board-resolve-pending 3" in lad["args"]
    assert lad["manifest"] == "data/baseline_ratchet_f30_lr30_turnr.json"
    assert any("--manifest" in n for n in doc["notes"])
    if _relative_files_present(doc):
        assert baseline.check(doc, {}, hashes=True) == []
