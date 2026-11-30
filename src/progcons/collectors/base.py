from __future__ import annotations

import time
from abc import ABC, abstractmethod
from urllib.parse import urlsplit

import httpx
from tenacity import retry, retry_if_not_exception_type, stop_after_attempt, wait_exponential

from ..config import Settings, SourceConfig
from ..normalizer import RawArticle
from ..provider_pacing import observe_provider_response, wait_for_provider
from ..public_http import UnsafeURL, public_get
from ..rights import authorize_article_url


class Collector(ABC):
    def __init__(self, source: SourceConfig, settings: Settings):
        self.source = source
        self.settings = settings

    @abstractmethod
    def collect(self) -> list[RawArticle]:
        raise NotImplementedError

    @retry(retry=retry_if_not_exception_type(UnsafeURL), stop=stop_after_attempt(3), wait=wait_exponential(min=1, max=8), reraise=True)
    def get(self, url: str, **kwargs) -> httpx.Response:
        return self.get_once(url, **kwargs)

    def get_once(self, url: str, **kwargs) -> httpx.Response:
        deadline = getattr(self, 'deadline', None)
        if deadline is None:
            wait_for_provider(self.settings, url)
        else:
            if time.monotonic() >= deadline:
                raise TimeoutError('discovery_deadline')
            wait_for_provider(self.settings, url, deadline=deadline)
        timeout = self.settings.request_timeout_seconds
        if deadline is not None:
            timeout = min(timeout, deadline - time.monotonic())
            if timeout <= 0:
                raise TimeoutError('discovery_deadline')
            kwargs['total_timeout'] = timeout
        headers = {"User-Agent": self.settings.user_agent, **kwargs.pop("headers", {})}
        endpoint = urlsplit(getattr(self, "endpoint", ""))
        initial = urlsplit(url)
        api_request = bool(endpoint.hostname) and (initial.scheme, initial.hostname, initial.path) == (
            endpoint.scheme, endpoint.hostname, endpoint.path)
        authorize = None if api_request else lambda current: authorize_article_url(self.source, current)
        response = public_get(
            url,
            headers=headers,
            timeout=timeout,
            authorize=authorize,
            **kwargs,
        )
        observe_provider_response(self.settings, url, response)
        response.raise_for_status()
        return response
