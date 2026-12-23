variable "region" {
  type    = string
  default = "us-east-1"
}

variable "cluster_name" {
  type    = string
  default = "atlas"
}

variable "kubernetes_version" {
  type    = string
  default = "1.36"
}

variable "admin_cidrs" {
  description = "CIDRs allowed to reach the public EKS API endpoint. up.sh passes this machine's current IP as /32."
  type        = list(string)

  validation {
    condition     = length(var.admin_cidrs) > 0 && !contains(var.admin_cidrs, "0.0.0.0/0")
    error_message = "admin_cidrs must list specific addresses; the API endpoint is never open to the whole internet."
  }
}

variable "gpu_instance_type" {
  description = "Reference hardware (ADR-0010)."
  type        = string
  default     = "g6.xlarge"
}

variable "gpu_max_nodes" {
  description = "Upper bound for the GPU node group. 2 × g6.xlarge needs 8 vCPU of the G/VT quota."
  type        = number
  default     = 2
}

variable "system_instance_type" {
  type    = string
  default = "t3.large"
}

variable "zones" {
  description = "Two availability zones for the cluster. Empty: the first two that offer the GPU type. Set by up.sh from GPU_ZONES when a zone has no GPU capacity."
  type        = list(string)
  default     = []
  validation {
    condition     = length(var.zones) == 0 || length(var.zones) == 2
    error_message = "zones must be empty or name exactly two availability zones."
  }
}
