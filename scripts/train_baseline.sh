#!/usr/bin/env bash
# =============================================================================
# train_baseline.sh — 用「当前基线配方」训练一块（唯一训练入口）
#
# 基线 = SOTA 权重 + data/baseline_sota.json 里逐字保存的命令 + 训练期环境变量。
# 命令来自 runs/b15_16m_dynamic_frozen_block2/BLOCK_INFO.txt（2026-11-22 的 SOTA）。
# 配方本身不写在这个脚本里；本脚本只做参数覆盖、前置检查、落盘记录和收尾评测。
#
# 用法：
#   bash scripts/train_baseline.sh --check            # 校验清单哈希与命令一致性，不训练
#   bash scripts/train_baseline.sh --dry-run          # 只打印环境变量与最终命令
#   OUT=runs/b15_block3 SEED=99993 bash scripts/train_baseline.sh
#   MANIFEST=data/baseline_relative_world.json OUT=runs/rw_w1 SEED=... bash scripts/train_baseline.sh
#
# 可覆盖的块级参数（其余参数一律取基线值，改不了）：
#   OUT（必填）      输出目录
#   SEED（必填）
#   CK               模型权重，默认 = 清单 files.sota_model 的路径
#   TS               trainer 状态。默认空 = fresh optimizer（block2–block8 的做法）；
#                    给路径 = 精确续训（恢复 optimizer/scheduler/RNG）
#   FROZEN_OPPONENT  冻结对手 checkpoint，逗号分隔多个时按冻结席轮换；默认 = CK
#   STOP_DECISIONS   本块 decisions 上限，默认 = 清单的 block_defaults（SOTA 清单：10000000）
#   MINUTES          兜底时长，默认 = 清单的 block_defaults（SOTA 清单：1200）
#   GPUS / DEVICE / PROCESSES / THREADS / EVAL_DEVICE
#                    默认 = block2 的布局（5,6 / cuda:7 / 16 / 1 / cuda:0）
# 其它：TAG（默认 OUT 的 basename）、EVAL_GAMES（96，训练结束后的库内标准面板）、
#       FORCE（0 = 拒绝复用非空 OUT）、ALLOW_RUNNING（0 = 检测到 trainer 在跑就拒绝）。
#
# SOTA 判定不在本脚本里：块结束后用 scripts/eval_panel_sharded.py 做留出集配对面板（协议 v2，
# docs/EVAL_PANELS.md）。scripts/eval_sota_panel.sh 是旧口径，只用于核对基线清单。
# =============================================================================
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PY="${PYTHON:-/home/data/users/gaoletian/.conda/envs/hiermolgen/bin/python}"
MANIFEST="${MANIFEST:-data/baseline_sota.json}"
# 预算默认值：清单的 block_defaults（相对对手世界的清单：100M / 1440）优先，没有这个字段的清单
# （SOTA）沿用 10M / 1200。环境变量 STOP_DECISIONS / MINUTES 仍然优先于两者。
BD_STOP=""; BD_MINUTES=""
if [ -f "$MANIFEST" ]; then
  read -r BD_STOP BD_MINUTES _ < <("$PY" -c '
import json, sys
m = json.load(open(sys.argv[1], encoding="utf-8"))
d = (m.get("recipe") or {}).get("block_defaults") or m.get("block_defaults") or {}
print(d.get("stop_at_decisions", "-"), d.get("minutes", "-"))' "$MANIFEST" 2>/dev/null) || true
fi
[ -n "$BD_STOP" ] && [ "$BD_STOP" != "-" ] || BD_STOP=10000000
[ -n "$BD_MINUTES" ] && [ "$BD_MINUTES" != "-" ] || BD_MINUTES=1200
STOP_DECISIONS="${STOP_DECISIONS:-$BD_STOP}"
MINUTES="${MINUTES:-$BD_MINUTES}"
GPUS="${GPUS:-5,6}"
DEVICE="${DEVICE:-cuda:7}"
PROCESSES="${PROCESSES:-16}"
THREADS="${THREADS:-1}"
EVAL_DEVICE="${EVAL_DEVICE:-cuda:0}"
DRY_RUN="${DRY_RUN:-0}"
DO_CHECK="${DO_CHECK:-0}"
EVAL_GAMES="${EVAL_GAMES:-96}"
FORCE="${FORCE:-0}"
ALLOW_RUNNING="${ALLOW_RUNNING:-0}"

say() { printf '[train-baseline] %s\n' "$*"; }
die() { printf '[train-baseline][error] %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --check) DO_CHECK=1 ;;
    --dry-run) DRY_RUN=1 ;;
    -h|--help) sed -n '2,32p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "[error] 未知参数: $1（本脚本只接受 --check / --dry-run / --help；其余用环境变量）" >&2; exit 2 ;;
  esac
  shift
