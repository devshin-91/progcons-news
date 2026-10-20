#!/usr/bin/env python3
"""Start the host Python + Docker infrastructure runtime on Linux/WSL."""
from __future__ import annotations
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import time
from urllib.request import ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parents[1]
MODES = ('react', 'streamlit')
RUNTIME_SETTINGS={'VITE_DATA_MODE':'api','VITE_API_BASE':'/api','VITE_CACHE_MODE':'off',
                  'VITE_DETAIL_LAYOUT':'full','VITE_AB_MODE':'false','VITE_DIAGNOSTICS_ENABLED':'false',
                  'VITE_METRICS_ENABLED':'false','VITE_TRACE_ENABLED':'false','VITE_AUTO_REFRESH_SECONDS':'60'}


class RuntimeErrorDetail(RuntimeError):
    pass


def source_digest(frontend):
    names=[]
    for folder in ('src','public','scripts'):
        names += [p.relative_to(frontend).as_posix() for p in (frontend/folder).rglob('*') if p.is_file()]
    names += [p.name for p in frontend.iterdir() if re.fullmatch(r'package(?:-lock)?\.json|index\.html|vite\.config\.ts|tsconfig.*\.json',p.name)]
    digest=hashlib.sha256()
    for name in sorted(names):digest.update(name.encode());digest.update(b'\0');digest.update((frontend/name).read_bytes());digest.update(b'\0')
    return digest.hexdigest()


def project_processes(root=ROOT, proc_root=Path('/proc')):
    found={'api':[],'ui':[]}
    targets={'api':['-m','uvicorn','progcons.api:app'],'ui':['-m','streamlit','run','streamlit_app.py']}
    for proc in proc_root.glob('[0-9]*'):
        try:
            if (proc/'cwd').resolve()!=root.resolve():continue
            words=(proc/'cmdline').read_bytes().decode().strip('\0').split('\0')
            status=(proc/'status').read_text()
            if re.search(r'^State:\s+[ZX]',status,re.M):continue
            match=re.search(r'^NSpid:\s+(.*)$',status,re.M)
            pid=int(match[1].split()[-1]) if match else int(proc.name)
            for role,target in targets.items():
                if any(words[i:i+len(target)]==target for i in range(len(words))):
                    found[role].append({'pid':pid,'args':words})
        except (OSError,UnicodeError,ValueError):continue
    return found


def http_probe(url, *, json_body=True, timeout=3):
    try:
        with build_opener(ProxyHandler({})).open(url,timeout=timeout) as response:
            raw=response.read(2_000_000)
            body=json.loads(raw) if json_body else None
            if json_body and not isinstance(body,dict):return {'ok':False,'error':'ExpectedJSONObject'}
            return {'ok':response.status==200,'status':response.status,'body':body}
    except Exception as exc:
        return {'ok':False,'error':type(exc).__name__}


def version_supported(version):
    match=re.fullmatch(r'v?(\d+)\.(\d+)\.(\d+)',version.strip())
    if not match:return False
    major,minor,_=map(int,match.groups())
    return major>22 or (major==22 and minor>=12)


def port_open(port):
    try:
        with socket.create_connection(('127.0.0.1',port),timeout=.5):return True
    except OSError:return False


