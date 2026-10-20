#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$project_root"

test -f .env.compose
test "$(stat -c %a .env.compose)" = 600

exec sudo docker compose \
  --env-file "$project_root/.env.compose" \
  -p progcons-cloud \
  -f "$project_root/compose.yaml" \
  -f "$project_root/compose.runtime-react.yaml" \
  -f "$project_root/compose.cloud.yaml" \
 -f "$project_root/compose.cloud-tls.yaml" "$@"
