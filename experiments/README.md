# experiments/ — measuring changes, quality and system together

Every experiment changes **one thing** and reads **both lenses** over the same time window:

- **task quality** — EMS / ESS / SSS / DES against ground truth (project/eval)
- **system** — throughput, latency, GPU utilization, power, memory, KV cache (Prometheus: vLLM + DCGM)

and derives what a decision needs: energy per document and estimated $ per 1k documents.

```
experiments/
  lib/run_experiment.py          the runner
  project/<NN-name>/
    experiment.yaml              question, what changes, variants, eval settings
    variants/<variant>/          a kustomization = platform + app + model + pipeline (+ override)
    results/                     per-variant eval.json + summary.json, REPORT.md, charts
  serving/                       capacity/tuning benchmarks on generic chat traffic (ShareGPT)
    variants/  bench/  analysis/  results/
```

## How a project experiment runs

For each variant: `kubectl apply -k` (only what changed rolls: a pipeline change restarts the
app, a model change restarts vLLM) → wait until the gateway actually serves `/v1/extract` →
warm-up → Grafana annotation over the run window → full evaluation through the gateway →
Prometheus queries over the same window → results pushed to the Pushgateway
(`experiment_result{experiment,variant,metric}`) so the **Project** dashboard compares
variants side by side → `results/REPORT.md` with the table, a bar chart and the
throughput-vs-quality frontier.

```bash
make experiment EXP=experiments/project/01-model-frontier
make experiments          # all of them, then restore production
```

## Project experiments

| # | Question | What changes |
|---|---|---|
| 01-model-frontier | How does quality trade against throughput as the model shrinks or is quantized? | served model: Qwen2.5 0.5B FP16 → 1.5B AWQ/FP16 → 3B AWQ → 7B AWQ |
| 02-serving-parallelism | With the model fixed, how do batching and replica parallelism move throughput, and does quality hold? | `max-num-seqs` 8 vs 64; 2 replicas time-sharing the GPU |
| 03-preprocessing | What does layout-aware OCR preprocessing buy? | flat token stream vs rebuilt lines vs column-aware lines |

Tensor parallelism needs more than one GPU; the cloud overlay is where it would be tested
(see the root README).

### Results at a glance

| # | Finding | Quality (DES) | Throughput |
|---|---|---|---|
| 01 | Smaller model: much faster, much worse; 7B: a little better, much slower | 0.44 (0.5B) · 0.80 (3B) · 0.83 (7B) | 6.3 · 3.4 · 2.1 docs/s |
| 02 | Batching/replicas change speed only | 0.656 – 0.658 | 3.6 → 6.2 docs/s (batch 8 → 64) |
| 03 | Preprocessing is the biggest quality lever, free in throughput | 0.37 (raw) → 0.80 (columns) | ≈ 3.4 – 3.7 docs/s |

Each `results/REPORT.md` has the full metric table (quality, latency, tokens, GPU util/power/memory,
KV cache, energy and cost per document), a bar chart, the throughput-vs-quality frontier, deltas
against the first variant and a per-field breakdown.

### Reading the numbers

- Throughput is measured at a fixed client concurrency per experiment (16 for 01/03, 32 for 02);
  it is comparable inside an experiment, not across experiments.
- Quality at temperature 0 repeated within ±0.002 DES across runs; throughput within ~10%.
- The first run of a variant after a model change includes no warm-up penalty: the runner warms
  the server before the measured window.
- Cost per 1k documents = GPU-seconds per document at the measured throughput × an L4 on-demand
  price; an estimate for comparing variants, not a quote.

## Serving benchmarks

`serving/` holds the capacity work done on the raw OpenAI API with ShareGPT traffic:
concurrency sweep and saturation point, `max-num-seqs` and prefix-caching A/B, FP16 vs AWQ
(with GSM8K as a quality check), the autoscaling run and the pod-kill resilience test.
`make serving-bench` reruns it; `serving/results/RESULTS.md` has the numbers.

## Adding an experiment

1. `mkdir experiments/project/04-x/variants/{a,b}`; each variant is a kustomization listing
   `infra/platform/base`, `project/deploy/base` and the components to combine
   (`project/model/*`, `project/pipeline/*`, an `override/` component for one-off flags).
2. Write `experiment.yaml` (name, question, changes, eval, variants; `gpu_sharing: timeslice`
   on a variant that needs two GPU units).
3. `make validate && make experiment EXP=experiments/project/04-x`.
