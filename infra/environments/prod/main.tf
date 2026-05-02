terraform {
  required_version = ">= 1.6.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.40"
    }
  }
}

# Phase 0 placeholder. See README.md.
provider "aws" {
  region = "us-east-1"
}
