#!/usr/bin/env python3
"""Publish a sanitized admin snapshot without provider calls or pipeline work."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "diagnostics"))


def main():
    from batchcheck.common import load_environment
    from batchcheck.inputs import readonly_application

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args()
    settings = load_environment(args.root.resolve(), require_openai=False)
    from progcons.admin_status import publish_admin_status
    from progcons.db import build_session_factory
    factory = build_session_factory(settings.database_url, create_schema=False)
    try:
        with readonly_application(factory) as readers:
            result = publish_admin_status(settings, readers)
        print(json.dumps(result))
        return 0 if result["status"] == "saved" else 1
    finally:
        factory.kw["bind"].dispose()


if __name__ == "__main__":
    raise SystemExit(main())
