"""Export source and deployment context without environment secrets or databases."""
from __future__ import annotations

import hashlib
import json
import re
import zipfile

from common import OpsError, save_json

TOKEN = re.compile(rb'(?:sk-(?:proj-|ant-)?[A-Za-z0-9_-]{24,}|gsk_[A-Za-z0-9]{24,}|AIza[A-Za-z0-9_-]{30,})')


def source_entries(root):
    selected = {}
    for directory in ('src/progcons', 'deploy/scripts', 'ops', 'frontend/src'):
        base = root / directory
        for path in base.rglob('*'):
            relative = path.relative_to(root)
            if any(part in {'state', '__pycache__', 'tests', 'security-reference'} for part in relative.parts):
                continue
            if path.is_file() and path.suffix in {'.py', '.sh', '.ps1', '.cmd', '.ts', '.tsx', '.css'}:
                if path.is_symlink() or not path.resolve().is_relative_to(root):
                    raise OpsError('source_export_symlink_refused')
                data = path.read_bytes()
                if TOKEN.search(data):
                    raise OpsError('source_export_token_pattern_detected_review_source_before_export')
                selected[relative.as_posix()] = data
    for relative in ('pyproject.toml', 'ci/constraints.txt', 'frontend/package.json',
                     'frontend/package-lock.json', 'frontend/dist-runtime/build-info.json',
                     'ops/SOURCE_REGISTRY.json', 'ops/RUNBOOK_KO.md', 'ops/HANDOFF_KO.md',
                     'ops/MULTIPLATFORM_KO.md', 'ops/client.example.json',
                     'ops/cloud.example.json', 'ops/pipeline.json',
                     'config/sources.yaml', '.gitattributes',
                     '.github/workflows/ops-portability.yml'):
        p = root / relative
        if p.is_file() and not p.is_symlink():
            data = p.read_bytes()
            if TOKEN.search(data):
                raise OpsError('source_export_token_pattern_detected')
            selected[relative] = data
    return selected


def export(root, out):
    entries = source_entries(root)
    manifest = {'root': str(root), 'tool_version': 28,
        'actual_source_files': {k: {'sha256': hashlib.sha256(v).hexdigest(), 'size_bytes': len(v)}
                                for k, v in entries.items()},
        'excluded': ['.env', '.env.worker', '.env.compose', 'ops/client.json',
                     'ops/cloud.json', 'private keys', 'passwords', 'databases', 'original article/comment logs'],
        'state_and_paid_outcomes': 'not included; use the explicit per-cycle evidence command for current status',
        'all_analysis_complete': 'not_asserted'}
    try:
        from progcons.config import PROJECT_ROOT
        if PROJECT_ROOT.resolve() != root.resolve():
            raise ValueError('different_installed_checkout')
        from progcons.worker_settings import read_worker_settings
        settings = read_worker_settings()
        fields = ('llm_routing_mode', 'llm_latency_policy_enabled', 'llm_free_total_seconds',
            'llm_free_total_attempts', 'llm_comment_part_size', 'llm_openai_direct_enabled',
            'llm_paid_backup_enabled', 'llm_paid_backup_daily_request_limit',
            'manager_shared_discovery_enabled', 'manager_cycle_hours',
            'category_agent_timeout_minutes', 'manager_cycle_grace_minutes',
            'manager_cycle_reserve_minutes', 'analysis_dispatch_cutoff_enabled')
        manifest['safe_worker_settings'] = {k: getattr(settings, k) for k in fields}
    except (ImportError, OSError, ValueError, RuntimeError):
        manifest['safe_worker_settings'] = 'unavailable; source export remains usable'
    save_json(out / 'handoff-manifest.json', manifest)
    target = out / 'progcons-current-source-context.zip'
    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, data in sorted(entries.items()):
            archive.writestr('source/' + name, data)
        archive.writestr('HANDOFF_MANIFEST.json', json.dumps(manifest, ensure_ascii=False, indent=2))
    target.chmod(0o600)
    print('Source/context export: ' + str(target))
    return target
