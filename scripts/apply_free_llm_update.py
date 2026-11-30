"""Apply the free LLM + Luna Batch upgrade, preserving secrets and data with rollback."""
from __future__ import annotations

import argparse
import ast
import hashlib
import io
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from zipfile import ZipFile

from dotenv.parser import parse_stream

VERSION = "0.16.65"
ENV_UPDATES = {"LLM_ROUTING_MODE": "free_first_batch"}
FILES = ('.env.example', 'pyproject.toml', 'uv.lock', 'src/progcons/__init__.py', 'src/progcons/config.py', 'src/progcons/gpt_client.py', 'src/progcons/free_llm_router.py', 'src/progcons/llm_state.py', 'src/progcons/llm_batch.py', 'src/progcons/publishing.py', 'src/progcons/research_cohort.py', 'src/progcons/scheduler.py', 'src/progcons/category_agents.py', 'src/progcons/control_plane.py', 'src/progcons/cli.py', 'src/progcons/usage_audit.py', 'README.md', 'docs/FREE_FIRST_LUNA_BATCH.md', 'scripts/apply_free_llm_update.py', 'tests/conftest.py', 'tests/test_publishing.py', 'tests/test_reader_update.py', 'tests/test_free_llm_router.py', 'tests/test_free_llm_update.py', 'docs/OPTIMIZATION_APPLY_0_16_63.md', 'docs/README.md', 'docs/DEVELOPMENT_HISTORY.md', 'src/progcons/paid_llm_backup.py', 'tests/test_paid_llm_backup.py', 'docs/PAID_LLM_BACKUP.md')

