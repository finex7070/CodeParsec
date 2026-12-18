"""Tests for delta reads: when a repeated full read is replaced by a note or a diff, and when not."""
import copy
import random
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "lib"))

from codeparsec.engine import delta  # noqa: E402

PATH = "C:\\Projekt\\src\\Spieler.cs"
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@$")


def source(count: int = 200, **changes: str) -> str:
    """A file of `count` lines, about 45 characters each. `z7="text"` replaces line 7."""
    lines = [f"    var wert{i} = Berechne(eingabe, {i});  // Zeile {i}" for i in range(1, count + 1)]
    for key, value in changes.items():
        lines[int(key[1:]) - 1] = value
    return "\n".join(lines) + "\n"


def response(content: str, path: str = PATH, start: int = 1, lines: int | None = None, total: int | None = None) -> dict:
    count = content.count("\n") + 1
    return {"type": "text", "file": {"filePath": path, "content": content, "numLines": count if lines is None else lines,
                                     "startLine": start, "totalLines": count if total is None else total}}


def apply_diff(old: str, text: str) -> str:
    """Apply the unified diff in a replacement text to the old content, checking every line on the way."""
    old_lines = old.split("\n")
    out: list[str] = []
    position = 0                            # index into old_lines
    for line in text.split("\n")[1:]:       # the first line is the header
        m = HUNK.match(line)
        if m:
            old_start, old_count = int(m.group(1)), int(m.group(2) or 1)
            new_start, new_count = int(m.group(3)), int(m.group(4) or 1)
            target = old_start - 1 if old_count else old_start
            out.extend(old_lines[position:target])
            position = target
            if new_count:
                assert len(out) == new_start - 1, f"new line number {new_start} is wrong, {len(out)} lines so far"
        elif line.startswith(" "):
            assert old_lines[position] == line[1:], f"context differs at old line {position + 1}"
            out.append(line[1:])
            position += 1
        elif line.startswith("-"):
            assert old_lines[position] == line[1:], f"removed line differs at old line {position + 1}"
            position += 1
        elif line.startswith("+"):
            out.append(line[1:])
        else:
            raise AssertionError(f"unexpected line in diff: {line!r}")
    out.extend(old_lines[position:])
    return "\n".join(out)


class DeltaCase(unittest.TestCase):
    def setUp(self):
        self.state = delta.DeltaState()
        self.now = 1000.0

    def read(self, content: str, path: str = PATH, *, after: float = 60.0, tool_input: dict | None = None, **kw):
        """A full read `after` seconds after the one before. Returns the replacement or None."""
        self.now += after
        given = response(content, path)
        before = copy.deepcopy(given)
        result = delta.process(self.state, {"file_path": path} if tool_input is None else tool_input, given, now=self.now, **kw)
        self.assertEqual(given, before, "the response passed in must not be modified")
        return result

    def assert_shape(self, result: dict, content: str):
        self.assertEqual(set(result), {"type", "file"})
        self.assertEqual(result["type"], "text")
        self.assertEqual(set(result["file"]), {"filePath", "content", "numLines", "startLine", "totalLines"})
        self.assertEqual(result["file"]["filePath"], PATH)
        self.assertEqual(result["file"]["startLine"], 1)
        self.assertEqual(result["file"]["numLines"], result["file"]["content"].count("\n") + 1)
        self.assertEqual(result["file"]["totalLines"], content.count("\n") + 1)


