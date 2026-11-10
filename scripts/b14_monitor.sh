#!/bin/bash
# =============================================================================
# b14_monitor.sh — 启动 B14 的两路监控（只读训练，不重启/不停止）
#
#   1) stage_monitor.py：每 10M 打点（human 96 + bot 96）、系统采样、curves/dashboard/alerts
#   2) b14_points_watch.sh：每个 10M 点生成前二阵容 + 三图（point_report）
#
# 用法：
#   RUN=runs/az_stage300m_b14 bash scripts/b14_monitor.sh
#   然后每 30 分钟跑一次：
#   PYTHONPATH=rust/python:. python scripts/b14_status_report.py --run runs/az_stage300m_b14
# =============================================================================
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
RUN="${RUN:-runs/az_stage300m_b14}"
EVAL_DEVICE="${EVAL_DEVICE:-cuda:7}"
PY="${PYTHON:-/home/data/users/gaoletian/.conda/envs/hiermolgen/bin/python}"
mkdir -p "$RUN"

export PYTHONPATH=rust/python:.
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

nohup "$PY" scripts/stage_monitor.py --run "$RUN" --until-decisions 300000000 \
  --eval-gpu "$EVAL_DEVICE" --bot-panel-games 96 --eval-games 96 \
  --point-every 10000000 >> "$RUN/monitor.log" 2>&1 &
echo "[b14-monitor] stage_monitor pid=$!"
RUN="$RUN" DEVICE="$EVAL_DEVICE" PYTHON="$PY" \
  nohup bash scripts/b14_points_watch.sh >> "$RUN/points_watch.log" 2>&1 &
echo "[b14-monitor] points_watch pid=$!"
echo "[b14-monitor] 30min 报告：PYTHONPATH=rust/python:. $PY scripts/b14_status_report.py --run $RUN"
