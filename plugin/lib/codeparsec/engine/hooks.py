"""Hook handlers. Each takes the hook's JSON input and returns the JSON answer for Claude Code.

A handler must never raise into the hook: an error would surface in the user's session. The daemon
wraps every call and answers `{}` on failure.
"""
from __future__ import annotations

from typing import Any, Callable

from ..core import config
import json
import os
import re
import time
from pathlib import Path

from ..core import paths
from . import compress, context, delta, guard, image, memory, metrics, pdf, rewrite
from .memory import entries as memory_entries
from .sessions import recall as session_recall
from .state import Engine


# Blocks the app or the harness puts into the prompt: task and session notices, slash-command echoes,
# IDE context, reminders. They are not the user's words and must not trigger memory, hints or a resume.
_MACHINE_BLOCK = re.compile(
    r"<(task-notification|side-sessions-event|ci-monitor-event|agent-message|system-reminder|local-command-[a-z]+|"
    r"command-name|command-message|command-args|ide_opened_file|ide_selection|subagent[a-z_-]*|"
    r"artifact-content-authored-by-others)\b[^>]*?(?:/>|>.*?</\1>)",
    re.S | re.I)
_SUMMARY_START = "This session is being continued from a previous conversation"


def user_words(prompt: str) -> str:
    """The part of a prompt the user wrote; empty for notices, command echoes and compaction summaries."""
    if prompt.lstrip().startswith(_SUMMARY_START):
        return ""
    return _MACHINE_BLOCK.sub(" ", prompt).strip()


# Prompts about Unity files: models search them with Grep and read slices, where one reader call shows the object tree.
_UNITY_FILE = re.compile(r"\.(unity|prefab)\b|\bunity-szene\b|\bprefab-(instanz|datei)\w*", re.I)
# Prompts that ask to look at a commit or to compare two states.
_DIFF_QUESTION = re.compile(
    r"\b(letzt\w+|diese[nr]?|den)\s+commit\b|\bcommit\b.{0,60}\b(review|prüf\w*|anseh\w*|an\b)|\b(code[- ]?)?review\b.{0,80}\b(commit|änderung\w*|branch|pr)\b"
    r"|\bvergleich\w*\b.{0,80}\b(stände|ständen|tags?|branch\w*|versionen|commits?)\b|\bwas\s+(hat|wurde)\b.{0,60}\bgeändert\b"
    r"|\b(last|latest|this)\s+commit\b|\breview\b.{0,60}\b(commit|changes|branch|diff)\b|\bcompare\b.{0,60}\b(tags?|branches|commits|versions)\b"
    r"|\bwhat\s+changed\b", re.I | re.S)

READER_HINTS = {
    "data": "CodeParsec: Unity scene/prefab: `codeparsec data <file>` (object tree; `--find <name>`, `--path <object>`).",
    "diff": ("CodeParsec: commits: `codeparsec diff show <commit>` | `codeparsec diff <A> <B>` "
             "(`--grep <text>` for matching lines)."),
}


def reader_hints(cfg, prompt: str, given: set[str]) -> list[str]:
    """Pointers to the data and the diff reader for prompts they fit, each once per session."""
    out = []
    for name, switch, pattern in (("data", "data_reader", _UNITY_FILE), ("diff", "diff_reader", _DIFF_QUESTION)):
        if name not in given and cfg.enabled(switch) and pattern.search(prompt):
            given.add(name)
            out.append(READER_HINTS[name])
    return out


def _context(event: str, text: str) -> dict[str, Any]:
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}


