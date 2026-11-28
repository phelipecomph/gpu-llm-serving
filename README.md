# gpu-llm-serving

Production-style LLM serving on a GPU, end to end: **vLLM on Kubernetes** with GPU scheduling,
a gateway, queue-depth autoscaling and full observability (vLLM + DCGM), serving a real
document-processing product (**invoice field extraction** from OCR, optionally from the page image). Every change is run as an
experiment that measures **task quality and system cost on the same timeline**.

Everything here was run on one machine (RTX 3080 10 GB, WSL2, k3s). All numbers are measured;
estimates are labeled as such. The one-page summary is in [REPORT.md](REPORT.md).

## Headline numbers

Production configuration: **Qwen2.5-3B-Instruct-AWQ** on vLLM 0.34.0 (`vllm/vllm-openai:v0.34.0`), `columns` OCR preprocessing,
JSON-schema guided decoding; 485 invoices, 16 concurrent requests through the gateway. Latest
measurement of production: the `text-3b` variant of experiment 04 (strict guided schema, D-024).
Experiment 01 measured the same configuration with the earlier schema at the same DES and
$0.058 per 1k documents (run-to-run variance).

| Task quality | | System | |
|---|---|---|---|
| **DES** (consolidated) | **0.798** | Est. cost per 1k documents (GCP L4 on-demand) | **$0.054** |
| EMS · exact fields | 0.767 | Documents / s | 3.62 |
| ESS · entities | 0.871 | Latency p50 / p95 | 4.0 s / 6.6 s |
| SSS · free text | 0.798 | Output tokens / s at saturation (chat traffic, 64 concurrent) | 2.1k |
| Valid JSON | 98% | Engine cold → warm start (compile cache on PVC) | 110 s → 6 s |

Best quality measured: **0.883 DES** with a vision-language model reading the page image plus the
OCR text, at $0.129 per 1k documents ([experiment 04](experiments/project/04-vision/results/REPORT.md)).

The trade-off in one picture: every served model on the same pipeline and load
([experiment 01](experiments/project/01-model-frontier/results/REPORT.md)).

![throughput vs quality](experiments/project/01-model-frontier/results/frontier.png)


## Repository layout: four domains

| Domain | What it owns | Entry point |
|---|---|---|
| [`infra/`](infra/) | Bringing the platform up: GPU host (bare metal/WSL2), cluster add-ons, model-agnostic vLLM platform (Deployment, cache, gateway, policies), environment components, **Terraform for GCP GKE**, OpenAI-compatibility check | `make infra-host infra-cluster`, `make tf-validate`, `make api-check` |
| [`observability/`](observability/) | Prometheus, Grafana, DCGM exporter, Pushgateway; dashboards as code for **system health** and **product quality** | `make observability` |
| [`project/`](project/) | The product: model choice and pipeline variants (as Kustomize Components), the extraction app, data prep (OCR), quality evaluation (EMS/ESS/SSS/DES) | `make project-build project-deploy` |
| [`experiments/`](experiments/) | Project experiments (one change, both lenses) and serving benchmarks (capacity, tuning, resilience) | `make experiment EXP=…`, `make serving-bench` |

Design decisions and the reasoning behind them: [DECISIONS.md](DECISIONS.md).

## Architecture

Two layers share one cluster. The **platform** (infra) is model-agnostic: vLLM on a GPU node,
weight cache, gateway, autoscaling, observability. The **project** (task) decides which model the
platform serves, how documents become prompts and how quality is judged.

![architecture](docs/images/architecture.svg)

The same flow as a Mermaid diagram:

```mermaid
flowchart LR
  client([client]) -->|"Bearer key\n/v1/extract · /v1/* (OpenAI API)"| gw

  subgraph k3s["Kubernetes (k3s) — namespace llm-serving"]
    gw["gateway (nginx ×2)\nauth · per-key rate limit\nSSE · least_conn over pods"]
    app["doc-extractor ×2\nOCR words → columns text (+ page image:\nINPUT_MODE text | image | image+text)\n→ guided JSON → validate"]
    subgraph gpu["GPU node — nvidia.com/gpu"]
      vllm["vLLM v0.34.0\nQwen2.5-3B-Instruct-AWQ\nprefix cache · guided decoding"]
    end
    pvc[("model-cache PVC\nweights + torch.compile cache")]
    job["model-prefetch Job"]
    keda["KEDA ScaledObject\nnum_requests_waiting"]
    gw -->|/v1/extract| app
    gw -->|/v1/* OpenAI API| vllm
    app -->|OpenAI API| vllm
    job --> pvc --> vllm
    keda -. scales .-> vllm
  end

  subgraph mon["monitoring"]
    prom[(Prometheus)]
    graf[Grafana]
    dcgm[DCGM exporter]
    pgw[Pushgateway]
  end
  vllm -. /metrics .-> prom
  app -. /metrics .-> prom
  dcgm -. GPU util/mem/power .-> prom
  exp["experiments runner\n(eval + metrics window)"] -->|quality, cost| pgw --> prom --> graf
  exp -->|annotations| graf
  exp -->|eval traffic| gw
```

