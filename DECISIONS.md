# Decisions log

Format: decision, alternatives considered, why. Newest last.

## D-001 — Model: Qwen2.5-3B-Instruct-AWQ

- **Decision:** serve `Qwen/Qwen2.5-3B-Instruct-AWQ` (int4 AWQ, ~2 GiB weights) as the main model.
- **Alternatives:** 7–8B AWQ (Qwen2.5-7B, Llama-3.1-8B, ~5.5 GiB weights); 1.5B FP16.
- **Why:** the RTX 3080 has 10 GiB, and 1.5–3.5 GiB of it is taken by the Windows desktop (WSL2 host).
  A 7B AWQ would leave < 1 GiB for KV cache, so concurrency would collapse. The 3B AWQ leaves ~2.9 GiB
  of KV cache (~76–80k tokens, ~19 concurrent full-context sequences) at `gpu-memory-utilization=0.55`.
  The quantization comparison uses `Qwen2.5-1.5B-Instruct` FP16 vs AWQ (same model, both fit).
- **Note:** Qwen2.5-3B is under the Qwen Research license (non-commercial). Fine for a demo; a
  commercial deployment would pick an Apache-2.0 model of the same size.

## D-002 — Kubernetes: k3s single node + NVIDIA device plugin (no GPU Operator)

- **Decision:** k3s (latest stable at install time, v1.37 here) on WSL2 with NVIDIA Container Toolkit on the host and the
  `nvidia-device-plugin` Helm chart (v0.20.2) with `runtimeClassName: nvidia`.
- **Alternatives:** GPU Operator; kind/k3d; Docker Compose fallback.
- **Why:** GPU Operator manages drivers/toolkit on the node, which does not apply on WSL2 (the driver
  belongs to Windows). k3s auto-registers the `nvidia` containerd runtime when the toolkit is present.
  The device plugin detects `platform: wsl` and uses NVML through `/dev/dxg`.
- **Gotcha:** WSL2 exposes no PCI device for the GPU, so Node Feature Discovery labels are absent.
  The node is labeled manually with `nvidia.com/gpu.present=true` so the plugin DaemonSet schedules.
- Traefik is disabled (host port 80 is taken); the gateway uses k3s ServiceLB on port 8088.

## D-003 — Image pinned to `vllm/vllm-openai:v0.34.0`

- **Why:** latest stable release at build time. Nightlies change flags and metric names; benchmark
  numbers must be reproducible against a fixed engine version.

## D-004 — Weight prefetch Job uses hostNetwork in the local overlay

- **Decision:** the `model-prefetch` Job runs with `hostNetwork: true` in the `env-local` component only.
- **Alternatives:** debug host NAT (iptables/nftables + WSL mirrored networking + Tailscale/ZeroTier
  rules, needs root); pre-seed the PVC by copying from the host cache.
- **Why:** on this host, NAT-forwarded egress is dropped for both k3s pods *and* Docker bridge
  containers (DNS resolves, TCP to the internet times out), while in-cluster traffic works. It is a
  host networking issue, not a Kubernetes one, and only the prefetch needs the internet. Time-boxed;
  the base manifests are unchanged and correct for a normal node.

## D-005 — Model weights and compile cache on a PVC, prefetched by a Job

- **Decision:** a `model-cache` PVC holds `HF_HOME` and `VLLM_CACHE_ROOT`. A Job prefetches weights;
  vLLM runs with `HF_HUB_OFFLINE=1` and an init container that waits for the weights.
- **Alternatives:** download on startup (init container with network); bake weights into the image.
- **Why:** no network dependency on the serving path, no re-download on restart, and the
  `torch.compile` / CUDA graph cache survives restarts. Measured: engine init **110 s cold → 6 s warm**
  (same pod spec, cache on PVC). Baking weights into images is an option for large fleets but makes
  images huge and couples model and engine versions.

## D-006 — vLLM serving flags (in `project/model/*/vllm.yaml`)

| Flag | Value | Why |
|---|---|---|
| `gpu-memory-utilization` | 0.55 | Fraction of *total* VRAM. The display shares the GPU; 0.9 would OOM at startup when the desktop uses 3+ GiB. |
| `max-model-len` | 4096 | Target workload fits in 4k; a shorter max length = more sequences fit in KV cache. |
| `max-num-seqs` | 64 | Batch ceiling. KV cache holds ~19 *full-context* sequences, but typical requests are far shorter, so 64 lets the scheduler pack more. Tuned in experiments/serving/results/RESULTS.md §2b. |
| `enable-prefix-caching` | true | Shared system prompts reuse KV blocks. A/B tested in experiments/serving/results/RESULTS.md §2a. |
| `quantization` | awq_marlin | Fast int4 kernels on sm_86. |
| `shutdown-timeout` | 30 | Drain in-flight requests on SIGTERM (with a 10 s `preStop` so endpoints are removed first). |
| `structured-outputs-config` | xgrammar, `disable_any_whitespace` | Compact guided JSON (D-018). |

