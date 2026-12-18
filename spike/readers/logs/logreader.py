#!/usr/bin/env python3
"""Prototype Unity log reader (feasibility spike). Stdlib only, streaming.

Usage: python logreader.py FILE [--level warning] [--include RE] [--exclude RE]
       [--overview] [--budget TOKENS] [--from-entry N] [--max-frames N]
       [--mask-relpaths] [--exact]
"""
import argparse, io, re, sys, time
from collections import OrderedDict

LEVELS = ["log", "warning", "assert", "error", "exception"]
RANK = {l: i for i, l in enumerate(LEVELS)}
LETTER = {"log": "L", "warning": "W", "assert": "A", "error": "E", "exception": "X"}

# ---------------------------------------------------------------- splitting
_GEN = re.compile(r"<[^<>()]*>")
_HEAD = re.compile(r"[A-Za-z_][\w`+/$|\[\]]*(?:[.:][\w`+/$|\[\].:]*)+")
_NUMFRAME = re.compile(r"#\s?\d+\s")
_TRAILER = re.compile(r"^(?:\(Filename: .*\)|\[.* line -?\d+\])\s*$")
_TAILRX = re.compile(r">:\d+$")


def is_frame(s):
    if s[:1] in " \t":
        t = s.lstrip()
        return t.startswith("at ") or bool(_NUMFRAME.match(t))
    if s.startswith("0x") and " (" in s[:40]:
        return True
    if _NUMFRAME.match(s):
        return True
    i = s.find("(")
    if i <= 0:
        return False
    r = s.rstrip()
    if not (r.endswith(")") or " [0x" in r or _TAILRX.search(r)):
        return False
    head = s[:i].rstrip()
    if " " in head:
        prev = None
        while prev != head:
            prev, head = head, _GEN.sub("", head)
        if " " in head:
            return False
    else:
        head = head.replace("<", "").replace(">", "")
    return bool(_HEAD.fullmatch(head))


class Entry:
    __slots__ = ("start", "end", "lines", "nmsg", "wait")

    def __init__(self, no, line, frame):
        self.start = self.end = no
        self.lines = [line]
        self.nmsg = 0 if frame else 1   # number of message lines before stack
        self.wait = False

    @property
    def has_stack(self):
        return len(self.lines) > self.nmsg

    def add(self, no, line):
        self.lines.append(line)
        self.end = no


def read_lines(path):
    with open(path, "r", encoding="utf-8", errors="replace", newline="\n") as f:
        for no, line in enumerate(f, 1):
            yield no, line.rstrip("\r\n")


def split_entries(numbered_lines):
    cur = None
    for no, s in numbered_lines:
        if not s.strip():
            if cur is not None:
                cur.wait = True          # maybe a "(Filename: ..)" trailer follows
            continue
        if cur is not None and _TRAILER.match(s):
            cur.add(no, s)               # trailer closes the entry (with or without blank line before)
            yield cur
            cur = None
            continue
        if cur is not None and cur.wait:
            yield cur
            cur = None
        if cur is None:
            cur = Entry(no, s, False)    # first line of an entry is always the message,
            continue                     # even if it looks like "Class.Method()"
        frame = is_frame(s)
        if frame:
            cur.add(no, s)
        elif cur.has_stack:
            yield cur
            cur = Entry(no, s, False)
        elif s[0] in " \t":              # indented continuation of a message
            cur.add(no, s)
            cur.nmsg += 1
        else:
            yield cur
            cur = Entry(no, s, False)
    if cur is not None:
        yield cur


def merge_multiline(entries, max_lines=3):
    """Heuristic: a blank-delimited block of <= max_lines stackless one-line
    entries directly followed by an entry with a stack is ONE multi-line
    message (e.g. 'ArgumentNullException: ..' / 'Parameter name: x' / frames)."""
    buf = []            # adjacent stackless entries, run started after a gap
    prev_end = -1
    for e in entries:
        adjacent = buf and e.start == buf[-1].end + 1
        if buf and adjacent and e.has_stack:
            first = buf[0]
            for x in buf[1:] + [e]:
                first.lines += x.lines
            first.nmsg = sum(x.nmsg for x in buf) + e.nmsg
            first.end = e.end
            buf = []
            prev_end = first.end
            yield first
            continue
        if buf and not (adjacent and len(buf) < max_lines and not e.has_stack):
            for x in buf:
                yield x
            prev_end = buf[-1].end
            buf = []
        if e.has_stack:
            prev_end = e.end
            yield e
        elif buf or e.start > prev_end + 1:
            buf.append(e)
        else:
            prev_end = e.end
            yield e
    for x in buf:
        yield x


