from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import BinaryIO

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


class PostgresBackupError(RuntimeError):
    """Raised when a local PostgreSQL backup or restore cannot finish safely."""


def _compose_prefix(compose_file: Path) -> tuple[list[str], Path]:
    docker = shutil.which("docker")
    if not docker:
        raise PostgresBackupError(
            "docker 명령을 찾지 못했습니다. Docker Desktop이 실행 중이고 PATH에 있는지 확인하세요."
        )
    resolved = compose_file.expanduser().resolve()
    if not resolved.is_file():
        raise PostgresBackupError(f"Docker Compose 파일을 찾을 수 없습니다: {resolved}")
    return [docker, "compose", "-f", resolved.name], resolved.parent


def _run_streaming_command(
    command: list[str],
    *,
    cwd: Path,
    input_file: BinaryIO | None = None,
    output_file: BinaryIO | None = None,
    env: dict[str, str] | None = None,
) -> None:
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            stdin=input_file,
            stdout=output_file if output_file is not None else subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            check=False,
            **({"env": env} if env is not None else {}),
        )
    except OSError as exc:
        raise PostgresBackupError(f"명령을 실행하지 못했습니다: {exc}") from exc
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        if len(detail) > 2_000:
            detail = detail[-2_000:]
        raise PostgresBackupError(
            f"PostgreSQL 명령이 종료 코드 {result.returncode}로 실패했습니다.\n{detail}"
        )


def _database_command(
    compose_file: Path,
    service: str,
    program: str,
    *arguments: str,
) -> tuple[list[str], Path]:
    prefix, cwd = _compose_prefix(compose_file)
    return [*prefix, "exec", "-T", service, program, *arguments], cwd


def _local_command(
    program: str, database_url: str | None, pg_bin_dir: Path | None, *arguments: str
) -> tuple[list[str], Path, dict[str, str]]:
    try:
        url = make_url(database_url or "")
    except ArgumentError as exc:
        raise PostgresBackupError("local 백엔드에 유효한 PostgreSQL DATABASE_URL이 필요합니다.") from exc
    if not url.drivername.startswith("postgresql") or not url.host or not url.database:
        raise PostgresBackupError(
            "local 백엔드는 PostgreSQL DATABASE_URL(호스트와 DB 이름 포함)이 필요합니다."
        )
    if url.query and set(url.query) - {"sslmode"}:
        raise PostgresBackupError("local 백업은 DATABASE_URL의 sslmode 외 연결 옵션을 지원하지 않습니다.")
    if pg_bin_dir is not None:
        directory = pg_bin_dir.expanduser().resolve()
        binary = next((p for p in (directory / f"{program}.exe", directory / program) if p.is_file()), None)
    else:
        found = shutil.which(program)
        binary = Path(found) if found else None
    if binary is None:
        raise PostgresBackupError(
            f"{program} 명령을 찾지 못했습니다. PostgreSQL bin 폴더를 PATH에 넣거나 --pg-bin-dir을 지정하세요."
        )
    env = os.environ.copy()
    env.pop("PGPASSWORD", None)
    if url.password is not None:
        env["PGPASSWORD"] = url.password
    if "sslmode" in url.query:
        env["PGSSLMODE"] = str(url.query["sslmode"])
    env["PGCONNECT_TIMEOUT"] = "10"
    connection_args = [] if program == "pg_restore" and arguments == ("--list",) else [
        "-h", url.host, "-p", str(url.port or 5432),
        "-U", url.username or "postgres", "-d", url.database,
    ]
    command = [str(binary), *connection_args, *arguments]
    return command, Path.cwd(), env


def _command_for_backend(
    backend: str, compose_file: Path, service: str, program: str,
    *arguments: str, database_url: str | None = None, pg_bin_dir: Path | None = None,
) -> tuple[list[str], Path, dict[str, str] | None]:
    if backend == "local":
        return _local_command(program, database_url, pg_bin_dir, *arguments)
    if backend == "docker":
        command, cwd = _database_command(compose_file, service, program, *arguments)
        return command, cwd, None
    raise PostgresBackupError("backend는 docker 또는 local이어야 합니다.")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _prepare_output_directory(output_dir: Path) -> Path:
    target = output_dir.expanduser().resolve()
    try:
        target.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(prefix=".progcons-write-test-", dir=target):
            pass
    except OSError as exc:
        raise PostgresBackupError(
            f"백업 경로를 사용할 수 없습니다: {target}. 외장 드라이브 연결과 쓰기 권한을 확인하세요."
        ) from exc
    return target


def _prune_old_backups(output_dir: Path, retention_days: int, current: Path) -> list[str]:
    if retention_days <= 0:
        return []
    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    deleted: list[str] = []
    for candidate in output_dir.glob("progcons-*.dump"):
        if candidate == current or not candidate.is_file():
            continue
        modified = datetime.fromtimestamp(candidate.stat().st_mtime, tz=UTC)
        if modified >= cutoff:
            continue
        try:
            candidate.unlink()
        except OSError as exc:
            raise PostgresBackupError(f"오래된 백업을 삭제하지 못했습니다: {candidate}") from exc
        deleted.append(str(candidate))
    return deleted


