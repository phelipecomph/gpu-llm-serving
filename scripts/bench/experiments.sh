#!/usr/bin/env bash
# Phase 4 experiment chain: each step deploys one overlay, waits until the
# gateway serves the expected model, then runs its benchmark(s).
#   scripts/bench/experiments.sh [step...]   (default: all steps)
set -euo pipefail
cd "$(dirname "$0")/../.."
export KUBECONFIG="${KUBECONFIG:-/etc/rancher/k3s/k3s.yaml}"
set -a; . ./.env; set +a
K="kubectl -n llm-serving"
B=scripts/bench/run_bench.sh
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

gsm8k() { scripts/bench/quality_gsm8k.py --model "$1" --n 250 --out "$2"; }

step_prefix() {
  deploy deploy/k8s/overlays/local qwen2.5-3b-instruct results/phase4-prefix-cache
  $B results/phase4-prefix-cache on.json "${PREFIX[@]}" --label prefix-cache-on | grep -E "Output token|P95 TTFT|Median TTFT"
  deploy deploy/k8s/experiments/no-prefix-cache qwen2.5-3b-instruct results/phase4-prefix-cache
  $B results/phase4-prefix-cache off.json "${PREFIX[@]}" --label prefix-cache-off | grep -E "Output token|P95 TTFT|Median TTFT"
}

step_mns() {
  local d=results/phase4-max-num-seqs
  deploy deploy/k8s/experiments/max-num-seqs-128 qwen2.5-3b-instruct $d
  for c in 64 128; do $B $d mns128_c$c.json "${SHAREGPT[@]}" --num-prompts $((c*16)) --max-concurrency $c --label mns128-c$c | grep -E "Output token|P95 TTFT"; done
  deploy deploy/k8s/experiments/max-num-seqs-16 qwen2.5-3b-instruct $d
  for c in 64 128; do $B $d mns16_c$c.json "${SHAREGPT[@]}" --num-prompts $((c*16)) --max-concurrency $c --label mns16-c$c | grep -E "Output token|P95 TTFT"; done
}

step_quant() {
  for q in awq fp16; do
    local d=results/phase4-quant/qwen1.5b-$q
    deploy deploy/k8s/experiments/qwen1.5b-$q qwen2.5-1.5b-instruct $d
    for c in 1 16 64; do $B $d c$(printf %03d $c).json "${SHAREGPT[@]}" --num-prompts $(( c*16 > 64 ? c*16 : 64 )) --max-concurrency $c --label $q-c$c | grep -E "Output token|P95 TTFT"; done
    gsm8k qwen2.5-1.5b-instruct $d/gsm8k.json
  done
}

step_main() {
  deploy deploy/k8s/overlays/local qwen2.5-3b-instruct results/phase4-quant/qwen3b-awq
  gsm8k qwen2.5-3b-instruct results/phase4-quant/qwen3b-awq/gsm8k.json
}

STEPS=("${@:-prefix mns quant main}")
for s in ${STEPS[@]}; do echo "##### step $s $(date +%T)"; step_$s; done
echo "##### done $(date +%T)"