These are the production (3B AWQ) values. Exceptions: the 7B AWQ config needs 0.80 of VRAM and
16 sequences to fit; the vision model (Qwen2.5-VL-3B AWQ) uses 0.62, 32 sequences, an 8192-token
context, `limit-mm-per-prompt` (one image) and `mm-processor-kwargs` (image resolution cap).

## D-007 — Probes: `/health` behind a long startupProbe

- `/health` only returns 200 after the engine loaded weights, profiled memory and captured CUDA
  graphs, so readiness means "can serve", not "process up". The startupProbe allows 10 min for a
  cold start; liveness only begins after startup succeeded, so a slow compile is never killed.

## D-008 — `enableServiceLinks: false` on the vLLM pod

- A Service named `vllm` makes the kubelet inject `VLLM_PORT=tcp://10.43.x.x:8000`, which vLLM reads
  as its own `VLLM_PORT` setting and crashes at startup. Disabling service links avoids it.

## D-009 — Gateway: nginx with API-key auth and per-key rate limit

- **Decision:** 2-replica nginx in front of vLLM: Bearer API key from a Secret, `limit_req` keyed on
  the key (100 r/s, burst 200), `proxy_buffering off` for SSE streaming, 300 s read timeout.
  A NetworkPolicy allows only the gateway, Prometheus, the load generator and in-cluster clients
  labeled `llm-serving/client: "true"` (the doc-extractor app) to reach vLLM.
- **Alternatives:** LiteLLM / Envoy AI Gateway / KServe; Traefik ingress.
- **Why:** smallest moving part that covers auth, rate limiting and streaming. A real deployment
  would add per-tenant quotas (tokens, not requests) and canary routing by model version.
- **Strategy `Recreate` for vLLM:** one GPU and no spare to surge into; RollingUpdate would deadlock.
  On a node pool with spare GPUs use `maxSurge: 1, maxUnavailable: 0`.

## D-010 — GPU metrics: DCGM exporter works on WSL2; node-exporter needs a tweak

- **Decision:** run `dcgm-exporter` 4.5.2 as a DaemonSet with `NVIDIA_VISIBLE_DEVICES=all` and **no**
  `nvidia.com/gpu` request (it must not take a GPU unit away from inference).
- **Alternatives:** `nvidia_gpu_exporter` (nvidia-smi based), the planned fallback.
- **Why:** DCGM is the standard on GPU node pools, and here it reports utilization, framebuffer,
  power and temperature correctly through `/dev/dxg`. Profiling counters (SM occupancy,
  tensor-core activity) are not validated on WSL2.
- node-exporter's host-root mount fails on WSL2 (`/` is not a shared mount): `hostRootFsMount: false`.
- Prometheus is exposed via NodePort 30090 because its Service also publishes 8080, taken on this host.

## D-011 — Configs via kustomize `configMapGenerator`

- vLLM and nginx configs live as plain files (`infra/platform/base/config/`, `project/model/*/vllm.yaml`) and are turned into
  hash-suffixed ConfigMaps, so any config change rolls the pods that use it. Found the hard way: an
  in-place ConfigMap edit left the gateway on a stale config.

## D-012 — Gateway balances over pods (headless Service + nginx `resolve` + `least_conn`)

- **Problem:** nginx keepalive to a ClusterIP pins pooled connections to the first pod, so a newly
  scaled replica gets almost no traffic.
- **Decision:** headless `vllm-headless` Service, nginx upstream `server ... resolve` (OSS 1.27+)
  re-resolved every 5 s, `least_conn` (LLM requests are long and uneven, round-robin is a poor fit),
  `proxy_next_upstream error timeout` with 2 tries.
- **Cost:** a new replica joins the pool up to ~5-30 s after it is Ready (nginx `valid=5s` + CoreDNS
  negative caching). A production setup would use an endpoint-aware proxy (Envoy/Gateway API,
  or the Gateway API Inference Extension) that watches EndpointSlices and routes on KV-cache load.

## D-013 — Autoscaling on queue depth with KEDA (1 ↔ 2 replicas on a time-sliced GPU)

- **Signal:** `sum(avg_over_time(vllm:num_requests_waiting[30s]))`, `AverageValue` target 4 per
  replica. Waiting > 0 means the running batch is full (`max-num-seqs` or KV cache), i.e. users now
  pay queueing delay in TTFT. CPU is meaningless for a GPU-bound server.
- **Behavior:** scale up 1 pod / 30 s with no stabilization; scale down after 180 s stabilization,
  1 pod / 60 s (a new replica costs ~60 s even with a warm compile cache).
