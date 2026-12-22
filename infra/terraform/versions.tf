terraform {
  required_version = ">= 1.13"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = ">= 6.0, < 8.13"
    }
  }

  # The state bucket is the one resource created by hand (see docs/infrastructure.md).
  backend "gcs" {
    bucket = "pe-tracker-prod-tfstate"
    prefix = "terraform/state"
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}
