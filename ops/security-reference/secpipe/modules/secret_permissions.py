from pathlib import Path
import stat
import subprocess
from secpipe.common import result

def check(c, out):
    root=Path(c['project'])
    rows=[]
    for name in ('.env','.env.compose'):
        path=root/name
        if not path.exists():
            if name=='.env':
                rows.append({'file':name,'status':'WARN','reason':'환경파일 없음: systemd 외부 환경파일 사용 여부 별도 확인'})
            continue
        mode=stat.S_IMODE(path.stat().st_mode)
        secure=not(mode & 0o137)  # no owner execute, group write/execute, or world permissions
        rows.append({'file':name,'mode':oct(mode),'symlink':path.is_symlink(),'status':'FAIL' if not secure else ('WARN' if path.is_symlink() else 'PASS')})
    if (root/'.git').exists():
        r=subprocess.run(['git','-C',str(root),'ls-files','--','.env','.env.compose'],capture_output=True,text=True,timeout=10)
        rows.append({'file':'git-index','status':'ERROR' if r.returncode else ('FAIL' if r.stdout.strip() else 'PASS'),
                     'tracked_secret_file_count':len(r.stdout.splitlines())})
    else:
        rows.append({'file':'git-index','status':'WARN','reason':'git 이력/현재 index 검사 불가: archive 배포일 수 있음'})
    statuses={r['status'] for r in rows}
    status=next((s for s in ('ERROR','FAIL','WARN') if s in statuses),'PASS')
    return result(status,'환경파일 접근권한·Git 현재 index 검사',{'checks':rows,'limits':'값을 읽거나 저장하지 않음. 과거 Git 이력 및 전체 비밀정보 탐지 스캔은 범위 밖'})
