"""A reader session factory that needs no DB imports or engine on a cache hit."""
from __future__ import annotations

import threading

from .read_trace import observe_engine, read_stage


class ReaderSessionFactory:
    """Only defer setup; database/cache policy and session semantics stay the same.

    Streamlit caches LocalBackend across threads. The first miss must construct
    exactly one factory. A failed construction is not cached and can be retried.
    """

    def __init__(self, database_url: str):
        self._url = database_url
        self._factory = None
        self._lock = threading.Lock()

    def resolve(self):
        with self._lock:
            if self._factory is None:
                with read_stage("db_import"):
                    from .db import build_session_factory
                with read_stage("engine_build"):
                    self._factory = build_session_factory(self._url, create_schema=False)
            factory = self._factory
        observe_engine(factory.kw["bind"])
        return factory

    @property
    def kw(self):
        return self.resolve().kw

    def __call__(self, **kwargs):
        return self.resolve()(**kwargs)

    def peek_engine(self):
        with self._lock:
            return self._factory.kw["bind"] if self._factory is not None else None

    def dispose(self):
        """Close an existing engine without initializing an unused one."""
        engine = self.peek_engine()
        if engine is not None:
            engine.dispose()
