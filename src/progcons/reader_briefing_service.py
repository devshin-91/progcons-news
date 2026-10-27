"""Rewrite reader copy from saved analyses, without changing analysis snapshots."""
from __future__ import annotations

import json
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from .analysis_schemas import EditionBriefing, ReaderBriefing, TopicOpinionBundle
from .briefing import CATEGORY_LABELS, build_editions, edition_fingerprint
from .db import advisory_lock, session_scope
from .editorial_queue import editorial_parse
from .llm_state import BatchPending
from .models import (
    EditionReaderBriefing,
    FeedRelease,
    Topic,
    TopicAnalysisArtifact,
    TopicPublication,
    TopicReaderBriefing,
)

PROMPT_VERSION = "reader-briefing-v1"
SYSTEM_PROMPT = """당신은 뉴스 브리핑 편집자다. 저장된 분석 결과만으로 독자에게 설명하는 글을 작성한다.
외부 정보, 새로운 사실·인과관계·시간 흐름을 추가하지 마라.
short_title: 핵심 대상과 쟁점을 28자 이내로 다시 쓴 제목. 원제목 복사·기계적 절단·말줄임표·번호 금지.
lead: 무슨 일이 벌어졌고 어떤 쟁점이 있는지 연결한 완결된 1문장(160자 이내).
paragraph: 사건의 핵심, 논쟁의 배경이나 이유, 서로 다른 평가를 자연스럽게 잇는 2~4문장.
번호·목록·'보도들은 전한다'·'주요 화제로 떠올랐다' 같은 빈 문구를 쓰지 마라.
자료에 배경이나 반응이 없다면 그것을 만들어서 분량을 채우지 마라.
기사에서 확인한 사실과 댓글에서 관측한 반응을 구분하라. 댓글은 '분석된 댓글에서는'으로 범위를 밝혀라.
comment_summary에 없는 댓글 주장·반응은 만들지 마라. orientation_counts만으로 주장 내용을 추정하지 마라.
한쪽 댓글이 많다고 사회 전체 여론이나 기사 입장이 그쪽이라고 단정하지 마라.
evidence_ids에는 사실 설명을 뒷받침하는 allowed_evidence_ids의 ID만 사용하라.
기사 문장이나 원문을 인용하지 말고 자신의 말로 작성하라. 출력은 한국어다."""


def apply_saved_reader_briefing(session, artifact, bundle, saved_briefings=None) -> bool:
    if saved_briefings is None:
        saved = session.scalar(select(TopicReaderBriefing).where(
            TopicReaderBriefing.artifact_id == artifact.id))
        result_json = saved.result_json if saved else None
    else:
        result_json = saved_briefings.get(artifact.id)
    if result_json is None:
        return False
    bundle.framing.reader_briefing = ReaderBriefing.model_validate_json(result_json)
    return True


def generate_reader_briefing(gpt, model, label, bundle):
    evidence_ids = {citation.evidence_id for citation in bundle.citations}
    for claim in [*bundle.framing.neutral_claims, *bundle.framing.progressive_claims,
                  *bundle.framing.conservative_claims, *bundle.framing.unmapped_claims]:
        evidence_ids.update(claim.evidence_ids)
    if not evidence_ids:
        raise ValueError("저장된 분석에 근거 ID가 없습니다.")
    framing = bundle.framing.model_dump(mode="json")
    framing.pop("reader_briefing", None)
    payload = json.dumps({"original_title": label, "framing": framing,
                          "comment_summary": bundle.list_brief,
                          "analyzed_comment_count": bundle.comment_analysis_count,
                          "orientation_counts": bundle.comment_orientation_counts,
                          "limitations": bundle.warnings,
                          "allowed_evidence_ids": sorted(evidence_ids)}, ensure_ascii=False)
    correction = ""
    for _ in range(2):
        output = gpt.parse(model=model, system_prompt=SYSTEM_PROMPT + correction,
                           user_input=payload, schema=ReaderBriefing)
        if not set(output.evidence_ids) - evidence_ids and output.short_title.strip() != label.strip():
            return output
        correction = "\n허용된 근거 ID만 사용하고 원제목과 다른 짧은 제목으로 다시 작성하라."
    raise ValueError("브리핑의 근거 ID 또는 제목 재작성 검증에 실패했습니다.")


