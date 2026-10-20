from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from dateutil import parser as date_parser
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker
from tenacity import retry, retry_if_not_exception_type, stop_after_attempt, wait_exponential

from .comment_schemas import CommentImportItem
from .comments import import_comments
from .config import Settings
from .db import session_scope
from .models import Article, ArticlePlatformRef, Comment
from .progress import ProgressCallback, emit
from .public_http import UnsafeURL, public_get
from .rights import require_live_data


@dataclass(frozen=True, slots=True)
class NaverArticleRef:
    ref_id: int
    article_id: int
    external_id: str
    url: str

    @property
    def oid_aid(self) -> tuple[str, str]:
        try:
            oid, aid = self.external_id.split(":", 1)
        except ValueError as exc:
            raise ValueError(f"잘못된 NAVER article ID: {self.external_id}") from exc
        if not oid.isdigit() or not aid.isdigit():
            raise ValueError(f"잘못된 NAVER article ID: {self.external_id}")
        return oid, aid


@dataclass(frozen=True, slots=True)
class NaverCommentPage:
    total_count: int
    comments: list[CommentImportItem]


def _parse_jsonp(text: str) -> dict[str, Any]:
    value = text.lstrip("\ufeff \r\n\t")
    if value.startswith("{"):
        return json.loads(value)
    match = re.search(r"^[^(]*\((.*)\)\s*;?\s*$", value, flags=re.DOTALL)
    if match is None:
        raise ValueError("NAVER 댓글 응답이 JSON/JSONP 형식이 아닙니다.")
    return json.loads(match.group(1))


