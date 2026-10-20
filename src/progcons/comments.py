from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .comment_schemas import CommentImportItem, CommentImportResult
from .config import Settings
from .db import session_scope
from .models import Article, Comment
from .normalizer import clean_text
from .rights import require_comment_rights

COMMENT_FILE_PATTERN = re.compile(r"^(?:article[-_])?(\d+)$", re.IGNORECASE)


def load_comment_items(path: Path) -> list[CommentImportItem]:
    text = path.read_text(encoding="utf-8-sig").strip()
    if path.suffix.lower() == ".jsonl":
        payload = [json.loads(line) for line in text.splitlines() if line.strip()]
    else:
        payload = json.loads(text)
        if isinstance(payload, dict):
            payload = payload.get("comments", [])
    if not isinstance(payload, list):
        raise TypeError("댓글 파일의 최상위 값은 배열이거나 comments 배열을 가진 객체여야 합니다.")
    return [CommentImportItem.model_validate(item) for item in payload]


def _comment_external_id(article_id: int, item: CommentImportItem, body: str) -> str:
    if item.external_id:
        return item.external_id
    posted = item.posted_at.isoformat() if item.posted_at else ""
    return hashlib.sha256(f"{article_id}|{item.platform}|{posted}|{body}".encode()).hexdigest()[:40]


def import_comments(
    factory: sessionmaker[Session], article_id: int, items: list[CommentImportItem],
    *, settings: Settings | None = None, refresh_existing: bool = False,
) -> CommentImportResult:
    if settings is not None:
        require_comment_rights(settings)
        if settings.rights_profile == "licensed" and any(
            item.platform.lower().startswith("naver") for item in items
        ):
            raise ValueError("NAVER 댓글은 이 데이터 입력 경로에서 허가된 자료로 처리하지 않습니다.")
    inserted = 0
    updated = 0
    with session_scope(factory) as session:
        if session.get(Article, article_id) is None:
            raise ValueError(f"article_id={article_id}를 찾을 수 없습니다.")
        for item in items:
            body = clean_text(item.body)
            if not body:
                continue
            external_id = _comment_external_id(article_id, item, body)
            exists = session.scalar(
                select(Comment).where(
                    Comment.platform == item.platform,
                    Comment.external_id == external_id,
                )
            )
            if exists:
                if exists.article_id == article_id and (not exists.body or refresh_existing):
                    changed = exists.body != body or (refresh_existing and (
                        exists.like_count != item.like_count or exists.reply_count != item.reply_count))
                    if changed:
                        exists.body = body
                        exists.content_hash = hashlib.sha256(body.lower().encode()).hexdigest()
                        if refresh_existing:
                            exists.like_count = item.like_count
                            exists.reply_count = item.reply_count
                        exists.collected_at = datetime.now(UTC)
                        updated += 1
                continue
            posted_at = item.posted_at or datetime.now(UTC)
            if posted_at.tzinfo is None:
                posted_at = posted_at.replace(tzinfo=UTC)
            digest = hashlib.sha256(body.lower().encode()).hexdigest()
            session.add(
                Comment(
                    article_id=article_id,
                    platform=item.platform,
                    external_id=external_id,
                    body=body,
                    posted_at=posted_at.astimezone(UTC),
                    like_count=item.like_count,
                    reply_count=item.reply_count,
                    parent_external_id=item.parent_external_id,
                    url=item.url,
                    content_hash=digest,
                )
            )
            session.flush()
            inserted += 1
    return CommentImportResult(
        article_id=article_id,
        received=len(items),
        inserted=inserted,
        updated=updated,
        skipped=len(items) - inserted - updated,
    )


def import_comment_inbox(
    factory: sessionmaker[Session], inbox_dir: Path, *, settings: Settings | None = None
) -> dict[str, object]:
    """Import article-<id>.json/jsonl files; re-reading is safe because rows are deduplicated."""
    if settings is not None:
        require_comment_rights(settings)
    if not inbox_dir.exists():
        return {
            "status": "skipped",
            "reason": f"댓글 inbox가 없습니다: {inbox_dir}",
            "files": [],
            "inserted": 0,
        }

    rows: list[dict[str, object]] = []
    total_inserted = 0
    for path in sorted(
        candidate
        for candidate in inbox_dir.iterdir()
        if candidate.is_file() and candidate.suffix.lower() in {".json", ".jsonl"}
    ):
        match = COMMENT_FILE_PATTERN.fullmatch(path.stem)
        if match is None:
            rows.append(
                {
                    "file": path.name,
                    "status": "skipped",
                    "error": "파일명은 article-<기사ID>.json 또는 .jsonl 형식이어야 합니다.",
                }
            )
            continue
        article_id = int(match.group(1))
        try:
            imported = import_comments(factory, article_id, load_comment_items(path), settings=settings)
            total_inserted += imported.inserted
            rows.append(
                {
                    "file": path.name,
                    "article_id": article_id,
                    "status": "completed",
                    "received": imported.received,
                    "inserted": imported.inserted,
                    "skipped": imported.skipped,
                }
            )
        except Exception as exc:  # noqa: BLE001 - report one bad inbox file without stopping others
            rows.append(
                {
                    "file": path.name,
                    "article_id": article_id,
                    "status": "failed",
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
    failed = any(row["status"] == "failed" for row in rows)
    return {
        "status": "completed_with_errors" if failed else "completed",
        "files": rows,
        "inserted": total_inserted,
    }
