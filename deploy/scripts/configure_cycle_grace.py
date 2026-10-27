#!/usr/bin/env python3
"""Back up and atomically change only the worker cycle timing settings."""
from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path

KEYS = ('CATEGORY_AGENT_TIMEOUT_MINUTES', 'MANAGER_CYCLE_GRACE_MINUTES', 'MANAGER_CYCLE_RESERVE_MINUTES')


def update_worker(root, target=180, grace=150, reserve=30, *, apply=False):
    if not (1 <= target <= 360 and 0 <= grace <= 360 and 5 <= reserve <= 60):
        raise ValueError('invalid_target_grace_reserve')
    path = root / '.env.worker'
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise ValueError('worker_file_missing_or_not_private')
    original = path.read_bytes()
    overrides = dict(zip(KEYS, (target, grace, reserve)))
    lines = [line for line in original.decode('utf-8').splitlines()
             if not (match := re.match(r'^\s*(?:export\s+)?([A-Za-z_][A-Za-z_0-9]*)\s*=', line))
             or match[1].upper() not in overrides]
    contents = ('\n'.join(lines) + '\n' + '\n'.join(f'{k}={v}' for k, v in overrides.items()) + '\n').encode()
    report = {'mode': 'apply' if apply else 'plan', 'settings': overrides, 'changed': contents != original}
    if not apply or contents == original:
        return report
    backup = root / 'logs/provider-v19' / datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')
    backup.mkdir(parents=True, mode=0o700)
    saved = backup / 'worker-before.env'
    fd = os.open(saved, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(original)
    fd, temporary = tempfile.mkstemp(prefix='.worker-grace-', dir=root)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        if path.read_bytes() != original:
            raise RuntimeError('worker_file_changed_during_configuration')
        Path(temporary).replace(path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return {**report, 'backup': str(saved)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument('--target-minutes', type=int, default=180)
    parser.add_argument('--grace-minutes', type=int, default=150)
    parser.add_argument('--reserve-minutes', type=int, default=30)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    print(json.dumps(update_worker(args.root.resolve(), args.target_minutes, args.grace_minutes,
                                   args.reserve_minutes, apply=args.apply), indent=2))


if __name__ == '__main__':
    main()