done

[ -x "$PY" ] || die "python 不存在: $PY"
[ -f "$MANIFEST" ] || die "清单不存在: $MANIFEST"
[ -f scripts/train_entity_sync.py ] || die "缺 scripts/train_entity_sync.py"
[ -f scripts/eval_panel.sh ] || die "缺 scripts/eval_panel.sh"

# ---------------------------------------------------------------- --check
if [ "$DO_CHECK" = "1" ]; then
  exec "$PY" scripts/baseline.py check --manifest "$MANIFEST"
fi

# ---------------------------------------------------------------- 块级参数
DEFAULT_SOTA="$("$PY" - "$MANIFEST" <<'PY'
import json, sys
print(json.load(open(sys.argv[1], encoding="utf-8"))["files"]["sota_model"]["path"])
PY
)" || die "读不到清单里的 SOTA 路径"
CK="${CK:-$DEFAULT_SOTA}"
# 用 `-` 而不是 `:-`：默认（没设 TS）= fresh optimizer；显式给路径 = 精确续训
TS="${TS-}"
FROZEN_OPPONENT="${FROZEN_OPPONENT:-$CK}"
OUT="${OUT:-}"
SEED="${SEED:-}"
TAG="${TAG:-$(basename "$OUT")}"

OVERRIDES=(--checkpoint "$CK" --trainer-state "$TS" --frozen-opponent "$FROZEN_OPPONENT"
  --out "$OUT" --seed "$SEED" --stop-decisions "$STOP_DECISIONS" --minutes "$MINUTES"
  --device "$DEVICE" --gpus "$GPUS" --processes "$PROCESSES" --threads "$THREADS"
  --eval-device "$EVAL_DEVICE")

# ---------------------------------------------------------------- 渲染命令
# 渲染失败时必须中止：否则会带着空参数启动 train_entity_sync.py，落到 argparse 默认值（--sims 4）。
RENDERED="$("$PY" scripts/baseline.py render --json --manifest "$MANIFEST" "${OVERRIDES[@]}")" \
  || die "渲染基线命令失败"
mapfile -d '' -t CMD_TOKENS < <("$PY" -c 'import json, sys; sys.stdout.write("\0".join(json.loads(sys.stdin.read())) + "\0")' <<<"$RENDERED")
[ "${#CMD_TOKENS[@]}" -ge 500 ] || die "渲染出的命令只有 ${#CMD_TOKENS[@]} 个 token，清单损坏"
[ "${CMD_TOKENS[0]}" = "scripts/train_entity_sync.py" ] || die "渲染结果的入口不是 train_entity_sync.py"
CMD=("$PY" "${CMD_TOKENS[@]}")

