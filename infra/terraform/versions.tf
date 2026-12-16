terraform {
  required_version = ">= 1.6"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }

  # The state file holds the generated database passwords, so it lives in a private bucket with versioning,
  # never in git. The bucket name is given at `terraform init` time by infra/cloud/01_create.sh.
  backend "gcs" {}
}

provider "google" {
  project = var.project_id
  region  = var.region
}