def version(data):
    for node in ast.parse(data.decode()).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__version__"
                                               for t in node.targets):
            return ast.literal_eval(node.value)
    raise ValueError("version declaration missing")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write(path, data, *, mode=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    if mode is None:
        mode = (path.stat().st_mode & 0o777) if path.exists() else (
            0o600 if path.name == ".env" else 0o644)
    temp = path.with_name(path.name + ".reader-update-tmp")
    descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
        temp.chmod(mode)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def merge_env(data):
    """Preserve other dotenv bindings verbatim, including multiline secrets."""
    text = data.decode("utf-8-sig")
    bom = b"\xef\xbb\xbf" if data.startswith(b"\xef\xbb\xbf") else b""
    newline = "\r\n" if "\r\n" in text else "\n"
    seen, output = set(), []
    for binding in parse_stream(io.StringIO(text, newline="")):
        if binding.error:
            raise ValueError("invalid .env syntax; repair it before applying the update")
        key = binding.key.upper() if binding.key else None
        if key not in ENV_UPDATES:
            output.append(binding.original.string)
        elif key not in seen:
            # Binding strings can start with empty lines. Keep their line spacing.
            original = binding.original.string
            prefix = original[:len(original) - len(original.lstrip("\r\n"))]
            output.append(prefix + key + "=" + ENV_UPDATES[key] + newline)
            seen.add(key)
    result = "".join(output)
    if result and not result.endswith(("\n", "\r")):
        result += newline
    result += "".join(key + "=" + value + newline
                      for key, value in ENV_UPDATES.items() if key not in seen)
    return bom + result.encode("utf-8")


def check_path(path, target):
    if path.is_symlink() or any(parent.is_symlink()
                                for parent in path.parents if parent != target.parent):
        raise ValueError("update target must not traverse symlinks")


def clear_bytecode(target):
    for path in (target / "src/progcons").rglob("*.pyc"):
        path.unlink()
    for path in (target / "__pycache__").glob("streamlit_app.*.pyc"):
        path.unlink()


def apply(archive: Path, target: Path):
    target = target.resolve()
    current = version((target / "src/progcons/__init__.py").read_bytes())
    if not (target / "streamlit_app.py").is_file() or current not in {"0.16.63", "0.16.64", VERSION}:
        raise ValueError("target must be an existing 0.16.63/0.16.64 checkout (or identical 0.16.65)")
    with ZipFile(archive) as z:
        prefixes = [prefix for prefix in ("progcons-news/", "progcons-news-poc/")
                    if prefix + "src/progcons/__init__.py" in z.namelist()]
        if len(prefixes) != 1:
            raise ValueError("expected exactly one supported project root")
        prefix = prefixes[0]
        if version(z.read(prefix + "src/progcons/__init__.py")) != VERSION:
            raise ValueError("archive is not 0.16.65; nothing was changed")
        contents = {name: z.read(prefix + name) for name in FILES}
    if b'version = "0.16.65"' not in contents["pyproject.toml"]:
        raise ValueError("archive package version mismatch")
    changed = [name for name, data in contents.items()
               if not (target / name).is_file() or (target / name).read_bytes() != data]
    if current == VERSION and changed:
        raise ValueError("0.16.65 has different files; refusing to overwrite: " + ", ".join(changed))
    env_path = target / ".env"
    check_path(env_path, target)
    old_env = env_path.read_bytes() if env_path.exists() else b""
    contents[".env"] = merge_env(old_env)
    if not env_path.exists() or old_env != contents[".env"]:
        changed.append(".env")
    if not changed:
        clear_bytecode(target)
        return {"status": "already-current", "version": VERSION, "target": str(target)}
    for name in changed:
        check_path(target / name, target)
    backup_root = target / "backups"
    check_path(backup_root, target)
    backup_root.mkdir(exist_ok=True)
    backup = backup_root / ("free-llm-0.16.65-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ"))
    backup.mkdir(mode=0o700, exist_ok=False)
    records = []
    for name in changed:
        path = target / name
        old = path.read_bytes() if path.exists() else None
        if old is not None:
            write(backup / name, old, mode=0o600 if name == ".env" else None)
        records.append({"path": name, "existed": old is not None,
                        "old_sha256": digest(old) if old is not None else None,
                        "new_sha256": digest(contents[name])})
    metadata = {"target": str(target), "version": VERSION, "files": records}
    write(backup / "update.json", json.dumps(metadata, indent=2).encode())
    completed = []
    try:
        for record in records:
            name = record["path"]
            write(target / name, contents[name])
            completed.append(record)
        clear_bytecode(target)
    except BaseException:
        for record in reversed(completed):
            path = target / record["path"]
            if record["existed"]:
                write(path, (backup / record["path"]).read_bytes())
            else:
                path.unlink()
        clear_bytecode(target)
        raise
    return {"status": "applied", "version": VERSION, "files": len(records),
            "env_keys": list(ENV_UPDATES),
            "backup": str(backup), "target": str(target)}


def rollback(backup: Path):
    metadata = json.loads((backup / "update.json").read_text())
    target = Path(metadata["target"])
    records = metadata["files"]
    for r in records:
        if r["path"] not in (*FILES, ".env"):
            raise ValueError("unexpected backup path")
        path = target / r["path"]
        check_path(path, target)
        if not path.is_file() or digest(path.read_bytes()) != r["new_sha256"]:
            raise ValueError("file changed since update; refusing rollback: " + r["path"])
        if r["existed"] and digest((backup / r["path"]).read_bytes()) != r["old_sha256"]:
            raise ValueError("backup checksum mismatch")
    for r in records:
        path = target / r["path"]
        if r["existed"]:
            write(path, (backup / r["path"]).read_bytes())
        else:
            path.unlink()
    clear_bytecode(target)
    return {"status": "rolled-back", "target": str(target), "files": len(records)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--archive", type=Path)
    source.add_argument("--rollback", type=Path)
    parser.add_argument("--target", type=Path, default=Path.cwd())
    args = parser.parse_args()
    try:
        result = rollback(args.rollback) if args.rollback else apply(args.archive, args.target)
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(2, f"Free LLM update stopped: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
