from __future__ import annotations

import hashlib
import html
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from dateutil import parser as date_parser

TRACKING_PARAMS = {
    "fbclid",
    "gclid",
    "ref",
    "source",
    "utm_campaign",
    "utm_content",
    "utm_medium",
    "utm_source",
    "utm_term",
}

PUBLISHER_DOMAINS = {
    "chosun.com": "조선일보",
    "donga.com": "동아일보",
    "joins.com": "중앙일보",
    "joongang.co.kr": "중앙일보",
    "hani.co.kr": "한겨레",
    "khan.co.kr": "경향신문",
    "yna.co.kr": "연합뉴스",
    "newsis.com": "뉴시스",
    "ytn.co.kr": "YTN",
    "kbs.co.kr": "KBS",
    "imbc.com": "MBC",
    "sbs.co.kr": "SBS",
    "hankyung.com": "한국경제",
    "mk.co.kr": "매일경제",
    "v.daum.net": "Daum 뉴스",
    "news.daum.net": "Daum 뉴스",
    "news.google.com": "Google News",
}


@dataclass(slots=True)
class RawArticle:
    source_id: str
    source_kind: str
    publisher: str
    category: str
    title: str
    url: str
    published_at: datetime | str | None = None
    summary: str = ""
    body: str = ""
    engagement: int = 0
    platform: str | None = None
    platform_external_id: str | None = None
    platform_url: str | None = None


@dataclass(slots=True)
class NormalizedArticle:
    source_id: str
    source_kind: str
    publisher: str
    category: str
    title: str
    summary: str
    body: str
    url: str
    canonical_url: str
    published_at: datetime
    content_hash: str
    engagement: int
    platform: str | None = None
    platform_external_id: str | None = None
    platform_url: str | None = None


def clean_text(value: str | None) -> str:
    value = html.unescape(value or "")
    value = re.sub(r"<[^>]+>", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def canonicalize_url(url: str) -> str:
    parts = urlsplit(url.strip())
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() not in TRACKING_PARAMS and not k.lower().startswith("utm_")
    ]
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, urlencode(query), ""))


def infer_publisher(url: str) -> str:
    """Return a stable publisher label from the original article URL."""
    host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
    for domain, name in PUBLISHER_DOMAINS.items():
        if host == domain or host.endswith(f".{domain}"):
            return name
    return host or "unknown-publisher"


def parse_datetime(value: datetime | str | None) -> datetime:
    if isinstance(value, datetime):
        dt = value
    elif value:
        dt = date_parser.parse(value)
    else:
        dt = datetime.now(UTC)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def normalize(raw: RawArticle) -> NormalizedArticle:
    title = clean_text(raw.title)
    summary = clean_text(raw.summary)
    body = clean_text(raw.body)
    canonical_url = canonicalize_url(raw.url)
    digest_input = f"{title.lower()}\n{body[:4000].lower()}".encode()
    return NormalizedArticle(
        source_id=raw.source_id,
        source_kind=raw.source_kind,
        publisher=clean_text(raw.publisher) or raw.source_id,
        category=raw.category,
        title=title,
        summary=summary,
        body=body,
        url=raw.url,
        canonical_url=canonical_url,
        published_at=parse_datetime(raw.published_at),
        content_hash=hashlib.sha256(digest_input).hexdigest(),
        engagement=max(0, raw.engagement),
        platform=raw.platform,
        platform_external_id=raw.platform_external_id,
        platform_url=canonicalize_url(raw.platform_url) if raw.platform_url else None,
    )
