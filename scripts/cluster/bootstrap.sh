#!/usr/bin/env bash
# Cluster add-ons for the local GPU node (no root needed).
set -euo pipefail
export KUBECONFIG="${KUBECONFIG:-/etc/rancher/k3s/k3s.yaml}"
cd "$(dirname "$0")/../.."

NODE="$(kubectl get nodes -o jsonpath='{.items[0].metadata.name}')"
# WSL2 exposes no PCI device, so NFD cannot discover the GPU: label it by hand.
kubectl label node "$NODE" nvidia.com/gpu.present=true --overwrite

helm repo add nvdp https://nvidia.github.io/k8s-device-plugin >/dev/null 2>&1 || true
helm repo update nvdp >/dev/null
helm upgrade -i nvdp nvdp/nvidia-device-plugin --version 0.20.2 \
  -n nvidia-device-plugin --create-namespace \
  -f deploy/helm/nvidia-device-plugin.values.yaml --wait

echo "allocatable GPUs on $NODE: $(kubectl get node "$NODE" -o jsonpath='{.status.allocatable.nvidia\.com/gpu}')"
