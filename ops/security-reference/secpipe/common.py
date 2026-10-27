import json
import os
import subprocess
from pathlib import Path

STATUSES = {'PASS', 'FAIL', 'WARN', 'ERROR', 'SKIP'}

def result(status, summary, evidence=None):
    assert status in STATUSES
    return {'status': status, 'summary': summary, 'evidence': evidence or {}}

def command(argv, timeout=30):
    # Never store raw stderr/stdout in reports: commands can expose credentials.
    completed = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=dict(os.environ, LC_ALL='C'))
    if completed.returncode:
        raise RuntimeError('command failed: ' + Path(str(argv[0])).name)
    return completed.stdout.strip()

def process_status(pid):
    fields = dict(line.split(':', 1) for line in Path(f'/proc/{pid}/status').read_text().splitlines() if ':' in line)
    names = ('Uid','Gid','Groups','CapEff','CapBnd','CapAmb','NoNewPrivs','Seccomp')
    return {k: fields[k].strip() for k in names}

def private_json(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
