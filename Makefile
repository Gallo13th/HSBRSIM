# HSBRSIM 常用入口（复制即可用）
#
#   make setup            一键装环境（bash scripts/bootstrap.sh）
#   make verify           快速门禁（Rust + Python + smoke + TavernBench）
#   make baseline         校验训练基线（权重与输入的 sha256、命令与清单一致）
#   make smoke            搜索栈冒烟（tiny 网络，CPU，约 2 分钟）
#   make train            用基线配方训练一块（必须给 OUT 与 SEED，例如 make train OUT=runs/b15_block11 SEED=100011）
#   make bench            吞吐基线（sims=0，3 分钟；默认用 SOTA 权重）
#   make arena-check      竞技场契约自检（不需要密钥）
#
# GPU 布局沿用 train_baseline.sh 的默认值（actor 5,6 / learner cuda:7 / 评测 cuda:0），可用 GPUS= DEVICE= EVAL_DEVICE= 覆盖。

PY ?= python3
GPUS ?= 5,6
DEVICE ?= cuda:7
EVAL_DEVICE ?= cuda:0
STOP_DECISIONS ?= 10000000
CKPT ?= runs/b15_16m_dynamic_frozen_block2/model.pt
export PYTHONPATH := rust/python:.

.PHONY: setup verify baseline smoke train bench arena-check test

setup:
	bash scripts/bootstrap.sh

verify:
	$(PY) scripts/verify_all.py --fast

baseline:
	$(PY) scripts/baseline.py check

smoke:
	$(PY) scripts/az_selfplay_smoke.py --games 2 --epochs 2 --arch tiny --device cpu

train:
	OUT=$(OUT) SEED=$(SEED) GPUS=$(GPUS) DEVICE=$(DEVICE) EVAL_DEVICE=$(EVAL_DEVICE) \
	  STOP_DECISIONS=$(STOP_DECISIONS) bash scripts/train_baseline.sh

bench:
	$(PY) scripts/bench_process_pool.py \
	  --checkpoint $(CKPT) --arch entity \
	  --processes 8 --gpus $(GPUS) --threads 16 --games 192 --sims 0 \
	  --warmup-rounds 0 --minutes 3 --out runs/bench/sims0_3min.json

arena-check:
	$(PY) scripts/arena_client.py --url https://rizling.top --check \
	  --policy arena_agent:act --expected-ruleset tg36-bc45cfc55a0e5cd6c14c \
	  --catalog-sha256 c4c42e6ce5060e1b79fbcd5f4edbf6d17495f0f52690072481d690610f7ef6d7

test:
	$(PY) -m pytest tests -q
