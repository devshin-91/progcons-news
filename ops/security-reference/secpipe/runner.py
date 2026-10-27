import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
from secpipe.common import STATUSES, private_json, result

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / 'secpipe/pipeline.json'
PROFILES = ('host', 'inventory', 'web', 'external', 'regression', 'scans', 'admin', 'all')

def validate(config, manifest):
    if config.get('schema_version') != 1 or manifest.get('schema_version') != 1:
        raise ValueError('schema_version must be 1')
    for key in ('project', 'python'):
        if not isinstance(config.get(key), str) or not Path(config[key]).is_absolute():
            raise ValueError(key + ' must be an absolute path')
    origin = config.get('origin')
    if origin:
        from urllib.parse import urlsplit
        p = urlsplit(origin)
        if p.scheme not in ('http', 'https') or not p.hostname or p.username or p.password or p.query or p.fragment or p.path not in ('','/'):
            raise ValueError('origin must be HTTP(S) origin without credentials/path/query')
        p.port
    if not 1 <= config.get('request_interval', 1.1) <= 30:
        raise ValueError('request_interval must be between 1 and 30')
    from datetime import date
    if config.get('briefing_date'):
        date.fromisoformat(config['briefing_date'])
    ids = set()
    for module in manifest['modules']:
        if not re.fullmatch(r'[a-z][a-z0-9-]*', module['id']) or module['id'] in ids:
            raise ValueError('invalid/duplicate module id')
        if not re.fullmatch(r'[a-z][a-z0-9_]*', module['script']):
            raise ValueError('invalid module script')
        if not 1 <= module['timeout'] <= 3600:
            raise ValueError('invalid timeout')
        ids.add(module['id'])
    if any(d not in ids for m in manifest['modules'] for d in m.get('depends_on', [])):
        raise ValueError('unknown dependency')

def select(manifest, profile, only):
    modules = {m['id']: m for m in manifest['modules']}
    wanted = set(only) if only else {m['id'] for m in modules.values() if profile == 'all' or profile in m['profiles']}
    if wanted - modules.keys():
        raise ValueError('unknown module')
    ordered, visiting, visited = [], set(), set()
    def visit(key):
        if key in visiting:
            raise ValueError('dependency cycle')
        if key in visited:
            return
        visiting.add(key)
        for dependency in modules[key].get('depends_on', []):
            visit(dependency)
        visiting.remove(key)
        visited.add(key)
        ordered.append(modules[key])
    for key in modules:
        if key in wanted:
            visit(key)
    return ordered

def exit_code(rows, strict=False):
    statuses = {row['status'] for row in rows}
    if 'ERROR' in statuses:
        return 2
    if 'FAIL' in statuses or (strict and statuses & {'WARN', 'SKIP'}):
        return 1
    # WARN/SKIP never return a green exit in default mode either.
    return 3 if statuses & {'WARN', 'SKIP'} else 0

def run_worker(module, config_file, directory):
    target = directory / 'result.json'
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', PYTHONPATH=str(ROOT))
    # Do not capture potentially sensitive command logs; modules return allowlisted evidence.
    proc = subprocess.Popen([sys.executable, '-m', 'secpipe.worker', module['script'], str(config_file), str(directory), str(target)],
                            env=env, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=(os.name == 'posix'))
    try:
        proc.wait(timeout=module['timeout'])
    except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
        try:
            if os.name == 'posix':
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        except ProcessLookupError:
            pass
        proc.wait()
        if isinstance(exc, KeyboardInterrupt):
            raise
        return result('ERROR', '점검 제한시간 초과')
    if proc.returncode or not target.is_file():
        return result('ERROR', '점검 프로세스가 정상 결과를 반환하지 않음')
    answer = json.loads(target.read_text())
    if answer.get('status') not in STATUSES or not isinstance(answer.get('summary'), str):
        return result('ERROR', '잘못된 모듈 결과 형식')
    return answer

