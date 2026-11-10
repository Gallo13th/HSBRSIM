#!/bin/bash
# =============================================================================
# b14_points_watch.sh — 为 B14 每个 10M 计点生成「前二阵容 + 三图报告」
#
# 背景：stage_monitor.py 只负责 10M 计点的 canonical 评测（points.jsonl），
# 不生成 point_report 的 lineups/三图。本脚本轮询 points.jsonl，对每个
# status=ok 且还没有 lineups.json 的点调用 point_report.py（48 局阵容 + 96 局
# 强度曲线），写到 runs/point_reports/<run>/<tag>/。
#
# 用法（常驻）：
#   nohup bash scripts/b14_points_watch.sh >> runs/az_stage300m_b14/points_watch.log 2>&1 &
# 可用 RUN=... 覆盖 run 目录；DEVICE=cuda:7 覆盖评测卡。
# =============================================================================
set -u
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 2
export PYTHONPATH=rust/python:.
RUN="${RUN:-runs/az_stage300m_b14}"
DEVICE="${DEVICE:-cuda:7}"
PY="${PYTHON:-/home/data/users/gaoletian/.conda/envs/hiermolgen/bin/python}"
LOG="${LOG:-${RUN}/points_watch.log}"
mkdir -p "$RUN"
# 与训练同源的评测 env（point_report 自己也会补 forced_upgrade/ban）
export HSBRSIM_FORCE_UPGRADE=1 HSBRSIM_FORCE_UPGRADE_MAX_TIER=5
export HSBRSIM_BAN_TRINKETS="${HSBRSIM_BAN_TRINKETS-BG36_MagicItem_414}"
export HSBRSIM_COMP_BUY_BIAS="${HSBRSIM_COMP_BUY_BIAS:-1}"
export HSBRSIM_COMP_BUY_INCLUDE="${HSBRSIM_COMP_BUY_INCLUDE:-MULT,GROW,ENGINE}"
export HSBRSIM_COMP_BUY_PROTECT="${HSBRSIM_COMP_BUY_PROTECT:-MULT}"
export HSBRSIM_COMP_BUY_PARTNER="${HSBRSIM_COMP_BUY_PARTNER:-0}"
export HSBRSIM_COMP_CARDS="${HSBRSIM_COMP_CARDS:-data/comp_cards.json}"
export HSBRSIM_COMP_PLAN_W="${HSBRSIM_COMP_PLAN_W:-2.0}"
export HSBRSIM_COMP_PLAN_MODE="${HSBRSIM_COMP_PLAN_MODE:-soft}"
export HSBRSIM_COMP_PLAN_SPEC="${HSBRSIM_COMP_PLAN_SPEC:-data/comp_bias.json}"

echo "[$(date '+%F %T')] points watcher start run=$RUN" >> "$LOG"
while true; do
  TODO=$("$PY" - "$RUN" <<'PY'
import json, os, sys
run = sys.argv[1]
pts = os.path.join(run, "points.jsonl")
if not os.path.exists(pts):
    raise SystemExit(0)
seen = set()
for line in open(pts, encoding="utf-8"):
    try:
        d = json.loads(line)
    except Exception:
        continue
    if d.get("status") != "ok":
        continue
    ck = d.get("ckpt") or ""
    tag = f"{int(d.get('point_decisions') or 0) // 1_000_000}M"
    if not ck or not os.path.exists(ck) or tag in seen:
        continue
    seen.add(tag)
    out = os.path.join("runs", "point_reports", os.path.basename(run.rstrip("/")),
                       tag, "lineups.json")
    if os.path.exists(out):
        continue
    print(f"{tag}\t{ck}")
PY
)
  if [ -n "$TODO" ]; then
    while IFS=$'\t' read -r tag ck; do
      [ -z "$tag" ] && continue
      echo "[$(date '+%F %T')] point_report tag=$tag ck=$ck" >> "$LOG"
      "$PY" scripts/point_report.py --run "$RUN" --ckpt "$ck" --tag "$tag" \
        --device "$DEVICE" --games 48 --curve-games 96 >> "$LOG" 2>&1
      echo "[$(date '+%F %T')] point_report tag=$tag rc=$?" >> "$LOG"
    done <<< "$TODO"
  fi
  sleep 55
done
