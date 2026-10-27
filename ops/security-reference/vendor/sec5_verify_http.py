#!/usr/bin/env python3
"""Read-only admin exposure check; no credentials, redirects or write requests."""
import argparse
import http.client
import json
import os
from pathlib import Path
import time
from urllib.parse import urlsplit

PATHS=(
    '/admin','/admin/','/admin/status','/admin/heartbeat',
    '/api/admin','/api/admin/','/api/admin/status','/api/admin/heartbeat',
    '/api/%61dmin','/api//admin/status','/api/./admin/heartbeat',
    '/api/admin%2fstatus',
)


def request(base,path):
    url=urlsplit(base)
    if url.scheme not in ('http','https') or not url.hostname or url.username or url.password or url.path not in ('','/') or url.query or url.fragment:
        raise ValueError('base-url must be an HTTP(S) origin without credentials or path')
    connection=(http.client.HTTPSConnection if url.scheme=='https' else http.client.HTTPConnection)(url.hostname,url.port or (443 if url.scheme=='https' else 80),timeout=10)
    try:
        connection.request('GET',path,headers={'Connection':'close'})
        response=connection.getresponse()
        status=response.status
        # Limit captured output; never send credentials or follow redirects.
        body=response.read(4096).decode('utf-8',errors='replace')
        return status,dict(response.getheaders()),body
    finally:connection.close()


def verify(base):
    rows=[]
    for i,path in enumerate(('/api/health','/api/ready')+PATHS):
        expected=200 if i<2 else 403
        try:
            status,headers,body=request(base,path)
            passed=status==expected
            if i<2:
                payload=json.loads(body)
                passed=passed and isinstance(payload,dict) and payload.get('status')==('ok' if i==0 else 'ready')
                if i==1:passed=passed and payload.get('database')=='ok'
            else:
                passed=passed and not any(k.lower()=='www-authenticate' for k in headers)
            row=dict(path=path,status=status,expected=expected,passed=passed)
        except (OSError,ValueError,http.client.HTTPException) as exc:
            row=dict(path=path,status=None,expected=expected,passed=False,error=type(exc).__name__)
        rows.append(row);print(json.dumps(row),flush=True)
        if i<1+len(PATHS):time.sleep(float(os.environ.get('SECPIPE_INTERVAL', '1.1')))
    return {'base_url':base,'requests':rows,'passed':all(x['passed'] for x in rows)}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--base-url',required=True);p.add_argument('--output',type=Path,required=True)
    args=p.parse_args();report=verify(args.base_url)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,indent=2)+'\n')
    print('PASS' if report['passed'] else 'FAIL')
    raise SystemExit(0 if report['passed'] else 1)


if __name__=='__main__':main()
