#!/usr/bin/env bash
# One-time host bootstrap for a single-GPU dev node (tested on WSL2 Ubuntu 26.04).
# Installs NVIDIA Container Toolkit (Docker GPU runtime) and k3s (single node).
# Must run as root: sudo bash scripts/host/setup-gpu-host.sh [toolkit|k3s|all]
set -euo pipefail

STEP="${1:-all}"

if [[ $EUID -ne 0 ]]; then
  echo "run with sudo" >&2
  exit 1
fi

install_toolkit() {
  echo ">>> NVIDIA Container Toolkit"
  curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey \
    | gpg --dearmor --yes -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
  curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
    | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
    > /etc/apt/sources.list.d/nvidia-container-toolkit.list
  apt-get update -qq
  apt-get install -y -qq nvidia-container-toolkit
  nvidia-ctk runtime configure --runtime=docker
  systemctl restart docker
  nvidia-ctk --version
}

install_k3s() {
  echo ">>> k3s (single node, traefik disabled: host port 80 is taken)"
  # k3s detects nvidia-container-runtime at startup and registers an
  # `nvidia` containerd runtime handler, so the toolkit must be installed first.
  curl -sfL https://get.k3s.io | INSTALL_K3S_EXEC="server --disable traefik --write-kubeconfig-mode 644" sh -
  systemctl is-active k3s
  grep -A2 'nvidia' /var/lib/rancher/k3s/agent/etc/containerd/config.toml* || echo "WARN: nvidia runtime not detected by k3s"
}

case "$STEP" in
  toolkit) install_toolkit ;;
  k3s) install_k3s ;;
  all) install_toolkit; install_k3s ;;
  *) echo "usage: $0 [toolkit|k3s|all]" >&2; exit 1 ;;
esac
echo ">>> done"
