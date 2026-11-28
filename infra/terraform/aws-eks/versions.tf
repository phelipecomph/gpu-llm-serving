terraform {
  required_version = ">= 1.6"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.74"
    }
    # Only exercised when create_kubernetes_objects / install_helm_addons are
    # true; declared unconditionally because providers cannot be optional.
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = "~> 3.0"
    }
    helm = {
      source  = "hashicorp/helm"
      version = "~> 3.0"
    }
  }

  # Local state by default. For a shared environment add an S3 backend, e.g.:
  # backend "s3" {
  #   bucket       = "<state-bucket>"
  #   key          = "gpu-llm-serving/aws-eks.tfstate"
  #   region       = "us-east-1"
  #   use_lockfile = true
  # }
}
