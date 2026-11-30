"""Private, immutable and expiring publication inputs; never refresh a claim implicitly."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import DateTime

from .config import ONGOING_ISSUE_CATEGORIES
from .eligibility import (
    prioritized_topic_articles,
    prioritized_topic_comments,
    topic_input_hashes,
)
from .models import Article, Comment, Topic

_active = ContextVar('publication_frozen_inputs', default=None)


def enabled(settings):
    return settings.analysis_frozen_inputs_enabled


def _root(settings, *, create=False):
    path = Path(settings.llm_state_file).absolute().parent / 'analysis-inputs-v29'
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError('frozen_input_symlink_refused')
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.exists() and (not path.is_dir() or path.stat().st_mode & 0o077):
        raise ValueError('frozen_input_directory_must_be_private')
    return path


def _path(settings, key, *, create=False):
    if not re.fullmatch('[a-f0-9]{64}', key):
        raise ValueError('invalid_frozen_input_key')
    return _root(settings, create=create) / (key + '.json')


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _row(obj):
    return {c.key: (v.isoformat() if isinstance(v := getattr(obj, c.key), datetime) else v)
            for c in obj.__table__.columns}


def _object(model, row):
    values = dict(row)
    for column in model.__table__.columns:
        if isinstance(column.type, DateTime) and values.get(column.key) is not None:
            values[column.key] = datetime.fromisoformat(values[column.key])
    return model(**values)


def current(session, settings, topic_id):
    topic = session.get(Topic, topic_id)
    if topic is None:
        raise ValueError('frozen_input_topic_missing')
    articles = prioritized_topic_articles(session, topic_id, settings.analysis_max_articles)
    comments = prioritized_topic_comments(session, [a.id for a in articles],
        settings.max_comments_sent_to_gpt_per_topic,
        include_recent=topic.category in ONGOING_ISSUE_CATEGORIES)
    from .operations_policy import sample
    sampled = sample(session, settings, topic_id, [a.id for a in articles])
    if sampled is not None:
        comments = sampled
    return topic, articles, comments


def state(settings, inputs):
    from .publishing import TopicInputState, pipeline_input_hash
    topic, articles, comments = inputs
    article_hash, comment_hash = topic_input_hashes(articles, comments)
    return TopicInputState(topic.id, article_hash, comment_hash,
        pipeline_input_hash(settings, topic.id, article_hash, comment_hash))


def _expiry(settings, payload):
    ttl = min(settings.source_cache_retention_hours, settings.llm_queued_input_retention_hours) * 3600
    times = [payload['captured_at']]
    for row in [*payload['articles'], *payload['comments']]:
        if row.get('collected_at'):
            dt = datetime.fromisoformat(row['collected_at'])
            times.append(dt.replace(tzinfo=UTC).timestamp() if dt.tzinfo is None else dt.timestamp())
    return min(times) + ttl


def load(settings, key, *, now=None):
    path = _path(settings, key)
    if not path.exists():
        if path.is_symlink():
            raise ValueError('frozen_input_symlink_refused')
        return None
    if path.is_symlink() or path.stat().st_mode & 0o077:
        raise ValueError('frozen_input_file_must_be_private')
    if path.stat().st_size > 50_000_000:
        raise ValueError('frozen_input_too_large')
    envelope = json.loads(path.read_bytes())
    payload = envelope['payload']
    if hashlib.sha256(_json(payload).encode()).hexdigest() != envelope['sha256']:
        raise ValueError('frozen_input_checksum_mismatch')
    if payload.get('version') != 1 or payload['input_hash'] != key:
        raise ValueError('frozen_input_identity_mismatch')
    if (time.time() if now is None else now) >= _expiry(settings, payload):
        raise ValueError('frozen_input_expired_recollect_required')
    inputs = (_object(Topic, payload['topic']),
              [_object(Article, row) for row in payload['articles']],
              [_object(Comment, row) for row in payload['comments']])
    if state(settings, inputs).input_hash != key:
        raise ValueError('frozen_input_settings_changed_explicit_refresh_required')
    return inputs


def save(settings, key, inputs, *, now=None):
    # First valid snapshot wins. Never replace it with newer engagement counters.
    existing = load(settings, key, now=now)
    if existing is not None:
        return existing
    if state(settings, inputs).input_hash != key:
        raise ValueError('frozen_input_claim_mismatch')
    topic, articles, comments = inputs
    from .operations_policy import register_input
    register_input(settings, key, topic.id)
    payload = {'version': 1, 'input_hash': key,
               'captured_at': time.time() if now is None else now,
               'topic': _row(topic), 'articles': [_row(a) for a in articles],
               'comments': [_row(c) for c in comments]}
    if payload['captured_at'] >= _expiry(settings, payload):
        raise ValueError('frozen_input_source_expired_recollect_required')
    data = _json({'payload': payload, 'sha256': hashlib.sha256(_json(payload).encode()).hexdigest()}).encode()
    if len(data) > 50_000_000:
        raise ValueError('frozen_input_too_large')
    path = _path(settings, key, create=True)
    fd, name = tempfile.mkstemp(prefix='.snapshot-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name, 0o600)
        try:
            os.link(name, path)  # Atomic O_EXCL publication, including concurrent processes.
        except FileExistsError:
            pass
    finally:
        Path(name).unlink(missing_ok=True)
    return load(settings, key, now=now)


def registered(session, settings, claim):
    if not enabled(settings):
        return None
    inputs = load(settings, claim.input_hash)
    if inputs is not None:
        if inputs[0].id != claim.topic_id:
            raise ValueError('frozen_input_topic_mismatch')
        return inputs
    # Legacy jobs may adopt only a byte-identical fingerprint, never today's changed input.
    inputs = current(session, settings, claim.topic_id)
    if state(settings, inputs).input_hash != claim.input_hash:
        from .publishing import InputChangedError
        raise InputChangedError(claim, state(settings, inputs))
    return save(settings, claim.input_hash, inputs)


@contextmanager
def use(inputs):
    token = _active.set(inputs)
    try:
        yield
    finally:
        _active.reset(token)


def active(topic_id):
    inputs = _active.get()
    return inputs if inputs is not None and inputs[0].id == topic_id else None


def prune(settings, *, now=None):
    root = _root(settings)
    if not root.exists():
        return 0
    actual = time.time() if now is None else now
    removed = 0
    for path in root.glob('*.json'):
        if path.is_symlink():
            continue
        try:
            expired = actual >= _expiry(settings, json.loads(path.read_bytes())['payload'])
        except (ValueError, KeyError, TypeError):
            expired = actual - path.stat().st_mtime >= settings.source_cache_retention_hours * 3600
        if expired:
            path.unlink(missing_ok=True)
            removed += 1
    return removed


def clear_temporary_inputs(settings):
    """A code rollback removes its now-unused raw cache, never routing/results databases."""
    root = _root(settings)
    if not root.exists():
        return 0
    removed = 0
    for path in root.glob('*.json'):
        if not path.is_symlink() and re.fullmatch('[a-f0-9]{64}', path.stem):
            path.unlink(missing_ok=True)
            removed += 1
    return removed
