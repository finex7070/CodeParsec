"""Routes of the web interface. `handle()` gets a parsed request and returns status, headers and body.

Pages are rendered on the server. Changes go through POST /ui/action and use the same functions as the
command line, so checks and redaction stay the same. Answers carry a strict content security policy.
"""
from __future__ import annotations

import json
import mimetypes
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from ... import __version__
from ...core import config, paths
from .. import context, metrics
from .auth import COOKIE, UiAuth
from .html import e, form, page, pre, q, table

STATIC = Path(__file__).resolve().parents[4] / "web"
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
KIND_LABELS = {"decision": "Decision", "convention": "Convention", "bugfix": "Bug", "insight": "Insight",
               "open": "Open", "concept": "Concept"}
KIND_WORD = {"decision": "decision", "convention": "convention", "bugfix": "bugfix", "insight": "insight",
             "open": "open", "concept": "concept"}


@dataclass
class Request:
    method: str
    path: str
    query: dict[str, str]
    form: dict[str, str]
    cookie: str | None
    origin: str | None
    host: str


@dataclass
class Response:
    status: int
    body: bytes = b""
    headers: list[tuple[str, str]] = field(default_factory=list)


def _html(text: str, status: int = 200) -> Response:
    return Response(status, text.encode("utf-8"), [("Content-Type", "text/html; charset=utf-8")])


def _json(data: Any, status: int = 200) -> Response:
    return Response(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), [("Content-Type", "application/json; charset=utf-8")])


def _redirect(to: str, message: str = "") -> Response:
    if message:
        to += ("&" if "?" in to else "?") + "msg=" + q(message[:300])
    return Response(303, b"", [("Location", to)])


def parse(method: str, raw_path: str, headers: dict[str, str], body: bytes) -> Request:
    parts = urlsplit(raw_path)
    query = {k: v[-1] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
    data: dict[str, str] = {}
    if method == "POST" and "application/x-www-form-urlencoded" in headers.get("content-type", ""):
        data = {k: v[-1] for k, v in parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True).items()}
    cookie = None
    for item in headers.get("cookie", "").split(";"):
        name, _, value = item.strip().partition("=")
        if name == COOKIE:
            cookie = value
    return Request(method, parts.path, query, data, cookie, headers.get("origin"), headers.get("host", ""))


def handle(engine: Any, req: Request) -> Response:
    auth: UiAuth = engine.ui_auth()
    if req.path == "/ui/login":
        session = auth.redeem(req.query.get("t", ""))
        if session is None:
            return _html(page("Sign-in", "<p>The key has expired or was already used. "
                                         "Run <code>/codeparsec:open</code> in the chat again or <code>codeparsec open</code> in the shell.</p>"), 403)
        return Response(303, b"", [("Location", "/ui/"), ("Set-Cookie", f"{COOKIE}={session}; Path=/ui; HttpOnly; SameSite=Strict")])
    if req.path.startswith("/ui/static/"):
        return _static(req.path[len("/ui/static/"):])
    if not auth.check(req.cookie):
        return _html(page("Sign-in required", "<p>The interface opens via <code>/codeparsec:open</code> in the chat "
                                                 "or <code>codeparsec open</code> in the shell.</p>"), 401)
    if req.method == "POST":
        expected = {f"http://{req.host}"} if req.host.split(":")[0] in ("127.0.0.1", "localhost") else set()
        if req.origin not in expected:
            return _html(page("Refused", "<p>Changes are only accepted from the interface itself.</p>"), 403)
        if req.path == "/ui/action":
            return _action(engine, req)
        if req.path == "/ui/logout":
            auth.end(req.cookie)
            return _html(page("Signed out", "<p>Signed out.</p>"))
        return _html(page("Not found", ""), 404)
    msg = req.query.get("msg", "")
    routes = {"/ui/": _overview, "/ui": _overview, "/ui/memory": _memory, "/ui/stats": _stats, "/ui/settings": _settings}
    if req.path in routes:
        return routes[req.path](engine, req, msg)
    if req.path.startswith("/ui/project/"):
        return _project(engine, req.path[len("/ui/project/"):], msg)
    if req.path.startswith("/ui/part/"):
        return _part(req.path[len("/ui/part/"):], req)
    return _html(page("Not found", "<p>This page does not exist.</p>"), 404)


