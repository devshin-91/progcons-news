#!/usr/bin/env python3
"""Enable v21 dispatch cutoff and cheap secondary-category admission atomically."""
from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path

VALUES = {'ANALYSIS_DISPATCH_CUTOFF_ENABLED': 'true', 'SECONDARY_ANALYSIS_GATE_ENABLED': 'true',
          'SECONDARY_MIN_ARTICLES': '5', 'SECONDARY_MIN_PUBLISHERS': '3', 'SECONDARY_TOPICS_PER_CYCLE': '2'}


def configure(root, *, apply=False):
    path = root / '.env.worker'
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise ValueError('worker_file_missing_or_not_private')
    original = path.read_bytes()
    lines = [line for line in original.decode().splitlines()
             if not (match := re.match(r'^\s*(?:export\s+)?([A-Za-z_][A-Za-z_0-9]*)\s*=', line))
             or match[1].upper() not in VALUES]
    updated = ('\n'.join(lines) + '\n' + '\n'.join(k+'='+v for k,v in VALUES.items()) + '\n').encode()
    report = {'mode': 'apply' if apply else 'plan', 'settings': VALUES, 'changed': updated != original}
    if not apply or updated == original:
        return report
    directory = root / 'logs/provider-v21' / datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')
    directory.mkdir(parents=True, mode=0o700)
    backup = directory / 'worker-before.env'
    fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as f:
        f.write(original)
    fd, temp = tempfile.mkstemp(prefix='.dispatch-policy-', dir=root)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(updated)
            f.flush()
            os.fsync(f.fileno())
        if path.read_bytes() != original:
            raise RuntimeError('worker_file_changed_during_configuration')
        Path(temp).replace(path)
    finally:
        Path(temp).unlink(missing_ok=True)
    return {**report, 'backup': str(backup)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    print(json.dumps(configure(args.root.resolve(), apply=args.apply), indent=2))


if __name__ == '__main__':
    main()
