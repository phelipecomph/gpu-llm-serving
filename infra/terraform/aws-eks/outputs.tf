output "region" {
  description = "AWS region of the cluster."
  value       = var.region
}

output "cluster_name" {
  description = "EKS cluster name."
  value       = module.eks.cluster_name
}

output "cluster_endpoint" {
  description = "EKS API server endpoint."
  value       = module.eks.cluster_endpoint
}

output "kubeconfig_command" {
  description = "Command that writes a kubeconfig context for this cluster."
  value       = "aws eks update-kubeconfig --region ${var.region} --name ${module.eks.cluster_name}"
}

output "efs_file_system_id" {
  description = "EFS file system backing the shared-rwx StorageClass (model cache)."
  value       = aws_efs_file_system.model_cache.id
}

output "gpu_node_group_asg" {
  description = "ASG behind the gpu-l4 managed node group (what the cluster autoscaler resizes)."
  value       = one(module.eks.eks_managed_node_groups["gpu-l4"].node_group_autoscaling_group_names)
}

output "cluster_autoscaler_role_arn" {
  description = "IAM role bound to kube-system/cluster-autoscaler via Pod Identity."
  value       = module.cluster_autoscaler_pod_identity.iam_role_arn
}

output "storage_class_manifest" {
  description = "shared-rwx StorageClass + nvidia RuntimeClass YAML, for when create_kubernetes_objects = false."
  value       = local.storage_class_manifest
}
