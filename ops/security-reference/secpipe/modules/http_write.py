from secpipe.common import result
from secpipe.http_adapter import verify

def check(c, out):
    if not c.get('origin'):
        return result('ERROR','공개 origin 설정 필요')
    return verify(c,out,1)
