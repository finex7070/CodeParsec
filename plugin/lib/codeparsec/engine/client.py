"""Talking to the daemon from the launcher and the command line."""
from __future__ import annotations

import http.client
import json
import os
import socket
from typing import Any

from ..core import paths

SECRET_HEADER = "X-CodeParsec-Secret"


def read_secret() -> str | None:
    try:
        return paths.secret_file().read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def ensure_secret() -> str:
    """Create the secret on first use. The file is readable by the current user only."""
    existing = read_secret()
    if existing:
        return existing
    import secrets          # imported late: only needed once per machine
    paths.ensure_dir(paths.data_home())
    value = secrets.token_urlsafe(32)
    fd = os.open(paths.secret_file(), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(value)
    return value


def port_is_free() -> bool:
    """Probe by binding. Connecting to a closed localhost port takes two seconds on Windows."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind(("127.0.0.1", paths.port()))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def request(path: str, payload: dict[str, Any] | None = None, *, timeout: float = 5.0,
            with_secret: bool = True) -> dict[str, Any]:
    """POST JSON (or GET when there is no payload) and return the parsed answer.

    Uses `http.client` directly: it imports in a third of the time of `urllib.request`, which matters
    because every command line call pays for it. Raises OSError when the daemon cannot be reached or
    refuses the request.
    """
    headers = {"Content-Type": "application/json"}
    if with_secret:
        secret = read_secret()
        if secret:
            headers[SECRET_HEADER] = secret
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    conn = http.client.HTTPConnection("127.0.0.1", paths.port(), timeout=timeout)
    try:
        conn.request("POST" if body is not None else "GET", path, body=body, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        if resp.status != 200:
            raise ConnectionError(f"HTTP {resp.status}")
    except http.client.HTTPException as exc:
        raise ConnectionError(str(exc)) from exc
    finally:
        conn.close()
    return json.loads(data) if data else {}


def health(timeout: float = 1.0) -> dict[str, Any] | None:
    """The daemon's health answer, or None when nothing (or something foreign) listens."""
    try:
        answer = request("/health", timeout=timeout, with_secret=False)
    except (OSError, ValueError):
        return None
    return answer if answer.get("app") == "codeparsec" else None
