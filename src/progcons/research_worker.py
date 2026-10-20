from __future__ import annotations

from sqlalchemy.orm import Session, sessionmaker

from .config import Settings
from .db import advisory_lock
from .gpt_client import OpenAIResponsesGPT, StructuredGPT
from .progress import ProgressCallback
from .research_cohort import analyze_research_topics
from .rights import require_comment_rights


def run_research_worker(
    settings: Settings,
    factory: sessionmaker[Session],
    *,
    gpt: StructuredGPT | None = None,
    limit: int | None = None,
    force: bool = False,
    progress: ProgressCallback | None = None,
) -> dict:
    """Run the bounded research queue independently from public publishing."""
    require_comment_rights(settings)
    with advisory_lock(factory, "progcons-research-worker") as acquired:
        if not acquired:
            return {
                "status": "skipped",
                "reason": "다른 research worker가 이미 실행 중입니다.",
            }
        if gpt is None:
            if not settings.openai_api_key:
                return {"status": "blocked", "reason": "OPENAI_API_KEY가 없습니다."}
            gpt = OpenAIResponsesGPT(settings.openai_api_key, settings=settings)
        result = analyze_research_topics(
            factory,
            settings,
            gpt,
            limit=limit,
            force=force,
            progress=progress,
        )
    return {
        "status": "completed" if not result["failed"] else "completed_with_errors",
        **result,
    }
