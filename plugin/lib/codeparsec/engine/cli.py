"""Client side of the `codeparsec` command line. It forwards to the daemon, which does the work."""
from __future__ import annotations

import os
import sys

from ..core import paths
from . import client


def _daemon_command(args: list[str]) -> int:
    from . import launcher
    sub = args[0] if args else "status"
    if sub == "start":
        ok, note = launcher.ensure_daemon()
        print("Daemon running." if ok else note)
        return 0 if ok else 1
    if sub == "stop":
        print("Daemon stopping." if launcher.stop_daemon() else "No daemon running.")
        return 0
    if sub == "status":
        info = None if client.port_is_free() else client.health(1.0)
        if info:
            print(f"Daemon running (PID {info.get('pid')}, version {info.get('version')}, port {paths.port()}).")
            return 0
        print("No daemon running.")
        return 1
    print("codeparsec daemon start|stop|status")
    return 2


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    if argv[:1] == ["daemon"]:
        return _daemon_command(argv[1:])
    if argv[:1] == ["open"]:
        return _open_ui()
    if argv[:1] == ["run"] and argv[-1] not in ("-h", "--help"):
        return _run(argv[1:])
    piped = None
    if argv[:1] in (["logs"], ["diff"]) and "-" in argv[1:]:
        # A pipe such as `adb logcat -d | codeparsec logs -`: the daemon reads files, so park the input in one.
        piped = paths.ensure_dir(paths.cache_home() / "pipe") / f"stdin-{os.getpid()}.log"
        with piped.open("wb") as fh:
            while chunk := sys.stdin.buffer.read(1 << 20):
                fh.write(chunk)
        if argv[0] == "diff":
            argv = argv[:argv.index("-") + 1] + [str(piped)] + argv[argv.index("-") + 1:]     # `diff - <file>`
        else:
            argv = [str(piped) if a == "-" else a for a in argv]
    try:
        return _forward(argv, hide=str(piped) if piped is not None else None)
    finally:
        if piped is not None:
            try:
                piped.unlink()
            except OSError:
                pass


def _run(args: list[str]) -> int:
    """Run the command here, in the caller's environment; the daemon only condenses what it printed."""
    import shutil
    import subprocess
    from . import runner
    opts, cmd = runner.split_client_args(args)
    if not cmd:
        print(runner.USAGE, file=sys.stderr)
        return 2
    out = paths.ensure_dir(paths.cache_home() / "pipe") / f"run-{os.getpid()}.log"
    resolved = shutil.which(cmd[0]) if len(cmd) > 1 or " " not in cmd[0] else None
    try:
        with out.open("wb") as fh:
            if resolved:
                proc = subprocess.run([resolved, *cmd[1:]], stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
            else:
                line = cmd[0] if len(cmd) == 1 else subprocess.list2cmdline(cmd)
                proc = subprocess.run(line, shell=True, stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        code = proc.returncode
    except OSError as exc:
        print(f"CodeParsec: command could not be run ({exc}).", file=sys.stderr)
        out.unlink(missing_ok=True)
        return 127
    try:
        answer = _forward(["run", "--file", str(out), "--exit", str(code), *opts, "--", *cmd], hide=str(out))
    finally:
        out.unlink(missing_ok=True)
    return code if answer in (0, code) else answer


_TIMEOUT_NOTE = ("CodeParsec: no engine answer within 60 s; command still running. "
                 "Do not repeat it; check `codeparsec status`.")


def _open_ui() -> int:
    """Ask the daemon for a one-time key and open the default browser with it."""
    import webbrowser
    answer = _ask(["open"])
    if answer is None:
        return 1
    url = str(answer.get("text", "")).strip()
    if int(answer.get("code", 1)) != 0 or not url.startswith("http://127.0.0.1:"):
        print(url or "CodeParsec: could not open the UI.", file=sys.stderr)
        return 1
    plain = url.split("/login", 1)[0] + "/"
    try:
        opened = webbrowser.open(url)
    except Exception:
        opened = False
    if opened:
        print(f"CodeParsec UI opened in the default browser: {plain}")
        return 0
    # No browser to start (for example over SSH): the link works once and for two minutes.
    print(f"No browser could be started. Open this link once (valid for two minutes): {url}")
    return 0


def _ask(argv: list[str]) -> dict | None:
    """The daemon's answer to a command, starting the daemon when needed; None after printing why not."""
    payload = {"argv": argv, "cwd": os.getcwd()}
    answer = None
    if not client.port_is_free():
        try:
            answer = client.request("/cli", payload, timeout=60.0)
        except TimeoutError:
            print(_TIMEOUT_NOTE, file=sys.stderr)
            return None
        except OSError:
            answer = None
    if answer is None:
        from . import launcher
        ok, note = launcher.ensure_daemon()
        if not ok:
            print(note, file=sys.stderr)
            return None
        try:
            answer = client.request("/cli", payload, timeout=60.0)
        except TimeoutError:
            print(_TIMEOUT_NOTE, file=sys.stderr)
            return None
        except OSError as exc:
            print(f"CodeParsec: the engine does not answer ({exc}).", file=sys.stderr)
            return None
    return answer


def _forward(argv: list[str], hide: str | None = None) -> int:
    payload = {"argv": argv, "cwd": os.getcwd()}
    answer = None
    if not client.port_is_free():
        # Usual case: the daemon runs. Ask it directly and skip every other check.
        try:
            answer = client.request("/cli", payload, timeout=60.0)
        except TimeoutError:
            # The daemon is there but busy: sending the command again would run it twice.
            print(_TIMEOUT_NOTE, file=sys.stderr)
            return 1
        except OSError:
            answer = None
    if answer is None:
        from . import launcher      # imported late: starting the daemon is the rare case
        ok, note = launcher.ensure_daemon()
        if not ok:
            print(note, file=sys.stderr)
            return 1
        try:
            answer = client.request("/cli", payload, timeout=60.0)
        except TimeoutError:
            print(_TIMEOUT_NOTE, file=sys.stderr)
            return 1
        except OSError as exc:
            print(f"CodeParsec: the engine does not answer ({exc}).", file=sys.stderr)
            return 1
    text = answer.get("text", "")
    if hide:
        text = text.replace(hide, "(input)")      # the parked pipe input has no name worth showing
    code = int(answer.get("code", 1))
    if text:
        print(text, file=sys.stdout if code == 0 else sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
