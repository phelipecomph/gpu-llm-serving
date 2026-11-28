output "project_id" {
  description = "GCP project of the cluster."
  value       = var.project_id
}

output "region" {
  description = "Region of the (regional) cluster."
  value       = var.region
}

output "cluster_name" {
  description = "GKE cluster name."
  value       = google_container_cluster.this.name
}

output "cluster_endpoint" {
  description = "GKE control-plane endpoint."
  value       = google_container_cluster.this.endpoint
}

output "kubeconfig_command" {
  description = "Command that writes a kubeconfig context for this cluster."
  value       = "gcloud container clusters get-credentials ${google_container_cluster.this.name} --region ${var.region} --project ${var.project_id}"
}

output "image_registry" {
  description = "Artifact Registry path for the doc-extractor image (the cloud overlay's REGISTRY)."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.images.repository_id}"
}

output "gpu_node_pool" {
  description = "GPU node pool resized by the GKE cluster autoscaler."
  value       = google_container_node_pool.gpu_l4.name
}

output "storage_class_manifest" {
  description = "shared-rwx StorageClass YAML (Filestore), for when create_kubernetes_objects = false."
  value       = local.storage_class_manifest
}
