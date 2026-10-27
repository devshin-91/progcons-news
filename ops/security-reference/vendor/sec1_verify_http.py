#!/usr/bin/env python3
"""Probe only invalid write inputs: no valid record IDs, bodies or credentials."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1/api")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    parts = urlsplit(args.base_url)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
        raise SystemExit("Use an HTTP(S) base URL without credentials")
    if parts.query or parts.fragment:
        raise SystemExit("Base URL must not contain a query or fragment")
    base = args.base_url.rstrip("/")
    opener = build_opener(ProxyHandler({}), NoRedirect())
    checks = [("GET", "/health", None),
              ("POST", "/topics/security-probe-invalid-id/analysis", b"{}"),
              ("POST", "/topics/security-probe-invalid-id/opinion-analysis", b"{}"),
              ("POST", "/articles/security-probe-invalid-id/comments/import", b"{}"),
              ("PUT", "/publishers/__security_auth_probe__", b"{}")]
    rows = []
    disabled_detail = "관리 API가 비활성화되어 있습니다."
    for number, (method, path, body) in enumerate(checks):
        started = time.monotonic()
        request = Request(base + path, data=body, method=method,
                          headers={"Content-Type": "application/json", "User-Agent": "ProgCons-Security-Step1/1"})
        try:
            try:
                response = opener.open(request, timeout=5)
            except HTTPError as exc:
                response = exc
            with response:
                status = response.code
                text = response.read(8192).decode("utf-8", errors="replace")
                try:
                    payload = json.loads(text)
                except ValueError:
                    payload = {}
                if number == 0:
                    passed = status == 200 and payload.get("status") == "ok"
                    outcome = "public-health-ok" if passed else "health-failed"
                elif status == 401 and response.headers.get("WWW-Authenticate", "").lower() == "bearer":
                    passed, outcome = True, "token-required"
                elif status == 503 and payload.get("detail") == disabled_detail:
                    passed, outcome = True, "writes-disabled"
                else:
                    passed, outcome = False, "not-confirmed"
                row = {"method": method, "url": base + path, "status": status,
                       "passed": passed, "outcome": outcome}
        except (URLError, TimeoutError, OSError) as exc:
            row = {"method": method, "url": base + path, "passed": False,
                   "outcome": "connection-failed", "error": str(exc)}
        row["elapsed_seconds"] = round(time.monotonic() - started, 6)
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False))
        if number < len(checks) - 1:
            time.sleep(float(os.environ.get('SECPIPE_INTERVAL', '1.1')))
    write_modes = {row["outcome"] for row in rows[1:]}
    passed = all(row["passed"] for row in rows) and len(write_modes) == 1
    report = {"patch": "SEC-01", "checked_at": datetime.now(timezone.utc).isoformat(),
              "base_url": base, "request_count": len(rows), "passed": passed,
              "write_mode_consistent": len(write_modes) == 1, "checks": rows,
              "limits": "No valid write inputs or tokens sent. Positive auth, DB/LLM boundaries and other security controls require separate tests."}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("PASS" if passed else "FAIL / NOT CONFIRMED")
    raise SystemExit(0 if passed else 1)


if __name__ == "__main__":
    main()
