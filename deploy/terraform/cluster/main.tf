# The EKS cluster: created at the start of a GPU session by deploy/up.sh, destroyed by deploy/down.sh.
# GPU nodes start at zero; up.sh scales them up explicitly and tags the session's expiry for the TTL guard.

# Zones where the GPU type is offered. use1-az3 is excluded because EKS does not place control-plane
# subnets there (and g6 is not offered there either).
data "aws_ec2_instance_type_offerings" "gpu" {
  location_type = "availability-zone"
  filter {
    name   = "instance-type"
    values = [var.gpu_instance_type]
  }
}

data "aws_availability_zones" "available" {
  state            = "available"
  exclude_zone_ids = ["use1-az3"]
}

locals {
  gpu_azs = sort(setintersection(data.aws_availability_zones.available.names, data.aws_ec2_instance_type_offerings.gpu.locations))
  # Two zones: the minimum EKS accepts, and a fallback if one zone has no GPU capacity.
  # var.zones overrides when a zone has no GPU capacity (2026-12-21: none in us-east-1a or 1b).
  azs = length(var.zones) > 0 ? var.zones : slice(local.gpu_azs, 0, 2)
}

# Public subnets only: nodes get public IPs, so no NAT gateway (~$32/month) is needed.
# Node security groups allow no inbound traffic from the internet.
module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "~> 5.21"

  name                    = "${var.cluster_name}-vpc"
  cidr                    = "10.42.0.0/16"
  azs                     = local.azs
  public_subnets          = ["10.42.0.0/20", "10.42.16.0/20"]
  map_public_ip_on_launch = true
  enable_nat_gateway      = false
  enable_dns_hostnames    = true
}

module "eks" {
  source  = "terraform-aws-modules/eks/aws"
  version = "~> 20.37"

  cluster_name                             = var.cluster_name
  cluster_version                          = var.kubernetes_version
  vpc_id                                   = module.vpc.vpc_id
  subnet_ids                               = module.vpc.public_subnets
  cluster_endpoint_public_access           = true
  cluster_endpoint_public_access_cidrs     = var.admin_cidrs
  enable_cluster_creator_admin_permissions = true

  # Throwaway cluster: no KMS key ($1/month) and no control-plane logs (CloudWatch charges).
  create_kms_key              = false
  cluster_encryption_config   = {}
  cluster_enabled_log_types   = []
  create_cloudwatch_log_group = false

  # Provider default_tags do not reach instances launched from node group launch templates; module tags do.
  tags = { project = "atlas", stack = "cluster" }

  eks_managed_node_groups = {
    # Prometheus, Kueue, the GPU Operator's control components, Atlas, benchmark clients.
    system = {
      ami_type       = "AL2023_x86_64_STANDARD"
      instance_types = [var.system_instance_type]
      min_size       = 1
      max_size       = 1
      desired_size   = 1
      labels         = { "atlas.dev/pool" = "system" }
      # The benchmark client runs the vLLM image (10 GB compressed, several times that unpacked).
      # The AMI's 20 GB default cannot hold it next to the platform images.
      block_device_mappings = {
        root = {
          device_name = "/dev/xvda"
          ebs = {
            volume_size           = 60
            volume_type           = "gp3"
            delete_on_termination = true
          }
        }
      }
    }

    # GPU workers. The AL2023 NVIDIA AMI ships the driver and container toolkit (ADR-0003).
    # The taint keeps non-GPU pods off expensive nodes; GPU pods tolerate it.
    # desired_size is only the creation value: the EKS module ignores later drift, so up.sh,
    # down.sh and the TTL guard scale this group with the AWS API.
    gpu = {
      ami_type       = "AL2023_x86_64_NVIDIA"
      instance_types = [var.gpu_instance_type]
      capacity_type  = "ON_DEMAND"
      min_size       = 0
      max_size       = var.gpu_max_nodes
      desired_size   = 0
      labels         = { "atlas.dev/pool" = "gpu" }
      taints = {
        gpu = { key = "nvidia.com/gpu", value = "true", effect = "NO_SCHEDULE" }
      }
      # Room for the vLLM image (~10 GB) and model weights (~16 GB per model) with headroom.
      block_device_mappings = {
        root = {
          device_name = "/dev/xvda"
          ebs = {
            volume_size           = 100
            volume_type           = "gp3"
            delete_on_termination = true
          }
        }
      }
    }
  }
}
