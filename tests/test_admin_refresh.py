import os
import shutil
import subprocess
from pathlib import Path

import pytest

from progcons.admin import PAGE


def test_dashboard_refresh_preserves_reports_and_updates_current_state(tmp_path):
    node = os.environ.get("CODEX_PRIMARY_RUNTIME_NODE") or shutil.which("node")
    if not node:
        pytest.skip("Node is required to execute the dashboard DOM regression")
    page = tmp_path / "admin.html"
    page.write_text(PAGE, encoding="utf-8")
    result = subprocess.run([node, str(Path(__file__).with_name("admin_dashboard_dom.cjs")), str(page)],
        text=True, capture_output=True, timeout=10, check=False)
    assert result.returncode == 0, result.stderr
    assert "dashboard state preservation and interrupted recovery display passed" in result.stdout
