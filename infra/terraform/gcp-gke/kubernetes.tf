# Cluster-side object the cloud overlay depends on: the shared-rwx
# StorageClass. Rendered once here and used two ways: created by the
# kubernetes provider when create_kubernetes_objects = true, or emitted as
# YAML (output storage_class_manifest) to `kubectl apply` by hand. Default is
# the manual path so `terraform plan` on a fresh checkout needs no cluster.
locals {
  storage_class = {
    name = "shared-rwx"
    parameters = {
      tier    = var.filestore_tier
      network = google_compute_network.vpc.name
    }
    # Retain: deleting the PVC (e.g. tearing down the namespace) must not
    # throw away tens of GB of weights that cost minutes to re-download.
    reclaim_policy = "Retain"
  }

  storage_class_manifest = <<-YAML
    # Apply after `gcloud container clusters get-credentials`: kubectl apply -f <this file>
    apiVersion: storage.k8s.io/v1
    kind: StorageClass
    metadata:
      name: ${local.storage_class.name}
    provisioner: filestore.csi.storage.gke.io
    reclaimPolicy: ${local.storage_class.reclaim_policy}
    volumeBindingMode: Immediate
    allowVolumeExpansion: true
    parameters:
      tier: ${local.storage_class.parameters.tier}
      network: ${local.storage_class.parameters.network}
  YAML
}

resource "kubernetes_storage_class_v1" "shared_rwx" {
  count = var.create_kubernetes_objects ? 1 : 0

  metadata {
    name = local.storage_class.name
  }

  storage_provisioner    = "filestore.csi.storage.gke.io"
  reclaim_policy         = local.storage_class.reclaim_policy
  volume_binding_mode    = "Immediate"
  allow_volume_expansion = true
  parameters             = local.storage_class.parameters

  depends_on = [google_container_node_pool.system]
}
