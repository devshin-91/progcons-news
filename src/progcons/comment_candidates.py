from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from bs4 import BeautifulSoup, Tag
from sqlalchemy import desc, select
from sqlalchemy.orm import Session, sessionmaker
from tenacity import retry, retry_if_not_exception_type, stop_after_attempt, wait_exponential

from .collectors.naver import NaverCollector
from .config import Settings
from .db import session_scope
from .models import Article, ArticlePlatformRef
from .normalizer import RawArticle, clean_text, normalize
from .progress import ProgressCallback, emit
from .public_http import UnsafeURL, public_get
from .rights import require_live_data


@dataclass(frozen=True, slots=True)
class NaverCommentCandidate:
    oid: str
    aid: str
    title: str
    publisher: str
    url: str
    published_at: datetime

    @property
    def external_id(self) -> str:
        return f"{self.oid}:{self.aid}"


def _relative_datetime(value: str, *, now: datetime) -> datetime:
    text = clean_text(value)
    patterns = (
        (r"(\d+)분\s*전", "minutes"),
        (r"(\d+)시간\s*전", "hours"),
        (r"(\d+)일\s*전", "days"),
    )
    for pattern, unit in patterns:
        match = re.search(pattern, text)
        if match:
            return now - timedelta(**{unit: int(match.group(1))})
    return now


def parse_naver_comment_ranking(
    html: str,
    *,
    now: datetime | None = None,
    max_articles: int = 500,
) -> list[NaverCommentCandidate]:
    """Parse title-bearing links from NAVER's publisher comment ranking page."""
    reference_time = now or datetime.now(UTC)
    if reference_time.tzinfo is None:
        reference_time = reference_time.replace(tzinfo=UTC)
    soup = BeautifulSoup(html, "html.parser")
    candidates: list[NaverCommentCandidate] = []
    seen: set[str] = set()

    for link in soup.select("a[href*='n.news.naver.com/article/']"):
        if not isinstance(link, Tag):
            continue
        title = clean_text(link.get_text(" ", strip=True))
        if not title:
            # The ranking page repeats each URL on an image-only link.
            continue
        identity = NaverCollector.article_identity(str(link.get("href") or ""))
        if identity is None:
            continue
        oid, aid, stable_url = identity
        external_id = f"{oid}:{aid}"
        if external_id in seen:
            continue
        box = link.find_parent(class_="rankingnews_box")
        publisher_node = box.select_one(".rankingnews_name") if isinstance(box, Tag) else None
        publisher = clean_text(publisher_node.get_text(" ", strip=True) if publisher_node else "")
        item = link.find_parent("li")
        time_node = item.select_one(".list_time") if isinstance(item, Tag) else None
        published_at = _relative_datetime(
            time_node.get_text(" ", strip=True) if time_node else "",
            now=reference_time,
        )
        candidates.append(
            NaverCommentCandidate(
                oid=oid,
                aid=aid,
                title=title,
                publisher=publisher or f"NAVER press {oid}",
                url=stable_url,
                published_at=published_at,
            )
        )
        seen.add(external_id)
        if len(candidates) >= max_articles:
            break
    return candidates


class NaverCommentRankingClient:
    """Small public-page adapter used only to discover NAVER article identities."""

    def __init__(self, settings: Settings):
        self.settings = settings

    @retry(retry=retry_if_not_exception_type(UnsafeURL), stop=stop_after_attempt(3), wait=wait_exponential(min=1, max=8), reraise=True)
    def fetch(self) -> list[NaverCommentCandidate]:
        response = public_get(
            self.settings.naver_comment_ranking_url,
            headers={
                "User-Agent": self.settings.user_agent,
                "Accept": "text/html,application/xhtml+xml",
            },
            timeout=self.settings.request_timeout_seconds,
        )
        response.raise_for_status()
        return parse_naver_comment_ranking(
            response.text,
            max_articles=self.settings.naver_comment_candidate_max_articles,
        )


_CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "politics": (
        "대통령",
        "국회",
        "민주당",
        "국민의힘",
        "정당",
        "정부",
        "장관",
        "선거",
        "개각",
        "검찰",
    ),
    "economy": (
        "경제",
        "금리",
        "주가",
        "증시",
        "부동산",
        "은행",
        "기업",
        "물가",
        "투자",
        "세금",
    ),
    "international": (
        "미국",
        "중국",
        "일본",
        "러시아",
        "외교",
        "전쟁",
        "관세",
        "정상회담",
        "유엔",
    ),
    "tech_science": (
        "AI",
        "인공지능",
        "반도체",
        "로봇",
        "과학",
        "우주",
        "플랫폼",
        "스마트폰",
        "자동차",
    ),
    "culture": (
        "영화",
        "드라마",
        "방송",
        "연예",
        "가수",
        "공연",
        "문화",
        "콘텐츠",
        "관광",
    ),
    "sports": (
        "축구",
        "야구",
        "농구",
        "올림픽",
        "아시안게임",
        "선수",
        "감독",
        "결승",
    ),
}


def infer_candidate_category(title: str) -> str:
    lowered = title.casefold()
    scores = {
        category: sum(keyword.casefold() in lowered for keyword in keywords)
        for category, keywords in _CATEGORY_KEYWORDS.items()
    }
    category, score = max(scores.items(), key=lambda item: item[1])
    return category if score else "society"


def _recent_title_index(
    session: Session,
    settings: Settings,
    *,
    now: datetime,
) -> dict[str, Article]:
    cutoff = now - timedelta(hours=max(48, settings.lookback_hours))
    rows = session.scalars(
        select(Article)
        .where(Article.published_at >= cutoff)
        .order_by(desc(Article.published_at), desc(Article.id))
    )
    index: dict[str, Article] = {}
    for article in rows:
        index.setdefault(clean_text(article.title).casefold(), article)
    return index


