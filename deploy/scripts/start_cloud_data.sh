#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$project_root"

compose() { bash deploy/scripts/cloud_compose.sh "$@"; }

compose config --quiet
compose create db redis

pg_volume="$(sudo docker inspect progcons-postgres --format '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql"}}{{.Name}}{{end}}{{end}}')"
test -n "$pg_volume"

test "$(sudo docker inspect progcons-postgres --format '{{index .Config.Labels "com.docker.compose.project"}}')" = progcons-cloud

sudo docker run --rm --network none --user 0:0 \
  --cap-drop ALL \
  --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER \
  --security-opt no-new-privileges:true \
  --mount "type=volume,src=$pg_volume,dst=/pg-volume" \
  --entrypoint sh progcons-postgres:cloud-amd64 -ec '
    version_file="$(find /pg-volume -name PG_VERSION -print -quit)"
    if [ -n "$version_file" ]; then
      test "$(cat "$version_file")" = 18
      echo "Existing PostgreSQL 18 data: ownership unchanged"
    else
      chown -R 999:999 /pg-volume
      chmod 0700 /pg-volume
      echo "New PostgreSQL volume prepared"
    fi
  '

compose up -d --wait --wait-timeout 120 db redis

compose exec -T db psql \
  -U pgbootstrap -d progcons -v ON_ERROR_STOP=1 \
  -c "SELECT current_user, current_database(); SELECT count(*) AS public_tables FROM pg_tables WHERE schemaname = 'public';"

compose exec -T redis redis-cli PING
compose ps
