#!/usr/bin/env bash
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin

if [[ "${RENEWED_LINEAGE:-}" != /etc/letsencrypt/live/progcons-ip ]]; then
  exit 0
fi

containers="$(docker ps -q \
  --filter label=com.docker.compose.project=progcons-cloud \
  --filter label=com.docker.compose.service=nginx)"

if [[ -z "$containers" || "$containers" == *$'\n'* ]]; then
  echo "Expected exactly one running cloud nginx container" >&2
  exit 1
fi

docker exec "$containers" nginx -t
docker exec "$containers" nginx -s reload
echo "ProgCons nginx certificate reloaded"
