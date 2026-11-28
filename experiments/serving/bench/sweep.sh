#!/usr/bin/env bash
# Closed-loop concurrency sweep on ShareGPT through the gateway.
#   experiments/serving/bench/sweep.sh <result-dir> [concurrency levels...]
# Each level runs max(64, 16*c) prompts so every level reaches steady state.
set -euo pipefail
cd "$(dirname "$0")/../../.."
OUT="$1"; shift
LEVELS=("${@:-1 4 8 16 32 64 128}")
mkdir -p "$OUT"
date +%s > "$OUT/t0"
for c in ${LEVELS[@]}; do
  n=$(( c * 16 > 64 ? c * 16 : 64 ))
  echo ">>> concurrency=$c prompts=$n"
  experiments/serving/bench/run_bench.sh "$OUT" "c$(printf %03d "$c").json" \
    --dataset-name sharegpt --dataset-path /data/ShareGPT_V3_unfiltered_cleaned_split.json \
    --num-prompts "$n" --max-concurrency "$c" --request-rate inf --num-warmups 4 --seed 42 \
    --label "c$c" | grep -E "Successful|Failed|Output token throughput|Median TTFT|P95 TTFT|P95 E2EL"
  sleep 10   # let queues drain and rate() windows separate between levels
done
date +%s > "$OUT/t1"
python3 observability/tools/prom_export.py --start "$(cat "$OUT/t0")" --end "$(cat "$OUT/t1")" --out "$OUT/timeline.csv"