class FirstAndUnchangedTest(DeltaCase):
    def test_first_read_is_left_alone_and_stored(self):
        self.assertIsNone(self.read(source()))
        self.assertEqual(len(self.state.files), 1)
        self.assertEqual(self.state.total_chars, len(source()))

    def test_unchanged_file_becomes_a_note(self):
        self.read(source())
        result = self.read(source(), after=300)
        self.assert_shape(result, source())
        text = result["file"]["content"]
        self.assertEqual(text, "[CodeParsec: unchanged since read 5 min ago. Whole file: Read again with offset: 1.]")
        self.assertEqual(result["file"]["numLines"], 1)

    def test_time_ago_wording(self):
        for seconds, words in ((1, "1 s ago"), (42, "42 s ago"), (60, "1 min ago"), (119, "1 min ago"),
                               (120, "2 min ago"), (3600, "1 h ago"), (7300, "2 h ago")):
            self.setUp()
            self.read(source())
            result = self.read(source(), after=seconds, max_age_seconds=10000)
            self.assertIn(f"since read {words}.", result["file"]["content"])

    def test_unchanged_note_repeats_and_counts_from_the_last_read(self):
        self.read(source())
        self.read(source(), after=600)
        again = self.read(source(), after=120)
        self.assertIn("2 min ago", again["file"]["content"])

    def test_small_file_is_never_replaced(self):
        small = source(40)
        self.assertLess(len(small), 4000)
        self.assertIsNone(self.read(small))
        self.assertIsNone(self.read(small))
        self.assertIsNone(self.read(source(40, z3="anders")))
        self.assertIsNotNone(self.read(small + "x", min_chars=100))
        self.assertIsNone(self.read(source(), min_chars=10 ** 6))

    def test_old_read_counts_as_first_read(self):
        self.read(source())
        self.assertIsNone(self.read(source(), after=1801))
        self.assertIsNotNone(self.read(source(), after=1800))          # counted from the read just before
        self.assertIsNone(self.read(source(), after=11, max_age_seconds=10))
        self.assertIsNotNone(self.read(source(), after=10, max_age_seconds=10))

    def test_age_counts_from_the_last_full_delivery_not_from_the_last_note(self):
        self.read(source())
        self.assertIsNotNone(self.read(source(), after=1000))
        self.assertIsNone(self.read(source(), after=1000))             # 2000 s after the model got the content
        self.assertIsNotNone(self.read(source(), after=1000))

    def test_clock_going_backwards_returns_the_full_file(self):
        self.read(source())
        self.assertIsNone(self.read(source(), after=-500))

    def test_forget(self):
        self.read(source())
        delta.forget(self.state)
        self.assertEqual((len(self.state.files), self.state.total_chars), (0, 0))
        self.assertIsNone(self.read(source()))
        self.assertIsNotNone(self.read(source(z5="neu")))

    def test_default_clock(self):
        given = response(source())
        self.assertIsNone(delta.process(self.state, {"file_path": PATH}, given))
        self.assertIn("0 s ago", delta.process(self.state, {"file_path": PATH}, given)["file"]["content"])


