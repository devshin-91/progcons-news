import contextlib
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from secpipe import runner
from secpipe.common import result
from secpipe.modules.vulnerability_scan import summarize

ROOT=Path(__file__).resolve().parents[1]

class Handler(BaseHTTPRequestHandler):
    bad_health=False
    admin_challenge=False
    def log_message(self,*args):
        pass
    def do_GET(self):
        code,payload=403,{}
        if self.path=='/admin' and self.admin_challenge:
            self.send_response(401)
            self.send_header('WWW-Authenticate','Basic realm="admin"')
            self.end_headers()
            return
        if self.path=='/api/health':
            code,payload=200,{'status':'wrong' if self.bad_health else 'ok'}
        elif self.path=='/api/ready':
            code,payload=200,{'status':'ready','database':'ok'}
        elif self.path.startswith('/api/home?briefing_date='):
            code,payload=200,{'feed_date':'2026-10-10','top_issues':[{'topic_id':1}]}
        elif self.path in ('/api/home?ready_only=false','/api/topics?ready_only=false'):
            code,payload=403,{'detail':'공개 조회 API에서는 게시된 데이터만 조회할 수 있습니다.'}
        elif self.path in ('/api/topics/0/analysis','/api/articles/0/analysis'):
            code,payload=404,{'detail':'원본 분석 레코드 조회 API는 제공하지 않습니다.'}
        elif self.path=='/api/topics/1/page':
            code,payload=200,{'topic':{'topic_id':1}}
        elif self.path=='/redirect':
            self.send_response(302);self.send_header('Location','/api/health');self.end_headers();return
        self.send_response(code);self.send_header('Content-Type','application/json');self.end_headers()
        self.wfile.write(json.dumps(payload).encode())
    def do_POST(self):
        self.send_response(503);self.send_header('Content-Type','application/json');self.end_headers()
        self.wfile.write(json.dumps({'detail':'관리 API가 비활성화되어 있습니다.'}).encode())
    do_PUT=do_POST

@contextlib.contextmanager
def server():
    httpd=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=httpd.serve_forever,daemon=True);thread.start()
    try:
        yield f'http://127.0.0.1:{httpd.server_port}'
    finally:
        httpd.shutdown();httpd.server_close();thread.join()

