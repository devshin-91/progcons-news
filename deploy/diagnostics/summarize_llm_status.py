"""llm-status의 긴 출력을 읽어 Batch 진단 항목만 표시한다."""
import json
import re
import subprocess
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

KST = timezone(timedelta(hours=9))
TERMINAL = {"completed", "failed", "expired", "cancelled", "canceled"}


def short(value):
    text = re.sub(r"\s+", " ", str(value or ""))
    return re.sub(r"(?:sk-|AIza|gsk_)[A-Za-z0-9_-]+", "[KEY]", text)[:160]


def timestamp(value):
    try:
        dt = (
            datetime.fromtimestamp(float(value), timezone.utc)
            if isinstance(value, (int, float))
            else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        )
        if dt.tzinfo is None:
            return "시간대 불명: " + str(value)
        return dt.astimezone(KST).strftime("%m-%d %H:%M:%S KST")
    except (ValueError, TypeError, OverflowError, OSError):
        return "조회 시각 없음"


def main():
    root = Path(__file__).resolve().parents[2]
    try:
        result = subprocess.run(
            [sys.executable, str(root / "deploy/scripts/cloud_worker.py"),
             "llm-status"],
            cwd=root, capture_output=True, text=True, timeout=30,
        )
    except subprocess.TimeoutExpired:
        raise SystemExit("상태 조회가 30초를 초과했습니다.")
    if result.returncode:
        raise SystemExit(f"상태 조회 실패: exit={result.returncode}")
    try:
        data = json.loads(result.stdout)
    except ValueError:
        raise SystemExit("상태 출력을 JSON으로 해석할 수 없습니다.")

    print("모드:", data.get("mode", "알 수 없음"))
    print("요청:", data.get("requests", {}))
    print("유료 백업 시도:", data.get("paid_backup_attempts", {}))

    batches = data.get("batches", [])
    active = [b for b in batches if b.get("status") not in TERMINAL]
    print("미완료 Batch:", len(active),
          "| 조회 목록 내 종료 Batch:", len(batches) - len(active))

    events = data.get("recent_events") or data.get("events") or []
    polls = []
    for event in events:
        if event.get("kind", event.get("event")) != "batch_polled":
            continue
        detail = event.get("details") or {}
        if isinstance(detail, str):
            try:
                detail = json.loads(detail)
            except ValueError:
                continue
        if isinstance(detail, dict):
            polls.append((event, detail))

    for batch in (active or batches[:2])[:6]:
        identifiers = {
            str(batch[k]) for k in ("id", "batch_id") if batch.get(k)
        }
        matches = [
            (event, detail) for event, detail in polls
            if identifiers.intersection(
                str(detail[k]) for k in ("group_id", "batch_id")
                if detail.get(k)
            )
        ]
        matches.sort(key=lambda item: str(item[0].get("at", "")))
        event, detail = matches[-1] if matches else ({}, {})
        counts = detail.get("request_counts") or detail.get("counts") or detail
        if not isinstance(counts, dict):
            counts = {}

        print("\nBatch:", batch.get("batch_id") or batch.get("id"))
        print("  앱:", batch.get("status"),
              "| 마지막 원격:", detail.get("status", "기록 없음"))
        print("  전체:", counts.get("total", "?"),
              "| 성공:", counts.get("completed", "?"),
              "| 실패:", counts.get("failed", "?"))
        print("  원격 조회:", timestamp(event.get("at")),
              "| 앱 갱신:", timestamp(batch.get("updated")))
        if batch.get("error"):
            print("  오류:", short(batch["error"]))

    if len(active) > 6:
        print("\n추가 미완료 Batch:", len(active) - 6)
    print("\n위 원격 상태는 저장된 마지막 조회 결과입니다.")


if __name__ == "__main__":
    main()