class Runtime:
    def __init__(self, root=ROOT, timeout=120):
        self.root=Path(root);self.timeout=timeout
        self.state_path=self.root/'logs/app-runtime.json'

    def command(self, args, *, cwd=None, check=True, timeout=60):
        try:
            result=subprocess.run([str(a) for a in args],cwd=cwd or self.root,
                env={**os.environ,'PROGCONS_PYTHON':sys.executable},capture_output=True,text=True,timeout=timeout)
        except (OSError,subprocess.TimeoutExpired) as exc:
            raise RuntimeErrorDetail(f'Command unavailable/timed out: {args[0]} ({type(exc).__name__})') from exc
        log=self.root/'logs/runtime-start.log';log.parent.mkdir(parents=True,exist_ok=True)
        with log.open('a',encoding='utf-8') as handle:
            output=f'exit={result.returncode}; configuration output withheld' if 'inspect' in args or 'config' in args else result.stdout+result.stderr
            handle.write(' '.join(str(a) for a in args)+'\n'+output+'\n')
        if check and result.returncode:
            raise RuntimeErrorDetail(f'Command failed: {args[0]}. See logs/runtime-start.log')
        return result

    def compose(self, mode=None):
        command=['docker','compose','-f','compose.yaml']
        if mode:command+=['-f',f'compose.runtime-{mode}.yaml']
        return command

    def read_state(self):
        try:
            state=json.loads(self.state_path.read_text())
            return state if state.get('mode') in MODES else {}
        except (OSError,ValueError):return {}

    def current_layout(self):
        ids=self.command(self.compose()+['ps','-q','nginx'],check=False).stdout.split()
        if not ids:return None
        inspected=self.command(['docker','inspect',ids[0]],check=False)
        try:
            container=json.loads(inspected.stdout)[0];mounts=container['Mounts']
        except (ValueError,KeyError,IndexError):raise RuntimeErrorDetail('Cannot identify existing Nginx configuration; stopped before switching modes.')
        files={Path(p).name for p in container.get('Config',{}).get('Labels',{}).get('com.docker.compose.project.config_files','').split(',')}
        if 'compose.frontend-ab.yaml' in files:return 'ab'
        for mode in MODES:
            if f'compose.runtime-{mode}.yaml' in files:return mode
        templates={Path(m['Source']).name for m in mounts if m.get('Destination','').startswith('/etc/nginx/templates/')}
        if 'frontend-ab.conf' in templates:return 'ab'
        for mode in MODES:
            if f'runtime-{mode}.conf' in templates:return mode
        if 'progcons.conf' in templates:return 'legacy'
        raise RuntimeErrorDetail('Unknown Nginx template. Preserve custom deployment and configure it explicitly.')

    def restore_nginx(self, layout):
        if layout=='ab':cmd=self.compose()+['-f','compose.frontend-ab.yaml']
        elif layout in MODES:cmd=self.compose(layout)
        elif layout=='legacy':cmd=self.compose()
        else:
            self.command(self.compose()+['stop','nginx'],check=False)
            return
        self.command(cmd+['up','-d','--no-deps','nginx'])

    def build(self, force=False):
        frontend=self.root/'frontend';info=frontend/'dist-runtime/build-info.json'
        try:metadata=json.loads(info.read_text())
        except (OSError,ValueError):metadata={}
        valid=(metadata.get('build_kind')=='frontend-runtime' and metadata.get('source_sha256')==source_digest(frontend)
               and all(metadata.get('settings',{}).get(k)==v for k,v in RUNTIME_SETTINGS.items())
               and (frontend/'dist-runtime/index.html').is_file())
        if valid and not force:return 'bundled build verified'
        if not shutil.which('node') or not shutil.which('npm'):
            raise RuntimeErrorDetail('Runtime assets need rebuilding. Install Linux Node >=22.12 and run npm run build:runtime in frontend/.')
        platform=self.command(['node','-p','process.platform']).stdout.strip()
        version=self.command(['node','--version']).stdout.strip()
        if platform!='linux' or not version_supported(version):
            raise RuntimeErrorDetail('Use Linux Node >=22.12 inside WSL. Windows npm/cmd.exe and UNC paths are unsupported here.')
        npm=Path(shutil.which('npm')).resolve()
        if str(npm).startswith('/mnt/') or npm.suffix.lower() in ('.exe','.cmd'):
            raise RuntimeErrorDetail('Windows npm detected. Select the WSL nvm Node/npm installation first.')
        if not (frontend/'node_modules/vite/bin/vite.js').is_file():
            self.command(['npm','ci'],cwd=frontend,timeout=600)
        self.command(['npm','run','build:runtime'],cwd=frontend,timeout=600)
        metadata=json.loads(info.read_text())
        if metadata.get('source_sha256')!=source_digest(frontend):raise RuntimeErrorDetail('Frontend source changed during build; rebuild before starting.')
        return 'runtime build completed'

    def wait(self, description, predicate):
        deadline=time.monotonic()+self.timeout
        while time.monotonic()<deadline:
            if predicate():return
            time.sleep(1)
        raise RuntimeErrorDetail(f'{description} not ready within {self.timeout}s. See logs/api.log, logs/ui.log and docker compose logs nginx.')

    def containers_ready(self):
        for service in ('db','redis'):
            ids=self.command(self.compose()+['ps','-q',service],check=False).stdout.split()
            if not ids:return False
            try:state=json.loads(self.command(['docker','inspect',ids[0]]).stdout)[0]['State']
            except (ValueError,KeyError,IndexError):return False
            if state.get('Status')!='running' or state.get('Health',{}).get('Status')!='healthy':return False
        return True

    def ensure_process(self, role, restart=False):
        processes=project_processes(self.root)[role]
        if len(processes)>1:raise RuntimeErrorDetail(f'Multiple {role} processes in this checkout. Resolve duplicate PIDs first.')
        background=['bash','deploy/scripts/background.sh']
        if processes:
            words=processes[0]['args'];flag='--host' if role=='api' else '--server.address'
            host=next((word.split('=',1)[1] for word in words if word.startswith(flag+'=')),None)
            if host is None and flag in words:
                index=words.index(flag);host=words[index+1] if index+1<len(words) else None
            if host in (None,'127.0.0.1','localhost','::1'):
                raise RuntimeErrorDetail(f'{role} is bound to loopback. Record its options, then stop/start it with '+('--host 0.0.0.0' if role=='api' else '--server.address=0.0.0.0')+' for the Docker proxy.')
            if restart:self.command(background+['restart',role])
            return 'restarted' if restart else 'reused'
        port=8000 if role=='api' else 8501
        if port_open(port):raise RuntimeErrorDetail(f'Port {port} belongs to an unrecognized process. No duplicate process started.')
        options=['--host','0.0.0.0','--port','8000','--root-path','/api'] if role=='api' else ['--server.address=0.0.0.0','--server.port=8501']
        self.command(background+['start',role,*options])
        return 'started'

    def http_port(self):
        # Ask Compose for its resolved mapping without printing environment secrets.
        configured=json.loads(self.command(self.compose()+['config','--format','json']).stdout)
        ports=configured['services']['nginx'].get('ports',[])
        found=[p for p in ports if isinstance(p,dict) and int(p.get('target',0))==80]
        if len(found)!=1:raise RuntimeErrorDetail('Expected one host mapping to Nginx port 80.')
        return int(found[0]['published'])

    def start(self, mode=None, *, force_build=False, restart=False, with_streamlit=False):
        if sys.platform!='linux':raise RuntimeErrorDetail('Run this command inside Linux/WSL, using the existing Python venv.')
        mode=mode or self.read_state().get('mode','react')
        if mode not in MODES:raise RuntimeErrorDetail('Unknown UI mode.')
        required=['progcons','fastapi','uvicorn']+(['streamlit','plotly','networkx'] if mode=='streamlit' or with_streamlit else [])
        missing=[name for name in required if importlib.util.find_spec(name) is None]
        if missing:raise RuntimeErrorDetail('Activate the project venv; missing modules: '+', '.join(missing))
        self.command(['docker','info'],timeout=10)
        old_layout=self.current_layout()
        build=self.build(force_build) if mode=='react' else None
        self.command(self.compose(mode)+['config','--quiet'])
        port=self.http_port();base=f'http://127.0.0.1:{port}'
        print(f'Starting {mode} on {base}; status-based API/UI startup.',flush=True)
        self.command(self.compose()+['up','-d','db','redis'])
        self.wait('PostgreSQL/Redis',self.containers_ready)
        api=self.ensure_process('api',restart)
        self.wait('API health',lambda:http_probe('http://127.0.0.1:8000/health').get('body',{}).get('status')=='ok')
        ui=None
        if mode=='streamlit' or with_streamlit:
            ui=self.ensure_process('ui',restart)
            self.wait('Streamlit health',lambda:http_probe('http://127.0.0.1:8501/_stcore/health',json_body=False)['ok'])
        # Validate the fully rendered configuration before replacing the running Nginx.
        self.command(self.compose(mode)+['run','--rm','--no-deps','nginx','nginx','-t'])
        switched=False
        try:
            switched=True
            self.command(self.compose(mode)+['up','-d','--no-deps','nginx'])
            def ready():
                route=http_probe(base+'/_app/mode');health=http_probe(base+'/api/health')
                if route.get('body',{}).get('mode')!=mode or health.get('body',{}).get('status')!='ok':return False
                if mode=='streamlit':return http_probe(base+'/_stcore/health',json_body=False)['ok']
                info=http_probe(base+'/build-info.json')
                return (info.get('body',{}).get('build_kind')=='frontend-runtime'
                        and info.get('body',{}).get('source_sha256')==source_digest(self.root/'frontend')
                        and http_probe(base+'/',json_body=False)['ok'])
            self.wait('Nginx upstream/UI health (check host binding and PROGCONS_API_UPSTREAM)',ready)
        except Exception as exc:
            if switched:
                try:self.restore_nginx(old_layout)
                except Exception:raise RuntimeErrorDetail('UI switch failed and Nginx rollback failed; inspect logs/runtime-start.log.') from exc
            raise RuntimeErrorDetail('UI switch failed; previous Nginx layout restored. '+str(exc)) from exc
        state={'mode':mode,'with_streamlit':with_streamlit,'url':base,'api':api,'ui':ui,'build':build}
        self.state_path.parent.mkdir(parents=True,exist_ok=True)
        temporary=self.state_path.with_suffix('.tmp');temporary.write_text(json.dumps(state,indent=2)+'\n');temporary.replace(self.state_path)
        return {'ready':True,**state,'note':'No collection/analysis/scheduler was started. Existing Streamlit is retained in React mode.'}

    def doctor(self):
        state=self.read_state();mode=state.get('mode','react')
        checks={'platform':sys.platform,'python':sys.executable,'saved_mode':state.get('mode'),
                'processes':{role:[p['pid'] for p in values] for role,values in project_processes(self.root).items()},
                'api':http_probe('http://127.0.0.1:8000/health'),
                'streamlit':http_probe('http://127.0.0.1:8501/_stcore/health',json_body=False)}
        try:
            docker=self.command(['docker','info'],check=False,timeout=10)
            checks['docker_ready']=docker.returncode==0
            if checks['docker_ready']:
                port=self.http_port();base=f'http://127.0.0.1:{port}'
                checks.update({'containers_healthy':self.containers_ready(),'url':base,
                               'nginx_mode':http_probe(base+'/_app/mode'),'proxied_api':http_probe(base+'/api/health'),
                               'page':http_probe(base+'/',json_body=False)})
        except RuntimeErrorDetail as exc:checks['docker_error']=str(exc)
        route=checks.get('nginx_mode',{}).get('body',{})
        checks['ready']=bool(checks.get('containers_healthy') and route.get('mode')==mode
                             and checks.get('proxied_api',{}).get('body',{}).get('status')=='ok'
                             and checks.get('page',{}).get('ok')
                             and all(len(p)<=1 for p in checks['processes'].values())
                             and (mode!='streamlit' or checks['streamlit']['ok']))
        return checks


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='command',required=True)
    start=sub.add_parser('start');start.add_argument('--mode',choices=MODES)
    start.add_argument('--build',action='store_true');start.add_argument('--restart',action='store_true')
    start.add_argument('--with-streamlit',action='store_true');start.add_argument('--timeout',type=int,default=120)
    sub.add_parser('doctor')
    args=parser.parse_args()
    try:
        if sys.platform!='linux':raise RuntimeErrorDetail('Run this tool in Linux/WSL with the project venv; use the separate PowerShell helper only for Windows LAN settings.')
        if not 1<=getattr(args,'timeout',120)<=300:parser.error('--timeout must be 1..300 seconds')
        runtime=Runtime(timeout=getattr(args,'timeout',120))
        if args.command=='doctor':result=runtime.doctor()
        else:
            import fcntl
            lock=ROOT/'logs/runtime-start.lock';lock.parent.mkdir(parents=True,exist_ok=True)
            with lock.open('a') as handle:
                try:fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError:raise RuntimeErrorDetail('Another runtime start is in progress.')
                result=runtime.start(args.mode,force_build=args.build,restart=args.restart,with_streamlit=args.with_streamlit)
        print(json.dumps(result,ensure_ascii=False,indent=2));return 0 if result.get('ready') else 2
    except (RuntimeErrorDetail,OSError,ValueError) as exc:
        print('Startup stopped: '+str(exc),file=sys.stderr);return 2


if __name__=='__main__':raise SystemExit(main())
