"""Cold-process diagnostic with a synthetic Redis snapshot. No DB/network access."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def child(lazy: bool, payload_kib: int):
    # Override every connection used below; never contact a user's services.
    os.environ.update(DATABASE_URL="sqlite:///:memory:", RIGHTS_PROFILE="research",
                      REDIS_URL="redis://synthetic/0", PROGCONS_LOCAL_BACKEND_LAZY=str(lazy),
                      PROGCONS_READ_TRACE_FILE="", PROGCONS_READ_TRACE_RUN="")
    sys.path.insert(0, str(ROOT / "src"))
    # These imports happen before a real Streamlit first read as well.
    import plotly.graph_objects  # noqa: F401
    import streamlit  # noqa: F401

    import progcons.briefing
    import progcons.config  # noqa: F401
    import progcons.redis_wire as wire
    from progcons.read_trace import observe_factory, read_stage, trace_read
    from progcons.ui_support import LocalBackend

    item = {"topic_id": 1, "published_at": "2026-10-10T00:00:00+00:00",
            "padding": "x" * (payload_kib * 1024 // 2)}
    payload = json.dumps({"feed_date": "2026-10-10", "top_issues": [item],
                          "all_categories": {"politics": [item]}}).encode()

    class SnapshotRedis:
        def __init__(self, _url):
            pass

        def get(self, key):
            return b"synthetic-generation" if key.endswith(":generation") else payload

    wire.RedisClient = SnapshotRedis
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "reads.jsonl"
        settings = SimpleNamespace(progcons_read_trace_file=str(path),
                                   progcons_read_trace_run="synthetic")
        backend = None
        try:
            with trace_read(settings, source="ui", transport="local", operation="home"):
                with read_stage("backend_open"):
                    backend = LocalBackend()
                observe_factory(backend.factory, backend.settings)
                with read_stage("cache_read"):
                    result = backend.home(5, 100)
            first = json.loads(path.read_text().splitlines()[0])
            steady = []
            for _ in range(3):
                began = time.perf_counter()
                assert backend.home(5, 100) == result
                steady.append((time.perf_counter() - began) * 1000)
            return {"lazy": lazy, "first_read": first,
                    "steady_ms": steady, "snapshot_bytes": len(payload),
                    "payload_sha256": hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest(),
                    "engine_initialized": backend.factory.peek_engine() is not None,
                    "models_imported": "progcons.models" in sys.modules,
                    "presentation_imported": "progcons.presentation_service" in sys.modules}
        finally:
            if backend is not None:
                backend.factory.dispose()


def profile(pairs: int, payload_kib: int):
    runs = []
    for index in range(pairs):
        for lazy in ((False, True) if index % 2 == 0 else (True, False)):
            command = [sys.executable, str(Path(__file__).resolve()), "--child",
                       "--payload-kib", str(payload_kib)] + (["--lazy"] if lazy else [])
            process = subprocess.run(command, capture_output=True, text=True, timeout=60, check=False)
            if process.returncode:
                raise RuntimeError("synthetic child failed; check installed UI dependencies")
            runs.append(json.loads(process.stdout))
    summaries = {}
    for label, lazy in (("eager", False), ("deferred", True)):
        selected = [r for r in runs if r["lazy"] is lazy]
        first = [r["first_read"]["duration_ms"] for r in selected]
        summaries[label] = {
            "processes": len(selected), "first_read_ms_median": round(statistics.median(first), 4),
            "first_read_ms_mean": round(statistics.mean(first), 4),
            "engine_initialized": sum(r["engine_initialized"] for r in selected),
            "models_imported": sum(r["models_imported"] for r in selected),
            "first_read_sql_queries": sum(r["first_read"]["sql_queries"] for r in selected),
        }
    return {"scenario": "synthetic-local-reader-cold", "summaries": summaries,
            "all_payloads_equal": len({r["payload_sha256"] for r in runs}) == 1,
            "runs": runs,
            "note": "Fresh Python per run, UI imports excluded, synthetic cache only; no real Redis/DB/browser. "
                    "First reads retained. Not a two-laptop performance improvement claim."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", type=int, default=3)
    parser.add_argument("--payload-kib", type=int, default=960)
    parser.add_argument("--output-json", type=Path)
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--lazy", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not 1 <= args.pairs <= 20 or not 1 <= args.payload_kib <= 4096:
        parser.error("pairs must be 1..20 and payload-kib 1..4096")
    result = child(args.lazy, args.payload_kib) if args.child else profile(args.pairs, args.payload_kib)
    if args.output_json:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        with args.output_json.open("x", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
