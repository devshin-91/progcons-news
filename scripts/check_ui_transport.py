#!/usr/bin/env python3
"""On the server: verify API/local payload parity before browser A/B tests."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from datetime import UTC, date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sqlalchemy.exc import SQLAlchemyError

from progcons import __version__
from progcons.ui_support import ApiClient, LocalBackend


def normalize(value):
    if isinstance(value, (datetime, date)):
        return normalize(value.isoformat())
    if isinstance(value, dict):
        return {key: normalize(item) for key, item in value.items()}
    if isinstance(value, list):
        return [normalize(item) for item in value]
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT[0-9:.+Z-]+", value):
        try:
            stamp = datetime.fromisoformat(value)
            stamp = stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp.astimezone(UTC)
            return stamp.isoformat()
        except ValueError:
            pass
    return value


def digest(value):
    return hashlib.sha256(json.dumps(normalize(value), sort_keys=True,
                                     ensure_ascii=False).encode()).hexdigest()


def check(api, backend, day, topic_id=None, *, all_pages=False, max_pages=200):
    ready = api.get("/ready")
    if ready.get("database") != "ok" or ready.get("version") != __version__:
        raise ValueError("API must use the same version and a ready live database")
    if not backend.settings.home_shared_snapshot_enabled:
        raise ValueError("keep HOME_SHARED_SNAPSHOT_ENABLED=true for transport comparison")
    api_home = api.get(f"/home?top_limit=5&category_limit=100&ready_only=true&briefing_date={day}")
    local_home = backend.home(5, 100, True, day)
    pairs = [("home", api_home, local_home)]
    ids = list(dict.fromkeys(row["topic_id"] for rows in api_home.get("all_categories", {}).values()
                             for row in rows))
    if topic_id is None:
        if not ids:
            raise ValueError("no published topics for the selected date")
        topic_id = ids[0]
    elif topic_id not in ids:
        raise ValueError("topic-id is not present in this date's published home")
    selected_ids = ids if all_pages else [topic_id]
    if not 1 <= max_pages <= 1000 or len(selected_ids) > max_pages:
        raise ValueError("published page count exceeds the explicit bounded max-pages")
    for selected_id in selected_ids:
        pairs.append((f"topic_page:{selected_id}", api.get(f"/topics/{selected_id}/page"),
                      backend.page(selected_id)))
    results = [{"operation": operation, "equal": digest(a) == digest(b),
                "api_sha256": digest(a), "local_sha256": digest(b)}
               for operation, a, b in pairs]
    return {"version": __version__, "checked_at_utc": datetime.now(UTC).isoformat(),
            "briefing_date": day.isoformat(), "topic_id": topic_id,
            "checked_pages": len(selected_ids), "all_date_pages_checked": all_pages,
            "shared_snapshot": True, "checks": results,
            "equal": all(row["equal"] for row in results),
            "note": "Read-only parity check; warms caches. Timestamp representations normalized; "
                    "naive timestamps treated as UTC. No content or credentials written. "
                    "Checks one home and selected published pages, not every home limit or UI rendering."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", default="http://127.0.0.1:8000")
    parser.add_argument("--briefing-date", required=True, type=date.fromisoformat)
    parser.add_argument("--topic-id", type=int)
    parser.add_argument("--all-pages", action="store_true", help="Check/warm all this date's published pages")
    parser.add_argument("--max-pages", type=int, default=200, help="Fail instead of silently truncating")
    parser.add_argument("--output-json", required=True, type=Path)
    args = parser.parse_args()
    backend, api = None, ApiClient(args.api_url)
    try:
        backend = LocalBackend()
        began = time.perf_counter()
        result = check(api, backend, args.briefing_date, args.topic_id,
                       all_pages=args.all_pages, max_pages=args.max_pages)
        result["elapsed_ms"] = round((time.perf_counter() - began) * 1000, 2)
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        with args.output_json.open("x", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["equal"] else 2
    except (OSError, ValueError, RuntimeError, SQLAlchemyError) as exc:
        parser.exit(2, f"Parity check failed ({type(exc).__name__}); inspect server settings/logs.\n")
    finally:
        if api._http is not None:
            api._http.close()
        if backend is not None:
            backend.factory.kw["bind"].dispose()


if __name__ == "__main__":
    raise SystemExit(main())
