provider "google" {
  project = var.project_id
  region  = var.region
}

# Short-lived OAuth token of whoever runs Terraform (gcloud ADC) instead of a
# static kubeconfig: nothing secret is written to state.
data "google_client_config" "current" {}

locals {
  cluster_host = "https://${google_container_cluster.this.endpoint}"
  cluster_ca   = base64decode(google_container_cluster.this.master_auth[0].cluster_ca_certificate)
}

provider "kubernetes" {
  host                   = local.cluster_host
  cluster_ca_certificate = local.cluster_ca
  token                  = data.google_client_config.current.access_token
}

provider "helm" {
  kubernetes = {
    host                   = local.cluster_host
    cluster_ca_certificate = local.cluster_ca
    token                  = data.google_client_config.current.access_token
  }
}
