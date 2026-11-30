from __future__ import annotations

from datetime import date
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from pydantic import Field
from sqlalchemy import select, text

from . import __version__
from .analysis_schemas import StrictModel
from .analysis_service import ArticleAnalysisWorkflow
from .comment_schemas import CommentImportRequest
from .comments import import_comments
from .config import Settings, ensure_explicit_database
from .db import build_session_factory, session_scope
from .feed_cache import (
    load_framings_cached,
    load_home_cached,
    load_opinion_cached,
    load_page_cached,
    load_topic_cached,
)
from .feed_service import latest_topic_feed
from .gpt_client import OpenAIResponsesGPT
from .models import (
    PublisherProfile,
)
from .opinion_service import OpinionAnalysisWorkflow
from .read_trace import TRACE_HEADER, trace_read
from .rights import RightsConfigurationError, require_comment_rights, require_live_data
from .ui_support import demo_payload
from .write_auth import write_authenticator

settings = Settings()
require_write_access = write_authenticator(settings)
if settings.rights_profile == "research" or (
    settings.rights_profile == "licensed" and settings.rights_dataset_confirmed
):
    ensure_explicit_database(settings)
factory = build_session_factory(settings.database_url, create_schema=False)
app = FastAPI(
    title="Prog & Cons News Opinion API",
    version=__version__,
    docs_url=None,
    redoc_url=None,
    root_path_in_servers=False,
    servers=[{"url": "."}],
)
from .admin import admin_router

app.include_router(admin_router(settings, factory))


@app.get("/docs", include_in_schema=False)
def swagger_docs():
    """Load the schema beside the page, both directly and behind /api/."""
    return get_swagger_ui_html(openapi_url="./openapi.json", title=f"{app.title} - Swagger UI")


@app.get("/redoc", include_in_schema=False)
def redoc_docs():
    return get_redoc_html(openapi_url="./openapi.json", title=f"{app.title} - ReDoc")


def _portfolio_demo() -> bool:
    return settings.rights_profile == "portfolio" or (
        settings.rights_profile == "licensed" and not settings.rights_dataset_confirmed
    )


def _require_live() -> None:
    try:
        require_live_data(settings)
    except RightsConfigurationError as exc:
        raise HTTPException(403, str(exc)) from exc


@app.get("/health", include_in_schema=False)
def health() -> dict:
    """Container/liveness probe that does not depend on external APIs."""
    return {"status": "ok", "version": __version__}


@app.get("/ready", include_in_schema=False)
def ready() -> dict:
    """Readiness probe: the API is ready only when PostgreSQL is reachable."""
    if _portfolio_demo():
        return {"status": "ready", "mode": "synthetic-demo", "version": __version__}
    try:
        with factory() as session:
            session.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(503, "database unavailable") from exc
    return {"status": "ready", "database": "ok", "version": __version__}


class PublisherProfileInput(StrictModel):
    orientation: Literal["progressive", "conservative", "neutral", "mixed", "unclear"]
    confidence: float = Field(ge=0.0, le=1.0)
    basis: str = ""
    reference_url: str | None = None


@app.get("/home")
def get_home(top_limit: int = 5, category_limit: int = 5, ready_only: bool = True,
             briefing_date: date | None = None, request: Request = None) -> dict:
    if not ready_only:
        raise HTTPException(403, "공개 조회 API에서는 게시된 데이터만 조회할 수 있습니다.")
    if _portfolio_demo():
        home = demo_payload()[0]
        return {
            **home,
            "top_issues": home["top_issues"][:top_limit],
            "categories": {
                key: rows[:category_limit] for key, rows in home["categories"].items()
            },
        }
    with trace_read(settings, source="api", transport="service", operation="home",
                    engine=factory.kw["bind"],
                    trace_id=request.headers.get(TRACE_HEADER) if request else None):
        return load_home_cached(factory, settings, top_limit, category_limit,
                                ready_only=ready_only, briefing_date=briefing_date)


@app.get("/topics")
def list_topics(
    category: str | None = None, limit: int = 50, ready_only: bool = True,
    briefing_date: date | None = None,
) -> list[dict]:
    if not ready_only:
        raise HTTPException(403, "공개 조회 API에서는 게시된 데이터만 조회할 수 있습니다.")
    if _portfolio_demo():
        rows = [row for group in demo_payload()[0]["categories"].values() for row in group]
        if category:
            rows = [row for row in rows if row["category"] == category]
        return rows[: max(1, min(limit, 200))]
    if ready_only:
        home = load_home_cached(factory, settings, 5, 100, ready_only=True,
                                briefing_date=briefing_date)
        rows = [row for group in home["all_categories"].values() for row in group]
        if category:
            rows = [row for row in rows if row["category"] == category]
        return sorted(rows, key=lambda row: row["published_at"], reverse=True)[
            : max(1, min(limit, 200))]
    with session_scope(factory) as session:
        rows = latest_topic_feed(session, settings, ready_only=ready_only)
    if category:
        rows = [row for row in rows if row["category"] == category]
    return rows[: max(1, min(limit, 200))]


