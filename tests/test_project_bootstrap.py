import subprocess
import sys
from pathlib import Path


def test_local_src_replaces_stale_editable_package():
    project_root = Path(__file__).resolve().parents[1]
    script = f"""
import sys
import types
from pathlib import Path

sys.path.insert(0, {str(project_root)!r})
stale = types.ModuleType('progcons')
stale.__file__ = r'C:\\old-version\\src\\progcons\\__init__.py'
stale_submodule = types.ModuleType('progcons.ui_support')
stale_submodule.__file__ = r'C:\\old-version\\src\\progcons\\ui_support.py'
sys.modules['progcons'] = stale
sys.modules['progcons.ui_support'] = stale_submodule

from project_bootstrap import activate_local_src
src = activate_local_src(Path({str(project_root)!r}))
assert sys.path[0] == str(src)
assert 'progcons' not in sys.modules
assert 'progcons.ui_support' not in sys.modules

from progcons.ui_support import format_local_datetime
assert Path(sys.modules['progcons'].__file__).resolve() == src / 'progcons' / '__init__.py'
assert callable(format_local_datetime)
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
