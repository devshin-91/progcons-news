"""Interactive native-keyring enrollment; status never displays stored values."""
from __future__ import annotations

import argparse
import getpass
import json
import sys

from .secret_settings import (
    FIELDS,
    SecretStoreError,
    keyring_read,
    keyring_write,
    native_keyring,
    validate_profile,
)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('keyring-set','keyring-status'))
    parser.add_argument('--profile',required=True)
    parser.add_argument('--name',choices=sorted(FIELDS))
    args=parser.parse_args();profile=validate_profile(args.profile)
    if args.action=='keyring-status':
        values=keyring_read(profile,require_database=False)
        print(json.dumps({'profile':profile,'field_names':sorted(k for k,v in values.items() if v),
            'backend':type(native_keyring()).__module__+'.'+type(native_keyring()).__name__,'values_included':False}))
        return
    if args.name is None:parser.error('--name is required for keyring-set')
    if not sys.stdin.isatty():raise SecretStoreError('interactive_terminal_required')
    try:values=keyring_read(profile,require_database=False)
    except SecretStoreError as exc:
        if str(exc)!='keyring_profile_missing':raise
        values={}
    value=getpass.getpass(args.name+': ')
    if not value:raise SecretStoreError('empty_secret_not_saved')
    values[args.name]=value;keyring_write(profile,values)
    print(json.dumps({'status':'saved','profile':profile,'name':args.name,'values_included':False}))


if __name__=='__main__':
    try:main()
    except SecretStoreError as exc:
        print(str(exc),file=sys.stderr);raise SystemExit(1) from None
