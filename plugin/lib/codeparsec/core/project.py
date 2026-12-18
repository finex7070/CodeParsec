"""Which project a folder belongs to.

The marker file `.codeparsec/project` is authoritative: it assigns its folder and everything below
to one project. Without a marker the project is recognised by root commit, then by git remote, and
the marker is written. Without a match the user decides once per path.
"""
from __future__ import annotations

import os
import re
import subprocess
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import paths, tomlio

MARKER_DIR = ".codeparsec"
MARKER_NAME = "project"
_GIT_TIMEOUT = 5


@dataclass
class Project:
    id: str
    name: str
    root_commits: list[str] = field(default_factory=list)
    remotes: list[str] = field(default_factory=list)


@dataclass
class GitInfo:
    toplevel: Path
    root_commits: list[str]
    remotes: list[str]


@dataclass
class Resolution:
    """Outcome of resolving a folder.

    kind: "project" (assigned), "none" (user chose to work without a project here),
          "unassigned" (the user has to decide).
    """
    kind: str
    project: Project | None = None
    root: Path | None = None          # folder the assignment applies to
    persisted: bool = True            # False when the marker could not be written
    how: str = ""                     # "marker", "root-commit", "remote", "assigned", "none"


# ---------------------------------------------------------------------------
# git
# ---------------------------------------------------------------------------

