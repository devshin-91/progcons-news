"""Runtime decisions, configuration privacy, rollback, and actual HTTP health contracts."""
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from run_app import (
    RUNTIME_SETTINGS,
    Runtime,
    RuntimeErrorDetail,
    http_probe,
    project_processes,
    source_digest,
    version_supported,
)


class RuntimeTest(unittest.TestCase):
    def runtime(self,path):
        r=Runtime(Path(path),timeout=1);r.calls=[]
        def command(args,**kwargs):
            r.calls.append(list(args));return subprocess.CompletedProcess(args,0,'','')
        r.command=command
        return r

    def test_existing_single_process_is_reused_and_restart_is_explicit(self):
        with tempfile.TemporaryDirectory() as path:
            r=self.runtime(path)
            processes={'api':[{'pid':4,'args':['python','-m','uvicorn','progcons.api:app','--host','0.0.0.0']}],'ui':[]}
            with patch('run_app.project_processes',return_value=processes):
                self.assertEqual(r.ensure_process('api'),'reused');self.assertEqual(r.calls,[])
                self.assertEqual(r.ensure_process('api',True),'restarted')
            self.assertEqual(r.calls[-1][-2:],['restart','api'])

    def test_zero_process_starts_instead_of_restart(self):
        with tempfile.TemporaryDirectory() as path:
            r=self.runtime(path)
            with patch('run_app.project_processes',return_value={'api':[],'ui':[]}),patch('run_app.port_open',return_value=False):
                self.assertEqual(r.ensure_process('api'),'started');self.assertEqual(r.ensure_process('ui'),'started')
            self.assertEqual(r.calls[0][2:4],['start','api'])
            self.assertIn('0.0.0.0',r.calls[0]);self.assertIn('--root-path',r.calls[0])

    def test_duplicate_foreign_listener_and_loopback_are_rejected(self):
        with tempfile.TemporaryDirectory() as path:
            r=self.runtime(path)
            with patch('run_app.project_processes', return_value={'api': [{}, {}], 'ui': []}), self.assertRaisesRegex(RuntimeErrorDetail, 'Multiple'):
                r.ensure_process('api')
            with patch('run_app.project_processes', return_value={'api': [], 'ui': []}), patch('run_app.port_open', return_value=True), self.assertRaisesRegex(RuntimeErrorDetail, 'unrecognized'):
                r.ensure_process('api')
            with patch('run_app.project_processes', return_value={'api': [{'pid': 4, 'args': ['python', '--host=127.0.0.1']}], 'ui': []}), self.assertRaisesRegex(RuntimeErrorDetail, 'loopback'):
                r.ensure_process('api')
            self.assertEqual(r.calls,[])

    def test_proc_scan_ignores_other_checkout_and_handles_namespace_pid(self):
        with tempfile.TemporaryDirectory() as path:
            root=Path(path)/'project';root.mkdir();other=Path(path)/'other';other.mkdir()
            proc=Path(path)/'proc';proc.mkdir()
            for pid,cwd in ((101,root),(102,other)):
                p=proc/str(pid);p.mkdir();(p/'cwd').symlink_to(cwd,target_is_directory=True)
                (p/'cmdline').write_bytes(b'python\0-m\0uvicorn\0progcons.api:app\0--host\00.0.0.0\0')
                (p/'status').write_text(f'State:\tS\nNSpid:\t{pid}\t{pid+1000}\n')
            self.assertEqual([p['pid'] for p in project_processes(root,proc)['api']],[1101])

    def test_node_versions_and_build_metadata_source_match(self):
        self.assertFalse(version_supported('v22.11.0'));self.assertTrue(version_supported('v22.12.0'))
        self.assertTrue(version_supported('v24.0.0'));self.assertFalse(version_supported('not-node'))
        frontend=Path(__file__).resolve().parents[1]/'frontend'
        info=frontend/'dist-runtime/build-info.json'
        if info.is_file():self.assertEqual(json.loads(info.read_text())['source_sha256'],source_digest(frontend))

    def test_matching_prebuilt_assets_require_no_node_install(self):
        with tempfile.TemporaryDirectory() as path:
            root=Path(path);front=root/'frontend';(front/'dist-runtime').mkdir(parents=True)
            for folder in ('src','public','scripts'):(front/folder).mkdir()
            (front/'package.json').write_text('{}');(front/'dist-runtime/index.html').write_text('app')
            (front/'dist-runtime/build-info.json').write_text(json.dumps({'build_kind':'frontend-runtime','source_sha256':source_digest(front),'settings':RUNTIME_SETTINGS}))
            r=self.runtime(root)
            with patch('run_app.shutil.which',return_value=None):self.assertEqual(r.build(),'bundled build verified')
            self.assertEqual(r.calls,[])

    def test_windows_node_is_rejected_before_npm_execution(self):
        with tempfile.TemporaryDirectory() as path:
            root=Path(path);front=root/'frontend';front.mkdir()
            for folder in ('src','public','scripts'):(front/folder).mkdir()
            r=self.runtime(root)
            def command(args,**kwargs):r.calls.append(args);return subprocess.CompletedProcess(args,0,'win32' if '-p' in args else 'v24.0.0','')
            r.command=command
            with patch('run_app.shutil.which', return_value='/mnt/c/node.exe'), self.assertRaisesRegex(RuntimeErrorDetail, 'Linux Node'):
                r.build()
            self.assertFalse(any(args[0]=='npm' for args in r.calls))

    def test_compose_environment_and_inspect_contents_are_not_logged(self):
        with tempfile.TemporaryDirectory() as path:
            r=Runtime(Path(path))
            with patch('run_app.subprocess.run',return_value=subprocess.CompletedProcess([],0,'secret-password','')):
                r.command(['docker','compose','config','--format','json'])
                r.command(['docker','inspect','container'])
            self.assertNotIn('secret-password',(Path(path)/'logs/runtime-start.log').read_text())

    def test_layout_recognized_by_compose_label_even_if_mounts_are_rewritten(self):
        with tempfile.TemporaryDirectory() as path:
            r=self.runtime(path)
            data=[{'Mounts':[],'Config':{'Labels':{'com.docker.compose.project.config_files':'/x/compose.yaml,/x/compose.frontend-ab.yaml'}}}]
            r.command=lambda args,**kwargs:subprocess.CompletedProcess(args,0,json.dumps(data) if 'inspect' in args else 'id','')
            self.assertEqual(r.current_layout(),'ab')

    def test_health_failure_restores_ab_layout_without_changing_saved_state(self):
        with tempfile.TemporaryDirectory() as path:
            r=self.runtime(path);r.state_path.parent.mkdir();r.state_path.write_text('{"mode":"streamlit"}')
            r.current_layout=lambda:'ab';r.build=lambda *_:'verified';r.http_port=lambda:80
            r.containers_ready=lambda:True;r.ensure_process=lambda *_:'reused'
            def wait(description,predicate):
                if description.startswith('Nginx'):raise RuntimeErrorDetail('proxy failed')
            r.wait=wait
            with patch('run_app.importlib.util.find_spec', return_value=object()), self.assertRaisesRegex(RuntimeErrorDetail, 'previous Nginx'):
                r.start('react')
            self.assertEqual(r.read_state()['mode'],'streamlit')
            self.assertIn(['docker','compose','-f','compose.yaml','-f','compose.frontend-ab.yaml','up','-d','--no-deps','nginx'],r.calls)
            self.assertFalse(any('down' in command for command in r.calls))

    def test_http_probe_rejects_non_objects_and_http_errors(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path=='/fail':self.send_response(503);self.end_headers();return
                self.send_response(200);self.end_headers()
                self.wfile.write(b'[]' if self.path=='/array' else b'{"status":"ok"}')
            def log_message(self,*args):pass
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            base=f'http://127.0.0.1:{server.server_port}'
            self.assertTrue(http_probe(base)['ok']);self.assertFalse(http_probe(base+'/array')['ok'])
            self.assertFalse(http_probe(base+'/fail')['ok'])
        finally:server.shutdown();server.server_close();thread.join()


if __name__=='__main__':unittest.main()
