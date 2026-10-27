#!/usr/bin/env python3
"""Save selected Manager/Agent reports and the journal around its interruption."""
from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cycle',type=int,required=True)
    parser.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[2])
    args=parser.parse_args()
    root=args.root.resolve()
    sys.path.insert(0,str(root/'deploy/diagnostics'))
    from batchcheck.common import load_environment
    settings=load_environment(root,require_openai=False)
    # This script can capture evidence from v21 BEFORE installing v22 or stopping workers.
    source = Path(__file__).resolve().parents[2]/'src/progcons/collection_resume.py'
    spec = importlib.util.spec_from_file_location('progcons._v22_cycle_evidence', source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    capture_cycle_evidence = module.capture_cycle_evidence
    from progcons.db import build_session_factory
    factory=build_session_factory(settings.database_url,create_schema=False)
    try:
        print(capture_cycle_evidence(root,settings,factory,args.cycle)+'.zip')
    finally:
        factory.kw['bind'].dispose()


if __name__=='__main__':
    main()
