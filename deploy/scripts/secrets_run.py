#!/usr/bin/env python3
"""Run CLI tasks with credentials kept alive for the entire process group."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

STORE=Path('/etc/progcons/credentials-v52')


def command(root,args,*,compose=False,operator=False,api=False):
    if not re.fullmatch(r'/[A-Za-z0-9_./-]+',str(root)):raise ValueError('project_path_invalid')
    role='api' if api else 'worker'
    unit='progcons-compose' if compose else 'progcons-cli-'+uuid.uuid4().hex[:12]
    result=['systemd-run','--quiet','--collect','--wait','--pipe','--unit='+unit,
        '--property=Type=exec','--property=ExitType=cgroup','--property=WorkingDirectory='+str(root),
        '--property=User='+('root' if compose else 'progcons-web' if api else 'ubuntu'),
        '--property=Environment=PROGCONS_PROJECT_ROOT='+str(root),
        '--property=Environment=PYTHONDONTWRITEBYTECODE=1']
    if compose or operator:
        result+=['--property=LoadCredentialEncrypted=progcons-compose-env:'+str(STORE/'compose-env.cred')]
    if not compose:
        result+=['--property=LoadCredentialEncrypted=progcons-secrets:'+str(STORE/(role+'.cred')),
            '--property=Environment=PROGCONS_SECRET_BACKEND=systemd',
            '--property=Environment=PROGCONS_SECRET_PROFILE=operations.'+role]
        if not api:result+=['--property=SupplementaryGroups=progcons-web']
    if compose:
        result += [str(root/'venv/bin/python'),'-B',str(root/'deploy/scripts/credential_compose.py'),str(root),*args]
    else:
        if not args:raise ValueError('command_required')
        result += list(args)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=Path('/home/ubuntu/progcons-news-cloud'))
    group=parser.add_mutually_exclusive_group()
    group.add_argument('--compose',action='store_true');group.add_argument('--operator',action='store_true');group.add_argument('--api',action='store_true')
    parser.add_argument('args',nargs=argparse.REMAINDER)
    args=parser.parse_args();remaining=args.args
    if remaining[:1]==['--']:remaining=remaining[1:]
    if os.geteuid()!=0:raise RuntimeError('run_with_sudo')
    return subprocess.run(command(args.root.resolve(),remaining,compose=args.compose,operator=args.operator,api=args.api)).returncode


if __name__=='__main__':
    try:raise SystemExit(main())
    except (ValueError,RuntimeError) as exc:
        print(str(exc),file=sys.stderr);raise SystemExit(1) from None
