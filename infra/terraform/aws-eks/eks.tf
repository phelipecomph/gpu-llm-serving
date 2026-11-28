locals {
  gpu_labels = {
    "node-pool"              = "gpu-l4"
    "nvidia.com/gpu.present" = "true"
  }

  # Keeps everything except GPU-tolerating pods off the expensive nodes.
  gpu_taint = {
    key    = "nvidia.com/gpu"
    value  = "true"
    effect = "NO_SCHEDULE"
  }
}

module "eks" {
  source  = "terraform-aws-modules/eks/aws"
  version = "~> 21.30"

  name               = var.cluster_name
  kubernetes_version = var.kubernetes_version

  endpoint_public_access       = true
  endpoint_public_access_cidrs = var.cluster_endpoint_public_access_cidrs
  endpoint_private_access      = true

  # Whoever runs `terraform apply` becomes cluster-admin via an access entry
  # (no aws-auth ConfigMap to hand-edit).
  enable_cluster_creator_admin_permissions = true

  # IRSA (OIDC provider) for workloads that still expect it; new roles in this
  # stack use EKS Pod Identity, which needs no per-cluster trust policy.
  enable_irsa = true

  vpc_id     = module.vpc.vpc_id
  subnet_ids = module.vpc.private_subnets

  addons = {
    # Must exist before nodes join or they never become Ready.
    vpc-cni = {
      before_compute = true
    }
    eks-pod-identity-agent = {
      before_compute = true
    }
    kube-proxy = {}
    coredns    = {}
    # ReadWriteMany model cache: weights are downloaded once by the prefetch
    # Job and read by every replica, instead of each new GPU node pulling
    # ~16 GB from Hugging Face before it can serve.
    aws-efs-csi-driver = {
      pod_identity_association = [{
        role_arn        = module.efs_csi_pod_identity.iam_role_arn
        service_account = "efs-csi-controller-sa"
      }]
    }
  }

  eks_managed_node_groups = {
    # CPU pool: gateway, Prometheus, Grafana, KEDA, CoreDNS. Sized so the
    # control-plane-ish add-ons never compete with vLLM for a GPU node.
    system = {
      ami_type       = "AL2023_x86_64_STANDARD"
      instance_types = [var.system_instance_type]
      min_size       = 2
      max_size       = 3
      desired_size   = 2

      labels = {
        "node-pool" = "system"
      }
    }

    # GPU pool: one L4 per node, one vLLM replica per GPU.
    gpu-l4 = {
      # EKS-optimized accelerated AMI: NVIDIA driver + container toolkit are
      # baked in (containerd's default runtime is nvidia), so no GPU Operator
      # is needed; only the device plugin to advertise nvidia.com/gpu.
      ami_type       = "AL2023_x86_64_NVIDIA"
      instance_types = [var.gpu_instance_type]
      capacity_type  = var.gpu_capacity_type

      min_size     = var.gpu_min_size
      max_size     = var.gpu_max_size
      desired_size = var.gpu_desired_size

      # The module uses a custom launch template, so disk size is set on the
      # block device rather than via disk_size. gp3: baseline 3000 IOPS at no
      # extra cost speeds up the multi-GB image extraction on scale-out.
      block_device_mappings = {
        xvda = {
          device_name = "/dev/xvda"
          ebs = {
            volume_size           = var.gpu_disk_size_gb
            volume_type           = "gp3"
            encrypted             = true
            delete_on_termination = true
          }
        }
      }

      labels = local.gpu_labels
      taints = {
        gpu = local.gpu_taint
      }

      # A rolling AMI update replaces one GPU node at a time: with the PDB and
      # maxUnavailable=0 on the Deployment, capacity never drops below min.
      update_config = {
        max_unavailable = 1
      }

      # Cluster-autoscaler auto-discovery. EKS already tags the ASG with the
      # enabled/owned keys; these are on the node group for visibility. The
      # node-template tags (below, on the ASG itself) are what let CA scale
      # this group from zero.
      tags = {
        "k8s.io/cluster-autoscaler/enabled"             = "true"
        "k8s.io/cluster-autoscaler/${var.cluster_name}" = "owned"
      }
    }
  }

  node_security_group_tags = {
    # Lets Karpenter discover the node SG if it later replaces the GPU node group.
    "karpenter.sh/discovery" = var.cluster_name
  }
}

# Managed node groups do not copy their labels/taints onto the ASG, so CA
# cannot predict what a new node would look like when the group is at zero
# (or when every existing node is full). These tags describe the template:
# a node with 1 GPU, the gpu-l4 label and the GPU taint. This replaces
# eksctl's `propagateASGTags: true`.
locals {
  gpu_asg_template_tags = merge(
    { for k, v in local.gpu_labels : "k8s.io/cluster-autoscaler/node-template/label/${k}" => v },
    {
      "k8s.io/cluster-autoscaler/node-template/taint/${local.gpu_taint.key}" = "${local.gpu_taint.value}:NoSchedule"
      "k8s.io/cluster-autoscaler/node-template/resources/nvidia.com/gpu"     = "1"
    },
  )
}

resource "aws_autoscaling_group_tag" "gpu_node_template" {
  for_each = local.gpu_asg_template_tags

  # A managed node group is backed by exactly one ASG.
  autoscaling_group_name = one(module.eks.eks_managed_node_groups["gpu-l4"].node_group_autoscaling_group_names)

  tag {
    key                 = each.key
    value               = each.value
    propagate_at_launch = false
  }
}

# --- Pod Identity roles ----------------------------------------------------

module "efs_csi_pod_identity" {
  source  = "terraform-aws-modules/eks-pod-identity/aws"
  version = "~> 2.11"

  name                      = "${var.cluster_name}-efs-csi"
  attach_aws_efs_csi_policy = true
}

# Created even when Helm add-ons are off: it is free, and it is the IAM half
# of the eksctl `autoScaler: true` add-on policy.
module "cluster_autoscaler_pod_identity" {
  source  = "terraform-aws-modules/eks-pod-identity/aws"
  version = "~> 2.11"

  name                             = "${var.cluster_name}-cluster-autoscaler"
  attach_cluster_autoscaler_policy = true
  cluster_autoscaler_cluster_names = [module.eks.cluster_name]

  associations = {
    this = {
      cluster_name    = module.eks.cluster_name
      namespace       = "kube-system"
      service_account = "cluster-autoscaler"
    }
  }
}
