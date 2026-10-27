import json
from secpipe.common import command, process_status, result

def check(c, out):
    rows=[]
    if set(c['containers']) != {'nginx','redis','db'}:
        return result('ERROR','nginx/redis/db 세 서비스 정책이 필요함')
    for role, policy in c['containers'].items():
        # Docker inspect all fields would leak Config.Env. Read only allowlisted fields.
        raw=command(['docker','inspect','--format','{{json .State}}',policy['name']])
        state=json.loads(raw)
        if not state.get('Running') or int(state['Pid'])<=1:
            rows.append({'service':role,'checks':{'running':False}})
            continue
        s=process_status(int(state['Pid']))
        bindings=json.loads(command(['docker','inspect','--format','{{json .HostConfig.PortBindings}}',policy['name']])) or {}
        checks={
            'uid':list(map(int,s['Uid'].split()))==[policy['uid']]*4,
            'gid':list(map(int,s['Gid'].split()))==[policy['gid']]*4,
            'no_new_privileges':s['NoNewPrivs']=='1',
            'seccomp':s['Seccomp']=='2',
            'effective_caps':int(s['CapEff'],16)==int(policy['cap_eff'],16),
            'bounded_caps':int(s['CapBnd'],16)==int(policy['cap_bnd'],16),
            'ambient_caps':int(s['CapAmb'],16)==0
        }
        if role in ('db','redis'):
            checks['loopback_bindings_only']=all(x.get('HostIp') in ('127.0.0.1','::1') for group in bindings.values() for x in group or [])
            mode=command(['docker','inspect','--format','{{.HostConfig.NetworkMode}}',policy['name']])
            checks['not_host_network']=mode!='host'
        rows.append({'service':role,'checks':checks,'process':s,'bindings':bindings})
    return result('PASS' if all(all(r['checks'].values()) for r in rows) else 'FAIL','컨테이너 실제 권한·seccomp·DB/Redis 바인딩 검사',{'containers':rows,'limits':'IPv4/IPv6 외부 도달성은 external 프로필로 별도 확인'})
