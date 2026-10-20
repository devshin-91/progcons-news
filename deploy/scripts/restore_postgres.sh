#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 || ! -f "$1" ]]; then
  printf 'usage: %s /absolute/path/to/progcons-backup.dump\n' "$0" >&2
  exit 2
fi

project_dir="${PROGCONS_PROJECT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
cd "$project_dir"

docker compose -f compose.yaml exec -T db pg_restore --list < "$1" > /dev/null
safety_backup="$(deploy/scripts/backup_postgres.sh)"
printf 'Pre-restore safety backup: %s\n' "$safety_backup"

docker compose -f compose.yaml exec -T db \
  sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --no-owner --exit-on-error --single-transaction' \
  < "$1"

if [[ -n "${PROGCONS_PYTHON:-}" ]]; then
  app_python="$PROGCONS_PYTHON"
elif [[ -x "${project_dir}/venv/bin/python" ]]; then
  app_python="${project_dir}/venv/bin/python"
elif [[ -x "${project_dir}/.venv/bin/python" ]]; then
  app_python="${project_dir}/.venv/bin/python"
else
  printf 'Restore completed. Run python -m progcons.cli warm-feed-cache in the app virtual environment.\n' >&2
  exit 0
fi

"$app_python" -m progcons.cli warm-feed-cache
