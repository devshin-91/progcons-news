"""Compare navigation A/B only after validating actual targets and connection reuse."""
import argparse
import csv
import json
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from analyze_screen_timing import analyze, rows


def compare(a_dir, b_dir, a_server, b_server, a_reads, b_reads, a_parity, b_parity):
    analyses = [analyze(a_dir, a_server, a_reads), analyze(b_dir, b_server, b_reads)]
    summaries = [json.loads((p / "ui-summary.json").read_text(encoding="utf-8")) for p in (a_dir, b_dir)]
    issues = [f"{arm}: {issue}" for arm, result in zip(("A", "B"), analyses) for issue in result["issues"]]
    fingerprints = [s.get("workload_sha256") for s in summaries]
    if not fingerprints[0] or fingerprints[0] != fingerprints[1] or summaries[0]["workload"] != summaries[1]["workload"]:
        issues.append("different/missing workload")
    if summaries[0].get("runner_version") != summaries[1].get("runner_version"):
        issues.append("different runner versions")
    if summaries[0]["run_label"] == summaries[1]["run_label"]:
        issues.append("distinct run labels required")
    plans = [(p / "scenario-plan.json") for p in (a_dir, b_dir)]
    if not all(p.is_file() for p in plans) or json.loads(plans[0].read_text(encoding="utf-8")) != json.loads(plans[1].read_text(encoding="utf-8")):
        issues.append("different/missing scenario plan")
    targets = []
    for p in (a_dir, b_dir):
        with (p / "ui-events.csv").open(newline="", encoding="utf-8") as handle:
            targets.append(Counter((x["visit"], x["persona"], x["action"], x["url"]) for x in csv.DictReader(handle)))
    if targets[0] != targets[1]:
        issues.append("actual visit/persona/action/URL targets differ")
    versions, configs, frameworks = [], [], []
    for arm, summary, result, file, read_file, expected in zip(
            ("A", "B"), summaries, analyses, (a_server, b_server), (a_reads, b_reads), ("links", "session")):
        server = [r for r in rows(file) if r["run_id"] == summary["run_label"]]
        reads = [r for r in rows(read_file) if r.get("source") == "ui" and r.get("run_id") == summary["run_label"]]
        versions.append({r.get("version") for r in server})
        frameworks.append({r.get("streamlit_version") for r in server})
        configs.append({r.get("backend_config_sha256") for r in reads})
        if summary.get("expected_navigation") != expected or {r.get("navigation_mode") for r in server} != {expected}:
            issues.append(f"{arm}: wrong/missing actual navigation mode")
        start = datetime.fromisoformat(summary["started_at_utc"])
        end = start + timedelta(seconds=summary["elapsed_seconds"])
        if any(not start <= datetime.fromisoformat(r["timestamp_utc"]) <= end for r in server):
            issues.append(f"{arm}: UI renders outside workload window")
        if not reads or any(r.get("engine_initialized") is not False or r.get("sql_queries") != 0 for r in reads):
            issues.append(f"{arm}: cache-only DB-uninitialized condition not maintained")
        for row in result["joined"]:
            b = row["browser"]
            if b.get("navigation_mode") != expected:
                issues.append(f"{arm}: browser mode missing/wrong")
            if row["action"] in {"menu", "detail"}:
                sockets = b.get("page_ws_window", {}).get("opened")
                changed = b.get("document_changed")
                if expected == "session" and (changed is not False or sockets != 0):
                    issues.append("B: document or WebSocket not reused")
                if expected == "links" and (changed is not True or sockets is None or sockets < 1):
                    issues.append("A: link control did not reconnect")
    if any(len(v) != 1 or None in v for v in versions) or versions[0] != versions[1]:
        issues.append("application versions differ/unverified")
    if any(len(v) != 1 or None in v for v in configs) or configs[0] != configs[1]:
        issues.append("backend configuration differs/unverified")
    if any(len(v) != 1 or None in v for v in frameworks) or frameworks[0] != frameworks[1]:
        issues.append("Streamlit versions differ/unverified")
    parity = [json.loads(p.read_text(encoding="utf-8")) for p in (a_parity, b_parity)]
    hashes = []
    for index, p in enumerate(parity):
        hashes.append({r["operation"]: r["api_sha256"] for r in p["checks"]})
        if not p.get("equal") or not p.get("shared_snapshot") or not p.get("all_date_pages_checked") or any(
                not r["equal"] or r["api_sha256"] != r["local_sha256"] for r in p["checks"]):
            issues.append("parity/shared-snapshot check failed/incomplete")
        if p.get("version") not in versions[index]:
            issues.append("parity application version differs")
    if hashes[0] != hashes[1] or not hashes[0]:
        issues.append("response hashes differ")
    eligible = not issues
    reductions = {}
    for action in ("home", "menu", "detail"):
        if not all(action in a["actions"] for a in analyses):
            issues.append("missing expected action")
            eligible = False
            continue
        a, b = [x["actions"][action]["browser_action_ms"] for x in analyses]
        if eligible:
            reductions[action] = {key: round((a[key] - b[key]) / a[key] * 100, 2)
                                  for key in ("mean", "p50", "p95") if a[key] > 0}
    return {"eligible_for_comparison": not issues, "issues": sorted(set(issues)),
            "a_run": summaries[0]["run_label"], "b_run": summaries[1]["run_label"],
            "browser_reduction_percent": reductions if not issues else {},
            "actions": {"A": analyses[0]["actions"], "B": analyses[1]["actions"]},
            "note": "Navigation control/layout and fragment execution can differ. This is not a pure WS-time test. "
                    "Small single pairs do not establish statistical significance. Home visits remain new contexts."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("a-dir", "b-dir", "a-server", "b-server", "a-reads", "b-reads", "a-parity", "b-parity", "output-json"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = vars(parser.parse_args())
    output = args.pop("output_json")
    result = compare(**args)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["eligible_for_comparison"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
