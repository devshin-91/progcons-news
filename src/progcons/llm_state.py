"""Durable free-provider rotation and asynchronous Batch request state.

SQLite is local control state, separate from the publication PostgreSQL database.
All processes on a host must share this path. Never put it on a network filesystem.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
import traceback
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

_request_context = ContextVar('llm_request_context', default=None)


@contextmanager
def request_context(**context):
    token = _request_context.set({**(_request_context.get() or {}), **context})
    try:
        yield
    finally:
        _request_context.reset(token)


def current_context():
    from .runtime_logs import _current_log
    from .usage_audit import CONTEXT_KEYS, _task
    operation = _current_log.get()
    context = {k: v for k, v in (_task.get() or {}).items() if k in CONTEXT_KEYS}
    if operation:
        context.update(role=operation.role, category=operation.category, cycle_id=operation.cycle_id)
    return {**context, **(_request_context.get() or {})}


def identity_scope(context):
    for field in ('release_id', 'research_run_id', 'cycle_id'):
        if context.get(field) is not None:
            return {field: context[field]}
    return {}


def error_identity(exc):
    """Actionable error codes and stack locations, without echoed prompts or credentials."""
    response = getattr(exc, 'response', None)
    status = getattr(exc, 'status_code', None) or getattr(response, 'status_code', None)
    body = getattr(exc, 'body', None)
    if body is None and response is not None:
        try:
            body = response.json()
        except ValueError:
            body = None
    error = body.get('error', body) if isinstance(body, dict) else {}
    details = {'reason': getattr(exc, 'reason', type(exc).__name__), 'http_status': status,
               'trace': [{'file': Path(f.filename).name, 'line': f.lineno, 'function': f.name}
                         for f in traceback.extract_tb(exc.__traceback__)[-12:]]}
    for key, field in (('provider_error_code', 'code'), ('error_type', 'type'), ('parameter', 'param')):
        value = error.get(field) if isinstance(error, dict) else None
        if isinstance(value, str) and re.fullmatch(r'[\w.:/\[\]-]{1,120}', value):
            details[key] = value
    headers = getattr(response, 'headers', {})
    request_id = headers.get('x-request-id') or getattr(exc, 'request_id', None)
    if isinstance(request_id, str) and re.fullmatch(r'[\w-]{1,120}', request_id):
        details['request_id'] = request_id
    for field in ('refusal_signal', 'provider_finish_reason', 'provider_block_reason'):
        value = (getattr(exc, 'diagnostics', None) or {}).get(field)
        if isinstance(value, str) and re.fullmatch(r'[\w.-]{1,80}', value):
            details[field] = value
    return details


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


class FreeBudgetDeferred(BatchPending):
    """A local retry with a durable key; no remote Batch has been requested."""
    def __init__(self, key):
        self.key = key
        self.reason = 'free_budget_deferred'
        self.diagnostics = {'reason': self.reason, 'request_key': key, 'api_called': False}
        RuntimeError.__init__(self, '무료 모델 시도 시간 부족: 다음 처리에서 이어갑니다.')


class RouterState:
    def __init__(self, settings):
        self.settings = settings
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
            CREATE TABLE IF NOT EXISTS llm_request_meta (
              key TEXT PRIMARY KEY, schema_name TEXT, model TEXT, context TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS llm_events (
              id INTEGER PRIMARY KEY, request_key TEXT, kind TEXT NOT NULL,
              at REAL NOT NULL, details TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS llm_events_request ON llm_events(request_key, id);
            CREATE TABLE IF NOT EXISTS llm_editorial_tasks (
              id TEXT PRIMARY KEY, cycle_id INTEGER, kind TEXT NOT NULL, status TEXT NOT NULL,
              request_key TEXT, payload TEXT NOT NULL, call_args TEXT, result TEXT,
              created REAL NOT NULL, updated REAL NOT NULL, error TEXT);
            CREATE TABLE IF NOT EXISTS llm_model_exclusions (
              provider TEXT NOT NULL, model TEXT NOT NULL, reason TEXT NOT NULL,
              created REAL NOT NULL, PRIMARY KEY(provider,model));
            CREATE TABLE IF NOT EXISTS llm_request_bindings (
              identity TEXT PRIMARY KEY, request_key TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS llm_recovery_jobs (
              source_key TEXT NOT NULL, job_id INTEGER NOT NULL, release_id INTEGER NOT NULL,
              PRIMARY KEY(source_key,job_id));
            CREATE TABLE IF NOT EXISTS llm_request_recoveries (
              source_key TEXT PRIMARY KEY, target_key TEXT NOT NULL UNIQUE, created REAL NOT NULL);
            ''')
            db.execute('BEGIN IMMEDIATE')
            if 'lease' not in {r[1] for r in db.execute('PRAGMA table_info(llm_requests)')}:
                db.execute('ALTER TABLE llm_requests ADD COLUMN lease REAL NOT NULL DEFAULT 0')

            if 'queued_at' not in {r[1] for r in db.execute('PRAGMA table_info(llm_requests)')}:
                db.execute('ALTER TABLE llm_requests ADD COLUMN queued_at REAL')
                db.execute("UPDATE llm_requests SET queued_at=created WHERE status='queued'")
            if 'submitted_at' not in {r[1] for r in db.execute('PRAGMA table_info(llm_batches)')}:
                db.execute('ALTER TABLE llm_batches ADD COLUMN submitted_at REAL')
                db.execute('UPDATE llm_batches SET submitted_at=COALESCE((SELECT MIN(created) '
                           'FROM llm_requests WHERE group_id=llm_batches.id),updated)')

    def request_key(self, legacy_key):
        """Bind scoped identities once, adopting only matching v16 metadata."""
        scope = identity_scope(current_context())
        identity = digest({'routing_version': 2, 'scope': scope, 'legacy_key': legacy_key}) if scope else legacy_key
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            bound = db.execute('SELECT request_key FROM llm_request_bindings WHERE identity=?', (identity,)).fetchone()
            key = bound[0] if bound else identity
            if not bound:
                old = db.execute('SELECT context FROM llm_request_meta WHERE key=?', (legacy_key,)).fetchone()
                old_scope = identity_scope(json.loads(old[0])) if old else {}
                if scope and old_scope == scope:
                    key = legacy_key
                elif scope and (not old_scope or set(old_scope) != set(scope)):
                    legacy = db.execute('SELECT status FROM llm_requests WHERE key=?', (legacy_key,)).fetchone()
                    if legacy and legacy[0] in {'queued', 'submitted', 'free_running', 'free_retry',
                                               'backup_queued', 'backup_unknown'}:
                        # Missing v16 identity is not evidence that a paid call
                        # may safely overlap it. Do not bind a new request yet.
                        raise BatchPending(legacy_key)
                db.execute('INSERT INTO llm_request_bindings VALUES (?,?)', (identity, key))
            seen = set()
            while key not in seen:
                seen.add(key)
                row = db.execute('SELECT target_key FROM llm_request_recoveries WHERE source_key=?', (key,)).fetchone()
                if not row:
                    expected = current_context().get('expected_request_key')
                    if expected and expected not in seen:
                        raise ValueError('request_identity_changed_replay_refused')
                    return key
                key = row[0]
            raise RuntimeError('request_recovery_cycle')

    def exclude_model(self, provider, model, reason):
        provider = 'gemini' if provider == 'gemini_paid' else provider
        with self.db() as db:
            db.execute('INSERT OR IGNORE INTO llm_model_exclusions VALUES (?,?,?,?)',
                       (provider, model, str(reason)[:120], time.time()))
        self.event('model_permanently_excluded', provider=provider, model=model, reason=reason)

    def model_excluded(self, provider, model):
        provider = 'gemini' if provider == 'gemini_paid' else provider
        with self.db() as db:
            return db.execute('SELECT 1 FROM llm_model_exclusions WHERE provider=? AND model=?',
                              (provider, model)).fetchone() is not None

    def remember(self, key, options):
        """Task identity survives prompt cleanup. No source text is stored here."""
        context = current_context()
        shape = (options.get('text') or {}).get('format') or {}
        messages = options.get('input') or []
        if shape.get('name') == 'ArticleAnalysisOutput' and len(messages) > 1:
            content = messages[1].get('content')
            match = re.search(r'^article_id:\s*(\d+)', content, re.MULTILINE) if isinstance(content, str) else None
            if match:
                context['article_id'] = int(match.group(1))
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            previous = db.execute('SELECT context FROM llm_request_meta WHERE key=?', (key,)).fetchone()
            context = {**context, **(json.loads(previous[0]) if previous else {})}
            db.execute('INSERT INTO llm_request_meta VALUES (?,?,?,?) ON CONFLICT(key) DO UPDATE SET '
                       'context=excluded.context',
                       (key, shape.get('name'), options.get('model'), json.dumps(context)))

    def event(self, kind, *, key=None, **details):
        """Safe diagnostics also work outside a Manager runtime-log context."""
        allowed = {'provider', 'model', 'schema', 'reason', 'http_status', 'attempt',
                   'group_id', 'batch_id', 'status', 'total', 'completed', 'failed',
                   'release_id', 'topic_id', 'source_id', 'category', 'count',
                   'provider_error_code', 'error_type', 'error_code', 'error_message', 'parameter', 'request_id',
                   'stage', 'waiting', 'deferred', 'excluded', 'quota_class', 'cooldown_seconds',
                   'estimated_tokens', 'token_limit', 'available_tokens', 'retry_at',
                   'refusal_signal', 'provider_finish_reason', 'provider_block_reason',
                   'cycle_id', 'parent_key', 'target_key', 'job_id'}
        safe = {k: v for k, v in details.items() if k in allowed and
                (v is None or isinstance(v, (str, int, float, bool)))}
        from .comment_contract import ID_FIELDS
        for field in ID_FIELDS:
            value = details.get(field)
            if isinstance(value, list) and len(value) <= 100 and all(type(v) is int for v in value):
                safe[field] = value
        if isinstance(details.get('trace'), list):
            safe['trace'] = [{k: f[k] for k in ('file', 'line', 'function') if k in f}
                             for f in details['trace'] if isinstance(f, dict)][-12:]
        with self.db() as db:
            db.execute('INSERT INTO llm_events(request_key,kind,at,details) VALUES (?,?,?,?)',
                       (key, kind, time.time(), json.dumps(safe, ensure_ascii=False)))
        from .analysis_live import router_event
        router_event(self.settings, kind, key, safe)
        observer = getattr(self, 'observer', None)
        if observer:
            observer({'event': kind, 'request_key': key, **safe})

    def free_unavailable(self, key):
        with self.db() as db:
            db.execute("UPDATE llm_requests SET status='discovery_fallback',options=NULL,error='free_providers_unavailable',"
                       "updated=? WHERE key=? AND status='free_running'", (time.time(), key))

    def backfill_metadata(self):
        with self.db() as db:
            rows = list(db.execute('SELECT key,options FROM llm_requests WHERE options IS NOT NULL'))
        for row in rows:
            self.remember(row['key'], json.loads(row['options']))
        return len(rows)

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

    def reserve_tokens(self, scope, model, estimate, limit):
        """Reserve a conservative 60-second budget across local processes."""
        key, now = 'token_window:' + scope + ':' + model, time.time()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT value FROM routing_state WHERE key=?', (key,)).fetchone()
            window = json.loads(row[0]) if row else {'at': now, 'used': 0}
            if now-window['at'] >= 60:
                window = {'at': now, 'used': 0}
            available = max(0, limit-window['used'])
            if estimate > available:
                return False, window['at'], available
            window['used'] += estimate
            db.execute('INSERT OR REPLACE INTO routing_state VALUES (?,?)', (key, json.dumps(window)))
            return True, window['at'], available

    def settle_tokens(self, scope, model, estimate, actual, window_at):
        """Release unused reservation after a measured response, preserving peers."""
        key = 'token_window:' + scope + ':' + model
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT value FROM routing_state WHERE key=?', (key,)).fetchone()
            if row:
                window = json.loads(row[0])
                if window['at'] == window_at:
                    window['used'] = max(0, window['used']-estimate+actual)
                    db.execute('UPDATE routing_state SET value=? WHERE key=?', (json.dumps(window), key))

    def request(self, key):
        with self.db() as db:
            row = db.execute('SELECT * FROM llm_requests WHERE key=?', (key,)).fetchone()
        return dict(row) if row else None

    def enqueue(self, key, options):
        with self.db() as db:
            now = time.time()
            db.execute("INSERT INTO llm_requests (key,status,options,created,updated,queued_at) "
                       "VALUES (?,'queued',?,?,?,?) ON CONFLICT(key) DO UPDATE SET "
                       "status='queued',options=excluded.options,updated=excluded.updated,queued_at=excluded.queued_at "
                       "WHERE llm_requests.status='free_running'",
                       (key, json.dumps(options), now, now, now))

    def claim_free(self, key, options, lease_seconds):
        """Only one process tries free inference for an identical request at a time."""
        self.remember(key, options)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM llm_requests WHERE key=?', (key,)).fetchone()
            if row:
                if row['status'] == 'free_retry' or (
                        row['status'] == 'discovery_fallback' and row['updated'] < time.time() - 120) or (
                        row['status'] == 'free_running' and row['lease'] < time.time()):
                    db.execute("UPDATE llm_requests SET status='free_running',options=?,error=NULL,lease=?,updated=? WHERE key=?",
                               (json.dumps(options), time.time() + lease_seconds, time.time(), key))
                    return None
                return dict(row)
            now = time.time()
            db.execute('INSERT INTO llm_requests (key,status,options,created,updated,lease) '
                       'VALUES (?,\'free_running\',?,?,?,?)',
                       (key, json.dumps(options), now, now, now + lease_seconds))
        return None

    def result(self, key, result):
        row = self.request(key)
        if row and row['options']:
            self.remember(key, json.loads(row['options']))
        with self.db() as db:
            now = time.time()
            changed = db.execute("INSERT INTO llm_requests (key,status,result,created,updated) "
                "VALUES (?,'completed',?,?,?) ON CONFLICT(key) DO UPDATE SET "
                "status='completed',result=excluded.result,error=NULL,options=NULL,updated=excluded.updated "
                "WHERE llm_requests.status NOT IN ('completed','backup_unknown') AND llm_requests.result IS NULL",
                (key, json.dumps(result), now, now)).rowcount
        return changed == 1

    def fail(self, key, code, *, invalid_saved=False):
        row = self.request(key)
        if row and row['options']:
            self.remember(key, json.loads(row['options']))
        self.event('request_failed', key=key, reason=str(code)[:120])
        with self.db() as db:
            db.execute("UPDATE llm_requests SET status='failed',error=?,updated=? "
                       "WHERE key=? AND status!='backup_unknown' AND (status!='completed' OR ?)",
                       (str(code)[:120], time.time(), key, invalid_saved))

    def reject_output(self, key, result, code):
        with self.db() as db:
            db.execute("UPDATE llm_requests SET status='failed',result=?,error=?,updated=? "
                       "WHERE key=? AND status='submitted' AND result IS NULL",
                       (json.dumps(result), str(code)[:120], time.time(), key))

    def backup(self, key, code, *, terminal_batch=False):
        with self.db() as db:
            db.execute("UPDATE llm_requests SET status='backup_queued',error=?,updated=? "
                       "WHERE key=? AND options IS NOT NULL AND result IS NULL AND status NOT IN ('completed','backup_unknown') "
                       "AND (? OR NOT EXISTS (SELECT 1 FROM llm_batches WHERE id=llm_requests.group_id "
                       "AND status NOT IN ('completed','failed','expired','cancelled')))",
                       (str(code)[:120], time.time(), key, terminal_batch))

    def summary(self):
        with self.db() as db:
            return {"excluded_models": [dict(r) for r in db.execute(
                        "SELECT provider,model,reason,created FROM llm_model_exclusions ORDER BY provider,model")],
                    "requests": dict(db.execute('SELECT status,count(*) FROM llm_requests GROUP BY status')),
                    "paid_backup_attempts": dict(db.execute(
                        'SELECT status,count(*) FROM llm_paid_attempts GROUP BY status')),
                    "batches": [dict(r) for r in db.execute(
                        'SELECT id,status,batch_id,updated,error FROM llm_batches ORDER BY updated DESC LIMIT 20')],
                    'recent_events': [{**dict(r), 'details': json.loads(r['details'])} for r in db.execute(
                        'SELECT * FROM llm_events ORDER BY id DESC LIMIT 30')]}