def _static(name: str) -> Response:
    target = (STATIC / name).resolve()
    if STATIC.resolve() not in target.parents or not target.is_file():
        return Response(404)
    kind = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    if target.suffix == ".js":
        kind = "text/javascript"
    return Response(200, target.read_bytes(), [("Content-Type", f"{kind}; charset=utf-8" if kind.startswith("text") else kind),
                                               ("Cache-Control", "no-cache")])


# -- helpers ----------------------------------------------------------------------------------------------

def _projects(engine: Any) -> list[Any]:
    with engine.lock:
        return sorted(engine.registry.projects.values(), key=lambda p: p.name.lower())


def _project_by_id(engine: Any, pid: str) -> Any:
    with engine.lock:
        return engine.registry.projects.get(pid)


def _count(store: Any, table: str, pid: str) -> int:
    try:
        return len(store.node_ids(table, pid))
    except Exception:
        return 0


def _memory_ctx(engine: Any, pid: str) -> Any:
    from .. import memory
    store = engine.store()
    if store is None:
        return None
    proj = _project_by_id(engine, pid) if pid else None
    roots = engine.roots_of(pid) if pid else []
    try:
        author = os.getlogin()
    except OSError:
        author = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    return memory.Context(store=store, project_id=pid if proj else "", project_name=proj.name if proj else "",
                          project_root=Path(roots[-1]) if roots else None, cwd=roots[-1] if roots else str(paths.data_home()),
                          session_id="", author=author)


def _when(stamp: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp)) if stamp else ""


# -- pages ------------------------------------------------------------------------------------------------

def _overview(engine: Any, req: Request, msg: str) -> Response:
    store = engine.store()
    with engine.lock:
        sessions = len(engine.sessions)
    rows = []
    for p in _projects(engine):
        roots = engine.roots_of(p.id)
        memories = _count(store, "Memory", p.id) if store is not None else 0
        rows.append([f'<a href="/ui/project/{q(p.id)}">{e(p.name)}</a>', "<br>".join(e(r) for r in roots) or '<span class="muted">not known yet</span>',
                     str(memories), f'<a href="/ui/memory?scope={q(p.id)}">Memory</a>'])
    globals_ = _count(store, "Memory", "") if store is not None else 0
    state = (f"Version {e(__version__)} · PID {os.getpid()} · {sessions} registered sessions · "
             f"memory database {'ready' if store is not None else 'not available: ' + e(engine.store_error)}")
    body = (f'<p class="muted">{state}</p><h2>Projects</h2>'
            + table(["Project", "Folders", "Memory", ""], rows)
            + f'<p>Global memory entries: <a href="/ui/memory?scope=">{globals_}</a></p>')
    return _html(page("Overview", body, active="/ui/", message=msg))


def _project(engine: Any, pid: str, msg: str) -> Response:
    proj = _project_by_id(engine, pid)
    if proj is None:
        return _html(page("Project not found", "<p>No project with this ID.</p>"), 404)
    roots = engine.roots_of(pid)
    parts = [f'<p class="muted">ID {e(proj.id)}</p>']
    parts.append(form("project.rename", {"pid": pid}, f'<input name="name" value="{e(proj.name)}" required> <button>Rename</button>'))
    root_rows = [[e(r), form("project.forget_root", {"pid": pid, "root": r}, "<button class=small>remove from list</button>")] for r in roots]
    parts.append("<h2>Folders</h2>" + table(["Folder", ""], root_rows))
    parts.append("<h2>Delete</h2><p>Permanently deletes all memory data of this project. "
                 "Marker files in the folders are left in place.</p>")
    parts.append(form("project.delete", {"pid": pid}, f'<label>Type the name to confirm <input name="confirm" autocomplete="off"></label> '
                                                       f'<button class="danger">Delete project</button>', cls="block"))
    return _html(page(f"Project {proj.name}", "".join(parts), message=msg))