class ChangedTest(DeltaCase):
    def test_small_change_becomes_a_diff_with_new_line_numbers(self):
        old = source()
        new_lines = old.split("\n")
        new_lines[9:9] = ["    // eingefügt A", "    // eingefügt B"]                # before old line 10
        new_lines[101] = "    var wert100 = Anders();"                              # old line 100 is new line 102
        new = "\n".join(new_lines)
        self.read(old)
        result = self.read(new, after=90)
        self.assert_shape(result, new)
        lines = result["file"]["content"].split("\n")
        self.assertEqual(lines[0], "[CodeParsec: diff since read 1 min ago, 2 hunks, +3 -1. Rest unchanged. "
                                   "@@ + lines = current file (203 lines). Whole file: Read again with offset: 1.]")
        self.assertEqual(lines[1], "@@ -7,6 +7,8 @@")
        self.assertEqual(lines[2:10], [" " + l for l in old.split("\n")[6:9]] + ["+    // eingefügt A", "+    // eingefügt B"]
                         + [" " + l for l in old.split("\n")[9:12]])
        self.assertEqual(lines[10], "@@ -97,7 +99,7 @@")
        self.assertIn("-" + old.split("\n")[99], lines)
        self.assertIn("+    var wert100 = Anders();", lines)
        self.assertEqual(new.split("\n")[101], "    var wert100 = Anders();")       # +99 plus three context lines
        self.assertEqual(apply_diff(old, result["file"]["content"]), new)
        self.assertLess(len(result["file"]["content"]), 0.4 * len(new))

    def test_new_content_is_the_base_for_the_next_read(self):
        first, second, third = source(), source(z50="zweiter Stand"), source(z50="zweiter Stand", z150="dritter Stand")
        self.read(first)
        self.read(second)
        result = self.read(third)
        text = result["file"]["content"]
        self.assertIn("+dritter Stand", text.split("\n"))
        self.assertNotIn("zweiter Stand", text)
        self.assertEqual(apply_diff(second, text), third)
        note = self.read(third)["file"]["content"]
        self.assertIn("unchanged since read", note)
        self.assertIn("Earlier diffs apply", note)

    def test_forty_percent_rule_on_both_sides(self):
        old = source(300)
        self.assertIsNotNone(self.changed(old, 30))
        self.assertIsNone(self.changed(old, 60))
        # Close to the limit: one changed line more decides.
        sizes = {n: self.replacement_size(old, n) for n in range(30, 61)}
        below = max(n for n, size in sizes.items() if size is not None)
        self.assertTrue(all(sizes[n] is not None for n in range(30, below + 1)))
        self.assertTrue(all(sizes[n] is None for n in range(below + 1, 61)))
        limit = 0.4 * len(self.changed_content(old, below))
        self.assertLess(sizes[below], limit)
        self.assertGreater(sizes[below] + 2 * 110, limit - 150)      # the next change would have crossed it

    def changed_content(self, old: str, count: int) -> str:
        lines = old.split("\n")
        for i in range(count):
            lines[i] = f"    var geaendert{i} = Neu({i});  // geändert und etwa gleich lang"
        return "\n".join(lines)

    def changed(self, old: str, count: int):
        self.setUp()
        self.read(old)
        return self.read(self.changed_content(old, count))

    def replacement_size(self, old: str, count: int) -> int | None:
        result = self.changed(old, count)
        return None if result is None else len(result["file"]["content"])

    def test_too_large_a_change_returns_the_full_file_and_stores_it(self):
        old, new = source(), source(200).replace("wert", "zahl")
        self.read(old)
        self.assertIsNone(self.read(new))
        note = self.read(new)
        self.assertIn("unchanged since read", note["file"]["content"])   # the new content was stored
        self.assertNotIn("seither gezeigten Änderungen", note["file"]["content"])

    def test_much_shorter_or_longer_file_returns_the_full_file(self):
        self.read(source(400))
        self.assertIsNone(self.read(source(200)))
        self.assertIsNone(self.read(source(400)))
        self.assertIsNotNone(self.read(source(400)))

    def test_only_two_diffs_in_a_row(self):
        self.read(source())
        self.assertIsNotNone(self.read(source(z1="a")))
        self.assertIsNotNone(self.read(source(z1="a", z2="b")))
        self.assertIsNone(self.read(source(z1="a", z2="b", z3="c")))           # third change: in full again
        self.assertIsNotNone(self.read(source(z1="a", z2="b", z3="c", z4="d")))
        self.state.max_deltas_in_row = 0
        self.assertIsNone(self.read(source(z9="nie ein Diff")))
        self.assertIsNotNone(self.read(source(z9="nie ein Diff")))             # the note for an unchanged file stays

    def test_trailing_newline_and_windows_line_ends(self):
        old = source()
        self.read(old)
        result = self.read(old.rstrip("\n"))
        self.assertEqual(apply_diff(old, result["file"]["content"]), old.rstrip("\n"))
        self.setUp()
        windows = old.replace("\n", "\r\n")
        self.read(windows)
        changed = windows.replace("wert77 ", "wert77b ")
        result = self.read(changed)
        self.assertEqual(apply_diff(windows, result["file"]["content"]), changed)
        self.assertIsNone(self.read(old))                                      # every line end changed

    def test_own_write_is_mentioned_in_the_diff(self):
        self.read(source())
        delta.note_write(self.state, PATH.upper() if delta.os.name == "nt" else PATH)
        result = self.read(source(z20="vom Modell geändert"))
        self.assertIn("+1 -1, incl. your edits.", result["file"]["content"])
        again = self.read(source(z20="vom Modell geändert", z21="von außen"))
        self.assertNotIn("eigenen Änderungen", again["file"]["content"])

    def test_own_write_without_a_visible_change_returns_the_full_file(self):
        self.read(source())
        delta.note_write(self.state, PATH)
        self.assertIsNone(self.read(source()))
        self.assertIsNotNone(self.read(source()))

    def test_note_write_for_unknown_or_odd_paths_does_nothing(self):
        delta.note_write(self.state, "C:\\nie\\gelesen.cs")
        delta.note_write(self.state, "")
        delta.note_write(self.state, None)
        self.assertEqual(len(self.state.files), 0)

    def test_every_differing_line_is_in_the_diff(self):
        """Property: whatever changes, the returned diff turns the old content into exactly the new one."""
        rng = random.Random(20261209)
        replaced = 0
        for round_no in range(300):
            self.setUp()
            self.state.max_deltas_in_row = 10 ** 6
            count = rng.randint(90, 400)
            pool = [f"zeile {rng.randint(0, 60)}" + " x" * rng.randint(0, 30) for _ in range(40)] + ["", "}", "{", "\t", " "]
            old_lines = [rng.choice(pool) if rng.random() < 0.3 else f"einmalig {i} " + "y" * rng.randint(20, 60) for i in range(count)]
            old = "\n".join(old_lines) + rng.choice(["", "\n", "\n\n"])
            self.read(old, min_chars=1)
            current = old
            for _ in range(3):
                lines = current.split("\n")
                for _ in range(rng.randint(1, 6)):
                    at = rng.randrange(len(lines) + 1)
                    kind = rng.choice("idrmd")
                    if kind == "i":
                        lines[at:at] = [rng.choice(pool + ["neu " + "n" * rng.randint(0, 50)]) for _ in range(rng.randint(1, 4))]
                    elif kind == "d" and len(lines) > 5:
                        del lines[at:at + rng.randint(1, 4)]
                    elif kind == "r" and at < len(lines):
                        lines[at] = rng.choice([lines[at] + " ", lines[at].upper(), "ersetzt", lines[at][1:], "@@ -1 +1 @@", "-- x", "++ y"])
                    elif kind == "m" and len(lines) > 10:
                        block = lines[at:at + 3]
                        del lines[at:at + 3]
                        to = rng.randrange(len(lines) + 1)
                        lines[to:to] = block
                new = "\n".join(lines)
                result = self.read(new, min_chars=1)
                if result is not None and new != current:
                    replaced += 1
                    text = result["file"]["content"]
                    self.assertEqual(apply_diff(current, text), new, f"round {round_no}")
                    self.assertLess(len(text), 0.4 * len(new))
                    shown = set(text.split("\n")[1:])
                    old_set, new_set = set(current.split("\n")), set(new.split("\n"))
                    for line in new_set - old_set:
                        self.assertIn("+" + line, shown)
                    for line in old_set - new_set:
                        self.assertIn("-" + line, shown)
                    self.assertEqual(result["file"]["numLines"], text.count("\n") + 1)
                current = new
        self.assertGreater(replaced, 300)