def _git(cwd: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=_GIT_TIMEOUT, stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def normalize_remote(url: str) -> str:
    """Bring SSH and HTTPS forms of the same remote to one string: `host/path`, host lower-cased."""
    url = url.strip()
    m = re.match(r"^[\w.\-]+@([^:/]+):(.+)$", url)            # git@host:owner/repo.git
    if m:
        host, path = m.group(1), m.group(2)
    else:
        m = re.match(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://(?:[^@/]+@)?([^/:]+)(?::\d+)?/(.+)$", url)
        if not m:
            return url.rstrip("/").removesuffix(".git")
        host, path = m.group(1), m.group(2)
    path = path.rstrip("/").removesuffix(".git")
    return f"{host.lower()}/{path}"


def git_info(cwd: Path) -> GitInfo | None:
    top = _git(cwd, "rev-parse", "--show-toplevel")
    if not top:
        return None
    toplevel = Path(top)
    roots: list[str] = []
    if _git(toplevel, "rev-parse", "--is-shallow-repository") != "true":
        # In a shallow clone the real root commit is missing; the remote decides then.
        listing = _git(toplevel, "rev-list", "--max-parents=0", "HEAD")
        roots = listing.split() if listing else []
    remotes: list[str] = []
    names = (_git(toplevel, "remote") or "").split()
    for name in sorted(names, key=lambda n: (n != "origin", n)):   # origin first
        url = _git(toplevel, "remote", "get-url", name)
        if url:
            normalized = normalize_remote(url)
            if normalized not in remotes:
                remotes.append(normalized)
    return GitInfo(toplevel, roots, remotes)


# ---------------------------------------------------------------------------
# registry of known projects (data home)
# ---------------------------------------------------------------------------

class Registry:
    """Known projects and the paths where the user chose to work without a project."""

    def __init__(self, path: Path | None = None):
        self.path = path or paths.registry_file()
        self.projects: dict[str, Project] = {}
        self.none_paths: list[str] = []
        self.load()

    def load(self) -> None:
        data = tomlio.load(self.path)
        self.projects = {}
        for item in data.get("project", []):
            if isinstance(item, dict) and item.get("id"):
                self.projects[item["id"]] = Project(
                    id=str(item["id"]), name=str(item.get("name") or item["id"]),
                    root_commits=[str(c) for c in item.get("root_commits", [])],
                    remotes=[str(r) for r in item.get("remotes", [])],
                )
        self.none_paths = [str(p) for p in data.get("none_paths", [])]

    def save(self) -> None:
        tomlio.save(self.path, {
            "none_paths": self.none_paths,
            "project": [
                {"id": p.id, "name": p.name, "root_commits": p.root_commits, "remotes": p.remotes}
                for p in self.projects.values()
            ],
        })

    def by_name(self, name: str) -> Project | None:
        wanted = name.strip().lower()
        for p in self.projects.values():
            if p.id == name or p.name.lower() == wanted:
                return p
        return None

    def match_git(self, info: GitInfo) -> tuple[Project, str] | None:
        """Root commit first, then remote."""
        for p in self.projects.values():
            if set(p.root_commits) & set(info.root_commits):
                return p, "root-commit"
        for p in self.projects.values():
            if set(p.remotes) & set(info.remotes):
                return p, "remote"
        return None

    def learn(self, project: Project, info: GitInfo | None) -> bool:
        """Remember root commits and remotes of a project. Returns True when something changed."""
        if info is None:
            return False
        changed = False
        for commit in info.root_commits:
            if commit not in project.root_commits:
                project.root_commits.append(commit)
                changed = True
        for remote in info.remotes:
            if remote not in project.remotes:
                project.remotes.append(remote)
                changed = True
        return changed


# ---------------------------------------------------------------------------
# marker file
# ---------------------------------------------------------------------------

def marker_path(root: Path) -> Path:
    return root / MARKER_DIR / MARKER_NAME


def read_marker(root: Path) -> dict[str, str] | None:
    data = tomlio.load(marker_path(root))
    if data.get("id"):
        return {"id": str(data["id"]), "name": str(data.get("name") or data["id"])}
    return None


def write_marker(root: Path, project: Project) -> bool:
    """Write the marker. Returns False when the folder is not writable."""
    try:
        tomlio.save(marker_path(root), {"id": project.id, "name": project.name})
        return True
    except OSError:
        return False


def _ancestors(start: Path):
    current = start
    while True:
        yield current
        if current.parent == current:
            return
        current = current.parent


def find_marker(start: Path) -> tuple[Path, dict[str, str]] | None:
    """Nearest marker at or above `start`."""
    for folder in _ancestors(start):
        marker = read_marker(folder)
        if marker:
            return folder, marker
    return None


def _norm(path: Path | str) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _nearest_none_path(start: Path, registry: Registry) -> Path | None:
    chosen = {_norm(p) for p in registry.none_paths}
    for folder in _ancestors(start):
        if _norm(folder) in chosen:
            return folder
    return None


# ---------------------------------------------------------------------------
# resolving and assigning
# ---------------------------------------------------------------------------

def resolve(cwd: Path | str, registry: Registry) -> Resolution:
    cwd = Path(cwd).resolve()
    marker = find_marker(cwd)
    none_root = _nearest_none_path(cwd, registry)

    # The nearer decision wins; a marker in a subfolder beats "no project" further up.
    if marker and none_root and len(none_root.parts) > len(marker[0].parts):
        return Resolution("none", root=none_root, how="none")

    if marker:
        root, data = marker
        project = registry.projects.get(data["id"])
        changed = False
        if project is None:
            # The marker arrived by clone or pull; adopt the project with its id.
            project = Project(id=data["id"], name=data["name"])
            registry.projects[project.id] = project
            changed = True
        info = git_info(root)
        if registry.learn(project, info) or changed:
            registry.save()
        return Resolution("project", project, root, how="marker")

    if none_root:
        return Resolution("none", root=none_root, how="none")

    info = git_info(cwd)
    if info:
        match = registry.match_git(info)
        if match:
            project, how = match
            if registry.learn(project, info):
                registry.save()
            persisted = write_marker(info.toplevel, project)
            return Resolution("project", project, info.toplevel, persisted, how)

    return Resolution("unassigned", root=info.toplevel if info else cwd)


def assign(cwd: Path | str, registry: Registry, *, existing: str | None = None,
           new: str | None = None, none: bool = False) -> Resolution:
    """Apply the user's decision for the folder (git toplevel when inside a repository)."""
    cwd = Path(cwd).resolve()
    info = git_info(cwd)
    root = info.toplevel if info else cwd

    registry.none_paths = [p for p in registry.none_paths if _norm(p) != _norm(root)]
    if none:
        registry.none_paths.append(str(root))
        registry.save()
        return Resolution("none", root=root, how="none")

    if new:
        if registry.by_name(new):
            raise ValueError(f"A project named \"{new}\" already exists.")
        project = Project(id=uuid.uuid4().hex, name=new.strip())
        registry.projects[project.id] = project
    elif existing:
        found = registry.by_name(existing)
        if not found:
            raise ValueError(f"No project with the name or id \"{existing}\".")
        project = found
    else:
        raise ValueError("Missing: an existing project, --new <name> or --none.")

    registry.learn(project, info)
    registry.save()
    persisted = write_marker(root, project)
    return Resolution("project", project, root, persisted, "assigned")
