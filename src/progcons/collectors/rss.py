from __future__ import annotations

import feedparser
import trafilatura

from ..normalizer import RawArticle
from ..rights import authorize_article_url
from .base import Collector


class RssCollector(Collector):
    def collect(self) -> list[RawArticle]:
        if not self.source.url:
            raise ValueError(f"{self.source.id}: RSS url이 없습니다.")
        response = self.get(self.source.url)
        feed = feedparser.parse(response.content)
        rows: list[RawArticle] = []
        for entry in feed.entries[: self.source.max_items]:
            link = entry.get("link")
            if not link:
                continue
            authorize_article_url(self.source, link)
            body = ""
            if self.source.fetch_body:
                article_html = self.get(link).text
                body = trafilatura.extract(article_html, include_comments=False) or ""
            rows.append(
                RawArticle(
                    source_id=self.source.id,
                    source_kind="rss",
                    publisher=self.source.publisher or feed.feed.get("title", self.source.id),
                    category=self.source.category,
                    title=entry.get("title", ""),
                    summary=entry.get("summary", ""),
                    body=body,
                    url=link,
                    published_at=entry.get("published") or entry.get("updated"),
                )
            )
        return rows