# ------------------------------------------------------------------- levels
_STK = re.compile(r"Debug:(Log\w*|Assert\w*)\s?\(")
_EXC = re.compile(r"^(?:[\w.]+\.)?\w*(?:Exception|Error)\b[^:]{0,40}: |^Unhandled exception|^Crash!!!|^Caught fatal signal")
_ERR = re.compile(r"\berror [A-Z]{1,4}\d+\b|^\s*(?:\[?error\]?|err|fatal|failed|failure)\b|^\S+: error\b|\b(?:failed to|could not|couldn't|unable to)\b", re.I)
_WRN = re.compile(r"\bwarning [A-Z]{1,4}\d+\b|^\s*\[?warn(?:ing)?\]?\b|^\S+: warning\b", re.I)
_AST = re.compile(r"^Assertion failed|^Assert(?:ion)?\b", re.I)


def level_of(e):
    """returns (level, how); how = 'stack' (reliable) or 'text' (heuristic)"""
    for l in e.lines[e.nmsg:e.nmsg + 12]:
        m = _STK.search(l)
        if m:
            k = m.group(1)
            if "Exception" in k: return "exception", "stack"
            if "Error" in k: return "error", "stack"
            if "Warning" in k: return "warning", "stack"
            if "Assert" in k: return "assert", "stack"
            return "log", "stack"
    first = e.lines[0]
    if _EXC.search(first): return "exception", "text"
    if _AST.search(first): return "assert", "text"
    if _ERR.search(first): return "error", "text"
    if _WRN.search(first): return "warning", "text"
    return "log", "text"