def _memory(engine: Any, req: Request, msg: str) -> Response:
    from ..memory import entries as en
    scope = req.query.get("scope", "")
    kind = req.query.get("type", "")
    text = req.query.get("q", "").strip().lower()
    show_old = req.query.get("old") == "1"
    ctx = _memory_ctx(engine, scope)
    if ctx is None:
        return _html(page("Memory", f"<p>Memory is not available. {e(engine.store_error)}</p>", active="/ui/memory"))
    snap = en.snapshot(ctx)
    scopes = [("", "Global")] + [(p.id, p.name) for p in _projects(engine)]
    options = "".join(f'<option value="{e(v)}"{" selected" if v == scope else ""}>{e(n)}</option>' for v, n in scopes)
    kinds = "".join(f'<option value="{k}"{" selected" if k == kind else ""}>{e(v)}</option>' for k, v in [("", "all types"), *KIND_LABELS.items()])
    filters = (f'<form method="get" class="filters"><select name="scope">{options}</select> <select name="type">{kinds}</select> '
               f'<input name="q" value="{e(req.query.get("q", ""))}" placeholder="Text"> '
               f'<label><input type="checkbox" name="old" value="1"{" checked" if show_old else ""}> include replaced and forgotten</label> '
               f'<button>Filter</button></form>')
    rows = []
    wanted = [x for x in snap.entries.values() if x.project_id == (scope if ctx.project_id else "")]
    for entry in sorted(wanted, key=lambda x: -x.created):
        if not show_old and not entry.live:
            continue
        if kind and entry.kind != kind:
            continue
        if text and text not in entry.text.lower() and text not in (entry.node.get("title") or "").lower():
            continue
        state = "" if entry.live else (' <span class="tag">forgotten</span>' if entry.deleted else ' <span class="tag">replaced</span>')
        type_select = "".join(f'<option value="{w}"{" selected" if k == entry.kind else ""}>{e(KIND_LABELS[k])}</option>' for k, w in KIND_WORD.items())
        edit = form("memory.update", {"scope": scope, "id": entry.id},
                    f'<textarea name="text" rows="3">{e(entry.text)}</textarea><select name="type">{type_select}</select> <button>Save</button>',
                    cls="block") if entry.live else ""
        actions = ""
        if entry.live:
            actions = form("memory.forget", {"scope": scope, "id": entry.id}, "<button class='small danger'>Forget</button>",
                           confirm="Forget this entry?")
            if scope:
                actions += form("memory.promote", {"scope": scope, "id": entry.id}, "<button class=small>Make global</button>")
        anchors = ", ".join(e(a) for a in entry.anchor_labels()[:5])
        meta = (f'<span class="muted">{e(snap.short_id(entry.id))} · {e(KIND_LABELS.get(entry.kind, entry.kind))} · {_when(entry.created)}'
                f'{" · " + anchors if anchors else ""}{" · " + ", ".join(e(t) for t in entry.visible_tags) if entry.visible_tags else ""}</span>{state}')
        rows.append([meta + (edit or f"<div>{e(entry.text)}</div>"), actions])
    body = filters + f'<p class="muted">{len(rows)} entries</p>' + table(["Entry", ""], rows, cls="memory")
    return _html(page("Memory", body, active="/ui/memory", message=msg))


