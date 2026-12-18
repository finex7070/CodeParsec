"""Who may use the web interface: whoever holds a one-time key from `codeparsec open`, then a session cookie.

The command line proves itself to the daemon with the secret file; it asks for a key and opens the browser
with it. The key works once and for two minutes and becomes a session cookie (HttpOnly, SameSite=Strict).
Changes additionally need an Origin header of this very host and port, so another site cannot post forms.
"""
from __future__ import annotations

import hmac
import secrets
import threading
import time

KEY_SECONDS = 120
SESSION_SECONDS = 12 * 3600
COOKIE = "codeparsec_ui"


class UiAuth:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._keys: dict[str, float] = {}          # one-time key -> expiry
        self._sessions: dict[str, float] = {}      # session id -> last use

    def issue_key(self) -> str:
        key = secrets.token_urlsafe(24)
        with self._lock:
            now = time.time()
            self._keys = {k: t for k, t in self._keys.items() if t > now}
            self._keys[key] = now + KEY_SECONDS
        return key

    def redeem(self, key: str) -> str | None:
        """A session id for a valid key; the key is gone afterwards either way."""
        with self._lock:
            expiry = self._keys.pop(key, None) if key else None
            if expiry is None or expiry < time.time():
                return None
            session = secrets.token_urlsafe(32)
            self._sessions[session] = time.time()
            return session

    def check(self, session: str | None) -> bool:
        if not session:
            return False
        with self._lock:
            now = time.time()
            for known, last in list(self._sessions.items()):
                if now - last > SESSION_SECONDS:
                    del self._sessions[known]
            for known in self._sessions:
                if hmac.compare_digest(known.encode(), session.encode()):
                    self._sessions[known] = now
                    return True
        return False

    def end(self, session: str | None) -> None:
        with self._lock:
            self._sessions.pop(session or "", None)
