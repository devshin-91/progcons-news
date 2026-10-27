#!/usr/bin/env python3
"""Build the cumulative v23 diagnostic ZIP from an explicit source manifest."""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path


def build(root, output, *, tests_passed):
    manifest_path = root / "deploy/diagnostics/manifest.json"
    previous = json.loads(manifest_path.read_text())
    paths = {p for p in previous["files"] if not p.startswith('frontend/dist-runtime/')} | {
        "deploy/diagnostics/batchcheck/preview.py",
        "deploy/scripts/build_diagnostics_patch.py",
        "tests/test_batch_job_preview.py",
        "deploy/diagnostics/batchcheck/publish.py",
        "tests/test_batch_job_publication.py",
        "src/progcons/publishing.py",
        "tests/test_publishing.py",
        "src/progcons/admin.py", "src/progcons/admin_status.py", "src/progcons/pipeline_status.py",
        "src/progcons/cli.py", "src/progcons/llm_batch.py", "src/progcons/scheduler.py",
        "deploy/scripts/configure_cloud_admin.py", "deploy/scripts/check_admin_local.py",
        "deploy/scripts/refresh_admin_status.py", "deploy/scripts/check_scheduler_exclusive.py",
        "deploy/scripts/start_cloud_schedule.py", "deploy/scripts/pause_cloud_workers.py",
        "deploy/scripts/configure_cloud_env.py", "deploy/systemd/progcons-cloud-schedule.service.in",
        "tests/test_cloud_admin_setup.py", "tests/test_admin_refresh.py", "tests/admin_dashboard_dom.cjs",
        "tests/test_scheduler.py", "tests/test_config.py", "docs/ORACLE_OPERATIONS.md", "docs/UI_USAGE.md",
        "tests/test_batch_fanout.py",
        "tests/test_cli_progress.py",
        "src/progcons/main_publication.py", "src/progcons/category_agents.py",
        "src/progcons/models.py", "src/progcons/feed_service.py",
        "deploy/diagnostics/cloud_pipeline_report.py", "deploy/diagnostics/build_ui_preview.py",
        "deploy/scripts/recover_stopped_analysis.py", "deploy/scripts/apply_cloud_pipeline_update.py",
        "deploy/scripts/upgrade_main_publication.py",
        "deploy/scripts/publish_due_main.py",
        "tests/test_main_publication.py", "tests/test_pipeline_operations.py",
        "tests/test_category_agents.py", "tests/test_paid_llm_backup.py",
        "tests/test_fixed_briefing_schedule.py",
        "frontend/src/App.tsx", "frontend/index.html",
        "src/progcons/output_recovery.py", "src/progcons/paid_llm_backup.py",
        "deploy/scripts/recover_output_failures.py", "tests/test_output_recovery.py",
        "src/progcons/free_budget.py", "src/progcons/batch_stages.py", "tests/test_free_budget.py",
        "src/progcons/recovery_monitor.py", "src/progcons/schedule_status.py",
        "deploy/scripts/watch_cloud_recovery.py", "deploy/scripts/watch_cloud_schedule.py",
        "tests/test_recovery_monitor.py", "tests/test_schedule_status.py", "docs/RECOVERY_WATCH.md",
        "tests/test_cloud_pipeline.py",
        "src/progcons/schedule_display.py", "tests/test_schedule_display.py", "docs/CLI_PROGRESS_ADDON.md",
        "src/progcons/editorial_queue.py", "src/progcons/cycle_recovery.py", "src/progcons/reader_briefing_service.py",
        "deploy/scripts/apply_provider_v18.py", "deploy/scripts/recover_cycle.py",
        "src/progcons/cycle_timing.py", "deploy/scripts/configure_cycle_grace.py",
        "src/progcons/pipeline_control.py", "src/progcons/control_cli.py", "src/progcons/control_requests.py",
        "deploy/scripts/start.py", "deploy/scripts/stop.py", "deploy/scripts/restart.py",
        "deploy/scripts/controller.py", "deploy/scripts/apply_provider_v20.py",
        "tests/test_pipeline_control_v20.py", "docs/PROVIDER_V20.md",
        "src/progcons/dispatch_policy.py", "src/progcons/analysis_admission.py",
        "deploy/scripts/configure_dispatch_policy.py", "deploy/scripts/apply_provider_v21.py",
        "tests/test_dispatch_policy_v21.py", "docs/PROVIDER_V21.md",
        "src/progcons/collection_resume.py", "tests/test_collection_resume_v22.py",
        "deploy/scripts/capture_cycle_evidence.py", "deploy/scripts/apply_provider_v22.py",
        "docs/PROVIDER_V22.md", "docs/PROVIDER_V23.md",
        "deploy/scripts/apply_provider_v23.py", "tests/test_collection_resume_v23.py",
        "deploy/scripts/apply_provider_v19.py", "tests/test_cycle_grace_v19.py", "docs/PROVIDER_V19.md",
        "tests/test_editorial_recovery_v18.py", "docs/PROVIDER_V18.md",
        "src/progcons/request_recovery.py", "src/progcons/request_migration.py",
        "deploy/scripts/apply_provider_v17.py", "deploy/scripts/recover_selected_failures.py",
        "deploy/scripts/migrate_request_context.py", "tests/test_provider_v17.py", "docs/PROVIDER_V17.md",
        "src/progcons/agent_queue.py", "tests/test_agent_queue.py", "deploy/scripts/recover_unqueued_agents.py",
    }
    paths.update(str(p.relative_to(root)) for p in (root / 'docs/validation/provider-v23').rglob('*') if p.is_file())
    paths.update(str(p.relative_to(root)) for p in (root / 'docs/validation/provider-v22').rglob('*') if p.is_file())
    paths.update(str(p.relative_to(root)) for p in (root / 'docs/validation/provider-v21').rglob('*') if p.is_file())
    paths.update(str(p.relative_to(root)) for p in (root / 'docs/validation/provider-v20').rglob('*') if p.is_file())
    paths.update(str(p.relative_to(root)) for p in (root / 'docs/validation/provider-v19').rglob('*') if p.is_file())
    paths.update(str(p.relative_to(root)) for p in (root / 'docs/validation/provider-v18').rglob('*') if p.is_file())
    paths.update(str(p.relative_to(root)) for p in (root / 'docs/validation/provider-v17').rglob('*') if p.is_file())
    paths.update(str(p.relative_to(root)) for p in (root / 'frontend/dist-runtime').rglob('*') if p.is_file())
    runtime = root / 'frontend/dist-runtime'
    if not (runtime / 'index.html').is_file() or not (runtime / 'build-info.json').is_file():
        raise RuntimeError('build_frontend_runtime_before_packaging')
    hashes = {}
    for relative in sorted(paths):
        path = root / relative
        if not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
            raise RuntimeError("invalid_manifest_source")
        if path.suffix == ".py":
            ast.parse(path.read_text(encoding="utf-8"), filename=relative)
        hashes[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest = {
        "version": 23,
        "purpose": "recover_verified_orphan_manager_without_duplicate_collection",
        "files": hashes,
        "expected_base_files": {'src/progcons/cycle_timing.py': ['b6a36da53d5151fd04ef24843b3ac72465ce6e19f65558ece9c6a4218e832f38', '212e9741249e0f47b48c52a37f3a35305beb63a57d5edc300f29f07be4244e0a'], 'src/progcons/admin.py': ['079ba49f7ead6ba176bdf79cd7be103e10e91864178aec2c0ee24ec81facbd7d', '85690ecf024097abd7c84cea2ee6cdaa0b136bbeab0ba44732b46e4759e721c6'], 'src/progcons/scheduler.py': ['3a25270dfb4e5c6ecc7193746dfe363141e25ae1b34379f70d550de91af45488', '23509226391ddadbadd938832892808bfc209e43b2655250dde9f6b64b9696b4'], 'src/progcons/dispatch_policy.py': ['f8815e39b1cc5e0d0de5e40546e6bc7305d32762c31e18416c5c7f03c9c93e56', '4876b0d934cf6c411fb5aca24b1ca8a03f23b28fe395bb223dc6a8e833a31873'], 'src/progcons/control_cli.py': ['f98c73f8f2c64ace46c55d737601ee7da4e8834b26073a96207ef101d36c75a8', '91a7e791d21ba6ea058bf8485461634ef824d6565abfa2185f337b6163c16933'], 'src/progcons/pipeline_control.py': ['4b4fa5b39cff738f3916471cf85df2c5a9efa37fea294d6a9bd70e0571853e68', '76f68130f29bcca4e2ad6ebc73c1ce6b2cebb853d84ce2cc272b1f1dd33fbbef'], 'src/progcons/control_requests.py': ['feb92b8cd2ecfec2e9f6171971ebeb41e30b04152f665385ab47d866ee0029ee', '6efec9eefa9785c022c76980aba764dcdc48f885c36e6716dff3eb4ba3d31e0a'], 'src/progcons/category_agents.py': ['46eb01b46e3c99e6ac73d6615ccfe7a4913848b46e7915517624e4c7a1fa9659', 'af87d1b1a164d9751dd4ace88da5f07bb7b194f1a865e066194da429e10ae411'], 'src/progcons/reader_briefing_service.py': ['1b04b6cd5593e4be3ba052f10b8503bcd0e4d82a356d932fdab88558aed93f5b', '6eb7920e5529a5dad301a40e3cec118eb94ed32defe5da320f51acf8d742d1db'], 'src/progcons/collection_resume.py': ['b964e773ab40f41d02ce25f97dd6c68e690f490e70f852a5adfbc49084657bec']},
        "verification": {"regression_tests_passed": tests_passed,
                         "verification_scope": "v23_targeted_regression_only_historical_live_and_frontend_fields_inherited",
                         "live_v7_provider_repair": "PASS_from_operator_report_20261021T033232Z",
                         "live_v8_preview_job": "PASS_topic61_job2_record2_from_operator_report_20261021T034637Z",
                         "live_v9_publish_one": "PASS_topic61_182_comments_API_and_home_operator_report_20261021T040350Z",
                         "live_v10_admin_setup": "operator_confirmed_admin_access_no_setup_report_received",
                         "live_v11_progress_fix": "operator_log_reached_framing_full_cycle_not_verified",
                         "live_v12": "not_run_requires_ubuntu_operator_execution",
                         "live_v13": "PASS_update_20261022T053830KST_and_18_ready_topics_5_main_issues_at_0555KST",
                         "live_v14": "operator_screenshot_27_of_27_ready_20261022T064626KST_existing_recovery_only",
                         "live_v15": "operator_report_cycle2_and_cycle3_executed_partial_publication_with_errors",
                         "live_v16": "not_run_requires_ubuntu_operator_execution",
                         "live_v17": "operator_report_installed_workers_not_restarted_from_cycle4_evidence",
                         "live_v18": "not_run_requires_ubuntu_operator_execution",
                         "live_v19": "not_run_requires_ubuntu_operator_execution",
                         "live_v20": "operator_screenshots_scheduler_active_but_full_cycle_not_verified",
                         "live_v21": "operator_log_active_scheduler_157_expired_requests_held_cycle7_interrupted_preanalysis",
                         "live_v22": "operator_evidence_raw_running_orphan_no_collection_recovery_record",
                         "live_v23": "not_run_requires_ubuntu_operator_execution",
                         "full_regression_status": "see_docs/validation/provider-v23/VALIDATION.json",
                         "three_hour_batch_completion_guaranteed": False,
                         "browser_visual_check": "blocked_by_browser_file_url_policy",
                         "frontend_tests_passed": 25,
                         "frontend_runtime_build": "PASS_source_digest_verified",
                         "full_scheduler_cycle_verified": False},
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for relative in [*hashes, "deploy/diagnostics/manifest.json"]:
            info = zipfile.ZipInfo(relative, datetime.now(UTC).timetuple()[:6])
            info.create_system = 3
            info.external_attr = (root / relative).stat().st_mode << 16
            archive.writestr(info, (root / relative).read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(output) as archive:
        if archive.testzip() is not None:
            raise RuntimeError("zip_crc_check_failed")
        for relative, expected in hashes.items():
            if hashlib.sha256(archive.read(relative)).hexdigest() != expected:
                raise RuntimeError("zip_manifest_checksum_mismatch")
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--tests-passed", type=int, required=True)
    args = parser.parse_args()
    if args.tests_passed < 1:
        parser.error("--tests-passed must be the completed regression run's positive count")
    print(build(Path(__file__).resolve().parents[2], args.output.resolve(),
                tests_passed=args.tests_passed))


if __name__ == "__main__":
    main()
