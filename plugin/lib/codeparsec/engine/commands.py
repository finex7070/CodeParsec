"""Commands of the `codeparsec` command line, executed inside the daemon.

Every command returns (exit code, text). Texts are short on purpose: they land in the model's context.
"""
from __future__ import annotations

import os
import time
from typing import Callable

from .. import __version__
from ..core import config, paths, project
from . import archive, context, image, memory, metrics, pdf, runner
from .code import commands as code_commands
from .data import commands as data_commands
from .diff import commands as diff_commands
from .logs import commands as log_commands
from .sessions import commands as session_commands
from .state import Engine

USAGE = """codeparsec <command>

  status                              engine state and the project of this folder
  project show                        project of this folder
  project list                        known projects
  project assign <name>               assign this folder to an existing project
  project assign --new <name>         create a project and assign this folder
  project assign --none               work without a project in this folder
  project remove <name> --confirm     delete all memory data of a project
  code outline <file> ...             types and signatures with line numbers, no bodies
  code read <file>::<symbol> ...      single methods or classes verbatim
  logs <file> ... [options]           logs as grouped entries, with filters (help: codeparsec logs)
  data <file> ... [options]           structure of JSON, YAML, XML, CSV, Unity assets, Compose and .NET project files (help: codeparsec data --help)
  diff [<rev> ...] | diff show <commit> ...   diff as overview plus source changes (help: codeparsec diff --help)
  image <file> ... [--max <px>] [--crop x,y,w,h]   scaled copy or full-resolution crop of an image
  pdf <file> ... [--pages 1,3-5] [--images]   text of PDF pages, or pages as images
  memory add|search|get|forget|...    remember and recall knowledge in memory (help: codeparsec memory --help)
  sessions search|show|last|status    earlier sessions from the local transcripts (help: codeparsec sessions --help)
  get <id> ...                        original of a shortened tool output (--grep <text> searches it)
  run -- <command>                    run a build or tests, show only errors, warnings and the end
  config show                         switches and settings with their source
  config set <name> <value> [--project]   set a switch (on/off) or setting, globally or for this project
  stats [--days <N>] [--sessions|--discover]  what CodeParsec did; --sessions: tokens saved per session; --discover: where large outputs come from
  open                                UI in the browser: projects, memory, statistics, settings
  daemon start|stop|status            control the background service"""


def _describe(res: project.Resolution) -> str:
    if res.kind == "project":
        note = "" if res.persisted else " (this session only, folder not writable)"
        return f"project \"{res.project.name}\" ({res.project.id[:8]}), root {res.root}{note}"
    if res.kind == "none":
        return f"no project (chosen for {res.root})"
    return f"not assigned yet ({res.root})"


def _memory_line(engine: Engine) -> str:
    store = engine.store()
    if store is None:
        return f"Memory: not available. {engine.store_error}"
    alive: dict[str, int] = {}
    for table, per_project in store.stats()["nodes"].items():
        alive[table] = sum(v.get("alive", 0) for v in per_project.values())
    return f"Memory: {alive.get('Project', 0)} projects, {alive.get('Memory', 0)} entries"


def cmd_status(engine: Engine, args: list[str], cwd: str) -> tuple[int, str]:
    cfg = engine.config_for(cwd)
    switches = cfg.as_dict()["switches"]
    on = ", ".join(k for k, v in switches.items() if v)
    off = ", ".join(k for k, v in switches.items() if not v) or "none"
    uptime = int(time.time() - engine.started)
    with engine.lock:
        sessions = len(engine.sessions)
        projects = len(engine.registry.projects)
    lines = [
        f"CodeParsec {__version__}, daemon running for {uptime // 60} min (PID {os.getpid()}, port {paths.port()})",
        f"Folder: {_describe(engine.resolution_for(cwd))}",
        f"Sessions: {sessions}, known projects: {projects}",
        _memory_line(engine),
        f"On: {on}",
        f"Off: {off}",
        f"Data: {paths.data_home()}",
    ]
    return 0, "\n".join(lines)


