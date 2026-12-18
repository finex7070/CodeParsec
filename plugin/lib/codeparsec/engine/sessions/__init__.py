"""Session recall: a local search index over Claude Code's own transcripts.

The index holds search terms, positions and one card per session. The conversations themselves stay in
the transcript files and are read from there when a section is shown. Nothing here is synced.
"""
