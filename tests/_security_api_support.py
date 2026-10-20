"""Private API instances for security tests; never replace the application's module."""

from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch


@contextmanager
def isolated_security_api(**overrides):
    from progcons import config

    values = {
        "database_url": "sqlite:///:memory:",
        "redis_url": None,
        "rights_profile": "research",
        "openai_api_key": "test-only-unused",
        "api_write_token": "test-only-write-token-" + "a" * 40,
    }
    values.update(overrides)
    if values["database_url"] != "sqlite:///:memory:" or values["redis_url"] is not None:
        raise ValueError("Security tests require in-memory SQLite and no Redis.")
    settings = config.Settings(_env_file=None, **values)
    name = "progcons._security_test_api_" + uuid.uuid4().hex
    path = Path(config.__file__).with_name("api.py")
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError("Cannot load the API source for an isolated test.")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        # ensure_explicit_database also reads PROJECT_ENV_FILE. Give it an empty
        # temporary file, so neither Settings nor import reads deployed secrets.
        with tempfile.TemporaryDirectory(prefix="progcons-security-test-") as directory:
            env_file = Path(directory) / ".env"
            env_file.touch()
            with (
                patch.object(config, "Settings", return_value=settings),
                patch.object(config, "PROJECT_ENV_FILE", env_file),
                patch.dict(os.environ, {"DATABASE_URL": "sqlite:///:memory:", "REDIS_URL": ""}),
            ):
                spec.loader.exec_module(module)
        yield module
    finally:
        factory = getattr(module, "factory", None)
        if factory is not None:
            factory.kw["bind"].dispose()
        sys.modules.pop(name, None)
