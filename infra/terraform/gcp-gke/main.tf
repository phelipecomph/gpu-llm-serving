locals {
  labels = merge({ project = "gpu-llm-serving", managed-by = "terraform" }, var.labels)
}

# APIs the stack needs. disable_on_destroy = false: other workloads in the
# project may depend on them.
resource "google_project_service" "apis" {
  for_each = toset([
    "compute.googleapis.com",
    "container.googleapis.com",
    "file.googleapis.com",
    "artifactregistry.googleapis.com",
  ])
  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

# Registry for the doc-extractor image (the cloud overlay's REGISTRY).
resource "google_artifact_registry_repository" "images" {
  project       = var.project_id
  location      = var.region
  repository_id = var.cluster_name
  format        = "DOCKER"
  description   = "gpu-llm-serving application images"
  labels        = local.labels

  depends_on = [google_project_service.apis]
}
