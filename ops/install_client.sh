#!/usr/bin/env bash
set -euo pipefail
case "${1:-}" in
  '') echo 'PLAN: Ubuntu 24.04 operator PC: Python/venv/pip, OpenSSH Client, CA certificates, unzip. No Docker or server service installation.'; exit 0 ;;
  --apply) [[ $# -eq 1 ]] ;;
  *) echo 'Usage: bash ops/install_client.sh [--apply]' >&2; exit 2 ;;
esac
[[ "$EUID" -eq 0 ]] || { echo 'Use sudo for Ubuntu client packages' >&2; exit 1; }
source /etc/os-release
[[ "$ID" == ubuntu && "$VERSION_ID" == 24.04 ]]
apt-get update --error-on=any
apt-get install -y ca-certificates python3 python3-venv python3-pip openssh-client unzip
python3 --version
ssh -V
