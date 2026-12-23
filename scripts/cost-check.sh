#!/usr/bin/env bash
# Read-only. Lists anything in the region that keeps billing after a session, and exits 1 if found.
# Checks every GPU instance in the region, not only tagged ones: a mis-tagged GPU is still billed.
set -euo pipefail
region=${AWS_REGION:-us-east-1}
found=0

report() { # title, text
  if [[ -n "$2" && "$2" != "None" ]]; then
    echo "!! $1"
    printf '%s\n' "$2" | sed 's/^/   /'
    found=1
  else
    echo "ok $1: none"
  fi
}

atlas_load_balancers() {
  local arns arn
  arns=$(aws elbv2 describe-load-balancers --region "$region" --query 'LoadBalancers[].LoadBalancerArn' --output text)
  for arn in $arns; do
    aws elbv2 describe-tags --region "$region" --resource-arns "$arn" \
      --query "TagDescriptions[?Tags[?Key=='kubernetes.io/cluster/atlas']].ResourceArn" --output text
  done
}

report "EKS clusters" "$(aws eks list-clusters --region "$region" --query 'clusters[]' --output text)"
report "running or pending GPU instances (g*, p*)" "$(aws ec2 describe-instances --region "$region" \
  --filters Name=instance-state-name,Values=pending,running 'Name=instance-type,Values=g*,p*' \
  --query 'Reservations[].Instances[].[InstanceId,InstanceType,Placement.AvailabilityZone]' --output text)"
report "running instances tagged project=atlas" "$(aws ec2 describe-instances --region "$region" \
  --filters Name=instance-state-name,Values=pending,running Name=tag:project,Values=atlas \
  --query 'Reservations[].Instances[].[InstanceId,InstanceType]' --output text)"
report "unattached EBS volumes" "$(aws ec2 describe-volumes --region "$region" --filters Name=status,Values=available \
  --query 'Volumes[].[VolumeId,Size,CreateTime]' --output text)"
report "load balancers tagged for the atlas cluster" "$(atlas_load_balancers)"
report "unassociated Elastic IPs" "$(aws ec2 describe-addresses --region "$region" \
  --query 'Addresses[?AssociationId==null].PublicIp' --output text)"

echo
if ((found)); then
  echo "Billable resources remain (see !! above)."
  exit 1
fi
echo "Nothing billable left from a session. (The base stack's ECR images and S3 weights cost cents per month.)"
