output "cluster_name" {
  value = module.eks.cluster_name
}

output "region" {
  value = var.region
}

output "availability_zones" {
  value = local.azs
}

output "gpu_node_group" {
  value = element(split(":", module.eks.eks_managed_node_groups["gpu"].node_group_id), 1)
}
