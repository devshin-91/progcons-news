"""복구 보고서에서 진단에 필요한 내용만 짧게 출력한다."""
import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path


def short(value):
    text = re.sub(r"\s+", " ", str(value or ""))
    text = re.sub(r"(?:sk-|AIza|gsk_)[A-Za-z0-9_-]+", "[KEY]", text)
    return text[:180]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", nargs="?", type=Path)
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[2]
    reports = list((root / "logs/recovery-watch").glob("*/report.json"))
    path = args.report or (
        max(reports, key=lambda p: p.stat().st_mtime) if reports else None
    )
    if path is None:
        parser.error("복구 보고서가 없습니다. 파일 경로를 지정하세요.")

    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        parser.error("파일 경로와 JSON 형식을 확인하세요.")

    if not isinstance(data, dict) or "counts" not in data:
        parser.error("watch_cloud_recovery.py의 report.json을 지정하세요.")

    print("파일:", path)
    print("조회:", data.get("observed_at"))
    print("회차:", data.get("cycle_id"), "| 결과:", data.get("status"))
    print("전체:", data.get("total"), "| 상태별:", data.get("counts"))
    print("완료 진전 없음(초):",
          data.get("seconds_without_completion_progress"))

    groups = defaultdict(list)
    for job in data.get("pending", []):
        groups[job.get("category", "unknown")].append(job)

    for category, jobs in sorted(groups.items()):
        counts = dict(Counter(j.get("status") for j in jobs))
        topics = ",".join(str(j.get("topic_id")) for j in jobs[:8])
        print("남은 작업:", category, counts, "| 토픽:", topics)

    failures = data.get("failed", [])
    for job in failures[:5]:
        print("실패:", job.get("category"), job.get("topic_id"),
              "|", short(job.get("error")))
    if len(failures) > 5:
        print("추가 실패:", len(failures) - 5)

    for event in data.get("events", [])[-3:]:
        details = event.get("details") or {}
        fields = ("provider", "model", "schema", "reason", "http_status",
                  "refusal_signal", "provider_finish_reason")
        message = " ".join(
            f"{key}={short(details[key])}"
            for key in fields if details.get(key) is not None
        )
        print("최근 호출:", event.get("kind"), message)

    try:
        snapshot = json.loads(
            (path.parent / "latest-snapshot.json").read_text(
                encoding="utf-8-sig"
            )
        )
        cycle = next(c for c in snapshot["cycles"]
                     if c["cycle_id"] == data["cycle_id"])
        agent = next(a for a in cycle["agents"]
                     if a["category"] == "tech_science")
        jobs = agent.get("pipeline", {}).get("jobs", [])
        print("IT·과학 등록 작업:", len(jobs),
              "| 상태별:", dict(Counter(j["status"] for j in jobs)))
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        print("IT·과학 등록 여부: 동반 snapshot에서 확인할 수 없음")

    for edition in data.get("main_publications", [])[:2]:
        print("메인 게시:", edition.get("scheduled_at"),
              edition.get("state"),
              "| 선택:", edition.get("selected_count"))


if __name__ == "__main__":
    main()
