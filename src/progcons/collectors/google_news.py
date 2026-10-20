from __future__ import annotations

import hashlib
import re
from urllib.parse import urlencode

import feedparser

from ..normalizer import RawArticle, clean_text
from .base import Collector


class GoogleNewsCollector(Collector):
    """Collect Google News search results from its locale-scoped RSS surface.

    This is deliberately an RSS adapter, not an HTML scraper or an unofficial
    JSON API client. Google may change the feed surface, so each result retains
    a google_news platform reference and collection failures remain isolated.
    """

    endpoint = "https://news.google.com/rss/search"

    @staticmethod
    def _publisher(entry) -> str:
        source = entry.get("source") or {}
        if isinstance(source, dict):
            return clean_text(source.get("title")) or "Google News"
        return clean_text(str(source)) or "Google News"

    @staticmethod
    def _headline(title: str, publisher: str) -> str:
        cleaned = clean_text(title)
        if publisher and publisher != "Google News":
            cleaned = re.sub(rf"\s+-\s+{re.escape(publisher)}\s*$", "", cleaned)
        return cleaned

    def collect(self) -> list[RawArticle]:
        rows: list[RawArticle] = []
        seen_ids: set[str] = set()
        for query in self.source.queries:
            params = urlencode(
                {
                    "q": query,
                    "hl": self.settings.google_news_language,
                    "gl": self.settings.google_news_country,
                    "ceid": self.settings.google_news_edition,
                }
            )
            response = self.get(f"{self.endpoint}?{params}")
            feed = feedparser.parse(response.content)
            for entry in feed.entries[: self.source.max_items]:
                link = str(entry.get("link") or "")
                if not link:
                    continue
                external_id = str(entry.get("id") or entry.get("guid") or "")
                if not external_id:
                    external_id = hashlib.sha256(link.encode()).hexdigest()
                if external_id in seen_ids:
                    continue
                seen_ids.add(external_id)
                publisher = self._publisher(entry)
                rows.append(
                    RawArticle(
                        source_id=self.source.id,
                        source_kind="google_news",
                        publisher=publisher,
                        category=self.source.category,
                        title=self._headline(entry.get("title", ""), publisher),
                        summary=entry.get("summary", ""),
                        body="",
                        url=link,
                        published_at=entry.get("published") or entry.get("updated"),
                        platform="google_news",
                        platform_external_id=external_id[:200],
                        platform_url=link,
                    )
                )
        return rows
