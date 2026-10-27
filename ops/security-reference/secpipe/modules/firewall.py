import json
from secpipe.common import command, result

def check(c, out):
    fw=json.loads(command(['python3',c['firewall_checker'],'--check']))
    passed=fw.get('mode')=='check' and fw.get('change_needed') is False and fw.get('warning') is None
    return result('PASS' if passed else 'FAIL','호스트 IPv4 API 방화벽의 목표 정책 일치 여부',
                  {'mode':fw.get('mode'),'change_needed':fw.get('change_needed'),'warning_present':fw.get('warning') is not None,
                   'limits':'호스트 API INPUT 전용. Docker published ports/IPv6/클라우드 방화벽은 별도'})
