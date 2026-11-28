# Same charts and versions as scripts/cluster/bootstrap.sh, with cloud values
# instead of the single-node WSL2 profile (no time-slicing, no NodePorts, no
# fixed Grafana password). Off by default: see README.

locals {
  # Keep add-ons on the CPU pool; GPU nodes are reserved for vLLM.
  system_node_selector = { "node-pool" = "system" }
}

resource "helm_release" "nvidia_device_plugin" {
  count = var.install_helm_addons ? 1 : 0

  name             = "nvdp"
  repository       = "https://nvidia.github.io/k8s-device-plugin"
  chart            = "nvidia-device-plugin"
  version          = "0.20.2"
  namespace        = "nvidia-device-plugin"
  create_namespace = true

  # The chart's default affinity targets nvidia.com/gpu.present=true and it
  # tolerates the nvidia.com/gpu taint, both of which the gpu-l4 group sets.
  # No runtimeClassName: on the NVIDIA AMI nvidia is containerd's default
  # runtime. No sharing config: one L4 = one replica in the cloud pool.
  values = [yamlencode({
    gfd = { enabled = false }
  })]

  depends_on = [module.eks]
}

resource "helm_release" "kube_prometheus_stack" {
  count = var.install_helm_addons ? 1 : 0

  # Release name and namespace must stay "kps"/"monitoring": the KEDA
  # ScaledObject queries kps-kube-prometheus-stack-prometheus.monitoring.svc.
  name             = "kps"
  repository       = "https://prometheus-community.github.io/helm-charts"
  chart            = "kube-prometheus-stack"
  version          = "94.2.0"
  namespace        = "monitoring"
  create_namespace = true
  timeout          = 900

  values = [yamlencode({
    alertmanager = { enabled = false }
    prometheus = {
      prometheusSpec = {
        # Serving metrics move fast; 5 s resolves load-test steps and gives
        # KEDA a fresh queue-depth signal.
        scrapeInterval                          = "5s"
        evaluationInterval                      = "15s"
        retention                               = "7d"
        serviceMonitorSelectorNilUsesHelmValues = false
        podMonitorSelectorNilUsesHelmValues     = false
        ruleSelectorNilUsesHelmValues           = false
        nodeSelector                            = local.system_node_selector
      }
    }
    grafana = {
      # ClusterIP + port-forward: no public Grafana. The chart generates a
      # random admin password into a Secret.
      service      = { type = "ClusterIP" }
      nodeSelector = local.system_node_selector
      sidecar = {
        dashboards = {
          enabled         = true
          label           = "grafana_dashboard"
          searchNamespace = "ALL"
        }
      }
    }
    prometheusOperator = { nodeSelector = local.system_node_selector }
    kube-state-metrics = { nodeSelector = local.system_node_selector }
    # Managed control plane: these targets are not scrapeable on EKS.
    kubeEtcd              = { enabled = false }
    kubeControllerManager = { enabled = false }
    kubeScheduler         = { enabled = false }
    kubeProxy             = { enabled = false }
  })]

  depends_on = [module.eks]
}

resource "helm_release" "keda" {
  count = var.install_helm_addons ? 1 : 0

  name             = "keda"
  repository       = "https://kedacore.github.io/charts"
  chart            = "keda"
  version          = "2.21.1"
  namespace        = "keda"
  create_namespace = true

  values = [yamlencode({
    nodeSelector = local.system_node_selector
    resources = {
      operator     = { requests = { cpu = "50m", memory = "100Mi" } }
      metricServer = { requests = { cpu = "50m", memory = "100Mi" } }
    }
  })]

  depends_on = [module.eks]
}

resource "helm_release" "cluster_autoscaler" {
  count = var.install_helm_addons ? 1 : 0

  name       = "cluster-autoscaler"
  repository = "https://kubernetes.github.io/autoscaler"
  chart      = "cluster-autoscaler"
  # Chart 9.60.x ships CA 1.37; CA's minor should match kubernetes_version.
  version   = "9.60.1"
  namespace = "kube-system"

  values = [yamlencode({
    cloudProvider = "aws"
    awsRegion     = var.region
    autoDiscovery = { clusterName = module.eks.cluster_name }
    # Matches the Pod Identity association created in eks.tf.
    rbac = {
      serviceAccount = { create = true, name = "cluster-autoscaler" }
    }
    nodeSelector = local.system_node_selector
    extraArgs = {
      # Pick the group that wastes the least capacity: never add a GPU node
      # for a pod that fits on the CPU pool.
      expander = "least-waste"
      # vLLM pods use emptyDir (/dev/shm); without this CA would never drain
      # an idle GPU node, and idle L4s are the main cost.
      skip-nodes-with-local-storage = false
      balance-similar-node-groups   = true
      # A cold GPU node takes minutes to become useful; avoid thrashing when
      # KEDA's queue-depth signal dips briefly.
      scale-down-unneeded-time = "10m"
    }
  })]

  depends_on = [module.eks, module.cluster_autoscaler_pod_identity]
}
