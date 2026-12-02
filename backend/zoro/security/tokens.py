from __future__ import annotations

import json
import os
import secrets
from pathlib import Path

from fastapi import HTTPException, Request, status


def generate_token() -> str:
    return secrets.token_urlsafe(32)


def tokens_match(provided: str | None, expected: str) -> bool:
    if not provided:
        return False
    return secrets.compare_digest(provided.encode(), expected.encode())


def bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer":
        return None
    return value.strip() or None


def require_token(request: Request) -> None:
    expected: str = request.app.state.api_token
    if not tokens_match(bearer_token(request), expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid API token",
            headers={"WWW-Authenticate": "Bearer"},
        )


def write_runtime_file(path: Path, *, port: int, token: str) -> None:
    """Atomically publish connection details for the desktop shell."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps({"port": port, "token": token, "pid": os.getpid()}), encoding="utf-8"
    )
    os.replace(tmp, path)


def remove_runtime_file(path: Path) -> None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if data.get("pid") == os.getpid():
        path.unlink(missing_ok=True)