def _integer(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _count_value(count: dict[str, Any], fallback: int) -> int:
    for key in ("exposeCount", "comment", "commentCount", "total"):
        if key in count:
            return _integer(count[key])
    return fallback


def _posted_at(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = date_parser.parse(str(value))
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


class NaverCommentClient:
    """Experimental adapter for the public web response used by NAVER News comments."""

    endpoint = "https://apis.naver.com/commentBox/cbox/web_naver_list_jsonp.json"

    def __init__(self, settings: Settings):
        self.settings = settings

    @retry(retry=retry_if_not_exception_type(UnsafeURL), stop=stop_after_attempt(3), wait=wait_exponential(min=1, max=8), reraise=True)
    def _get(self, ref: NaverArticleRef, *, page: int, page_size: int,
             sort: str = "favorite") -> httpx.Response:
        from .provider_pacing import observe_provider_response, wait_for_provider
        wait_for_provider(self.settings, self.endpoint)
        oid, aid = ref.oid_aid
        response = public_get(
            self.endpoint,
            params={
                "ticket": "news",
                "templateId": self.settings.naver_comment_template_id,
                "pool": "cbox5",
                "lang": "ko",
                "country": "KR",
                "objectId": f"news{oid},{aid}",
                "pageSize": page_size,
                "indexSize": 10,
                "listType": "OBJECT",
                "pageType": "more",
                "page": page,
                "initialize": "true",
                "includeAllStatus": "true",
                "sort": sort,
            },
            headers={
                "User-Agent": self.settings.user_agent,
                "Referer": ref.url,
                "Accept": "application/javascript, application/json;q=0.9, */*;q=0.8",
            },
            timeout=self.settings.request_timeout_seconds,
        )
        observe_provider_response(self.settings, self.endpoint, response)
        response.raise_for_status()
        if self.settings.naver_comment_request_delay_seconds:
            time.sleep(self.settings.naver_comment_request_delay_seconds)
        return response

    def fetch_page(
        self,
        ref: NaverArticleRef,
        *,
        page: int,
        page_size: int,
        sort: str = "favorite",
    ) -> NaverCommentPage:
        payload = _parse_jsonp(self._get(ref, page=page, page_size=page_size, sort=sort).text)
        result = payload.get("result")
        if not isinstance(result, dict):
            message = payload.get("message") or payload.get("error") or "result가 없습니다."
            raise TypeError(f"NAVER 댓글 응답 오류: {message}")
        raw_comments = result.get("commentList") or []
        if not isinstance(raw_comments, list):
            raw_comments = []
        comments: list[CommentImportItem] = []
        for row in raw_comments:
            if not isinstance(row, dict):
                continue
            body = str(row.get("contents") or "").strip()
            comment_no = str(row.get("commentNo") or "").strip()
            if not body or not comment_no:
                continue
            parent = str(row.get("parentCommentNo") or "").strip() or None
            if parent == "0":
                parent = None
            comments.append(
                CommentImportItem(
                    platform="naver_news",
                    external_id=f"{ref.external_id}:{comment_no}",
                    body=body,
                    posted_at=_posted_at(row.get("regTime") or row.get("modTime")),
                    like_count=_integer(row.get("sympathyCount")),
                    reply_count=_integer(row.get("replyCount")),
                    parent_external_id=(
                        f"{ref.external_id}:{parent}" if parent is not None else None
                    ),
                    url=f"{ref.url}#comment-{comment_no}",
                )
            )
        count = result.get("count") if isinstance(result.get("count"), dict) else {}
        return NaverCommentPage(
            total_count=_count_value(count, len(raw_comments)),
            comments=comments,
        )


def _candidate_refs(
    factory: sessionmaker[Session],
    settings: Settings,
    *,
    force: bool,
    category: str | None = None,
    refresh_existing: bool = False,
    published_after: datetime | None = None,
) -> list[NaverArticleRef]:
    now = datetime.now(UTC)
    cutoff = published_after or (now - timedelta(hours=settings.lookback_hours))
    stale_before = now - timedelta(minutes=settings.naver_comment_check_ttl_minutes)
    with factory() as session:
        statement = (
            select(ArticlePlatformRef)
            .join(Article, Article.id == ArticlePlatformRef.article_id)
            .where(
                ArticlePlatformRef.platform == "naver_news",
                Article.published_at >= cutoff,
            )
            .order_by(Article.published_at.desc())
            .limit(settings.naver_comment_max_articles_per_run)
        )
        if not force and not refresh_existing:
            statement = statement.where(
                or_(
                    ArticlePlatformRef.checked_at.is_(None),
                    ArticlePlatformRef.checked_at < stale_before,
                )
            )
        if category is not None:
            statement = statement.where(Article.category == category)
        rows = list(session.scalars(statement))
    return [
        NaverArticleRef(
            ref_id=row.id,
            article_id=row.article_id,
            external_id=row.external_id,
            url=row.url,
        )
        for row in rows
    ]


def _stored_comment_count(factory: sessionmaker[Session], article_id: int) -> int:
    with factory() as session:
        return int(
            session.scalar(
                select(func.count(Comment.id)).where(
                    Comment.article_id == article_id,
                    Comment.platform == "naver_news",
                    Comment.body != "",
                )
            )
            or 0
        )


def _update_ref(
    factory: sessionmaker[Session],
    ref_id: int,
    *,
    status: str,
    comment_count: int | None = None,
    error: str | None = None,
) -> None:
    with session_scope(factory) as session:
        row = session.get(ArticlePlatformRef, ref_id)
        if row is None:
            return
        row.status = status
        row.last_error = error
        row.checked_at = datetime.now(UTC)
        if comment_count is not None:
            row.comment_count = max(0, comment_count)


def sync_naver_comments(
    factory: sessionmaker[Session],
    settings: Settings,
    *,
    force: bool = False,
    progress: ProgressCallback | None = None,
    client: NaverCommentClient | None = None,
    category: str | None = None,
    refresh_existing: bool = False,
    published_after: datetime | None = None,
) -> dict[str, Any]:
    """Preflight counts, then import comments only for articles that meet the gate."""
    require_live_data(settings)
    if settings.rights_profile == "licensed":
        return {
            "status": "skipped", "reason": "licensed 모드에서 NAVER 댓글 어댑터를 사용하지 않습니다.",
            "checked": 0, "eligible": 0, "inserted": 0, "errors": [],
        }
    if not settings.auto_collect_naver_comments and not force:
        return {
            "status": "skipped",
            "reason": "AUTO_COLLECT_NAVER_COMMENTS=false",
            "checked": 0,
            "eligible": 0,
            "inserted": 0,
            "errors": [],
        }
    refs = _candidate_refs(factory, settings, force=force, category=category,
                           refresh_existing=refresh_existing, published_after=published_after)
    adapter = client or NaverCommentClient(settings)
    inserted = 0
    updated = 0
    eligible = 0
    errors: list[dict[str, Any]] = []
    emit(progress, "naver_comments_start", total=len(refs))

    for index, ref in enumerate(refs, start=1):
        total_count = 0
        article_inserted = 0
        article_updated = 0
        try:
            preflight = adapter.fetch_page(ref, page=1, page_size=1)
            total_count = preflight.total_count
            _update_ref(
                factory,
                ref.ref_id,
                status="checked",
                comment_count=total_count,
            )
            if total_count >= settings.min_comments_per_article:
                eligible += 1
                target = min(
                    total_count,
                    max(
                        settings.min_comments_per_article,
                        settings.naver_comment_max_per_article,
                    ),
                )
                stored = _stored_comment_count(factory, ref.article_id)
                if stored < target or refresh_existing:
                    collected: list[CommentImportItem] = []
                    page_size = settings.naver_comment_page_size
                    total_pages = (target + page_size - 1) // page_size
                    for page_number in range(1, total_pages + 1):
                        page = adapter.fetch_page(
                            ref,
                            page=page_number,
                            page_size=min(page_size, target - len(collected)),
                            **({"sort": "new"} if refresh_existing else {}),
                        )
                        collected.extend(page.comments)
                        if len(collected) >= target or not page.comments:
                            break
                    imported = import_comments(factory, ref.article_id, collected[:target],
                                               refresh_existing=refresh_existing)
                    article_inserted = imported.inserted
                    inserted += article_inserted
                    article_updated = imported.updated
                    updated += article_updated
        except Exception as exc:  # noqa: BLE001 - one article must not abort the full pipeline
            message = f"{type(exc).__name__}: {exc}"[:1000]
            _update_ref(factory, ref.ref_id, status="failed", error=message)
            errors.append({"article_id": ref.article_id, "error": message})
        emit(
            progress,
            "naver_comments_progress",
            index=index,
            total=len(refs),
            article_id=ref.article_id,
            comment_count=total_count,
            eligible=total_count >= settings.min_comments_per_article,
            inserted=article_inserted,
            updated=article_updated,
            errors=len(errors),
        )

    status = "completed_with_errors" if errors else "completed"
    emit(
        progress,
        "naver_comments_done",
        status=status,
        checked=len(refs),
        eligible=eligible,
        inserted=inserted,
        updated=updated,
        errors=len(errors),
    )
    return {
        "status": status,
        "checked": len(refs),
        "eligible": eligible,
        "inserted": inserted,
        "updated": updated,
        "errors": errors,
    }
