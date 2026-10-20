"""Execute the deployment guide's real checker without starting services."""
import ast
import re
from pathlib import Path

import pytest
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from progcons import config

ROOT = Path(__file__).resolve().parents[1]


def checker_source():
    document = (ROOT / 'docs/OPTIMIZATION_APPLY_0_16_63.md').read_text()
    return next(code for code in re.findall(r"python - <<'PY'\n(.*?)\nPY", document, re.DOTALL)
                if 'UiTransportCheck' in code)


@pytest.mark.parametrize('flag', [None, 'false', 'true', '0'])
def test_guide_flag_resolution_matches_real_ui_model(tmp_path, monkeypatch, flag):
    env = tmp_path / '.env'
    env.write_text('PROGCONS_UI_FORCE_API=false\n')
    monkeypatch.setattr(config, 'PROJECT_ENV_FILE', env)
    monkeypatch.delenv('PROGCONS_UI_FORCE_API', raising=False)
    if flag is not None:
        monkeypatch.setenv('PROGCONS_UI_FORCE_API', flag)
    namespaces = []
    for source, name in [((ROOT / 'streamlit_app.py').read_text(), 'UiConnectionSettings'),
                         (checker_source(), 'UiTransportCheck')]:
        node = next(n for n in ast.parse(source).body if isinstance(n, ast.ClassDef) and n.name == name)
        ns = {'BaseSettings': BaseSettings, 'SettingsConfigDict': SettingsConfigDict, 'PROJECT_ENV_FILE': env, 'Field': Field}
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<actual-ui-and-guide>', 'exec'), ns)  # noqa: S102 - execute only versioned repository test fixtures
        namespaces.append(ns[name]().progcons_ui_force_api)
    assert namespaces[0] is namespaces[1]
    assert not hasattr(config.Settings(_env_file=None), 'progcons_ui_force_api')


@pytest.mark.parametrize('force_api,passes', [('false', True), ('true', False)])
def test_complete_documented_checker_accepts_valid_settings_and_rejects_api_override(
        tmp_path, monkeypatch, capsys, force_api, passes):
    env = tmp_path / '.env'
    env.write_text('PROGCONS_UI_FORCE_API=false\n')
    monkeypatch.setattr(config, 'PROJECT_ENV_FILE', env)
    for key, value in {
        'HOME_SHARED_SNAPSHOT_ENABLED': 'true',
        'PROGCONS_UI_FORCE_API': force_api,
        'PROGCONS_LOCAL_BACKEND_LAZY': 'true',
        'PROGCONS_UI_SESSION_NAVIGATION': 'true',
        'PROGCONS_READ_TRACE_FILE': '', 'PROGCONS_READ_TRACE_RUN': '',
        'PROGCONS_SCREEN_TRACE_FILE': '',
    }.items():
        monkeypatch.setenv(key, value)
    if passes:
        exec(compile(checker_source(), '<guide-settings-check>', 'exec'), {})  # noqa: S102 - execute only versioned repository test fixtures
        assert 'tracing: OFF' in capsys.readouterr().out
    else:
        with pytest.raises(AssertionError):
            exec(compile(checker_source(), '<guide-settings-check>', 'exec'), {})  # noqa: S102 - execute only versioned repository test fixtures
