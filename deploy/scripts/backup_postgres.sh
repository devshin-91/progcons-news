#!/usr/bin/env bash
set -euo pipefail

project_dir="${PROGCONS_PROJECT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
backup_dir="${PROGCONS_BACKUP_DIR:-${project_dir}/backups}"
retention_days="${PROGCONS_BACKUP_RETENTION_DAYS:-14}"
timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
backup_file="${backup_dir}/progcons-${timestamp}.dump"

mkdir -p "$backup_dir"
cd "$project_dir"

docker compose -f compose.yaml exec -T db \
  sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom --compress=9' \
  > "$backup_file"

find "$backup_dir" -type f -name 'progcons-*.dump' -mtime "+${retention_days}" -delete
printf '%s\n' "$backup_file"
