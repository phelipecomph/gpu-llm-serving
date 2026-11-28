# EKS for gpu-llm-serving

Terraform for running the same Kubernetes manifests as the local k3s setup on
AWS, with a real GPU node pool. It expresses the design of
`deploy/cloud/eksctl-cluster.yaml` and is meant to replace it.

## What it creates

| Piece | Details |
|---|---|
| VPC (`terraform-aws-modules/vpc/aws` ~> 6.9) | 3 AZs (`az_count`, 2-3), private /20 subnets for nodes, small public subnets, **one** NAT gateway (`single_nat_gateway = false` gives one per AZ) |
| EKS (`terraform-aws-modules/eks/aws` ~> 21.30) | Kubernetes `1.37` by default (`kubernetes_version`), IRSA + EKS Pod Identity, access entry making the creator cluster-admin |
| Add-ons | `vpc-cni`, `eks-pod-identity-agent`, `kube-proxy`, `coredns`, `aws-efs-csi-driver` (IAM role via Pod Identity) |
| Node group `system` | `m7i.xlarge`, 2-3 nodes, label `node-pool=system` |
| Node group `gpu-l4` | `g6.xlarge` (1x NVIDIA L4), 2/2/8 (min/desired/max), AMI `AL2023_x86_64_NVIDIA`, 200 GB gp3, labels `node-pool=gpu-l4` + `nvidia.com/gpu.present=true`, taint `nvidia.com/gpu=true:NoSchedule`, cluster-autoscaler discovery and node-template ASG tags |
| EFS | Encrypted, elastic throughput, mount target per private subnet, SG allowing NFS (2049) only from the node SG |
| Kubernetes objects (optional) | StorageClass `shared-rwx` (`efs.csi.aws.com`, access-point dynamic provisioning, `Retain`) and RuntimeClass `nvidia` |
| Helm (optional) | NVIDIA device plugin 0.20.2, kube-prometheus-stack 94.2.0, KEDA 2.21.1, cluster-autoscaler 9.60.1 (IAM role is always created) |

Both optional groups are **off by default**, so `terraform plan` on a fresh
checkout only talks to AWS and never needs a reachable cluster.

## Rough cost (estimate)

These are us-east-1 on-demand list prices and will drift. Check the AWS pricing
page before relying on them.

| Item | Hourly (estimate) |
|---|---|
| GPU pool at min, 2 x g6.xlarge @ ~$0.805 | **~$1.61** |
| GPU pool at max, 8 x g6.xlarge | ~$6.44 |
| System pool, 2 x m7i.xlarge @ ~$0.20 | ~$0.40 |
| EKS control plane | ~$0.10 |
| NAT gateway (single), excluding data processing | ~$0.045 |
| **Idle floor total** | **~$2.15/h (~$1,600/month)** |

The bill is also affected by EBS (200 GB gp3 per GPU node), EFS storage and
elastic-throughput reads, NAT data processing (image and weight downloads), and
cross-AZ traffic. Run `terraform destroy` when you are done. The GPU floor is
most of the cost.

## Apply

Prerequisites: Terraform >= 1.6, AWS CLI v2 with credentials, kubectl. Your
account also needs **G and VT instance vCPU quota** in the region. Each
g6.xlarge uses 4 vCPUs, so the max of 8 nodes needs 32.

```bash
cd infra/terraform/aws-eks
cp terraform.tfvars.example terraform.tfvars   # edit: region, API CIDRs, tags

terraform init
terraform plan -out tfplan
terraform apply tfplan                         # ~15-20 min

$(terraform output -raw kubeconfig_command)
kubectl get nodes -L node-pool
```

### Cluster-side bootstrap

Pick **one** of these:

- **Terraform does it (second apply).** Set `create_kubernetes_objects = true`
  and `install_helm_addons = true` in `terraform.tfvars`, then run
  `terraform apply` again. The kubernetes and helm providers authenticate with
  `aws eks get-token`, so they need the AWS CLI on PATH.
