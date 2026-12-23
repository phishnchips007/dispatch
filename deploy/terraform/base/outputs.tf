output "registry" {
  value = split("/", aws_ecr_repository.this["atlas/api"].repository_url)[0]
}

output "models_bucket" {
  value = aws_s3_bucket.models.bucket
}

output "github_role_arn" {
  value = aws_iam_role.github_images.arn
}
