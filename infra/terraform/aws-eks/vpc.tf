module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "~> 6.9"

  name = var.cluster_name
  cidr = var.vpc_cidr
  azs  = local.azs

  # Nodes live only in private subnets; /20 each leaves room for VPC CNI
  # handing out one VPC IP per pod. Public subnets are small: they only hold
  # the NAT gateway and any internet-facing load balancer.
  private_subnets = [for i, _ in local.azs : cidrsubnet(var.vpc_cidr, 4, i)]
  public_subnets  = [for i, _ in local.azs : cidrsubnet(var.vpc_cidr, 8, 48 + i)]

  enable_nat_gateway = true
  # A NAT gateway costs ~$0.045/h plus data processing, per AZ. One is enough
  # for a demo/staging cluster; flip to one-per-AZ for production so an AZ
  # outage does not cut egress (image pulls, Hugging Face downloads) cluster-wide.
  single_nat_gateway     = var.single_nat_gateway
  one_nat_gateway_per_az = !var.single_nat_gateway

  enable_dns_hostnames = true
  enable_dns_support   = true

  # Subnet discovery for the AWS Load Balancer Controller / in-tree service LB.
  public_subnet_tags = {
    "kubernetes.io/role/elb" = 1
  }
  private_subnet_tags = {
    "kubernetes.io/role/internal-elb" = 1
  }
}