- **Manual.** Apply the StorageClass and RuntimeClass, then install the charts
  with the same values as `helm.tf`:

  ```bash
  terraform output -raw storage_class_manifest | kubectl apply -f -
  ```

  Do **not** reuse `scripts/cluster/bootstrap.sh` as is. Its values are for
  single-node WSL2: GPU time-slicing, NodePorts, and a fixed Grafana password.

Why the RuntimeClass is needed: the base vLLM Deployment and the DCGM exporter
set `runtimeClassName: nvidia`. On the EKS NVIDIA AMI the containerd runtime is
already called `nvidia`, so the RuntimeClass only maps that name. Without it,
admission rejects the pods.

### Deploy the workload

```bash
kubectl get nodes -l node-pool=gpu-l4 \
  -o custom-columns=NAME:.metadata.name,GPU:.status.allocatable.nvidia\\.com/gpu
kubectl apply -k deploy/k8s/monitoring          # DCGM exporter, ServiceMonitor, dashboard
kubectl apply -k deploy/k8s/overlays/cloud-gpu-pool
kubectl -n llm-serving get pvc model-cache      # Bound on shared-rwx (EFS)
kubectl -n llm-serving rollout status deploy/vllm
```

Run the commands from the repo root.

## How GPU nodes get added

1. **KEDA scales pods.** The `vllm` ScaledObject reads vLLM queue depth from
   Prometheus (`kps-kube-prometheus-stack-prometheus.monitoring`) and moves
   replicas between 2 and 8.
2. **Pending pods trigger nodes.** Each replica requests `nvidia.com/gpu: 1`,
   which is one whole L4. Once every GPU node is taken, a new replica stays
   `Pending`.
3. **cluster-autoscaler grows the ASG.** It discovers the `gpu-l4` ASG through
   the `k8s.io/cluster-autoscaler/*` tags. The node-template tags (label, taint,
   `resources/nvidia.com/gpu=1`) tell it that a new node would fit the pod, even
   when the group is at zero. It raises the desired count, and a g6 node boots
   with the driver preinstalled. The device plugin then advertises the GPU and
   the pod schedules. It also pulls weights from EFS rather than Hugging Face.
   Expect a few minutes from Pending to Ready. That is why `min = 2` stays warm.
4. **Scale-in.** When KEDA removes replicas, CA drains a GPU node after it has
   been idle for 10 min (`scale-down-unneeded-time`), keeping the floor at 2.
   The PDB and `maxUnavailable: 0` protect serving capacity during the drain.

**Karpenter instead of CA.** Karpenter picks instance types per pending pod
(for example g6.2xlarge when g6.xlarge is out of capacity, or Spot with
On-Demand fallback) and does not need ASG tags. To switch:

1. Drop or shrink the `gpu-l4` node group.
2. Install Karpenter. `terraform-aws-modules/eks/aws//modules/karpenter`
   creates its IAM and SQS resources, and the node SG is already tagged
   `karpenter.sh/discovery`.
3. Define a `NodePool` with the same label and taint, and an `EC2NodeClass`
   using the AL2023 NVIDIA AMI alias.

KEDA keeps working unchanged in either case.

## Destroy

```bash
kubectl delete -k deploy/k8s/overlays/cloud-gpu-pool   # releases LBs/PVCs first
terraform destroy
```

The StorageClass uses `reclaimPolicy: Retain`, so EFS access points created for
deleted PVCs are left behind. If `terraform destroy` reports the file system as
in use, list them with `aws efs describe-access-points --file-system-id
$(terraform output -raw efs_file_system_id)`, delete them, and re-run. If you created a
Service of type LoadBalancer outside Terraform, delete it before destroying, or
the VPC deletion will hang on its ENIs.

## Notes

- `.terraform.lock.hcl` **is committed** so every machine resolves the same
  provider builds. It has linux_amd64 hashes. For other platforms, run
  `terraform providers lock -platform=darwin_arm64 -platform=linux_amd64`.
- State is local by default. Use the commented S3 backend in `versions.tf` for
  anything shared. State contains the cluster CA and resource IDs, but no
  credentials.
- Spot: set `gpu_capacity_type = "SPOT"` for a large GPU discount, at the cost
  of 2-minute interruptions.
