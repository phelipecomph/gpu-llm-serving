#!/usr/bin/env bash
# Observability stack: Prometheus + Grafana (kube-prometheus-stack), Pushgateway
# for batch/experiment results, DCGM exporter, ServiceMonitors and dashboards.
set -euo pipefail
export KUBECONFIG="${KUBECONFIG:-/etc/rancher/k3s/k3s.yaml}"
cd "$(dirname "$0")"

helm repo add prometheus-community https://prometheus-community.github.io/helm-charts >/dev/null 2>&1 || true
helm repo update prometheus-community >/dev/null
helm upgrade -i kps prometheus-community/kube-prometheus-stack --version 94.2.0 \
  -n monitoring --create-namespace -f helm/kube-prometheus-stack.values.yaml --wait --timeout 10m
helm upgrade -i pushgateway prometheus-community/prometheus-pushgateway --version 3.11.2 \
  -n monitoring -f helm/pushgateway.values.yaml --wait
python3 dashboards/gen_dashboards.py
kubectl apply -k k8s
echo "Grafana http://localhost:3000  Prometheus http://localhost:30090  Pushgateway http://localhost:30091"