def cmd_project(engine: Engine, args: list[str], cwd: str) -> tuple[int, str]:
    sub = args[0] if args else "show"
    rest = args[1:]
    if sub == "show":
        return 0, _describe(engine.resolution_for(cwd))
    if sub == "list":
        with engine.lock:
            items = sorted(engine.registry.projects.values(), key=lambda p: p.name.lower())
        if not items:
            return 0, "No projects known yet."
        return 0, "\n".join(f"{p.name}  ({p.id[:8]})" for p in items)
    if sub == "assign":
        try:
            with engine.lock:
                if rest[:1] == ["--none"]:
                    res = project.assign(cwd, engine.registry, none=True)
                elif rest[:1] == ["--new"]:
                    name = " ".join(rest[1:]).strip()
                    if not name or name.startswith("-"):
                        return 2, "Missing name: codeparsec project assign --new <name>"
                    res = project.assign(cwd, engine.registry, new=name)
                elif rest and rest[0].startswith("-"):
                    return 2, "Unknown option. Possible: <name>, --new <name> or --none"
                elif rest:
                    res = project.assign(cwd, engine.registry, existing=" ".join(rest).strip())
                else:
                    return 2, "Missing: <name>, --new <name> or --none"
                engine.refresh_resolutions()
                engine.note_project(res)
        except ValueError as exc:
            return 1, str(exc)
        text = "Assigned: " + _describe(res)
        if res.kind == "project" and res.persisted:
            text += (f"\nThe marker file {project.marker_path(res.root)} belongs in the repo, so the whole team "
                     "lands in the same project. CodeParsec never commits by itself.")
        return 0, text
    if sub == "remove":
        names = [a for a in rest if a != "--confirm"]
        if not names:
            return 2, "codeparsec project remove <Name> --confirm"
        with engine.lock:
            found = engine.registry.by_name(" ".join(names))
        if found is None:
            return 1, f"No project with the name or id \"{' '.join(names)}\"."
        if "--confirm" not in rest:
            return 1, (f"This deletes all memory data of project \"{found.name}\" for good. "
                       f"To run it: codeparsec project remove \"{found.name}\" --confirm")
        store = engine.store()
        removed = store.delete_project(found.id) if store is not None else {}
        with engine.lock:
            engine.registry.projects.pop(found.id, None)
            engine.registry.save()
            engine.refresh_resolutions()
        count = sum(v for v in removed.values() if isinstance(v, int))
        return 0, (f"Project \"{found.name}\" removed, {count} memory rows deleted. Marker files in the folders stay; "
                   "a folder with a marker file creates this project again on the next start.")
    return 2, USAGE


_SECTION_TITLES = {"switches": "Switches", "read_guard": "Read guard", "token_saving": "Token saving", "daemon": "Daemon",
                   "memory": "Memory", "auto_search": "Automatic search", "context": "Context size",
                   "image_reader": "Images", "pdf_reader": "PDFs"}


def _split_name(name: str) -> tuple[str, str]:
    """`read_guard` is a switch, `read_guard.min_chars` a setting."""
    if "." in name:
        section, key = name.split(".", 1)
        return section, key
    return "switches", name


