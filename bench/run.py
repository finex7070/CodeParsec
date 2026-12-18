"""Runs the benchmark tasks in headless Claude Code sessions, with and without the plugin.

Every run gets a fresh copy of the generated project (a git repository with its history).
CodeParsec's data home is a temporary folder for the whole benchmark, so the real `~/.codeparsec`
is never created or touched; the daemon is stopped and the folder deleted at the end. Other
installed plugins are switched off for all variants.

A variant can carry settings of the plugin (`plugin+delta` switches `delta_reads` on). The daemon
serves all sessions from one data home, so variants with different settings cannot run side by
side: the runs are grouped into phases, one per set of settings.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import uuid
from concurrent.futures import ThreadPoolExecutor
from collections.abc import Mapping
from pathlib import Path
from typing import Any

BENCH = Path(__file__).resolve().parent
REPO = BENCH.parent
PLUGIN = REPO / "plugin"
sys.path.insert(0, str(BENCH))

import checks      # noqa: E402
import fixtures    # noqa: E402
import stream      # noqa: E402

ALLOWED_TOOLS = "Read,Bash,Grep,Glob,Edit,Write,Skill"
# What a variant is: whether the plugin is loaded, and the plugin settings it runs with
# (`codeparsec config set <name> <value>`). Every setting some variant changes is listed for all
# plugin variants, so a phase never inherits the value of the phase before.
VARIANTS: dict[str, dict[str, Any]] = {
    "ohne": {"plugin": False, "config": {}},
    "plugin": {"plugin": True, "config": {"delta_reads": "off"}},
    "plugin+delta": {"plugin": True, "config": {"delta_reads": "on"}},
}
DEFAULT_VARIANTS = ["ohne", "plugin"]
CONFIG_CACHE_SECONDS = 5.0      # the daemon re-reads its settings at most this often (state.py)
DAEMON_PORT = 47821
# Variables a surrounding Claude Code session sets for its children. A benchmark started from inside
# such a session must not inherit them (one of them can switch hooks off).
_SESSION_ENV_PREFIXES = ("CLAUDE_CODE_", "CLAUDE_AGENT_SDK_", "CLAUDE_PREVIEW_", "CLAUDE_PLUGIN_")
_SESSION_ENV_NAMES = ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT")

_print_lock = threading.Lock()


# Folders of a working copy that say nothing about what a run changed.
_IGNORED_PARTS = (".git", ".codeparsec", "__pycache__", "obj")


def _digest(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()


def snapshot(root: Path) -> dict[str, str]:
    """{relative path: content hash} of every file of a source tree (the parts above left out)."""
    out: dict[str, str] = {}
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        if path.is_file() and not any(part in _IGNORED_PARTS for part in rel.parts):
            out[rel.as_posix()] = _digest(path)
    return out


class SourceTree(Mapping):
    """The files of a real project used as source (`--source`): read on demand, compared by hash.

    Stands in for the dict of generated files, so the checks read the original text of a file the
    same way. Binary files are fine: only files a check names are ever decoded.
    """

    def __init__(self, root: Path, hashes: dict[str, str]):
        self.root, self.hashes = root, hashes

    def __getitem__(self, rel: str) -> str:
        if rel not in self.hashes:
            raise KeyError(rel)
        return (self.root / rel).read_bytes().decode("utf-8", errors="replace")

    def __iter__(self):
        return iter(self.hashes)

    def __len__(self) -> int:
        return len(self.hashes)


def source_changes(tree: SourceTree, workdir: Path) -> dict[str, str]:
    """What a run changed in its copy of a real project, by content hash."""
    now = snapshot(workdir)
    changes = {rel: "deleted" for rel in tree.hashes if rel not in now}
    for rel, digest in now.items():
        if rel not in tree.hashes:
            changes[rel] = "added"
        elif tree.hashes[rel] != digest:
            changes[rel] = "modified"
    return changes


# Feature of a measurement event; the events and fields are those of engine/metrics.py callers.
FEATURE_OF = {"code_outline": "code", "code_read": "code", "compress": "compress", "logs": "logs", "data": "data",
              "diff": "diff", "guard_turn_away": "guard", "guard_repeat": "guard", "guard_pass": "guard", "auto_search": "auto_search",
              "memory_digest": "memory", "memory_recall": "memory", "memory_search": "memory", "memory_add": "memory",
              "sessions": "sessions"}
COMMAND_FEATURE = {"code": "code", "logs": "logs", "data": "data", "diff": "diff", "memory": "memory",
                   "sessions": "sessions", "get": "compress"}


def features_of(events: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    """Per feature: calls, characters before and after, estimated tokens saved (characters / 4), own milliseconds.

    "Before" is what the model would have seen without the feature: the whole files for the readers,
    the full output for shortened tool results. Injected text (automatic search, memory digest) counts
    as negative savings. Hook and command times are the plugin's own work.
    """
    out: dict[str, dict[str, float]] = {}

    def slot(name: str) -> dict[str, float]:
        return out.setdefault(name, {"calls": 0, "raw_chars": 0, "out_chars": 0, "saved_tokens": 0, "ms": 0.0})

    for e in events:
        kind = e.get("event")
        if kind == "command":
            feature = COMMAND_FEATURE.get(str(e.get("name")))
            if feature:
                slot(feature)["ms"] += float(e.get("ms") or 0)
            continue
        if kind == "hook":
            slot("hooks")["calls"] += 1
            slot("hooks")["ms"] += float(e.get("ms") or 0)
            continue
        feature = FEATURE_OF.get(str(kind))
        if feature is None:
            continue
        s = slot(feature)
        s["calls"] += 1
        if kind == "compress":
            raw, done = int(e.get("before") or 0), int(e.get("after") or 0)
        elif kind == "guard_turn_away":
            raw, done = 0, 0                    # what a turned-away read saves shows up in the reader that follows
        elif kind in ("auto_search", "memory_digest", "memory_recall"):
            raw, done = 0, int(e.get("chars") or 0)
        else:
            done = int(e.get("out_chars") or e.get("chars") or 0)
            raw = int(e.get("raw_chars") or 0) or done
        s["raw_chars"] += raw
        s["out_chars"] += done
        s["saved_tokens"] += (raw - done) / 4
    for s in out.values():
        s["saved_tokens"] = round(s["saved_tokens"])
        s["ms"] = round(s["ms"], 1)
    return out


def attach_features(records: list[dict[str, Any]], metrics_file: Path) -> None:
    """Give every plugin run the measurements of its time window. Plugin runs never overlap (see
    `Bench.plugin_lock`), so an event belongs to the last plugin run that started before it; work the
    daemon does after a session (end of turn) still counts for that run."""
    try:
        events = [json.loads(line) for line in metrics_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, ValueError):
        return
    runs = sorted((r for r in records if r.get("window_start")), key=lambda r: r["window_start"])
    starts = [r["window_start"] for r in runs]
    grouped: dict[int, list[dict[str, Any]]] = {}
    for e in events:
        t = float(e.get("t") or 0)
        index = max((i for i, s in enumerate(starts) if s <= t), default=None)
        if index is not None:
            grouped.setdefault(index, []).append(e)
    for i, record in enumerate(runs):
        record["features"] = features_of(grouped.get(i, []))


def say(text: str) -> None:
    with _print_lock:
        print(text, flush=True)


def uses_plugin(variant: str) -> bool:
    return VARIANTS[variant]["plugin"]


def load_tasks(path: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    with open(path, "rb") as fh:
        data = tomllib.load(fh)
    return data["task"], data


def child_env(home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(_SESSION_ENV_PREFIXES) and k not in _SESSION_ENV_NAMES and not k.startswith("GIT_")}
    env["CODEPARSEC_HOME"] = str(home)
    # git inside the sessions works without the user's and the system's configuration: nothing private
    # (name, e-mail, aliases) reaches a session, and pager or line-end settings cannot differ between machines.
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def port_in_use(port: int = DAEMON_PORT) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def codeparsec(args: list[str], env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess:
    """The plugin's command line, called the way `plugin/bin/codeparsec` does it but without needing bash."""
    env = dict(env, PYTHONPATH=str(PLUGIN / "lib"), PYTHONUTF8="1")
    return subprocess.run([sys.executable, "-m", "codeparsec.engine.cli", *args], env=env, cwd=cwd,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)


