import errno
import ipaddress
import socket
from urllib.parse import urlsplit
from secpipe.common import result

ALLOWED={8000,5432,6379,8081,8787}

def check(c, out):
    host=c.get('external_host')
    if not host or c.get('external_observer') is not True:
        return result('WARN','별도 점검 PC의 external_host/external_observer 설정 필요')
    if urlsplit(c.get('origin','')).hostname != host:
        return result('ERROR','origin과 external_host는 같은 호스트여야 함')
    ports=c.get('external_ports',[])
    if not ports or not set(ports)<=ALLOWED:
        return result('ERROR','고정 점검 포트 목록(8000/5432/6379/8081/8787) 확인 필요')
    rows=[]
    for port in ports:
        addresses=set((af,sa) for af,st,proto,canon,sa in socket.getaddrinfo(host,port,type=socket.SOCK_STREAM))
        for af,sa in addresses:
            if ipaddress.ip_address(sa[0]).is_loopback:
                return result('ERROR','external_host는 loopback이 될 수 없음')
            with socket.socket(af,socket.SOCK_STREAM) as sock:
                sock.settimeout(2)
                try:
                    code=sock.connect_ex(sa)
                except OSError as exc:
                    code=exc.errno
            outcome='open' if code==0 else ('refused' if code in (errno.ECONNREFUSED,10061) else 'unconfirmed')
            rows.append({'address':sa[0],'port':port,'outcome':outcome})
    status='FAIL' if any(r['outcome']=='open' for r in rows) else ('WARN' if any(r['outcome']=='unconfirmed' for r in rows) else 'PASS')
    return result(status,'고정 내부 포트의 외부 TCP 도달성 검사',{'probes':rows,'limits':'timeout/unreachable은 방화벽 차단으로 확정하지 않음. 반환된 IPv4/IPv6 주소만 검사'})