def cmd_config(engine: Engine, args: list[str], cwd: str) -> tuple[int, str]:
    sub = args[0] if args else "show"
    res = engine.resolution_for(cwd)
    root = res.root if res.kind == "project" else None
    if sub == "show":
        cfg = config.load(root)
        lines = []
        for section, values in cfg.as_dict().items():
            lines.append(f"{_SECTION_TITLES.get(section, section)}:")
            for key, value in values.items():
                shown = ("on" if value else "off") if isinstance(value, bool) else str(value)
                name = key if section == "switches" else f"{section}.{key}"
                source = cfg.source(section, key)
                if (section, key) in context.IN_CLAUDE_CODE:
                    shown, source = context.describe_window(), "Claude Code settings.json"
                lines.append(f"  {name} = {shown}  ({source})")
        lines.append("Change: codeparsec config set <name> <value> [--project]. Order: default, plugin options, global, project.")
        return 0, "\n".join(lines)
    if sub == "set":
        rest = [a for a in args[1:] if a != "--project"]
        for_project = "--project" in args[1:]
        if len(rest) != 2:
            return 2, "codeparsec config set <name> <value> [--project]"
        if for_project and root is None:
            return 1, "This folder has no project; without --project the setting applies globally."
        section, key = _split_name(rest[0])
        if (section, key) in context.IN_CLAUDE_CODE:
            if for_project:
                return 1, f"{rest[0]} is a setting of Claude Code for the whole machine; set it without --project."
            try:
                return 0, context.set_window(context.parse_window(rest[1]))
            except (OSError, ValueError) as exc:
                return 1, str(exc)
        try:
            value = config.parse_value(section, key, rest[1])
        except ValueError as exc:
            return 1, str(exc)
        path = config.set_value(section, key, value, root if for_project else None)
        engine.refresh_resolutions()            # drops the cached settings
        shown = ("on" if value else "off") if isinstance(value, bool) else str(value)
        return 0, f"{rest[0]} = {shown}, saved in {path}"
    return 2, "codeparsec config show | codeparsec config set <name> <value> [--project]"


_STATS_USAGE = """codeparsec stats [--days <N>]
    What the modules did: calls, characters before and after, own run time.
codeparsec stats --sessions [<N>]
    About how many tokens the plugin saved in each of the last N sessions (default 10), its own costs
    taken off. From its measurements and the local transcripts.
codeparsec stats --discover [--days <N>]
    Where large tool results of the last N days came from (default 14), per tool, command and file type,
    and how much of it was shortened. Shows where more rules would pay off. Numbers only."""


def cmd_stats(engine: Engine, args: list[str], cwd: str) -> tuple[int, str]:
    days = None
    if "--days" in args:
        try:
            days = float(args[args.index("--days") + 1])
        except (IndexError, ValueError):
            return 2, _STATS_USAGE
    unknown = [a for a in args if a.startswith("--") and a not in ("--days", "--sessions", "--discover")]
    if unknown:
        return 2, _STATS_USAGE
    if "--discover" in args:
        from . import discover
        return discover.report(days or 14.0)
    if "--sessions" in args:
        from . import savings
        after = args[args.index("--sessions") + 1:][:1]
        if after and not after[0].startswith("--"):
            if not after[0].isdigit() or not int(after[0]):
                return 2, _STATS_USAGE
            return savings.report(int(after[0]))
        return savings.report()
    return 0, metrics.summary(days)


def cmd_code(engine: Engine, args: list[str], cwd: str) -> tuple[int, str]:
    if not engine.config_for(cwd).enabled("code_outline"):
        return 1, "The code outline is switched off (switch code_outline)."
    return code_commands.run(args, cwd)


def cmd_logs(engine: Engine, args: list[str], cwd: str) -> tuple[int, str]:
    if not engine.config_for(cwd).enabled("log_reader"):
        return 1, "The log reader is switched off (switch log_reader)."
    if not args:
        return 2, log_commands.USAGE
    return log_commands.run(args, cwd)


def cmd_data(engine: Engine, args: list[str], cwd: str) -> tuple[int, str]:
    if not engine.config_for(cwd).enabled("data_reader"):
        return 1, "The data reader is switched off (switch data_reader)."
    if not args:
        return 2, data_commands.USAGE
    return data_commands.run(args, cwd)


def cmd_diff(engine: Engine, args: list[str], cwd: str) -> tuple[int, str]:
    if not engine.config_for(cwd).enabled("diff_reader"):
        return 1, "The diff reader is switched off (switch diff_reader)."
    return diff_commands.run(args, cwd)


def cmd_image(engine: Engine, args: list[str], cwd: str) -> tuple[int, str]:
    cfg = engine.config_for(cwd)
    if not cfg.enabled("image_reader"):
        return 1, "The image reader is switched off (switch image_reader)."
    return image.command(args, cwd, cfg.get("image_reader", "target_edge"))


def cmd_pdf(engine: Engine, args: list[str], cwd: str) -> tuple[int, str]:
    if not engine.config_for(cwd).enabled("pdf_reader"):
        return 1, "The PDF reader is switched off (switch pdf_reader)."
    return pdf.command(args, cwd)


