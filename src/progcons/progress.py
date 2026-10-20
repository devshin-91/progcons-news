from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import Event, Thread
from time import monotonic
from typing import Any

ProgressCallback = Callable[[dict[str, Any]], None]


def emit(progress: ProgressCallback | None, event: str, **payload: Any) -> None:
    if progress is not None:
        progress({"event": event, **payload})


@contextmanager
def stage_progress(
    progress: ProgressCallback | None,
    stage: str,
    *,
    skip_exceptions: tuple[type[BaseException], ...] = (),
    event_prefix: str = "prepare_stage",
) -> Iterator[None]:
    """Announce a blocking stage immediately and periodically until it finishes."""
    started = monotonic()
    emit(progress, f"{event_prefix}_start", stage=stage)
    stopped = Event()

    def heartbeat() -> None:
        while not stopped.wait(30):
            emit(
                progress,
                f"{event_prefix}_wait",
                stage=stage,
                duration_seconds=monotonic() - started,
            )

    reporter = (
        Thread(target=heartbeat, daemon=True, name=f"{event_prefix}-heartbeat")
        if progress else None
    )
    if reporter is not None:
        reporter.start()
    try:
        yield
    except BaseException as exc:
        stopped.set()
        emit(
            progress,
            f"{event_prefix}_skipped" if isinstance(exc, skip_exceptions)
            else f"{event_prefix}_failed",
            stage=stage,
            duration_seconds=monotonic() - started,
            reason=str(exc),
            selection=getattr(exc, "selection", None),
        )
        raise
    else:
        stopped.set()
        emit(
            progress,
            f"{event_prefix}_done",
            stage=stage,
            duration_seconds=monotonic() - started,
        )
    finally:
        if reporter is not None:
            reporter.join(timeout=1)
