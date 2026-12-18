"""Shared small types of the data reader."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable


class DataError(Exception):
    """A file cannot be shown. The message goes to the user as it is."""


@dataclass
class View:
    """What one target shows. `render` builds the body lines for a depth; `depths` are the depths to try
    in turn until the body fits the budget (a single `None` when depth plays no role)."""
    kind: str                                   # for the header line, e.g. "JSON" or "Unity YAML, 12 GameObjects"
    render: Callable[[int | None], list[str]]
    raw_chars: int = 0
    profile: str = ""                           # for the metrics: json, yaml, xml, csv, unity, compose, dotnet
    depths: tuple[int | None, ...] = (None,)
    notes: list[str] = field(default_factory=list)      # lines after the body, never cut