def cmd_memory(engine: Engine, args: list[str], cwd: str) -> tuple[int, str]:
    if not engine.config_for(cwd).enabled("memory"):
        return 1, "Memory is switched off (switch memory)."
    if not args:
        return 2, memory.USAGE
    session = engine.session_for_cwd(cwd)
    ctx = engine.memory_context(cwd, session.id if session else "")
    if ctx is None:
        return 1, f"Memory is not available. {engine.store_error}"
    with engine.lock:                           # the daemon is the only writer; one write at a time
        return memory.run(ctx, args)


def cmd_sessions(engine: Engine, args: list[str], cwd: str) -> tuple[int, str]:
    if not engine.config_for(cwd).enabled("sessions"):
        return 1, "Session recall is switched off (switch sessions)."
    if not args:
        return 2, session_commands.USAGE
    session = engine.session_for_cwd(cwd)
    return session_commands.run(engine.sessions_index(), args, cwd=cwd, project_roots=engine.project_roots(cwd),
                                session_id=session.id if session else "")


def cmd_get(engine: Engine, args: list[str], cwd: str) -> tuple[int, str]:
    code, text = archive.command(args)
    if code == 0:
        for ident in archive.is_full_fetch(args):
            if engine.lost_bet(ident):
                metrics.record("lost_bet", ident=ident)
    return code, text


COMMANDS: dict[str, Callable[[Engine, list[str], str], tuple[int, str]]] = {
    "status": cmd_status,
    "project": cmd_project,
    "code": cmd_code,
    "logs": cmd_logs,
    "data": cmd_data,
    "diff": cmd_diff,
    "image": cmd_image,
    "pdf": cmd_pdf,
    "memory": cmd_memory,
    "sessions": cmd_sessions,
    "config": cmd_config,
    "stats": cmd_stats,
    "get": lambda engine, args, cwd: cmd_get(engine, args, cwd),
    "run": lambda engine, args, cwd: runner.command(engine.config_for(cwd), args),
    "open": lambda engine, args, cwd: (0, f"http://127.0.0.1:{paths.port()}/ui/login?t={engine.ui_auth().issue_key()}"),
}


# Every reader takes `--grep`; where the search has its own name it stands for that.
_GREP_ALIAS = {"logs": "--match", "data": "--find"}


def _grep_alias(command: str, args: list[str]) -> list[str]:
    target = _GREP_ALIAS.get(command)
    if command == "code" and args[:1] == ["outline"]:
        target = "--match"
    if not target or "--grep" not in args:
        return args
    return [target if a == "--grep" else a for a in args]


def run(engine: Engine, argv: list[str], cwd: str) -> tuple[int, str]:
    if not argv or argv[0] in ("help", "-h", "--help"):
        return 0, USAGE
    if argv[-1] in ("-h", "--help"):
        # `codeparsec <Befehl> --help` must never be taken for a name or a file.
        detail = {"code": code_commands.USAGE, "logs": log_commands.USAGE, "get": archive.USAGE, "run": runner.USAGE,
                  "diff": diff_commands.USAGE, "data": data_commands.USAGE, "memory": memory.USAGE,
                  "sessions": session_commands.USAGE, "stats": _STATS_USAGE, "image": image.USAGE, "pdf": pdf.USAGE}.get(argv[0])
        return 0, detail or USAGE
    handler = COMMANDS.get(argv[0])
    if handler is None:
        return 2, f"Unknown command \"{argv[0]}\".\n\n{USAGE}"
    started = time.perf_counter()
    code, text = handler(engine, _grep_alias(argv[0], argv[1:]), cwd)
    sub = argv[1] if len(argv) > 1 and not argv[1].startswith("-") and argv[0] in ("code", "memory", "sessions", "diff", "project") else ""
    metrics.record("command", name=argv[0], sub=sub if sub.isidentifier() else "", ms=round((time.perf_counter() - started) * 1000, 1),
                   chars=len(text))
    return code, text
