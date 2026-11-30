"""Read-only CLI projection of the same Agent reports shown in admin."""
from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

PHASES = {
    "parallel_collection_and_discovery": "분야별 수집·탐지",
    "waiting_for_collection": "수집 순서 대기", "search": "이슈 탐색",
    "collection": "기사 수집", "comments": "댓글 수집", "discovery": "토픽 탐지",
    "waiting_for_family_registration": "수집·탐지 후 분야 간 등록 대기",
    "analysis": "분석·게시", "planning": "탐색 계획", "listening": "분야 보고 수신",
    "done": "실행 단계 종료", "failed": "실패", "stopped": "중단",
}
STATES = {"running": "진행", "waiting": "대기", "completed": "완료",
          "completed_with_errors": "종료·오류 기록", "failed": "실패",
          "interrupted": "중단", "ready": "준비 완료", "queued": "분석 대기",
          "waiting_batch": "Batch 응답 대기", "excluded": "기준 제외"}


def attach_agent_progress(report, snapshot):
    cycle = next((c for c in snapshot.get("cycles", [])
                  if c.get("cycle_id") == report["cycle_id"]), None)
    result = {**report, "agents": [], "manager_errors": []}
    if cycle is None:
        return result
    result["manager_errors"] = (cycle.get("report") or {}).get("errors", [])
    for agent in cycle.get("agents", []):
        detail = agent.get("report") or {}
        # Store operator metadata, never search prompts, source article bodies or credentials.
        step = detail.get("active_step") or {}
        step = {k: step[k] for k in ("event", "message", "provider", "model", "schema", "index",
                                    "total", "article_id", "comment_count", "source_id", "updated_at") if k in step}
        sources = [{k: source.get(k) for k in ("source_id", "status", "fetched", "inserted", "error")}
                   for source in detail.get("collection", [])]
        comments = detail.get("comments") or {}
        result["agents"].append({
            "category": agent["category"], "label": agent.get("label", agent["category"]),
            "status": agent["status"], "phase": agent.get("phase"),
            "started_at": agent.get("started_at"), "updated_at": agent.get("updated_at"),
            "active_step": step, "sources": sources,
            "fetched": sum(s.get("fetched") or 0 for s in sources),
            "inserted": sum(s.get("inserted") or 0 for s in sources),
            "sources_done": sum(s.get("status") == "success" for s in sources),
            "comments": {k: comments[k] for k in ("status", "checked", "eligible", "inserted", "updated") if k in comments},
            "candidate_topics": len(detail.get("topic_ids") or []),
            "errors": detail.get("errors") or [],
        })
    return result


def render_schedule(report, timezone="Asia/Seoul"):
    def stamp(value, *, short=False):
        if not value:
            return "—"
        value = datetime.fromisoformat(value) if isinstance(value, str) else value
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(ZoneInfo(timezone)).strftime("%H:%M:%S" if short else "%m-%d %H:%M:%S")

    schedule = report.get("schedule", {})
    service = schedule.get("service", {})
    phase = PHASES.get(report["cycle_phase"], report["cycle_phase"] or "예약 대기")
    lines = [f"조회 {stamp(report['observed_at'])} | 대상 시작 {stamp(report['target_cycle_at'])} → 공개 {stamp(report['target_publication_at'])}",
             f"스케줄 서비스 {service.get('state', 'unknown')} | PID {service.get('pid', '—')}",
             f"{report['state']} | Manager #{report['cycle_id'] or '아직 없음'} | {phase}"]
    total = sum(report["counts"].values())
    lines.append(f"분석 작업 등록 {total}건" + (" · 아직 수집·탐지 단계" if not total and
                 report["cycle_phase"] == "parallel_collection_and_discovery" else "") +
                 (" | " + ", ".join(f"{STATES.get(k, k)} {v}" for k, v in report["counts"].items()) if total else ""))
    lines.append("\n[이번 회차 분야별 진행]")
    for agent in report.get("agents", []):
        label = PHASES.get(agent["phase"], agent["phase"] or "미확인")
        lines.append(f"{agent['label']}: {STATES.get(agent['status'], agent['status'])} · {label} · 갱신 {stamp(agent['updated_at'], short=True)}")
        if agent["sources"]:
            lines.append(f"  수집 성공 {agent['sources_done']}/{len(agent['sources'])}소스 · 수신 {agent['fetched']}건 · 신규 저장 {agent['inserted']}건 (소스 합계)")
        step = agent["active_step"]
        if step.get("index") is not None and step.get("total") is not None:
            what = "댓글 대상 기사 조회" if step.get("event") == "naver_comments_progress" else step.get("event", "처리")
            lines.append(f"  {what} {step['index']}/{step['total']} · 기록 {stamp(step.get('updated_at'), short=True)}")
        elif step.get("provider"):
            lines.append(f"  최근 호출 {step['provider']} / {step.get('model', '—')} · {step.get('schema', '')} · 기록 {stamp(step.get('updated_at'), short=True)}")
        elif step.get("source_id"):
            lines.append(f"  최근 수집 기록 {step['source_id']} · {step.get('event', '')} · 기록 {stamp(step.get('updated_at'), short=True)}")
        if agent["comments"].get("status") == "completed":
            value = agent["comments"]
            lines.append(f"  댓글 조회 완료 · 대상 기사 {value.get('checked', '—')}건 · 기준 충족 기사 {value.get('eligible', '—')}건 · 댓글 저장 {value.get('inserted', '—')}건")
        if agent["candidate_topics"]:
            lines.append(f"  토픽 후보 {agent['candidate_topics']}개 (분석 작업 등록과 별도)")
        errors = agent["errors"] + [s["error"] for s in agent["sources"] if s.get("error")]
        for error in errors[-3:]:
            lines.append("  이번 회차 오류: " + str(error))
    for error in report.get("manager_errors", [])[-3:]:
        lines.append("Manager 이번 회차 오류: " + str(error))
    if report["pending"]:
        lines.append("\n[미완료 분석 작업]")
        for job in report["pending"]:
            lines.append(f"  {job['label']} 토픽 {job['topic_id']} · {STATES.get(job['status'], job['status'])} · " +
                         ", ".join(f"{k}: {v}" for k, v in job["stages"].items()))
            if job["error"]:
                lines.append("    오류: " + job["error"])
    lines.append("\n공개 감시: " + report["publication_state"])
    publication = report["publication"]
    lines.append("대상 편성: " + (f"{publication['state']} · {publication['selected_count']}건 · 부분 공개={publication.get('partial')}" if publication else "게시 기록 아직 없음"))
    return "\n".join(lines)