def execute(config_file, config, manifest, modules, output):
    output.mkdir(parents=True, exist_ok=True)
    # Each run gets a new private directory. Never overwrite previous evidence.
    run_dir = Path(tempfile.mkdtemp(prefix=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ-'), dir=output))
    rows, finished = [], {}
    for module in modules:
        directory = run_dir / module['id']
        directory.mkdir(mode=0o700)
        start = time.monotonic()
        blocked = [x for x in module.get('depends_on', []) if finished[x]['status'] != 'PASS']
        if blocked:
            answer = result('SKIP', '선행 점검 미통과', {'blocked_by': blocked})
        else:
            answer = run_worker(module, config_file, directory)
        row = dict(answer, id=module['id'], sec=module['sec'], duration_seconds=round(time.monotonic()-start, 3))
        rows.append(row)
        finished[module['id']] = row
        print(f"[{row['status']}] {module['id']}: {row['summary']}", flush=True)
        # Crash checkpoint; final report remains separate.
        private_json(run_dir / f"{len(rows):02d}-checkpoint.json", row)
    files = {}
    for path in sorted(run_dir.rglob('*')):
        if path.is_file():
            files[str(path.relative_to(run_dir))] = hashlib.sha256(path.read_bytes()).hexdigest()
    report = {'schema_version':1, 'baseline':manifest['baseline'], 'captured_at':datetime.now(timezone.utc).isoformat(),
              'config_sha256':hashlib.sha256(config_file.read_bytes()).hexdigest(),
              'pipeline_sha256':hashlib.sha256(MANIFEST.read_bytes()).hexdigest(),
              'code_sha256':{str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for base in ('secpipe','vendor') for p in sorted((ROOT/base).rglob('*.py'))},
              'selection':[m['id'] for m in modules], 'all_selected_passed':all(r['status']=='PASS' for r in rows),
              'counts':dict(Counter(r['status'] for r in rows)), 'results':rows,
              'limits':['선택한 모듈과 해당 실행 위치의 관찰 결과만 포함', '관리자 로그인 성공·전체 침투시험·클라우드 NSG/SG 정책 확인은 별도'],
              'evidence_sha256':files}
    private_json(run_dir / 'report.json', report)
    lines = ['# Prog/Cons 보안 점검', '', '기준: ' + manifest['baseline'], '',
             '선택한 점검 전체 통과: ' + str(report['all_selected_passed']), '',
             '| 모듈 | 판정 | 내용 |', '|---|---|---|']
    for row in rows:
        summary = row['summary'].replace('|', '/').replace('\n', ' ')
        lines.append(f"| {row['id']} | {row['status']} | {summary} |")
    lines += ['', '전체 시스템 안전 판정이 아닙니다. 상세 증거와 미점검 범위는 report.json을 확인하세요.', '']
    fd = os.open(run_dir / 'report.md', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as stream:
        stream.write('\n'.join(lines))
    print('REPORT: ' + str(run_dir / 'report.json'))
    return rows

def main():
    os.umask(0o077)
    p = argparse.ArgumentParser(description='기존 SEC 기준을 모듈 단위로 점검합니다. 기본은 실행 계획만 출력합니다.')
    p.add_argument('--config', required=True, type=Path)
    p.add_argument('--profile', choices=PROFILES, default='host')
    p.add_argument('--only', action='append', default=[], help='module id; repeatable, dependencies included')
    p.add_argument('--run', action='store_true')
    p.add_argument('--strict', action='store_true', help='WARN/SKIP도 exit 1 (기본은 exit 3)')
    p.add_argument('--output', type=Path, default=Path('evidence'))
    a = p.parse_args()
    try:
        cf = a.config.resolve()
        config = json.loads(cf.read_text())
        manifest = json.loads(MANIFEST.read_text())
        validate(config, manifest)
        modules = select(manifest, a.profile, a.only)
        if not a.run:
            print(json.dumps({'mode':'plan', 'baseline':manifest['baseline'], 'modules':modules}, ensure_ascii=False, indent=2))
            return 0
        # Freeze configuration for the whole run; remove the private copy afterwards.
        with tempfile.TemporaryDirectory(prefix='secpipe-config-') as tmp:
            snapshot = Path(tmp) / 'config.json'
            private_json(snapshot, config)
            rows = execute(snapshot, config, manifest, modules, a.output.resolve())
        return exit_code(rows, a.strict)
    except KeyboardInterrupt:
        print('STOPPED: 실행을 중단했습니다. 완료된 모듈의 체크포인트는 유지됩니다.', file=sys.stderr)
        return 130
    except (OSError, ValueError, KeyError, TypeError):
        print('ERROR: 설정/파이프라인/출력 경로를 확인하세요.', file=sys.stderr)
        return 2

if __name__ == '__main__':
    raise SystemExit(main())