# ---------------------------------------------------------------- 环境变量（白名单）
# 先清掉继承来的训练相关变量，再导出清单里的那几项：shell 里残留的 HSBRSIM_* 不得改写配方。
unset CUDA_VISIBLE_DEVICES || true
while read -r v; do [ -n "$v" ] && unset "$v" || true; done < <(compgen -e | grep -E '^(HSBG_|HSBRSIM_)' || true)
ENV_LINES="$("$PY" scripts/baseline.py env --manifest "$MANIFEST")" || die "读不到清单里的环境变量"
while IFS= read -r line; do export "$line"; done <<<"$ENV_LINES"
export PYTHONPATH="rust/python:."

# ---------------------------------------------------------------- dry-run
if [ "$DRY_RUN" = "1" ]; then
  say "=== 环境变量 ==="
  printf '%s\n' "$ENV_LINES"
  say "=== 块级参数 ==="
  say "CK=$CK"
  say "TS=$TS"
  say "FROZEN_OPPONENT=$FROZEN_OPPONENT"
  say "OUT=$OUT  TAG=$TAG  SEED=$SEED  STOP_DECISIONS=$STOP_DECISIONS  MINUTES=$MINUTES"
  say "GPUS=$GPUS  DEVICE=$DEVICE  PROCESSES=$PROCESSES  THREADS=$THREADS  EVAL_DEVICE=$EVAL_DEVICE"
  say "=== 命令一致性（应只有上面的块级参数与基线不同）==="
  "$PY" scripts/baseline.py check --manifest "$MANIFEST" --no-hashes "${OVERRIDES[@]}" || true
  say "=== 最终训练命令（${#CMD_TOKENS[@]} 个 token）==="
  printf '%q ' "${CMD[@]}"; printf '\n'
  say "=== 训练结束后 ==="
  say "EVAL_DEVICE=$EVAL_DEVICE bash scripts/eval_panel.sh $OUT/model.pt ${TAG}_panel $EVAL_GAMES"
  say "bash scripts/eval_sota_panel.sh $OUT/model.pt ${TAG}   # 旧口径 320 局，只用于核对基线清单"
  say "python scripts/eval_panel_sharded.py --checkpoint $OUT/model.pt --games 2560 --seed-base 520000 \\"
  say "  --shards 64 --devices cuda:0,cuda:1,cuda:2,cuda:3 --human-board-split evaluation \\"
  say "  --out-dir runs/eval_v2/${TAG}_520000 --compare runs/eval_v2/d0_520000/panel.json   # SOTA 判定（协议 v2）"
  exit 0
fi

# ---------------------------------------------------------------- 前置检查
[ -n "$OUT" ] || die "必须给 OUT（如 OUT=runs/b15_block3）"
[ -n "$SEED" ] || die "必须给 SEED"
[ "$STOP_DECISIONS" -ge 1000000 ] 2>/dev/null || die "STOP_DECISIONS 非法: $STOP_DECISIONS"
[ -f "$CK" ] || die "CK 不存在: $CK"
if [ -n "$TS" ] && [ ! -f "$TS" ]; then
  die "TS 不存在: $TS（精确续训必须同时给权重与 trainer 状态）"
fi
IFS=',' read -r -a _frozen <<< "$FROZEN_OPPONENT"
for _fp in "${_frozen[@]}"; do
  _fp="$(echo "$_fp" | xargs)"
  [ -f "$_fp" ] || die "FROZEN_OPPONENT 不存在: $_fp"
done

find_running_trainers() {
  # 只认「python 解释器 + 这个脚本」的进程：shell / grep / 编辑器的命令行里出现这个名字不算
  # （2026-11-24 实测：外层 shell 的命令行里带着这个名字时会被误判成「已有 trainer」）。
  local p cmd first
  pgrep -u "$(id -un)" -f "train_entity_sync[.]py" 2>/dev/null | while read -r p; do
    cmd="$(tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null || true)"
    first="$(basename -- "${cmd%% *}" 2>/dev/null || true)"
    case "$first" in python|python3|python[0-9.]*|python[0-9.]*-*) ;; *) continue ;; esac
    case "$cmd" in *"--help"*) continue ;; esac
    printf '%s %s\n' "$p" "${cmd:0:140}"
  done
}
RUNNING_TRAINERS="$(find_running_trainers || true)"
if [ -n "$RUNNING_TRAINERS" ]; then
  if [ "$ALLOW_RUNNING" = "1" ]; then
    say "[warn] 检测到正在运行的 trainer（并发会抢 GPU；开跑前确认它已退出）："
    printf '%s\n' "$RUNNING_TRAINERS" | sed 's/^/    /'
  else
    die "已有 train_entity_sync.py 在跑，拒绝并行启动（等它退出；ALLOW_RUNNING=1 可强行）：$RUNNING_TRAINERS"
  fi
