#!/usr/bin/env python3
"""Use the systemd-provided dotenv file without writing a plaintext copy."""
import os
from pathlib import Path
import subprocess
import sys

root=Path(sys.argv[1]).resolve()
directory=os.environ.get('CREDENTIALS_DIRECTORY')
if not directory:raise SystemExit('compose_credential_context_required')
credential=Path(directory)/'progcons-compose-env'
if not credential.is_file() or credential.is_symlink():raise SystemExit('compose_credential_unavailable')
files=('compose.yaml','compose.runtime-react.yaml','compose.cloud.yaml','compose.cloud-tls.yaml')
command=['docker','compose','--env-file',str(credential),'-p','progcons-cloud']
for name in files:
    path=root/name
    if not path.is_file():raise SystemExit('compose_definition_missing')
    command+=['-f',str(path)]
command+=sys.argv[2:]
raise SystemExit(subprocess.run(command,cwd=root).returncode)
