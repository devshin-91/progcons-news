"""Join server render IDs to browser observations; never subtract different clocks."""
import argparse
import json
import math
from collections import Counter
from pathlib import Path


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def stats(values):
    values = sorted(float(v) for v in values)
    if any(not math.isfinite(v) or v < 0 for v in values):
        raise ValueError("invalid duration")
    return {"samples": len(values), "mean": round(sum(values) / len(values), 4) if values else None,
            **{f"p{p}": values[max(0, math.ceil(len(values) * p / 100) - 1)] if values else None
               for p in (50, 95, 99)}}


def analyze(directory, server_file, read_file):
    summary = json.loads((directory / "ui-summary.json").read_text(encoding="utf-8"))
    run = summary["run_label"]
    browser = rows(directory / "browser-timing.jsonl")
    server = [r for r in rows(server_file) if r["run_id"] == run]
    reads = [r for r in rows(read_file) if r.get("source") == "ui" and r.get("run_id") == run]
    issues = []
    if not run or not summary["workload"].get("screen_timing"):
        issues.append("missing diagnostic workload/run label")
    if summary["finished_visits"] != summary["planned_visits"] or any(summary.get(k) for k in (
        "failed_visits", "capacity_skipped_visits", "cancelled_visits", "interrupted", "errors",
        "skipped_details", "discovery_error", "cleanup_error")):
        issues.append("incomplete/failed workload")
    if len(browser) != sum(summary["action_counts"].values()) or not browser:
        issues.append("browser action count mismatch")
    by_id = {r["render_id"]: r for r in server}
    read_by_id = {r["trace_id"]: r for r in reads}
    if len(by_id) != len(server) or len(read_by_id) != len(reads):
        issues.append("duplicate server/read identifier")
    if any(count > 1 for count in Counter(r.get("render_id") for r in browser if r.get("render_id")).values()):
        issues.append("reused browser completion marker")
    joined = []
    for b in browser:
        s = by_id.get(b.get("render_id"))
        if b.get("run_id") != run or b["status"] != "ok" or not s or s["outcome"] != "ok":
            issues.append("failed/missing/mismatched render correlation")
            continue
        linked = [read_by_id.get(r["trace_id"]) for r in s["reads"]]
        if not linked or any(not r or not r.get("sql_observed") or r.get("error_type")
                             or r.get("sql_errors") or r.get("transport") != "local"
                             or r.get("local_backend_lazy") is not True for r in linked):
            issues.append("missing/failed/wrong read-path observation")
        joined.append({"visit": b["visit"], "action": b["action"], "render_id": b["render_id"],
                       "server": s, "browser": b})
    groups = {}
    for action in sorted({r["action"] for r in joined}):
        selected = [r for r in joined if r["action"] == action]
        parts = sorted({key for r in selected for key in r["server"]["parts"]})
        groups[action] = {"server_fragment_ms": stats(r["server"]["fragment_wall_ms"] for r in selected),
                          "script_prefix_ms": stats(r["server"]["script_prefix_ms"] for r in selected
                                                    if r["server"]["script_prefix_ms"] is not None),
                          "parts_ms": {key: stats(r["server"]["parts"][key]["total_ms"]
                                                  for r in selected if key in r["server"]["parts"])
                                       for key in parts},
                          "browser_action_ms": stats(r["browser"]["diagnostic_action_ms"] for r in selected),
                          "browser_completion_check_ms": stats(r["browser"]["completion_check_ms"] for r in selected)}
    return {"run_id": run, "eligible_for_diagnosis": not issues, "issues": sorted(set(issues)),
            "correlated_actions": len(joined), "unmatched_server_renders": len(server) - len(joined),
            "actions": groups, "joined": joined,
            "note": "Server parts are inclusive and overlap. Browser marker is DOM observation, not paint. "
                    "Do not subtract server/browser clocks or label the remainder as network/paint. "
                    "Unmatched server renders may include automatic refreshes or interrupted reruns."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ui-dir", required=True, type=Path)
    parser.add_argument("--server-trace", required=True, type=Path)
    parser.add_argument("--read-trace", required=True, type=Path)
    parser.add_argument("--output-json", required=True, type=Path)
    args = parser.parse_args()
    result = analyze(args.ui_dir, args.server_trace, args.read_trace)
    args.output_json.parent.mkdir(parents=True, exist_ok=True)
    with args.output_json.open("x", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
    print(json.dumps({k: v for k, v in result.items() if k != "joined"}, ensure_ascii=False, indent=2))
    return 0 if result["eligible_for_diagnosis"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