def _assignment_text(engine: Engine, res) -> str:
    if res is None:
        return ""
    if res.kind == "project" and not res.persisted:
        return (f"CodeParsec: folder in project \"{res.project.name}\" for this session only "
                f"(marker file not writable).")
    if res.kind != "unassigned":
        return ""
    with engine.lock:
        names = sorted(p.name for p in engine.registry.projects.values())
    known = ", ".join(names) if names else "none"
    # Phrased as facts plus a request to ask, so it reads as information rather than as an injected command.
    return (
        f"CodeParsec: folder {res.root} has no CodeParsec project yet. Existing: {known}. "
        "Ask the user in your first reply: new, existing or none. Then run "
        "`codeparsec project assign --new <name>` | `codeparsec project assign <name>` | `codeparsec project assign --none`. "
        "Until then: no project.")


def _import_auto_memory_once(engine: Engine, ctx: memory.Context, transcript_path: str) -> None:
    """Take over what Claude Code's own auto memory already holds for this project, one time."""
    if not transcript_path:
        return
    folder = Path(transcript_path).parent / "memory"
    if not folder.is_dir():
        return
    marker = paths.data_home() / "automemory-imported.json"
    try:
        done = set(json.loads(marker.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        done = set()
    key = str(folder).lower()
    if key in done:
        return
    memory.import_existing(ctx, folder)
    if not ctx.project_id:
        return          # only facts about the user were taken; the rest waits until a project is assigned
    done.add(key)
    try:
        marker.write_text(json.dumps(sorted(done)), encoding="utf-8")
    except OSError:
        pass


def session_start(engine: Engine, data: dict[str, Any]) -> dict[str, Any]:
    """Register the session and put the start digest together: project question, memory, last session."""
    session_id = str(data.get("session_id") or "")
    cwd = str(data.get("cwd") or ".")
    if not session_id:
        return {}
    options = data.get("plugin_options")
    if isinstance(options, dict) and config.store_plugin_options(options):
        engine.refresh_resolutions()            # settings changed in the dialog: drop cached ones
    session = engine.register(session_id, cwd)
    if data.get("source") in ("compact", "clear"):
        # The context was rebuilt: earlier reads, hints and injected entries are gone from it.
        with engine.lock:
            delta.forget(session.delta)
            session.guard = guard.GuardState()
            session.shown_memory.clear()
            session.hinted_sessions.clear()
            session.reader_hints.clear()
            if data.get("source") == "clear":
                session.edited.clear()          # after a compaction the summary still covers them
    cfg = engine.config_for_session(session)
    parts = [_assignment_text(engine, session.resolution)]

    if cfg.enabled("memory"):
        try:
            ctx = engine.memory_context(cwd, session_id)
            if ctx is not None:
                mode = cfg.get("memory", "auto_memory")
                if mode in ("replace", "mirror"):
                    _import_auto_memory_once(engine, ctx, str(data.get("transcript_path") or ""))
                # In mirror mode Claude Code loads its own MEMORY.md anyway; do not repeat those entries.
                text, ids = memory.digest_entries(ctx, 1200, skip_auto_memory=(mode == "mirror"))
                if text:
                    parts.append(text)
                    session.shown_memory.update(ids)
        except Exception:                       # the digest is a convenience, never a reason to fail the start
            pass
    if cfg.enabled("sessions"):
        try:
            line = session_recall.last_session_line(engine.sessions_index(), project_roots=engine.project_roots(cwd), session_id=session_id)
            if line:
                parts.append(line)
        except Exception:
            pass
    text = "\n\n".join(p for p in parts if p)
    return _context("SessionStart", text) if text else {}


def user_prompt_submit(engine: Engine, data: dict[str, Any]) -> dict[str, Any]:
    """Automatic search on every prompt: a few memory entries and at most a hint line per earlier session."""
    session = engine.known(data.get("session_id"))
    if session is None:
        return {}
    started = time.perf_counter()
    cfg = engine.config_for_session(session)
    prompt = user_words(str(data.get("prompt") or ""))
    if not prompt:
        return {}
    cwd = str(data.get("cwd") or session.cwd)
    budget = cfg.get("auto_search", "max_chars")
    lines: list[str] = []
    resume = None

    if cfg.enabled("memory"):
        ctx = engine.memory_context(cwd, session.id)
        if ctx is not None:
            if cfg.get("auto_search", "memory"):
                for hit in memory.prompt_hits(ctx, prompt, session.shown_memory, max_entries=3, max_chars=min(500, budget)):
                    lines.append(hit.line)
                    session.shown_memory.add(hit.id)
            if memory.wants_to_remember(prompt):
                lines.append("CodeParsec: prompt sets a lasting rule. Save: "
                             "`codeparsec memory add --type convention \"<text>\"`.")
    lines.extend(reader_hints(cfg, prompt, session.reader_hints))
    if cfg.enabled("sessions"):
        index = engine.sessions_index()
        roots = engine.project_roots(cwd)
        if session_recall.continue_intent(prompt):
            resume = session_recall.resume_context(index, prompt, project_roots=roots, session_id=session.id)
        elif cfg.get("auto_search", "sessions"):
            for sid, line in session_recall.prompt_hint(index, prompt, project_roots=roots, session_id=session.id,
                                                        already=session.hinted_sessions):
                lines.append(line)
                session.hinted_sessions.add(sid)

    if session.compact_note:
        lines.insert(0, context.compact_note(session.compact_note))
        session.compact_note = 0
    text = "\n".join(lines)
    if len(text) > budget:
        text = text[:budget].rsplit("\n", 1)[0] if "\n" in text[:budget] else text[:budget]
    if resume:                                  # asked for explicitly, so it has its own larger budget
        text = (text + "\n\n" + resume).strip()
    ms = round((time.perf_counter() - started) * 1000, 1)
    metrics.record("auto_search", ms=ms, lines=len(lines), chars=len(text), resume=bool(resume))
    return _context("UserPromptSubmit", text) if text else {}


def stop(engine: Engine, data: dict[str, Any]) -> dict[str, Any]:
    """A turn ended: suggests /compact once the context has grown past the hint mark. Never holds the turn up."""
    session = engine.known(data.get("session_id"))
    if session is None:
        return {}
    cfg = engine.config_for_session(session)
    threshold = int(cfg.get("context", "hint_tokens") or 0)
    if threshold > 0 and not data.get("agent_id"):     # a subagent's own transcript says nothing about this context
        tokens = context.current_tokens(data.get("transcript_path"))
        if tokens is not None:
            if tokens < threshold // 2:
                # Only a compaction shrinks the context this much. Smaller dips (another transcript, a
                # cache miss in the count) must not repeat the hint.
                session.context_hinted_at = 0
            mark = context.hint_mark(tokens, threshold, int(cfg.get("context", "repeat_tokens") or 0))
            if mark > session.context_hinted_at:
                session.context_hinted_at = mark
                session.compact_note = tokens
                metrics.record("context_hint", tokens=tokens)
                return {"systemMessage": context.compact_hint(tokens, threshold)}
    return {}


COMPACT_GUIDANCE_MAX = 800
_COMPACT_KEEP = "- Keep open errors, decisions and the user's latest instructions verbatim."


def _short_path(path: str, cwd: str, limit: int = 80) -> str:
    try:
        rel = os.path.relpath(path, cwd)
        if not rel.startswith(".."):
            path = rel
    except ValueError:                          # another drive on Windows
        pass
    path = path.replace("\\", "/")
    return path if len(path) <= limit else "..." + path[-(limit - 3):]


def _session_memory(engine: Engine, session, limit: int) -> list[str]:
    """Memory entries this session wrote (new or replacing an older one), newest first. Taken-over
    auto memory entries also carry the session, so they are left out."""
    ctx = engine.memory_context(session.cwd, session.id)
    if ctx is None:
        return []
    with memory_entries.LOCK:
        snap = memory_entries.snapshot(ctx)
        own = [e for e in snap.live() if e.node.get("origin_session") == session.id and not e.from_auto_memory]
        own.sort(key=lambda e: e.created, reverse=True)
        return [f"{snap.short_id(e.id)} \"{e.headline(50)}\"" for e in own[:limit]]


def compact_guidance(engine: Engine, session, cfg) -> tuple[str, dict[str, int]]:
    """A few lines for the compaction summary from what this session is known to have done. Empty without data."""
    with engine.lock:
        files = [_short_path(p, session.cwd) for p in reversed(session.edited)][:8]
    archives = engine.archived_for(session.id, 5)
    entries: list[str] = []
    if cfg.enabled("memory"):
        try:
            entries = _session_memory(engine, session, 4)
        except Exception:                       # the guidance is optional; memory trouble must not cost the rest
            entries = []
    sections = [["- Files edited this session, newest first: ", files],
                ["- Memory entries saved this session: ", entries],
                ["- Shortened outputs, full text via `codeparsec get <id>`: ", archives]]
    counts = {"files": len(files), "memory": len(entries), "archives": len(archives)}
    if not any(items for _, items in sections):
        return "", counts

    def render() -> str:
        lines = ["CodeParsec compaction notes (from this session's tool calls):"]
        lines += [label + ", ".join(items) for label, items in sections if items]
        return "\n".join(lines + [_COMPACT_KEEP])

    text = render()
    while len(text) > COMPACT_GUIDANCE_MAX:
        longest = max(sections, key=lambda s: len(", ".join(s[1])))
        if len(longest[1]) <= 1:
            text = text[:COMPACT_GUIDANCE_MAX]
            break
        longest[1].pop()
        text = render()
    return text, counts


def pre_compact(engine: Engine, data: dict[str, Any]) -> dict[str, Any]:
    """Before a compaction: guidance on what the summary should keep. Claude Code uses the hook's stdout
    as instructions for the summary; the daemon sends `text` as a plain body (or nothing)."""
    session = engine.known(data.get("session_id"))
    if session is None or data.get("agent_id"):
        return {}
    cfg = engine.config_for_session(session)
    if not cfg.enabled("token_saving"):
        return {}
    text, counts = compact_guidance(engine, session, cfg)
    metrics.record("compact_guidance", trigger=str(data.get("trigger") or ""), chars=len(text), **counts)
    return {"text": text} if text else {}


def session_end(engine: Engine, data: dict[str, Any]) -> dict[str, Any]:
    engine.forget(str(data.get("session_id") or ""))
    return {}


def pre_tool_use(engine: Engine, data: dict[str, Any]) -> dict[str, Any]:
    """Read guard. Answers `{}` for everything it does not turn away."""
    session = engine.known(data.get("session_id"))
    if session is None:
        return {}
    cfg = engine.config_for_session(session)
    tool = str(data.get("tool_name") or "")
    if tool in ("Write", "Edit", "MultiEdit"):
        target = str((data.get("tool_input") or {}).get("file_path") or "")
        has_project = session.resolution is not None and session.resolution.kind == "project"
        # Without a project an entry could only go global and show up in every other project; Claude
        # Code's own auto memory stays with this folder, so it is left alone there.
        if (has_project and cfg.enabled("memory") and cfg.get("memory", "auto_memory") == "replace"
                and memory.is_auto_memory_path(target)):
            metrics.record("auto_memory_turned_away")
            return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": (
                "CodeParsec: auto memory replaced. Use "
                "`codeparsec memory add --type <decision|convention|bugfix|insight|open> \"<text>\"` "
                "(`--global` if not project-specific).")}}
        if tool == "Write":
            with engine.lock:
                reason = guard.check_overwrite(session.guard, cfg, data.get("tool_input") or {},
                                               str(data.get("cwd") or session.cwd))
            if reason:
                return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                               "permissionDecisionReason": reason}}
        return {}
    with engine.lock:
        reason = guard.check(session.guard, cfg, str(data.get("tool_name") or ""), data.get("tool_input") or {},
                             str(data.get("cwd") or session.cwd))
    if reason is None:
        return {}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def post_tool_use(engine: Engine, data: dict[str, Any]) -> dict[str, Any]:
    """Token saving: replaces a long tool output with a shortened one."""
    session = engine.known(data.get("session_id"))
    if session is None:
        return {}
    cfg = engine.config_for_session(session)
    tool = str(data.get("tool_name") or "")
    tool_input = data.get("tool_input") or {}
    if tool in ("Edit", "MultiEdit", "Write") and not data.get("agent_id"):
        with engine.lock:
            session.note_edit(str(tool_input.get("file_path") or ""))
    if tool == "Read" and isinstance(data.get("tool_response"), dict) and data["tool_response"].get("type") == "image":
        return _image(cfg, tool_input, data["tool_response"])
    if tool == "Read" and isinstance(data.get("tool_response"), dict) and data["tool_response"].get("type") == "pdf":
        return _pdf(cfg, tool_input, data["tool_response"])
    if tool in ("Read", "Edit", "MultiEdit", "Write"):
        return _delta(engine, session, cfg, tool, tool_input, data)
    sig = compress.signature(tool, tool_input)
    if sig in session.lost_bets:
        metrics.record("compress_skipped_lost_bet", tool=tool)
        return {}
    updated = compress.process(cfg, tool, tool_input, data.get("tool_response"))
    if updated is None:
        return {}
    ident = compress.archive_id(updated)
    if ident:
        engine.remember_archived(ident, session.id, sig)
    command = str(tool_input.get("command") or "")
    if (tool in ("Bash", "PowerShell") and not session.run_hinted
            and (compress._TEST_COMMAND.search(command) or compress._BUILD_COMMAND.search(command))):
        session.run_hinted = True
        field_name = "stdout" if isinstance(updated.get("stdout"), str) else None
        if field_name:
            updated[field_name] += ("\n[CodeParsec: builds/tests: `codeparsec run -- <command>` "
                                    "(errors, warnings, tail; exit code kept).]")
            metrics.record("run_hint")
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "updatedToolOutput": updated}}


