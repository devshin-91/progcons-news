import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy.engine import make_url

LOG = Path(__file__).resolve().parents[2] / "logs/cloud-errors.jsonl"
_seen = None

def show_errors(settings, cycle, agents, jobs, requests, batches):
    global _seen
    if _seen is None:
        _seen = set()
        if LOG.exists():
            for line in LOG.read_text(encoding="utf-8").splitlines():
                try:
                    _seen.add(json.loads(line)["event_id"])
                except (ValueError, KeyError, TypeError):
                    continue

    secrets = [
        value for name, value in os.environ.items()
        if any(word in name.upper() for word in ("KEY", "TOKEN", "SECRET", "PASSWORD"))
        and len(value) >= 8
    ]
    password = make_url(settings.database_url).password
    if password:
        secrets.append(password)

    def clean(value):
        if isinstance(value, dict):
            return {key: clean(item) for key, item in value.items()}
        if isinstance(value, list):
            return [clean(item) for item in value]
        if isinstance(value, str):
            for secret in sorted(set(secrets), key=len, reverse=True):
                value = value.replace(secret, "[REDACTED]")
            return re.sub(r"sk-[A-Za-z0-9_*.-]+", "[REDACTED]", value)
        return value

    records = [("Manager", cycle)] if cycle else []
    records += [("Agent", row) for row in agents]
    records += [("TopicJob", row) for row in jobs]
    records += [("LLMRequest", row) for row in requests.values()]
    records += [("Batch", row) for row in batches]
    found = []

    for source, row in records:
        details = {}
        for field in ("error", "last_error", "error_message", "traceback"):
            value = row.get(field)
            if value and not (
                isinstance(value, str) and value.startswith("batch_pending:")
            ):
                details[field] = value

        report = row.get("report_json")
        if isinstance(report, str):
            try:
                report = json.loads(report)
            except ValueError:
                report = {}
        if isinstance(report, dict):
            for field in ("errors", "error_details", "exception", "traceback"):
                if report.get(field):
                    details[field] = report[field]

        if not details:
            continue

        item = {
            "source": source,
            "record_id": row.get("key") or row.get("id"),
            "category": row.get("category") or row.get("dashboard_category"),
            "topic_id": row.get("topic_id"),
            "status": row.get("status"),
            "record_phase": row.get("phase"),
            "record_updated_at": str(
                row.get("updated_at") or row.get("updated") or ""
            ),
            "details": clean(details),
        }
        identity = {
            key: value for key, value in item.items()
            if key != "record_updated_at"
        }
        event_id = hashlib.sha256(json.dumps(
            identity, sort_keys=True, ensure_ascii=False, default=str
        ).encode()).hexdigest()

        if event_id not in _seen:
            item["event_id"] = event_id
            item["observed_at"] = datetime.now(
                ZoneInfo("Asia/Seoul")
            ).isoformat()
            LOG.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd = os.open(LOG, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(
                    item, ensure_ascii=False, default=str
                ) + "\n")
            _seen.add(event_id)

        found.append(item)

    print(f"\n[오류 원문] 현재 조회된 기록 {len(found)}개")
    for item in found[:3]:
        target = item["category"] or item["topic_id"] or item["record_id"]
        message = json.dumps(item["details"], ensure_ascii=False, default=str)
        print(f"{item['source']} {target}: {message[:300]}")
    if found:
        print("전체 상세: logs/cloud-errors.jsonl")

if __name__ == "__main__":
    if not LOG.exists():
        print("아직 별도 저장된 오류 기록이 없습니다.")
    else:
        for line in LOG.read_text(encoding="utf-8").splitlines()[-20:]:
            try:
                print(json.dumps(json.loads(line), ensure_ascii=False, indent=2))
            except ValueError:
                continue
