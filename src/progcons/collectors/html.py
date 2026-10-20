from __future__ import annotations

from urllib.parse import urljoin

import trafilatura
from bs4 import BeautifulSoup

from ..normalizer import RawArticle
from ..rights import authorize_article_url
from .base import Collector


def parse_listing(source, page_html: str) -> list[RawArticle]:
    if not source.url or not source.selectors:
        raise ValueError(f"{source.id}: url과 selectors가 필요합니다.")
    selectors = source.selectors
    soup = BeautifulSoup(page_html, "html.parser")
    rows: list[RawArticle] = []
    for node in soup.select(selectors.article)[: source.max_items]:
        title_node = node.select_one(selectors.title)
        link_node = node.select_one(selectors.link)
        if not title_node or not link_node or not link_node.get("href"):
            continue
        article_url = urljoin(source.url, link_node["href"])
        date_node = node.select_one(selectors.published_at) if selectors.published_at else None
        summary_node = node.select_one(selectors.summary) if selectors.summary else None
        rows.append(
            RawArticle(
                source_id=source.id,
                source_kind=source.kind,
                publisher=source.publisher or source.id,
                category=source.category,
                title=title_node.get_text(" ", strip=True),
                summary=summary_node.get_text(" ", strip=True) if summary_node else "",
                url=article_url,
                published_at=(date_node.get("datetime") or date_node.get_text(" ", strip=True))
                if date_node
                else None,
            )
        )
    return rows


class HtmlCollector(Collector):
    def collect(self) -> list[RawArticle]:
        if not self.source.url:
            raise ValueError(f"{self.source.id}: url이 없습니다.")
        rows = parse_listing(self.source, self.get(self.source.url).text)
        for row in rows:
            authorize_article_url(self.source, row.url)
        if self.source.fetch_body:
            for row in rows:
                try:
                    row.body = (
                        trafilatura.extract(self.get(row.url).text, include_comments=False) or ""
                    )
                except Exception:  # noqa: BLE001 - keep metadata if one article body fails
                    row.body = ""
        return rows
