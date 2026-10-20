from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .analysis_reuse import load_reuse, reuse_key, store_reuse
from .analysis_schemas import (
    ArticleAnalysisOutput,
    TopicAnalysisBundle,
    TopicAnalysisOutput,
    VerificationOutput,
)
from .config import Settings
from .db import session_scope
from .eligibility import prioritized_topic_articles
from .evidence import (
    EvidenceParagraph,
    article_evidence_ids,
    paragraphize,
    qualify,
    render_article_input,
    repair_uniquely_mistyped_qualified_evidence,
    topic_evidence_ids,
)
from .gpt_client import StructuredGPT
from .models import (
    Article,
    ArticleAnalysisRecord,
    Topic,
    TopicAnalysisRecord,
)
from .progress import ProgressCallback, emit
from .prompts import ARTICLE_SYSTEM_PROMPT, TOPIC_SYSTEM_PROMPT, VERIFY_SYSTEM_PROMPT
from .rights import require_live_data


class EvidenceValidationError(ValueError):
    pass


@dataclass(slots=True)
class ArticleWork:
    article: Article
    evidence: list[EvidenceParagraph]
    analysis: ArticleAnalysisOutput
    record_id: int


def _json(value: Any) -> str:
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _qualify_evidence(value: Any, article_id: int) -> Any:
    if isinstance(value, list):
        return [_qualify_evidence(item, article_id) for item in value]
    if isinstance(value, dict):
        converted = {key: _qualify_evidence(item, article_id) for key, item in value.items()}
        if "evidence_ids" in converted:
            converted["evidence_ids"] = [
                qualify(article_id, item) for item in converted["evidence_ids"]
            ]
        return converted
    return value


def _topic_statement_rows(output: TopicAnalysisOutput) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = [
        {
            "result_path": "brief",
            "statement": output.brief.statement,
            "evidence_ids": output.brief.evidence_ids,
        }
    ]
    for field_name in ("key_takeaways", "agreed_facts", "disputed_points"):
        for index, item in enumerate(getattr(output, field_name)):
            rows.append(
                {
                    "result_path": f"{field_name}[{index}]",
                    "statement": item.statement,
                    "evidence_ids": item.evidence_ids,
                }
            )
    for index, item in enumerate(output.timeline):
        rows.append(
            {
                "result_path": f"timeline[{index}]",
                "statement": item.event,
                "evidence_ids": item.evidence_ids,
            }
        )
    return rows


