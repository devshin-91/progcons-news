#!/usr/bin/env bash
set -euo pipefail
apply=false
with_net_tools=false
with_build_tools=false
for argument in "$@"; do
  case "$argument" in
    --apply) apply=true ;;
    --with-net-tools) with_net_tools=true ;;
    --with-build-tools) with_build_tools=true ;;
    --help|-h)
      echo 'Usage: bash ops/install_host.sh [--apply] [--with-net-tools] [--with-build-tools]'
      echo 'Default: print a plan. Build tools add build-essential and python3-dev; legacy networking adds net-tools.'
      exit 0 ;;
    *) echo "Unknown option: $argument" >&2; exit 2 ;;
  esac
done
packages=(ca-certificates curl git unzip acl openssl python3 python3-venv python3-pip iproute2 procps)
if [[ "$with_net_tools" == true ]]; then packages+=(net-tools); fi
if [[ "$with_build_tools" == true ]]; then packages+=(build-essential python3-dev); fi
if [[ "$apply" != true ]]; then
  echo 'PLAN: Ubuntu 24.04 amd64; Docker CE repository if Docker is absent.'
  printf 'APT packages:'
  printf ' %s' "${packages[@]}"
  printf '\n'
  echo 'No OS upgrade, reboot, firewall rewrite or Docker group change.'
  exit 0
fi
[[ "$EUID" -eq 0 ]] || { echo 'Run with sudo and --apply' >&2; exit 1; }
source /etc/os-release
[[ "$ID" == ubuntu && "$VERSION_ID" == 24.04 ]]
[[ "$(dpkg --print-architecture)" == amd64 ]]
apt-get update --error-on=any
apt-get install -y "${packages[@]}"
if ! command -v docker >/dev/null; then
  for package in docker.io docker-compose docker-compose-v2 podman-docker containerd runc; do
    if [[ "$(dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null || true)" == installed ]]; then
      echo "STOP: conflicting package $package; review the existing container setup" >&2
      exit 1
    fi
  done
  install -m 0755 -d /etc/apt/keyrings
  curl --fail --silent --show-error --location --proto '=https' \
    https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  if [[ -e /etc/apt/sources.list.d/docker.sources || -e /etc/apt/sources.list.d/docker.list ]]; then
    echo 'STOP: existing Docker repository configuration; review instead of overwriting' >&2
    exit 1
  fi
  cat > /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: ${UBUNTU_CODENAME:-$VERSION_CODENAME}
Components: stable
Architectures: amd64
Signed-By: /etc/apt/keyrings/docker.asc
EOF
  apt-get update --error-on=any
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
systemctl enable --now docker.service
docker version
docker compose version
echo 'HOST READY; keep the deployment operator out of the Docker group'
