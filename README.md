# gpu-llm-serving

Production-style LLM serving on a GPU, end to end: **vLLM on Kubernetes** with GPU scheduling,
a gateway, queue-depth autoscaling and full observability (vLLM + DCGM), serving a real
document-processing product (**invoice field extraction** from OCR). Every change is run as an
experiment that measures **task quality and system cost on the same timeline**.

Everything here was run on one machine (RTX 3080 10 GB, WSL2, k3s). All numbers are measured;
estimates are labeled as such. The one-page summary is in [REPORT.md](REPORT.md).

<!-- RESULTS-HEADLINE -->

## Repository layout: four domains

| Domain | What it owns | Entry point |
|---|---|---|
| [`infra/`](infra/) | Bringing the platform up: GPU host (bare metal/WSL2), cluster add-ons, model-agnostic vLLM platform (Deployment, cache, gateway, policies), environment components, **Terraform for AWS EKS** | `make infra-host infra-cluster`, `make tf-validate` |
| [`observability/`](observability/) | Prometheus, Grafana, DCGM exporter, Pushgateway; dashboards as code for **system health** and **product quality** | `make observability` |
| [`project/`](project/) | The product: model choice and pipeline variants (as Kustomize Components), the extraction app, data prep (OCR), quality evaluation (EMS/ESS/SSS/DES) | `make project-build project-deploy` |
| [`experiments/`](experiments/) | Project experiments (one change, both lenses) and serving benchmarks (capacity, tuning, resilience) | `make experiment EXP=…`, `make serving-bench` |

Design decisions and the reasoning behind them: [DECISIONS.md](DECISIONS.md).

## Architecture

```mermaid
flowchart LR
  client([client]) -->|"Bearer key\n/v1/extract · /v1/chat"| gw

  subgraph k3s["Kubernetes (k3s) — namespace llm-serving"]
    gw["gateway (nginx ×2)\nauth · per-key rate limit\nSSE · least_conn over pods"]
    app["doc-extractor ×2\nOCR words → columns/layout text\n→ guided JSON → validate"]
    subgraph gpu["GPU node — nvidia.com/gpu"]
      vllm["vLLM v0.34\nQwen2.5-3B-Instruct-AWQ\nprefix cache · guided decoding"]
    end
    pvc[("model-cache PVC\nweights + torch.compile cache")]
    job["model-prefetch Job"]
    keda["KEDA ScaledObject\nnum_requests_waiting"]
    gw -->|/v1/extract| app
    gw -->|/v1/chat| vllm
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

`make help` lists every target; `make validate` schema-checks all 21 kustomizations (incl. CRDs)
and the Terraform without a cluster.

<!-- RESULTS -->

## What I would change for real multi-node production

- **GPU node pools, one replica per GPU** (`project/deploy/overlays/cloud-gpu-pool`,
  `infra/terraform/aws-eks`): KEDA 2..8 replicas on queue depth, cluster autoscaler (or Karpenter)
  adds `g6` nodes for pending pods; RWX (EFS) or a pre-baked AMI/image for weights so a new node
  serves in seconds, not minutes.
- **Tensor parallelism** for models that don't fit one GPU: `tensor-parallel-size: N` on a
  multi-GPU node (e.g. `g6.12xlarge`, 4× L4) requesting `nvidia.com/gpu: N`; pipeline parallelism or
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
