"""Explicit, fail-closed authorization for operator-only HTTP write APIs."""
from __future__ import annotations

import secrets

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer


def write_authenticator(settings):
    """Use an independent server-side token; HTTP Basic/cookies grant no access."""
    bearer = HTTPBearer(auto_error=False, scheme_name="WriteAPI",
                        description="Operator-only token from API_WRITE_TOKEN. Use HTTPS.")
    credentials_dependency = Depends(bearer)

    def authenticate(
        credentials: HTTPAuthorizationCredentials | None = credentials_dependency,
    ) -> None:
        expected = settings.api_write_token
        # A generated URL-safe token of 32 random bytes is recommended. Reject
        # accidental blanks, weak short values and values unsuitable for headers.
        if not (32 <= len(expected) <= 256 and expected.isascii()
                and all(33 <= ord(char) <= 126 for char in expected)):
            raise HTTPException(503, "관리 API가 비활성화되어 있습니다.")
        if credentials is None or not secrets.compare_digest(
            credentials.credentials.encode("utf-8"), expected.encode("utf-8")
        ):
            raise HTTPException(401, "관리 API 인증이 필요합니다.",
                                headers={"WWW-Authenticate": "Bearer"})

    return authenticate