- **Single-GPU honesty:** NVIDIA device-plugin time-slicing advertises the GPU as 2 units. Two
  replicas share the same SMs and memory bandwidth: they relieve queueing but add no capacity.
  Measured (experiments/serving/results/autoscale-timeslice): TTFT p95 2.4 s → 0.4 s after scale-out, output throughput
  ~2.9k → ~2.5k tok/s (GPU was already at 99%). On one GPU, a bigger `max-num-seqs` on one replica is
  the better use of the hardware. The same ScaledObject drives real capacity on a node pool
  (`env-cloud-gpu-pool` + `autoscaling` components: 2..8 replicas, one GPU each, cluster autoscaler adds nodes).
- The autoscale demo uses Qwen2.5-1.5B-AWQ at `gpu-memory-utilization 0.28` per replica so that two
  replicas plus the Windows desktop fit in 10 GiB.

## D-014 — Benchmark client: `vllm bench serve` with ShareGPT, through the gateway

- **Decision:** the vLLM benchmark client (same pinned image, no GPU), OpenAI chat endpoint, through
  the authenticated gateway (what a user sees), ShareGPT V3 conversations for a realistic
  input/output length distribution, fixed seed.
- **Alternatives:** GuideLLM, Locust. vLLM's client reports TTFT/TPOT/ITL/E2E percentiles per run
  and saves per-request JSON, which is what the analysis needs; Locust would need custom streaming
  instrumentation.

## D-015 — Repository organized by domain; model and pipeline as Kustomize Components

- **Decision:** four top-level domains: `infra/` (brings the platform up, model-agnostic),
  `observability/`, `project/` (the product: model choice, app, data, evaluation) and
  `experiments/`. The vLLM platform takes its model from two ConfigMaps (`vllm-config`,
  `model-spec`) that a `project/model/<name>` Component generates; pipeline knobs come from a
  `project/pipeline/<name>` Component; environments are `infra/platform/components/env-*`.
- **Why:** an experiment becomes a *composition* (platform + app + model + pipeline + env), so
  variants differ by exactly the components that change, and production is just one more
  composition (`project/deploy/overlays/local`). Infra changes never touch the project and
  vice versa.

## D-016 — Project dataset: invoices with real OCR (CORD dropped)

- **Decision:** `katanaml-org/invoices-donut-data-v1` (MIT, 501 rendered invoices with labels),
  OCR'd once with RapidOCR (ONNX, CPU) at half resolution and cached.
- **Alternatives:** CORD-v2 receipts (first choice), SROIE.
- **Why:** the scoring scheme needs three field kinds: exact (codes, amounts), entities (names,
  addresses) and free text (descriptions). CORD has no store/entity fields (removed for privacy)
  and no free text. The invoices set has all three, and running real OCR keeps realistic errors
  (glued words, I/l and S/5 confusions). Half resolution cut OCR time several-fold with the same
  text quality. 16 documents with malformed labels are excluded (485 evaluated).
- Label noise remains in a few kept documents (e.g. IBANs with duplicated digits); it caps EMS
  for every variant equally and is called out in the reports.

## D-017 — Quality scores by field kind: EMS / ESS / SSS → DES

- **EMS** (exact match: codes, dates, amounts, VAT, quantities), **ESS** (normalized Levenshtein:
  names, addresses), **SSS** (cosine of `bge-small-en-v1.5` embeddings: item descriptions),
  **DES** = 0.60·EMS + 0.25·ESS + 0.15·SSS.
- **Why:** each field kind fails differently. A wrong digit makes an amount useless (binary),
  an OCR slip in a company name is still usable (graded), a re-wrapped description keeps its
  meaning (semantic). Exact fields carry money and matching, so they dominate the consolidated
  score. Whitespace is ignored in EMS because OCR spacing carries no meaning in amounts.
- Embeddings run on CPU (fastembed/ONNX) so evaluation never competes with serving for the GPU.

## D-018 — Compact guided JSON (`disable_any_whitespace`)

- **Finding:** with schema-guided decoding the grammar allowed free whitespace and the model
  produced pretty-printed JSON: ~40% more output tokens, and invoices with many items hit the
  token limit (`finish_reason=length`, 8-36 truncated documents per run).
- **Decision:** `structured-outputs-config: {backend: xgrammar, disable_any_whitespace: true}` in
  every model config, `max_tokens` 2048, and the app reports `truncated` separately from
  `invalid_json` (online metric).

## D-019 — `columns` preprocessing in production (decided by experiment 03)

- The `layout` text interleaves the side-by-side Seller | Client block, and the model swapped
  parties. `columns` emits aligned two-segment runs column by column (tables stay row-wise).
  Experiment 03 measured it at equal throughput with a large entity-score gain, so it became the
  production pipeline and the fixed pipeline of experiments 01 and 02.

