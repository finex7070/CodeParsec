"""The engine's own Python environment.

A virtual environment in the data home holds the third-party packages. A marker file records the
hash of the requirements and the Python version, so later starts only compare two strings.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

from ..core import paths

LIB_DIR = Path(__file__).resolve().parents[2]            # plugin/lib
REQUIREMENTS = LIB_DIR.parent / "requirements.txt"       # plugin/requirements.txt
_MARKER = ".codeparsec-env"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _wanted() -> str:
    try:
        text = REQUIREMENTS.read_text(encoding="utf-8")
    except OSError:
        text = ""
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    return hashlib.sha256((version + "\n" + text).encode("utf-8")).hexdigest()


def venv_python(windowless: bool = False) -> Path:
    venv = paths.venv_dir()
    if os.name == "nt":
        return venv / "Scripts" / ("pythonw.exe" if windowless else "python.exe")
    return venv / "bin" / "python"


def is_ready() -> bool:
    try:
        return (paths.venv_dir() / _MARKER).read_text(encoding="utf-8").strip() == _wanted() and venv_python().exists()
    except OSError:
        return False


def _run(cmd: list[str]) -> None:
    subprocess.run(cmd, check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.PIPE, creationflags=_NO_WINDOW)


def has_uv() -> bool:
    return shutil.which("uv") is not None


def _venv_fits() -> bool:
    """The environment exists and was made from this Python version. Then only the packages need
    updating: recreating it would overwrite the interpreter, which on Windows fails while the
    calling process runs from that very environment."""
    try:
        cfg = (paths.venv_dir() / "pyvenv.cfg").read_text(encoding="utf-8")
    except OSError:
        return False
    wanted = f"{sys.version_info.major}.{sys.version_info.minor}"
    for line in cfg.splitlines():
        key, _, value = line.partition("=")
        if key.strip() in ("version", "version_info"):
            parts = value.strip().split(".")
            return venv_python().exists() and ".".join(parts[:2]) == wanted
    return False


def create() -> None:
    """Create or refresh the environment. Uses uv when available (about a second), else venv and pip."""
    venv = paths.venv_dir()
    paths.ensure_dir(venv.parent)
    base = sys.executable if sys.prefix == sys.base_prefix else str(Path(sys.base_prefix) / ("python.exe" if os.name == "nt" else "bin/python3"))
    fits = _venv_fits()
    if has_uv():
        if not fits:
            _run(["uv", "venv", str(venv), "--python", base, "--allow-existing", "-q"])
        if REQUIREMENTS.exists():
            _run(["uv", "pip", "install", "-q", "--python", str(venv_python()), "-r", str(REQUIREMENTS)])
    else:
        if not fits:
            _run([base, "-m", "venv", str(venv)])
        if REQUIREMENTS.exists():
            _run([str(venv_python()), "-m", "pip", "install", "-q", "--disable-pip-version-check", "-r", str(REQUIREMENTS)])
    (venv / _MARKER).write_text(_wanted(), encoding="utf-8")


def engine_env() -> dict[str, str]:
    """Environment for engine processes: our package on the import path, nothing else changed."""
    env = dict(os.environ)
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(LIB_DIR) + (os.pathsep + existing if existing else "")
    env["PYTHONUTF8"] = "1"
    return env


if __name__ == "__main__":
    # Used for the background install when uv is missing.
    create()