fi
if [ -e "$OUT" ] && [ -n "$(ls -A "$OUT" 2>/dev/null || true)" ] && [ "$FORCE" != "1" ]; then
  die "OUT 非空: $OUT（换 OUT，或 FORCE=1 明确复用）"
fi

# trainer 被信号打断（rc=143 等）时不会自己收掉采集子进程：它们是 multiprocessing 的 spawn 子进程，
# trainer 退出后成了孤儿，还占着显存（2026-11-24 实测：16 个 worker 各 688 MiB 留在两张卡上），
# 下一次启动要么撞显存、要么与它们抢卡。只认「给定进程组里、命令行是 multiprocessing 的 spawn 子进程
# 或 resource_tracker」的进程，不算 self；正常退出时它们已经没了，这里是空操作。
list_orphan_workers() {
  local pgid="$1" self="$2" p cmd
  for p in $(pgrep -g "$pgid" 2>/dev/null || true); do
    [ "$p" != "$self" ] || continue
    cmd="$(tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null || true)"
    case "$cmd" in
      *"from multiprocessing.spawn import spawn_main"*|*"from multiprocessing.resource_tracker import main"*)
        printf '%s\n' "$p" ;;
    esac
  done
}

kill_orphan_workers() {
  local pgid="$1" self="$2" pids p waited=0
  pids="$(list_orphan_workers "$pgid" "$self")"
  [ -n "$pids" ] || return 0
  say "[cleanup] trainer 已退出但留下 $(printf '%s\n' "$pids" | wc -l) 个采集子进程（进程组 $pgid），已发 SIGTERM"
  for p in $pids; do kill -TERM "$p" 2>/dev/null || true; done
  while [ -n "$(list_orphan_workers "$pgid" "$self")" ] && [ "$waited" -lt 15 ]; do
    sleep 1
    waited=$((waited + 1))
  done
  pids="$(list_orphan_workers "$pgid" "$self")"
  for p in $pids; do kill -KILL "$p" 2>/dev/null || true; done
  [ -z "$pids" ] || say "[cleanup] $(printf '%s\n' "$pids" | wc -l) 个 15 秒内没有退出，已改发 SIGKILL"
}

# ---------------------------------------------------------------- 落盘记录
# 与旧 launcher 的区别：环境变量也写进来（SOTA 那次训练的 cap/ban 环境没有任何落盘记录）。
LOG="$OUT/train.log"
META="$OUT/BLOCK_INFO.txt"
mkdir -p "$OUT"
exec 9>"$OUT/.train.lock"
flock -n 9 || die "OUT 已被另一个进程锁定: $OUT"

