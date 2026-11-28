# GKE for gpu-llm-serving

Terraform for running the same Kubernetes manifests as the local k3s setup on Google Cloud, with a
real GPU node pool. Validated (`terraform fmt`, `terraform validate`), not applied.

## What it creates

| Resource | Why |
|---|---|
| VPC + subnet (VPC-native: secondary ranges for pods and Services) | Pod IPs routable in the VPC; no overlay network |
| Cloud Router + Cloud NAT | Private nodes still reach Hugging Face (weight prefetch) and image registries |
| Regional GKE cluster, private nodes, authorized networks for the API | Control plane survives a zone outage; no node has a public IP |
| Dataplane V2 (`ADVANCED_DATAPATH`) | Enforces the platform's NetworkPolicy (vLLM reachable only from the gateway, Prometheus and labeled clients) |
| Workload Identity, least-privilege node service account | No Editor-scoped default compute identity on nodes |
| `system` node pool (`e2-standard-4`, 2..6 nodes) | Gateway, app, Prometheus, Grafana, KEDA; label `node-pool=system` |
| `gpu-l4` node pool (`g2-standard-4` = 1× NVIDIA L4 24 GB, 2..8 nodes over 3 zones) | One vLLM replica per GPU; label `node-pool=gpu-l4`, GKE adds the `nvidia.com/gpu` taint |
| GPU driver installed by GKE (`gpu_driver_version = LATEST`) | No toolkit, no NVIDIA device plugin chart, no RuntimeClass |
| Cluster autoscaler profile `OPTIMIZE_UTILIZATION` | Idle L4 nodes are removed sooner; idle GPUs are the main cost |
| Filestore CSI driver + `shared-rwx` StorageClass | ReadWriteMany model cache shared by every replica |
| Artifact Registry (Docker) | Where the doc-extractor image goes (`image_registry` output) |
| GKE managed DCGM metrics → Managed Service for Prometheus | GPU utilization, memory, power on GKE (see "Known gaps") |
| Optional Helm add-ons: KEDA 2.21.1, kube-prometheus-stack 94.2.0 | Same versions as the local setup |

## Prerequisites

- A GCP project with billing, and **L4 quota** in the region: `NVIDIA_L4_GPUS` ≥ `gpu_max_nodes`
  (check *IAM & Admin → Quotas*). New projects usually start at 0 or 1.
- `gcloud auth application-default login` (Terraform uses Application Default Credentials).
- Terraform ≥ 1.6, `kubectl`, `gcloud` with the `gke-gcloud-auth-plugin`.

## Apply

```bash
cd infra/terraform/gcp-gke
cp terraform.tfvars.example terraform.tfvars   # set project_id, narrow master_authorized_cidrs
terraform init
terraform apply
$(terraform output -raw kubeconfig_command)
```

### Cluster objects and add-ons

Pick **one** of these:

- **Terraform does it (second apply).** Set `create_kubernetes_objects = true` and
  `install_helm_addons = true` in `terraform.tfvars`, then run `terraform apply` again. The
  kubernetes and helm providers use the caller's short-lived OAuth token; nothing secret is stored.
- **Manual.** Apply the StorageClass, then install KEDA and kube-prometheus-stack with the values
  in `helm.tf`:

  ```bash
  terraform output -raw storage_class_manifest | kubectl apply -f -
  ```

  Do **not** reuse `infra/cluster/bootstrap.sh` as is: it installs the NVIDIA device plugin with
  GPU time-slicing, NodePorts and a fixed Grafana password, all specific to single-node WSL2.

### Image and workload

```bash
REG=$(terraform output -raw image_registry)
gcloud auth configure-docker ${REG%%/*}
docker build -t $REG/doc-extractor:0.5.2 project/app && docker push $REG/doc-extractor:0.5.2
# set the image in project/deploy/overlays/cloud-gpu-pool (images: newName) to $REG/doc-extractor

kubectl get nodes -l node-pool=gpu-l4 \
  -o custom-columns=NAME:.metadata.name,GPU:.status.allocatable.nvidia\\.com/gpu
kubectl apply -k project/deploy/overlays/cloud-gpu-pool
kubectl -n llm-serving get pvc model-cache      # Bound on shared-rwx (Filestore)
kubectl -n llm-serving rollout status deploy/vllm
```

