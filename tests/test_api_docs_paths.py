from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urljoin

import pytest
from fastapi.testclient import TestClient


def _portfolio_app(monkeypatch):
    # The app may already have been imported in licensed mode by another test.
    # Changing os.environ alone cannot change the existing module's Settings.
    monkeypatch.setenv("RIGHTS_PROFILE", "portfolio")
    api = importlib.import_module("progcons.api")
    monkeypatch.setattr(api, "settings", api.settings.model_copy(
        update={"rights_profile": "portfolio"}))
    return api.app


def test_api_docs_use_schema_and_server_relative_to_direct_or_proxy_url(monkeypatch):
    app = _portfolio_app(monkeypatch)

    for root_path, browser_url in (
        ("", "http://127.0.0.1:8000/docs"),
        ("/api", "http://127.0.0.1/api/docs"),
    ):
        client = TestClient(app, root_path=root_path)
        docs = client.get("/docs")
        redoc = client.get("/redoc")
        schema = client.get("/openapi.json")

        assert docs.status_code == 200
        assert "./openapi.json" in docs.text
        assert redoc.status_code == 200
        assert "./openapi.json" in redoc.text
        assert schema.status_code == 200
        assert schema.json()["servers"] == [{"url": "."}]
        assert urljoin(browser_url, "./openapi.json") == browser_url.replace(
            "/docs", "/openapi.json"
        )


@pytest.mark.parametrize("cycle_hours", ["2", "3", "6"])
def test_api_starts_in_fresh_process_with_manager_cycle_hours_in_dotenv(tmp_path, cycle_hours):
    # The import must be fresh: reusing the cached API module would skip Settings().
    project = tmp_path / "project"
    (project / "config").mkdir(parents=True)
    (project / "pyproject.toml").write_text("", encoding="utf-8")
    (project / "config/sources.yaml").write_text("sources: []\n", encoding="utf-8")
    (project / ".env").write_text(
        f"MANAGER_CYCLE_HOURS={cycle_hours}\nRIGHTS_PROFILE=research\n"
        "DATABASE_URL=sqlite:///data/api-startup.db\nREDIS_URL=\n",
        encoding="utf-8",
    )
    env = os.environ.copy()
    for key in ("MANAGER_CYCLE_HOURS", "DATABASE_URL", "RIGHTS_PROFILE", "REDIS_URL"):
        env.pop(key, None)
    env["PROGCONS_PROJECT_ROOT"] = str(project)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    program = """
import json
from fastapi.testclient import TestClient
from progcons.api import app, factory, settings
with TestClient(app) as client:
    health = client.get('/health')
    ready = client.get('/ready')
    assert health.status_code == ready.status_code == 200
    assert ready.json()['database'] == 'ok'
    print(json.dumps({'cycle_hours': settings.manager_cycle_hours, 'health': health.json(), 'ready': ready.json()}))
factory.kw['bind'].dispose()
"""
    result = subprocess.run([sys.executable, "-c", program], cwd=project, env=env,
                            text=True, capture_output=True, timeout=30, check=False)

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["cycle_hours"] == int(cycle_hours)
    assert payload["health"]["status"] == "ok" and payload["ready"]["status"] == "ready"


def test_combined_demo_page_matches_the_existing_detail_endpoints(monkeypatch):
    app = _portfolio_app(monkeypatch)
    client = TestClient(app)
    combined = client.get("/topics/9001/page")
    assert combined.status_code == 200
    assert combined.json()["topic"] == client.get("/topics/9001").json()
    assert combined.json()["opinion"] == client.get("/topics/9001/opinion-analysis").json()
    assert client.get("/topics/999999/page").status_code == 404
