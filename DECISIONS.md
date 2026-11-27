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

- **Decision:** k3s v1.37 on WSL2 with NVIDIA Container Toolkit on the host and the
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

- **Decision:** the `model-prefetch` Job runs with `hostNetwork: true` in `overlays/local` only.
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

## D-006 — vLLM serving flags (in `deploy/k8s/base/vllm-config.yaml`)

| Flag | Value | Why |
|---|---|---|
| `gpu-memory-utilization` | 0.55 | Fraction of *total* VRAM. The display shares the GPU; 0.9 would OOM at startup when the desktop uses 3+ GiB. |
| `max-model-len` | 4096 | Target workload fits in 4k; a shorter max length = more sequences fit in KV cache. |
| `max-num-seqs` | 64 | Batch ceiling. KV cache holds ~19 *full-context* sequences, but typical requests are far shorter, so 64 lets the scheduler pack more. Tuned in Phase 4. |
| `enable-prefix-caching` | true | Shared system prompts reuse KV blocks. A/B tested in Phase 4. |
| `quantization` | awq_marlin | Fast int4 kernels on sm_86. |
| `shutdown-timeout` | 30 | Drain in-flight requests on SIGTERM (with a 10 s `preStop` so endpoints are removed first). |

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
  A NetworkPolicy allows only the gateway, Prometheus and the load generator to reach vLLM.
- **Alternatives:** LiteLLM / Envoy AI Gateway / KServe; Traefik ingress.
- **Why:** smallest moving part that covers auth, rate limiting and streaming. A real deployment
  would add per-tenant quotas (tokens, not requests) and canary routing by model version.
- **Strategy `Recreate` for vLLM:** one GPU and no spare to surge into; RollingUpdate would deadlock.
  On a node pool with spare GPUs use `maxSurge: 1, maxUnavailable: 0`.
