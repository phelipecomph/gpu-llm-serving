terraform {
  required_version = ">= 1.6"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 7.0"
    }
    # Only exercised when create_kubernetes_objects / install_helm_addons are
    # true; declared unconditionally because providers cannot be optional.
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = "~> 3.0"
    }
    helm = {
      source  = "hashicorp/helm"
      version = "~> 3.0"
    }
  }

  # Local state by default. For a shared environment add a GCS backend, e.g.:
  # backend "gcs" {
  #   bucket = "<state-bucket>"
  #   prefix = "gpu-llm-serving/gcp-gke"
  # }
}
