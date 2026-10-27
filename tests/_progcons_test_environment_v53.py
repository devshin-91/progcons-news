"""Test-process settings isolation; imported by tests/conftest.py before collection."""
from __future__ import annotations

import atexit
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def activate():
    # Refuse accidental execution by an application process.
    if "pytest" not in sys.modules:
        raise RuntimeError("pytest_process_required")
    if "progcons.api" in sys.modules:
        raise RuntimeError("test_environment_must_precede_api_import")

    from progcons.secret_settings import ENV_NAMES

    temporary = TemporaryDirectory(prefix="progcons-pytest-")
    root = Path(temporary.name)
    overrides = {
        "PROGCONS_SECRET_BACKEND": "legacy",
        "DATABASE_URL": "sqlite:///" + (root / "test.sqlite3").as_posix(),
        "MIGRATION_SOURCE_URL": "sqlite:///" + (root / "migration.sqlite3").as_posix(),
        "RIGHTS_PROFILE": "portfolio",
        "RIGHTS_DATASET_CONFIRMED": "false",
        "RIGHTS_COMMENTS_CONFIRMED": "false",
        "LLM_STATE_FILE": str(root / "llm-state.sqlite3"),
        "MANAGER_AGENT_LOG_DIR": str(root / "logs"),
        "ADMIN_PIPELINE_STATUS_FILE": "",
    }
    names = set(ENV_NAMES) | set(overrides) | {
        "CREDENTIALS_DIRECTORY", "PROGCONS_SECRET_PROFILE",
    }
    saved = {name: os.environ.get(name) for name in names}

    def restore_environment():
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    try:
        for name in names:
            os.environ.pop(name, None)
        os.environ.update(overrides)
        from progcons.config import Settings

        original_env_file = Settings.model_config.get("env_file")
        # An explicit Settings(_env_file=...) in a test still works normally.
        Settings.model_config["env_file"] = None
    except BaseException:
        restore_environment()
        temporary.cleanup()
        raise

    def cleanup():
        Settings.model_config["env_file"] = original_env_file
        restore_environment()
        temporary.cleanup()

    # Retains the temporary directory until the test process exits, including
    # engines created at module import and subprocesses spawned by tests.
    atexit.register(cleanup)
    return root
