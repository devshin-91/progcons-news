import os
from pathlib import Path
import re
import subprocess
from secpipe.common import result

TESTS=('test_write_api_security.py','test_public_read_security.py','test_public_http_security.py')

def check(c, out):
    rows=[]
    for name in TESTS:
        if not (Path(c['project'])/'tests'/name).is_file():
            rows.append({'test':name,'status':'ERROR','reason':'required test missing'})
            continue
        r=subprocess.run([c['python'],'-m','unittest','discover','-s','tests','-p',name,'-v'],
                         cwd=c['project'],capture_output=True,text=True,timeout=50,
                         env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1'))
        match=re.search(r'Ran (\d+) tests?',r.stderr)
        n=int(match.group(1)) if match else 0
        skips=re.search(r'skipped=(\d+)',r.stderr)
        skipped=int(skips.group(1)) if skips else 0
        rows.append({'test':name,'exit_code':r.returncode,'test_count':n,'skipped':skipped,
                     'status':'FAIL' if r.returncode else ('WARN' if not n or skipped else 'PASS')})
    statuses={r['status'] for r in rows}
    status=next((s for s in ('ERROR','FAIL','WARN') if s in statuses),'PASS')
    return result(status,'쓰기/공개 읽기/수집 SSRF 격리 회귀',{'tests':rows,'limits':'프로젝트의 신뢰한 테스트 코드 실행. 테스트 임시 파일 가능. 실제 수집·LLM·운영 DB 정상 쓰기 성공은 별도'})
