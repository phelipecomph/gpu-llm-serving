#!/usr/bin/env bash
# ShareGPT conversations: the de-facto realistic prompt/output length distribution
# for chat serving benchmarks (used by vLLM's own benchmarks).
set -euo pipefail
cd "$(dirname "$0")/../../.."
mkdir -p data
uvx --from 'huggingface_hub[cli]' hf download anon8231489123/ShareGPT_Vicuna_unfiltered \
  ShareGPT_V3_unfiltered_cleaned_split.json --repo-type dataset --local-dir data
