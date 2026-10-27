#!/usr/bin/env python3
"""Check admin authentication through the API Unix socket as its service user."""
from __future__ import annotations

import json
import os


def main():
    import httpx

    from progcons.config import Settings

    settings = Settings()
    if not settings.admin_password:
        raise RuntimeError("admin_password_not_loaded")
    transport = httpx.HTTPTransport(uds="/run/progcons-api/api.sock")
    with httpx.Client(transport=transport, base_url="http://progcons", trust_env=False, timeout=15) as client:
        anonymous = client.get("/admin")
        wrong = client.get("/admin", auth=httpx.BasicAuth("admin", "wrong:" + settings.admin_password))
        auth = httpx.BasicAuth("admin", settings.admin_password)
        page, status = client.get("/admin", auth=auth), client.get("/admin/status", auth=auth)
        if (anonymous.status_code, wrong.status_code, page.status_code, status.status_code) != (401, 401, 200, 200):
            raise RuntimeError("admin_authentication_checks_failed")
        payload = status.json()
        snapshot_state = payload.get("llm", {}).get("state")
        if snapshot_state not in {"available", "not_created"}:
            raise RuntimeError("admin_pipeline_snapshot_not_available")
        print(json.dumps({"status": "PASS", "uid": os.getuid(), "anonymous": 401,
                          "wrong_password": 401, "authenticated_page": 200,
                          "authenticated_status": 200, "llm_snapshot": snapshot_state,
                          "requests": payload["llm"].get("requests", {})}))


if __name__ == "__main__":
    main()
