from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import desc, select
from sqlalchemy.orm import Session, sessionmaker

from .config import Settings
from .db import session_scope
from .models import CollectionRun


def health_report(factory: sessionmaker[Session], hours: int = 24) -> list[dict]:
    cutoff = datetime.now(UTC) - timedelta(hours=hours)
    with session_scope(factory) as session:
        runs = list(
            session.scalars(
                select(CollectionRun)
                .where(CollectionRun.started_at >= cutoff)
                .order_by(desc(CollectionRun.started_at))
            )
        )
    grouped: dict[str, list[CollectionRun]] = {}
    for run in runs:
        grouped.setdefault(run.source_id, []).append(run)

    report: list[dict] = []
    for source_id, source_runs in grouped.items():
        failures = [run for run in source_runs if run.status == "failed"]
        consecutive = 0
        for run in source_runs:
            if run.status != "failed":
                break
            consecutive += 1
        latest = source_runs[0]
        if consecutive >= 3:
            action = "수집 일시 중단 후 selector/API 인증/응답 형식 점검"
            severity = "critical"
        elif latest.status == "failed":
            action = "다음 주기에 재시도; 같은 오류가 반복되면 parser 점검"
            severity = "warning"
        elif latest.fetched_count == 0:
            action = "빈 응답 확인: 발행 공백인지 selector 변경인지 점검"
            severity = "warning"
        else:
            action = "정상"
            severity = "ok"
        report.append(
            {
                "source_id": source_id,
                "severity": severity,
                "latest_status": latest.status,
                "runs": len(source_runs),
                "failures": len(failures),
                "consecutive_failures": consecutive,
                "latest_error": latest.error,
                "recommended_action": action,
            }
        )
    return report


def agent_advice(settings: Settings, report: list[dict]) -> str:
    """LLM은 진단만 하며 selector나 코드를 자동 변경하지 않는다."""
    if not settings.openai_api_key:
        return json.dumps(report, ensure_ascii=False, indent=2)
    if settings.llm_routing_mode == "free_first_batch":
        from pydantic import BaseModel

        from .gpt_client import OpenAIResponsesGPT
        from .llm_state import BatchPending
        class Advice(BaseModel):
            advice: str
        client = OpenAIResponsesGPT(settings.openai_api_key, settings=settings)
        try:
            return client.parse(model="gpt-6-luna", system_prompt=(
                "제공된 수집 상태를 근거로 원인 후보와 검증 절차를 한국어로 제안하라."),
                user_input=json.dumps(report, ensure_ascii=False), schema=Advice).advice
        except BatchPending as exc:
            return json.dumps({"status": "waiting_batch", "request_key": exc.key,
                               "report": report}, ensure_ascii=False)
        finally:
            client.client.close()
    try:
        from openai import OpenAI
    except ImportError as exc:
        raise RuntimeError("pip install -e '.[agent]'가 필요합니다.") from exc

    client = OpenAI(api_key=settings.openai_api_key)
    response = client.responses.create(
        model=settings.manager_model,
        reasoning={"effort": settings.manager_reasoning_effort},
        instructions=(
            "당신은 뉴스 수집 파이프라인 운영 진단자다. 제공된 상태만 근거로 원인 후보, "
            "검증 절차, 사람이 승인할 수정안을 한국어로 제안하라. 코드를 자동 적용한다고 말하지 마라."
        ),
        input=json.dumps(report, ensure_ascii=False),
    )
    return response.output_text
