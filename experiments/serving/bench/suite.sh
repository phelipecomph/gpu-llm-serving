#!/usr/bin/env bash
# Serving benchmark suite (capacity/tuning, generic ShareGPT traffic, raw
# OpenAI API): each step deploys one variant from experiments/serving/variants,
# waits until the gateway serves the expected model, then runs its benchmarks.
#   experiments/serving/bench/suite.sh [step...]   (steps: sweep prefix prefix_rag mns quant gsm8k resilience)
set -euo pipefail
cd "$(dirname "$0")/../../.."
export KUBECONFIG="${KUBECONFIG:-/etc/rancher/k3s/k3s.yaml}"
set -a; . ./.env; set +a
K="kubectl -n llm-serving"
B=experiments/serving/bench/run_bench.sh
V=experiments/serving/variants
R=experiments/serving/results
SHAREGPT=(--dataset-name sharegpt --dataset-path /data/ShareGPT_V3_unfiltered_cleaned_split.json --num-warmups 4 --seed 42)
# 8 "tenants", each with its own 1024-token system prompt + 256-token question.
PREFIX=(--dataset-name prefix_repetition --prefix-repetition-prefix-len 1024 --prefix-repetition-suffix-len 256
        --prefix-repetition-num-prefixes 8 --prefix-repetition-output-len 128 --num-prompts 512 --max-concurrency 32
        --num-warmups 4 --seed 42)

deploy() {  # deploy <kustomize dir> <expected served model> <result dir>
  echo "=== deploy $1"
  $K delete job model-prefetch --ignore-not-found >/dev/null
  kubectl apply -k "$1" >/dev/null
  $K wait --for=condition=complete job/model-prefetch --timeout=20m >/dev/null
  $K rollout status deploy/vllm --timeout=15m >/dev/null
  # Ready != routable yet (gateway DNS re-resolution): wait for a real completion.
  until curl -sf -o /dev/null localhost:8088/v1/chat/completions -H "Authorization: Bearer $GATEWAY_API_KEY" \
      -H 'content-type: application/json' \
      -d "{\"model\":\"$2\",\"messages\":[{\"role\":\"user\",\"content\":\"hi\"}],\"max_tokens\":2}"; do sleep 3; done
  mkdir -p "$3"
  $K logs deploy/vllm -c vllm | grep -E "GPU KV cache size|Model loading took|init engine" > "$3/server-startup-$(basename "$1").log" || true
}

gsm8k() { experiments/serving/bench/quality_gsm8k.py --model "$1" --n 250 --out "$2"; }

step_prefix() {
  deploy $V/baseline qwen2.5-3b-instruct $R/tuning-prefix-cache
  $B $R/tuning-prefix-cache on.json "${PREFIX[@]}" --label prefix-cache-on | grep -E "Output token|P95 TTFT|Median TTFT"
  deploy $V/no-prefix-cache qwen2.5-3b-instruct $R/tuning-prefix-cache
  $B $R/tuning-prefix-cache off.json "${PREFIX[@]}" --label prefix-cache-off | grep -E "Output token|P95 TTFT|Median TTFT"
}

# Prefill-heavy variant (RAG-like: long shared context, short answers), where
# prefix caching should matter; the chat-like workload above is decode-bound.
PREFIX_RAG=(--dataset-name prefix_repetition --prefix-repetition-prefix-len 3072 --prefix-repetition-suffix-len 128
            --prefix-repetition-num-prefixes 4 --prefix-repetition-output-len 32 --num-prompts 512 --max-concurrency 16
            --num-warmups 4 --seed 42)

step_prefix_rag() {
  deploy $V/baseline qwen2.5-3b-instruct $R/tuning-prefix-cache
  $B $R/tuning-prefix-cache rag_on.json "${PREFIX_RAG[@]}" --label prefix-rag-on | grep -E "Output token|P95 TTFT|Median TTFT" || echo "WARN: bench step failed"
  deploy $V/no-prefix-cache qwen2.5-3b-instruct $R/tuning-prefix-cache
  $B $R/tuning-prefix-cache rag_off.json "${PREFIX_RAG[@]}" --label prefix-rag-off | grep -E "Output token|P95 TTFT|Median TTFT" || echo "WARN: bench step failed"
}

step_mns() {
  local d=$R/tuning-max-num-seqs
  deploy $V/max-num-seqs-128 qwen2.5-3b-instruct $d
  for c in 64 128; do $B $d mns128_c$c.json "${SHAREGPT[@]}" --num-prompts $((c*16)) --max-concurrency $c --label mns128-c$c | grep -E "Output token|P95 TTFT" || echo "WARN: bench step failed"; done
  deploy $V/max-num-seqs-16 qwen2.5-3b-instruct $d
  for c in 64 128; do $B $d mns16_c$c.json "${SHAREGPT[@]}" --num-prompts $((c*16)) --max-concurrency $c --label mns16-c$c | grep -E "Output token|P95 TTFT" || echo "WARN: bench step failed"; done
}

step_quant() {
  for q in awq fp16; do
    local d=$R/quantization/qwen1.5b-$q
    deploy $V/qwen1.5b-$q qwen2.5-1.5b-instruct $d
    for c in 1 16 64; do $B $d c$(printf %03d $c).json "${SHAREGPT[@]}" --num-prompts $(( c*16 > 64 ? c*16 : 64 )) --max-concurrency $c --label $q-c$c | grep -E "Output token|P95 TTFT" || echo "WARN: bench step failed"; done
    gsm8k qwen2.5-1.5b-instruct $d/gsm8k.json
  done
}

step_gsm8k() {  # reference quality of the production model
  deploy $V/baseline qwen2.5-3b-instruct $R/quantization/qwen3b-awq
  gsm8k qwen2.5-3b-instruct $R/quantization/qwen3b-awq/gsm8k.json
}

step_sweep() {
  deploy $V/baseline qwen2.5-3b-instruct $R/sweep-3b-awq
  experiments/serving/bench/sweep.sh $R/sweep-3b-awq
}

step_resilience() {
  deploy $V/baseline qwen2.5-3b-instruct $R/resilience
  experiments/serving/bench/resilience.py --kill-mode graceful --out $R/resilience/graceful
  $K rollout status deploy/vllm --timeout=10m >/dev/null; sleep 30
  experiments/serving/bench/resilience.py --kill-mode force --out $R/resilience/force
}

STEPS=("${@:-sweep prefix prefix_rag mns quant gsm8k resilience}")
for s in ${STEPS[@]}; do echo "##### step $s $(date +%T)"; step_$s; done
echo "##### done $(date +%T)"
