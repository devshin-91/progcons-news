"""Convert PROGCONS_* records from one nGrinder process log to comparable CSV/JSON."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path

from loadtest_common import EVENT_FIELDS, summarize, validate_plan


def convert(plan_path: Path, log_path: Path, output: Path) -> dict:
    raw = plan_path.read_bytes()
    plan = json.loads(raw)
    validate_plan(plan)
    metadata, samples, finish = [], [], None
    truncated_final_line = False
    with log_path.open(encoding="utf-8-sig", errors="replace") as handle:
        for line in handle:
            for marker, kind in (("PROGCONS_META ", "meta"), ("PROGCONS_EVENT ", "event"),
                                 ("PROGCONS_END ", "end")):
                if marker not in line:
                    continue
                try:
                    data = json.loads(line.split(marker, 1)[1])
                except json.JSONDecodeError:
                    if not line.endswith("\n"):
                        truncated_final_line = True
                        continue
                    raise
                if kind == "meta":
                    metadata.append(data)
                elif kind == "event":
                    samples.append(data)
                else:
                    if finish is not None:
                        raise ValueError("multiple end records; use a single process log")
                    finish = data
    if len(metadata) != 1 or metadata[0]["plan_id"] != plan["plan_id"]:
        raise ValueError("expected one matching process metadata record")
    meta = metadata[0]
    if meta["plan_file_sha256"] != hashlib.sha256(raw).hexdigest():
        raise ValueError("plan bytes differ from agent plan")
    seen = set()
    for row in samples:
        index = row["request"]
        if type(index) is not int or not 0 <= index < len(plan["requests"]) or index in seen:
            raise ValueError("invalid/duplicate request index")
        spec = plan["requests"][index]
        if any(row[k] != spec[k] for k in ("phase", "route", "cache_variant", "planned_seconds")):
            raise ValueError("request differs from shared plan")
        seen.add(index)
    elapsed = max((float(r["elapsed_end_seconds"]) for r in samples), default=0)
    result = summarize(plan, samples, engine="ngrinder", started_at=meta["started_at_utc"],
                       elapsed=elapsed, max_in_flight=(finish or {}).get("max_in_flight", 0))
    result["end_record_present"] = finish is not None
    result["truncated_final_log_line"] = truncated_final_line
    result["users_limit"] = meta.get("users_limit")
    output.mkdir(parents=True, exist_ok=True)
    with (output / "requests.csv").open("x", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, EVENT_FIELDS)
        writer.writeheader()
        writer.writerows(sorted(samples, key=lambda row: row["request"]))
    (output / "run.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    (output / "summary.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = convert(args.plan, args.log, args.output_dir)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print("nGrinder import failed: " + type(exc).__name__ + ": " + str(exc))
        return 2
    print(json.dumps(result, indent=2))
    return (2 if result["skipped_requests"] or result["unrecorded_requests"] or result["cancelled_requests"]
            or not result["end_record_present"] or result["truncated_final_log_line"]
            else 1 if result["errors"] else 0)


if __name__ == "__main__":
    raise SystemExit(main())
