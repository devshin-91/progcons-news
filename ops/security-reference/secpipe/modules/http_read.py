from secpipe.common import result
from secpipe.http_adapter import verify

def check(c, out):
    if not c.get('origin'):
        return result('ERROR','공개 origin 설정 필요')
    rows=[verify(c,out,5),verify(c,out,6)]
    status='ERROR' if any(x['status']=='ERROR' for x in rows) else ('PASS' if all(x['status']=='PASS' for x in rows) else 'FAIL')
    return result(status,'공개 관리자·게시/미게시 데이터 경계 검사',{'checks':rows,'limits':'GET만 사용. 공개 데이터가 없는 날짜는 PASS로 처리하지 않음'})