def _image(cfg, tool_input: dict[str, Any], response: dict) -> dict[str, Any]:
    """A large image comes back scaled down. A copy from `codeparsec image` (e.g. `--full`) and a Read with
    `offset` or `limit` get the image as Claude Code sent it."""
    if not cfg.enabled("image_reader") or image.is_own_copy(str(tool_input.get("file_path") or "")):
        return {}
    if tool_input.get("offset") is not None or tool_input.get("limit") is not None:
        metrics.record("image_forced")
        return {}
    result = image.scale_response(response, cfg.get("image_reader", "scale_above"), cfg.get("image_reader", "target_edge"))
    if result is None:
        return {}
    updated, (w, h, nw, nh, fw, fh) = result
    before, after = image.tokens(w, h), image.tokens(nw, nh)
    metrics.record("image_scaled", width=w, height=h, new_width=nw, new_height=nh, tokens_before=before,
                   tokens_after=after, tokens_saved=before - after)
    path = str(tool_input.get("file_path") or "")
    # Claude Code's own size note still names the size before the swap, so the factor is given here.
    note = (f"[CodeParsec: image {fw}x{fh} scaled to {nw}x{nh} (coordinates x{max(fw, fh) / max(nw, nh):.2f} for the original). "
            f"Full: codeparsec image \"{path}\" --full; detail: --crop x,y,w,h]")
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "updatedToolOutput": updated, "additionalContext": note}}


