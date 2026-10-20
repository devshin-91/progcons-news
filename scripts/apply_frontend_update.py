#!/usr/bin/env python3
"""Install only frontend/A-B additions, preserving backend code, private .env, data and environments."""
import argparse
import json
import shutil
from datetime import UTC,datetime
from pathlib import Path
from zipfile import ZipFile

FILES={'README.md','README_OPERATIONS.md','.gitignore','.dockerignore','compose.frontend-ab.yaml','requirements-frontend-ab.txt',
 'deploy/nginx/frontend-ab.conf','scripts/apply_frontend_update.py','scripts/frontend_ab_model.py','scripts/bench_frontend_ab.py',
 'scripts/frontend_ab_server_check.py','scripts/monitor_resources.py','scripts/analyze_frontend_ab.py','tests/test_frontend_ab.py','docs/FRONTEND_INTEGRATION_AB.md','docs/validation/frontend-integration-20261018.json',
 'docs/performance/FRONTEND_AB_20261018.md','docs/performance/frontend-ab-20261018.json',
 'compose.runtime-react.yaml','compose.runtime-streamlit.yaml','deploy/nginx/runtime-react.conf','deploy/nginx/runtime-streamlit.conf',
 'deploy/scripts/wsl_runtime_lan.ps1','scripts/run_app.py','scripts/check_react_runtime.py','tests/test_app_runtime.py',
 'docs/REACT_RUNTIME.md','docs/validation/react-runtime-20261018.json'}

def selected(name):
    p=Path(name)
    if p.is_absolute() or '..' in p.parts:raise ValueError('unsafe archive path')
    if p.name.startswith('.env') and p.name not in {'.env.example','.env.api.example'}:return False
    return name in FILES or (name.startswith('frontend/') and not any(x in {'node_modules','.env.local','.git'} for x in p.parts) and not name.endswith('.tsbuildinfo'))

def apply(archive,target,dry_run=False):
    target=Path(target)
    if target.is_symlink():raise ValueError('target must not be a symlink')
    target=target.resolve()
    if not (target/'pyproject.toml').is_file() or not (target/'src/progcons/api.py').is_file():raise ValueError('not an existing Prog & Cons project')
    if target.is_symlink():raise ValueError('target must be a normal project directory')
    with ZipFile(archive) as z:
        prefixes=[prefix for prefix in ('progcons-news/','progcons-news-poc/')
                  if prefix+'frontend/package.json' in z.namelist()]
        if len(prefixes)!=1:raise ValueError('expected exactly one supported project root')
        prefix=prefixes[0]
        chosen=[]
        for info in z.infolist():
            p=Path(info.filename)
            if p.is_absolute() or '..' in p.parts:raise ValueError('unsafe archive')
            if info.is_dir():continue
            if not info.filename.startswith(prefix):continue
            name=info.filename[len(prefix):]
            if selected(name):
                destination=target/name
                if destination.is_symlink() or any(parent.is_symlink() for parent in destination.parents if parent!=target and parent.is_relative_to(target)):
                    raise ValueError('symlink destination is not supported')
                if not destination.resolve().is_relative_to(target):raise ValueError('destination escapes project')
                chosen.append((name,z.read(info.filename)))
        required={'frontend/package.json','scripts/bench_frontend_ab.py','compose.frontend-ab.yaml'}
        if not required.issubset({n for n,_ in chosen}):raise ValueError('not a frontend-integrated archive')
        changed=[(n,b) for n,b in chosen if not (target/n).is_file() or (target/n).read_bytes()!=b]
        result={'dry_run':dry_run,'changed':[n for n,_ in changed],'backend_private_files':'preserved'}
        if dry_run or not changed:return result
        backup=target/'backups'/('frontend-ab-'+datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ'))
        backup.mkdir(parents=True)
        result['backup']=str(backup)
        for name,data in changed:
            dest=target/name
            if dest.exists():
                copy=backup/name;copy.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(dest,copy)
            dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(data)
        (backup/'changes.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
        return result

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--archive',type=Path,required=True);p.add_argument('--target',type=Path,default=Path.cwd());p.add_argument('--dry-run',action='store_true')
    a=p.parse_args()
    try:print(json.dumps(apply(a.archive,a.target,a.dry_run),ensure_ascii=False,indent=2));return 0
    except (OSError,ValueError) as exc:p.exit(2,f'Frontend install stopped ({type(exc).__name__}); backend/.env/data are outside the allowed file set.\n')
if __name__=='__main__':raise SystemExit(main())
