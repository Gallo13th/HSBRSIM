#!/bin/bash
# =============================================================================
# B15 stage0-A：8 座 self-play 诊断/吞吐 smoke
#
# 目的（见 docs/B15_AUDIT_AND_PLAN.md）：
#   - 验证 8 个 learner seat 的 records/rank/GAE 来源
#   - 实测 self-play 的 learner decisions/s、GPU 显存、KL/entropy
#   - 与 B14 单 learner 形成等 learner-decisions / 等 GPU-hours 对照
#
# 关键约束：
#   - 不能用 B14 launcher（train_block_clean.sh 硬编码 --opponent bot）
#   - 必须 --opponent self --lockstep 0，并关闭人类盘面/frozen/script/mirror 注入
#   - 只写新 OUT，不触碰 runs/az_stage300m_b14
#
# 用法：
#   DEC=300000 PROCESSES=16 GAMES=32 GPUS=4,5,6,7 DEVICE=cuda:7 \
#     bash scripts/run_b15_stage0_self.sh
# =============================================================================
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

PY="${PYTHON:-/home/data/users/gaoletian/.conda/envs/hiermolgen/bin/python}"
OUT="${OUT:-runs/b15_stage0_self_w0}"
DEC="${DEC:-300000}"
SEED="${SEED:-28615}"
PROCESSES="${PROCESSES:-16}"
GAMES="${GAMES:-32}"
ITERATIONS="${ITERATIONS:-40}"
GPUS="${GPUS:-4,5,6,7}"
DEVICE="${DEVICE:-cuda:7}"
MINUTES="${MINUTES:-90}"
W="${COMP_PLAN_W:-0}"
KEEP_W="${COMP_PLAN_KEEP_W:-0}"
FINAL_COEF="${COMP_FINAL_COEF:-0}"
AUX_COEF="${COMP_AUX_COEF:-0}"
MODE="${COMP_PLAN_MODE:-soft}"
CKPT="${CKPT:-runs/b14_best/model.pt}"
TRAINER="${TRAINER:-}"

mkdir -p "$OUT"
echo "[b15-stage0-self] out=$OUT dec=$DEC processes=$PROCESSES games=$GAMES gpus=$GPUS learner=$DEVICE w=$W mode=$MODE"
echo "[b15-stage0-self] checkpoint=$CKPT"

exec "$PY" scripts/train_entity_sync.py \
  --checkpoint "$CKPT" --trainer-state "$TRAINER" \
  --device "$DEVICE" --gpus "$GPUS" --processes "$PROCESSES" --threads 1 \
  --minutes "$MINUTES" --seed "$SEED" --stop-at-decisions "$DEC" --out "$OUT" \
  --iterations "$ITERATIONS" --games "$GAMES" --arch entity \
  --d-model 0 --n-layers 0 --n-heads 0 --move-head-split 0 \
  --move-guard 1 --move-cap 3 --move-repeat-limit 2 \
  --sims 0 --determinizations 1 --opponent self --behavior net \
  --behavior-mix-eps 0.0 --epochs 1 --minibatch 1024 \
  --lr 3.0e-06 --lr-min-ratio 0.5 --max-updates 2000 \
  --clip 0.2 --target-kl 0.02 --lam 0.995 --gamma 1.0 \
  --adv-estimator gae --power-alpha 0.25 --power-kappa 10.0 \
  --power-normalize 1 --power-cutoff 0 --credit-timebase decision \
  --max-grad-norm 1.0 --grad-accum 2 --rc-threads 4 \
  --frozen-seats 0 --mirror-seats 0 --script-seats 0 \
  --trajectory-p 0.0 --human-board-p 0.0 --human-board-seats 0 \
  --human-board-fast-inject 0 --ramp-mode step \
  --rank-utility-coef 1.0 --terminal-strength-coef 0.0 \
  --shaping-coef 0.0 --tier-target-coef 0 \
  --forced-upgrade 1 --forced-upgrade-margin 0 --forced-upgrade-max-tier 5 \
  --comp-buy-bias 0 --comp-buy-partner 0 \
  --comp-plan-w "$W" --comp-plan-mode "$MODE" --comp-plan-spec data/comp_bias.json \
  --comp-plan-keep-w "$KEEP_W" --comp-final-coef "$FINAL_COEF" --comp-aux-coef "$AUX_COEF" \
  --lockstep 0 --fast-act 1 --amp bf16 --compile-train 0 \
  --anchor-amp 0 --anchor-beta 0.1 --anchor-iterations 100000 \
  --pi-coef 0.0 --seq-coef 0.0 --ceiling-aux-coef 0.0 \
  --entropy-coef 0.001 --eval-every-decisions 0 --eval-first-decisions 0 \
  --eval-async 0 --eval-device cuda:3 \
  --snapshot-every 5 --keep-snapshots 8 --keep-versions 2 \
  --log-every 1 --pipeline 0 --records-dtype fp32 \
  --ipc-mode shm --ipc-shm-slots 2 --collect-sha 0 --gpu-free-check 0