def _pdf(cfg, tool_input: dict[str, Any], response: dict) -> dict[str, Any]:
    """A whole PDF comes back as its text. A Read with `pages`, the copy from `codeparsec pdf --full` and a PDF
    that is mostly scans or drawings get the document as Claude Code sent it."""
    path = str(tool_input.get("file_path") or "")
    if not cfg.enabled("pdf_reader") or image.is_own_copy(path):
        return {}
    if tool_input.get("pages"):
        metrics.record("pdf_forced")
        return {}
    result = pdf.text_response(response, cfg.get("pdf_reader", "min_page_chars"), cfg.get("pdf_reader", "max_pages"))
    if result is None:
        return {}
    updated, info = result
    before, after, visual = info["tokens_before"], info["tokens_after"], info["visual"]
    metrics.record("pdf_text", pages=info["pages"], visual_pages=len(visual), tokens_before=before, tokens_after=after,
                   tokens_saved=before - after)
    if visual:
        pages = (f"Page{'s' if len(visual) > 1 else ''} {', '.join(map(str, visual))} visual. "
                 f"Page image: codeparsec pdf \"{path}\" --pages {','.join(map(str, visual))} --images")
    else:
        pages = f"Page image: codeparsec pdf \"{path}\" --pages <n> --images"
    note = (f"[CodeParsec: PDF {info['pages']} page{'s' if info['pages'] != 1 else ''} as text. "
            f"{pages} | original: codeparsec pdf \"{path}\" --full]")
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "updatedToolOutput": updated, "additionalContext": note}}


