from __future__ import annotations

from datetime import datetime

from pydantic import Field

from .analysis_schemas import StrictModel


class CommentImportItem(StrictModel):
    platform: str = Field(min_length=1, max_length=80)
    external_id: str | None = Field(default=None, max_length=200)
    body: str = Field(min_length=1)
    posted_at: datetime | None = None
    like_count: int = Field(default=0, ge=0)
    reply_count: int = Field(default=0, ge=0)
    parent_external_id: str | None = None
    url: str | None = None


class CommentImportRequest(StrictModel):
    comments: list[CommentImportItem] = Field(min_length=1, max_length=10_000)


class CommentImportResult(StrictModel):
    article_id: int
    received: int
    inserted: int
    updated: int = 0
    skipped: int
