from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .analysis_reuse import load_reuse, reuse_key, store_reuse
from .analysis_schemas import (
    ArticleFramingOutput,
    ArticleInputCoverage,
    Citation,
    CommentBatchAnalysisOutput,
    CommentStanceResult,
    TopicAnalysisOutput,
    TopicFramingOutput,
    TopicOpinionBundle,
)
from .analysis_service import ArticleAnalysisWorkflow, EvidenceValidationError
from .batch_stages import defer_stage, stage_budget_exhausted
from .briefing import make_list_brief
from .config import ONGOING_ISSUE_CATEGORIES, Settings
from .db import session_scope
from .eligibility import (
    prioritized_topic_articles,
    prioritized_topic_comments,
    stratified_topic_comments,
    topic_input_hashes,
)
from .evidence import (
    EvidenceParagraph,
    framing_evidence_ids,
    inline_evidence_ids,
    paragraphize,
    qualify,
    repair_uniquely_mistyped_qualified_evidence,
    topic_framing_evidence_ids,
)
from .gpt_client import StructuredGPT, StructuredResponseError
from .llm_state import BatchPending
from .models import (
    Article,
    ArticleFramingRecord,
    Comment,
    CommentAnalysisRecord,
    Topic,
    TopicOpinionRecord,
)
from .opinion_aggregation import aggregate_comment_keywords
from .progress import ProgressCallback, emit
from .prompts import (
    ARTICLE_FRAMING_SYSTEM_PROMPT,
    COMMENT_STANCE_SYSTEM_PROMPT,
    TOPIC_FRAMING_SYSTEM_PROMPT,
)
from .rights import require_comment_rights, require_live_data


def _json(value: Any) -> str:
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _qualify_payload(value: Any, article_id: int) -> Any:
    if isinstance(value, list):
        return [_qualify_payload(item, article_id) for item in value]
    if isinstance(value, dict):
        converted = {key: _qualify_payload(item, article_id) for key, item in value.items()}
        if "evidence_ids" in converted:
            converted["evidence_ids"] = [
                qualify(article_id, item) for item in converted["evidence_ids"]
            ]
        return converted
    return value


def _sanitize_topic_framing(
    output: TopicFramingOutput,
    *,
    valid_ids: set[str],
    valid_article_ids: set[int],
) -> TopicFramingOutput:
    """Drop hallucinated references while preserving only source-backed items."""
    payload = output.model_dump(mode="json")
    changed = False

    def valid_evidence(values: list[str]) -> list[str]:
        nonlocal changed
        kept = list(dict.fromkeys(item for item in values if item in valid_ids))
        changed = changed or kept != values
        return kept

    axes: list[dict[str, Any]] = []
    for item in payload["issue_axes"]:
        evidence_ids = valid_evidence(item["evidence_ids"])
        if not evidence_ids:
            changed = True
            continue
        axes.append({**item, "evidence_ids": evidence_ids})
    payload["issue_axes"] = axes

    # Omit an editorial with invented references rather than retaining its
    # unsupported prose with a shortened reference list.
    if payload.get("reader_briefing") and set(payload["reader_briefing"]["evidence_ids"]) - valid_ids:
        payload["reader_briefing"] = None
        changed = True

    for key in ("progressive_claims", "conservative_claims", "neutral_claims", "unmapped_claims"):
        claims: list[dict[str, Any]] = []
        for item in payload[key]:
            evidence_ids = valid_evidence(item["evidence_ids"])
            supported_article_ids = list(
                dict.fromkeys(
                    int(evidence_id.split(":", 1)[0][1:])
                    for evidence_id in evidence_ids
                    if evidence_id.startswith("A")
                )
            )
            supported_article_ids = [
                article_id
                for article_id in supported_article_ids
                if article_id in valid_article_ids
            ]
            if not evidence_ids or not supported_article_ids:
                changed = True
                continue
            if item["article_ids"] != supported_article_ids:
                changed = True
            claims.append(
                {
                    **item,
                    "article_ids": supported_article_ids,
                    "evidence_ids": evidence_ids,
                }
            )
        payload[key] = claims

    if changed:
        payload["limitations"] = list(payload["limitations"]) + [
            "모델이 입력에 없는 기사·근거 ID를 반환해 해당 축 또는 주장을 결과에서 제외했습니다."
        ]
    return TopicFramingOutput.model_validate(payload)