def rewrite_published_briefings(factory, settings, gpt, day: date, *, force=False, progress=None):
    start = datetime.combine(day, time.min, ZoneInfo(settings.feed_timezone)).astimezone(UTC)
    end = start + timedelta(days=1)
    result = {"date": day.isoformat(), "rewritten": 0, "skipped": 0, "failed": 0, "errors": []}
    with advisory_lock(factory, f"reader-briefing:{day}") as acquired:
        if not acquired:
            raise ValueError("같은 날짜의 브리핑 재작성이 진행 중입니다.")
        with session_scope(factory) as session:
            artifacts = list(session.scalars(select(TopicAnalysisArtifact)
                .join(TopicPublication, TopicPublication.artifact_id == TopicAnalysisArtifact.id)
                .join(FeedRelease, FeedRelease.id == TopicPublication.release_id)
                .where(FeedRelease.status == "ready", FeedRelease.published_at >= start,
                       FeedRelease.published_at < end).distinct()
                .order_by(TopicAnalysisArtifact.id)))
        for artifact in artifacts:
            with session_scope(factory) as session:
                saved = session.scalar(select(TopicReaderBriefing).where(
                    TopicReaderBriefing.artifact_id == artifact.id))
                topic = session.get(Topic, artifact.topic_id)
                label = topic.label
            if saved and not force:
                result["skipped"] += 1
                continue
            if progress:
                progress(f"브리핑 작성: topic_id={artifact.topic_id} (저장된 분석 사용)")
            try:
                bundle = TopicOpinionBundle.model_validate_json(artifact.bundle_json)
                output = generate_reader_briefing(gpt, settings.openai_synthesis_model, label, bundle)
                with session_scope(factory) as session:
                    saved = session.scalar(select(TopicReaderBriefing).where(
                        TopicReaderBriefing.artifact_id == artifact.id))
                    if saved is None:
                        saved = TopicReaderBriefing(artifact_id=artifact.id)
                        session.add(saved)
                    saved.result_json = output.model_dump_json()
                    saved.model = settings.openai_synthesis_model
                    saved.prompt_version = PROMPT_VERSION
                    saved.updated_at = datetime.now(UTC)
                result["rewritten"] += 1
            except Exception as exc:  # noqa: BLE001 - record each failure and keep completed rewrites
                result["failed"] += 1
                result["errors"].append({"topic_id": artifact.topic_id, "reason": str(exc)})
    result["overviews"] = generate_day_overviews(factory, settings, gpt, day, progress=progress)
    return result


def generate_day_overviews(factory, settings, gpt, day, *, progress=None, categories=None, main=True, as_of=None):
    from .runtime_logs import require_manager_editor
    if settings.category_agents_enabled:
        require_manager_editor()
    with advisory_lock(factory, f"reader-overview:{day}") as acquired:
        if not acquired:
            return {"generated": 0, "failed": 0, "errors": [], "status": "busy"}
        return _generate_day_overviews(factory, settings, gpt, day, progress=progress,
                                       categories=categories, main=main, as_of=as_of)


