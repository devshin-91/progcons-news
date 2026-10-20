#!/usr/bin/env python3
"""Compare one API/local UI pair. Reject incomplete or different workloads."""
from __future__ import annotations

import argparse
import csv
import json
import math
from collections import Counter
from pathlib import Path


def stats(values):
    ordered = sorted(float(value) for value in values)
    if any(not math.isfinite(value) or value < 0 for value in ordered):
        raise ValueError("nonfinite/negative measurement")
    return {"samples": len(ordered),
            "mean": round(sum(ordered) / len(ordered), 4) if ordered else None,
            **{f"p{p}": round(ordered[max(0, math.ceil(len(ordered) * p / 100) - 1)], 4)
               if ordered else None for p in (50, 95, 99)}}


def _read_run(directory):
    summary = json.loads((directory / "ui-summary.json").read_text(encoding="utf-8"))
    with (directory / "ui-events.csv").open(encoding="utf-8", newline="") as handle:
        events = list(csv.DictReader(handle))
    return summary, events


def _read_trace(path):
    with path.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def _target_counts(events):
    return Counter((row["visit"], row["persona"], row["action"], row.get("url"))
                   for row in events)


def _measurements(rows):
    return {operation: stats(row["latency_ms"] for row in rows if row["action"] == operation)
            for operation in sorted({row["action"] for row in rows})}


def _first_read_ms(rows):
    if not rows or any(not row.get("timestamp_utc") for row in rows):
        return None
    return min(rows, key=lambda row: row["timestamp_utc"])["duration_ms"]


def _trace_stats(rows):
    return {operation: {
        "read_ms": stats(row["duration_ms"] for row in rows if row["operation"] == operation),
        "first_read_ms": _first_read_ms([row for row in rows if row["operation"] == operation]),
        "stages_ms": {name: stats(stage["duration_ms"] for row in rows
                                  if row["operation"] == operation
                                  for stage in row.get("stages", []) if stage["name"] == name)
                      for name in sorted({stage["name"] for row in rows
                                          if row["operation"] == operation
                                          for stage in row.get("stages", [])})},
        "sql_queries_per_read": stats(row["sql_queries"] for row in rows
                                      if row["operation"] == operation and row["sql_observed"]),
        "sql_execute_ms_per_read": stats(row["sql_ms"] for row in rows
                                         if row["operation"] == operation and row["sql_observed"]),
    } for operation in sorted({row["operation"] for row in rows})}