## Run it

Prerequisites: a Linux GPU host (or WSL2) with the NVIDIA driver, Docker, `kubectl`, `helm`,
`kubeconform`, `uv`.

```bash
cp .env.example .env              # set GATEWAY_API_KEY
sudo make infra-host              # once: NVIDIA Container Toolkit + k3s
make up                           # device plugin, KEDA, registry, observability, app build/test, deploy, smoke test
make project-data                 # once: download invoices + OCR (cached in data/)
make experiments                  # run the project experiments (results under experiments/project/*/results)
```

Grafana: http://localhost:3000 (dashboards *vLLM serving* and *Project — invoice extraction*) ·
Prometheus: http://localhost:30090 · Gateway: http://localhost:8088.

### API

The gateway exposes two surfaces under one API key:

- **OpenAI-compatible API** (`/v1/models`, `/v1/chat/completions`, `/v1/completions`), served by
  vLLM. Any OpenAI client works by pointing `base_url` at the gateway. `make api-check` verifies it
  with the official `openai` Python SDK: model listing, chat, SSE streaming, structured outputs
  (`response_format: json_schema`), completions, and a 401 for a wrong key.
- **Product endpoint** `POST /v1/extract` (not part of the OpenAI spec): OCR words (and optionally
  the page image) in, validated invoice JSON out. Internally the app calls vLLM through the same
  OpenAI chat format, with the page as an `image_url` data URL in the vision modes.

```python
from openai import OpenAI
client = OpenAI(base_url="http://localhost:8088/v1", api_key="<GATEWAY_API_KEY>")
client.chat.completions.create(model="qwen2.5-3b-instruct", messages=[{"role": "user", "content": "hi"}])
```

`make help` lists every target; `make validate` schema-checks all 27 kustomizations (incl. CRDs)
and the Terraform without a cluster.

## Results

Raw data, per-variant JSON and generated reports live next to each experiment; nothing below is
typed by hand from memory.

### The task and how it is scored

The product extracts fields from invoices (OCR words + boxes in, validated JSON out). Each field
kind is scored with the metric that matches how it fails — details in [project/README.md](project/README.md):

![annotated invoice](docs/images/invoice-annotated.png)

*Blue: exact fields (EMS, character match). Orange: entities (ESS, Levenshtein). Green: free text
(SSS, embedding similarity). DES = 0.60·EMS + 0.25·ESS + 0.15·SSS.*

### Project experiments: quality and system cost, one change at a time

Each experiment deploys its variants on the cluster, evaluates all 485 invoices through the gateway
and reads GPU/serving metrics over the same window ([how](experiments/README.md)).

The prod row is re-measured inside each experiment; run-to-run variance ≈ ±3.4% in throughput and
cost (3 runs: 3.38–3.62 docs/s, same DES;
[production-runs.json](experiments/project/production-runs.json), `make charts`).

**01 · Model size and quantization** — [report](experiments/project/01-model-frontier/results/REPORT.md)

| Model | DES | EMS | ESS | SSS | docs/s | p95 (s) | GPU energy/doc | $/1k docs (est.) |
|---|---|---|---|---|---|---|---|---|
| Qwen2.5-0.5B FP16 | 0.442 | 0.264 | 0.787 | 0.580 | 6.30 | 3.8 | 30 J | 0.031 |
| Qwen2.5-1.5B AWQ | 0.657 | 0.537 | 0.892 | 0.744 | 4.51 | 5.0 | 55 J | 0.044 |
| Qwen2.5-1.5B FP16 | 0.592 | 0.435 | 0.909 | 0.694 | 3.86 | 5.7 | 80 J | 0.051 |
| **Qwen2.5-3B AWQ** (prod) | **0.798** | 0.766 | 0.875 | 0.797 | 3.38 | 7.1 | 79 J | 0.058 |
| Qwen2.5-7B AWQ | 0.832 | 0.759 | 0.972 | 0.890 | 2.12 | 11.2 | 146 J | 0.093 |

