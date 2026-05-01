variable "environment" {
  description = "Environment label."
  type        = string
}

variable "tags" {
  type    = map(string)
  default = {}
}