## D-020 — Experiment results through the Pushgateway; runs annotated in Grafana

- Batch evaluation output is pushed as `experiment_result{experiment,variant,metric}` and every
  run window is a Grafana annotation. Quality and system metrics then sit on one timeline and one
  dashboard. The Pushgateway is the standard sink for job results; live services are scraped.

## D-021 — Local registry and immutable image tags

- The app image goes to a `registry:2` on `localhost:5000`, which k3s' containerd pulls over plain
  HTTP without extra config. Each app change gets a new tag: a reused tag with
  `imagePullPolicy: IfNotPresent` silently kept the old image on the node (seen once).

## D-022 — Terraform for the cloud path, host script for bare metal

- `infra/terraform/gcp-gke`: VPC-native network with Cloud NAT, a regional private GKE cluster
  (Dataplane V2, so the NetworkPolicy is enforced; Workload Identity), a `system` node pool and a
  `gpu-l4` node pool of `g2-standard-4` (1× L4) across three zones with `location_policy = ANY`,
  Filestore CSI + `shared-rwx` StorageClass for the weight cache, Artifact Registry for the app
  image, a least-privilege node service account. Cluster objects and Helm add-ons are opt-in
  variables so `plan` needs no cluster access. Validated (`fmt`, `validate`), not applied.
- **Why GKE (2026-11-28, replaced an EKS version):** GKE installs the NVIDIA driver and runs its
  own device plugin and cluster autoscaler, so the cloud path has fewer moving parts (no device
  plugin chart, no RuntimeClass, no autoscaler IAM). The cloud component removes
  `runtimeClassName: nvidia` (a k3s detail) and keeps the `node-pool: gpu-l4` selector; GKE taints
  GPU nodes `nvidia.com/gpu=present:NoSchedule`, which the existing toleration covers. Cost
  estimates use the `g2-standard-4` on-demand price ($0.7068/h, us-central1).
- **Known gap:** the repo's DCGM exporter DaemonSet is written for k3s. On GKE, GPU metrics come
  from GKE's managed DCGM collection (enabled in Terraform) into Managed Service for Prometheus;
  pointing the Grafana GPU panels at it, or deploying NVIDIA's GKE-specific exporter, is left to
  the first real apply.
- Bare metal uses `infra/host/setup-gpu-host.sh` (toolkit + k3s); for a fleet it would become an
  Ansible role or a baked image.

## D-023 — Variant overrides patch CLI flags, never copy config files

- **Incident:** a serving variant (`max-num-seqs 8`) was defined as a full copy of the model's vLLM
  config. The model config later gained the compact-JSON setting (D-018); the copy did not, and the
  variant silently ran a different decoding setup. The entity score collapsed to 0.05 while EMS
  looked normal — the per-field-kind scores are what exposed it.
- **Decision:** overrides are Kustomize Components that only replace the container `args` with
  `--config <model config>` plus the flags under test (vLLM gives CLI flags precedence). A variant
  can no longer drift from the configuration it is compared against. The affected run was discarded
  and repeated.

## D-024 — Vision input as a pipeline mode; guided schema must not accept `{}`

- **Vision:** the app takes an optional page `image` (base64) and an `INPUT_MODE` from the
  pipeline component: `text` (OCR words, production), `image` (page image only) or `image+text`
  (both). The model is Qwen2.5-VL-3B-Instruct-AWQ: the same 3B LLM size as production, so
  experiment 04 compares input modality, not model size. Image resolution is a vLLM flag
  (`--mm-processor-kwargs '{"max_pixels": N}'`), varied with the D-023 override pattern. The eval
  sends the image to every variant (text variants ignore it), so request size is the same across
  variants.
- **Incident 1 (prompt):** refactoring the system prompt into shared parts moved one sentence.
  The 3B text model then answered `{}` on 141 of 485 invoices; DES fell from 0.798 to 0.558.
  The text prompt is now byte-identical to the one experiments 01–03 used and a unit test pins
  its hash: changing it is a model change and goes through an experiment.
- **Incident 2 (schema):** the VL model answered `{}` on 63/485 invoices from OCR text and on
  485/485 from the image, although it reads the image correctly when asked in free text. Root
  cause: every key of the output schema was optional, so the grammar accepted `{}` and closing
  the object at once was the most likely path.
- **Decision:** guided decoding uses a copy of the schema in which every key is required (values
  stay nullable); validation of the answer stays lenient. `{}` is no longer reachable. A
  schema-valid but empty answer is also its own outcome (`extract_requests_total{outcome="empty"}`,
  `error: "empty"`), so a regression of this kind shows on the dashboard instead of inside "ok".
  The schema change applies to production too; its effect on the text model is measured by the
  `text-3b` variant of experiment 04 (experiments 01–03 ran with the old schema).