def _stats(engine: Any, req: Request, msg: str) -> Response:
    days = req.query.get("days", "")
    try:
        span = float(days) if days else None
    except ValueError:
        span = None
    count = req.query.get("sessions", "")
    count = count if count in ("10", "25", "50") else "10"
    choices = "".join(f'<a href="/ui/stats?sessions={n}" class="tab{" active" if n == count else ""}">Last {n}</a>' for n in ("10", "25", "50"))
    body = (f'<h2>Saved in the last sessions</h2><nav class="tabs">{choices}</nav>'
            f'<div hx-get="/ui/part/sessions?count={count}" hx-trigger="load" class="muted">calculating …</div>'
            f'<form method="get" class="filters"><label>Period in days <input name="days" value="{e(days)}" size="4" placeholder="all"></label> <button>Show</button></form>'
            "<h2>Modules</h2>" + pre(metrics.summary(span))
            + f'<h2>Where large outputs come from</h2><div hx-get="/ui/part/discover?days={q(days or 14)}" hx-trigger="load" class="muted">calculating …</div>')
    return _html(page("Statistics", body, active="/ui/stats", message=msg))


def _savings(count: int) -> str:
    from .. import savings
    sessions = savings.collect(count)
    if not sessions:
        return '<p class="muted">No sessions with CodeParsec yet.</p>'
    short = savings.short
    tiles = "".join(f'<div class="stat"><b>{e(value)}</b><span>{e(label)}</span></div>' for value, label in (
        (f"~{short(sum(s.net for s in sessions))}", "tokens kept out of the context"),
        (f"~{short(sum(s.net_weighted for s in sessions))}", "tokens saved in total, weighted, with re-reads"),
        (f"{savings.share(sessions):.1%}", f"of the cost of the last {len(sessions)} sessions")))
    rows = []
    for s in sessions:
        parts = ", ".join(f"{savings.KINDS[k]} {short(v)}" for k, v in sorted(s.saved.items(), key=lambda kv: -kv[1])) or "–"
        rows.append([e(time.strftime("%d.%m.%Y %H:%M", time.localtime(s.last))), e(s.project), e(s.title or s.id[:8]), f"{s.calls:,}",
                     e(parts), short(s.overhead), f"<b>{short(s.net)}</b>", short(s.net_weighted), f"{savings.share([s]):.1%}"])
    head = ["Last active", "Project", "Session", "Calls", "Saved by", "Own cost", "Net saved", "Weighted", "Share"]
    return f'<div class="stats">{tiles}</div>{table(head, rows, "savings")}<p class="muted">{e(savings.NOTE)}</p>'


def _part(name: str, req: Request) -> Response:
    if name == "sessions":
        count = req.query.get("count", "")
        return _html(_savings(int(count) if count in ("10", "25", "50") else 10))
    if name == "discover":
        from .. import discover
        try:
            days = float(req.query.get("days") or 14)
        except ValueError:
            days = 14.0
        return _html(pre(discover.report(days)[1]))
    return Response(404)


SOURCE_LABEL = {"default": "default", "plugin options": "plugin settings", "global": "global", "project": "project",
                "claude code": "Claude Code"}