def _generate_day_overviews(factory, settings, gpt, day, *, progress=None, categories=None, main=True, as_of=None):
    # Imports stay local: feed readers reuse the saved-copy lookup above.
    from .feed_service import home_payload

    start = datetime.combine(day, time.min, ZoneInfo(settings.feed_timezone)).astimezone(UTC)
    with session_scope(factory) as session:
        home = home_payload(session, settings, briefing_date=day, now=as_of)
    rows = [row for category in home["all_categories"].values() for row in category]
    editions = build_editions(rows, day, settings.feed_timezone, now=start + timedelta(days=1))
    result = {"generated": 0, "failed": 0, "errors": []}
    groups = [(slot, edition["label"], edition["top_issues"])
              for slot, edition in editions.items()] if main and not settings.category_agents_enabled else []
    # Menu overviews follow the latest posts for the date, independent of the
    # main edition's six-hour clock. Bound the input to avoid repeated long calls.
    groups.extend((f"live:{category}", CATEGORY_LABELS.get(category, category), issues[:8])
                  for category, issues in home["all_categories"].items()
                  if categories is None or category in categories)
    completed_inputs = {}
    editor_model = settings.manager_model if settings.category_agents_enabled else settings.openai_synthesis_model
    for slot, label, issues in groups:
        if len(issues) < 2:
            continue  # One issue already has an explanatory lead, not a title list.
        # Category lists are chronological. The same explanatory inputs in a
        # different order must not duplicate the same overview call.
        fingerprint = edition_fingerprint(issues)
        input_signature = edition_fingerprint(sorted(issues, key=lambda r: r["topic_id"]))
        if input_signature in completed_inputs:
            with session_scope(factory) as session:
                if session.get(EditionReaderBriefing, fingerprint) is None:
                    session.add(EditionReaderBriefing(fingerprint=fingerprint,
                        result_json=completed_inputs[input_signature], model=editor_model))
            continue
        with session_scope(factory) as session:
            if session.get(EditionReaderBriefing, fingerprint):
                completed_inputs[input_signature] = session.get(EditionReaderBriefing, fingerprint).result_json
                continue
        if progress:
            progress(f"통합 브리핑 작성: {label} ({len(issues)}개 이슈)")
        try:
            output = editorial_parse(gpt, settings, kind='overview',
                payload={'fingerprint': fingerprint, 'topic_ids': [r['topic_id'] for r in issues],
                         'model': editor_model, 'slot': slot, 'day': day.isoformat()},
                model=editor_model,
                system_prompt="""당신은 뉴스 브리핑 편집자다. 아래 저장된 최신 분석의 범위 안에서
여러 이슈를 2~3개의 자연스러운 문장, 500자 이내의 한 문단으로 종합하라.
제목·번호·항목 나열을 하지 마라. 핵심 화제를 짧게 바꿔 쓰고 쟁점과 관측된 반응을 설명하라.
공통점이 실제로 있으면 묶어 설명하되 서로 무관한 사건에 인과관계나 공통 추세를 만들지 마라.
같은 말의 반복, 내용 없는 '뜨거운 반응' 표현은 피하라. 외부 정보와 전체 여론 추정은 금지한다.
댓글과 기사 관점을 구분하고 분석된 댓글의 반응은 그 범위를 명시하라.
source_topic_ids에는 사용한 이슈의 topic_id만 넣어라. 출력은 한국어다.""",
                user_input=json.dumps([{key: row.get(key) for key in
                    ("topic_id", "label", "brief", "briefing_lead")} for row in issues],
                    ensure_ascii=False), schema=EditionBriefing,
            )
            if set(output.source_topic_ids) - {row["topic_id"] for row in issues}:
                raise ValueError("상단 브리핑이 입력에 없는 이슈를 참조했습니다.")
            with session_scope(factory) as session:
                if session.get(EditionReaderBriefing, fingerprint) is None:
                    session.add(EditionReaderBriefing(fingerprint=fingerprint,
                        result_json=output.model_dump_json(), model=editor_model))
            result["generated"] += 1
            completed_inputs[input_signature] = output.model_dump_json()
        except BatchPending as exc:
            result['waiting'] = result.get('waiting', 0) + 1
            result.setdefault('pending', []).append({'slot': slot, 'request_key': exc.key})
        except Exception as exc:  # noqa: BLE001 - editorial failures must not undo publication
            result["failed"] += 1
            result["errors"].append({"slot": slot, "reason": str(exc)})
    return result
