"""Small building blocks for the server-rendered pages. Everything that comes from data goes through `e()`."""
from __future__ import annotations

import html
from pathlib import Path
from urllib.parse import quote

STATIC = Path(__file__).resolve().parents[4] / "web"

NAV = (("/ui/", "Overview"), ("/ui/memory", "Memory"), ("/ui/stats", "Statistics"), ("/ui/settings", "Settings"))


def e(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def q(value: object) -> str:
    """A value inside a URL."""
    return quote(str(value), safe="")


def static(name: str) -> str:
    """URL of a static file with its change time, so a browser never keeps an old version after an update."""
    try:
        version = int((STATIC / name).stat().st_mtime)
    except OSError:
        version = 0
    return f"/ui/static/{e(name)}?v={version}"


def page(title: str, body: str, *, active: str = "", message: str = "", scripts: tuple[str, ...] = ()) -> str:
    nav = "".join(f'<a href="{href}"{" class=active" if href == active else ""}>{e(label)}</a>' for href, label in NAV)
    flash = f'<div class="flash">{e(message)}</div>' if message else ""
    extra = "".join(f'<script defer src="{static(s)}"></script>' for s in scripts)
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="htmx-config" content='{{"includeIndicatorStyles":false,"allowEval":false,"allowScriptTags":false}}'>
<title>{e(title)} · CodeParsec</title><link rel="stylesheet" href="{static("app.css")}">
<script src="{static("vendor/htmx.min.js")}"></script><script src="{static("app.js")}"></script>{extra}</head>
<body><header><span class="brand">CodeParsec</span><nav>{nav}</nav></header>
<main>{flash}<h1>{e(title)}</h1>{body}</main></body></html>"""


def form(action: str, fields: dict[str, object], inner: str, *, cls: str = "inline", confirm: str = "") -> str:
    hidden = "".join(f'<input type="hidden" name="{e(k)}" value="{e(v)}">' for k, v in fields.items())
    data = f' data-confirm="{e(confirm)}"' if confirm else ""
    return f'<form method="post" action="/ui/action" class="{cls}"{data}><input type="hidden" name="do" value="{e(action)}">{hidden}{inner}</form>'


def table(head: list[str], rows: list[list[str]], cls: str = "") -> str:
    """Cells are HTML already: escape what comes from data before."""
    if not rows:
        return '<p class="muted">No entries.</p>'
    th = "".join(f"<th>{e(h)}</th>" for h in head)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
    return f'<table class="{cls}"><thead><tr>{th}</tr></thead><tbody>{body}</tbody></table>'


def pre(text: str) -> str:
    return f"<pre>{e(text)}</pre>"
