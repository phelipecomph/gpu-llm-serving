# infra/ — bring up the platform

Model-agnostic: nothing here knows which model or application runs on it. A project supplies
the model config (`vllm-config`, `model-spec`) and its app; an environment component adapts
the platform to where it runs.

```
infra/
  host/setup-gpu-host.sh         bare metal / WSL2 GPU host: NVIDIA Container Toolkit + k3s (root)
  cluster/bootstrap.sh           GPU device plugin (exclusive | timeslice), KEDA, local registry
  cluster/helm/                  pinned Helm values
  platform/base/                 vLLM Deployment + Services, weight-cache PVC + prefetch Job,
                                 nginx gateway (auth, rate limit, SSE, route table), NetworkPolicy
  platform/components/
    env-local/                   single GPU node (k3s on WSL2/workstation)
    env-cloud-gpu-pool/          managed GPU pool: RWX cache, RollingUpdate, PDB, zone spread,
                                 24 GB sizing via CLI overrides
    autoscaling/                 KEDA ScaledObject on vLLM queue depth
  terraform/gcp-gke/             VPC + GKE + L4 GPU node pool + Filestore CSI + Artifact Registry
  tools/check_openai_compat.py   gateway check with the official openai SDK (`make api-check`)
```

## Environments

| | Local (this repo's measurements) | Cloud (`terraform validate` only, not applied) |
|---|---|---|
| Host | WSL2 + RTX 3080 10 GB shared with the desktop | GKE `g2-standard-4` nodes, 1× L4 24 GB each |
| Provisioning | `sudo make infra-host` (toolkit + k3s) | `infra/terraform/gcp-gke` |
| GPU scheduling | NVIDIA device plugin, node labeled by hand (no PCI info on WSL2) | GKE installs the driver and runs its own device plugin (no RuntimeClass) |
| Replicas | 1 (exclusive) or 2 time-sliced | 2..8, one GPU each, KEDA + GKE cluster autoscaler |
| Model cache | local-path PVC (RWO) | Filestore StorageClass `shared-rwx` (RWX) |
| Overlay | `project/deploy/overlays/local` | `project/deploy/overlays/cloud-gpu-pool` |

**Bare metal** is the local column without WSL quirks: `infra/host/setup-gpu-host.sh` on any
Ubuntu GPU server with the NVIDIA driver installed, then the same `make` targets. For a fleet
the same steps would move into an Ansible role or a cloud-init/Packer image; Terraform covers
the managed-cloud path.

```bash
sudo make infra-host        # once per host
make infra-cluster          # device plugin, KEDA, registry
make tf-validate            # terraform fmt + validate (no GCP credentials needed)
make api-check              # after deploy: OpenAI API via the gateway (models, chat, SSE, json_schema, 401)
```

Design decisions (probes, drain, cache, gateway, autoscaling signal) are in `DECISIONS.md`.