# ------------------------------------------------------------------ masking
_MASKS = [
    (re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"), "<GUID>"),
    (re.compile(r"\b\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[.,]\d+)?Z?|\b\d\d:\d\d:\d\d(?:[.,]\d+)?\b"), "<TS>"),
    (re.compile(r"(?:\b[A-Za-z]:[\\/]|(?<![\w.])/(?:Users|home|var|tmp|private|Applications|data|storage|mnt|opt)/)[^\s\"'<>|*?,;)]*"), "<PATH>"),
    (re.compile(r"\b0x[0-9a-fA-F]+\b|\b(?=[0-9a-fA-F]*\d)(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{12,}\b"), "<HEX>"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"), "<IP>"),
    (re.compile(r"(?<![\w.])-?\d+(?:[.,]\d+)?\s?(?:ms|us|ns|s|sec|secs|seconds|min|minutes)\b"), "<DUR>"),
    (re.compile(r"(?<![\w.])-?\d+(?:[.,]\d+)?\s?(?:bytes|[kKmMgG]i?[bB]|B)\b"), "<SIZE>"),
    (re.compile(r"(?<![A-Za-z_])-?\d+(?:\.\d+)?(?:e[+-]?\d+)?"), "<N>"),
]
_RELPATH = re.compile(r"(?<![\w<])[\w.@+-]+(?:[\\/][\w.@+ -]+)+")
_PLUMB = re.compile(r"^UnityEngine\.(?:Debug:(?:ExtractStackTraceNoAlloc|Log\w*|Assert\w*)|StackTraceUtility:|DebugLogHandler:|Logger:)|^\s*at UnityEngine\.(?:Debug|Logger|DebugLogHandler)\b")
_AT = re.compile(r"\s\((?:at )?[^()]*:\d+\)\s*$|\s\[0x.*$|\s<[0-9a-f]+>:\d+$|\sin\s.*:(?:line )?\d+$")


def mask(s, relpaths=False):
    for rx, rep in _MASKS[:3]:
        s = rx.sub(rep, s)
    if relpaths:
        s = _RELPATH.sub("<RELPATH>", s)
    for rx, rep in _MASKS[3:]:
        s = rx.sub(rep, s)
    return s


def bundle_key(e, relpaths=False, top=3, exact=False):
    if exact:
        return "\n".join(e.lines)
    msg = "\n".join(mask(l, relpaths) for l in e.lines[:min(e.nmsg, 6)])
    frames = []
    for l in e.lines[e.nmsg:]:
        if _TRAILER.match(l) or _PLUMB.search(l):
            continue
        frames.append(mask(_AT.sub("", l.strip())))
        if len(frames) >= top:
            break
    return msg + "\n@" + "|".join(frames)


# ------------------------------------------------------------------ reading
class Bundle:
    __slots__ = ("id", "level", "how", "count", "first", "last", "start", "end",
                 "lines", "nmsg", "eno", "variants")


def run(path, level="log", include=None, exclude=None, overview=False, budget=None,
        from_entry=0, max_frames=12, relpaths=False, exact=False, out=None, multiline=True):
    out = out or sys.stdout
    t0 = time.perf_counter()
    minrank = RANK[level]
    inc = re.compile(include, re.I) if include else None
    exc = re.compile(exclude, re.I) if exclude else None
    bundles = OrderedDict()
    counters = {}
    seq = []   # ['first', bundle, eno] | ['rep', {id:[bundle,n]}, firstline, lastline, eno]
    n_entries = n_shown = 0
    lvl_how = {"stack": 0, "text": 0}
    lvl_cnt = dict.fromkeys(LEVELS, 0)
    ents = split_entries(read_lines(path))
    for e in (merge_multiline(ents) if multiline else ents):
        n_entries += 1
        lv, how = level_of(e)
        lvl_how[how] += 1
        lvl_cnt[lv] += 1
        if RANK[lv] < minrank:
            continue
        if inc or exc:
            txt = "\n".join(e.lines)
            if inc and not inc.search(txt): continue
            if exc and exc.search(txt): continue
        n_shown += 1
        key = (lv, bundle_key(e, relpaths, exact=exact))
        b = bundles.get(key)
        if b is None:
            b = Bundle()
            counters[lv] = counters.get(lv, 0) + 1
            b.id = "%s%d" % (LETTER[lv], counters[lv])
            b.level, b.how, b.count = lv, how, 1
            b.first = b.last = e.start
            b.start, b.end, b.lines, b.nmsg, b.eno = e.start, e.end, e.lines, e.nmsg, n_entries
            b.variants = {e.lines[0]}
            bundles[key] = b
            seq.append(["first", b, n_entries])
        else:
            b.count += 1
            b.last = e.start
            if len(b.variants) < 50:
                b.variants.add(e.lines[0])
            if seq and seq[-1][0] == "rep":
                d = seq[-1][1]
                if b.id in d: d[b.id][1] += 1
                else: d[b.id] = [b, 1]
                seq[-1][3] = e.end
            else:
                seq.append(["rep", OrderedDict([(b.id, [b, 1])]), e.start, e.end, n_entries])
    t_parse = time.perf_counter() - t0

    written = 0
    limit = budget * 4 if budget else None

    def w(s):
        nonlocal written
        out.write(s + "\n")
        written += len(s) + 1

    def render_first(b):
        rng = "L%d" % b.start if b.end == b.start else "L%d-%d" % (b.start, b.end)
        cnt = (" x%d (last L%d)" % (b.count, b.last)) if b.count > 1 else ""
        head = "[%s] %s%s" % (b.id, rng, cnt)
        msg = b.lines[:b.nmsg]
        stack = b.lines[b.nmsg:]
        res = [head + " " + msg[0] if msg else head] + msg[1:]
        if max_frames and len(stack) > max_frames:
            cut = len(stack) - max_frames
            res += stack[:max_frames] + ["  ... +%d frames (L%d-%d)" % (cut, b.start + b.nmsg + max_frames, b.end)]
        else:
            res += stack
        return "\n".join(res)

    stopped_at = None
    if overview:
        w("# overview: %d bundles from %d entries, by frequency" % (len(bundles), n_shown))
        for i, b in enumerate(sorted(bundles.values(), key=lambda b: (-b.count, b.first))):
            s = "[%s] x%d L%d-%d %s" % (b.id, b.count, b.first, b.last, b.lines[0][:200])
            top = [l.strip()[:140] for l in b.lines[b.nmsg:] if not _PLUMB.search(l) and not _TRAILER.match(l)][:1]
            if top: s += "\n    @ " + top[0]
            if limit and written + len(s) > limit:
                stopped_at = i
                break
            w(s)
    else:
        for item in seq:
            eno = item[2] if item[0] == "first" else item[4]
            if eno < from_entry:
                continue
            if item[0] == "first":
                s = render_first(item[1])
            else:
                parts = ", ".join("%s x%d" % (i, v[1]) if v[1] > 1 else i for i, v in item[1].items())
                s = "\u21bb %s (L%d-%d)" % (parts, item[2], item[3])
            if limit and written + len(s) > limit:
                stopped_at = eno
                break
            w(s)
    if stopped_at is not None:
        w("-- token budget reached; continue with --from-entry %d" % stopped_at)
    reps = n_shown - len(bundles)
    by = ", ".join("%s=%d" % (l, lvl_cnt[l]) for l in LEVELS if lvl_cnt[l])
    w("== %d entries (%s), %d shown after filters, %d bundles, %d repeats folded" % (n_entries, by, n_shown, len(bundles), reps))
    return dict(entries=n_entries, shown=n_shown, bundles=len(bundles), repeats=reps,
                out_chars=written, runtime=time.perf_counter() - t0, parse_time=t_parse,
                level_how=lvl_how, level_cnt=lvl_cnt, bundle_objs=list(bundles.values()))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--level", default="log", choices=LEVELS)
    ap.add_argument("--include"); ap.add_argument("--exclude")
    ap.add_argument("--overview", action="store_true")
    ap.add_argument("--budget", type=int, help="token budget (chars/4 estimate)")
    ap.add_argument("--from-entry", type=int, default=0)
    ap.add_argument("--max-frames", type=int, default=12, help="0 = all frames")
    ap.add_argument("--mask-relpaths", action="store_true")
    ap.add_argument("--exact", action="store_true", help="bundle only identical entries")
    ap.add_argument("--no-multiline", action="store_true", help="disable multi-line message heuristic")
    a = ap.parse_args()
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    run(a.file, a.level, a.include, a.exclude, a.overview, a.budget, a.from_entry,
        a.max_frames, a.mask_relpaths, a.exact, multiline=not a.no_multiline)


if __name__ == "__main__":
    main()
