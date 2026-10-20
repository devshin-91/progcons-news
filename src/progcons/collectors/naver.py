from __future__ import annotations

import re
from urllib.parse import parse_qs, unquote, urlsplit

import trafilatura

from ..normalizer import RawArticle, infer_publisher
from .base import Collector


class NaverCollector(Collector):
    endpoint = "https://naverapihub.apigw.ntruss.com/search/v1/news"

    @staticmethod
    def article_identity(url: str) -> tuple[str, str, str] | None:
        """Return (oid, aid, stable URL) for NAVER-hosted news articles."""
        decoded = unquote(url or "")
        parts = urlsplit(decoded)
        host = (parts.hostname or "").lower()
        if host not in {"n.news.naver.com", "news.naver.com"}:
            return None
        match = re.search(r"/(?:mnews/)?article/(\d+)/(\d+)", parts.path)
        if match:
            oid, aid = match.groups()
        else:
            query = parse_qs(parts.query)
            oid = (query.get("oid") or [""])[0]
            aid = (query.get("aid") or [""])[0]
        if not oid or not aid:
            return None
        stable_url = f"https://n.news.naver.com/mnews/article/{oid}/{aid}"
        return oid, aid, stable_url

    def collect(self) -> list[RawArticle]:
        if not self.settings.naver_client_id or not self.settings.naver_client_secret:
            raise RuntimeError("NAVER_CLIENT_ID와 NAVER_CLIENT_SECRET가 필요합니다.")

        headers = {
            "X-NCP-APIGW-API-KEY-ID": self.settings.naver_client_id,
            "X-NCP-APIGW-API-KEY": self.settings.naver_client_secret,
        }
        rows: list[RawArticle] = []
        for query in self.source.queries:
            for start in range(1, self.source.max_items + 1, 100):
                display = min(100, self.source.max_items - start + 1)
                response = self.get(
                    self.endpoint,
                    headers=headers,
                    params={
                        "query": query,
                        "display": display,
                        "start": start,
                        "sort": "date",
                    },
                )
                items = response.json().get("items", [])
                for item in items:
                    original_url = unquote(item.get("originallink") or item["link"])
                    naver_identity = self.article_identity(item.get("link", ""))
                    body = ""
                    if self.source.fetch_body:
                        try:
                            body = (
                                trafilatura.extract(
                                    self.get(original_url).text,
                                    include_comments=False,
                                )
                                or ""
                            )
                        except Exception:  # noqa: BLE001 - keep useful search metadata
                            body = ""
                    rows.append(
                        RawArticle(
                            source_id=self.source.id,
                            source_kind="naver",
                            publisher=infer_publisher(original_url),
                            category=self.source.category,
                            title=item.get("title", ""),
                            summary=item.get("description", ""),
                            body=body,
                            url=original_url,
                            published_at=item.get("pubDate"),
                            platform="naver_news" if naver_identity else None,
                            platform_external_id=(
                                f"{naver_identity[0]}:{naver_identity[1]}"
                                if naver_identity
                                else None
                            ),
                            platform_url=naver_identity[2] if naver_identity else None,
                        )
                    )
                if len(items) < display:
                    break
        return rows
