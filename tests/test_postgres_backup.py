from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from progcons import postgres_backup
from progcons.postgres_backup import PostgresBackupError


def _fake_database_command(
    _compose_file: Path,
    _service: str,
    program: str,
    *arguments: str,
) -> tuple[list[str], Path]:
    return [program, *arguments], Path.cwd()


def test_backup_streams_to_host_validates_and_prunes(tmp_path, monkeypatch):
    backup_dir = tmp_path / "external-drive"
    backup_dir.mkdir()
    old = backup_dir / "progcons-20200101T000000Z.dump"
    old.write_bytes(b"old")
    old_time = (datetime.now(UTC) - timedelta(days=60)).timestamp()
    os.utime(old, (old_time, old_time))
    calls: list[list[str]] = []

    def fake_run(command, *, cwd, input_file=None, output_file=None):
        calls.append(command)
        if command[0] == "pg_dump":
            output_file.write(b"postgres-custom-dump")
        elif command[:2] == ["pg_restore", "--list"]:
            assert input_file.read() == b"postgres-custom-dump"

    monkeypatch.setattr(postgres_backup, "_database_command", _fake_database_command)
    monkeypatch.setattr(postgres_backup, "_run_streaming_command", fake_run)

    result = postgres_backup.backup_postgres(
        backup_dir,
        retention_days=30,
        now=datetime(2026, 9, 23, 12, 0, tzinfo=UTC),
    )

    target = Path(result["backup_file"])
    assert target.name == "progcons-20260923T120000Z.dump"
    assert target.read_bytes() == b"postgres-custom-dump"
    assert result["size_bytes"] == len(b"postgres-custom-dump")
    assert result["deleted_old_backups"] == [str(old)]
    assert not old.exists()
    assert [call[0] for call in calls] == ["pg_dump", "pg_restore"]


def test_failed_backup_removes_partial_file(tmp_path, monkeypatch):
    def fail_run(command, *, cwd, input_file=None, output_file=None):
        raise PostgresBackupError("pg_dump failed")

    monkeypatch.setattr(postgres_backup, "_database_command", _fake_database_command)
    monkeypatch.setattr(postgres_backup, "_run_streaming_command", fail_run)

    with pytest.raises(PostgresBackupError, match="pg_dump failed"):
        postgres_backup.backup_postgres(
            tmp_path,
            now=datetime(2026, 9, 23, 12, 0, tzinfo=UTC),
        )

    assert list(tmp_path.glob("*.partial")) == []
    assert list(tmp_path.glob("*.dump")) == []


def test_restore_validates_creates_safety_backup_and_is_transactional(tmp_path, monkeypatch):
    source = tmp_path / "progcons-20260922T120000Z.dump"
    source.write_bytes(b"restore-source")
    calls: list[list[str]] = []
    restored_inputs: list[bytes] = []

    def fake_run(command, *, cwd, input_file=None, output_file=None):
        calls.append(command)
        if command[0] == "pg_dump":
            output_file.write(b"safety-backup")
        elif command[:2] == ["pg_restore", "--list"]:
            assert input_file.read() in {b"restore-source", b"safety-backup"}
        elif command[0] == "pg_restore":
            restored_inputs.append(input_file.read())

    monkeypatch.setattr(postgres_backup, "_database_command", _fake_database_command)
    monkeypatch.setattr(postgres_backup, "_run_streaming_command", fake_run)

    result = postgres_backup.restore_postgres(source)

    safety = Path(result["safety_backup_file"])
    assert safety != source
    assert safety.read_bytes() == b"safety-backup"
    assert restored_inputs == [b"restore-source"]
    restore_command = next(
        command
        for command in calls
        if command[0] == "pg_restore" and "--single-transaction" in command
    )
    assert "--clean" in restore_command
    assert "--exit-on-error" in restore_command
    assert result["transactional_restore"] is True


def test_local_backend_uses_database_url_and_keeps_password_out_of_arguments(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("pg_dump.exe", "pg_restore.exe"):
        (bin_dir / name).touch()
    calls = []

    def fake_subprocess_run(command, **kwargs):
        calls.append((command, kwargs))
        if Path(command[0]).stem == "pg_dump":
            kwargs["stdout"].write(b"custom-dump")
        else:
            assert kwargs["stdin"].read() == b"custom-dump"
        return type("Result", (), {"returncode": 0, "stderr": b""})()

    monkeypatch.setattr(postgres_backup.subprocess, "run", fake_subprocess_run)
    url = "postgresql+psycopg://news:secret%40word@127.0.0.1:5433/progcons_local"
    result = postgres_backup.backup_postgres(
        tmp_path, backend="local", database_url=url, pg_bin_dir=bin_dir
    )
    restored = postgres_backup.restore_postgres(
        Path(result["backup_file"]), backend="local", database_url=url, pg_bin_dir=bin_dir
    )
    assert restored["safety_backup_file"]
    assert len(calls) == 6  # dump, list, list, safety dump, list, restore
    for command, kwargs in calls:
        assert "secret" not in " ".join(map(str, command))
        assert kwargs["env"]["PGPASSWORD"] == "secret@word"
        if "--list" not in command:
            assert command[command.index("-p") + 1] == "5433"
            assert command[command.index("-d") + 1] == "progcons_local"
    assert "--single-transaction" in calls[-1][0]


def test_local_backend_rejects_sqlite_before_creating_backup(tmp_path):
    with pytest.raises(PostgresBackupError, match="PostgreSQL DATABASE_URL"):
        postgres_backup.backup_postgres(tmp_path / "backup", backend="local", database_url="sqlite:///data/test.db")
    assert not (tmp_path / "backup").exists()
