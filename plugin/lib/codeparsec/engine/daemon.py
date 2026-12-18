"""The background service. One process per machine; it is the only writer of engine data.

Security: listens on localhost only. Hook calls are accepted for registered sessions only; the
launcher and the command line prove themselves with a secret from a file. Hooks of unknown sessions get an empty answer
and change nothing. Requests that carry an
`Origin` header or a foreign `Host` come from a browser and are refused.
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .. import __version__
from ..core import config, paths
from . import archive, client, commands, hooks, image, pdf
from .state import Engine

log = logging.getLogger("codeparsec.daemon")
MAX_BODY = 32 * 1024 * 1024
_GRACE_NO_SESSIONS = 5 * 60      # keep running this long after the last session ended
_MAX_IDLE_WITH_SESSIONS = 12 * 3600
# Hooks read by curl in a command hook: they answer with a plain body, and with nothing when there is nothing to say.
_PLAIN_HOOKS = ("/hook/PreToolUseRewrite", "/hook/PreCompact")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # The stdlib default would let a second daemon bind the same port on Windows.
    allow_reuse_address = False

    def __init__(self, engine: Engine):
        self.engine = engine
        super().__init__(("127.0.0.1", paths.port()), Handler)

    def server_bind(self) -> None:
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class Handler(BaseHTTPRequestHandler):
    server: Server
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:   # silence the default stderr logging
        pass

    # -- helpers ----------------------------------------------------------

    def _send(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_empty(self) -> None:
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_text(self, text: str) -> None:
        body = text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _from_browser(self) -> bool:
        if self.headers.get("Origin") is not None:
            return True
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        return host not in ("127.0.0.1", "localhost")

    def _has_secret(self) -> bool:
        given = self.headers.get(client.SECRET_HEADER) or ""
        expected = self.server.engine.secret
        return bool(expected) and hmac.compare_digest(given.encode(), expected.encode())

    def _read_json(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if length < 0 or length > MAX_BODY:
            return None
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    # -- routes -----------------------------------------------------------

    def _ui(self, method: str) -> None:
        """The local web interface. It has its own rules (cookie, same origin) instead of the secret."""
        from .web import app
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        if host not in ("127.0.0.1", "localhost"):                   # DNS rebinding
            return self._send(403, {})
        body = b""
        if method == "POST":
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > 1024 * 1024:
                return self._send(400, {})
            body = self.rfile.read(length)
        engine = self.server.engine
        engine.last_request = time.monotonic()
        headers = {k.lower(): v for k, v in self.headers.items()}
        try:
            resp = app.handle(engine, app.parse(method, self.path, headers, body))
        except Exception:
            log.exception("web request %s failed", self.path)
            resp = app.Response(500, "Internal error, details in the daemon log.".encode("utf-8"), [("Content-Type", "text/plain; charset=utf-8")])
        self.send_response(resp.status)
        for name, value in resp.headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(resp.body)))
        self.send_header("Content-Security-Policy", app.CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if not any(n == "Cache-Control" for n, _ in resp.headers):
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(resp.body)

    def do_GET(self) -> None:
        engine = self.server.engine
        if self.path == "/ui" or self.path.startswith("/ui/") or self.path.startswith("/ui?"):
            return self._ui("GET")
        if self._from_browser():
            return self._send(403, {})
        if self.path == "/health":
            # Health polls must not keep an idle daemon alive, so last_request stays untouched.
            return self._send(200, {"app": "codeparsec", "version": __version__, "ready": engine.ready, "pid": os.getpid()})
        self._send(404, {})

    def do_POST(self) -> None:
        engine = self.server.engine
        if self.path.startswith("/ui/"):
            return self._ui("POST")
        if self._from_browser():
            return self._send(403, {})
        data = self._read_json()
        if data is None:
            return self._send(400, {})
        engine.last_request = time.monotonic()
        try:
            if self.path.startswith("/hook/"):
                if engine.known(data.get("session_id")) is None:
                    # Not a session of this daemon (for example while a test daemon with another data folder holds
                    # the port): answer "nothing to do" instead of an error, which Claude Code shows on every tool call.
                    return self._send_empty() if self.path in _PLAIN_HOOKS else self._send(200, {})
                event = self.path[len("/hook/"):]
                answer = hooks.dispatch(engine, event, data)
                if event == "PreCompact":
                    # Read by a command hook through curl: its stdout goes verbatim into the summary instructions.
                    return self._send_text(str(answer.get("text") or ""))
                if event == "PreToolUseRewrite" and not answer:
                    # Read by a command hook through curl: no output at all is "nothing to decide".
                    # An empty object made the desktop app report a hook without a usable answer.
                    return self._send_empty()
                return self._send(200, answer)
            if not self._has_secret():
                return self._send(403, {})
            if self.path == "/session/register":
                return self._send(200, hooks.session_start(engine, data))
            if self.path == "/cli":
                code, text = commands.run(engine, [str(a) for a in data.get("argv", [])], str(data.get("cwd") or "."))
                return self._send(200, {"code": code, "text": text})
            if self.path == "/shutdown":
                self._send(200, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            self._send(404, {})
        except Exception:                       # never let a handler error reach the session
            log.exception("request %s failed", self.path)
            if self.path in _PLAIN_HOOKS:
                return self._send_empty()
            self._send(200, {})


def _idle_watch(server: Server) -> None:
    engine = server.engine
    last_prune = 0.0
    while True:
        time.sleep(30)
        if time.monotonic() - last_prune > 6 * 3600 or last_prune == 0.0:
            last_prune = time.monotonic()
            try:
                archive.prune(config.load().get("token_saving", "archive_days"))
                image.prune()
                pdf.prune()
            except OSError:
                pass
        idle = time.monotonic() - engine.last_request
        with engine.lock:
            has_sessions = bool(engine.sessions)
        limit_minutes = config.load().get("daemon", "idle_minutes")
        limit = max(_GRACE_NO_SESSIONS, limit_minutes * 60) if not has_sessions else _MAX_IDLE_WITH_SESSIONS
        if idle > limit:
            log.info("idle for %.0f s, stopping", idle)
            server.shutdown()
            return


def _index_sessions(server: Server) -> None:
    """Keeps the search index over the local transcripts current, in small slices."""
    engine = server.engine
    time.sleep(2)                               # let the first session start in peace
    while True:
        try:
            if config.load().enabled("sessions"):
                result = engine.sessions_index().update(budget_seconds=3.0)
                if result.get("pending"):
                    time.sleep(0.5)             # more to do: carry on soon, but leave room for requests
                    continue
        except Exception:
            log.exception("updating the session index failed")
        time.sleep(60)


def main() -> int:
    paths.ensure_dir(paths.data_home())
    logging.basicConfig(filename=paths.daemon_log(), level=logging.INFO, encoding="utf-8",
                        format="%(asctime)s %(levelname)s %(message)s")
    engine = Engine()
    try:
        # Bind first: the port is the lock that keeps a second daemon from starting.
        server = Server(engine)
    except OSError as exc:
        log.info("port %s is taken, not starting: %s", paths.port(), exc)
        return 3
    engine.secret = client.ensure_secret()
    if merged := paths.merge_former_caches():
        log.info("former cache folders merged into %s: %s", paths.cache_home(), merged)
    paths.daemon_pid_file().write_text(str(os.getpid()), encoding="utf-8")
    threading.Thread(target=_idle_watch, args=(server,), daemon=True).start()
    threading.Thread(target=_index_sessions, args=(server,), daemon=True).start()
    engine.ready = True
    log.info("codeparsec %s listening on 127.0.0.1:%s, pid %s", __version__, paths.port(), os.getpid())
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        server.server_close()
        engine.close_store()
        engine.close_sessions_index()
        try:
            paths.daemon_pid_file().unlink()
        except OSError:
            pass
        log.info("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
