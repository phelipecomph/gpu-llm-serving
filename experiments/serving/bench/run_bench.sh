#!/usr/bin/env bash
# Run `vllm bench serve` (client only, no GPU) against the gateway.
#   experiments/serving/bench/run_bench.sh <result-dir> <result-file> [extra vllm bench args...]
# Env: BASE_URL (default http://localhost:8088), MODEL (default: first of /v1/models),
#      TOKENIZER (HF id; default: derived from MODEL via /v1/models root).
set -euo pipefail
cd "$(dirname "$0")/../../.."
set -a; . ./.env; set +a

OUT_DIR="$1"; OUT_FILE="$2"; shift 2
BASE_URL="${BASE_URL:-http://localhost:8088}"
models_json="$(curl -sf "$BASE_URL/v1/models" -H "Authorization: Bearer $GATEWAY_API_KEY")"
MODEL="${MODEL:-$(python3 -c 'import json,sys;print(json.loads(sys.argv[1])["data"][0]["id"])' "$models_json")}"
# served-model-name -> HF repo (the tokenizer the server uses), from the vLLM config in use.
TOKENIZER="${TOKENIZER:-$(python3 -c 'import json,sys;d=json.loads(sys.argv[1])["data"][0];print(d.get("root",""))' "$models_json")}"
case "$TOKENIZER" in /*) TOKENIZER="$(basename "$(dirname "$(dirname "$TOKENIZER")")" | sed 's/^models--//; s/--/\//')";; esac

mkdir -p "$OUT_DIR"
docker run --rm --network host --user "$(id -u):$(id -g)" -e HOME=/tmp \
  -v "$PWD/hf-cache:/hf:ro" -e HF_HOME=/hf \
  -v "$PWD/data:/data:ro" \
  -v "$PWD/$OUT_DIR:/results" \
  -e HF_HUB_OFFLINE=1 -e OPENAI_API_KEY="$GATEWAY_API_KEY" \
  --entrypoint vllm vllm/vllm-openai:v0.34.0 bench serve \
  --backend openai-chat --endpoint /v1/chat/completions \
  --base-url "$BASE_URL" --model "$MODEL" --tokenizer "$TOKENIZER" \
  --percentile-metrics ttft,tpot,itl,e2el --metric-percentiles 50,90,95,99 \
  --save-result --save-detailed --result-dir /results --result-filename "$OUT_FILE" \
  --disable-tqdm "$@" 2>&1 | grep -vE "^W[0-9]{4}|deprecated|_C'|pin_memory|CUDA runtime"

python3 experiments/serving/bench/slim_result.py "$OUT_DIR/$OUT_FILE"
