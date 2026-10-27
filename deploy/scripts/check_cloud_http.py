#!/usr/bin/env python3
"""Check the deployed UI, API and public access restrictions."""
import argparse
import json
from importlib.metadata import version
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

parser = argparse.ArgumentParser()
parser.add_argument("--base-url", default="http://127.0.0.1")
base = parser.parse_args().base_url.rstrip("/")
opener = build_opener(ProxyHandler({}))

checks = [
    ("GET", "/", 200),
    ("GET", "/_app/mode", 200),
    ("GET", "/build-info.json", 200),
    ("GET", "/api/ready", 200),
    ("GET", "/api/home", 200),
    ("GET", "/admin", 403),
    ("GET", "/api/admin", 403),
    ("GET", "/api/admin/status", 403),
    ("GET", "/api/topics?ready_only=false", 403),
    ("GET", "/api/topics/1/analysis", 404),
    ("GET", "/fixtures/", 404),
    ("POST", "/api/topics/1/analysis", 503),
]

for method, path, expected in checks:
    request = Request(base + path, method=method)
    try:
        with opener.open(request, timeout=10) as response:
            status = response.status
            body = response.read(2_000_000)
            content_type = response.headers.get("Content-Type", "")
    except HTTPError as error:
        status = error.code
        body = error.read(2_000_000)
        content_type = error.headers.get("Content-Type", "")
    except URLError:
        raise SystemExit(f"STOP: connection failed: {method} {path}") from None

    if status != expected:
        raise SystemExit(
            f"STOP: {method} {path}: expected {expected}, got {status}"
        )

    if path == "/":
        assert "text/html" in content_type
        assert b'id="root"' in body
    elif path == "/_app/mode":
        assert json.loads(body)["mode"] == "react"
    elif path == "/build-info.json":
        info = json.loads(body)
        assert info["build_kind"] == "frontend-runtime"
        assert info["settings"]["VITE_DATA_MODE"] == "api"
        assert info["backend_baseline"] == version("progcons-news")
    elif path == "/api/ready":
        info = json.loads(body)
        assert info["status"] == "ready"
        assert info["database"] == "ok"
        assert info["version"] == version("progcons-news")
    elif path == "/api/home":
        assert isinstance(json.loads(body)["top_issues"], list)

    print(f"PASS {method} {path} -> {status}")

print("CLOUD HTTP READY")