Smaller is faster and cheaper, and the score falls fast: 0.5B gives 1.9× the throughput of 3B at
55% of its DES. 7B buys +0.034 DES (mostly entities and free text) for 0.63× the throughput and
1.6× the cost; exact fields do not improve, because they are capped by OCR errors and a few noisy
labels rather than by the model. The **1.5B AWQ beat its own FP16 version on this task**. (This
repo's own GSM8K check ranks them the other way, 64.8% vs 72.4%:
[serving results §3](experiments/serving/results/RESULTS.md).)
The 7B model only fits at 80% of VRAM with 16 sequences, and needs the desktop to hold < 2 GiB.

**02 · Batching and parallelism** (Qwen2.5-1.5B AWQ, 32 concurrent) — [report](experiments/project/02-serving-parallelism/results/REPORT.md)

| Serving | DES | docs/s | p50 / p95 (s) | GPU util | GPU energy/doc | $/1k docs (est.) |
|---|---|---|---|---|---|---|
| 1 replica, `max-num-seqs` 8 | 0.656 | 3.57 | 8.7 / 10.4 | 92% | 82 J | 0.055 |
| 1 replica, `max-num-seqs` 64 | 0.658 | **6.20** | 4.7 / 7.4 | 61% | **32 J** | **0.032** |
| 2 replicas, time-sliced GPU | 0.658 | 4.11 | 7.1 / 10.9 | 84% | 63 J | 0.048 |

Infra-only changes move throughput 1.7× and leave quality untouched (±0.002). A larger batch
ceiling is the cheapest win: the GPU does the same work in fewer, fuller steps. Two replicas
time-sharing one GPU lose to one replica with a large batch (each gets half the KV cache and they
contend for the same SMs); replicas pay off when each has its own GPU.

**03 · OCR preprocessing** (Qwen2.5-3B AWQ) — [report](experiments/project/03-preprocessing/results/REPORT.md)

| Preprocessing | DES | EMS | ESS | SSS | docs/s |
|---|---|---|---|---|---|
| raw token stream | 0.371 | 0.292 | 0.410 | 0.623 | 3.34 |
| layout lines | 0.747 | 0.762 | 0.681 | 0.798 | 3.70 |
| **columns** (prod) | **0.797** | 0.764 | 0.874 | 0.798 | 3.48 |

The largest quality gain of the project, at no throughput cost. Rebuilding visual lines from word
boxes doubles DES; un-interleaving the side-by-side Seller | Client block lifts entities from 0.68
to 0.87, because row-wise text made the model swap the two parties. Repeat runs moved DES by
±0.002 and throughput by up to ~10%.

**04 · Reading the page image (vision-language model)** — [report](experiments/project/04-vision/results/REPORT.md)

Qwen2.5-VL-3B-Instruct-AWQ has the same 3B LLM size as production, so this compares input
modality rather than model size. Every variant receives the same request (OCR words + page image);
the pipeline decides what reaches the model. Image resolution is capped with vLLM's
`--mm-processor-kwargs '{"max_pixels": N}'` (28×28 px per visual token).

| Variant | Input to the model | DES | EMS | ESS | SSS | docs/s | p95 (s) | GPU energy/doc | $/1k docs (est.) |
|---|---|---|---|---|---|---|---|---|---|
| **Qwen2.5-3B-Instruct-AWQ** (prod) | OCR text (`columns`) | 0.798 | 0.767 | 0.871 | 0.798 | 3.62 | 6.6 | 70 J | **0.054** |
| Qwen2.5-VL-3B-Instruct-AWQ | OCR text (`columns`) | 0.764 | 0.692 | 0.904 | 0.822 | 4.12 | 5.8 | 75 J | 0.048 |
| Qwen2.5-VL-3B-Instruct-AWQ | image, ≤ 768 visual tokens | 0.627 | 0.518 | 0.773 | 0.819 | 1.79 | 25.2 | 174 J | 0.110 |
| Qwen2.5-VL-3B-Instruct-AWQ | image, ≤ 1280 visual tokens | 0.728 | 0.636 | 0.859 | 0.881 | 1.56 | 31.5 | 199 J | 0.126 |
| Qwen2.5-VL-3B-Instruct-AWQ | image, full 1240×1754 (~2.8k visual tokens) | 0.857 | 0.796 | 0.947 | 0.953 | 0.94 | 26.7 | 335 J | 0.209 |
| **Qwen2.5-VL-3B-Instruct-AWQ** | **image (≤ 1280 visual tokens) + OCR text** | **0.883** | **0.842** | 0.941 | 0.950 | 1.53 | 15.1 | 205 J | 0.129 |