class PartialAndOtherTest(DeltaCase):
    def test_partial_reads_are_ignored_and_leave_the_stored_content(self):
        old = source()
        self.read(old)
        stored = copy.deepcopy(self.state.files)
        part = "\n".join(old.split("\n")[49:80])
        self.now += 10
        for given, tool_input in ((response(part, start=50, lines=31, total=201), {"file_path": PATH, "offset": 50, "limit": 31}),
                                  (response(part, start=1, lines=31, total=201), {"file_path": PATH, "limit": 31}),
                                  (response(part, start=1, lines=31, total=201), {"file_path": PATH}),       # cut by the tool itself
                                  (response(part, start=171, lines=31, total=201), {"file_path": PATH, "offset": 171})):
            self.assertIsNone(delta.process(self.state, tool_input, given, now=self.now))
        self.assertEqual(self.state.files, stored)
        result = self.read(source(z60="geändert"))
        self.assertEqual(apply_diff(old, result["file"]["content"]), source(z60="geändert"))
        self.assertIn("1 min ago", result["file"]["content"])                   # counted from the full read

    def test_partial_read_of_an_unknown_file_stores_nothing(self):
        part = "\n".join(source().split("\n")[:100])
        self.assertIsNone(delta.process(self.state, {"file_path": PATH, "limit": 100}, response(part, lines=100, total=201), now=1.0))
        self.assertEqual(len(self.state.files), 0)

    def test_forced_full_read_is_never_replaced_and_becomes_the_base(self):
        old, new = source(), source(z10="geändert")
        self.read(old)
        for tool_input in ({"file_path": PATH, "offset": 1}, {"file_path": PATH, "limit": 5000}, {"file_path": PATH, "offset": 1, "limit": 5000}):
            self.assertIsNone(self.read(old, tool_input=tool_input))
        self.assertIsNone(self.read(new, tool_input={"file_path": PATH, "offset": 1}))
        note = self.read(new)
        self.assertIn("unchanged since read 1 min ago", note["file"]["content"])
        self.assertIsNotNone(self.read(new, tool_input={"file_path": PATH, "offset": None, "limit": None}))

    def test_other_response_types_and_broken_shapes_are_ignored(self):
        text = source()
        good = response(text)
        delta.process(self.state, {"file_path": PATH}, good, now=1.0)
        stored = copy.deepcopy(self.state.files)
        broken = [
            {"type": "image", "file": {"base64": "AAAA", "type": "image/png", "originalSize": 4}},
            {"type": "pdf", "file": {"filePath": PATH, "base64": "AAAA", "originalSize": 4}},
            {"type": "notebook", "file": {"filePath": PATH, "cells": []}},
            {"type": "text"}, {"type": "text", "file": None}, {"file": good["file"]},
            {"type": "text", "file": {**good["file"], "content": None}},
            {"type": "text", "file": {**good["file"], "content": b"bytes"}},
            {"type": "text", "file": {**good["file"], "numLines": "201"}},
            {"type": "text", "file": {**good["file"], "startLine": True, "numLines": True, "totalLines": True}},
            {"type": "text", "file": {k: v for k, v in good["file"].items() if k != "totalLines"}},
            {"type": "text", "file": {**good["file"], "filePath": 7}},
            None, "text", [good], 5,
        ]
        for item in broken:
            self.assertIsNone(delta.process(self.state, {"file_path": PATH}, item, now=2.0), item)
            self.assertIsNone(delta.process(self.state, {}, item, now=2.0), item)
        self.assertEqual(self.state.files, stored)
        self.assertIsNotNone(delta.process(self.state, None, good, now=3.0))    # odd input, sound response

    def test_path_comes_from_the_input_when_the_response_has_none(self):
        given = response(source())
        del given["file"]["filePath"]
        self.assertIsNone(delta.process(self.state, {"file_path": PATH}, given, now=1.0))
        result = delta.process(self.state, {"file_path": PATH}, given, now=2.0)
        self.assertNotIn("filePath", result["file"])
        self.assertIsNone(delta.process(self.state, {}, given, now=3.0))

    def test_files_are_kept_apart(self):
        self.read(source(), "C:\\Projekt\\a.cs")
        self.assertIsNone(self.read(source(), "C:\\Projekt\\b.cs"))
        self.assertIsNotNone(self.read(source(), "C:\\Projekt\\a.cs"))

    def test_path_normalisation(self):
        self.assertEqual(delta._key("C:\\Projekt\\src\\..\\src\\.\\A.cs", windows=True), delta._key("c:/projekt/SRC/a.CS", windows=True))
        self.assertEqual(delta._key("C:/Projekt//src/A.cs", windows=True), "c:\\projekt\\src\\a.cs")
        self.assertNotEqual(delta._key("C:\\Projekt\\a.cs", windows=True), delta._key("C:\\Projekt\\b.cs", windows=True))
        self.assertEqual(delta._key("/home/x/./src/../src/A.cs", windows=False), "/home/x/src/A.cs")
        self.assertNotEqual(delta._key("/home/x/A.cs", windows=False), delta._key("/home/x/a.cs", windows=False))

    @unittest.skipUnless(delta.os.name == "nt", "Windows paths")
    def test_same_file_under_another_spelling_on_windows(self):
        self.read(source(), "C:\\Projekt\\src\\Spieler.cs")
        result = self.read(source(), "c:/projekt/SRC/../src/spieler.cs")
        self.assertIn("unchanged since read", result["file"]["content"])
        self.assertEqual(result["file"]["filePath"], "c:/projekt/SRC/../src/spieler.cs")
        self.assertEqual(len(self.state.files), 1)


