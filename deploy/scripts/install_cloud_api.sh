#!/usr/bin/env bash
set -euo pipefail
test "$EUID" -eq 0

project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
[[ "$project_root" =~ ^/[A-Za-z0-9_./-]+$ ]]
cd "$project_root"

test -f .env
test -f .env.compose
test ! -L .env
test ! -L .env.compose
test -x venv/bin/python

# 同じUID/GIDが別のアカウントに使われていたら中止
python3 - <<'IDPY'
import grp
import pwd

checks = [
    (pwd.getpwnam, "progcons-web", "pw_uid", 60000),
    (pwd.getpwuid, 60000, "pw_name", "progcons-web"),
    (grp.getgrnam, "progcons-web", "gr_gid", 60000),
    (grp.getgrgid, 60000, "gr_name", "progcons-web"),
]
for lookup, key, attribute, expected in checks:
    try:
        record = lookup(key)
    except KeyError:
        continue
    if getattr(record, attribute) != expected:
        raise SystemExit("STOP: service UID/GID collision")
IDPY

getent group progcons-web >/dev/null ||
  groupadd --gid 60000 progcons-web

getent passwd progcons-web >/dev/null ||
  useradd --uid 60000 --gid progcons-web \
    --no-create-home --home-dir /nonexistent \
    --shell /usr/sbin/nologin progcons-web

test "$(id -u progcons-web)" = 60000
test "$(id -g progcons-web)" = 60000
test "$(id -G progcons-web)" = 60000
test "$(getent passwd progcons-web | cut -d: -f7)" = /usr/sbin/nologin

# 홈 디렉터리는 통과만 허용하고, 필요한 파일에는 읽기 권한만 부여
setfacl -m u:progcons-web:--x "$(dirname "$project_root")"
setfacl -m u:progcons-web:r-x "$project_root"
setfacl -R -m u:progcons-web:rX src config venv

chgrp progcons-web .env
chmod 0640 .env
chmod 0600 .env.compose

runuser -u progcons-web -- env \
  PROGCONS_PROJECT_ROOT="$project_root" \
  API_WRITE_TOKEN= \
  PYTHONDONTWRITEBYTECODE=1 \
  "$project_root/venv/bin/python" -B - <<'APIPY'
import os
import progcons.api as api

assert os.getuid() == 60000
assert os.getgid() == 60000
assert set(os.getgroups()) <= {60000}
assert not os.access("src/progcons/api.py", os.W_OK)
assert not os.access(".env", os.W_OK)
assert not os.access(".env.compose", os.R_OK)
assert not api.settings.api_write_token
print("SERVICE ACCOUNT CHECK OK")
APIPY

stage="$(mktemp -d)"
trap 'rm -rf -- "$stage"' EXIT

sed "s|@PROJECT@|$project_root|g" \
  deploy/systemd/progcons-api.service.in \
  > "$stage/progcons-api.service"

printf 'd /run/progcons-api 0750 progcons-web progcons-web -\n' \
  > "$stage/progcons-api.conf"

systemd-analyze verify "$stage/progcons-api.service"

install_same_or_new() {
  local source_file="$1" target_file="$2"
  if [[ -e "$target_file" || -L "$target_file" ]]; then
    if [[ -L "$target_file" ]] ||
       ! cmp -s "$source_file" "$target_file"; then
      echo "STOP: existing file differs: $target_file" >&2
      exit 1
    fi
  else
    install -m 0644 "$source_file" "$target_file"
  fi
}

install_same_or_new "$stage/progcons-api.service" \
  /etc/systemd/system/progcons-api.service
install_same_or_new "$stage/progcons-api.conf" \
  /etc/tmpfiles.d/progcons-api.conf

systemd-tmpfiles --create /etc/tmpfiles.d/progcons-api.conf
systemctl daemon-reload
echo "API SERVICE INSTALLED"
