from __future__ import annotations

import sys
from pathlib import Path


def activate_local_src(project_root: Path | None = None) -> Path:
    """Make this extracted project's ``src`` package win over stale installs.

    This matters on Windows when a previous version was installed with
    ``pip install -e .`` and Streamlit is launched with the new script's full
    path while the shell is still in the old project directory.
    """
    root = (project_root or Path(__file__).resolve().parent).resolve()
    src = (root / "src").resolve()
    package_root = (src / "progcons").resolve()
    src_text = str(src)

    sys.path[:] = [item for item in sys.path if item != src_text]
    sys.path.insert(0, src_text)

    stale_loaded = False
    for name, module in tuple(sys.modules.items()):
        if name != "progcons" and not name.startswith("progcons."):
            continue
        module_file = getattr(module, "__file__", None)
        if module_file is None:
            continue
        try:
            is_local = Path(module_file).resolve().is_relative_to(package_root)
        except (OSError, ValueError):
            is_local = False
        if not is_local:
            stale_loaded = True
            break

    if stale_loaded:
        for name in tuple(sys.modules):
            if name == "progcons" or name.startswith("progcons."):
                del sys.modules[name]
    return src

