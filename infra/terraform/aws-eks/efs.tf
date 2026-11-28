resource "aws_security_group" "efs" {
  name_prefix = "${var.cluster_name}-efs-"
  description = "NFS from EKS nodes to the model-cache EFS"
  vpc_id      = module.vpc.vpc_id

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_vpc_security_group_ingress_rule" "efs_nfs_from_nodes" {
  security_group_id            = aws_security_group.efs.id
  description                  = "NFS from worker nodes"
  ip_protocol                  = "tcp"
  from_port                    = 2049
  to_port                      = 2049
  referenced_security_group_id = module.eks.node_security_group_id
}

resource "aws_efs_file_system" "model_cache" {
  creation_token = "${var.cluster_name}-model-cache"
  encrypted      = true

  # Bursting throughput scales with stored bytes: a ~16 GB cache would get a
  # trickle of baseline throughput, and every new replica reads the full
  # weights at startup. Elastic bills per GB transferred and bursts on demand,
  # which fits "idle, then N pods read 16 GB at once".
  performance_mode = "generalPurpose"
  throughput_mode  = "elastic"

  # Weights are re-downloadable; IA tiering would only add read latency/cost
  # to the hot path, so leave lifecycle policies off.

  tags = {
    Name = "${var.cluster_name}-model-cache"
  }
}

resource "aws_efs_mount_target" "model_cache" {
  # Keyed by AZ index (known at plan time), not subnet ID (unknown until apply).
  for_each = { for i, az in local.azs : az => i }

  file_system_id  = aws_efs_file_system.model_cache.id
  subnet_id       = module.vpc.private_subnets[each.value]
  security_groups = [aws_security_group.efs.id]
}
