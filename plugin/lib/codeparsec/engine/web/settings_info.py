"""What the settings page says about each switch and setting: a readable name, one line of help, a unit."""
from __future__ import annotations

SECTIONS = (
    ("switches", "Modules", "Switching a module off pauses it; its data stays."),
    ("read_guard", "Read guard", "Turns the first raw read of a large file away and names the cheaper command."),
    ("image_reader", "Images", "A Read of a large image comes back scaled down; codeparsec image crops details."),
    ("pdf_reader", "PDFs", "A Read of a whole PDF comes back as its text; codeparsec pdf renders single pages."),
    ("context", "Context size", "Every call re-reads the whole context; a smaller one is cheaper."),
    ("token_saving", "Shortening outputs", "Long Bash, PowerShell and Grep outputs; originals stay in the archive."),
    ("auto_search", "Automatic search", "What every prompt may get injected from memory and earlier sessions."),
    ("memory", "Memory", "How the built-in auto memory of Claude Code is handled."),
    ("daemon", "Background service", "The local engine that serves hooks, commands and this page."),
)

# (section, key) -> (label, help, unit)
INFO: dict[tuple[str, str], tuple[str, str, str]] = {
    ("switches", "token_saving"): ("Shorten outputs", "Shortens long Bash, PowerShell and Grep outputs.", ""),
    ("switches", "log_reader"): ("Log reader", "codeparsec logs: grouped entries with filters.", ""),
    ("switches", "code_outline"): ("Code outline", "codeparsec code outline and code read.", ""),
    ("switches", "data_reader"): ("Data reader", "Structure of JSON, YAML, XML, CSV and Unity assets.", ""),
    ("switches", "diff_reader"): ("Diff reader", "Commits and diffs as overview plus source changes.", ""),
    ("switches", "read_guard"): ("Read guard", "Turns the first raw read of a large file away once.", ""),
    ("switches", "delta_reads"): ("Delta reads", "A repeated read returns only the changes.", ""),
    ("switches", "image_reader"): ("Image reader", "Large images from Read come back scaled down.", ""),
    ("switches", "pdf_reader"): ("PDF reader", "PDFs from Read come back as text.", ""),
    ("switches", "memory"): ("Memory", "Memory entries, start digest and hits on every prompt.", ""),
    ("switches", "sessions"): ("Session recall", "Search in the transcripts of earlier sessions.", ""),
    ("read_guard", "min_chars"): ("Minimum file size", "Smaller files are never turned away.", "chars"),
    ("read_guard", "overwrite"): ("Point full rewrites to Edit", "The first Write over an existing large file is turned away once.", ""),
    ("image_reader", "scale_above"): ("Scale images above", "Long edge; smaller images pass unchanged.", "px"),
    ("image_reader", "target_edge"): ("Scale to", "Long edge after scaling; default of codeparsec image --max.", "px"),
    ("pdf_reader", "min_page_chars"): ("Visual page below", "A page with less text counts as visual; more than half visual: the PDF stays as it is.", "chars"),
    ("pdf_reader", "max_pages"): ("Up to pages", "Larger PDFs stay as they are; 0 = no limit.", "pages"),
    ("context", "hint_tokens"): ("Suggest /compact from", "Added to the next reply; 0 = never.", "tokens"),
    ("context", "repeat_tokens"): ("Suggest again every", "Each time the context grew by this much more; 0 = only once.", "tokens"),
    ("context", "compact_tokens"): ("Compact automatically from", "Claude Code's own autoCompactWindow, read from its settings.json; empty = auto.", "tokens"),
    ("read_guard", "rearm_hours"): ("Turn away again after", "Within one session, once the hint has likely left the context.", "hours"),
    ("token_saving", "min_chars"): ("Shorten from", "Shorter outputs pass unchanged.", "chars"),
    ("token_saving", "max_chars"): ("Target length", "Longer outputs lose their middle; error lines stay.", "chars"),
    ("token_saving", "max_line"): ("Longest line", "Longer lines are cut, unless they make up most of the output.", "chars"),
    ("token_saving", "archive_days"): ("Keep originals for", "Shortened outputs can be fetched with codeparsec get.", "days"),
    ("token_saving", "rewrite_builds"): ("Builds and tests via run", "Plain build and test commands run through codeparsec run.", ""),
    ("auto_search", "memory"): ("Search memory", "Look in memory on every prompt.", ""),
    ("auto_search", "sessions"): ("Search earlier sessions", "A hint line when an earlier session matches.", ""),
    ("auto_search", "max_chars"): ("Budget per prompt", "Upper limit for what one prompt may get injected.", "chars"),
    ("memory", "auto_memory"): ("Auto memory", "replace: turn its writes away; mirror: copy into memory; off: leave it.", ""),
    ("daemon", "idle_minutes"): ("Stop when idle after", "Without any request and without running sessions.", "min"),
}

HIDDEN = {("switches", "team_sync")}       # the team server does not exist yet