@app.get("/topics/{topic_id}")
def get_topic(topic_id: int) -> dict:
    if _portfolio_demo():
        detail = demo_payload()[1].get(topic_id)
        if detail is None:
            raise HTTPException(404, "가상 데모 이슈를 찾을 수 없습니다.")
        return detail
    try:
        return load_topic_cached(factory, settings, topic_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.get("/topics/{topic_id}/analysis")
def get_topic_analysis(topic_id: int) -> dict:
    raise HTTPException(404, "원본 분석 레코드 조회 API는 제공하지 않습니다.")


@app.get("/topics/{topic_id}/page")
def get_topic_page(topic_id: int, request: Request = None) -> dict:
    if _portfolio_demo():
        _, details, opinions, _ = demo_payload()
        if topic_id not in details:
            raise HTTPException(404, "가상 데모 이슈를 찾을 수 없습니다.")
        return {"topic": details[topic_id], "opinion": opinions.get(topic_id)}
    try:
        with trace_read(settings, source="api", transport="service", operation="topic_page",
                        engine=factory.kw["bind"],
                        trace_id=request.headers.get(TRACE_HEADER) if request else None):
            return load_page_cached(factory, settings, topic_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.get("/articles/{article_id}/analysis")
def get_article_analysis(article_id: int) -> dict:
    raise HTTPException(404, "원본 분석 레코드 조회 API는 제공하지 않습니다.")


@app.post("/topics/{topic_id}/analysis", dependencies=[Depends(require_write_access)])
def create_topic_analysis(topic_id: int, force: bool = False, verify: bool = True) -> dict:
    _require_live()
    if not settings.openai_api_key:
        raise HTTPException(503, "OPENAI_API_KEY가 설정되지 않았습니다.")
    workflow = ArticleAnalysisWorkflow(
        settings, factory, OpenAIResponsesGPT(settings.openai_api_key, settings=settings)
    )
    try:
        return workflow.analyze_topic(topic_id, force=force, verify=verify).model_dump(mode="json")
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.post("/topics/{topic_id}/opinion-analysis", dependencies=[Depends(require_write_access)])
def create_topic_opinion_analysis(topic_id: int, force: bool = False) -> dict:
    _require_live()
    if not settings.openai_api_key:
        raise HTTPException(503, "OPENAI_API_KEY가 설정되지 않았습니다.")
    workflow = OpinionAnalysisWorkflow(
        settings, factory, OpenAIResponsesGPT(settings.openai_api_key, settings=settings)
    )
    try:
        return workflow.analyze_topic(topic_id, force=force).model_dump(mode="json")
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.get("/topics/{topic_id}/opinion-analysis")
def get_topic_opinion_analysis(topic_id: int) -> dict:
    if _portfolio_demo():
        opinion = demo_payload()[2].get(topic_id)
        if opinion is None:
            raise HTTPException(404, "가상 데모 분석을 찾을 수 없습니다.")
        return opinion
    result = load_opinion_cached(factory, settings, topic_id)
    if result is None:
        raise HTTPException(404, "관점 분석 결과가 없습니다.")
    return result


@app.get("/topics/{topic_id}/article-framings")
def get_topic_article_framings(topic_id: int) -> list[dict]:
    if _portfolio_demo():
        return demo_payload()[3].get(topic_id, [])
    return load_framings_cached(factory, settings, topic_id)


@app.post("/articles/{article_id}/comments/import", dependencies=[Depends(require_write_access)])
def import_article_comments(article_id: int, request: CommentImportRequest) -> dict:
    _require_live()
    try:
        require_comment_rights(settings)
        return import_comments(
            factory, article_id, request.comments, settings=settings
        ).model_dump(mode="json")
    except RightsConfigurationError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.get("/articles/{article_id}/comments")
def get_article_comments(article_id: int, limit: int = 100, offset: int = 0) -> list[dict]:
    raise HTTPException(404, "댓글 원문 조회 API는 제공하지 않습니다.")


@app.put("/publishers/{publisher}", dependencies=[Depends(require_write_access)])
def put_publisher_profile(publisher: str, request: PublisherProfileInput) -> dict:
    _require_live()
    with session_scope(factory) as session:
        profile = session.scalar(
            select(PublisherProfile).where(PublisherProfile.publisher == publisher)
        )
        if profile is None:
            profile = PublisherProfile(publisher=publisher)
        profile.orientation = request.orientation
        profile.confidence = request.confidence
        profile.basis = request.basis
        profile.reference_url = request.reference_url
        session.add(profile)
        session.flush()
        return {
            "publisher": profile.publisher,
            "orientation": profile.orientation,
            "confidence": profile.confidence,
            "basis": profile.basis,
            "reference_url": profile.reference_url,
        }


@app.get("/publishers")
def list_publisher_profiles() -> list[dict]:
    if _portfolio_demo():
        return []
    with session_scope(factory) as session:
        rows = list(session.scalars(select(PublisherProfile).order_by(PublisherProfile.publisher)))
    return [
        {
            "publisher": row.publisher,
            "orientation": row.orientation,
            "confidence": row.confidence,
            "basis": row.basis,
            "reference_url": row.reference_url,
            "updated_at": row.updated_at,
        }
        for row in rows
    ]
