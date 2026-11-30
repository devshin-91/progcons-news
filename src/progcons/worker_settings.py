"""Use the scheduler's existing worker environment for operator status commands."""
from .config import PROJECT_ROOT, Settings


def read_worker_settings():
    if (PROJECT_ROOT / '.env.worker').is_file():
        from .pipeline_control import bootstrap
        return bootstrap(PROJECT_ROOT)[1]
    return Settings()
