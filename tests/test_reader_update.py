"""Protect existing configuration and rollback when enabling validated reads."""
import importlib.util
import os
import re
from pathlib import Path
from zipfile import ZipFile

import pytest
from dotenv import dotenv_values

from progcons.config import Settings

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def updater():
    spec = importlib.util.spec_from_file_location("reader_update", ROOT / "scripts/apply_read_init_update.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(params=["progcons-news/", "progcons-news-poc/"])
def package(tmp_path, updater, request):
    archive = tmp_path / "update.zip"
    with ZipFile(archive, "w") as z:
        for name in updater.FILES:
            data = (ROOT / name).read_bytes()
            # This is the historical reader-only updater, intentionally limited
            # to its own release; the new router has a separate upgrade script.
            if name == 'src/progcons/__init__.py':
                data = f'__version__ = "{updater.VERSION}"\n'.encode()
            elif name == 'pyproject.toml':
                data = re.sub(rb'(?m)^version = "[^"\n]+"', b'version = "0.16.63"', data, count=1)
            z.writestr(request.param + name, data)
    return archive


def checkout(tmp_path, release="0.16.56"):
    root = tmp_path / "checkout"
    (root / "src/progcons/__pycache__").mkdir(parents=True)
    (root / "src/progcons/__init__.py").write_text(f'__version__ = "{release}"\n')
    (root / "src/progcons/__pycache__/old.pyc").write_bytes(b"old")
    (root / "streamlit_app.py").write_text("# old UI\n")
    (root / ".env").write_bytes(b'DATABASE_URL="sqlite:///private.db"\r\n'
                                b'OPENAI_API_KEY="synthetic secret"\r\n'
                                b'PROGCONS_LOCAL_BACKEND_LAZY=false\r\n'
                                b'PROGCONS_UI_FORCE_API=true\r\n'
                                b'PROGCONS_READ_TRACE_RUN=initA2\r\n')
    (root / ".env").chmod(0o600)
    (root / "data").mkdir()
    (root / "data/sentinel").write_bytes(b"keep data")
    return root


def test_default_deferred_reader_with_explicit_eager_override(monkeypatch):
    monkeypatch.delenv("PROGCONS_LOCAL_BACKEND_LAZY", raising=False)
    assert Settings(_env_file=None).progcons_local_backend_lazy is True
    monkeypatch.setenv("PROGCONS_LOCAL_BACKEND_LAZY", "false")
    assert Settings(_env_file=None).progcons_local_backend_lazy is False


def test_env_merge_preserves_multiline_secrets_and_normalizes_duplicate_keys(updater):
    original = (b'\xef\xbb\xbf# original\r\nTOKEN="first\r\nPROGCONS_LOCAL_BACKEND_LAZY=inside secret\r\nlast"\r\n'
                b'export progcons_local_backend_lazy = false # stale\r\n'
                b'PROGCONS_LOCAL_BACKEND_LAZY=false\r\nOTHER=value # keep comment\r\n')
    merged = updater.merge_env(original)
    assert b'TOKEN="first\r\nPROGCONS_LOCAL_BACKEND_LAZY=inside secret\r\nlast"\r\n' in merged
    assert b'OTHER=value # keep comment\r\n' in merged
    assert b'export progcons_local_backend_lazy' not in merged
    assert merged.count(b'PROGCONS_LOCAL_BACKEND_LAZY=true\r\n') == 1
    assert merged.startswith(b'\xef\xbb\xbf# original\r\n')
    assert updater.merge_env(merged) == merged


@pytest.mark.parametrize("release", ["0.16.55", "0.16.56", "0.16.57", "0.16.58", "0.16.59", "0.16.60", "0.16.61", "0.16.62"])
def test_apply_backups_env_preserves_data_is_idempotent_and_rolls_back(tmp_path, updater, package, release):
    root = checkout(tmp_path, release)
    old_env = (root / ".env").read_bytes()
    result = updater.apply(package, root)
    backup = Path(result["backup"])
    assert (backup / ".env").read_bytes() == old_env
    env = dotenv_values(root / ".env")
    assert env["DATABASE_URL"] == "sqlite:///private.db" and env["OPENAI_API_KEY"] == "synthetic secret"
    assert all(env[key] == value for key, value in updater.ENV_UPDATES.items())
    assert env["PROGCONS_UI_SESSION_NAVIGATION"] == "true"
    assert all(env[k] == "" for k in ("PROGCONS_READ_TRACE_FILE", "PROGCONS_READ_TRACE_RUN", "PROGCONS_SCREEN_TRACE_FILE"))
    if os.name != "nt":
        assert backup.stat().st_mode & 0o777 == 0o700
        assert (backup / ".env").stat().st_mode & 0o777 == 0o600
        assert (root / ".env").stat().st_mode & 0o777 == 0o600
    assert (root / "data/sentinel").read_bytes() == b"keep data"
    assert not list((root / "src/progcons").rglob("*.pyc"))
    assert updater.apply(package, root)["status"] == "already-current"
    updater.rollback(backup)
    assert (root / ".env").read_bytes() == old_env
    assert updater.version((root / "src/progcons/__init__.py").read_bytes()) == release
    assert not (root / "src/progcons/reader_factory.py").exists()


def test_malformed_env_refuses_before_any_code_write(tmp_path, updater, package):
    root = checkout(tmp_path)
    (root / ".env").write_text('TOKEN="unterminated\n')
    old = (root / "src/progcons/__init__.py").read_bytes()
    with pytest.raises(ValueError, match="invalid .env syntax"):
        updater.apply(package, root)
    assert (root / "src/progcons/__init__.py").read_bytes() == old
    assert not (root / "backups").exists()


def test_rollback_preserves_later_manual_env_edits(tmp_path, updater, package):
    root = checkout(tmp_path)
    backup = Path(updater.apply(package, root)["backup"])
    with (root / ".env").open("a") as handle:
        handle.write("NEW_MANUAL_SETTING=keep\n")
    with pytest.raises(ValueError, match="refusing rollback: .env"):
        updater.rollback(backup)
    assert updater.version((root / "src/progcons/__init__.py").read_bytes()) == updater.VERSION
    assert "NEW_MANUAL_SETTING=keep" in (root / ".env").read_text()


def test_failed_apply_restores_code_and_env(tmp_path, updater, package, monkeypatch):
    root = checkout(tmp_path)
    old_env = (root / ".env").read_bytes()
    original = updater.write

    def fail(path, data, **kwargs):
        if path == root / ".env":
            raise OSError("synthetic write failure")
        return original(path, data, **kwargs)

    monkeypatch.setattr(updater, "write", fail)
    with pytest.raises(OSError, match="synthetic write failure"):
        updater.apply(package, root)
    assert (root / ".env").read_bytes() == old_env
    assert updater.version((root / "src/progcons/__init__.py").read_bytes()) == "0.16.56"
    assert not (root / "src/progcons/reader_factory.py").exists()


def test_wrong_archive_refuses_without_changes(tmp_path, updater):
    root = checkout(tmp_path)
    archive = tmp_path / "wrong.zip"
    with ZipFile(archive, "w") as z:
        z.writestr("progcons-news-poc/src/progcons/__init__.py", '__version__ = "0.16.47"\n')
    old_env = (root / ".env").read_bytes()
    with pytest.raises(ValueError, match="archive is not 0.16.63"):
        updater.apply(archive, root)
    assert (root / ".env").read_bytes() == old_env


def test_same_code_can_reapply_settings_after_manual_experiment(tmp_path, updater, package):
    root = checkout(tmp_path)
    updater.apply(package, root)
    (root / ".env").write_text((root / ".env").read_text().replace(
        "PROGCONS_LOCAL_BACKEND_LAZY=true", "PROGCONS_LOCAL_BACKEND_LAZY=false"))
    result = updater.apply(package, root)
    assert result["files"] == 1
    assert dotenv_values(root / ".env")["PROGCONS_LOCAL_BACKEND_LAZY"] == "true"
