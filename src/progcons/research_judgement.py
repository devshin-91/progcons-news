from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass

from sqlalchemy import desc, select
from sqlalchemy.orm import Session, sessionmaker

from .analysis_schemas import ResearchCommentBatchAnalysisOutput, ResearchCommentStanceResult
from .config import Settings
from .db import session_scope
from .eligibility import prioritized_topic_articles, stratified_topic_comments
from .gpt_client import StructuredGPT
from .models import Comment, CommentAnalysisRecord, Topic
from .progress import ProgressCallback, emit
from .prompts import RESEARCH_COMMENT_JUDGEMENT_SYSTEM_PROMPT
from .rights import require_comment_rights


@dataclass(frozen=True, slots=True)
class ResearchJudgementInput:
    topic: Topic
    article_titles: list[str]
    article_contexts: dict[int, dict[str, object]]
    comments: list[Comment]
    context_hash: str
    input_hash: str


@dataclass(frozen=True, slots=True)
class ResearchJudgementResult:
    topic_id: int
    input_hash: str
    analyzed_comments: int
    cached_comments: int
    api_batches: int


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class ResearchJudgementWorkflow:
    """Comment-only research judge; it deliberately skips all publication analysis."""

    def __init__(
        self,
        settings: Settings,
        factory: sessionmaker[Session],
        gpt: StructuredGPT,
        progress: ProgressCallback | None = None,
    ):
        self.settings = settings
        self.factory = factory
        self.gpt = gpt
        self.progress = progress

    def prepare(self, topic_id: int) -> ResearchJudgementInput:
        require_comment_rights(self.settings)
        from .prompt_review import cache_prompt_version

        if self.settings.research_judge_prompt_version != cache_prompt_version("research-comment-judgement-v2"):
            raise ValueError(
                "연구 재판정에는 RESEARCH_JUDGE_PROMPT_VERSION=research-comment-judgement-v2가 필요합니다."
            )
        with session_scope(self.factory) as session:
            topic = session.get(Topic, topic_id)
            if topic is None:
                raise ValueError(f"topic_id={topic_id}를 찾을 수 없습니다.")
            articles = prioritized_topic_articles(
                session,
                topic_id,
                self.settings.analysis_max_articles,
            )
            # Article drift cannot be judged from a headline alone.
            articles = [
                article for article in articles if article.body.strip() or article.summary.strip()
            ]
            article_ids = [article.id for article in articles]
            comments = stratified_topic_comments(
                session,
                topic_id,
                article_ids,
                self.settings.max_comments_sent_to_gpt_per_topic,
                engagement_fraction=self.settings.research_comment_engagement_fraction,
            )
            context_material = "|".join(
                [
                    self.settings.research_judge_model,
                    self.settings.research_judge_prompt_version,
                    self.settings.research_sampling_version,
                    str(topic.id),
                    topic.category,
                    topic.label,
                    topic.keywords,
                    *(
                        f"{article.id}:{article.content_hash}:{article.title}:"
                        f"{hashlib.sha256((article.body or article.summary or '').encode()).hexdigest()}"
                        for article in articles
                    ),
                ]
            )
            context_hash = hashlib.sha256(context_material.encode()).hexdigest()
            input_material = "|".join(
                [
                    context_hash,
                    *(f"{comment.id}:{comment.content_hash}" for comment in comments),
                ]
            )
            return ResearchJudgementInput(
                topic=topic,
                article_titles=[article.title for article in articles],
                article_contexts={
                    article.id: {
                        "article_id": article.id,
                        "title": article.title,
                        "context_type": (
                            "body_excerpt" if len(article.body.strip()) > 6000 else "body"
                        )
                        if article.body.strip()
                        else "summary",
                        "text": (article.body.strip() or article.summary.strip())[:6000],
                    }
                    for article in articles
                },
                comments=comments,
                context_hash=context_hash,
                input_hash=hashlib.sha256(input_material.encode()).hexdigest(),
            )

    def _cached_results(
        self, session: Session, prepared: ResearchJudgementInput
    ) -> dict[int, CommentAnalysisRecord]:
        comment_ids = [comment.id for comment in prepared.comments]
        if not comment_ids:
            return {}
        rows = list(
            session.scalars(
                select(CommentAnalysisRecord)
                .where(
                    CommentAnalysisRecord.topic_id == prepared.topic.id,
                    CommentAnalysisRecord.comment_id.in_(comment_ids),
                    CommentAnalysisRecord.model == self.settings.research_judge_model,
                    CommentAnalysisRecord.prompt_version
                    == self.settings.research_judge_prompt_version,
                )
                .order_by(CommentAnalysisRecord.comment_id, desc(CommentAnalysisRecord.created_at))
            )
        )
        latest: dict[int, CommentAnalysisRecord] = {}
        for row in rows:
            latest.setdefault(row.comment_id, row)
        return latest

    def analyze(
        self,
        prepared: ResearchJudgementInput,
        *,
        force: bool = False,
    ) -> ResearchJudgementResult:
        from .usage_audit import ContextualGPT
        self.gpt = ContextualGPT(
            self.gpt, topic_id=prepared.topic.id, category=prepared.topic.category,
            workflow="research_judgement", workload="research",
            research_run_id=getattr(self.gpt, "context", {}).get("research_run_id") or uuid.uuid4().hex,
            prompt_version=self.settings.research_judge_prompt_version,
            metric_version=self.settings.research_metric_version,
            sampling_version=self.settings.research_sampling_version,
        )
        require_comment_rights(self.settings)
        with session_scope(self.factory) as session:
            cached_by_id = self._cached_results(session, prepared)
        pending = [
            comment
            for comment in prepared.comments
            if force
            or comment.id not in cached_by_id
            or cached_by_id[comment.id].content_hash != comment.content_hash
            or self._cached_context_hash(cached_by_id[comment.id]) != prepared.context_hash
        ]
        batch_size = self.settings.research_comment_batch_size
        api_batches = 0
        for offset in range(0, len(pending), batch_size):
            batch = pending[offset : offset + batch_size]
            batch_number = offset // batch_size + 1
            total_batches = (len(pending) + batch_size - 1) // batch_size
            emit(
                self.progress,
                "analysis_detail",
                topic_id=prepared.topic.id,
                message=(
                    f"연구 댓글 판정 {batch_number}/{total_batches} "
                    f"({len(batch)}개, 게시용 분석 생략)"
                ),
            )
            expected = {comment.id for comment in batch}
            extra = ""
            for _ in range(2):
                output = self.gpt.parse(
                    model=self.settings.research_judge_model,
                    system_prompt=RESEARCH_COMMENT_JUDGEMENT_SYSTEM_PROMPT + extra,
                    user_input=_json(
                        {
                            "issue": {
                                "topic_id": prepared.topic.id,
                                "label": prepared.topic.label,
                                "category": prepared.topic.category,
                                "keywords": prepared.topic.keywords,
                                "article_titles": prepared.article_titles,
                            },
                            "articles": [
                                prepared.article_contexts[article_id]
                                for article_id in sorted({comment.article_id for comment in batch})
                            ],
                            "comments": [
                                {
                                    "comment_id": comment.id,
                                    "article_id": comment.article_id,
                                    "body": comment.body,
                                }
                                for comment in batch
                            ],
                        }
                    ),
                    schema=ResearchCommentBatchAnalysisOutput,
                )
                api_batches += 1
                returned = [item.comment_id for item in output.results]
                if set(returned) == expected and len(returned) == len(expected):
                    break
                extra = (
                    f"\n다음 comment_id를 정확히 한 번씩 모두 반환하고, "
                    f"각 댓글의 article_relevance를 0~1로 제시하라: {sorted(expected)}"
                )
            else:
                raise ValueError(
                    f"연구 댓글 판정 ID가 입력과 일치하지 않습니다: {sorted(expected)}"
                )
            by_id = {comment.id: comment for comment in batch}
            with session_scope(self.factory) as session:
                for result in output.results:
                    self._store_result(
                        session,
                        prepared.topic.id,
                        by_id[result.comment_id],
                        result,
                        cached_by_id.get(result.comment_id),
                        prepared.context_hash,
                    )

        return ResearchJudgementResult(
            topic_id=prepared.topic.id,
            input_hash=prepared.input_hash,
            analyzed_comments=len(prepared.comments),
            cached_comments=len(prepared.comments) - len(pending),
            api_batches=api_batches,
        )

    def _store_result(
        self,
        session: Session,
        topic_id: int,
        comment: Comment,
        result: ResearchCommentStanceResult,
        cached: CommentAnalysisRecord | None,
        context_hash: str,
    ) -> None:
        record = (
            session.get(CommentAnalysisRecord, cached.id)
            if cached is not None
            else CommentAnalysisRecord(
                topic_id=topic_id,
                comment_id=comment.id,
                content_hash=comment.content_hash,
                model=self.settings.research_judge_model,
                prompt_version=self.settings.research_judge_prompt_version,
                result_json="",
            )
        )
        record.content_hash = comment.content_hash
        payload = result.model_dump(mode="json")
        payload["_research_context_hash"] = context_hash
        record.result_json = _json(payload)
        record.status = "success"
        session.add(record)

    @staticmethod
    def _cached_context_hash(record: CommentAnalysisRecord) -> str | None:
        try:
            payload = json.loads(record.result_json)
        except (TypeError, json.JSONDecodeError):
            return None
        value = payload.get("_research_context_hash")
        return value if isinstance(value, str) else None
