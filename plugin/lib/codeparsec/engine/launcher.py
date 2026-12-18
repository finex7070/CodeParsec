"""Starting the daemon and handling the `SessionStart` hook.

The hook must return quickly and must never break the session: every failure ends with exit code 0
and at most a short note.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

from ..core import paths
from . import bootstrap, client, context

_DETACHED = 0
if os.name == "nt":
    _DETACHED = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP


def _spawn(cmd: list[str]) -> None:
    """Start a process that outlives this one, without a window and without inherited handles."""
    kwargs: dict = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        close_fds=True, env=bootstrap.engine_env(), cwd=str(paths.ensure_dir(paths.data_home())))
    if os.name == "nt":
        kwargs["creationflags"] = _DETACHED
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(cmd, **kwargs)


def ensure_daemon(wait: float = 4.0) -> tuple[bool, str]:
    """Make sure a ready daemon answers. Returns (ok, note for the user when not ok)."""
    if not client.port_is_free():
        info = client.health(1.0)
        if info is None:
            return False, f"CodeParsec: port {paths.port()} is used by another program; the engine does not start."
        if info.get("ready"):
            return True, ""
    else:
        if not bootstrap.is_ready():
            if bootstrap.has_uv():
                try:
                    bootstrap.create()
                except (subprocess.CalledProcessError, OSError) as exc:
                    detail = getattr(exc, "stderr", b"") or b""
                    return False, "CodeParsec: setting up the Python environment failed. " + detail.decode("utf-8", "replace")[-300:]
            else:
                # pip needs around ten seconds; do it in the background and start with the next session.
                _spawn([sys.executable, "-m", "codeparsec.engine.bootstrap"])
                return False, "CodeParsec sets up its Python environment on first start and is active from the next session on."
        client.ensure_secret()
        _spawn([str(bootstrap.venv_python(windowless=True)), "-m", "codeparsec.engine.daemon"])
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        info = client.health(0.5) if not client.port_is_free() else None
        if info and info.get("ready"):
            return True, ""
        time.sleep(0.05)
    return False, "CodeParsec: the engine did not answer in time (see daemon.log in the data folder)."


def stop_daemon() -> bool:
    if client.port_is_free() or client.health(1.0) is None:
        return False
    try:
        client.request("/shutdown", {}, timeout=3.0)
    except OSError:
        return False
    return True


def plugin_options() -> dict[str, bool]:
    """Values from Claude Code's settings dialog. Hook processes get them as environment variables."""
    out: dict[str, bool] = {}
    for key, value in os.environ.items():
        if key.startswith("CLAUDE_PLUGIN_OPTION_"):
            word = value.strip().lower()
            if word in ("true", "false"):
                out[key[len("CLAUDE_PLUGIN_OPTION_"):].lower()] = word == "true"
    return out


def session_start() -> int:
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
    except ValueError:
        data = {}
    try:
        ok, note = ensure_daemon()
        if not ok:
            if note:
                print(json.dumps({"systemMessage": note}, ensure_ascii=False))
            return 0
        data["plugin_options"] = plugin_options()
        answer = client.request("/session/register", data, timeout=5.0)
        try:
            line = context.apply_on_install()
        except (OSError, ValueError):      # unreadable settings stay as they are; the next session tries again
            line = ""
        if line:
            answer = answer or {}
            output = answer.setdefault("hookSpecificOutput", {"hookEventName": "SessionStart"})
            output["additionalContext"] = "\n\n".join(t for t in (line, output.get("additionalContext")) if t)
        if answer:
            print(json.dumps(answer, ensure_ascii=False))
    except Exception as exc:               # a broken engine must not disturb the session
        print(json.dumps({"systemMessage": f"CodeParsec: start failed ({type(exc).__name__})."}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(session_start() if sys.argv[1:2] == ["session-start"] else 2)
