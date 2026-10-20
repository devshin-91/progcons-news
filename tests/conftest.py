"""Keep pytest isolated from the Redis configured for the running application."""

import pytest


@pytest.fixture(autouse=True)
def isolate_application_redis(monkeypatch):
    # Settings loads the project's .env even in tests. Explicit cache tests use
    # their own Redis test double and pass redis_url directly to Settings.
    monkeypatch.setenv("REDIS_URL", "")
    # Legacy fixtures explicitly exercise the original direct Responses client.
    # Free-router tests opt into the production free_first_batch mode.
    monkeypatch.setenv("LLM_ROUTING_MODE", "openai")
    # Legacy pipeline tests use self-authored fixtures and explicitly exercise
    # the licensed-data branch. Portfolio safety is tested independently.
    monkeypatch.setenv("RIGHTS_PROFILE", "licensed")
    monkeypatch.setenv("RIGHTS_DATASET_CONFIRMED", "true")
    monkeypatch.setenv("RIGHTS_COMMENTS_CONFIRMED", "true")
