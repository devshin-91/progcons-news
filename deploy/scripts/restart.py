#!/usr/bin/env python3
"""Thin alias for python -m progcons.cli control restart."""
import sys

from progcons.pipeline_control import main

if __name__ == '__main__':
    raise SystemExit(main(['restart', *sys.argv[1:]]))
