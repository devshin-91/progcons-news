"""Security fixtures must coexist with the API imported by the full suite."""

import sys
from unittest import TestCase
from unittest.mock import patch

from _security_api_support import isolated_security_api
from fastapi.testclient import TestClient


class SecurityAPIIsolationTests(TestCase):
    def test_existing_api_and_settings_are_not_replaced(self):
        # Load the canonical module safely if a standalone run has not done so.
        import importlib

        from progcons import config

        if "progcons.api" not in sys.modules:
            safe = config.Settings(_env_file=None, rights_profile="portfolio",
                                   database_url="sqlite:///:memory:", redis_url=None)
            with patch.object(config, "Settings", return_value=safe):
                importlib.import_module("progcons.api")
        import progcons

        canonical = sys.modules["progcons.api"]
        original = (canonical.settings, canonical.factory, canonical.app)
        settings_class = config.Settings
        private_names = []
        with isolated_security_api() as first, isolated_security_api() as second:
            private_names = [first.__name__, second.__name__]
            self.assertIsNot(first, second)
            self.assertIsNot(first.factory, second.factory)
            self.assertIsNot(first.factory.kw["bind"], canonical.factory.kw["bind"])
            self.assertEqual(first.factory.kw["bind"].url.database, ":memory:")
            self.assertEqual(first.factory.kw["bind"].url.get_backend_name(), "sqlite")
            first.settings.admin_password = "private-test-only"
            self.assertNotEqual(second.settings.admin_password, "private-test-only")
            with TestClient(first.app) as client:
                self.assertEqual(client.get("/health").status_code, 200)
                self.assertEqual(client.get("/home?ready_only=false").status_code, 403)
                self.assertEqual(client.get("/articles/1/analysis").status_code, 404)
            self.assertIs(sys.modules["progcons.api"], canonical)
            self.assertIs(progcons.api, canonical)
            self.assertIs(config.Settings, settings_class)
        for name in private_names:
            self.assertNotIn(name, sys.modules)
        for value, previous in zip((canonical.settings, canonical.factory, canonical.app), original,
                                   strict=True):
            self.assertIs(value, previous)

    def test_import_failure_restores_patches_and_removes_private_module(self):
        import importlib.machinery

        from progcons import config

        before = {name for name in sys.modules if name.startswith("progcons._security_test_api_")}
        settings_class, env_file = config.Settings, config.PROJECT_ENV_FILE
        with (
            patch.object(importlib.machinery.SourceFileLoader, "exec_module",
                         side_effect=RuntimeError("intentional import failure")),
            self.assertRaisesRegex(RuntimeError, "intentional import failure"),
            isolated_security_api(),
        ):
            self.fail("Import should fail before yielding.")
        self.assertIs(config.Settings, settings_class)
        self.assertIs(config.PROJECT_ENV_FILE, env_file)
        self.assertEqual(before, {name for name in sys.modules
                                  if name.startswith("progcons._security_test_api_")})

    def test_live_database_or_redis_cannot_be_configured(self):
        for values in ({"database_url": "postgresql://invalid/never-connect"},
                       {"redis_url": "redis://invalid/0"}):
            with self.subTest(values=values), self.assertRaises(ValueError), isolated_security_api(**values):
                self.fail("A live backend must be rejected before import.")
