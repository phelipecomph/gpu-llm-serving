data "aws_availability_zones" "available" {
  # Local Zones / Wavelength rarely carry g6 and break subnet math.
  filter {
    name   = "opt-in-status"
    values = ["opt-in-not-required"]
  }
}

locals {
  azs = slice(data.aws_availability_zones.available.names, 0, var.az_count)

  tags = merge(var.tags, {
    Project   = "gpu-llm-serving"
    Cluster   = var.cluster_name
    ManagedBy = "terraform"
  })
}
