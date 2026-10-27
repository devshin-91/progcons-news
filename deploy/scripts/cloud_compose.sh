#!/usr/bin/env bash
set -euo pipefail
exec sudo -n /home/ubuntu/progcons-news-cloud/venv/bin/python /home/ubuntu/progcons-news-cloud/deploy/scripts/secrets_run.py --root /home/ubuntu/progcons-news-cloud --compose -- "$@"
