variable "environment" {
  description = "Environment label (dev / staging / prod)."
  type        = string
}

variable "bucket_suffix" {
  description = "Globally unique suffix for S3 bucket names. Use AWS account ID or a short hash. e.g. '123456789012' or 'abc123'."
  type        = string
}

variable "tags" {
  description = "Extra tags applied to every resource."
  type        = map(string)
  default     = {}
}
