from __future__ import annotations

import hashlib
from urllib.parse import urlsplit

import trafilatura

from ..normalizer import RawArticle, infer_publisher
from .base import Collector


class DaumCollector(Collector):
    """Collect news-like documents through Kakao's official Daum web search API.

    Kakao currently exposes no dedicated news-search endpoint. The collector
    therefore constrains web searches to configured Daum News domains and
    records the Daum exposure as a platform reference.
    """

    endpoint = "https://dapi.kakao.com/v2/search/web"

    def _search_queries(self, query: str) -> list[str]:
        domains = self.source.allowed_domains or ["v.daum.net"]
        return [f"{query} site:{domain}" for domain in domains]

    def _allowed(self, url: str) -> bool:
        if not self.source.allowed_domains:
            return True
        host = (urlsplit(url).hostname or "").lower()
        return any(
            host == domain or host.endswith(f".{domain}") for domain in self.source.allowed_domains
        )

    def collect(self) -> list[RawArticle]:
        if not self.settings.kakao_rest_api_key:
            raise RuntimeError("KAKAO_REST_API_KEY가 필요합니다.")
        headers = {"Authorization": f"KakaoAK {self.settings.kakao_rest_api_key}"}
        rows: list[RawArticle] = []
        seen_urls: set[str] = set()
        for query in self.source.queries:
            query_count = 0
            for scoped_query in self._search_queries(query):
                page = 1
                while query_count < self.source.max_items and page <= 50:
                    size = min(50, self.source.max_items - query_count)
                    response = self.get(
                        self.endpoint,
                        headers=headers,
                        params={
                            "query": scoped_query,
                            "sort": "recency",
                            "page": page,
                            "size": size,
                        },
                    )
                    payload = response.json()
                    documents = payload.get("documents", [])
                    for item in documents:
                        url = str(item.get("url") or "")
                        if not url or url in seen_urls or not self._allowed(url):
                            continue
                        seen_urls.add(url)
                        body = ""
                        if self.source.fetch_body:
                            try:
                                body = (
                                    trafilatura.extract(
                                        self.get(url).text,
                                        include_comments=False,
                                    )
                                    or ""
                                )
                            except Exception:  # noqa: BLE001 - search metadata remains useful
                                body = ""
                        rows.append(
                            RawArticle(
                                source_id=self.source.id,
                                source_kind="daum",
                                publisher=self.source.publisher or infer_publisher(url),
                                category=self.source.category,
                                title=item.get("title", ""),
                                summary=item.get("contents", ""),
                                body=body,
                                url=url,
                                published_at=item.get("datetime"),
                                platform="daum_news",
                                platform_external_id=hashlib.sha256(url.encode()).hexdigest()[:32],
                                platform_url=url,
                            )
                        )
                        query_count += 1
                        if query_count >= self.source.max_items:
                            break
                    if payload.get("meta", {}).get("is_end", True) or not documents:
                        break
                    page += 1
                if query_count >= self.source.max_items:
                    break
        return rows