say "start $(date '+%F %T %z') seed=$SEED stop=$STOP_DECISIONS out=$OUT"
{
  echo "# train_baseline.sh"
  echo "started_at=$(date '+%F %T %z')"
  echo "root=$ROOT"
  echo "git_head=$(git rev-parse --short HEAD 2>/dev/null || echo unknown)"
  echo "manifest=$MANIFEST"
  echo "manifest_sha256=$(sha256sum "$MANIFEST" | cut -d' ' -f1)"
  echo "ckpt=$CK"
  echo "ckpt_sha256=$(sha256sum "$CK" | cut -d' ' -f1)"
  echo "trainer_state=$TS"
  if [ -n "$TS" ]; then
    echo "trainer_state_sha256=$(sha256sum "$TS" | cut -d' ' -f1)"
  else
    echo "trainer_state_sha256="
  fi
  echo "frozen_opponent=$FROZEN_OPPONENT"
  echo "seed=$SEED stop_decisions=$STOP_DECISIONS processes=$PROCESSES threads=$THREADS"
  echo "gpus=$GPUS device=$DEVICE eval_device=$EVAL_DEVICE"
  echo "env:"
  printf '%s\n' "$ENV_LINES" | sed 's/^/  /'
  echo "gpu_snapshot_at_start:"
  if command -v nvidia-smi >/dev/null 2>&1; then
    nvidia-smi --query-gpu=index,memory.used,utilization.gpu --format=csv,noheader 2>/dev/null | sed 's/^/  /' || true
  fi
  echo "command:"
  printf '%s ' "${CMD[@]}" | sed 's/^/  /'; echo
} > "$META"

# ---------------------------------------------------------------- 训练
rc=0
"${CMD[@]}" >>"$LOG" 2>&1 || rc=$?
kill_orphan_workers "$(ps -o pgid= -p "$$" | tr -d ' ')" "$$"
say "trainer exited rc=$rc at $(date '+%F %T %z')"
if [ "$rc" -ne 0 ]; then
  tail -n 40 "$LOG" >&2 || true
  die "训练失败 rc=$rc（日志 $LOG）"
fi

# ---------------------------------------------------------------- 收尾：库内标准面板（96 局）
FINAL_CKPT="$OUT/model.pt"
if [ ! -f "$FINAL_CKPT" ]; then
  FINAL_CKPT="$(ls -t "$OUT"/eval/ckpt_*.pt 2>/dev/null | head -n 1 || true)"
fi
[ -n "$FINAL_CKPT" ] && [ -f "$FINAL_CKPT" ] || die "训练结束但找不到 model.pt / eval ckpt：$OUT"
say "final_ckpt=$FINAL_CKPT sha256=$(sha256sum "$FINAL_CKPT" | cut -d' ' -f1)"

EVAL_OUT="runs/eval_panel/${TAG}_panel.json"
say "eval_panel start tag=${TAG}_panel device=$EVAL_DEVICE games=$EVAL_GAMES"
EVAL_DEVICE="$EVAL_DEVICE" bash scripts/eval_panel.sh "$FINAL_CKPT" "${TAG}_panel" "$EVAL_GAMES" >>"$LOG" 2>&1 \
  || say "[warn] eval_panel 非零退出；检查 $EVAL_OUT 与 runs/eval_panel/${TAG}_panel.err"

if [ -s "$EVAL_OUT" ]; then
  say "eval_panel OK -> $EVAL_OUT"
  "$PY" - "$EVAL_OUT" "$FINAL_CKPT" <<'PY' || true
import json, sys
d = json.load(open(sys.argv[1]))
print('[train-baseline] FINAL rank=%s top4=%s strength=%s tier4+=%s survive12=%s games=%s ckpt=%s' % (
    round((d.get('mean_rank') or 0), 3), round((d.get('top4') or 0), 3),
    d.get('death_strength_p50'), round((d.get('tier_ge4_ratio') or 0), 3),
    round((d.get('survive_t12_ratio') or 0), 3), d.get('games'), sys.argv[2]))
PY
else
  die "eval_panel 没产出有效 JSON: $EVAL_OUT"
fi
say "done $(date '+%F %T %z')；SOTA 判定请跑：python scripts/eval_panel_sharded.py --checkpoint $FINAL_CKPT --games 2560 --seed-base 520000 --shards 64 --devices <cuda:...> --human-board-split evaluation --out-dir runs/eval_v2/${TAG}_520000 --compare runs/eval_v2/d0_520000/panel.json"
