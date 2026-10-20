"""Durable free-provider rotation and asynchronous Batch request state.

SQLite is local control state, separate from the publication PostgreSQL database.
All processes on a host must share this path. Never put it on a network filesystem.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from contextlib import contextmanager


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


class BatchPending(RuntimeError):
    def __init__(self, key):
        self.key = key
        self.reason = "batch_pending"
        self.diagnostics = {"reason": self.reason, "request_key": key, "api_called": False}
        super().__init__(f"Luna Batch 결과 대기: {key}")


class BatchFailed(RuntimeError):
    def __init__(self, key, code):
        self.reason = "batch_failed"
        self.diagnostics = {"reason": self.reason, "request_key": key, "code": code}
        super().__init__(f"Luna Batch 실패: {key} ({code})")


class RouterState:
    def __init__(self, settings):
        self.path = settings.llm_state_file
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Restrict the file before writing source inputs/results.
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        if os.name != "nt":
            self.path.chmod(0o600)
        with self.db() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS routing_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS llm_requests (
              key TEXT PRIMARY KEY, status TEXT NOT NULL, options TEXT,
              result TEXT, error TEXT, group_id TEXT, created REAL NOT NULL, updated REAL NOT NULL,
              lease REAL NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS llm_batches (
              id TEXT PRIMARY KEY, status TEXT NOT NULL, file_id TEXT, batch_id TEXT,
              updated REAL NOT NULL, error TEXT);
            CREATE TABLE IF NOT EXISTS llm_paid_attempts (
              request_key TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL,
              status TEXT NOT NULL, started REAL NOT NULL, finished REAL, error TEXT,
              PRIMARY KEY(request_key, provider));
            ''')
            if 'lease' not in {r[1] for r in db.execute('PRAGMA table_info(llm_requests)')}:
                db.execute('ALTER TABLE llm_requests ADD COLUMN lease REAL NOT NULL DEFAULT 0')

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def get(self, key, default=None):
        with self.db() as db:
            row = db.execute('SELECT value FROM routing_state WHERE key=?', (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key, value):
        with self.db() as db:
            db.execute('INSERT OR REPLACE INTO routing_state VALUES (?,?)',
                       (key, json.dumps(value)))

    def rotate(self, scope, models):
        if not models:
            return []
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT value FROM routing_state WHERE key=?', (scope,)).fetchone()
            index = int(row[0]) if row else 0
            db.execute('INSERT OR REPLACE INTO routing_state VALUES (?,?)', (scope, str(index + 1)))
        offset = index % len(models)
        return models[offset:] + models[:offset]

    def reserve(self, scope, model, interval):
        """Atomically reserve pacing slots across processes; never sleep through another provider."""
        now = time.time()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            for key in (f'cool:{scope}', f'cool:{scope}:{model}', f'pace:{scope}'):
                row = db.execute('SELECT value FROM routing_state WHERE key=?', (key,)).fetchone()
                if row and float(row[0]) > now:
                    return False
            db.execute('INSERT OR REPLACE INTO routing_state VALUES (?,?)',
                       (f'pace:{scope}', str(now + interval)))
        return True

    def cooldown(self, scope, model, seconds):
        key = f'cool:{scope}' + (f':{model}' if model else '')
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT value FROM routing_state WHERE key=?', (key,)).fetchone()
            until = max(float(row[0]) if row else 0, time.time() + seconds)
            db.execute('INSERT OR REPLACE INTO routing_state VALUES (?,?)', (key, str(until)))

    def request(self, key):
        with self.db() as db:
            row = db.execute('SELECT * FROM llm_requests WHERE key=?', (key,)).fetchone()
        return dict(row) if row else None

    def enqueue(self, key, options):
        with self.db() as db:
            now = time.time()
            db.execute('INSERT INTO llm_requests (key,status,options,created,updated) '
                       'VALUES (?,\'queued\',?,?,?) ON CONFLICT(key) DO UPDATE SET '
                       'status=\'queued\',options=excluded.options,updated=excluded.updated '
                       'WHERE llm_requests.status=\'free_running\'',
                       (key, json.dumps(options), now, now))

    def claim_free(self, key, options, lease_seconds):
        """Only one process tries free inference for an identical request at a time."""
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM llm_requests WHERE key=?', (key,)).fetchone()
            if row:
                if row['status'] == 'free_retry' or (
                        row['status'] == 'free_running' and row['lease'] < time.time()):
                    db.execute("UPDATE llm_requests SET status='free_running',lease=?,updated=? WHERE key=?",
                               (time.time() + lease_seconds, time.time(), key))
                    return None
                return dict(row)
            now = time.time()
            db.execute('INSERT INTO llm_requests (key,status,options,created,updated,lease) '
                       'VALUES (?,\'free_running\',?,?,?,?)',
                       (key, json.dumps(options), now, now, now + lease_seconds))
        return None

    def result(self, key, result):
        with self.db() as db:
            now = time.time()
            db.execute('INSERT INTO llm_requests (key,status,result,created,updated) '
                       'VALUES (?,\'completed\',?,?,?) ON CONFLICT(key) DO UPDATE SET '
                       'status=\'completed\',result=excluded.result,options=NULL,updated=excluded.updated',
                       (key, json.dumps(result), now, now))

    def fail(self, key, code):
        with self.db() as db:
            db.execute('UPDATE llm_requests SET status=\'failed\',error=?,options=NULL,updated=? '
                       'WHERE key=?', (str(code)[:120], time.time(), key))

    def backup(self, key, code):
        with self.db() as db:
            db.execute("UPDATE llm_requests SET status='backup_queued',error=?,updated=? "
                       "WHERE key=? AND options IS NOT NULL AND status NOT IN ('completed','backup_unknown')",
                       (str(code)[:120], time.time(), key))

    def summary(self):
        with self.db() as db:
            return {"requests": dict(db.execute('SELECT status,count(*) FROM llm_requests GROUP BY status')),
                    "paid_backup_attempts": dict(db.execute(
                        'SELECT status,count(*) FROM llm_paid_attempts GROUP BY status')),
                    "batches": [dict(r) for r in db.execute(
                        'SELECT id,status,batch_id,error FROM llm_batches ORDER BY updated DESC LIMIT 20')]}
