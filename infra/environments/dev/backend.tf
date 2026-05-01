terraform {
  backend "s3" {
    bucket         = "optionsr-tfstate-dev"
    key            = "dev/terraform.tfstate"
    region         = "us-east-1"
    dynamodb_table = "optionsr-tflock-dev"
    encrypt        = true
  }
}