def _settings(engine: Any, req: Request, msg: str) -> Response:
    from .settings_info import HIDDEN, INFO, SECTIONS
    scope = req.query.get("scope", "")
    roots = engine.roots_of(scope) if scope else []
    if scope and not roots:
        return _redirect("/ui/settings", "No folder is known for this project yet.")
    cfg = config.load(Path(roots[-1]) if roots else None)
    level = "project" if scope else "global"
    scopes = [("", "Global")] + [(p.id, p.name) for p in _projects(engine) if engine.roots_of(p.id)]
    tabs = "".join(f'<a href="/ui/settings?scope={q(v)}" class="tab{" active" if v == scope else ""}">{e(n)}</a>' for v, n in scopes)
    note = ("Changes here apply to all projects unless a project sets its own value."
            if not scope else "Changes here apply to this project only and win over global values.")
    values = cfg.as_dict()
    cards = []
    for section, title, help_ in SECTIONS:
        rows = []
        for key, value in values.get(section, {}).items():
            in_claude = (section, key) in context.IN_CLAUDE_CODE
            if (section, key) in HIDDEN or (scope and in_claude):
                continue
            label, hint, unit = INFO.get((section, key), (key, "", ""))
            name = key if section == "switches" else f"{section}.{key}"
            source = cfg.source(section, key)
            if in_claude:
                window, mixed = context.claude_window()
                source = "claude code"
                control = (f'<input type="number" name="value" value="{e(window or "")}" min="100000" step="50000" class="num" '
                           f'placeholder="auto ({context.AUTO_WINDOW // 1000}k)"><span class="unit">{e(unit)}</span>'
                           + ('<span class="unit">models differ</span>' if mixed else ""))
            elif isinstance(value, bool):
                control = (f'<label class="toggle"><input type="checkbox" name="value" value="on"{" checked" if value else ""}>'
                           f'<span></span></label>')
            elif (section, key) in config.CHOICES:
                opts = "".join(f'<option{" selected" if c == value else ""}>{e(c)}</option>' for c in config.CHOICES[(section, key)])
                control = f'<select name="value">{opts}</select>'
            elif isinstance(value, int):
                control = f'<input type="number" name="value" value="{e(value)}" min="0" class="num">' + (f'<span class="unit">{e(unit)}</span>' if unit else "")
            else:
                control = f'<input type="text" name="value" value="{e(value)}" class="wide" placeholder="none">'
            own = source == level or (in_claude and bool(window))
            reset = (f'<button type="button" class="reset" data-name="{e(name)}" title="Remove the {e(level)} value">reset</button>'
                     if own else "")
            rows.append(
                f'<form class="setting" method="post" action="/ui/action" data-name="{e(name)}">'
                f'<input type="hidden" name="do" value="config.set"><input type="hidden" name="scope" value="{e(scope)}">'
                f'<input type="hidden" name="name" value="{e(name)}"><input type="hidden" name="ajax" value="1">'
                f'<div class="what"><div class="label">{e(label)}</div><div class="hint">{e(hint)}</div></div>'
                f'<div class="control">{control}</div>'
                f'<div class="meta"><span class="source s-{e(source.replace(" ", "-"))}">{e(SOURCE_LABEL.get(source, source))}</span>{reset}'
                f'<span class="saved"></span></div></form>')
        if rows:
            cards.append(f'<section class="card settings-card"><h2>{e(title)}</h2><p class="muted">{e(help_)}</p>{"".join(rows)}</section>')
    body = (f'<nav class="tabs">{tabs}</nav><p class="muted">{e(note)} The label on the right shows where a value comes from: '
            f'default, plugin settings (from the Claude Code plugin dialog), global or project.</p>'
            f'<div class="settings-grid" data-scope="{e(scope)}">{"".join(cards)}</div>')
    return _html(page("Settings", body, active="/ui/settings", message=msg, scripts=("settings.js",)))


# -- actions -------------------------------------------------------------------------------------------------

def _back(req: Request, default: str) -> str:
    back = req.form.get("back", "")
    return back if back.startswith("/ui/") and "//" not in back and "\n" not in back else default