class MemoryBoundTest(DeltaCase):
    def test_at_most_max_files_and_the_least_recently_read_goes(self):
        self.state.max_files = 3
        for name in "abc":
            self.read(source(), f"C:\\p\\{name}.cs")
        self.assertIsNotNone(self.read(source(), "C:\\p\\a.cs"))                # a is now the most recent
        self.read(source(), "C:\\p\\d.cs")                                      # drops b
        self.assertEqual(len(self.state.files), 3)
        self.assertIsNone(self.read(source(), "C:\\p\\b.cs"))                   # first read again, drops c
        self.assertIsNotNone(self.read(source(), "C:\\p\\a.cs"))
        self.assertIsNone(self.read(source(), "C:\\p\\c.cs"))
        self.assertEqual(len(self.state.files), 3)

    def test_character_bound(self):
        size = len(source())
        self.state.max_total_chars = int(size * 2.5)
        for name in "abc":
            self.read(source(), f"C:\\p\\{name}.cs")
        self.assertEqual(len(self.state.files), 2)
        self.assertEqual(self.state.total_chars, 2 * size)
        self.assertIsNone(self.read(source(), "C:\\p\\a.cs"))
        self.assertIsNotNone(self.read(source(), "C:\\p\\c.cs"))

    def test_total_follows_changes(self):
        self.read(source())
        result = self.read(source(z5="kurz"))
        self.assertIsNotNone(result)
        self.assertEqual(self.state.total_chars, len(source(z5="kurz")))
        self.read(source(40))
        self.assertEqual(self.state.total_chars, len(source(40)))

    def test_file_larger_than_the_bound_is_never_replaced(self):
        self.state.max_total_chars = 5000
        self.read(source(40), "C:\\p\\klein.cs")
        self.assertIsNone(self.read(source()))
        self.assertIsNone(self.read(source()))
        self.assertEqual(list(self.state.files), [delta._key("C:\\p\\klein.cs")])


if __name__ == "__main__":
    unittest.main()
