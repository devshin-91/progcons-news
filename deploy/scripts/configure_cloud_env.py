#!/usr/bin/env python3
"""Create separate operator/app settings once; never print credentials."""
import os
import secrets
from pathlib import Path


def main():
    root = Path(__file__).resolve().parents[2]
    targets = [root / ".env.compose", root / ".env"]
    if any(path.exists() or path.is_symlink() for path in targets):
        raise SystemExit("STOP: .env or .env.compose exists; nothing overwritten")

    template = (root / ".env.example").read_text()
    bootstrap_password = secrets.token_hex(32)
    app_password = secrets.token_hex(32)
    app_url = (
        f"postgresql+psycopg://progcons:{app_password}"
        "@127.0.0.1:5432/progcons"
    )
    overrides = {
        "DATABASE_URL": app_url,
        "POSTGRES_DATABASE_URL": app_url,
        "REDIS_URL": "redis://127.0.0.1:6379/0",
        "API_WRITE_TOKEN": "",
        "ADMIN_PASSWORD": "",
    }
    lines = []
    for line in template.splitlines():
        key = line.partition("=")[0].strip()
        if key in {"POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB"}:
            continue
        if key in overrides:
            continue
        lines.append(line)
    lines.extend(f"{key}={value}" for key, value in overrides.items())

    operator = (
        "POSTGRES_USER=pgbootstrap\n"
        f"POSTGRES_PASSWORD={bootstrap_password}\n"
        "POSTGRES_DB=progcons\n"
        "POSTGRES_BIND_ADDRESS=127.0.0.1\n"
        "POSTGRES_PORT=5432\n"
        "REDIS_PORT=6379\n"
        "PROGCONS_API_UPSTREAM=host.docker.internal:8000\n"
        "PROGCONS_HTTP_PORT=80\n"
    )
    contents = [operator, "\n".join(lines) + "\n"]
    for path, content in zip(targets, contents):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(content)

    print("ENV READY: separate pgbootstrap/progcons credentials")
    print("No database initialized; no service started")
    print("Admin setup is required after API installation: deploy/scripts/configure_cloud_admin.py --apply")


if __name__ == "__main__":
    main()