- **The best quality of the project comes from giving the model both views.** Image + OCR text
  reaches 0.883 DES (+0.085 over production, above the 7B text model's 0.832) at 2.4× the cost per
  document and ~2.3× the p95 latency. The image fixes what OCR loses (layout, which party is
  which, glued words); the OCR text gives exact characters for codes and amounts.
- **Resolution is a direct quality ↔ cost dial.** Image-only DES goes 0.63 → 0.73 → 0.86 as the
  visual-token budget grows, and cost per 1k documents goes $0.110 → $0.126 → $0.209. At low resolution
  the model cannot read 7 pt digits and often loops until the 2048-token cap (81 and 52 truncated
  answers at the two lower caps, 16 at full resolution), which is also what drives their p95.
- **The VL model is not a better text model.** On OCR text alone it scores lower on exact fields
  (0.69 vs 0.77) and higher on entities; it is slightly cheaper because it writes shorter answers.
- **Decision:** production stays on the text model at $0.054 per 1k documents. Image + OCR is the
  quality tier: worth it for a second pass on documents with low-confidence fields, or for a
  customer who pays for accuracy; the cost model above prices that choice per document.
- **Next: route only low-confidence documents to the image + OCR tier, so most pages pay text-tier cost.** (Next work, not a result.)
- **Two incidents on the way** (D-024): a reordered prompt sentence made the text model answer `{}`
  on 29% of invoices, and the all-optional output schema let the VL model answer `{}` on 100% of
  images. The guided schema now requires every key (values stay nullable), the text prompt is
  pinned by a test, and an empty answer is its own metric outcome.

### Serving benchmarks (capacity, tuning, resilience)

Generic chat traffic (ShareGPT) on the raw OpenAI API — [full tables](experiments/serving/results/RESULTS.md).

![concurrency sweep](docs/charts/sweep.png)

- **Saturation:** a single Qwen2.5-3B-AWQ replica plateaus at **~2.1k output tok/s** from 64
  concurrent requests; the knee is at 32 (2.0k tok/s, TTFT p95 0.33 s). Beyond `max-num-seqs`,
  requests only queue: TTFT p95 6.6 s at 128 concurrent.
- **Batch ceiling:** `max-num-seqs` 16 caps throughput at 1.58k tok/s; 128 keeps 2.1k tok/s at 128
  concurrent and cuts TTFT p95 from 6.6 s to 1.2 s.
- **Prefix caching depends on the workload.** Chat-like traffic (1.3k-token prompts, 128-token
  answers) hit the cache for 75% of prompt tokens yet latency did not move: it is decode-bound. On a
  prefill-heavy RAG-like workload (3k-token shared contexts, 32-token answers) the same flag gave
  **9.9× requests/s** (2.2 → 21.9) and TTFT p50 1.41 s → 0.28 s.
- **Quantization (1.5B):** AWQ 3.56k vs FP16 2.99k tok/s at 64 concurrent, 2.7× smaller weights (1.1 vs 2.98 GiB),
  2.1× the KV cache.
- **Autoscaling:** KEDA on `num_requests_waiting` scaled 1 → 2 replicas ~15 s after the queue built
  up; the new replica was Ready ~60 s later; TTFT p95 2.4 s → 0.4 s, throughput flat (one GPU).
  ![autoscaling](docs/charts/autoscale.png)
- **Resilience (kill the only vLLM pod under 16 streaming clients):** graceful deletion drained all
  16 in-flight requests (0 failed), but with one GPU and `Recreate` the replacement can only start
  after the old pod releases the GPU: Ready after 86 s, traffic back after 95 s. A forced kill came
  back faster (Ready 42 s, traffic 50 s). The 8-10 s between Ready and traffic is the gateway
  re-resolving pods (D-012). With two GPUs the cloud overlay (PDB, RollingUpdate maxSurge 1) keeps
  a replica serving throughout. ![resilience](docs/charts/resilience.png)

### Cost estimate

Measured throughput priced at the on-demand list price of the cloud target
([infra/terraform/gcp-gke](infra/terraform/gcp-gke/README.md)): GCP `g2-standard-4` (1× NVIDIA L4
24 GB), us-central1, $0.7068/h (checked 2026-11-28). Formula: $ per 1k documents = $/h ÷ 3600 × (1 ÷ docs/s) × 1000; one model
owns the GPU, so GPU-seconds per document is the inverse of throughput. Production:
$0.7068 ÷ 3600 × 0.277 s × 1000 = $0.054 per 1k documents.

At this throughput, **1M documents/month ≈ 77 GPU-hours ≈ $54 on an L4**: the self-hosting break-even question in concrete numbers
(1,000,000 × GPU-seconds per document ÷ 3600 × $/h).

| Basis | Throughput | $ per 1M output tokens (L4) | $ per 1k documents (L4) |
|---|---|---|---|
| Chat traffic at saturation (3B AWQ) | 2,115 tok/s | $0.093 | — |
| Invoice extraction, production config (exp. 04 re-run) | 3.62 docs/s | — | $0.054 |
| Invoice extraction, vision image + OCR (exp. 04, best quality) | 1.53 docs/s | — | $0.129 |
| Invoice extraction, best serving config (1.5B AWQ, batch 64) | 6.20 docs/s | — | $0.032 |

Assumptions: the cloud GPU sustains the throughput measured on the RTX 3080 (it will not: decode is
memory-bandwidth-bound and an L4 has ~300 GB/s vs ~760 GB/s, so expect *lower* throughput and higher
cost per token; the 24 GB would allow a bigger batch, partly compensating); 100% utilization at the
stated operating point (divide by real average utilization); GPU instance only, no egress, storage
or control plane.

### Dashboards

Grafana shows both lenses on one timeline, with every experiment run as an annotation band.

![vLLM serving dashboard](docs/images/grafana-serving.png)
![project dashboard](docs/images/grafana-project.png)


## What I would change for real multi-node production

- **GPU node pools, one replica per GPU** (`project/deploy/overlays/cloud-gpu-pool`,
  `infra/terraform/gcp-gke`): KEDA 2..8 replicas on queue depth, the GKE cluster autoscaler adds
  `g2-standard-4` (L4) nodes for pending pods; RWX (Filestore) or a pre-loaded disk image /
  Hyperdisk ML volume for weights so a new node serves in seconds, not minutes.
- **Tensor parallelism** for models that don't fit one GPU: `tensor-parallel-size: N` on a
  multi-GPU node (e.g. `g2-standard-48`, 4× L4) requesting `nvidia.com/gpu: N`; pipeline parallelism or
  multi-node (LeaderWorkerSet / KubeRay) only past one node. TP trades per-request latency for
  memory headroom; for a 3B model, data parallelism (more replicas) is the better use of GPUs.
- **Model-aware routing**: replace nginx with Envoy/Gateway API + the Inference Extension to route
  on KV-cache load and prefix affinity, which also fixes the 5-30 s join delay of new replicas.
- **Canary rollout of model versions**: two Deployments (stable/canary) behind weighted routes,
  promoted by the same quality gate the experiments use (DES on a labeled shadow set) plus SLOs
  (TTFT p95, error rate); automatic rollback on regression.
- **Tenancy and limits**: per-tenant token quotas (not request counts), priority classes for
  interactive vs batch traffic, request size limits, mTLS, API keys from a secret manager.
- **SLOs and alerting**: TTFT p95, queue time, error rate, KV-cache saturation, preemptions,
  GPU XID errors, and the online quality proxies (valid-output rate, null-field rate) with
  burn-rate alerts.
- **Spot GPUs** for batch extraction with checkpointable work queues; on-demand for the online path.

## Known limitations (single GPU, WSL2)

- **One shared consumer GPU.** The Windows desktop holds 1.5-3.5 GiB of the 10 GiB, so vLLM is
  capped at 55% of VRAM and numbers move a little with desktop activity. Run-to-run variance was
  measured (repeat runs below) and is small for quality, larger for latency.
- **Scaling is demonstrated, not gained.** Two time-sliced replicas share the same SMs: the
  autoscaling loop works (queue → scale-out → queue drains), but aggregate throughput does not rise.
- **No tensor parallelism** can be measured with one GPU; it is configured and documented only.
- **WSL2 quirks:** no PCI info for Node Feature Discovery (node labeled by hand), NAT-forwarded pod
  egress dropped by the host (prefetch Job uses host networking), node-exporter root mount disabled.
- **Cost figures are estimates** from cloud list prices and throughput measured on a different
  GPU (see the cost section for the assumptions).
- **Dataset**: synthetic-looking rendered invoices (MIT) with a few noisy labels; quality numbers
  compare variants fairly but are not a benchmark claim.
- **Schema change between experiments:** 01–03 ran with the earlier guided schema (all keys
  optional); 04 introduced the strict one (D-024) and re-measured production at the same DES.
  Comparisons inside an experiment are unaffected; across experiments, read costs within ~10%.
- **Vision at low resolution loops:** below full resolution the VL model often repeats until the
  2048-token cap (81 and 52 truncated answers at the two lower caps), which inflates their latency
  and cost; a repetition penalty or a lower token cap was not tried.