Run the commands from the repo root (except the first block). The cloud overlay differs from the
local one only through `infra/platform/components/env-cloud-gpu-pool`: RWX cache, RollingUpdate
with `maxSurge: 1`, PDB, zone spread, `node-pool: gpu-l4` selector, 24 GB sizing (0.90 of VRAM,
128 sequences, 8k context), and no `runtimeClassName` (GKE does not use one).

## How GPU nodes get added

1. **KEDA scales pods.** The `vllm` ScaledObject reads vLLM queue depth from Prometheus
   (`kps-kube-prometheus-stack-prometheus.monitoring`) and moves replicas between 2 and 8.
2. **Pending pods trigger nodes.** Each replica requests `nvidia.com/gpu: 1`, one whole L4. Once
   every GPU node is taken, a new replica stays `Pending`.
3. **The GKE cluster autoscaler grows `gpu-l4`.** It knows the pool's shape (machine type,
   accelerator, label, taint), so it adds a node in whichever zone has L4 capacity
   (`location_policy = ANY`). GKE installs the driver, its device plugin advertises the GPU, and the
   pod schedules and reads weights from Filestore instead of Hugging Face. Expect a few minutes from
   Pending to Ready, which is why the floor stays at 2 warm replicas.
4. **Scale-in.** When KEDA removes replicas, the autoscaler drains idle GPU nodes
   (`OPTIMIZE_UTILIZATION` profile), never below `gpu_min_nodes`. The PDB and `maxUnavailable: 0`
   protect serving capacity during drains and node upgrades (`max_surge = 1`, `max_unavailable = 0`).

**Alternatives.** Node auto-provisioning (or GKE Autopilot with `cloud.google.com/gke-accelerator:
nvidia-l4`) creates GPU pools on demand instead of a predefined one; Spot GPUs
(`gpu_spot = true`) cut the GPU bill substantially but nodes can be reclaimed with 30 s notice,
which fits batch extraction better than the online path. KEDA works unchanged in all cases.

## Cost

The repo's estimates use this node shape: `g2-standard-4`, us-central1, on-demand **$0.7068/h**
(checked 2026-11-28). The floor of 2 GPU nodes costs about $1,030 per month before any traffic;
Filestore Basic HDD has a 1 TiB minimum. Cost per document is derived from measured throughput
(see `experiments/README.md`).

## Known gaps

- **GPU metrics.** The repo's DCGM exporter DaemonSet is written for k3s
  (`runtimeClassName: nvidia`, host driver paths). On GKE, DCGM metrics are collected by GKE
  (`monitoring_config` → `DCGM`) into Managed Service for Prometheus. The Grafana GPU panels need a
  data source pointing there, or NVIDIA's GKE-specific dcgm-exporter manifest; not done here.
- **Not applied.** Validated only; the first real apply should confirm L4 quota, Filestore
  provisioning on this VPC and the DCGM component on the chosen GKE version.

## Destroy

```bash
kubectl delete -k project/deploy/overlays/cloud-gpu-pool   # releases load balancers and PVCs first
terraform destroy
```

The StorageClass uses `reclaimPolicy: Retain`, so Filestore instances created for deleted PVCs
remain (and keep billing). List them with `gcloud filestore instances list` and delete them after
the cluster is gone.

## Notes

- `.terraform.lock.hcl` **is committed** so every machine resolves the same provider builds. It has
  linux_amd64 hashes; for other platforms run
  `terraform providers lock -platform=darwin_arm64 -platform=linux_amd64`.
- State is local by default. Use the commented GCS backend in `versions.tf` for anything shared.
- `deletion_protection = false` keeps `terraform destroy` simple for a demo; set it to `true` for a
  real environment.