def _delta(engine: Engine, session, cfg, tool: str, tool_input: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    """Delta reads (on by default): a repeated read returns only what changed."""
    if tool in ("Write", "Edit", "MultiEdit"):
        target = str(tool_input.get("file_path") or "")
        if cfg.enabled("memory") and cfg.get("memory", "auto_memory") == "mirror" and memory.is_auto_memory_path(target):
            ctx = engine.memory_context(str(data.get("cwd") or session.cwd), session.id)
            if ctx is not None:
                try:
                    content = Path(target).read_text(encoding="utf-8")
                except OSError:
                    content = None
                memory.mirror(ctx, target, content)
    if not cfg.enabled("delta_reads") or data.get("agent_id"):
        # A subagent has its own context: what the main conversation read is not in it.
        return {}
    with engine.lock:
        if tool != "Read":
            delta.note_write(session.delta, str(tool_input.get("file_path") or ""))
            return {}
        response = data.get("tool_response")
        updated = delta.process(session.delta, tool_input, response) if isinstance(response, dict) else None
    if updated is None:
        return {}
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "updatedToolOutput": updated}}


def pre_tool_use_rewrite(engine: Engine, data: dict[str, Any]) -> dict[str, Any]:
    """Build and test commands through `codeparsec run`. Reached through a command hook (curl), not the http
    hook: in auto mode Claude Code refuses calls an http hook has changed, but not those a command hook changed."""
    session = engine.known(data.get("session_id"))
    if session is None:
        return {}
    tool = str(data.get("tool_name") or "")
    cfg = engine.config_for_session(session)
    if tool not in ("Bash", "PowerShell") or not cfg.enabled("token_saving") or not cfg.get("token_saving", "rewrite_builds"):
        return {}
    updated = rewrite.rewrite(tool, data.get("tool_input") or {}, str(data.get("cwd") or session.cwd))
    if updated is None:
        return {}
    metrics.record("rewrite", tool=tool, program=str(updated["command"]).split("-- ", 1)[-1].split(" ", 1)[0][:30])
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": updated}}


HANDLERS: dict[str, Callable[[Engine, dict[str, Any]], dict[str, Any]]] = {
    "PreToolUseRewrite": pre_tool_use_rewrite,
    "SessionEnd": session_end,
    "PreToolUse": pre_tool_use,
    "PostToolUse": post_tool_use,
    "UserPromptSubmit": user_prompt_submit,
    "Stop": stop,
    "PreCompact": pre_compact,
}


def dispatch(engine: Engine, event: str, data: dict[str, Any]) -> dict[str, Any]:
    handler = HANDLERS.get(event)
    if handler is None:
        return {}
    started = time.perf_counter()
    answer = handler(engine, data)
    metrics.record("hook", name=event, tool=str(data.get("tool_name") or ""), ms=round((time.perf_counter() - started) * 1000, 2),
                   changed=bool(answer))
    return answer