def validate_postgres_backup(
    backup_file: Path,
    *,
    compose_file: Path = Path("compose.yaml"),
    service: str = "db",
    backend: str = "docker",
    database_url: str | None = None,
    pg_bin_dir: Path | None = None,
) -> None:
    source = backup_file.expanduser().resolve()
    if not source.is_file() or source.stat().st_size == 0:
        raise PostgresBackupError(f"유효한 백업 파일을 찾을 수 없습니다: {source}")
    command, cwd, env = _command_for_backend(
        backend, compose_file, service, "pg_restore", "--list",
        database_url=database_url, pg_bin_dir=pg_bin_dir,
    )
    with source.open("rb") as input_handle:
        _run_streaming_command(command, cwd=cwd, input_file=input_handle, **({"env": env} if env is not None else {}))


def backup_postgres(
    output_dir: Path,
    *,
    compose_file: Path = Path("compose.yaml"),
    service: str = "db",
    backend: str = "docker",
    database_url: str | None = None,
    pg_bin_dir: Path | None = None,
    database_user: str = "progcons",
    database_name: str = "progcons",
    retention_days: int = 30,
    now: datetime | None = None,
) -> dict:
    command, cwd, env = _command_for_backend(
        backend, compose_file, service, "pg_dump",
        "--format=custom", "--compress=9", "--no-owner",
        database_url=database_url, pg_bin_dir=pg_bin_dir,
    ) if backend == "local" else (None, None, None)
    target_dir = _prepare_output_directory(output_dir)
    timestamp = (now or datetime.now(UTC)).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    target = target_dir / f"progcons-{timestamp}.dump"
    sequence = 1
    while target.exists() or target.with_suffix(".dump.partial").exists():
        target = target_dir / f"progcons-{timestamp}-{sequence}.dump"
        sequence += 1
    partial = target.with_suffix(".dump.partial")

    if backend != "local":
        command, cwd, env = _command_for_backend(
            backend, compose_file, service, "pg_dump",
            "-U", database_user, "-d", database_name,
            "--format=custom", "--compress=9", "--no-owner",
        )
    try:
        with partial.open("xb") as output_handle:
            _run_streaming_command(command, cwd=cwd, output_file=output_handle, **({"env": env} if env is not None else {}))
        if partial.stat().st_size == 0:
            raise PostgresBackupError("pg_dump가 빈 백업 파일을 생성했습니다.")
        os.replace(partial, target)
        validate_postgres_backup(target, compose_file=compose_file, service=service,
                                 backend=backend, database_url=database_url, pg_bin_dir=pg_bin_dir)
    except Exception:
        partial.unlink(missing_ok=True)
        target.unlink(missing_ok=True)
        raise

    deleted = _prune_old_backups(target_dir, retention_days, target)
    return {
        "status": "completed",
        "backup_file": str(target),
        "size_bytes": target.stat().st_size,
        "sha256": _sha256(target),
        "retention_days": retention_days,
        "deleted_old_backups": deleted,
    }


def restore_postgres(
    backup_file: Path,
    *,
    compose_file: Path = Path("compose.yaml"),
    service: str = "db",
    backend: str = "docker",
    database_url: str | None = None,
    pg_bin_dir: Path | None = None,
    database_user: str = "progcons",
    database_name: str = "progcons",
    safety_backup_dir: Path | None = None,
    create_safety_backup: bool = True,
) -> dict:
    source = backup_file.expanduser().resolve()
    validate_postgres_backup(source, compose_file=compose_file, service=service,
                             backend=backend, database_url=database_url, pg_bin_dir=pg_bin_dir)

    safety_backup: dict | None = None
    if create_safety_backup:
        safety_backup = backup_postgres(
            safety_backup_dir or source.parent,
            compose_file=compose_file,
            service=service,
            backend=backend,
            database_url=database_url,
            pg_bin_dir=pg_bin_dir,
            database_user=database_user,
            database_name=database_name,
            retention_days=0,
        )

    arguments = ["--clean", "--if-exists", "--no-owner", "--exit-on-error", "--single-transaction"]
    if backend != "local":
        arguments[:0] = ["-U", database_user, "-d", database_name]
    command, cwd, env = _command_for_backend(
        backend, compose_file, service, "pg_restore", *arguments,
        database_url=database_url, pg_bin_dir=pg_bin_dir,
    )
    try:
        with source.open("rb") as input_handle:
            _run_streaming_command(command, cwd=cwd, input_file=input_handle, **({"env": env} if env is not None else {}))
    except PostgresBackupError as exc:
        safety_path = safety_backup["backup_file"] if safety_backup else "생성하지 않음"
        raise PostgresBackupError(
            f"복원에 실패했습니다. 복원 전 안전 백업: {safety_path}\n{exc}"
        ) from exc

    return {
        "status": "completed",
        "restored_from": str(source),
        "restored_sha256": _sha256(source),
        "safety_backup_file": safety_backup["backup_file"] if safety_backup else None,
        "transactional_restore": True,
    }
