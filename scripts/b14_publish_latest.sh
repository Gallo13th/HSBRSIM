#!/bin/bash
# =============================================================================
# b14_publish_latest.sh — 把最新监控产物复制到一个小的 latest/ 目录，
# 供 DSH 从远端拉回本地（用户本地可打开）。
#
# 只复制小的图片/文本（curves.png / dashboard / points / 最新 status / 最新 lineups），
# 不复制 model.pt / history.jsonl / snapshots。
#
# 用法： RUN=runs/az_stage300m_b14 bash scripts/b14_publish_latest.sh
# 然后本地： remote_sync direction=pull path=runs/az_stage300m_b14/latest
# =============================================================================
set -u
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 2
RUN="${RUN:-runs/az_stage300m_b14}"
OUT="${OUT:-$RUN/latest}"
BASE="$(basename "$RUN")"
mkdir -p "$OUT"

copy_if() { [ -f "$1" ] && cp -f "$1" "$OUT/" && return 0; return 1; }

copy_if "$RUN/curves.png"
copy_if "$RUN/dashboard.md"
copy_if "$RUN/points.jsonl"
copy_if "$RUN/latest.json"

# 最新 status 报告
STATUS=$(ls -1t "$RUN"/reports/status_*.md 2>/dev/null | head -1 || true)
[ -n "${STATUS:-}" ] && cp -f "$STATUS" "$OUT/status_latest.md"

# 最新 10M point_report（只挑**已经有 lineups.json** 的点，避免 90M 目录已建但阵容未生成时倒退）
POINT_DIR=$(find "runs/point_reports/$BASE" -mindepth 2 -maxdepth 2 \
  -name lineups.json -printf '%T@ %h\n' 2>/dev/null | sort -n | tail -1 | cut -d' ' -f2- || true)
if [ -n "${POINT_DIR:-}" ] && [ -f "$POINT_DIR/lineups.json" ]; then
  TAG=$(basename "$POINT_DIR")
  for f in lineups.json lineups.png lineups.html training.png strength.png summary.json; do
    [ -f "$POINT_DIR/$f" ] && cp -f "$POINT_DIR/$f" "$OUT/${TAG}_${f}"
  done
  echo "$TAG" > "$OUT/latest_point.txt"
fi

# 清单
{
  echo "published_at=$(date '+%F %T %z')"
  echo "run=$RUN"
  echo "latest_point=$(cat "$OUT/latest_point.txt" 2>/dev/null || echo '')"
  ls -lh "$OUT" | sed '1d'
} > "$OUT/MANIFEST.txt"
echo "[b14-publish] -> $OUT"
