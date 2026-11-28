variable "project_id" {
  description = "GCP project that hosts the cluster."
  type        = string
}

variable "region" {
  description = "GCP region. Pick one with NVIDIA L4 (G2) capacity in several zones."
  type        = string
  default     = "us-central1"
}

variable "zones" {
  description = "Zones for the node pools. More zones = more chances of finding L4 capacity."
  type        = list(string)
  default     = ["us-central1-a", "us-central1-b", "us-central1-c"]
}

variable "cluster_name" {
  description = "GKE cluster name; also prefixes the network, service account and registry."
  type        = string
  default     = "llm-serving"
}

variable "release_channel" {
  description = "GKE release channel. REGULAR gets GPU driver and Kubernetes updates after they settle in RAPID."
  type        = string
  default     = "REGULAR"
}

variable "labels" {
  description = "Extra labels applied to resources that support them (cost allocation, owner, ...)."
  type        = map(string)
  default     = {}
}

# --- Network ---------------------------------------------------------------

variable "subnet_cidr" {
  description = "Primary range of the cluster subnet (nodes)."
  type        = string
  default     = "10.40.0.0/20"
}

variable "pods_cidr" {
  description = "Secondary range for pod IPs (VPC-native cluster)."
  type        = string
  default     = "10.44.0.0/14"
}

variable "services_cidr" {
  description = "Secondary range for Service IPs."
  type        = string
  default     = "10.48.0.0/20"
}

variable "master_ipv4_cidr" {
  description = "/28 for the control plane's private endpoint (private nodes)."
  type        = string
  default     = "172.16.0.0/28"
}

variable "master_authorized_cidrs" {
  description = "CIDRs allowed to reach the public control-plane endpoint. Narrow this to your office/VPN range."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

# --- Node pools ------------------------------------------------------------

variable "system_machine_type" {
  description = "Machine type for the CPU pool (gateway, app, Prometheus, Grafana, KEDA)."
  type        = string
  default     = "e2-standard-4"
}

variable "gpu_machine_type" {
  description = "GPU machine type. g2-standard-4 = 1x NVIDIA L4 (24 GB), the smallest/cheapest L4 shape."
  type        = string
  default     = "g2-standard-4"
}

variable "gpu_accelerator" {
  description = "Accelerator attached to each GPU node."
  type        = string
  default     = "nvidia-l4"
}

variable "gpu_min_nodes" {
  description = "Minimum GPU nodes across all zones. Matches the ScaledObject minReplicaCount (2) so the warm floor never waits on a node boot."
  type        = number
  default     = 2
}

variable "gpu_max_nodes" {
  description = "Maximum GPU nodes across all zones. Matches the ScaledObject maxReplicaCount (8) and caps spend."
  type        = number
  default     = 8
}

variable "gpu_spot" {
  description = "Use Spot VMs for the GPU pool: a large discount, but nodes can be reclaimed with 30 s notice."
  type        = bool
  default     = false
}

variable "gpu_disk_size_gb" {
  description = "Boot disk for GPU nodes. vLLM/CUDA images are 10+ GB and are pulled per node."
  type        = number
  default     = 200
}

# --- Storage ---------------------------------------------------------------

variable "filestore_tier" {
  description = "Filestore tier for the shared model cache (ReadWriteMany). BASIC_HDD is the cheapest; its minimum size is 1 TiB."
  type        = string
  default     = "BASIC_HDD"
}

# --- In-cluster bootstrap (needs cluster access, so off by default) --------

variable "create_kubernetes_objects" {
  description = "Create the shared-rwx StorageClass with the kubernetes provider. Off: apply the storage_class_manifest output by hand."
  type        = bool
  default     = false
}

variable "install_helm_addons" {
  description = "Install KEDA and kube-prometheus-stack via Helm. (GKE manages the GPU driver, device plugin and cluster autoscaler.)"
  type        = bool
  default     = false
}
