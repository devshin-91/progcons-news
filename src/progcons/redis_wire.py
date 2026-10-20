"""Tiny synchronous RESP client for the few cache commands used by this app.

Each call uses a short-lived socket, so one broken connection cannot be shared
between Streamlit sessions or worker processes. Redis remains optional.
"""

from __future__ import annotations

import socket
import ssl
from urllib.parse import unquote, urlsplit


class RedisClient:
    def __init__(self, url: str):
        parsed = urlsplit(url)
        if parsed.scheme not in {"redis", "rediss"} or not parsed.hostname:
            raise ValueError("REDIS_URL must use redis:// or rediss:// and include a host")
        self.host = parsed.hostname
        self.port = parsed.port or 6379
        self.username = unquote(parsed.username) if parsed.username else None
        self.password = unquote(parsed.password) if parsed.password else None
        self.database = int(parsed.path.lstrip("/") or "0")
        if self.database < 0:
            raise ValueError("Redis database number must not be negative")
        self.tls = parsed.scheme == "rediss"

    @staticmethod
    def _encode(parts: tuple) -> bytes:
        arguments = [str(value).encode("utf-8") for value in parts]
        return b"*" + str(len(arguments)).encode() + b"\r\n" + b"".join(
            b"$" + str(len(arg)).encode() + b"\r\n" + arg + b"\r\n" for arg in arguments
        )

    @staticmethod
    def _read(stream):
        header = stream.readline()
        if not header.endswith(b"\r\n"):
            raise ConnectionError("Incomplete Redis response")
        kind, content = header[:1], header[1:-2]
        if kind == b"-":
            raise RuntimeError("Redis command failed: " + content.decode(errors="replace"))
        if kind == b"+":
            return content
        if kind == b":":
            return int(content)
        if kind == b"$":
            length = int(content)
            if length == -1:
                return None
            value = stream.read(length + 2)
            if len(value) != length + 2 or not value.endswith(b"\r\n"):
                raise ConnectionError("Incomplete Redis bulk response")
            return value[:-2]
        raise RuntimeError("Unexpected Redis response")

    def _command(self, *parts):
        with socket.create_connection((self.host, self.port), timeout=0.3) as connection:
            connection.settimeout(0.5)
            if self.tls:
                connection = ssl.create_default_context().wrap_socket(
                    connection, server_hostname=self.host
                )
            with connection, connection.makefile("rb") as stream:
                if self.password:
                    auth = ("AUTH", self.username, self.password) if self.username else (
                        "AUTH", self.password
                    )
                    connection.sendall(self._encode(auth))
                    self._read(stream)
                if self.database:
                    connection.sendall(self._encode(("SELECT", self.database)))
                    self._read(stream)
                connection.sendall(self._encode(parts))
                return self._read(stream)

    def get(self, key: str) -> bytes | None:
        return self._command("GET", key)

    def set(self, key: str, value: str) -> None:
        self._command("SET", key, value)

    def setnx(self, key: str, value: str) -> bool:
        return bool(self._command("SETNX", key, value))

    def setex(self, key: str, seconds: int, value: str) -> None:
        self._command("SETEX", key, seconds, value)
