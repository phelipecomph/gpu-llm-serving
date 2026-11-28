# Report — production-style LLM serving on one GPU

**What:** an invoice-extraction service (OCR words, optionally the page image → JSON fields) served by vLLM on Kubernetes,
with GPU scheduling, a gateway, queue-depth autoscaling, observability and an experiment loop that
measures task quality and system cost together. One RTX 3080 (10 GB, shared with a desktop), WSL2,
k3s. All numbers measured; costs are estimates. Details: [README.md](README.md).

## Headline numbers (production: Qwen2.5-3B-Instruct-AWQ, 485 invoices, 16 concurrent)

| Quality | | System | |
|---|---|---|---|
| DES (consolidated) | **0.798** | est. $ / 1k documents (GCP L4) | **$0.054** |
| EMS · exact fields | 0.767 | documents / s | 3.62 |
| ESS · entities | 0.871 | latency p50 / p95 | 4.0 / 6.6 s |
| SSS · free text | 0.798 | chat tok/s at saturation | ~2.1k |
| valid JSON | 98% | engine start, cold → warm | 110 → 6 s |

Latest production measurement (experiment 04, strict guided schema); experiment 01 measured the
same configuration at the same DES and $0.058 (run-to-run variance).

DES = 0.60·EMS (character-exact: codes, dates, amounts) + 0.25·ESS (Levenshtein: names,
addresses) + 0.15·SSS (embedding similarity: item descriptions).

## What the experiments showed

1. **Model size is a steep trade-off.** 0.5B → 1.9× throughput, 55% of the quality. 7B → +0.03 DES
   for 0.63× throughput and 1.6× cost. 3B AWQ is the knee and is in production.
2. **Infra changes move throughput, not quality.** Raising vLLM's batch ceiling (8 → 64) gave 1.7×
   documents/s and 2.6× less GPU energy per document at identical DES (±0.002).
3. **Splitting one GPU into replicas does not add capacity.** Two time-sliced replicas were slower
   than one replica with a large batch. Autoscaling on queue depth works (scale-out in ~15 s,
   ready in ~60 s, TTFT p95 2.4 → 0.4 s); it pays off when each replica has its own GPU.
4. **Data preprocessing beat every model change.** Rebuilding OCR lines and un-interleaving
   two-column blocks took DES from 0.37 to 0.80 at the same throughput.
5. **Quantization did not cost task quality.** 1.5B AWQ beat its own FP16 version on this task
   (0.657 vs 0.592 DES); this repo's GSM8K check ranks them the other way, so the task score decides.
6. **Reading the page image buys the best quality, at a price.** A 3B vision-language model on
   image + OCR text reached 0.883 DES (+0.085 over production, above the 7B text model) at 2.4× the
   cost per document. Image-only quality follows resolution (0.63 → 0.86) and so does cost
   (2× → 3.8× production). Production stays on text; image + OCR is the accuracy tier.
   *Next: route only low-confidence documents to the image + OCR tier, so most pages pay text-tier cost.*

The prod row is re-measured inside each experiment; run-to-run variance ≈ ±3.4% in throughput and
cost (3 runs: 3.38–3.62 docs/s, same DES).

**Self-hosting at volume.** At the production throughput, 1M documents/month ≈ 77 GPU-hours ≈ $54 on an L4
($0.7068/h, `g2-standard-4`): the self-hosting break-even question in concrete numbers.

## Key decisions

- **k3s + NVIDIA device plugin** (GPU Operator does not apply on WSL2); pods request `nvidia.com/gpu`;
  readiness = engine ready, not container up; graceful drain; weights + compile cache on a PVC.
- **Gateway balances over pods** (headless Service + `least_conn`): a ClusterIP with keepalive
  would have pinned all traffic to the first replica.
- **Autoscale on `num_requests_waiting`**, not CPU, smoothed over 30 s.
- **Compact guided JSON** (`disable_any_whitespace`): pretty-printed output cost ~40% more tokens
  and truncated long invoices.
- **Variants override only the flags under test**: a copied config once drifted and silently
  changed a variant; the per-field scores caught it.
- **The guided schema requires every key**: with all keys optional, `{}` was a valid answer and the
  models took it (29% of invoices after a one-sentence prompt reorder, 100% on images). Prompts are
  pinned by a test; an empty answer is its own metric outcome.
- **OpenAI-compatible edge**: the gateway serves vLLM's OpenAI API to any OpenAI client (verified
  with the official SDK by `make api-check`) next to the product endpoint `/v1/extract`.
- **Four domains** (infra / observability / project / experiments) with model and pipeline as
  Kustomize Components, so a variant is a composition and production is one more of them.

## What I learned

- Measure quality and system cost **in the same window**: most "faster" changes in this project
  were free in quality, but the model swaps were not, and only the joint view shows which is which.
- A single consumer GPU is enough to exercise the real control loops (scheduling, probes, drain,
  autoscaling signal, cache warm-up), but not to show capacity scaling; time-slicing is a demo of
  the loop, not of throughput.
- The cheapest quality wins were in the data path (OCR layout), not in the model; the largest one
  was giving the model a second view of the same document (the image).
- "Valid JSON" is not a quality signal: three regressions in this project produced valid JSON.

## Limitations and next steps

Single shared GPU (no tensor parallelism, scaling shown as a control loop only), WSL2 networking
quirks, cost extrapolated from a different GPU, synthetic-looking invoices with some label noise,
experiments 01–03 run with the earlier (all-optional) guided schema, low-resolution vision variants
looping to the token cap.
For production: GPU node pool via the Terraform in `infra/terraform/gcp-gke`, KV-aware routing
(Gateway API Inference Extension), canary model rollouts gated by DES on a shadow set, per-tenant
token quotas, SLO alerts on TTFT and the online quality proxies.
