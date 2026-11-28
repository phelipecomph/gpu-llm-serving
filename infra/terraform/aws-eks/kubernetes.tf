# Cluster-side objects the cloud overlay depends on. Rendered once here and
# used two ways: created by the kubernetes provider when
# create_kubernetes_objects = true, or emitted as YAML (output
# storage_class_manifest) to `kubectl apply` by hand. Default is the manual
# path so `terraform plan` on a fresh checkout never needs cluster access.
locals {
  storage_class = {
    name = "shared-rwx"
    # Dynamic provisioning with EFS access points: each PVC gets its own
    # directory and POSIX identity on the shared file system, so no
    # pre-created PV is needed.
    parameters = {
      provisioningMode = "efs-ap"
      fileSystemId     = aws_efs_file_system.model_cache.id
      directoryPerms   = "700"
      basePath         = "/dynamic"
    }
    # Retain: deleting the PVC (e.g. tearing down the namespace) must not
    # throw away tens of GB of weights that cost minutes to re-download.
    reclaim_policy = "Retain"
  }

  storage_class_manifest = <<-YAML
    # Apply after `aws eks update-kubeconfig`: kubectl apply -f <this file>
    apiVersion: storage.k8s.io/v1
    kind: StorageClass
    metadata:
      name: ${local.storage_class.name}
    provisioner: efs.csi.aws.com
    reclaimPolicy: ${local.storage_class.reclaim_policy}
    volumeBindingMode: Immediate
    parameters:
      provisioningMode: ${local.storage_class.parameters.provisioningMode}
      fileSystemId: ${local.storage_class.parameters.fileSystemId}
      directoryPerms: "${local.storage_class.parameters.directoryPerms}"
      basePath: ${local.storage_class.parameters.basePath}
    ---
    # The base vLLM Deployment and DCGM exporter set runtimeClassName: nvidia
    # (needed on k3s). On the EKS NVIDIA AMI the containerd runtime is already
    # named "nvidia", so this RuntimeClass just maps the name; without it the
    # pods are rejected at admission.
    apiVersion: node.k8s.io/v1
    kind: RuntimeClass
    metadata:
      name: nvidia
    handler: nvidia
  YAML
}

resource "kubernetes_storage_class_v1" "shared_rwx" {
  count = var.create_kubernetes_objects ? 1 : 0

  metadata {
    name = local.storage_class.name
  }

  storage_provisioner = "efs.csi.aws.com"
  reclaim_policy      = local.storage_class.reclaim_policy
  volume_binding_mode = "Immediate"
  parameters          = local.storage_class.parameters

  # The provisioner can only create access points once the CSI driver is
  # running and the mount targets exist.
  depends_on = [module.eks, aws_efs_mount_target.model_cache]
}

resource "kubernetes_runtime_class_v1" "nvidia" {
  count = var.create_kubernetes_objects ? 1 : 0

  metadata {
    name = "nvidia"
  }

  handler = "nvidia"

  depends_on = [module.eks]
}
