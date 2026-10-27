import http.client
from urllib.parse import urlsplit
from secpipe.common import result

def check(c, out):
    origin=c.get('admin_origin')
    if not origin:
        return result('WARN','admin_origin에 SSH 터널 loopback 주소 설정 필요')
    u=urlsplit(origin)
    if u.scheme!='http' or u.hostname not in ('127.0.0.1','::1','localhost') or u.username or u.password or u.path not in ('','/') or u.query or u.fragment:
        return result('ERROR','admin_origin은 자격증명 없는 HTTP loopback origin이어야 함')
    con=http.client.HTTPConnection(u.hostname,u.port or 18000,timeout=5)
    try:
        con.request('GET','/admin',headers={'Connection':'close'})
        response=con.getresponse()
        code=response.status
        challenge=response.getheader('WWW-Authenticate','').lower().startswith('basic')
    finally:
        con.close()
    if code==503:
        return result('FAIL','관리자 미설정 또는 일시 불가(503): 비밀번호 설정/서비스 확인 필요')
    return result('PASS' if code==401 and challenge else 'FAIL','터널 관리자 경로의 무인증 Basic 인증 요구 검사',
                  {'http_status':code,'basic_challenge':challenge,'limits':'암호를 전송하지 않음. 올바른 암호 로그인·오인증 거부·관리 기능은 수동 확인 필요'})
