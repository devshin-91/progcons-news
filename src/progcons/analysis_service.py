from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .analysis_reuse import discard_invalid_reuse, load_reuse, reuse_key, store_reuse
from .analysis_schemas import (
    ArticleAnalysisOutput,
    TopicAnalysisBundle,
    TopicAnalysisOutput,
    VerificationOutput,
)
from .batch_stages import defer_stage, stage_budget_exhausted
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
    topic_reference_errors,
)
from .gpt_client import StructuredGPT
from .llm_state import BatchPending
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
        from .frozen_inputs import active
        frozen = active(topic_id)
        if frozen is not None:
            return frozen[0], frozen[1]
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
        from .usage_audit import ContextualGPT
        gpt = ContextualGPT(self.gpt, article_id=article.id, workflow='article_analysis')
        require_live_data(self.settings)
        evidence = paragraphize(article, max_chars=self.settings.max_article_chars)
        valid_ids = {item.evidence_id for item in evidence}
        existing = self._cached_article(article)
        if existing and not force:
            cached_output = ArticleAnalysisOutput.model_validate_json(existing.result_json)
            if not article_evidence_ids(cached_output) - valid_ids:
                return ArticleWork(article, evidence, cached_output, existing.id)
            emit(self.progress, "analysis_detail", article_id=article.id,
                 message="현재 근거와 맞지 않는 기사 분석 캐시를 재생성합니다.")

        extra_instruction = ""
        for attempt in range(2):
            output = gpt.parse(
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
        return _json({"topic": {"label": topic.label, "category": topic.category},
                      "allowed_evidence_ids": sorted(
                          qualify(work.article.id, item.evidence_id)
                          for work in works for item in work.evidence),
                      "reference_rule": "evidence_id는 허용 목록을 그대로 복사하라. "
                          "A는 기사 ID이며 Topic ID가 아니다. 기사·문단 번호를 추측하지 마라.",
                      "articles": article_rows})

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
        invalid, invalid_articles = topic_reference_errors(topic_output, set(evidence_map))
        if invalid or invalid_articles:
            raise EvidenceValidationError(
                f"Topic 분석에 잘못된 evidence ID가 있습니다: {sorted(invalid)}; "
                f"article_id={sorted(invalid_articles)}"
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
        pending = []
        for index, article in enumerate(articles, start=1):
            if stage_budget_exhausted(self.gpt, pending):
                break
            emit(
                self.progress,
                "analysis_detail",
                topic_id=topic_id,
                message=f"중립 기사 분석 {index}/{len(articles)}: article_id={article.id}",
            )
            try:
                works.append(self.analyze_article(article, force=force))
            except BatchPending as exc:
                pending.append(exc)
        defer_stage(self.settings, pending, stage='article_analysis', topic_id=topic_id,
                    total=len(articles), completed=len(works), progress=self.progress)
        article_set_hash = hashlib.sha256(
            "|".join(f"{work.article.id}:{work.article.content_hash}" for work in works).encode()
        ).hexdigest()
        valid_topic_ids = {
            qualify(work.article.id, item.evidence_id) for work in works for item in work.evidence
        }

        with session_scope(self.factory) as session:
            cached = session.scalar(
                select(TopicAnalysisRecord).where(
                    TopicAnalysisRecord.topic_id == topic_id,
                    TopicAnalysisRecord.article_set_hash == article_set_hash,
                    TopicAnalysisRecord.model == self.settings.openai_synthesis_model,
                    TopicAnalysisRecord.prompt_version == self.settings.analysis_prompt_version,
                )
            )
        cached_output = (TopicAnalysisOutput.model_validate_json(cached.result_json)
                         if cached and not force else None)
        if cached_output is not None and not any(topic_reference_errors(cached_output, valid_topic_ids)):
            emit(
                self.progress,
                "analysis_detail",
                topic_id=topic_id,
                message="중립 이슈 분석 캐시 재사용",
            )
            return TopicAnalysisBundle(
                topic_id=topic_id,
                analysis=cached_output,
                verification=VerificationOutput.model_validate_json(cached.verification_json),
                article_analysis_ids=[work.record_id for work in works],
            )
        if cached_output is not None:
            emit(self.progress, "analysis_detail", topic_id=topic_id,
                 message="현재 근거와 맞지 않는 이슈 분석 캐시를 재생성합니다.")

        input_payload = json.loads(self._topic_input(topic, works))
        reuse = reuse_key("neutral_topic", self.settings, self.gpt,
                          self.settings.openai_synthesis_model, self.settings.analysis_prompt_version,
                          TOPIC_SYSTEM_PROMPT, {"input": input_payload, "verify": verify,
                          "verify_model": self.settings.openai_verify_model,
                          "verify_prompt": VERIFY_SYSTEM_PROMPT,
                          "verify_schema": VerificationOutput.model_json_schema()}, TopicAnalysisOutput)
        saved = None if force else load_reuse(self.factory, reuse, stage="neutral_topic")
        if saved is not None and any(topic_reference_errors(
            TopicAnalysisOutput.model_validate(saved["analysis"]), valid_topic_ids,
        )):
            discard_invalid_reuse(self.factory, reuse, saved)
            emit(self.progress, "analysis_detail", topic_id=topic_id,
                 message="현재 근거와 맞지 않는 공용 분석 캐시를 폐기합니다.")
            saved = None
        if saved is not None:
            output = TopicAnalysisOutput.model_validate(saved["analysis"])
            verification = VerificationOutput.model_validate(saved["verification"])
            with session_scope(self.factory) as session:
                record = session.get(TopicAnalysisRecord, cached.id) if cached else TopicAnalysisRecord(
                    topic_id=topic_id, article_set_hash=article_set_hash,
                    model=self.settings.openai_synthesis_model,
                    prompt_version=self.settings.analysis_prompt_version)
                record.status = "success" if verification.overall_status == "pass" else "review"
                record.result_json = output.model_dump_json()
                record.verification_json = verification.model_dump_json()
                session.add(record)
            return TopicAnalysisBundle(topic_id=topic_id, analysis=output, verification=verification,
                                      article_analysis_ids=[work.record_id for work in works])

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
            invalid, invalid_articles = topic_reference_errors(output, valid_topic_ids)
            if not invalid and not invalid_articles:
                break
            emit(self.progress, "analysis_detail", topic_id=topic_id,
                 invalid_evidence_ids=sorted(invalid), invalid_article_ids=sorted(invalid_articles),
                 message="근거 참조 불일치: 허용 ID를 명시해 종합 분석을 최대 1회 재시도합니다."
                         if attempt == 0 else "근거 참조 재시도 실패: 이 이슈의 게시를 보류합니다.")
            extra_instruction = (
                "\n이전 결과에 존재하지 않는 evidence_id가 포함됐다. "
                f"잘못된 evidence_id={sorted(invalid)}, article_id={sorted(invalid_articles)}. "
                f"허용 evidence_id={sorted(valid_topic_ids)}. "
                "source_differences의 article_id도 해당 근거의 A 뒤 기사 번호와 일치해야 한다. "
                "근거를 찾을 수 없는 주장은 생성하지 마라."
            )
        else:
            raise EvidenceValidationError(
                f"Topic 분석에 잘못된 evidence ID가 있습니다: {sorted(invalid)}; "
                f"topic_id={topic_id}, article_id={sorted(invalid_articles)} "
                "(종합 분석 재시도 1회 소진)"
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
