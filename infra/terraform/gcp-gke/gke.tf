# Least-privilege identity for nodes instead of the Compute Engine default
# service account (which has Editor on the project).
resource "google_service_account" "nodes" {
  project      = var.project_id
  account_id   = "${var.cluster_name}-nodes"
  display_name = "GKE nodes for ${var.cluster_name}"
}

resource "google_project_iam_member" "nodes" {
  for_each = toset([
    "roles/logging.logWriter",
    "roles/monitoring.metricWriter",
    "roles/monitoring.viewer",
    "roles/stackdriver.resourceMetadata.writer",
    "roles/artifactregistry.reader",
  ])
  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.nodes.email}"
}

resource "google_container_cluster" "this" {
  project  = var.project_id
  name     = var.cluster_name
  location = var.region # regional control plane: survives a zone outage
  # Node pools are managed below; GKE requires an initial pool, removed at once.
  remove_default_node_pool = true
  initial_node_count       = 1
  node_locations           = var.zones
  deletion_protection      = false

  network    = google_compute_network.vpc.id
  subnetwork = google_compute_subnetwork.nodes.id
  ip_allocation_policy {
    cluster_secondary_range_name  = "pods"
    services_secondary_range_name = "services"
  }

  # Dataplane V2 (Cilium) enforces the platform's NetworkPolicy natively.
  datapath_provider = "ADVANCED_DATAPATH"

  private_cluster_config {
    enable_private_nodes    = true
    enable_private_endpoint = false
    master_ipv4_cidr_block  = var.master_ipv4_cidr
  }
  master_authorized_networks_config {
    dynamic "cidr_blocks" {
      for_each = var.master_authorized_cidrs
      content {
        cidr_block   = cidr_blocks.value
        display_name = "authorized-${cidr_blocks.key}"
      }
    }
  }

  release_channel {
    channel = var.release_channel
  }

  workload_identity_config {
    workload_pool = "${var.project_id}.svc.id.goog"
  }

  addons_config {
    # ReadWriteMany model cache shared by every vLLM replica.
    gcp_filestore_csi_driver_config {
      enabled = true
    }
    gce_persistent_disk_csi_driver_config {
      enabled = true
    }
  }

  # The built-in cluster autoscaler resizes the node pools; this profile
  # removes idle nodes sooner, and idle L4s are the main cost.
  cluster_autoscaling {
    autoscaling_profile = "OPTIMIZE_UTILIZATION"
  }

  # GPU metrics (DCGM) collected by GKE into Managed Service for Prometheus.
  # The repo's own DCGM exporter targets k3s (runtimeClassName: nvidia), see README.
  monitoring_config {
    enable_components = ["SYSTEM_COMPONENTS", "DCGM"]
    managed_prometheus {
      enabled = true
    }
  }

  resource_labels = local.labels

  depends_on = [google_project_service.apis]
}

resource "google_container_node_pool" "system" {
  project  = var.project_id
  name     = "system"
  cluster  = google_container_cluster.this.id
  location = var.region

  autoscaling {
    total_min_node_count = 2
    total_max_node_count = 6
  }

  node_config {
    machine_type    = var.system_machine_type
    disk_size_gb    = 100
    disk_type       = "pd-balanced"
    service_account = google_service_account.nodes.email
    oauth_scopes    = ["https://www.googleapis.com/auth/cloud-platform"]
    labels          = { "node-pool" = "system" }
    resource_labels = local.labels
    workload_metadata_config {
      mode = "GKE_METADATA"
    }
  }

  management {
    auto_repair  = true
    auto_upgrade = true
  }
}

resource "google_container_node_pool" "gpu_l4" {
  project  = var.project_id
  name     = "gpu-l4"
  cluster  = google_container_cluster.this.id
  location = var.region

  autoscaling {
    total_min_node_count = var.gpu_min_nodes
    total_max_node_count = var.gpu_max_nodes
    # ANY: place new GPU nodes wherever L4 capacity exists, not round-robin.
    location_policy = "ANY"
  }

  node_config {
    machine_type    = var.gpu_machine_type
    disk_size_gb    = var.gpu_disk_size_gb
    disk_type       = "pd-balanced"
    spot            = var.gpu_spot
    service_account = google_service_account.nodes.email
    oauth_scopes    = ["https://www.googleapis.com/auth/cloud-platform"]
    # Matches the cloud component's nodeSelector. GKE adds the
    # nvidia.com/gpu=present:NoSchedule taint to GPU nodes on its own.
    labels          = { "node-pool" = "gpu-l4" }
    resource_labels = local.labels

    guest_accelerator {
      type  = var.gpu_accelerator
      count = 1
      # GKE installs the driver and runs its own device plugin: no NVIDIA
      # device plugin chart, no container toolkit, no RuntimeClass.
      gpu_driver_installation_config {
        gpu_driver_version = "LATEST"
      }
    }

    workload_metadata_config {
      mode = "GKE_METADATA"
    }
  }

  management {
    auto_repair  = true
    auto_upgrade = true
  }

  # Upgrades replace one GPU node at a time; with the PDB and
  # maxUnavailable: 0 on vLLM, serving capacity never drops below N-1.
  upgrade_settings {
    max_surge       = 1
    max_unavailable = 0
  }
}
