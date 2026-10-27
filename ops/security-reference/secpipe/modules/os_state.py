import re
import time
from pathlib import Path
from secpipe.common import command, result

def check(c, out):
    # No apt update/upgrade, service restart, reboot or firewall mutation.
    plan=command(['apt-get','--simulate','--with-new-pkgs','upgrade'],45)
    numbers=re.search(r'(\d+) upgraded, (\d+) newly installed, (\d+) to remove and (\d+) not upgraded',plan)
    if not numbers:
        return result('ERROR','APT 시뮬레이션 결과를 해석할 수 없음')
    counts=list(map(int,numbers.groups()))
    failed=command(['systemctl','list-units','--state=failed','--no-legend','--no-pager'])
    # Success stamp is not guaranteed on every installation; do not infer freshness from directory mtime.
    stamp=Path('/var/lib/apt/periodic/update-success-stamp')
    age=round((time.time()-stamp.stat().st_mtime)/3600,2) if stamp.is_file() else None
    evidence={'upgraded':counts[0],'new':counts[1],'removed':counts[2],'not_upgraded':counts[3],
              'failed_unit_count':len([x for x in failed.splitlines() if x.strip()]),
              'reboot_required':Path('/var/run/reboot-required').exists(),'apt_metadata_age_hours':age,
              'limits':'전체 업데이트 후보이며 보안 업데이트 전용 집계가 아님. apt update는 실행하지 않음'}
    warn=any(counts) or evidence['failed_unit_count'] or evidence['reboot_required'] or age is None or age>24
    return result('WARN' if warn else 'PASS','OS 대기 업데이트·실패 유닛·재부팅·APT 메타데이터 시각 검사',evidence)