def _action(engine: Any, req: Request) -> Response:
    from .. import commands
    f = req.form
    do = f.get("do", "")
    pid = f.get("pid", "")
    try:
        if do == "project.rename":
            proj = _project_by_id(engine, pid)
            name = f.get("name", "").strip()
            if proj is None or not name:
                return _redirect("/ui/", "Project or name missing.")
            with engine.lock:
                if any(p.name.lower() == name.lower() and p.id != pid for p in engine.registry.projects.values()):
                    return _redirect(f"/ui/project/{q(pid)}", f"The name \"{name}\" already exists.")
                proj.name = name
                engine.registry.save()
                engine.refresh_resolutions()
            store = engine.store()
            if store is not None:
                store.upsert_node("Project", pid, {"name": name})
            return _redirect(f"/ui/project/{q(pid)}", f"Renamed to \"{name}\".")
        if do == "project.forget_root":
            engine.forget_roots(pid, f.get("root", ""))
            return _redirect(f"/ui/project/{q(pid)}", "Folder removed from the list; it comes back as soon as a session runs there.")
        if do == "project.delete":
            proj = _project_by_id(engine, pid)
            if proj is None:
                return _redirect("/ui/", "Project not found.")
            if f.get("confirm", "").strip() != proj.name:
                return _redirect(f"/ui/project/{q(pid)}", "The name entered does not match; nothing deleted.")
            code, text = commands.run(engine, ["project", "remove", proj.id, "--confirm"], str(paths.data_home()))
            engine.forget_roots(pid)
            return _redirect("/ui/", text)
        if do == "config.unset":
            scope = f.get("scope", "")
            roots = engine.roots_of(scope) if scope else []
            section, key = commands._split_name(f.get("name", ""))
            if (section, key) not in [(sec, k) for sec, keys in config.DEFAULTS.items() for k in keys]:
                return _json({"ok": False, "error": "unknown setting"}, 400)
            if (section, key) in context.IN_CLAUDE_CODE:
                try:
                    context.set_window(None)
                except (OSError, ValueError) as exc:
                    return _json({"ok": False, "error": str(exc)}, 400)
                return _json({"ok": True})
            config.unset_value(section, key, Path(roots[-1]) if roots else None)
            engine.refresh_resolutions()
            return _json({"ok": True})
        if do == "config.set":
            scope = f.get("scope", "")
            roots = engine.roots_of(scope) if scope else []
            if scope and not roots:
                return _redirect("/ui/settings", "No folder is known for this project.")
            section, key = commands._split_name(f.get("name", ""))
            if (section, key) in context.IN_CLAUDE_CODE:
                if scope:
                    return _json({"ok": False, "error": "global only"}, 400)
                try:
                    window = context.parse_window(f.get("value", ""))
                    context.set_window(window)
                except (OSError, ValueError) as exc:
                    return _json({"ok": False, "error": str(exc)}, 400)
                return _json({"ok": True, "value": str(window or "auto"), "source": "claude code"})
            raw = f.get("value", "off" if isinstance(config.DEFAULTS.get(section, {}).get(key), bool) else "")
            value = config.parse_value(section, key, raw)
            config.set_value(section, key, value, Path(roots[-1]) if roots else None)
            engine.refresh_resolutions()
            shown = ("on" if value else "off") if isinstance(value, bool) else str(value)
            if f.get("ajax"):
                return _json({"ok": True, "value": shown, "source": "project" if scope else "global"})
            return _redirect(_back(req, "/ui/settings"), f"{f.get('name')} = {shown} ({'project' if scope else 'global'}).")
        if do.startswith("memory."):
            from .. import memory
            scope = f.get("scope", "")
            ctx = _memory_ctx(engine, scope)
            if ctx is None:
                return _redirect("/ui/memory", "Memory is not available.")
            entry_id = f.get("id", "")
            if do == "memory.update":
                args = ["update", entry_id, f.get("text", "").strip(), "--type", f.get("type", "")]
            elif do == "memory.forget":
                args = ["forget", entry_id]
            elif do == "memory.promote":
                args = ["promote", entry_id]
            else:
                return _redirect("/ui/memory", "Unknown action.")
            with engine.lock:
                code, text = memory.run(ctx, args)
            return _redirect(f"/ui/memory?scope={q(scope)}", text)
    except (ValueError, KeyError) as exc:
        if f.get("ajax"):
            return _json({"ok": False, "error": str(exc)}, 400)
        return _redirect(_back(req, "/ui/"), f"Not done: {exc}")
    return _redirect("/ui/", "Unknown action.")