def _save_candidates(
    factory: sessionmaker[Session],
    settings: Settings,
    candidates: list[NaverCommentCandidate],
) -> dict[str, int]:
    now = datetime.now(UTC)
    matched = 0
    articles_created = 0
    refs_created = 0
    existing_refs = 0
    ref_conflicts_skipped = 0
    with session_scope(factory) as session:
        title_index = _recent_title_index(session, settings, now=now)
        ref_index = {
            ref.external_id: ref
            for ref in session.scalars(
                select(ArticlePlatformRef).where(ArticlePlatformRef.platform == "naver_news")
            )
        }
        article_ref_index = {
            ref.article_id: ref
            for ref in session.scalars(
                select(ArticlePlatformRef).where(ArticlePlatformRef.platform == "naver_news")
            )
        }
        canonical_index = {
            article.canonical_url: article
            for article in session.scalars(
                select(Article).where(Article.canonical_url.in_([row.url for row in candidates]))
            )
        }

        for candidate in candidates:
            existing_ref = ref_index.get(candidate.external_id)
            if existing_ref is not None:
                existing_ref.url = candidate.url
                existing_refs += 1
                continue

            article = canonical_index.get(candidate.url)
            if article is None:
                article = title_index.get(clean_text(candidate.title).casefold())
            if article is not None:
                matched += 1
            else:
                normalized = normalize(
                    RawArticle(
                        source_id="naver-comment-ranking",
                        source_kind="naver",
                        publisher=candidate.publisher,
                        category=infer_candidate_category(candidate.title),
                        title=candidate.title,
                        url=candidate.url,
                        published_at=candidate.published_at,
                        platform="naver_news",
                        platform_external_id=candidate.external_id,
                        platform_url=candidate.url,
                    )
                )
                article = Article(
                    source_id=normalized.source_id,
                    source_kind=normalized.source_kind,
                    publisher=normalized.publisher,
                    category=normalized.category,
                    title=normalized.title,
                    summary=normalized.summary,
                    body=normalized.body,
                    url=normalized.url,
                    canonical_url=normalized.canonical_url,
                    published_at=normalized.published_at,
                    content_hash=normalized.content_hash,
                    engagement=normalized.engagement,
                )
                session.add(article)
                session.flush()
                articles_created += 1
                canonical_index[candidate.url] = article
                title_index[clean_text(candidate.title).casefold()] = article

            if article.id in article_ref_index:
                # Exact-title matching can collapse syndicated copies with
                # distinct oid/aid values. Keep the first NAVER identity for
                # this Article to honor (article_id, platform) uniqueness.
                ref_conflicts_skipped += 1
                continue

            ref = ArticlePlatformRef(
                article_id=article.id,
                platform="naver_news",
                external_id=candidate.external_id,
                url=candidate.url,
            )
            session.add(ref)
            session.flush()
            ref_index[candidate.external_id] = ref
            article_ref_index[article.id] = ref
            refs_created += 1

    return {
        "matched_existing_articles": matched,
        "articles_created": articles_created,
        "refs_created": refs_created,
        "existing_refs": existing_refs,
        "ref_conflicts_skipped": ref_conflicts_skipped,
    }


def collect_naver_comment_candidates(
    factory: sessionmaker[Session],
    settings: Settings,
    *,
    progress: ProgressCallback | None = None,
    client: NaverCommentRankingClient | None = None,
) -> dict[str, Any]:
    """Discover commentable NAVER articles before the comment-count preflight."""
    require_live_data(settings)
    if settings.rights_profile == "licensed":
        return {
            "status": "skipped", "reason": "licensed 모드에서 NAVER 댓글 후보 어댑터를 사용하지 않습니다.",
            "fetched": 0, "matched_existing_articles": 0, "articles_created": 0,
            "refs_created": 0, "existing_refs": 0, "ref_conflicts_skipped": 0,
        }
    if not settings.auto_collect_naver_comments:
        return {
            "status": "skipped",
            "reason": "AUTO_COLLECT_NAVER_COMMENTS=false",
            "fetched": 0,
            "matched_existing_articles": 0,
            "articles_created": 0,
            "refs_created": 0,
            "existing_refs": 0,
            "ref_conflicts_skipped": 0,
        }
    if not settings.auto_discover_naver_comment_candidates:
        return {
            "status": "skipped",
            "reason": "AUTO_DISCOVER_NAVER_COMMENT_CANDIDATES=false",
            "fetched": 0,
            "matched_existing_articles": 0,
            "articles_created": 0,
            "refs_created": 0,
            "existing_refs": 0,
            "ref_conflicts_skipped": 0,
        }

    emit(progress, "comment_candidates_start", url=settings.naver_comment_ranking_url)
    try:
        candidates = (client or NaverCommentRankingClient(settings)).fetch()
        saved = _save_candidates(factory, settings, candidates)
        result: dict[str, Any] = {
            "status": "completed",
            "fetched": len(candidates),
            **saved,
        }
    except Exception as exc:  # noqa: BLE001 - comment fallback must not abort the pipeline
        result = {
            "status": "completed_with_errors",
            "fetched": 0,
            "matched_existing_articles": 0,
            "articles_created": 0,
            "refs_created": 0,
            "existing_refs": 0,
            "ref_conflicts_skipped": 0,
            "errors": [f"{type(exc).__name__}: {exc}"[:1000]],
        }
    emit(progress, "comment_candidates_done", **result)
    return result
