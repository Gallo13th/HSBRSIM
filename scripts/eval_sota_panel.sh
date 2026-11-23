#!/bin/bash
# 旧协议的 SOTA 面板（只用于核对基线清单，2026-11-24 起）：320 局 / seed 520000 / 真实库 5 席 p0.9 / full / p75 /
# 人类随从身材 cap1.15 / ban 饰品 / 无搜索、无强制升本、无买卡与阵容偏置。
#
# 这是 data/baseline_sota.json 里 SOTA 数值（rank 4.4875 / top4 46.875%）的口径。用来确认权重、
# 输入表与引擎没变（SOTA 自己的权重应逐局复现），不再用于判定是否刷新 SOTA。
# 判定用 scripts/eval_panel_sharded.py（协议 v2：留出集、每局重播种、同 seed 配对，见 docs/EVAL_PANELS.md）。
# 训练结束后的 96 局库内面板（scripts/eval_panel.sh，不带 cap）只看趋势，不能与本面板混算。
#
# 用法：bash scripts/eval_sota_panel.sh <model.pt> <tag> [GAMES=320]
#   环境：DEVICE（默认 cuda:0）、SEED_BASE（默认 520000）、OUT_DIR（默认 runs/sota_eval）
#   产出：$OUT_DIR/<tag>_<局数>.json（quality_monitor 的完整输出）
#         $OUT_DIR/<tag>_<局数>.rows.jsonl（逐局原始行；配对比较用）
#         $OUT_DIR/<tag>_<局数>.env.json（命令与环境变量；SOTA 那次评测没有留下这些记录）
#         $OUT_DIR/<tag>_<局数>.log（stdout/stderr）
# 注意：quality_monitor.py 只有通过 --out 才写完整结果，stdout 是精简版。这里必须传 --out。
#       只有标准局数（清单 eval.games，320）才会打印 SOTA 判定。
#       --policy-rng legacy 必须显式传：SOTA 的 4.4875 是在「采样随机数整进程一条流」下得到的，
#       quality_monitor.py 现在默认 per_game（每局重播种，可分片）；不传就逐局对不上。
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONPATH=rust/python:.
P=${PYTHON:-/home/data/users/gaoletian/.conda/envs/hiermolgen/bin/python}
MANIFEST=${MANIFEST:-data/baseline_sota.json}
CK=${1:?checkpoint required}
TAG=${2:?run tag required}
GAMES=${3:-320}
DEVICE=${DEVICE:-cuda:0}
OUT_DIR=${OUT_DIR:-runs/sota_eval}
[ -f "$CK" ] || { echo "[eval-sota] checkpoint 不存在: $CK" >&2; exit 1; }
mkdir -p "$OUT_DIR"
SUFFIX=_$GAMES
OUT=$OUT_DIR/${TAG}${SUFFIX}.json
ROWS=$OUT_DIR/${TAG}${SUFFIX}.rows.jsonl

# 环境变量白名单：先清掉继承值，再用清单里的训练期环境（cap、ban、各项偏置为 0）
unset CUDA_VISIBLE_DEVICES || true
while read -r v; do [ -n "$v" ] && unset "$v" || true; done < <(compgen -e | grep -E '^(HSBG_|HSBRSIM_)' || true)
ENV_LINES=$($P scripts/baseline.py env --manifest "$MANIFEST")
while IFS= read -r line; do export "$line"; done <<<"$ENV_LINES"

CMD=($P scripts/quality_monitor.py
  --checkpoint "$CK" --device "$DEVICE" --games "$GAMES" --seed-base "${SEED_BASE:-520000}"
  --human-boards data/real_library/library_real_quasi_full.jsonl
  --human-board-seats 5 --human-board-p 0.9 --human-board-fidelity full
  --human-board-sample p75 --human-board-set-tier 1
  --move-guard 0 --infer-search 0 --policy-rng legacy --out "$OUT" --save-rows "$ROWS")
"${CMD[@]}" > "$OUT_DIR/${TAG}${SUFFIX}.log" 2>&1
[ -s "$OUT" ] || { echo "[eval-sota] 没有产出面板 JSON：$OUT（日志 $OUT_DIR/${TAG}${SUFFIX}.log）" >&2; exit 1; }

CK_SHA=$(sha256sum "$CK" | cut -d' ' -f1)
"$P" - "$OUT" "$TAG" "$CK" "$CK_SHA" "$OUT_DIR/${TAG}${SUFFIX}.env.json" "$GAMES" "${SEED_BASE:-520000}" "$ENV_LINES" "${CMD[@]}" <<'PY'
import datetime, json, sys
out, tag, ck, sha, side, games, seed_base, env_lines, *cmd = sys.argv[1:]
json.dump({"created": datetime.datetime.now().isoformat(timespec="seconds"),
           "tag": tag, "checkpoint": ck, "checkpoint_sha256": sha, "games": int(games), "seed_base": int(seed_base),
           "env": dict(line.split("=", 1) for line in env_lines.splitlines() if line),
           "command": cmd}, open(side, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
d = json.load(open(out, encoding="utf-8"))
m = json.load(open("data/baseline_sota.json", encoding="utf-8"))["eval"]["metrics"]
cap = dict(line.split("=", 1) for line in env_lines.splitlines() if line).get("HSBRSIM_HUMAN_BOARD_CAP_FACTOR", "?")
print("tag %s  games %s  seed %s  cap %s" % (tag, d.get("games"), d.get("seed_base"), cap))
print("              rank     top4      win      survive12")
print("this      %8.4f %8.4f %8.4f %10.4f" % (d.get("mean_rank"), d.get("top4"), d.get("win"), d.get("survive_t12_ratio")))
print("SOTA      %8.4f %8.4f %8.4f %10.4f" % (m["mean_rank"], m["top4"], m["win"], m["survive_t12_ratio"]))
print("panel_free=%s clean=%s ban_ids=%s ban_hits=%s search=%s" % (
    d.get("panel_free"), d.get("clean"), d.get("ban_ids"), d.get("ban_hits"),
    (d.get("infer_search") or {}).get("search_enabled")))
r = d.get("mean_rank")
std = int(json.load(open("data/baseline_sota.json", encoding="utf-8"))["eval"]["games"] or 0)
if int(games) != std:
    print("旧口径：局数 %s 不是标准局数（%d 局），不与 SOTA 并排" % (games, std))
elif r is not None and d.get("panel_free") and d.get("clean"):
    print("旧口径：mean_rank %s SOTA 的 %.4f（不用于判定；判定用 scripts/eval_panel_sharded.py --compare）"
          % ("低于" if r < m["mean_rank"] else "不低于", m["mean_rank"]))
else:
    print("旧口径：面板不干净（panel_free/clean 不成立），结果不能与 SOTA 并排")
PY