def installed_plugin_ids() -> list[str]:
    """Ids of all plugins that would load from the user's setup: those switched on in the settings
    (only that one key is read) and those synced from claude.ai. Switching off only the first kind
    lets a synced copy of the same plugin take its place."""
    ids: set[str] = set()
    try:
        data = json.loads((Path.home() / ".claude" / "settings.json").read_text(encoding="utf-8"))
        ids.update(k for k, v in (data.get("enabledPlugins") or {}).items() if v)
    except (OSError, ValueError):
        pass
    for folder in (Path.home() / ".claude" / "plugins" / "synced").glob("*/*"):
        if folder.is_dir():
            ids.add(folder.name.split("~")[0] + "@synced")
    return sorted(ids)


def kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, 9)
        except OSError:
            proc.kill()


def _remove_tree(path: Path) -> None:
    """Delete a folder; git marks its object files read-only, which stops a plain rmtree on Windows."""
    def retry(func, target, _exc):
        try:
            os.chmod(target, 0o700)
            func(target)
        except OSError:
            pass
    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=retry)
        else:
            shutil.rmtree(path, onerror=retry)
    except OSError:
        pass                                        # the caller looks whether the folder is gone


class Bench:
    def __init__(self, args: argparse.Namespace, tasks: list[dict[str, Any]], files: dict[str, str],
                 variants: list[str], git_head: str | None):
        self.args = args
        self.tasks = tasks
        self.files = files
        self.variants = variants
        self.git_head = git_head
        self.expected = fixtures.expected_files()
        self.claude = shutil.which("claude")
        if not self.claude:
            raise SystemExit("claude was not found.")
        base = Path(args.tmp) if args.tmp else Path(tempfile.gettempdir())
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        self.root = base / f"lwb-{stamp}"      # deleted at the end; a neutral name, because the model sees the path
        self.home = self.root / "home"
        self.work = self.root / "work"
        self.template = self.root / "template" / fixtures.PROJECT_NAME     # the repository every run gets a copy of
        self.raw = Path(args.raw_dir) if args.raw_dir else base / f"codeparsec-bench-raw-{stamp}"   # kept
        self.stamp = stamp
        self.env = child_env(self.home)
        self.foreign_ids = installed_plugin_ids()
        self.settings_file = self.root / "settings.json"
        self.started = False                                   # True once the port check has passed
        self.config_log: list[str] = []
        self.source = Path(args.source).resolve() if getattr(args, "source", None) else None
        if self.source is not None:
            self.template = self.root / "template" / self.source.name
        # Plugin runs one at a time, so the daemon's measurements can be told apart per run; runs without
        # the plugin still go side by side with them.
        self.plugin_lock = threading.Lock()

    # ---- setup and teardown -------------------------------------------------------------

    def setup(self) -> None:
        if port_in_use():
            raise SystemExit(f"A service already answers on port {DAEMON_PORT}, probably a CodeParsec daemon with a different "
                             "data folder. Stop it first (codeparsec daemon stop), then start the benchmark.")
        self.started = True
        self.work.mkdir(parents=True)
        self.home.mkdir()
        self.raw.mkdir(parents=True, exist_ok=True)
        if self.source is not None:
            shutil.copytree(self.source, self.template)
            self.files = SourceTree(self.template, snapshot(self.template))
            say(f"Source project copied: {len(self.files)} files")
        else:
            head = fixtures.write_repo(self.template)
            if self.git_head and head != self.git_head:
                raise SystemExit(f"The generated repository has HEAD {head}, tasks.toml expects {self.git_head}.")
            say(f"Project created as a repository, HEAD {head[:12]}")
        # Switch every installed plugin off for these sessions; the plugin under test comes in by --plugin-dir.
        self.settings_file.write_text(json.dumps({"enabledPlugins": {i: False for i in self.foreign_ids}}), encoding="utf-8")
        if any(uses_plugin(v) for v in self.variants):
            # Without this the SessionStart hook makes the model ask which project the folder belongs to.
            # The call also starts the daemon with the benchmark's data home, before any session needs it.
            done = codeparsec(["project", "assign", "--none"], self.env, self.work)
            say("Project assignment: " + (done.stdout.strip() or done.stderr.strip()))
            if done.returncode != 0:
                raise SystemExit("Assigning the working folder to a project failed.")

    def apply_config(self, config: dict[str, str]) -> None:
        """Set the plugin settings of a phase and wait until the daemon has taken them over."""
        for name, value in config.items():
            done = codeparsec(["config", "set", name, value], self.env, self.work)
            if done.returncode != 0:
                raise SystemExit(f"codeparsec config set {name} {value} failed: {done.stderr.strip() or done.stdout.strip()}")
        shown = codeparsec(["config", "show"], self.env, self.work).stdout
        lines = [line.strip() for line in shown.splitlines() if any(name in line for name in config)]
        note = "Settings of the phase: " + ("; ".join(lines) if lines else "(none)")
        self.config_log.append(note)
        say(note)
        time.sleep(CONFIG_CACHE_SECONDS + 1.5)

    def teardown(self) -> dict[str, Any]:
        state: dict[str, Any] = {}
        for name in ("metrics.jsonl", "daemon.log"):        # counts and times only, never content; kept with the raw data
            try:
                shutil.copyfile(self.home / name, self.raw / name)
            except OSError:
                pass
        # Only a daemon this benchmark started is stopped: setup refuses to run next to another one.
        if self.started and port_in_use():
            codeparsec(["daemon", "stop"], self.env, self.root)
            for _ in range(50):
                if not port_in_use():
                    break
                time.sleep(0.2)
        state["daemon_stopped"] = not port_in_use() if self.started else None
        for _ in range(60):                         # the daemon's interpreter keeps its files locked for a moment
            if self.root.exists():
                _remove_tree(self.root)
            if not self.root.exists():
                break
            time.sleep(0.5)
        state["temp_deleted"] = not self.root.exists()
        state["real_home_exists"] = (Path.home() / ".codeparsec").exists()
        return state

    # ---- one run ------------------------------------------------------------------------

    def run_one(self, job: dict[str, Any]) -> dict[str, Any]:
        if not uses_plugin(job["variant"]) or job.get("quiet"):
            return self._run_one(job)
        with self.plugin_lock:
            started = time.time()
            record = self._run_one(job)
            record["window_start"] = started
            return record

    def _run_one(self, job: dict[str, Any]) -> dict[str, Any]:
        task, model, variant = job["task"], job["model"], job["variant"]
        name = f"{model}-{task['id']}-{variant}-{job['run']}"
        # The folder name must not tell the model which variant it is in.
        workdir = self.work / uuid.uuid4().hex[:8] / self.template.name
        workdir.parent.mkdir(parents=True)
        shutil.copytree(self.template, workdir)
        out_path, err_path, debug_path = (self.raw / f"{name}.jsonl", self.raw / f"{name}.err", self.raw / f"{name}.debug.log")
        cmd = [self.claude, "-p", task["prompt"], "--model", model, "--allowedTools", ALLOWED_TOOLS,
               "--output-format", "stream-json", "--verbose", "--max-turns", str(self.args.max_turns),
               "--settings", str(self.settings_file), "--strict-mcp-config", "--no-session-persistence",
               "--debug-file", str(debug_path)]
        if uses_plugin(variant):
            cmd += ["--plugin-dir", str(PLUGIN)]
        started = time.monotonic()
        timed_out = False
        with open(out_path, "wb") as out, open(err_path, "wb") as err:
            kwargs: dict[str, Any] = {}
            if os.name != "nt":
                kwargs["start_new_session"] = True
            proc = subprocess.Popen(cmd, cwd=workdir, env=self.env, stdin=subprocess.DEVNULL, stdout=out, stderr=err, **kwargs)
            try:
                proc.wait(timeout=self.args.timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                kill_tree(proc)
                proc.wait()
        wall = time.monotonic() - started

        changes = source_changes(self.files, workdir) if isinstance(self.files, SourceTree) else checks.changed_files(self.files, workdir)
        kept = self.raw / f"{name}.files"                 # what the run changed, so results can be recomputed later
        for rel, status in changes.items():
            if status != "deleted":
                dest = kept / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(workdir / rel, dest)
        try:
            _remove_tree(workdir.parent)
        except OSError:
            pass

        record = {"name": name, "task": task["id"], "model": model, "variant": variant, "run": job["run"],
                  "variant_config": VARIANTS[variant]["config"],
                  "exit_code": proc.returncode, "timed_out": timed_out, "wall_seconds": round(wall, 1),
                  "files_changed": changes}
        record.update(score(task, self.files, self.raw, name, changes, self.expected))
        if job.get("quiet"):
            return record
        say("%-36s %-5s calls %3d  cache read %9s  context %7s  %6.0f s  %s%s" % (
            name, "ok" if record["passed"] else "FAIL", record["api_calls"], f"{record['tokens']['cache_read']:,}",
            f"{record['max_context']:,}", wall, record["tool_sequence"],
            "" if record["passed"] else "\n    " + "; ".join(record["fail_reasons"])))
        return record


def score(task: dict[str, Any], files: dict[str, str], raw: Path, name: str, changes: dict[str, str],
          expected: dict[str, dict[str, str]] | None = None) -> dict[str, Any]:
    """Everything derived from the raw files of one run."""
    parsed = stream.parse_stream(raw / f"{name}.jsonl")
    debug = stream.parse_debug(raw / f"{name}.debug.log")

    def read_after(rel: str) -> str | None:
        status = changes.get(rel)
        if status == "deleted":
            return None
        if status is None:
            return files[rel]
        return (raw / f"{name}.files" / rel).read_bytes().decode("utf-8", errors="replace")

    problems = checks.evaluate(task, parsed["answer"], parsed["completed"], files, changes, read_after,
                               (expected or {}).get(task["id"]))
    parsed.update(debug)
    parsed["passed"] = not problems
    parsed["fail_reasons"] = problems
    spec = task.get("file")
    parsed["target_file"] = stream.file_activity(parsed["tool_calls"], spec["path"]) if spec else None
    return parsed


def isolation_problems(record: dict[str, Any]) -> list[str]:
    """What is wrong with the plugin set-up of a run; empty when it is as intended."""
    problems = []
    if record["foreign_plugins_loaded"]:
        problems.append("foreign plugins loaded: " + ", ".join(record["foreign_plugins_loaded"]))
    if record["foreign_hook_runs"]:
        problems.append(f"{record['foreign_hook_runs']} foreign hook runs")
    has_plugin = "codeparsec@inline" in record["plugins_loaded"]
    if uses_plugin(record["variant"]) and not (has_plugin and record["codeparsec_hook_runs"]):
        problems.append("CodeParsec not loaded or its hooks did not run")
    if not uses_plugin(record["variant"]) and (has_plugin or record["codeparsec_hook_runs"]):
        problems.append("CodeParsec is active in the variant without the plugin")
    replaced = record.get("delta_unchanged", 0) + record.get("delta_diff", 0)
    if replaced and record.get("variant_config", {}).get("delta_reads") != "on":
        problems.append(f"{replaced} reads replaced by a delta although delta_reads is off for this variant")
    return problems


def check_isolation(bench: "Bench") -> bool:
    """Start one session with and one without the plugin on a model name that does not exist. Claude
    Code loads plugins and runs the SessionStart hooks, then the API turns the request down, so this
    costs no tokens."""
    ok = True
    kinds: dict[bool, str] = {}
    for variant in bench.variants:
        kinds.setdefault(uses_plugin(variant), variant)
    for variant in kinds.values():
        record = bench.run_one({"task": {"id": "isolation", "prompt": "ok"}, "model": "no-such-model-isolation-check",
                                "variant": variant, "run": 0, "quiet": True})
        problems = isolation_problems(record)
        ok = ok and not problems
        say(f"Pre-check {variant}: plugins {', '.join(record['plugins_loaded']) or '-'}; "
            f"CodeParsec hooks {record['codeparsec_hook_runs']}, foreign hooks {record['foreign_hook_runs']}"
            + ("" if not problems else "\n    PROBLEM: " + "; ".join(problems)))
    return ok


def rescore(results_path: Path, tasks: list[dict[str, Any]], files: dict[str, str]) -> None:
    """Recompute a results file from its raw files, after a change to the checks or the parser."""
    data = json.loads(results_path.read_text(encoding="utf-8"))
    raw = Path(data["meta"]["raw_dir"])
    by_id = {t["id"]: t for t in tasks}
    expected = fixtures.expected_files()
    for record in data["runs"]:
        record.update(score(by_id[record["task"]], files, raw, record["name"], record["files_changed"], expected))
    results_path.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    say(f"Rescored: {results_path}")


def version_of(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "?"


def select_tasks(tasks: list[dict[str, Any]], wanted: str) -> list[dict[str, Any]]:
    """`all`, ids with commas, or `set:<n>` for the tasks of one set (the first eight are set 1)."""
    if wanted == "all":
        return tasks
    chosen: list[dict[str, Any]] = []
    for word in (w.strip() for w in wanted.split(",") if w.strip()):
        if word.startswith("set:"):
            found = [t for t in tasks if str(t.get("set", 1)) == word[4:]]
        else:
            found = [t for t in tasks if t["id"] == word]
        if not found:
            raise SystemExit(f"Unknown task: {word}")
        chosen += [t for t in found if t not in chosen]
    return chosen


def phases_of(jobs: list[dict[str, Any]]) -> list[tuple[dict[str, str], list[dict[str, Any]]]]:
    """Jobs grouped by the plugin settings they need, in the order the settings first occur. Runs
    without the plugin do not care about the settings and are spread over the phases."""
    with_plugin: list[tuple[dict[str, str], list[dict[str, Any]]]] = []
    without: list[dict[str, Any]] = []
    for job in jobs:
        if not uses_plugin(job["variant"]):
            without.append(job)
            continue
        config = VARIANTS[job["variant"]]["config"]
        for known, members in with_plugin:
            if known == config:
                members.append(job)
                break
        else:
            with_plugin.append((config, [job]))
    if not with_plugin:
        return [({}, without)] if without else []
    share = -(-len(without) // len(with_plugin))
    for n, (_, members) in enumerate(with_plugin):
        members.extend(without[n * share:(n + 1) * share])
        members.sort(key=lambda j: j["order"])
    return with_plugin


def main() -> int:
    if not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="CodeParsec benchmark: fixed tasks with and without the plugin.")
    ap.add_argument("--tasks", default="all", help="task ids separated by commas, set:<n> for one set, or all")
    ap.add_argument("--variants", help=f"comma-separated from: {', '.join(VARIANTS)} (default: what the task names, otherwise ohne,plugin)")
    ap.add_argument("--models", default="haiku,sonnet")
    ap.add_argument("--runs", type=int, help="runs per task, variant and model (default: what the task names, otherwise 1)")
    ap.add_argument("--out", help="results file (default: bench/results/results-<time>.json)")
    ap.add_argument("--parallel", type=int, default=2)
    ap.add_argument("--max-turns", type=int, default=40)
    ap.add_argument("--timeout", type=int, default=900, help="seconds per run")
    ap.add_argument("--tmp", help="folder for temporary data (default: the system's temp folder)")
    ap.add_argument("--raw-dir", help="folder for the raw data of the runs (default: in the temp folder, kept)")
    ap.add_argument("--tasks-file", default=str(BENCH / "tasks.toml"))
    ap.add_argument("--rescore", metavar="RESULTS", help="no runs; rescore a results file from its raw data")
    ap.add_argument("--list", action="store_true", help="only show which sessions would run")
    ap.add_argument("--source", help="copy this folder for each run instead of the generated project (a real project; "
                    "tasks in their own --tasks-file, without the fixture's pinned hash)")
    args = ap.parse_args()

    tasks, pinned = load_tasks(Path(args.tasks_file))
    expected_hash = pinned.get("fixture_sha256")
    if args.source:
        files: Any = {}                                     # replaced by the copy of the source in setup
    else:
        files, _ = fixtures.build()
        if fixtures.project_hash(files) != expected_hash:
            raise SystemExit("The generated project does not match tasks.toml (fixture_sha256). "
                             "The expected values of the tasks no longer apply.")
    if args.rescore:
        rescore(Path(args.rescore), tasks, files)
        return 0

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    forced_variants = [v.strip() for v in args.variants.split(",") if v.strip()] if args.variants else None
    unknown = [v for v in (forced_variants or []) if v not in VARIANTS]
    unknown += [v for t in tasks for v in t.get("variants", []) if v not in VARIANTS]
    if unknown:
        raise SystemExit(f"Unknown variant: {', '.join(sorted(set(unknown)))}")
    tasks = select_tasks(tasks, args.tasks)

    jobs = []
    for m in models:
        for t in tasks:
            for r in range(1, (args.runs or t.get("runs", 1)) + 1):
                for v in forced_variants or t.get("variants", DEFAULT_VARIANTS):
                    jobs.append({"task": t, "model": m, "variant": v, "run": r, "order": len(jobs)})
    variants = [v for v in VARIANTS if any(j["variant"] == v for j in jobs)]
    phases = phases_of(jobs)
    if args.list:
        for n, (config, members) in enumerate(phases, 1):
            say(f"Phase {n}, settings {config or '-'}: {len(members)} sessions")
            for job in members:
                say(f"  {job['model']}-{job['task']['id']}-{job['variant']}-{job['run']}")
        say(f"{len(jobs)} sessions")
        return 0

    bench = Bench(args, tasks, files, variants, pinned.get("fixture_git_head"))
    out_path = Path(args.out) if args.out else BENCH / "results" / f"results-{bench.stamp}.json"
    say(f"{len(jobs)} sessions in {len(phases)} phase(s), {args.parallel} at a time. Raw data: {bench.raw}")
    say(f"Plugins switched off: {', '.join(bench.foreign_ids) or 'none installed'}")

    meta = {
        "started": dt.datetime.now().isoformat(timespec="seconds"),
        "claude_version": version_of([bench.claude, "--version"]),
        "fixture_sha256": expected_hash,
        "source": Path(args.source).name if args.source else None,
        "fixture_git_head": pinned.get("fixture_git_head"),
        "models": models, "variants": variants, "tasks": [t["id"] for t in tasks],
        "runs": max((j["run"] for j in jobs), default=1),
        "runs_per_task": {t["id"]: args.runs or t.get("runs", 1) for t in tasks},
        "variant_config": {v: VARIANTS[v]["config"] for v in variants},
        "allowed_tools": ALLOWED_TOOLS, "max_turns": args.max_turns, "timeout_seconds": args.timeout,
        "other_plugins_disabled": bench.foreign_ids,
        "raw_dir": str(bench.raw),
        "sessions": len(jobs),
        "legend": stream.LEGEND,
    }
    records: list[dict[str, Any]] = []

    def save() -> None:
        if records:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps({"meta": meta, "runs": records}, indent=1, ensure_ascii=False), encoding="utf-8")

    try:
        bench.setup()
        meta["isolation_check_passed"] = check_isolation(bench)
        if not meta["isolation_check_passed"]:
            say("Other plugins could not be switched off cleanly. The runs go ahead anyway; "
                "read the results with that in mind (see the report).")
        for n, (config, members) in enumerate(phases, 1):
            say(f"Phase {n} of {len(phases)}: {len(members)} sessions")
            if config:
                bench.apply_config(config)
            with ThreadPoolExecutor(max_workers=max(1, args.parallel)) as pool:
                futures = [(job, pool.submit(bench.run_one, job)) for job in members]
                for job, future in futures:
                    try:
                        records.append(future.result())
                    except Exception as exc:                # keep the other runs; they cost money
                        say(f"Run {job['model']}-{job['task']['id']}-{job['variant']}-{job['run']} aborted: {exc!r}")
            save()                                          # a later phase may fail; what is done stays
    finally:
        meta["config_log"] = bench.config_log
        meta["cleanup"] = bench.teardown()
        attach_features(records, bench.raw / "metrics.jsonl")
        meta["finished"] = dt.datetime.now().isoformat(timespec="seconds")
        records.sort(key=lambda r: (models.index(r["model"]), meta["tasks"].index(r["task"]), r["run"], variants.index(r["variant"])))
        save()
        if records:
            say(f"Results: {out_path}")
        c = meta["cleanup"]
        say(f"Cleanup: daemon stopped: {'yes' if c['daemon_stopped'] is not False else 'NO'}, temporary folder deleted: "
            f"{'yes' if c['temp_deleted'] else 'NO'}, ~/.codeparsec exists: {'YES' if c['real_home_exists'] else 'no'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
