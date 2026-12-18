"""Memory: deliberate remembering and finding again in memory (plan 4.2).

    context     what a call knows about its caller
    commands    `codeparsec memory …`
    digest      the block injected at session start
    recall      the search at every prompt, and the detection of casual "remember this" wording
    automemory  taking over Claude Code's built-in auto-memory
    entries     cached view of the memory database, ids, anchors, staleness, writes
    rank        the one scoring function
    text        words, labels, small helpers

Nothing here calls a model or the network. The package imports without the database library;
it is needed once a `Context` carries an open `MemoryStore`.
"""
from .automemory import import_existing, is_auto_memory_path, mirror
from .commands import USAGE, run
from .context import Context
from .digest import digest_entries, start_digest
from .recall import Hit, prompt_hits, wants_to_remember

__all__ = ["Context", "Hit", "USAGE", "digest_entries", "import_existing", "is_auto_memory_path", "mirror",
           "prompt_hits", "run", "start_digest", "wants_to_remember"]
