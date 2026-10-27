"""Cross-process request spacing for news providers; no open-file replacement."""
from __future__ import annotations

import sqlite3
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

from .config import PROJECT_ROOT
from .runtime_logs import log_runtime_event


def provider_name(url):
    host = (urlsplit(url).hostname or "").lower()
    for provider, domains in (("naver", ("naver.com", "naver.net")),
                              ("daum", ("daum.net", "kakao.com")),
                              ("google", ("google.com", "google.co.kr"))):
        if any(host == domain or host.endswith("." + domain) for domain in domains):
            return provider
    return None


def _path(settings):
    root = settings.manager_agent_log_dir
    return (root if root.is_absolute() else PROJECT_ROOT / root) / "http-state" / "providers.sqlite3"


def _change(settings, provider, *, cooldown=None):
    path = _path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Hold a transaction only during bookkeeping, never during HTTP or sleep.
    connection = sqlite3.connect(path, timeout=5, isolation_level=None)
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("CREATE TABLE IF NOT EXISTS provider_gate (provider TEXT PRIMARY KEY, next_at REAL NOT NULL)")
        row = connection.execute("SELECT next_at FROM provider_gate WHERE provider=?", (provider,)).fetchone()
        now = time.time()
        next_at = row[0] if row else now
        delay = max(0, next_at - now)
        admitted_at = None
        if cooldown is not None or delay <= 0:
            value = max(next_at, now + cooldown) if cooldown is not None else now + settings.collection_provider_interval_seconds
            connection.execute("INSERT INTO provider_gate VALUES (?, ?) ON CONFLICT(provider) DO UPDATE SET next_at=excluded.next_at",
                               (provider, value))
            if cooldown is None:
                admitted_at = now
        connection.commit()
        return delay, admitted_at
    finally:
        connection.close()


def wait_for_provider(settings, url, *, deadline=None):
    """Wait for permission and return its recorded wall-clock timestamp.

    A caller can be descheduled after the commit, so return the admission
    timestamp rather than claiming that the later Python return is HTTP start.
    """
    provider = provider_name(url)
    if provider is None or settings.collection_provider_interval_seconds <= 0:
        return
    started = time.monotonic()
    until = started + 120
    if deadline is not None:
        until = min(until, deadline)
    logged = False
    while True:
        delay, admitted_at = _change(settings, provider)
        if delay <= 0:
            return admitted_at
        remaining = until - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"{provider} HTTP 공유 요청 간격·쿨다운 대기 한도 초과")
        if not logged:
            log_runtime_event("provider_wait", provider=provider, wait_seconds=round(delay, 3),
                              message="뉴스 제공처 공통 요청 간격 대기")
            logged = True
        time.sleep(min(delay, remaining, .5))


def observe_provider_response(settings, url, response):
    provider = provider_name(url)
    status = getattr(response, "status_code", None)
    if provider is None or settings.collection_provider_interval_seconds <= 0 or status not in {429, 503}:
        return
    header = response.headers.get("retry-after", "")
    try:
        delay = float(header)
    except ValueError:
        try:
            delay = (parsedate_to_datetime(header) - datetime.now(UTC)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            delay = 2
    delay = max(1, min(3600, delay))
    _change(settings, provider, cooldown=delay)
    log_runtime_event("provider_cooldown", provider=provider, http_status=status,
                      wait_seconds=delay, message="뉴스 제공처의 재시도 대기 지시 공유", level="WARNING")
