"""Real HTTP routing; mock business boundaries so no live DB/LLM can be used.

Supports both full pytest and standalone unittest discovery.
"""
from __future__ import annotations

import base64
from contextlib import nullcontext
from unittest import TestCase, main
from unittest.mock import MagicMock, patch

from _security_api_support import isolated_security_api
from fastapi import HTTPException
from fastapi.testclient import TestClient

TOKEN = "test-only-write-token-" + "a" * 32
WRITES = (
    ("POST", "/topics/1/analysis", None),
    ("POST", "/topics/1/opinion-analysis", None),
    ("POST", "/articles/1/comments/import",
     {"comments": [{"platform": "fixture", "body": "test-only"}]}),
    ("PUT", "/publishers/fixture", {"orientation": "neutral", "confidence": 0.5}),
)


class WriteAPISecurityTests(TestCase):
    @classmethod
    def setUpClass(cls):
        # Construct real Settings without reading the deployed .env, then ensure
        # the API builds only a throwaway in-memory SQLite session factory.
        cls.api = cls.enterClassContext(isolated_security_api(
            api_write_token=TOKEN, openai_api_key="test-only-unused"
        ))
        cls.safe_settings = cls.api.settings
        cls.client = cls.enterClassContext(TestClient(cls.api.app))

    def setUp(self):
        self.api.settings.api_write_token = TOKEN
        self.api.settings.openai_api_key = "test-only-unused"
        self.api.settings.admin_password = "test-only-admin-password"
        self.gates = []
        for name in ("_require_live", "require_comment_rights", "ArticleAnalysisWorkflow",
                     "OpinionAnalysisWorkflow", "OpenAIResponsesGPT", "import_comments",
                     "session_scope"):
            mock = self.enterContext(patch.object(self.api, name))
            setattr(self, name, mock)
            self.gates.append(mock)
        self.ArticleAnalysisWorkflow.return_value.analyze_topic.return_value.model_dump.return_value = {"ok": True}
        self.OpinionAnalysisWorkflow.return_value.analyze_topic.return_value.model_dump.return_value = {"ok": True}
        self.import_comments.return_value.model_dump.return_value = {"ok": True}
        self.session = MagicMock()
        self.session.scalar.return_value = None
        self.session_scope.return_value.__enter__.return_value = self.session

    def denied_requests(self, headers=None, expected=401):
        for method, path, body in WRITES:
            with self.subTest(method=method, path=path):
                response = self.client.request(method, path, json=body, headers=headers)
                self.assertEqual(response.status_code, expected, response.text)
                if expected == 401:
                    self.assertEqual(response.headers.get("www-authenticate"), "Bearer")
                self.assertNotIn(TOKEN, response.text)
        for mock in self.gates:
            mock.assert_not_called()

    def test_anonymous_cannot_reach_any_business_boundary(self):
        self.denied_requests()

    def test_wrong_token_cannot_reach_any_business_boundary(self):
        self.denied_requests({"Authorization": "Bearer wrong-token"})

    def test_admin_basic_credentials_do_not_authorize_write_apis(self):
        value = base64.b64encode(b"admin:test-only-admin-password").decode()
        self.denied_requests({"Authorization": "Basic " + value})

    def test_missing_or_short_or_whitespace_token_disables_writes(self):
        for token in ("", "short", " " * 40, "a" * 32 + "\n"):
            with self.subTest(configuration=repr(token)):
                self.api.settings.api_write_token = token
                self.denied_requests({"Authorization": "Bearer " + TOKEN}, expected=503)

    def test_correct_token_reaches_each_mocked_business_boundary(self):
        for method, path, body in WRITES:
            with self.subTest(method=method, path=path):
                response = self.client.request(method, path, json=body,
                    headers={"Authorization": "Bearer " + TOKEN})
                self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self._require_live.call_count, 4)
        self.ArticleAnalysisWorkflow.return_value.analyze_topic.assert_called_once_with(
            1, force=False, verify=True)
        self.OpinionAnalysisWorkflow.return_value.analyze_topic.assert_called_once_with(1, force=False)
        self.import_comments.assert_called_once()
        self.session.add.assert_called_once()
        self.session.flush.assert_called_once()

    def test_data_rights_gate_still_rejects_after_valid_authentication(self):
        self._require_live.side_effect = HTTPException(403, "test rights denied")
        for method, path, body in WRITES:
            response = self.client.request(method, path, json=body,
                headers={"Authorization": "Bearer " + TOKEN})
            self.assertEqual(response.status_code, 403)
        for mock in self.gates[1:]:
            mock.assert_not_called()

    def test_missing_llm_key_does_not_start_analysis(self):
        self.api.settings.openai_api_key = None
        for method, path, body in WRITES[:2]:
            response = self.client.request(method, path, json=body,
                headers={"Authorization": "Bearer " + TOKEN})
            self.assertEqual(response.status_code, 503)
        self.OpenAIResponsesGPT.assert_not_called()
        self.ArticleAnalysisWorkflow.assert_not_called()
        self.OpinionAnalysisWorkflow.assert_not_called()

    def test_public_health_and_mocked_home_need_no_token(self):
        for configured in ("", TOKEN):
            self.api.settings.api_write_token = configured
            self.assertEqual(self.client.get("/health").status_code, 200)
            with patch.object(self.api, "trace_read", return_value=nullcontext()), patch.object(
                self.api, "load_home_cached", return_value={"fixture": True}
            ):
                response = self.client.get("/home")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {"fixture": True})

    def test_openapi_marks_only_write_routes_with_write_token(self):
        schema = self.client.get("/openapi.json").json()
        for method, path, _ in WRITES:
            route = path.replace("/1/", "/{topic_id}/", 1) if path.startswith("/topics/") else path
            if route.startswith("/articles/"):
                route = route.replace("/1/", "/{article_id}/", 1)
            if route.startswith("/publishers/"):
                route = "/publishers/{publisher}"
            self.assertIn({"WriteAPI": []}, schema["paths"][route][method.lower()]["security"])
        self.assertNotIn("security", schema["paths"]["/home"]["get"])
        self.assertEqual(schema["components"]["securitySchemes"]["WriteAPI"]["scheme"], "bearer")

    def test_admin_dashboard_retains_its_existing_basic_authentication(self):
        self.assertEqual(self.client.get("/admin").status_code, 401)
        self.assertEqual(self.client.get("/admin", headers={
            "Authorization": "Bearer " + TOKEN}).status_code, 401)
        response = self.client.get("/admin", auth=("admin", "test-only-admin-password"))
        self.assertEqual(response.status_code, 200)

    def test_live_probe_shapes_cannot_reach_business_handlers(self):
        for token in (TOKEN, ""):
            self.api.settings.api_write_token = token
            for method, path in (
                ("POST", "/topics/security-probe-invalid-id/analysis"),
                ("POST", "/topics/security-probe-invalid-id/opinion-analysis"),
                ("POST", "/articles/security-probe-invalid-id/comments/import"),
                ("PUT", "/publishers/__security_auth_probe__"),
            ):
                response = self.client.request(method, path, json={})
                self.assertEqual(response.status_code, 401 if token else 503)
        for mock in self.gates:
            mock.assert_not_called()


if __name__ == "__main__":
    main()
