from pathlib import Path
from secpipe.common import command, process_status, result

def check(c, out):
    if not (Path(c['project'])/'src/progcons/api.py').is_file():
        return result('ERROR','대상 프로젝트 API 소스 없음')
    props = command(['systemctl','show',c['api_service'],'-p','MainPID','-p','NoNewPrivileges','-p','ProtectSystem','-p','ProtectHome','-p','PrivateTmp']).splitlines()
    props = dict(line.split('=',1) for line in props if '=' in line)
    pid = int(props['MainPID'])
    if pid <= 1:
        return result('FAIL','API 실행 PID 없음')
    s = process_status(pid)
    options = command(['nsenter','-t',str(pid),'-m','--','findmnt','-T',str(Path(c['project'])/'src/progcons/api.py'),'-n','-o','OPTIONS'])
    checks = {
        'uid':list(map(int,s['Uid'].split())) == [c['api_uid']]*4,
        'gid':list(map(int,s['Gid'].split())) == [c['api_gid']]*4,
        'groups':set(map(int,s['Groups'].split())) == set(c['api_groups']),
        'no_new_privileges':s['NoNewPrivs']=='1' and props.get('NoNewPrivileges')=='yes',
        'no_capabilities':int(s['CapEff'],16)==int(s['CapAmb'],16)==0,
        'read_only_source':'ro' in options.split(','),
        'protect_system':props.get('ProtectSystem')=='strict',
        'protect_home':props.get('ProtectHome')=='read-only',
        'private_tmp':props.get('PrivateTmp')=='yes'
    }
    return result('PASS' if all(checks.values()) else 'FAIL','API 실제 계정·권한·소스 마운트 검사',{'checks':checks,'process':s,'mount_options':options})
