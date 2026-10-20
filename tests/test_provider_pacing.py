import json
import multiprocessing as mp
from itertools import pairwise
from types import SimpleNamespace

from progcons import provider_pacing as pacing
from progcons.config import Settings


def _worker(config, ready, start, results):
    settings = Settings(_env_file=None, **config)
    ready.put(True)
    assert start.wait(30)
    admitted_at = pacing.wait_for_provider(settings, 'https://openapi.naver.com/v1/search/news.json')
    results.put(admitted_at)


def test_request_spacing_is_shared_across_spawned_workers(tmp_path):
    settings = Settings(_env_file=None, manager_agent_log_dir=tmp_path,
                        collection_provider_interval_seconds=.1)
    context = mp.get_context('spawn')
    ready, results, start = context.Queue(), context.Queue(), context.Event()
    processes = [context.Process(target=_worker, args=(settings.model_dump(), ready, start, results)) for _ in range(3)]
    try:
        for process in processes:
            process.start()
        for _ in processes:
            assert ready.get(timeout=30)
        start.set()
        stamps = sorted(results.get(timeout=30) for _ in processes)
        # Verify shared admission spacing, not each process's later wake-up
        # after disk commit/scheduling latency (especially on Windows).
        assert min(b - a for a, b in pairwise(stamps)) >= .099
        for process in processes:
            process.join(timeout=10)
            assert process.exitcode == 0
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
            process.join(timeout=5)
        ready.close()
        results.close()


def test_provider_cooldown_is_shared_but_other_providers_are_independent(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, manager_agent_log_dir=tmp_path)
    clock = SimpleNamespace(value=100.)
    waits = []
    def sleep(seconds):
        waits.append(seconds)
        clock.value += seconds
    monkeypatch.setattr(pacing, 'time', SimpleNamespace(time=lambda: clock.value,
                         monotonic=lambda: clock.value, sleep=sleep))
    response = SimpleNamespace(status_code=429, headers={'retry-after':'2'})
    pacing.observe_provider_response(settings, 'https://openapi.naver.com/a', response)
    pacing.wait_for_provider(settings, 'https://news.google.com/a')
    assert waits == []
    pacing.wait_for_provider(settings, 'https://apis.naver.com/commentBox/a')
    assert sum(waits) == 2
    assert pacing.provider_name('https://fake-naver.com/a') is None
    # Control storage contains only provider/time bookkeeping.
    import sqlite3
    with sqlite3.connect(pacing._path(settings)) as db:
        rows = db.execute('SELECT provider, next_at FROM provider_gate').fetchall()
    assert {p for p, _ in rows} == {'naver','google'}
    assert 'api_key' not in json.dumps(rows)
