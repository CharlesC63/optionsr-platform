variable "environment" {
  description = "Environment label (dev / staging / prod)."
  type        = string
}

variable "tags" {
  description = "Extra tags applied to every resource."
  type        = map(string)
  default     = {}
}
