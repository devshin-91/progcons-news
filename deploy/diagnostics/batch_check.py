#!/usr/bin/env python3
"""Batch diagnostics: inputs, audit, harvest, controlled resume/watch and smoke."""
from __future__ import annotations

import argparse
from pathlib import Path

from batchcheck.common import Report, error_details, load_environment, open_client, preflight


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("publish-one", "preview-job", "repair-providers", "undo-provider-repair", "providers", "inputs", "audit", "harvest-only", "resume-one", "watch-one", "smoke"))
    parser.add_argument("--root", type=Path, default=Path("/home/ubuntu/progcons-news-cloud"))
    parser.add_argument("--limit", type=int, default=20, help="audit/harvest: groups; inputs: latest jobs (1..100)")
    parser.add_argument("--run", default="smoke-v1", help="smoke: stable isolated run name")
    parser.add_argument("--watch", action="store_true", help="smoke: poll until completion or Ctrl+C")
    parser.add_argument("--interval", type=int, default=30, help="smoke/watch-one: poll interval, 10..60 seconds")
    parser.add_argument("--topic", type=int, help="preview-job/resume-one/watch-one: one existing topic ID")
    parser.add_argument("--seconds", type=int, default=120, help="resume-one/watch-one: inference budget, 10..300 seconds")
    parser.add_argument("--max-wait", type=int, default=86400, help="watch-one: local wait budget in seconds, 10..86400")
    parser.add_argument("--provider", choices=("all", "openrouter", "groq", "gemini"), default="all")
    parser.add_argument("--probe-limit", type=int, default=12, help="providers: maximum synthetic inference calls, 1..12")
    parser.add_argument("--history-hours", type=int, default=24, help="providers: recent error window, 1..168 hours")
    parser.add_argument("--apply", action="store_true", help="publish-one/repair/undo: commit the scoped change")
    parser.add_argument("--repair-dir", type=Path, help="undo-provider-repair: previous repair report directory")
    parser.add_argument("--job", type=int, help="publish-one: exact job ID from the successful preview")
    parser.add_argument("--record", type=int, help="publish-one: exact completed opinion record ID")
    parser.add_argument("--url", help="publish-one: deployed HTTP(S) origin for post-publication checks")
    args = parser.parse_args()
    root = args.root.resolve()
    if not (root / "src" / "progcons").is_dir():
        parser.error("--root must point to the target ProgCons checkout")
    if not 1 <= args.limit <= 100 or not 10 <= args.interval <= 60:
        parser.error("--limit must be 1..100 and --interval must be 10..60")
    if args.command != "smoke" and args.watch:
        parser.error("--watch is only supported for isolated smoke")
    if args.command in {"resume-one", "watch-one"} and (
            not args.topic or args.topic < 1 or not 10 <= args.seconds <= 300):
        parser.error("resume-one/watch-one requires --topic ID and --seconds 10..300")
    if args.command == "preview-job" and (not args.topic or args.topic < 1):
        parser.error("preview-job requires --topic ID")
    if args.command == "publish-one" and (
            not all(value and value > 0 for value in (args.topic, args.job, args.record)) or not args.url):
        parser.error("publish-one requires --topic ID --job ID --record ID --url ORIGIN")
    if args.command == "watch-one" and not 10 <= args.max_wait <= 86400:
        parser.error("watch-one --max-wait must be 10..86400")
    if not 1 <= args.probe_limit <= 12 or not 1 <= args.history_hours <= 168:
        parser.error("--probe-limit must be 1..12 and --history-hours must be 1..168")
    if args.command == 'undo-provider-repair' and args.repair_dir is None:
        parser.error('undo-provider-repair requires --repair-dir')
    report = Report(root, args.command)
    client = None
    try:
        local_commands = {"publish-one", "preview-job", "inputs", "providers", "repair-providers", "undo-provider-repair"}
        settings = load_environment(root, require_openai=args.command not in local_commands)
        report.event("environment_loaded", source=str(root / "src" / "progcons"),
                     openai_key_configured=bool(settings.openai_api_key), production_state=str(settings.llm_state_file))
        if args.command not in local_commands:
            client = open_client(settings)
            preflight(client, report)
        if args.command in {"repair-providers", "undo-provider-repair"}:
            from batchcheck.repair import repair_providers, undo_repair
            if args.command == 'repair-providers':
                status = repair_providers(settings, report, apply=args.apply)
            else:
                status = undo_repair(settings, report, args.repair_dir.resolve(), apply=args.apply)
        elif args.command == "providers":
            from batchcheck.providers import check_providers
            status = check_providers(settings, report, provider=args.provider,
                                     probe_limit=args.probe_limit, history_hours=args.history_hours)
        elif args.command in {"inputs", "preview-job", "publish-one"}:
            from batchcheck.inputs import inspect_inputs

            from progcons.db import build_session_factory
            factory = build_session_factory(settings.database_url, create_schema=False)
            try:
                if args.command == "publish-one":
                    from batchcheck.publish import publish_one
                    status = publish_one(settings, report, factory, topic_id=args.topic,
                                         job_id=args.job, record_id=args.record,
                                         base_url=args.url, apply=args.apply)
                elif args.command == "preview-job":
                    from batchcheck.preview import preview_job
                    status = preview_job(settings, report, factory, topic_id=args.topic)
                else:
                    status = inspect_inputs(settings, report, factory, limit=args.limit)
            finally:
                factory.kw["bind"].dispose()
        elif args.command == "audit":
            from batchcheck.audit import audit
            status = audit(settings, client, report, limit=args.limit)
        elif args.command == "harvest-only":
            from batchcheck.harvest import harvest_only
            report.event("scope", mode="persist_existing_completed_results_no_new_inference_no_resume")
            status = harvest_only(settings, client, report, limit=args.limit)
        elif args.command in {"resume-one", "watch-one"}:
            from batchcheck.resume import resume_one

            from progcons.db import build_session_factory
            factory = build_session_factory(settings.database_url, create_schema=False)
            try:
                if args.command == "watch-one":
                    from batchcheck.watch import watch_one
                    status = watch_one(settings, client, report, factory, topic_id=args.topic,
                                       seconds=args.seconds, interval=args.interval, max_wait=args.max_wait)
                else:
                    status = resume_one(settings, report, factory, topic_id=args.topic, seconds=args.seconds)
            finally:
                factory.kw["bind"].dispose()
        else:
            from batchcheck.smoke import smoke
            report.event("scope", mode="one_small_paid_batch_or_resume_existing_isolated_run",
                         model="gpt-6-luna", requests=1, max_output_tokens=256)
            status = smoke(settings, client, report, root, run=args.run,
                           watch=args.watch, interval=args.interval)
        report.event("check_finished", status=status, report=str(report.path / "report.json"))
        return {"PASS": 0, "FAIL": 1, "WAIT": 3}[status]
    except KeyboardInterrupt:
        report.save("INTERRUPTED", note="local_check_stopped_existing_results_preserved_remote_job_not_cancelled")
        report.event("interrupted", report=str(report.path / "report.json"))
        return 130
    except Exception as exc:  # noqa: BLE001 - never print secrets/raw provider bodies
        details = error_details(exc)
        # Local diagnostic errors use explicit fixed reason strings.
        if type(exc) in {RuntimeError, FileNotFoundError, ValueError}:
            details["reason"] = str(exc) if str(exc).replace("_", "").isalnum() else details.get("reason")
        report.event("check_failed", **details)
        report.save("FAIL", error=details)
        return 1
    finally:
        if client is not None:
            client.close()


if __name__ == "__main__":
    raise SystemExit(main())
