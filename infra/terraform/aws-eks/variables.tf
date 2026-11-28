variable "region" {
  description = "AWS region. Pick one with g6 (NVIDIA L4) capacity in several AZs."
  type        = string
  default     = "us-east-1"
}

variable "cluster_name" {
  description = "EKS cluster name; also prefixes VPC, EFS and IAM resources."
  type        = string
  default     = "llm-serving"
}

variable "kubernetes_version" {
  description = "EKS Kubernetes minor version. Keep the cluster-autoscaler chart minor in step with it."
  type        = string
  # 1.37 has the longest standard-support window and a matching
  # cluster-autoscaler release (chart 9.60.x = CA 1.37).
  default = "1.37"
}

variable "tags" {
  description = "Extra tags applied to every resource (cost allocation, owner, ...)."
  type        = map(string)
  default     = {}
}

# --- Network ---------------------------------------------------------------

variable "vpc_cidr" {
  description = "VPC CIDR. Private subnets get a /20 each so VPC CNI (one IP per pod) never runs dry."
  type        = string
  default     = "10.40.0.0/16"
}

variable "az_count" {
  description = "Number of AZs to spread across (2 or 3). More AZs = more chances of finding L4 capacity."
  type        = number
  default     = 3

  validation {
    condition     = var.az_count >= 2 && var.az_count <= 3
    error_message = "az_count must be 2 or 3."
  }
}

variable "single_nat_gateway" {
  description = "One shared NAT gateway (cheap, single-AZ failure domain) instead of one per AZ."
  type        = bool
  default     = true
}

variable "cluster_endpoint_public_access_cidrs" {
  description = "CIDRs allowed to reach the public API endpoint. Narrow this to your office/VPN range."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

# --- Node groups -----------------------------------------------------------

variable "system_instance_type" {
  description = "Instance type for the CPU pool (gateway, Prometheus, Grafana, KEDA, CoreDNS)."
  type        = string
  default     = "m7i.xlarge"
}

variable "gpu_instance_type" {
  description = "GPU instance type. g6.xlarge = 1x NVIDIA L4 (24 GB), the smallest/cheapest L4 shape."
  type        = string
  default     = "g6.xlarge"
}

variable "gpu_min_size" {
  description = "Minimum GPU nodes. Matches the ScaledObject minReplicaCount (2) so the warm floor never waits on a node boot."
  type        = number
  default     = 2
}

variable "gpu_desired_size" {
  description = "Initial GPU nodes. Ignored after creation: the cluster autoscaler owns it from then on."
  type        = number
  default     = 2
}

variable "gpu_max_size" {
  description = "Maximum GPU nodes. Matches the ScaledObject maxReplicaCount (8) and caps spend."
  type        = number
  default     = 8
}

variable "gpu_capacity_type" {
  description = "ON_DEMAND or SPOT. Spot cuts the GPU bill substantially but replicas can be reclaimed with 2 minutes notice."
  type        = string
  default     = "ON_DEMAND"

  validation {
    condition     = contains(["ON_DEMAND", "SPOT"], var.gpu_capacity_type)
    error_message = "gpu_capacity_type must be ON_DEMAND or SPOT."
  }
}

variable "gpu_disk_size_gb" {
  description = "Root volume for GPU nodes. vLLM/CUDA images are 10+ GB and are pulled per node."
  type        = number
  default     = 200
}

# --- In-cluster bootstrap (needs cluster access, so off by default) --------

variable "create_kubernetes_objects" {
  description = "Create the shared-rwx StorageClass and nvidia RuntimeClass with the kubernetes provider. Off: apply the storage_class_manifest output by hand."
  type        = bool
  default     = false
}

variable "install_helm_addons" {
  description = "Install NVIDIA device plugin, KEDA, kube-prometheus-stack and cluster-autoscaler via Helm."
  type        = bool
  default     = false
}
