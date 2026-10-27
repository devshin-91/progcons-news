import json
import os
from pathlib import Path
import subprocess
import sys
import time
from secpipe.common import result

ROOT=Path(__file__).resolve().parents[1]

def verify(c, out, number):
    args=[sys.executable,str(ROOT/f'vendor/sec{number}_verify_http.py'),'--base-url',c['origin'].rstrip('/')+('' if number==5 else '/api'),'--output',str(out/f'sec{number}.json')]
    if number==6:
        if not c.get('briefing_date'):
            return result('ERROR','실제 게시 데이터가 있는 briefing_date 설정 필요')
        args+=['--briefing-date',c['briefing_date']]
    time.sleep(c.get('request_interval',1.1))
    r=subprocess.run(args,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                     env=dict(os.environ,SECPIPE_INTERVAL=str(c.get('request_interval',1.1))))
    path=out/f'sec{number}.json'
    if not path.is_file():
        return result('ERROR','HTTP 검증기가 결과를 생성하지 못함')
    payload=json.loads(path.read_text())
    rows=payload.get('requests',payload.get('checks',[]))
    passed=r.returncode==0 and payload.get('passed') is True and bool(rows)
    return result('PASS' if passed else 'FAIL',f'SEC-{number:02d} HTTP 경계 검사',{'request_count':len(rows),'report':path.name})
