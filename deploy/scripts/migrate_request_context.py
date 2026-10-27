#!/usr/bin/env python3
"""Preview/apply additive v16 release links; no jobs requeued and no API calls."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'diagnostics'))
from batchcheck.common import load_environment


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    from check_scheduler_exclusive import main as ensure_idle
    from install_provider_patch import ensure_paused
    ensure_paused()
    ensure_idle()
    from progcons.db import build_session_factory
    from progcons.llm_state import RouterState
    from progcons.request_migration import migrate_release_context
    settings = load_environment(Path(__file__).resolve().parents[2], require_openai=False)
    factory = build_session_factory(settings.database_url, create_schema=False)
    try:
        print(json.dumps(migrate_release_context(RouterState(settings), factory, apply=args.apply)))
    finally:
        factory.kw['bind'].dispose()


if __name__ == '__main__':
    main()
