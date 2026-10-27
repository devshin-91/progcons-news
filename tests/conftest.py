"""Keep pytest isolated from the Redis configured for the running application."""
# progcons-pytest-isolation-v53:begin
import runpy as _progcons_runpy_v53
from pathlib import Path as _ProgconsPath_v53

_progcons_test_directory_v53 = _progcons_runpy_v53.run_path(
    str(_ProgconsPath_v53(__file__).with_name("_progcons_test_environment_v53.py"))
)["activate"]()
# progcons-pytest-isolation-v53:end

import httpx
import pytest


def pytest_addoption(parser):
    parser.addoption('--full', action='store_true', help='Include real spawned-process integration tests')


def pytest_configure(config):
    config.addinivalue_line('markers', 'process_integration: actual spawned processes; run with --full or -m process_integration')


def pytest_collection_modifyitems(config, items):
    if config.getoption('--full') or config.option.markexpr:
        return
    selected, deferred = [], []
    for item in items:
        (deferred if item.get_closest_marker('process_integration') else selected).append(item)
    items[:] = selected
    if deferred:
        config.hook.pytest_deselected(items=deferred)


@pytest.fixture(autouse=True)
def require_mock_http_transport(monkeypatch):
    """Allow deterministic transports and local test servers, never live APIs."""
    original = httpx.HTTPTransport.handle_request
    original_async = httpx.AsyncHTTPTransport.handle_async_request
    loopback = {'127.0.0.1', 'localhost', '::1'}
    def blocked(transport, request, *args, **kwargs):
        if request.url.host in loopback:
            return original(transport, request, *args, **kwargs)
        pytest.fail('Unmocked HTTP transport: provide httpx.MockTransport for this test')
    async def async_blocked(transport, request, *args, **kwargs):
        if request.url.host in loopback:
            return await original_async(transport, request, *args, **kwargs)
        pytest.fail('Unmocked HTTP transport: provide httpx.MockTransport for this test')
    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', blocked)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, 'handle_async_request', async_blocked)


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
