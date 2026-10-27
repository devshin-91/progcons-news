"""Pure snapshot interpretation for bounded monitoring of existing analysis jobs."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo


class RecoveryTracker:
    """Pin a finished Manager's existing jobs; polling/retries are not progress."""

    def __init__(self, cycle_id, *, stall_seconds=600, max_seconds=1800):
        self.cycle_id = cycle_id
        self.stall_seconds = stall_seconds
        self.max_seconds = max_seconds
        self.targets = None
        self.started = self.progress_at = None
        self.high_water = {}
        self.terminal_seen = set()

    def observe(self, snapshot, now):
        cycle = next((c for c in snapshot.get("cycles", [])
                      if c["cycle_id"] == self.cycle_id), None)
        if cycle is None:
            raise ValueError("대상 Manager가 조회되지 않습니다. 완료로 판정하지 않습니다.")
        if not cycle.get("finished_at"):
            raise ValueError("새 작업 등록이 끝난 Manager만 복구 모니터의 대상으로 지정하세요.")
        jobs = {}
        for agent in cycle.get("agents", []):
            for job in agent.get("pipeline", {}).get("jobs", []):
                identity = (agent["category"], job["topic_id"])
                jobs[identity] = {**job, "category": agent["category"],
                                  "category_label": agent.get("label", agent["category"])}
        if not jobs:
            raise ValueError("대상 작업이 없습니다. 완료로 판정하지 않습니다.")
        if self.targets is None:
            self.targets = frozenset(jobs)
            self.started = self.progress_at = now
        if not self.targets.issubset(jobs):
            raise ValueError("추적 중인 작업이 조회에서 누락됐습니다. 완료로 판정하지 않습니다.")
        selected = [jobs[key] for key in sorted(self.targets)]
        progress = False
        for key in self.targets:
            job = jobs[key]
            for stage, counts in job.get("llm_stages", {}).items():
                marker = (*key, stage)
                value = counts.get("completed", 0)
                if value > self.high_water.get(marker, 0):
                    self.high_water[marker] = value
                    progress = True
            if job["status"] in {"ready", "excluded", "failed"}:
                marker = (*key, job["status"])
                if marker not in self.terminal_seen:
                    self.terminal_seen.add(marker)
                    progress = True
        if progress:
            self.progress_at = now
        counts = dict(Counter(job["status"] for job in selected))
        pending = [job for job in selected if job["status"] not in {"ready", "excluded", "failed"}]
        failed = [job for job in selected if job["status"] == "failed"]
        if not pending:
            status = "FAILED" if failed else "ANALYSIS_COMPLETE"
        elif now - self.progress_at >= self.stall_seconds:
            status = "STALLED"
        elif now - self.started >= self.max_seconds:
            status = "OBSERVATION_LIMIT"
        else:
            status = "RUNNING"
        llm = snapshot.get("llm", {})
        # Events are contextual clues only. Attempts/polls never reset the stall clock.
        events = sorted(llm.get("events", []), key=lambda e: e["at"])[-5:]
        return {"observed_at": snapshot["observed_at"], "cycle_id": self.cycle_id,
                "status": status, "total": len(selected), "counts": counts,
                "pending": pending, "failed": failed,
                "seconds_without_completion_progress": round(now - self.progress_at),
                "observation_seconds": round(now - self.started),
                "completed_llm_requests": llm.get("requests", {}).get("completed", 0),
                "events": events, "main_publications": snapshot.get("main_publications", []),
                "scope": "existing_analysis_jobs_only_not_new_cycle_or_publication_validation"}


def render_recovery(report, timezone="Asia/Seoul"):
    def stamp(value):
        if isinstance(value, (int, float)):
            from datetime import UTC
            value = datetime.fromtimestamp(value, UTC)
        elif isinstance(value, str):
            value = datetime.fromisoformat(value)
        return value.astimezone(ZoneInfo(timezone)).strftime("%m-%d %H:%M:%S")

    counts = report["counts"]
    lines = [f"{stamp(report['observed_at'])} | Manager #{report['cycle_id']} 기존 작업 복구",
             (f"{report['status']} | 준비 {counts.get('ready', 0)}/{report['total']} "
             f"| 처리 중 {counts.get('running', 0)} | 대기 {counts.get('queued', 0)} "
             f"| Batch 대기 {counts.get('waiting_batch', 0)} | 실패 {counts.get('failed', 0)} "
             f"| 제외 {counts.get('excluded', 0)}"),
             (f"완료 진전 없음 {report['seconds_without_completion_progress']}초 "
             f"| 관찰 {report['observation_seconds']}초 | 완료 예정시각: 미산정")]
    stage_names = {"ArticleAnalysisOutput": "기사 분석", "TopicAnalysisOutput": "이슈 종합",
                   "VerificationOutput": "검증", "ArticleFramingOutput": "기사 프레임",
                   "TopicFramingOutput": "이슈 프레임", "CommentBatchAnalysisOutput": "댓글 분석"}
    state_names = {"completed": "완료", "free_running": "무료 호출 중", "free_retry": "무료 재개 대기",
                   "queued": "대기", "submitted": "Batch 제출", "failed": "실패 기록"}
    for job in report["pending"] + report["failed"]:
        stages = ", ".join(f"{stage_names.get(name, name)}:" +
                           "/".join(f"{state_names.get(k, k)}={v}" for k, v in counts.items())
                           for name, counts in job.get("llm_stages", {}).items())
        lines.append(f"  {job['category_label']} 토픽 {job['topic_id']} {job['status']} | {stages}")
        if job.get("error"):
            lines.append("    오류: " + str(job["error"]))
    lines.append("전역 최근 호출 이벤트 (과거 Manager 오류는 생략):")
    for event in report["events"]:
        details = event.get("details", {})
        message = " ".join(str(details[k]) for k in ("provider", "model", "schema", "reason")
                           if details.get(k))
        lines.append(f"  {stamp(event['at'])} {event['kind']} {message}")
    if report["main_publications"]:
        main = report["main_publications"][0]
        lines.append(f"최근 메인 편성 {stamp(main['scheduled_at'])}: {main['state']}, "
                     f"선택 {main['selected_count']}건 (분석 완료와 별도)")
    lines.append("조회 전용 · Ctrl+C는 모니터만 종료")
    return "\n".join(lines)