@dataclass(slots=True)
class FramingWork:
    article: Article
    evidence: list[EvidenceParagraph]
    output: ArticleFramingOutput
    record_id: int


@dataclass(slots=True)
class CommentWork:
    comment: Comment
    output: CommentStanceResult
    record_id: int


@dataclass(frozen=True, slots=True)
class PersistedTopicOpinion:
    """An opinion bundle together with the exact row and inputs that produced it."""

    bundle: TopicOpinionBundle
    record_id: int
    article_set_hash: str
    comment_set_hash: str


class OpinionAnalysisWorkflow:
    def __init__(
        self,
        settings: Settings,
        factory: sessionmaker[Session],
        gpt: StructuredGPT,
        progress: ProgressCallback | None = None,
        research_mode: bool = False,
        publishing_mode: bool = False,
    ):
        self.settings = settings
        self.factory = factory
        self.gpt = gpt
        self.progress = progress
        self.research_mode = research_mode
        self.publishing_mode = publishing_mode

    def _reuse_parse(self, *, stage, model, system_prompt, user_input, schema, force=False):
        payload = json.loads(user_input)
        # Topic IDs identify a run, not the semantic input to a classifier.
        if isinstance(payload.get("topic"), dict):
            payload["topic"].pop("id", None)
        key = reuse_key(stage, self.settings, self.gpt, model,
                        self.settings.opinion_prompt_version, system_prompt, payload, schema)
        saved = None if force else load_reuse(self.factory, key, stage=stage)
        from .usage_audit import ContextualGPT
        article_id = (payload.get('article') or {}).get('id')
        gpt = ContextualGPT(self.gpt, article_id=article_id, workflow=stage) if article_id else self.gpt
        output = (schema.model_validate(saved) if saved is not None else gpt.parse(
            model=model, system_prompt=system_prompt, user_input=_json(payload), schema=schema))
        return output, key

    def _load(self, topic_id: int) -> tuple[Topic, list[Article], list[Comment]]:
        from .frozen_inputs import active
        frozen = active(topic_id)
        if frozen is not None and self.publishing_mode and not self.research_mode:
            return frozen
        with session_scope(self.factory) as session:
            topic = session.get(Topic, topic_id)
            if topic is None:
                raise ValueError(f"topic_id={topic_id}를 찾을 수 없습니다.")
            articles = prioritized_topic_articles(
                session,
                topic_id,
                self.settings.analysis_max_articles,
            )
            article_ids = [article.id for article in articles]
            if self.research_mode:
                comments = stratified_topic_comments(
                    session,
                    topic_id,
                    article_ids,
                    self.settings.max_comments_sent_to_gpt_per_topic,
                    engagement_fraction=self.settings.research_comment_engagement_fraction,
                )
            else:
                comments = prioritized_topic_comments(
                    session,
                    article_ids,
                    self.settings.max_comments_sent_to_gpt_per_topic,
                    include_recent=topic.category in ONGOING_ISSUE_CATEGORIES,
                )
                if self.publishing_mode:
                    from .operations_policy import sample
                    sampled = sample(session, self.settings, topic_id, article_ids)
                    if sampled is not None:
                        comments = sampled
        return topic, articles, comments

    def _hashes(self, articles: list[Article], comments: list[Comment]) -> tuple[str, str]:
        return topic_input_hashes(articles, comments)

    def _cached_bundle(
        self, topic_id: int, article_hash: str, comment_hash: str
    ) -> TopicOpinionRecord | None:
        with session_scope(self.factory) as session:
            return session.scalar(
                select(TopicOpinionRecord).where(
                    TopicOpinionRecord.topic_id == topic_id,
                    TopicOpinionRecord.article_set_hash == article_hash,
                    TopicOpinionRecord.comment_set_hash == comment_hash,
                    TopicOpinionRecord.model == self.settings.openai_synthesis_model,
                    TopicOpinionRecord.prompt_version == self.settings.opinion_prompt_version,
                )
            )

    def _cached_framing(self, topic_id: int, article: Article) -> ArticleFramingRecord | None:
        with session_scope(self.factory) as session:
            return session.scalar(
                select(ArticleFramingRecord).where(
                    ArticleFramingRecord.topic_id == topic_id,
                    ArticleFramingRecord.article_id == article.id,
                    ArticleFramingRecord.content_hash == article.content_hash,
                    ArticleFramingRecord.model == self.settings.openai_stance_model,
                    ArticleFramingRecord.prompt_version == self.settings.opinion_prompt_version,
                )
            )

    def _analyze_article(
        self,
        topic: Topic,
        neutral_topic: TopicAnalysisOutput,
        article: Article,
        force: bool,
    ) -> FramingWork:
        evidence = paragraphize(article, max_chars=self.settings.max_article_chars)
        cached = self._cached_framing(topic.id, article)
        user_input = _json(
            {
                "topic": {
                    "id": topic.id,
                    "label": topic.label,
                    "category": topic.category,
                    "neutral_brief": neutral_topic.brief.statement,
                    "disputed_points": [item.statement for item in neutral_topic.disputed_points],
                },
                "article": {
                    "id": article.id,
                    "publisher": article.publisher,
                    "title": article.title,
                    "url": article.url,
                    "evidence_origin": "body" if article.body.strip() else ("summary" if article.summary.strip() else "title"),
                    "available_characters": sum(len(item.text) for item in evidence),
                    "evidence": [
                        {"evidence_id": item.evidence_id, "text": item.text} for item in evidence
                    ],
                },
            }
        )
        valid_ids = {item.evidence_id for item in evidence}
        extra = ""
        for _ in range(2):
            output, reuse = self._reuse_parse(
                stage="article_framing", force=force,
                model=self.settings.openai_stance_model,
                system_prompt=ARTICLE_FRAMING_SYSTEM_PROMPT + extra,
                user_input=user_input,
                schema=ArticleFramingOutput,
            )
            invalid = framing_evidence_ids(output) - valid_ids
            if not invalid:
                break
            extra = f"\n허용된 evidence_id만 사용하라: {', '.join(sorted(valid_ids))}"
        else:
            raise EvidenceValidationError(
                f"article_id={article.id} 프레임 분석의 잘못된 evidence ID: {sorted(invalid)}"
            )
        store_reuse(self.factory, reuse, "article_framing", output.model_dump(mode="json"))
        with session_scope(self.factory) as session:
            record = (
                session.get(ArticleFramingRecord, cached.id)
                if cached
                else ArticleFramingRecord(
                    topic_id=topic.id,
                    article_id=article.id,
                    content_hash=article.content_hash,
                    model=self.settings.openai_stance_model,
                    prompt_version=self.settings.opinion_prompt_version,
                    result_json="",
                )
            )
            record.result_json = output.model_dump_json()
            session.add(record)
            session.flush()
            record_id = record.id
        return FramingWork(article, evidence, output, record_id)

    def _synthesize_topic(
        self,
        topic: Topic,
        neutral_topic: TopicAnalysisOutput,
        works: list[FramingWork],
        *, force: bool = False,
    ) -> TopicFramingOutput:
        input_rows = [
            {
                "article_id": work.article.id,
                "publisher": work.article.publisher,
                "title": work.article.title,
                "evidence_origin": "body" if work.article.body.strip() else ("summary" if work.article.summary.strip() else "title"),
                "evidence": [{"evidence_id": qualify(work.article.id, item.evidence_id),
                              "text": item.text} for item in work.evidence],
                "framing": _qualify_payload(work.output.model_dump(mode="json"), work.article.id),
            }
            for work in works
        ]
        valid_ids = {
            qualify(work.article.id, evidence.evidence_id)
            for work in works
            for evidence in work.evidence
        }
        valid_article_ids = {work.article.id for work in works}
        allowed_article_ids = sorted(valid_article_ids)
        allowed_evidence_ids = sorted(valid_ids)
        extra = ""
        for _ in range(2):
            output, reuse = self._reuse_parse(
                stage="topic_framing", force=force,
                model=self.settings.openai_synthesis_model,
                system_prompt=TOPIC_FRAMING_SYSTEM_PROMPT + extra,
                user_input=_json(
                    {
                        "topic": {
                            "id": topic.id,
                            "label": topic.label,
                            "category": topic.category,
                            "neutral_analysis": neutral_topic.model_dump(mode="json"),
                        },
                        "allowed_article_ids": allowed_article_ids,
                        "allowed_evidence_ids": allowed_evidence_ids,
                        "article_framings": input_rows,
                    }
                ),
                schema=TopicFramingOutput,
            )
            output, repaired = repair_uniquely_mistyped_qualified_evidence(output, valid_ids)
            if repaired:
                emit(
                    self.progress,
                    "analysis_detail",
                    topic_id=topic.id,
                    message=(
                        "기사 ID 오타인 근거를 자동 정정했습니다: "
                        + ", ".join(
                            f"{invalid_id} → {valid_id}"
                            for invalid_id, valid_id in repaired.items()
                        )
                    ),
                )
            invalid_evidence = topic_framing_evidence_ids(output) - valid_ids
            invalid_articles = {
                article_id
                for claim in [
                    *output.progressive_claims,
                    *output.conservative_claims,
                    *output.neutral_claims,
                    *output.unmapped_claims,
                ]
                for article_id in claim.article_ids
                if article_id not in valid_article_ids
            }
            if not invalid_evidence and not invalid_articles:
                store_reuse(self.factory, reuse, "topic_framing", output.model_dump(mode="json"))
                return output
            extra = (
                "\n다음 허용 목록의 값만 그대로 사용하라. "
                f"article_id={allowed_article_ids}, evidence_id={allowed_evidence_ids}. "
                "목록에 없는 숫자나 ID를 새로 만들지 마라."
            )

        sanitized = _sanitize_topic_framing(
            output,
            valid_ids=valid_ids,
            valid_article_ids=valid_article_ids,
        )
        emit(
            self.progress,
            "analysis_detail",
            topic_id=topic.id,
            message=(
                "입력에 없는 기사·근거 참조를 제거했습니다: "
                f"evidence={sorted(invalid_evidence)}, articles={sorted(invalid_articles)}"
            ),
        )
        store_reuse(self.factory, reuse, "topic_framing", sanitized.model_dump(mode="json"))
        return sanitized

    def _comment_context(self, topic, framing):
        return {
            "topic": {"label": topic.label, "category": topic.category},
            "article_context": {
                # Keep the value-based explanation; omit citation plumbing unused by this schema.
                name: [{"claim": c.claim, "explanation": c.explanation}
                       for c in getattr(framing, name)]
                for name in ("neutral_claims", "progressive_claims", "conservative_claims")
            },
            "stance_axes": [{k: v for k, v in item.model_dump(mode="json").items()
                             if k != "evidence_ids"} for item in framing.issue_axes],
        }

    def _comment_reuse_key(self, topic, framing, comment):
        return reuse_key("comment_stance", self.settings, self.gpt,
                         self.settings.openai_comment_model, self.settings.comment_prompt_version,
                         COMMENT_STANCE_SYSTEM_PROMPT,
                         {**self._comment_context(topic, framing), "comment": {
                             "comment_id": comment.id, "article_id": comment.article_id,
                             "body": comment.body}}, CommentStanceResult)

    def _cached_comment(self, topic_id: int, comment: Comment) -> CommentAnalysisRecord | None:
        with session_scope(self.factory) as session:
            return session.scalar(
                select(CommentAnalysisRecord).where(
                    CommentAnalysisRecord.topic_id == topic_id,
                    CommentAnalysisRecord.comment_id == comment.id,
                    CommentAnalysisRecord.content_hash == comment.content_hash,
                    CommentAnalysisRecord.model == self.settings.openai_comment_model,
                    CommentAnalysisRecord.prompt_version == self.settings.comment_prompt_version,
                )
            )

    def _analyze_comments(
        self,
        topic: Topic,
        framing: TopicFramingOutput,
        comments: list[Comment],
        force: bool,
        *, exclusions: dict[int, str] | None = None,
    ) -> list[CommentWork]:
        completed: list[CommentWork] = []
        pending: list[Comment] = []
        cached_by_id: dict[int, CommentAnalysisRecord] = {}
        exclusions = {} if exclusions is None else exclusions
        for comment in comments:
            cached = self._cached_comment(topic.id, comment)
            if cached and cached.status == "safety_excluded":
                reason = json.loads(cached.result_json)["reason"]
                if not self.publishing_mode or self.research_mode:
                    raise StructuredResponseError(reason, {"schema": "CommentBatchAnalysisOutput"})
                exclusions[comment.id] = reason
                continue
            key = self._comment_reuse_key(topic, framing, comment)
            saved = None if force else load_reuse(self.factory, key, stage="comment_stance")
            if saved is not None:
                output = CommentStanceResult.model_validate(saved)
                with session_scope(self.factory) as session:
                    record = session.get(CommentAnalysisRecord, cached.id) if cached else CommentAnalysisRecord(
                        topic_id=topic.id, comment_id=comment.id, content_hash=comment.content_hash,
                        model=self.settings.openai_comment_model,
                        prompt_version=self.settings.comment_prompt_version)
                    record.status = "success"
                    record.result_json = output.model_dump_json()
                    session.add(record)
                    session.flush()
                    record_id = record.id
                completed.append(
                    CommentWork(comment, output, record_id)
                )
            else:
                pending.append(comment)
                if cached:
                    cached_by_id[comment.id] = cached

        # Persist each actual API batch independently. A later failed batch must
        # not discard a successful half of a larger logical batch.
        batch_size = max(1, min(self.settings.comment_batch_size,
                                self.settings.openai_comment_request_batch_size))
        total_batches = (len(pending) + batch_size - 1) // batch_size
        waiting_batches = []
        completed_batches = 0
        excluded_batches = 0
        for offset in range(0, len(pending), batch_size):
            if stage_budget_exhausted(self.gpt, waiting_batches):
                break
            batch = pending[offset : offset + batch_size]
            batch_number = offset // batch_size + 1
            emit(
                self.progress,
                "analysis_detail",
                topic_id=topic.id,
                message=(
                    f"댓글 관점 분석 배치 {batch_number}/{total_batches} ({len(batch)}개 댓글)"
                ),
            )
            expected = {comment.id for comment in batch}
            try:
                output = self._parse_comment_batch(topic, framing, batch)
            except BatchPending as exc:
                waiting_batches.append(exc)
                from .completion_policy import enabled
                if enabled(self.settings) and self.publishing_mode and not self.research_mode:
                    break
                continue
            except StructuredResponseError as exc:
                if (not self.publishing_mode or self.research_mode
                        or exc.reason not in {"refusal", "content_filter", "policy_blocked"}):
                    raise
                # Stop this topic's remaining calls at the safety boundary. Do
                # not split, change models, or resend the denied batch/context.
                remaining = pending[offset:]
                excluded_batches = total_batches-batch_number+1
                with session_scope(self.factory) as session:
                    for comment in remaining:
                        reason = (exc.reason if comment.id in expected
                                  else "not_attempted_after_safety_stop")
                        cached = cached_by_id.get(comment.id)
                        if cached and cached.status == "success":
                            # A forced recheck must never overwrite a previous
                            # successful classification with an exclusion.
                            exclusions[comment.id] = reason
                            continue
                        record = (session.get(CommentAnalysisRecord, cached.id) if cached else
                                  CommentAnalysisRecord(topic_id=topic.id, comment_id=comment.id,
                                    content_hash=comment.content_hash,
                                    model=self.settings.openai_comment_model,
                                    prompt_version=self.settings.comment_prompt_version))
                        record.status = "safety_excluded"
                        record.result_json = _json({"reason": reason})
                        session.add(record)
                        exclusions[comment.id] = reason
                emit(self.progress, "analysis_detail", topic_id=topic.id,
                     message=f"댓글 안전 중단: {exc.reason}, 분석 제외 {len(remaining)}개; 완료된 결과 보존")
                break

            by_id = {comment.id: comment for comment in batch}
            for result in output.results:
                store_reuse(self.factory, self._comment_reuse_key(topic, framing, by_id[result.comment_id]),
                            "comment_stance", result.model_dump(mode="json"))
            with session_scope(self.factory) as session:
                for result in output.results:
                    comment = by_id[result.comment_id]
                    cached = cached_by_id.get(comment.id)
                    record = (
                        session.get(CommentAnalysisRecord, cached.id)
                        if cached
                        else CommentAnalysisRecord(
                            topic_id=topic.id,
                            comment_id=comment.id,
                            content_hash=comment.content_hash,
                            model=self.settings.openai_comment_model,
                            prompt_version=self.settings.comment_prompt_version,
                            result_json="",
                        )
                    )
                    record.status = "success"
                    record.result_json = result.model_dump_json()
                    session.add(record)
                    session.flush()
                    completed.append(CommentWork(comment, result, record.id))
            completed_batches += 1
        from .completion_policy import enabled
        if enabled(self.settings) and self.publishing_mode and not self.research_mode:
            from .llm_state import RouterState
            RouterState(self.settings).event('comment_checkpoint_v32',
                key=waiting_batches[0].key if waiting_batches else None,
                topic_id=topic.id, total=len(comments), completed=len(completed),
                excluded=len(exclusions), waiting=max(0, len(comments)-len(completed)-len(exclusions)))
            from .llm_state import current_context
            from .operations_policy import current
            context=current_context()
            if current(self.settings) and context.get('input_hash') and context.get('job_id'):
                RouterState(self.settings).set('operations_progress_v38:'+context['input_hash'],
                    {'job_id':context['job_id'],'topic_id':topic.id,
                     'remaining':max(0,len(comments)-len(completed)-len(exclusions))})
        defer_stage(self.settings, waiting_batches, stage='comment_analysis', topic_id=topic.id,
                    total=total_batches, completed=completed_batches, excluded=excluded_batches,
                    progress=self.progress)
        completed.sort(key=lambda item: item.comment.id)
        return completed

    def _parse_comment_batch(self, topic: Topic, framing: TopicFramingOutput,
                             batch: list[Comment]) -> CommentBatchAnalysisOutput:
        expected = {comment.id for comment in batch}
        extra = ""
        for _ in range(2):
            output = self.gpt.parse(
                model=self.settings.openai_comment_model,
                system_prompt=COMMENT_STANCE_SYSTEM_PROMPT + extra,
                user_input=_json(
                    {
                        **self._comment_context(topic, framing),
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
                schema=CommentBatchAnalysisOutput,
            )
            returned = [item.comment_id for item in output.results]
            if set(returned) == expected and len(returned) == len(expected):
                return output
            extra = f"\n다음 comment_id를 정확히 한 번씩 모두 반환하라: {sorted(expected)}"
        raise ValueError(f"댓글 분석 결과의 ID가 입력과 일치하지 않습니다: {sorted(expected)}")

    def _citations(self, works: list[FramingWork], output: TopicFramingOutput) -> list[Citation]:
        used = topic_framing_evidence_ids(output) | inline_evidence_ids(output.comparison_summary)
        citations = []
        for work in works:
            for evidence in work.evidence:
                evidence_id = qualify(work.article.id, evidence.evidence_id)
                if evidence_id in used:
                    citations.append(
                        Citation(
                            evidence_id=evidence_id,
                            article_id=work.article.id,
                            publisher=work.article.publisher,
                            title=work.article.title,
                            url=work.article.url,
                        )
                    )
        return citations

    def analyze_topic_with_record(
        self,
        topic_id: int,
        force: bool = False,
        *, refresh_framing: bool = False,
    ) -> PersistedTopicOpinion:
        from .usage_audit import ContextualGPT
        self.gpt = ContextualGPT(self.gpt, topic_id=topic_id, workflow="opinion",
                                workload="research" if self.research_mode else "operations")
        require_live_data(self.settings)
        topic, articles, comments = self._load(topic_id)
        if comments:
            require_comment_rights(self.settings)
            if self.settings.rights_profile == "licensed" and any(
                comment.platform.lower().startswith("naver") for comment in comments
            ):
                raise ValueError("기존 NAVER 댓글이 포함된 이슈는 AI 분석에서 제외합니다.")
        if not articles:
            raise ValueError(f"topic_id={topic_id}에 연결된 기사가 없습니다.")
        article_hash, comment_hash = self._hashes(articles, comments)
        cached = self._cached_bundle(topic_id, article_hash, comment_hash)
        # An excluded publishing result has no comment analysis. Other workflows
        # must complete that stage even when their input has the same hash.
        cached_bundle = TopicOpinionBundle.model_validate_json(cached.result_json) if cached else None
        cache_allowed = (self.publishing_mode and not self.research_mode) or (
            cached is not None and cached.status != "excluded"
            and not cached_bundle.comment_exclusion_counts)
        if cached and not force and not refresh_framing and cache_allowed:
            emit(
                self.progress,
                "analysis_detail",
                topic_id=topic_id,
                message="완성된 이슈 분석 캐시 재사용",
            )
            return PersistedTopicOpinion(
                bundle=cached_bundle,
                record_id=cached.id,
                article_set_hash=article_hash,
                comment_set_hash=comment_hash,
            )

        # Historical results remain readable. Re-analysis needs fresh input;
        # a title-only new candidate is still permitted by the old workflow.
        if any(not comment.body.strip() for comment in comments):
            raise ValueError(f"topic_id={topic_id}: 댓글 원문 캐시가 만료됐습니다. 다시 수집하세요.")
        if any(
            not article.body.strip()
            and not article.summary.strip()
            and (datetime.now(UTC) - article.collected_at.replace(tzinfo=UTC)).total_seconds()
            > self.settings.source_cache_retention_hours * 3600
            for article in articles
        ):
            raise ValueError(f"topic_id={topic_id}: 기사 원문 캐시가 만료됐습니다. 다시 수집하세요.")

        emit(
            self.progress,
            "analysis_detail",
            topic_id=topic_id,
            message=f"분석 입력: 기사 {len(articles)}개 (본문 {sum(bool(a.body.strip()) for a in articles)}개), 댓글 {len(comments)}개",
        )
        neutral = ArticleAnalysisWorkflow(
            self.settings,
            self.factory,
            self.gpt,
            progress=self.progress,
        ).analyze_topic(topic_id, force=force)
        framing_works: list[FramingWork] = []
        pending_framing = []
        for index, article in enumerate(articles, start=1):
            if stage_budget_exhausted(self.gpt, pending_framing):
                break
            emit(
                self.progress,
                "analysis_detail",
                topic_id=topic_id,
                message=f"진보·보수 프레임 판정 {index}/{len(articles)}: article_id={article.id}",
            )
            try:
                framing_works.append(self._analyze_article(topic, neutral.analysis, article, force or refresh_framing))
            except BatchPending as exc:
                pending_framing.append(exc)
        defer_stage(self.settings, pending_framing, stage='article_framing', topic_id=topic_id,
                    total=len(articles), completed=len(framing_works), progress=self.progress)
        emit(
            self.progress,
            "analysis_detail",
            topic_id=topic_id,
            message="진보·보수 주장 종합",
        )
        topic_framing = self._synthesize_topic(topic, neutral.analysis, framing_works,
                                             force=force or refresh_framing)
        skip_comments = (
            self.publishing_mode
            and (not topic_framing.issue_assessment.newsworthy
                 or (self.settings.require_both_perspectives
                     and not (topic_framing.progressive_claims and topic_framing.conservative_claims)))
        )
        if skip_comments:
            emit(
                self.progress,
                "analysis_detail",
                topic_id=topic_id,
                message=("게시 요건 미충족: 이슈 가치가 낮아 댓글 분석 생략"
                         if not topic_framing.issue_assessment.newsworthy else
                         "게시 요건 미충족: 양측 주장 필수 설정에 따라 댓글 분석 생략"),
            )
        exclusions: dict[int, str] = {}
        checkpoint = getattr(self, 'article_checkpoint', None)
        from .operations_policy import current as operations_policy
        if checkpoint and operations_policy(self.settings) and not skip_comments and comments:
            checkpoint(TopicOpinionBundle(topic_id=topic_id,framing=topic_framing,
                list_brief=make_list_brief(topic_framing, []),
                article_framing_ids=[work.record_id for work in framing_works],
                article_input_coverage=[ArticleInputCoverage(article_id=work.article.id,
                    evidence_origin='body' if work.article.body.strip() else ('summary' if work.article.summary.strip() else 'title'),
                    characters=sum(len(e.text) for e in work.evidence)) for work in framing_works],
                orientation_counts=dict(Counter(work.output.orientation for work in framing_works)),
                comment_orientation_counts={},comment_analysis_count=0,
                keyword_validation='source_verified',keyword_impacts=[],keyword_relations=[],
                citations=self._citations(framing_works,topic_framing),
                warnings=['기사 분석은 완료되었습니다. 댓글 반응은 분석 중이며 아직 집계하지 않았습니다.']))
        comment_works = (
            [] if skip_comments else self._analyze_comments(topic, topic_framing, comments, force,
                                                           exclusions=exclusions)
        )
        keyword_impacts, keyword_relations = aggregate_comment_keywords(
            [(work.comment, work.output) for work in comment_works],
            relevance_threshold=self.settings.comment_relevance_threshold,
        )

        warnings: list[str] = []
        if self.publishing_mode and not self.research_mode and operations_policy(self.settings):
            from .llm_state import RouterState, current_context
            from .operations_policy import request_policy
            if request_policy(self.settings, RouterState(self.settings), current_context()):
                warnings.append(f'운영 표본 {len(comments)}개를 선정해 {len(comment_works)}개를 분석했습니다. '
                    '기사별로 나누어 인기 댓글과 일반 댓글을 섞었으며 전체 댓글이나 전체 여론을 대표하지 않습니다.')
        if exclusions:
            warnings.append(f"댓글 안전 중단으로 선택된 {len(comments)}개 중 {len(exclusions)}개를 분석에서 제외했습니다. "
                            f"완료된 {len(comment_works)}개만 집계하며, 제외는 판단 유보·중립이 아닙니다. "
                            "댓글 비율과 키워드는 일부 입력에 대한 결과입니다.")
        if skip_comments:
            warnings.append("게시 요건을 충족하지 않아 댓글 관점 분석을 생략했습니다.")
        if any(not article.body.strip() for article in articles):
            warnings.append(
                "일부 기사는 본문 없이 제목·요약만 분석되어 성향 신뢰도가 낮을 수 있습니다."
            )
        if not comments:
            warnings.append("수집된 댓글이 없어 댓글 관점과 키워드 결과가 비어 있습니다.")
        bundle = TopicOpinionBundle(
            topic_id=topic_id,
            framing=topic_framing,
            list_brief=make_list_brief(topic_framing, [(w.comment, w.output) for w in comment_works]),
            comment_exclusion_counts=dict(Counter(exclusions.values())),
            article_framing_ids=[work.record_id for work in framing_works],
            article_input_coverage=[ArticleInputCoverage(
                article_id=work.article.id,
                evidence_origin="body" if work.article.body.strip() else ("summary" if work.article.summary.strip() else "title"),
                characters=sum(len(item.text) for item in work.evidence),
            ) for work in framing_works],
            orientation_counts=dict(Counter(work.output.orientation for work in framing_works)),
            comment_orientation_counts=dict(
                Counter(work.output.orientation for work in comment_works)
            ),
            comment_analysis_count=len(comment_works),
            keyword_validation="source_verified",
            keyword_impacts=keyword_impacts,
            keyword_relations=keyword_relations,
            citations=self._citations(framing_works, topic_framing),
            warnings=warnings,
        )
        if exclusions:
            bundle.list_brief += (" 댓글 반응은 일부 입력만 분석한 결과입니다." if comment_works
                                  else " 댓글 관점 분석은 안전 사유로 완료하지 못했습니다.")
        with session_scope(self.factory) as session:
            record = (
                session.get(TopicOpinionRecord, cached.id)
                if cached
                else TopicOpinionRecord(
                    topic_id=topic_id,
                    article_set_hash=article_hash,
                    comment_set_hash=comment_hash,
                    model=self.settings.openai_synthesis_model,
                    prompt_version=self.settings.opinion_prompt_version,
                    result_json="",
                )
            )
            record.result_json = bundle.model_dump_json()
            record.status = "excluded" if skip_comments else ("review" if warnings else "success")
            session.add(record)
            session.flush()
            record_id = record.id
        return PersistedTopicOpinion(
            bundle=bundle,
            record_id=record_id,
            article_set_hash=article_hash,
            comment_set_hash=comment_hash,
        )

    def analyze_topic(self, topic_id: int, force: bool = False) -> TopicOpinionBundle:
        return self.analyze_topic_with_record(topic_id, force=force).bundle
