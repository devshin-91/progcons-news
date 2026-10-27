#!/usr/bin/env python3
"""Install this provider patch with checksums and file backups, or restore it."""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def target(root, relative):
    relative = Path(relative)
    if not relative.parts:
        raise RuntimeError('invalid_patch_path')
    frontend = (str(relative) in {'frontend/src/App.tsx', 'frontend/index.html'}
                or (len(relative.parts) > 2 and relative.parts[:2] == ('frontend', 'dist-runtime')
                    and relative.suffix in {'.html', '.js', '.css', '.json', '.svg', '.png', '.ico', '.woff2'}))
    if relative.is_absolute() or '..' in relative.parts or (relative.parts[0] not in {'src', 'deploy', 'docs', 'tests'} and not frontend):
        raise RuntimeError('invalid_patch_path')
    path = root / relative
    if any(p.is_symlink() for p in [path, *path.parents] if p != root.parent):
        raise RuntimeError('patch_path_uses_symlink')
    return path


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2)+'\n')
    path.chmod(0o600)


def ensure_paused():
    result = subprocess.run(['systemctl', 'is-active', 'progcons-cloud-batch.timer',
                             'progcons-cloud-batch.service', 'progcons-cloud-schedule.service'],
                            text=True, capture_output=True, timeout=10, check=False)
    states = result.stdout.split()
    if len(states) != 3 or any(s not in {'inactive', 'failed', 'unknown'} for s in states):
        raise RuntimeError('pause_batch_timer_and_schedule_services_before_patch_install')


def restore(root, directory):
    plan = json.loads((directory / 'install.json').read_text())
    if plan['root'] != str(root):
        raise RuntimeError('restore_root_does_not_match_install')
    for row in plan['files']:
        path = target(root, row['path'])
        if sha(path) not in {row['before'], row['after']}:
            raise RuntimeError('file_changed_after_install_restore_refused')
        if row['before'] is not None and sha(directory / 'files' / row['path']) != row['before']:
            raise RuntimeError('patch_backup_checksum_mismatch')
    for row in reversed(plan['files']):
        path = target(root, row['path'])
        if row['before'] is None:
            path.unlink(missing_ok=True)
        else:
            shutil.copy2(directory / 'files' / row['path'], path)
    plan['status'] = 'restored'
    write_json(directory / 'install.json', plan)


def install(root, bundle):
    manifest = json.loads((bundle / 'deploy/diagnostics/manifest.json').read_text())
    if manifest.get('version') not in {7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23}:
        raise RuntimeError('unexpected_provider_patch_version')
    for relative, allowed in manifest.get('expected_base_files', {}).items():
        current = sha(target(root, relative))
        if current is not None and current not in {*allowed, manifest['files'].get(relative)}:
            raise RuntimeError('base_source_mismatch:' + relative)
    rows = []
    sources = dict(manifest['files'])
    sources['deploy/diagnostics/manifest.json'] = sha(bundle / 'deploy/diagnostics/manifest.json')
    for relative, expected in sources.items():
        path, source = target(root, relative), target(bundle, relative)
        if sha(source) != expected:
            raise RuntimeError('patch_file_checksum_mismatch')
        if source.suffix == '.py':
            ast.parse(source.read_text(encoding='utf-8'), filename=relative)
        rows.append({'path': relative, 'before': sha(path), 'after': expected})
    directory = root / 'logs/provider-patch' / datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')
    directory.mkdir(parents=True, mode=0o700)
    for row in rows:
        if row['before'] is not None:
            backup = directory / 'files' / row['path']
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / row['path'], backup)
    plan = {'version': 1, 'root': str(root), 'status': 'installing', 'files': rows}
    write_json(directory / 'install.json', plan)
    try:
        for row in rows:
            path = target(root, row['path'])
            if sha(path) != row['before']:
                raise RuntimeError('file_changed_during_install')
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, name = tempfile.mkstemp(prefix='.provider-patch-', dir=path.parent)
            os.close(fd)
            temporary = Path(name)
            try:
                shutil.copy2(bundle / row['path'], temporary)
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
        plan['status'] = 'installed'
        write_json(directory / 'install.json', plan)
    except Exception:
        # Preserve the backup; restore only if no concurrent edits intervened.
        restore(root, directory)
        raise
    return directory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('/home/ubuntu/progcons-news-cloud'))
    parser.add_argument('--restore', type=Path, help='restore files from one install backup directory')
    args = parser.parse_args()
    os.umask(0o077)
    root = args.root.resolve()
    if not (root / 'src/progcons').is_dir():
        parser.error('--root must be an existing ProgCons checkout')
    ensure_paused()
    if args.restore:
        restore(root, args.restore.resolve())
        print('PROVIDER PATCH FILES RESTORED')
    else:
        directory = install(root, Path(__file__).resolve().parents[2])
        print('PROVIDER PATCH INSTALLED')
        print('File backup:', directory)


if __name__ == '__main__':
    main()