def compare(a_dir, b_dir, a_trace, b_trace, *, experiment="transport"):
    if experiment not in {"transport", "local-init"}:
        raise ValueError("unknown comparison experiment")
    a, ae = _read_run(a_dir)
    b, be = _read_run(b_dir)
    traces = [_read_trace(a_trace), _read_trace(b_trace)]
    issues = []
    if not a.get("workload_sha256") or a.get("workload_sha256") != b.get("workload_sha256"):
        issues.append("different/missing workload fingerprint")
    if a.get("workload") != b.get("workload"):
        issues.append("different workload parameters")
    if a.get("runner_version") != b.get("runner_version"):
        issues.append("different browser runner versions")
    if not a.get("run_label") or not b.get("run_label") or a["run_label"] == b["run_label"]:
        issues.append("two distinct run-labels required")
    if _target_counts(ae) != _target_counts(be):
        issues.append("different actual visit/persona/action/URL targets")
    plan_paths = [a_dir / "scenario-plan.json", b_dir / "scenario-plan.json"]
    if any(path.exists() for path in plan_paths) and (
        not all(path.exists() for path in plan_paths) or
        json.loads(plan_paths[0].read_text()) != json.loads(plan_paths[1].read_text())
    ):
        issues.append("different/missing scenario plans")
    ui_rows, db_rows = [], []
    for index, (name, summary, events, transport) in enumerate(
        (("A", a, ae, "api" if experiment == "transport" else "local"),
         ("B", b, be, "local"))
    ):
        if summary.get("finished_visits") != summary.get("planned_visits") or not events:
            issues.append(f"{name}: incomplete/empty visits")
        if any(summary.get(key) for key in (
            "failed_visits", "capacity_skipped_visits", "cancelled_visits", "interrupted",
            "skipped_details", "discovery_error", "cleanup_error", "errors",
        )) or any(row["status"] != "ok" for row in events):
            issues.append(f"{name}: failed/skipped/cancelled actions or visits")
        if dict(Counter(row["action"] for row in events)) != summary.get("action_counts"):
            issues.append(f"{name}: summary/event count mismatch")
        if any(not row.get("url") for row in events):
            issues.append(f"{name}: target URL missing")
        selected = [row for row in traces[index] if row.get("source") == "ui"
                    and row.get("run_id") == summary.get("run_label")]
        ui_rows.append(selected)
        if not selected or {row["transport"] for row in selected} != {transport}:
            issues.append(f"{name}: missing/mixed/wrong actual UI transport")
        if any(row.get("error_type") for row in selected):
            issues.append(f"{name}: server-side read errors")
        if experiment == "transport" and any(row.get("local_backend_lazy") is True for row in selected):
            issues.append(f"{name}: deferred initialization enabled during a transport-only comparison")
        if experiment == "local-init" and (
            not selected or any(row.get("local_backend_lazy") is not bool(index)
                                or not row.get("stages") for row in selected)
        ):
            issues.append(f"{name}: missing/wrong local initialization option or stages")
        if index == 0 and experiment == "transport":
            api_rows = [row for row in traces[index] if row.get("source") == "api"]
            by_id = {}
            for row in api_rows:
                by_id.setdefault(row["trace_id"], []).append(row)
            selected_db = []
            for row in selected:
                matches = by_id.get(row["trace_id"], [])
                if len(matches) != 1 or matches[0]["operation"] != row["operation"]:
                    issues.append("A: missing/duplicate/mismatched correlated API span")
                    continue
                selected_db.append(matches[0])
        else:
            selected_db = selected
        db_rows.append(selected_db)
        if not selected_db or any(not row["sql_observed"] for row in selected_db):
            issues.append(f"{name}: SQL observation missing")
        if any(row.get("error_type") or row.get("sql_errors") for row in selected_db):
            issues.append(f"{name}: backend/SQL errors")
    configs = [{row.get("backend_config_sha256") for row in rows} for rows in db_rows]
    if any(len(values) != 1 or None in values for values in configs) or configs[0] != configs[1]:
        issues.append("backend DB/cache/publication configuration differs or is unverified")
    versions = [{row["version"] for row in rows} for rows in db_rows]
    if any(len(values) != 1 for values in versions) or versions[0] != versions[1]:
        issues.append("backend application versions differ or are unverified")
    action_a, action_b = _measurements(ae), _measurements(be)
    eligible = not issues
    improvements = {
        action: round((action_a[action]["p95"] - action_b[action]["p95"])
                      / action_a[action]["p95"] * 100, 2)
        for action in action_a.keys() & action_b.keys()
        if eligible and action_a[action]["p95"] > 0
    }
    return {"experiment": experiment,
            "eligible_for_comparison": eligible, "issues": sorted(set(issues)),
            "a_run": a.get("run_label"), "b_run": b.get("run_label"),
            "browser_actions_ms": {"A": action_a, "B": action_b},
            "browser_p95_reduction_percent": improvements,
            "ui_reads": {"A": _trace_stats(ui_rows[0]), "B": _trace_stats(ui_rows[1])},
            "backend_reads": {"A": _trace_stats(db_rows[0]), "B": _trace_stats(db_rows[1])},
            "note": ("A=API, B=local shared service. " if experiment == "transport" else
                     "Both local: A=eager setup, B=deferred setup. ") +
                    "Positive reduction means B faster. "
                    "One pair is not statistical significance. UI spans can include automatic refreshes. "
                    "First reads are included. Stage timings are inclusive and can overlap. "
                    "SQL time covers cursor execution, not fetch/ORM/pool waits. "
                    "A backend duration excludes HTTP encoding; UI A includes full HTTP+JSON read. "
                    "Matching config hashes do not prove equal data/cache state or running flags."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--a", required=True, type=Path)
    parser.add_argument("--b", required=True, type=Path)
    parser.add_argument("--a-trace", required=True, type=Path)
    parser.add_argument("--b-trace", required=True, type=Path)
    parser.add_argument("--output-json", required=True, type=Path)
    parser.add_argument("--experiment", choices=["transport", "local-init"], default="transport")
    args = parser.parse_args()
    try:
        result = compare(args.a, args.b, args.a_trace, args.b_trace, experiment=args.experiment)
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        with args.output_json.open("x", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["eligible_for_comparison"] else 2
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(f"Cannot compare ({type(exc).__name__}): {exc}")


if __name__ == "__main__":
    raise SystemExit(main())
