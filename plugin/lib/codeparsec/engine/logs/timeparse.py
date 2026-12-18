"""Timestamps of log entries for `--since` and `--until`.

Times are compared as they are written in the log; time zones are not converted. A moment is a
tuple `(year, month, day, seconds of the day)` in which the date parts may be missing (logcat has
no year, many logs have only a time of day). Two moments are compared on the parts both have.
"""
from __future__ import annotations

import re
from datetime import datetime

Moment = tuple[int | None, int | None, int | None, float]

_MONTHS = {name: i for i, name in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
_CLOCK = r"(?P<h>\d\d):(?P<mi>\d\d)(?::(?P<s>\d\d)(?:[.,](?P<f>\d+))?)?"
_LAYOUTS = [re.compile(p) for p in (
    r"(?P<y>\d{4})[-/](?P<mo>\d\d)[-/](?P<d>\d\d)[T ]" + _CLOCK,                # ISO, nginx
    r"(?P<d>\d\d)/(?P<mon>[A-Za-z]{3})/(?P<y>\d{4}):" + _CLOCK,                 # access logs
    r"(?P<d>\d\d)-(?P<mon>[A-Za-z]{3})-(?P<y>\d{4}) " + _CLOCK,                 # PHP
    r"(?P<mon>[A-Za-z]{3}) +(?P<d>\d{1,2}) " + _CLOCK + r" (?P<y>\d{4})",       # Apache error
    r"(?P<d>\d\d)[-/.](?P<mo>\d\d)[-/.](?P<y>\d{4}) " + _CLOCK,                 # day first
    r"(?P<mo>\d\d)-(?P<d>\d\d) " + _CLOCK,                                      # logcat
    r"(?P<mon>[A-Za-z]{3}) +(?P<d>\d{1,2}) " + _CLOCK,                          # syslog
    r"(?<![\d:])" + _CLOCK,                                                     # time of day only
)]
_EPOCH = re.compile(r"\d{9,13}(?:\.\d+)?")
_DATE_ONLY = re.compile(r"(\d{4})-(\d\d)-(\d\d)")
END_OF_DAY = 86399.999


def parse(raw: str) -> Moment | None:
    """The moment a timestamp text names, or None when no known layout fits."""
    raw = raw.strip()
    if _EPOCH.fullmatch(raw):
        value = float(raw)
        try:
            local = datetime.fromtimestamp(value / 1000 if value > 1e11 else value)
        except (OverflowError, OSError, ValueError):
            return None
        return local.year, local.month, local.day, local.hour * 3600 + local.minute * 60 + local.second + local.microsecond / 1e6
    for layout in _LAYOUTS:
        hit = layout.search(raw)
        if not hit:
            continue
        parts = hit.groupdict()
        month = int(parts["mo"]) if parts.get("mo") else _MONTHS.get((parts.get("mon") or "").lower())
        if parts.get("mon") and month is None:
            continue
        seconds = int(parts["h"]) * 3600 + int(parts["mi"]) * 60 + int(parts["s"] or 0)
        if parts["f"]:
            seconds += float("0." + parts["f"])
        return (int(parts["y"]) if parts.get("y") else None, month,
                int(parts["d"]) if parts.get("d") else None, float(seconds))
    return None


def parse_bound(text: str, upper: bool) -> Moment | None:
    """A value of `--since` / `--until`: `HH:MM[:SS]`, an ISO date-time or an ISO date."""
    date = _DATE_ONLY.fullmatch(text.strip())
    if date:
        return int(date[1]), int(date[2]), int(date[3]), END_OF_DAY if upper else 0.0
    moment = parse(text)
    if moment is None or (moment[0] is None and moment[1] is not None):
        return None                         # only a time of day or a full date-time is accepted
    return moment


def compare(a: Moment, b: Moment) -> int:
    """-1, 0 or 1 on the parts both moments have."""
    if a[0] is not None and b[0] is not None:
        left, right = a, b
    elif a[1] is not None and b[1] is not None:
        left, right = a[1:], b[1:]
    else:
        left, right = a[3:], b[3:]
    return (left > right) - (left < right)
