"""Renamed archives retain the legacy installers' private-file guarantees."""
import importlib.util
from pathlib import Path
from zipfile import ZipFile

import pytest

ROOT = Path(__file__).resolve().parents[1]


def updater(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('prefix', ['progcons-news/', 'progcons-news-poc/'])
def test_frontend_update_accepts_both_roots_and_preserves_core_and_secrets(tmp_path, prefix):
    tool = updater('apply_frontend_update')
    archive = tmp_path / 'frontend.zip'
    with ZipFile(archive, 'w') as z:
        for name, data in {
            'frontend/package.json': '{}', 'scripts/bench_frontend_ab.py': '# runner',
            'compose.frontend-ab.yaml': 'services: {}', '.env': 'do not install',
            'src/progcons/api.py': 'do not install', 'frontend/.env.local': 'do not install',
        }.items():
            z.writestr(prefix + name, data)
    root = tmp_path / 'renamed-development-folder'
    (root / 'src/progcons').mkdir(parents=True)
    (root / 'pyproject.toml').write_text('existing metadata')
    (root / 'src/progcons/api.py').write_text('existing core')
    (root / '.env').write_text('private')
    result = tool.apply(archive, root)
    assert 'frontend/package.json' in result['changed']
    assert (root / 'src/progcons/api.py').read_text() == 'existing core'
    assert (root / '.env').read_text() == 'private'
    assert not (root / 'frontend/.env.local').exists()


@pytest.mark.parametrize('name, marker', [
    ('apply_frontend_update', 'frontend/package.json'),
    ('apply_free_llm_update', 'src/progcons/__init__.py'),
    ('apply_read_init_update', 'src/progcons/__init__.py'),
])
def test_ambiguous_archive_roots_are_rejected_before_writes(tmp_path, name, marker):
    tool = updater(name)
    archive = tmp_path / 'ambiguous.zip'
    with ZipFile(archive, 'w') as z:
        for prefix in ('progcons-news/', 'progcons-news-poc/'):
            z.writestr(prefix + marker, '__version__ = "0.16.63"\n')
    root = tmp_path / 'project'
    (root / 'src/progcons').mkdir(parents=True)
    (root / 'src/progcons/__init__.py').write_text('__version__ = "0.16.63"\n')
    (root / 'src/progcons/api.py').write_text('existing core')
    (root / 'pyproject.toml').write_text('existing metadata')
    (root / 'streamlit_app.py').write_text('existing UI')
    before = {p.relative_to(root): p.read_bytes() for p in root.rglob('*') if p.is_file()}
    with pytest.raises(ValueError, match='exactly one supported project root'):
        tool.apply(archive, root)
    assert {p.relative_to(root): p.read_bytes() for p in root.rglob('*') if p.is_file()} == before