def vendor(number):
    spec=importlib.util.spec_from_file_location(f'verify{number}',ROOT/f'vendor/sec{number}_verify_http.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module

class PipelineTests(unittest.TestCase):
    def test_scanner_empty_is_not_clean(self):
        for payload in ({},{'Results':[]},{'Results':[{'Packages':[]}]}):
            self.assertEqual(summarize(payload,['HIGH'])['status'],'ERROR')
    def test_scanner_gate_and_missing_coverage(self):
        payload={'Results':[{'Packages':[{'Name':'httpx','Version':'1'}],
            'Vulnerabilities':[{'VulnerabilityID':'CVE-test','Severity':'HIGH'}]}]}
        self.assertEqual(summarize(payload,['HIGH'])['status'],'FAIL')
        payload['Results'][0]['Vulnerabilities']=[]
        self.assertEqual(summarize(payload,['HIGH'],{('other','2')})['status'],'WARN')
        self.assertEqual(summarize(payload,['HIGH'],{('httpx','1')})['status'],'PASS')
    def test_status_exit_codes(self):
        for status,expected in [('PASS',0),('FAIL',1),('ERROR',2),('WARN',3),('SKIP',3)]:
            self.assertEqual(runner.exit_code([result(status,'test')]),expected)
        self.assertEqual(runner.exit_code([result('SKIP','test')],strict=True),1)
    def test_dependencies_and_cycles(self):
        x={'modules':[{'id':'child','depends_on':['parent']},{'id':'parent'}]}
        self.assertEqual([m['id'] for m in runner.select(x,'all',['child'])],['parent','child'])
        x['modules'][1]['depends_on']=['child']
        with self.assertRaises(ValueError):runner.select(x,'all',[])
    def test_credentials_rejected_before_execution(self):
        x=json.loads((ROOT/'config/local.example.json').read_text())
        m=json.loads(runner.MANIFEST.read_text())
        for bad in ('http://user:password@example.com','http://example.com?key=x','file:///tmp/test'):
            x['origin']=bad
            with self.assertRaises(ValueError):runner.validate(x,m)
    def test_worker_and_report_on_real_local_http(self):
        with tempfile.TemporaryDirectory() as tmp,server() as origin:
            root=Path(tmp)
            c={'schema_version':1,'project':str(root),'python':sys.executable,'admin_origin':origin}
            cf=root/'config.json';cf.write_text(json.dumps(c))
            manifest=json.loads(runner.MANIFEST.read_text())
            modules=runner.select(manifest,'admin',[])
            Handler.admin_challenge=True
            try:rows=runner.execute(cf,c,manifest,modules,root/'evidence')
            finally:Handler.admin_challenge=False
            self.assertEqual(rows[0]['status'],'PASS')
            report_path=next((root/'evidence').glob('*/report.json'))
            report=json.loads(report_path.read_text())
            self.assertTrue(report['all_selected_passed'])
            for rel,digest in report['evidence_sha256'].items():
                self.assertEqual(hashlib.sha256((report_path.parent/rel).read_bytes()).hexdigest(),digest)
            if os.name=='posix':self.assertEqual(report_path.stat().st_mode & 0o777,0o600)
    def test_missing_prerequisite_skips_child_and_continues(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);cf=root/'config.json';cf.write_text('{}')
            modules=[{'id':'parent','script':'http_read','sec':[],'timeout':1},
                     {'id':'child','script':'external_ports','sec':[],'timeout':1,'depends_on':['parent']},
                     {'id':'independent','script':'os_state','sec':[],'timeout':1}]
            with patch.object(runner,'run_worker',side_effect=[result('FAIL','bad'),result('PASS','ok')]) as worker:
                rows=runner.execute(cf,{}, {'baseline':'test'},modules,root/'out')
            self.assertEqual([r['status'] for r in rows],['FAIL','SKIP','PASS'])
            self.assertEqual(worker.call_count,2)
    def test_http_verifiers_reject_wrong_health_and_accept_denials(self):
        with server() as origin,patch('time.sleep'),contextlib.redirect_stdout(io.StringIO()):
            mod=vendor(6)
            self.assertTrue(mod.verify(origin+'/api','2026-10-10')['passed'])
            Handler.bad_health=True
            try:self.assertFalse(mod.verify(origin+'/api','2026-10-10')['passed'])
            finally:Handler.bad_health=False
    def test_admin_public_path_and_no_redirect(self):
        with server() as origin:
            mod=vendor(5)
            status,headers,body=mod.request(origin,'/api/admin')
            self.assertEqual(status,403)
            with patch('time.sleep'),contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(mod.verify(origin)['passed'])
            status,headers,body=mod.request(origin,'/redirect')
            self.assertEqual(status,302)
    def test_invalid_write_probes(self):
        with tempfile.TemporaryDirectory() as tmp,server() as origin,patch('time.sleep'):
            target=Path(tmp)/'write.json'
            with patch.object(sys,'argv',['verify','--base-url',origin+'/api','--output',str(target)]),contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit) as exc:vendor(1).main()
            self.assertEqual(exc.exception.code,0)
            data=json.loads(target.read_text())
            self.assertEqual(data['request_count'],5)
            self.assertTrue(data['passed'])
    def test_timeout_terminates_worker_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);cf=root/'config.json';cf.write_text('{}')
            proc=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'],start_new_session=True)
            with patch.object(runner.subprocess,'Popen',return_value=proc):
                answer=runner.run_worker({'script':'admin_tunnel','timeout':0.05},cf,root)
            self.assertEqual(answer['status'],'ERROR')
            self.assertIsNotNone(proc.poll())

if __name__=='__main__':unittest.main()
