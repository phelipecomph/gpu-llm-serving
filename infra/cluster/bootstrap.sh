#!/usr/bin/env bash
# Cluster add-ons for the local GPU node (no root needed): GPU scheduling,
# autoscaling, and a local image registry for the project's images.
set -euo pipefail
export KUBECONFIG="${KUBECONFIG:-/etc/rancher/k3s/k3s.yaml}"
cd "$(dirname "$0")"

NODE="$(kubectl get nodes -o jsonpath='{.items[0].metadata.name}')"
# WSL2 exposes no PCI device, so Node Feature Discovery cannot find the GPU:
# label it by hand. `exclusive` = 1 GPU per pod; `timeslice` = 2 pods share it.
kubectl label node "$NODE" nvidia.com/gpu.present=true --overwrite
kubectl label node "$NODE" "nvidia.com/device-plugin.config=${GPU_SHARING:-exclusive}" --overwrite

helm repo add nvdp https://nvidia.github.io/k8s-device-plugin >/dev/null 2>&1 || true
helm repo add kedacore https://kedacore.github.io/charts >/dev/null 2>&1 || true
helm repo update nvdp kedacore >/dev/null

helm upgrade -i nvdp nvdp/nvidia-device-plugin --version 0.20.2 \
  -n nvidia-device-plugin --create-namespace -f helm/nvidia-device-plugin.values.yaml --wait
helm upgrade -i keda kedacore/keda --version 2.21.1 \
  -n keda --create-namespace -f helm/keda.values.yaml --wait

# Local registry: k3s' containerd pulls localhost:5000 over plain HTTP.
docker inspect registry >/dev/null 2>&1 || docker run -d --restart=always --name registry -p 5000:5000 registry:2

echo "allocatable GPUs on $NODE: $(kubectl get node "$NODE" -o jsonpath='{.status.allocatable.nvidia\.com/gpu}')"
