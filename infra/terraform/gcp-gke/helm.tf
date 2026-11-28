# Same charts and versions as infra/cluster/bootstrap.sh and
# observability/install.sh, with cloud values instead of the single-node WSL2
# profile (no time-slicing, no NodePorts, no fixed Grafana password). GKE
# already provides the GPU driver, the device plugin and the cluster
# autoscaler, so only KEDA and the Prometheus stack are installed here.
# Off by default: see README.

locals {
  # Keep add-ons on the CPU pool; GPU nodes are reserved for vLLM.
  system_node_selector = { "node-pool" = "system" }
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
    # Managed control plane: these targets are not scrapeable on GKE.
    kubeEtcd              = { enabled = false }
    kubeControllerManager = { enabled = false }
    kubeScheduler         = { enabled = false }
    kubeProxy             = { enabled = false }
  })]

  depends_on = [google_container_node_pool.system]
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

  depends_on = [google_container_node_pool.system]
}