class ArticleAnalysisWorkflow:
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

    def _load_topic(self, topic_id: int) -> tuple[Topic, list[Article]]:
        with session_scope(self.factory) as session:
            topic = session.get(Topic, topic_id)
            if topic is None:
                raise ValueError(f"topic_id={topic_id}를 찾을 수 없습니다.")
            articles = prioritized_topic_articles(session, topic_id, self.settings.analysis_max_articles)
            return topic, articles

    def _cached_article(self, article: Article) -> ArticleAnalysisRecord | None:
        with session_scope(self.factory) as session:
            return session.scalar(
                select(ArticleAnalysisRecord).where(
                    ArticleAnalysisRecord.article_id == article.id,
                    ArticleAnalysisRecord.content_hash == article.content_hash,
                    ArticleAnalysisRecord.model == self.settings.openai_extract_model,
                    ArticleAnalysisRecord.prompt_version == self.settings.analysis_prompt_version,
                )
            )

    def _store_article(
        self,
        article: Article,
        evidence: list[EvidenceParagraph],
        output: ArticleAnalysisOutput,
        existing: ArticleAnalysisRecord | None,
    ) -> ArticleAnalysisRecord:
        with session_scope(self.factory) as session:
            if existing is None and session.get_bind().dialect.name in {"sqlite", "postgresql"}:
                # Two category Agents can share an article. Keep the first
                # committed cache result instead of failing its peer's job.
                if session.get_bind().dialect.name == "postgresql":
                    from sqlalchemy.dialects.postgresql import insert
                else:
                    from sqlalchemy.dialects.sqlite import insert
                session.execute(insert(ArticleAnalysisRecord).values(
                    article_id=article.id, content_hash=article.content_hash,
                    model=self.settings.openai_extract_model,
                    prompt_version=self.settings.analysis_prompt_version, status="success",
                    result_json=output.model_dump_json(), evidence_json="[]").on_conflict_do_nothing(
                        index_elements=["article_id", "content_hash", "model", "prompt_version"]))
                return session.scalar(select(ArticleAnalysisRecord).where(
                    ArticleAnalysisRecord.article_id == article.id,
                    ArticleAnalysisRecord.content_hash == article.content_hash,
                    ArticleAnalysisRecord.model == self.settings.openai_extract_model,
                    ArticleAnalysisRecord.prompt_version == self.settings.analysis_prompt_version))
            record = (
                session.get(ArticleAnalysisRecord, existing.id)
                if existing
                else ArticleAnalysisRecord(
                    article_id=article.id,
                    content_hash=article.content_hash,
                    model=self.settings.openai_extract_model,
                    prompt_version=self.settings.analysis_prompt_version,
                    status="success",
                    result_json="",
                    evidence_json="",
                )
            )
            record.result_json = output.model_dump_json()
            # Evidence paragraphs are transient analysis inputs. Do not persist
            # a second copy of article passages in the analysis record.
            record.evidence_json = "[]"
            session.add(record)
            session.flush()
            return record

    def analyze_article(self, article: Article, force: bool = False) -> ArticleWork:
        require_live_data(self.settings)
        evidence = paragraphize(article, max_chars=self.settings.max_article_chars)
        existing = self._cached_article(article)
        if existing and not force:
            return ArticleWork(
                article=article,
                evidence=evidence,
                analysis=ArticleAnalysisOutput.model_validate_json(existing.result_json),
                record_id=existing.id,
            )

        valid_ids = {item.evidence_id for item in evidence}
        extra_instruction = ""
        for attempt in range(2):
            output = self.gpt.parse(
                model=self.settings.openai_extract_model,
                system_prompt=ARTICLE_SYSTEM_PROMPT + extra_instruction,
                user_input=render_article_input(article, evidence),
                schema=ArticleAnalysisOutput,
            )
            invalid = article_evidence_ids(output) - valid_ids
            if not invalid:
                record = self._store_article(article, evidence, output, existing)
                return ArticleWork(article, evidence,
                    ArticleAnalysisOutput.model_validate_json(record.result_json), record.id)
            extra_instruction = (
                "\n이전 결과에 존재하지 않는 evidence_id가 포함됐다. "
                f"허용 ID만 사용하라: {', '.join(sorted(valid_ids))}"
            )
        raise EvidenceValidationError(
            f"article_id={article.id}: 잘못된 evidence ID {sorted(invalid)}"
        )

    def _topic_input(self, topic: Topic, works: list[ArticleWork]) -> str:
        article_rows = []
        for work in works:
            article_rows.append(
                {
                    "article_id": work.article.id,
                    "publisher": work.article.publisher,
                    "title": work.article.title,
                    "published_at": work.article.published_at.isoformat(),
                    "analysis": _qualify_evidence(
                        work.analysis.model_dump(mode="json"), work.article.id
                    ),
                }
            )
        return _json({"topic": {"label": topic.label, "category": topic.category}, "articles": article_rows})

    def _verify(
        self,
        topic_output: TopicAnalysisOutput,
        works: list[ArticleWork],
    ) -> VerificationOutput:
        evidence_map = {
            qualify(work.article.id, item.evidence_id): item.text
            for work in works
            for item in work.evidence
        }
        used_ids = topic_evidence_ids(topic_output)
        invalid = used_ids - evidence_map.keys()
        if invalid:
            raise EvidenceValidationError(
                f"Topic 분석에 잘못된 evidence ID가 있습니다: {sorted(invalid)}"
            )
        verifier_input = {
            "statements": _topic_statement_rows(topic_output),
            "evidence": {key: evidence_map[key] for key in sorted(used_ids)},
        }
        return self.gpt.parse(
            model=self.settings.openai_verify_model,
            system_prompt=VERIFY_SYSTEM_PROMPT,
            user_input=_json(verifier_input),
            schema=VerificationOutput,
        )

    def analyze_topic(
        self, topic_id: int, force: bool = False, verify: bool = True
    ) -> TopicAnalysisBundle:
        from .usage_audit import ContextualGPT
        self.gpt = ContextualGPT(self.gpt, topic_id=topic_id, workflow="neutral_topic")
        require_live_data(self.settings)
        topic, articles = self._load_topic(topic_id)
        if not articles:
            raise ValueError(f"topic_id={topic_id}에 연결된 기사가 없습니다.")
        works: list[ArticleWork] = []
        for index, article in enumerate(articles, start=1):
            emit(
                self.progress,
                "analysis_detail",
                topic_id=topic_id,
                message=f"중립 기사 분석 {index}/{len(articles)}: article_id={article.id}",
            )
            works.append(self.analyze_article(article, force=force))
        article_set_hash = hashlib.sha256(
            "|".join(f"{work.article.id}:{work.article.content_hash}" for work in works).encode()
        ).hexdigest()

        with session_scope(self.factory) as session:
            cached = session.scalar(
                select(TopicAnalysisRecord).where(
                    TopicAnalysisRecord.topic_id == topic_id,
                    TopicAnalysisRecord.article_set_hash == article_set_hash,
                    TopicAnalysisRecord.model == self.settings.openai_synthesis_model,
                    TopicAnalysisRecord.prompt_version == self.settings.analysis_prompt_version,
                )
            )
        if cached and not force:
            emit(
                self.progress,
                "analysis_detail",
                topic_id=topic_id,
                message="중립 이슈 분석 캐시 재사용",
            )
            return TopicAnalysisBundle(
                topic_id=topic_id,
                analysis=TopicAnalysisOutput.model_validate_json(cached.result_json),
                verification=VerificationOutput.model_validate_json(cached.verification_json),
                article_analysis_ids=[work.record_id for work in works],
            )

        input_payload = json.loads(self._topic_input(topic, works))
        reuse = reuse_key("neutral_topic", self.settings, self.gpt,
                          self.settings.openai_synthesis_model, self.settings.analysis_prompt_version,
                          TOPIC_SYSTEM_PROMPT, {"input": input_payload, "verify": verify,
                          "verify_model": self.settings.openai_verify_model,
                          "verify_prompt": VERIFY_SYSTEM_PROMPT,
                          "verify_schema": VerificationOutput.model_json_schema()}, TopicAnalysisOutput)
        saved = None if force else load_reuse(self.factory, reuse, stage="neutral_topic")
        if saved is not None:
            output = TopicAnalysisOutput.model_validate(saved["analysis"])
            verification = VerificationOutput.model_validate(saved["verification"])
            with session_scope(self.factory) as session:
                session.add(TopicAnalysisRecord(topic_id=topic_id, article_set_hash=article_set_hash,
                    model=self.settings.openai_synthesis_model,
                    prompt_version=self.settings.analysis_prompt_version,
                    status="success" if verification.overall_status == "pass" else "review",
                    result_json=output.model_dump_json(), verification_json=verification.model_dump_json()))
            return TopicAnalysisBundle(topic_id=topic_id, analysis=output, verification=verification,
                                      article_analysis_ids=[work.record_id for work in works])

        valid_topic_ids = {
            qualify(work.article.id, item.evidence_id) for work in works for item in work.evidence
        }
        extra_instruction = ""
        emit(
            self.progress,
            "analysis_detail",
            topic_id=topic_id,
            message="중립 이슈 종합 분석",
        )
        for attempt in range(2):
            output = self.gpt.parse(
                model=self.settings.openai_synthesis_model,
                system_prompt=TOPIC_SYSTEM_PROMPT + extra_instruction,
                user_input=self._topic_input(topic, works),
                schema=TopicAnalysisOutput,
            )
            output, repaired = repair_uniquely_mistyped_qualified_evidence(
                output,
                valid_topic_ids,
            )
            if repaired:
                emit(
                    self.progress,
                    "analysis_detail",
                    topic_id=topic_id,
                    message=(
                        "기사 ID 오타인 근거를 자동 정정했습니다: "
                        + ", ".join(
                            f"{invalid_id} → {valid_id}"
                            for invalid_id, valid_id in repaired.items()
                        )
                    ),
                )
            invalid = topic_evidence_ids(output) - valid_topic_ids
            if not invalid:
                break
            extra_instruction = (
                "\n이전 결과에 존재하지 않는 evidence_id가 포함됐다. "
                "입력의 A<article_id>:P### ID만 사용하라."
            )
        else:
            raise EvidenceValidationError(
                f"Topic 분석에 잘못된 evidence ID가 있습니다: {sorted(invalid)}"
            )
        if verify:
            emit(
                self.progress,
                "analysis_detail",
                topic_id=topic_id,
                message="근거 일치 검증",
            )
        verification = (
            self._verify(output, works)
            if verify
            else VerificationOutput(checks=[], unsupported_paths=[], overall_status="review")
        )
        store_reuse(self.factory, reuse, "neutral_topic", {
            "analysis": output.model_dump(mode="json"), "verification": verification.model_dump(mode="json")})
        with session_scope(self.factory) as session:
            record = (
                session.get(TopicAnalysisRecord, cached.id)
                if cached
                else TopicAnalysisRecord(
                    topic_id=topic_id,
                    article_set_hash=article_set_hash,
                    model=self.settings.openai_synthesis_model,
                    prompt_version=self.settings.analysis_prompt_version,
                    status="success",
                    result_json="",
                    verification_json="",
                )
            )
            record.result_json = output.model_dump_json()
            record.verification_json = verification.model_dump_json()
            record.status = "success" if verification.overall_status == "pass" else "review"
            session.add(record)

        return TopicAnalysisBundle(
            topic_id=topic_id,
            analysis=output,
            verification=verification,
            article_analysis_ids=[work.record_id for work in works],
        )
