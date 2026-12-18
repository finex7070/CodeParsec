"""Tests for the memory module."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "lib"))

from codeparsec.core import store as memory_store  # noqa: E402
from codeparsec.engine import memory  # noqa: E402
from codeparsec.engine.memory import automemory, commands, digest, entries, rank, recall, text  # noqa: E402

class Clock:
    """One clock for the store (datetime) and the memory context (seconds); the test moves it by hand."""

    def __init__(self):
        self.t = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)

    def stamp(self):
        self.t += timedelta(milliseconds=10)
        return self.t

    def __call__(self):
        return self.t.timestamp()

    def advance(self, **delta):
        self.t += timedelta(**delta)


class MemoryCase(unittest.TestCase):
    """A fresh database, a project folder and a context for every test."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self._old_home = os.environ.get("CODEPARSEC_HOME")
        os.environ["CODEPARSEC_HOME"] = str(self.tmp / "home")
        (self.tmp / "home").mkdir()
        self.clock = Clock()
        self.store = memory_store.MemoryStore(self.tmp / "home" / "memory.sqlite3", now=self.clock.stamp)
        self.root = self.tmp / "proj"
        (self.root / "src").mkdir(parents=True)
        self.ctx = self.context()
        self.nowhere = memory.Context(self.store, "", "", None, str(self.tmp), "sess-0", "jan", now=self.clock)

    def tearDown(self):
        self.store.close()
        if self._old_home is None:
            os.environ.pop("CODEPARSEC_HOME", None)
        else:
            os.environ["CODEPARSEC_HOME"] = self._old_home
        self._tmp.cleanup()

    def context(self, project="p1", name="Demo", root=None, session="sess-1"):
        root = self.root if root is None else root
        return memory.Context(self.store, project, name, root, str(root), session, "jan", now=self.clock)

    def run_(self, *args, ctx=None):
        return memory.run(ctx or self.ctx, list(args))

    def ok(self, *args, ctx=None):
        code, out = self.run_(*args, ctx=ctx)
        self.assertEqual(code, 0, out)
        return out

    def add(self, text_, *flags, ctx=None):
        """Add one entry and return its full id."""
        out = self.ok("add", *flags, text_, ctx=ctx)
        short = re.search(r"saved: (\w+)", out).group(1)
        return entries.snapshot(ctx or self.ctx).resolve(short).id

    def entry(self, entry_id, ctx=None):
        return entries.snapshot(ctx or self.ctx).entries[entry_id]

    def short(self, entry_id, ctx=None):
        return entries.snapshot(ctx or self.ctx).short_id(entry_id)

    def write(self, rel, content):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8"))
        return path


class AddTest(MemoryCase):
    def test_batch_add_creates_one_entry_per_text(self):
        out = self.ok("add", "--type", "konvention", "Zeilenenden immer als LF.", "Tests laufen mit unittest.",
                      "Commits auf Deutsch.")
        lines = out.splitlines()
        self.assertEqual(len(lines), 3)
        self.assertTrue(all(line.startswith("saved: ") for line in lines), out)
        nodes = self.store.find_nodes("Memory", project_id="p1")
        self.assertEqual(len(nodes), 3)
        for node in nodes:
            self.assertEqual(node["kind"], "convention")
            self.assertEqual(node["author"], "jan")
            self.assertEqual(node["origin_session"], "sess-1")
            self.assertEqual(node["origin_project"], "p1")
            self.assertEqual(node["visibility"], "private")
            self.assertEqual(node["confidence"], "EXTRACTED")
            self.assertEqual(node["valid_from_commit"], "")

    def test_default_type_and_type_words(self):
        self.assertEqual(self.entry(self.add("Eine Sache ohne Typ.")).kind, "insight")
        for word, kind in (("entscheidung", "decision"), ("decision", "decision"), ("bug", "bugfix"),
                           ("offen", "open"), ("Konzept", "concept"), ("convention", "convention")):
            self.assertEqual(self.entry(self.add(f"Text für {word}", "--type", word)).kind, kind)
        code, out = self.run_("add", "--type", "quatsch", "x")
        self.assertEqual(code, 2)
        self.assertIn("Unknown type", out)

    def test_title_and_tags(self):
        eid = self.add("Der lange Text dazu.", "--title", "Kurz gesagt", "--tag", "build", "--tag", "ci")
        node = self.entry(eid).node
        self.assertEqual(node["title"], "Kurz gesagt")
        self.assertEqual(node["tags"], ["build", "ci"])
        self.assertEqual(self.run_("add", "--title", "x", "a", "b")[0], 2)
        self.assertEqual(self.run_("add", "--tag", "auto-memory:x", "a")[0], 2)

    def test_empty_and_too_long_texts_are_refused(self):
        code, out = self.run_("add", "   ", "x" * 2001)
        self.assertEqual(code, 1)
        self.assertIn("empty text", out)
        self.assertIn("shorten", out)
        self.assertEqual(self.store.find_nodes("Memory"), [])
        code, out = self.run_("add", "", "Das hier geht.")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.store.find_nodes("Memory")), 1)
        self.assertEqual(self.run_("add")[0], 2)

    def test_duplicates_are_detected_per_scope(self):
        first = self.add("Zeilenenden immer als LF.")
        out = self.ok("add", "zeilenenden   IMMER als LF", "Etwas Neues.")
        self.assertIn(f"already exists: {self.short(first)}", out)
        self.assertIn("saved: ", out)
        self.assertEqual(len(self.store.find_nodes("Memory")), 2)
        self.add("Zeilenenden immer als LF.", "--global")            # another scope: not a duplicate
        self.assertEqual(len(self.store.find_nodes("Memory", project_id="")), 1)
        out = self.ok("add", "Doppelt im selben Aufruf", "doppelt im selben aufruf!")
        self.assertEqual(out.count("saved: "), 1)
        self.assertIn("already exists", out)

    def test_global_flag_and_origin_project(self):
        eid = self.add("Ich bevorzuge kurze Antworten.", "--global")
        node = self.entry(eid).node
        self.assertEqual(node["project_id"], "")
        self.assertEqual(node["origin_project"], "p1")

    def test_without_project_everything_is_global_and_says_so(self):
        out = self.ok("add", "Gilt überall.", ctx=self.nowhere)
        self.assertIn("No project: saved globally", out)
        self.assertIn("global", out)
        node = self.store.find_nodes("Memory")[0]
        self.assertEqual((node["project_id"], node["origin_project"]), ("", ""))
        code, out = self.run_("add", "--anchor", "x.py", "Mit Anker.", ctx=self.nowhere)
        self.assertEqual(code, 1)
        self.assertIn("Anchors need a project", out)
        code, out = self.run_("search", "--project", "überall", ctx=self.nowhere)
        self.assertEqual(code, 1)
        self.assertIn("no project", out)
        self.assertIn("Gilt überall", self.ok("search", "überall", ctx=self.nowhere))

    def test_secret_is_redacted_and_reported(self):
        out = self.ok("add", "Der Deploy nutzt api_key=abcd1234efgh5678 für den Staging-Server.")
        self.assertIn("secret in the text was masked", out)
        stored = self.store.find_nodes("Memory")[0]["text"]
        self.assertNotIn("abcd1234efgh5678", stored)
        self.assertIn("<redacted>", stored)
        self.assertNotIn("masked", self.ok("add", "Ganz harmlos."))

    @unittest.skipUnless(shutil.which("git"), "git fehlt")
    def test_valid_from_commit_is_head(self):
        def git(*args):
            return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                                   "-c", "commit.gpgsign=false", *args], cwd=self.root, check=True,
                                  capture_output=True, text=True).stdout.strip()
        git("init", "-q")
        self.write("a.txt", "a\n")
        git("add", "a.txt")
        git("commit", "-q", "-m", "erster")
        head = git("rev-parse", "HEAD")
        eid = self.add("Mit Commit.")
        self.assertEqual(self.entry(eid).node["valid_from_commit"], head)
        self.assertIn(f"Valid from commit: {head[:12]}", self.ok("get", eid))

    def test_usage_errors(self):
        self.assertEqual(self.run_()[0], 2)
        self.assertEqual(self.run_("help"), (0, memory.USAGE))
        code, out = self.run_("frobnicate")
        self.assertEqual(code, 2)
        self.assertIn("Unknown command", out)
        code, out = self.run_("add", "--bogus", "x")
        self.assertEqual(code, 2)
        self.assertIn("--bogus", out)
        self.assertIn("codeparsec memory add", out)
        self.assertEqual(self.run_("search", "--limit", "viele", "x")[0], 2)
        self.assertEqual(self.run_("search", "--global", "--project", "x")[0], 2)
        self.assertEqual(self.run_("add", "--type")[0], 2)
        for name in ("add", "search", "get", "neighbors", "forget", "update", "link", "promote", "list", "anchors"):
            self.assertIn(f"codeparsec memory {name}", memory.USAGE)


class IdTest(MemoryCase):
    def plant(self, *ids):
        for one in ids:
            self.store.upsert_node("Memory", one, {"project_id": "p1", "text": f"Eintrag {one}"})

    def test_unique_prefix_is_shown_and_accepted(self):
        self.plant("abcdef1111", "abcdef2222", "ffff000011")
        snap = entries.snapshot(self.ctx)
        self.assertEqual(snap.short_id("abcdef1111"), "abcdef1")
        self.assertEqual(snap.short_id("ffff000011"), "ffff00")
        self.assertIn("Eintrag ffff000011", self.ok("get", "ffff"))
        self.assertIn("Eintrag abcdef2222", self.ok("get", "ABCDEF2"))
        self.assertIn("Eintrag abcdef1111", self.ok("get", "abcdef1111"))

    def test_ambiguous_short_and_unknown_prefixes(self):
        self.plant("abcdef1111", "abcdef2222")
        code, out = self.run_("get", "abcdef")
        self.assertEqual(code, 1)
        self.assertIn("ambiguous", out)
        self.assertIn("abcdef1", out)
        self.assertIn("abcdef2", out)
        code, out = self.run_("get", "abc")
        self.assertEqual(code, 1)
        self.assertIn("too short", out)
        code, out = self.run_("get", "012345")
        self.assertEqual(code, 1)
        self.assertIn("no entry", out)

    def test_one_bad_id_does_not_stop_the_others(self):
        self.plant("abcdef1111")
        code, out = self.run_("get", "nichtda", "abcdef1")
        self.assertEqual(code, 0)
        self.assertIn("no entry", out)
        self.assertIn("Eintrag abcdef1111", out)

    def test_entries_of_other_projects_are_out_of_reach(self):
        self.store.upsert_node("Memory", "0123456789", {"project_id": "p2", "text": "fremd"})
        self.assertEqual(self.run_("get", "0123456789")[0], 1)
        self.assertIn("no hits", self.ok("search", "fremd"))


class AnchorTest(MemoryCase):
    def test_anchor_creates_file_node_edge_and_symbol_tag(self):
        self.write("src/player.py", "class Player:\n    pass\n")
        eid = self.add("Der Player darf nie direkt instanziiert werden.", "--anchor", "src/player.py::Player",
                       "--anchor", "src/player.py")
        fid = memory_store.file_id("p1", "src/player.py")
        node = self.store.get_node("CodeFile", fid)
        self.assertEqual((node["project_id"], node["path"]), ("p1", "src/player.py"))
        edge = self.store.get_edge("anchored_at", ("Memory", eid), ("CodeFile", fid))
        self.assertEqual(edge["anchor_hash"], entries.content_hash(self.root / "src/player.py"))
        self.assertEqual(len(edge["anchor_hash"]), 64)
        self.assertIn("anchor-symbol:src/player.py::Player", self.entry(eid).tags)
        out = self.ok("get", eid)
        self.assertIn("Anchors: src/player.py::Player", out)
        self.assertNotIn("anchor-symbol", out.replace("Anchors: src/player.py::Player", ""))
        self.assertNotIn("stale", out)

    def test_existing_file_node_is_reused_and_paths_resolve(self):
        self.write("src/a.py", "a = 1\n")
        fid = memory_store.file_id("p1", "src/a.py")
        self.store.upsert_node("CodeFile", fid, {"project_id": "p1", "path": "src/a.py", "language": "python"})
        inner = memory.Context(self.store, "p1", "Demo", self.root, str(self.root / "src"), "s", "jan", now=self.clock)
        self.add("Relativ zum Arbeitsverzeichnis.", "--anchor", "a.py", ctx=inner)
        self.add("Absolut angegeben.", "--anchor", str(self.root / "src" / "a.py"))
        self.assertEqual(len(self.store.find_nodes("CodeFile")), 1)
        self.assertEqual(self.store.get_node("CodeFile", fid)["language"], "python")
        self.assertEqual(len(self.store.find_edges("anchored_at")), 2)

    def test_bad_anchors_store_nothing(self):
        code, out = self.run_("add", "--anchor", "gibt/es/nicht.py", "Text")
        self.assertEqual(code, 1)
        self.assertIn("Nothing saved", out)
        outside = self.tmp / "draussen.txt"
        outside.write_text("x", encoding="utf-8")
        code, out = self.run_("add", "--anchor", str(outside), "Text")
        self.assertEqual(code, 1)
        self.assertIn("not inside the project", out)
        self.assertEqual(self.store.find_nodes("Memory"), [])

    def test_stale_after_the_file_changes_or_goes(self):
        path = self.write("src/a.py", "a = 1\n")
        eid = self.add("Die Konstante a steuert den Start.", "--anchor", "src/a.py")
        self.assertNotIn("stale", self.ok("search", "Konstante"))
        self.assertIn("No possibly stale", self.ok("list", "--stale"))
        before = self.store.clock
        path.write_bytes(b"a = 1\r\n")                               # only the line ending: not a change
        self.assertNotIn("stale", self.ok("search", "Konstante"))
        path.write_bytes(b"a = 2\n")
        out = self.ok("search", "Konstante")
        self.assertIn("possibly stale", out)
        self.assertIn("[a.py]", out)
        self.assertIn(self.short(eid), self.ok("list", "--stale"))
        self.assertEqual(self.store.clock, before)                   # staleness is computed, never written
        out = self.ok("get", eid)
        self.assertIn("Possibly stale: src/a.py changed", out)
        self.assertIn("src/a.py (stale?)", out)
        path.unlink()
        self.assertIn("src/a.py missing", self.ok("get", eid))

    def test_anchors_command_lists_live_entries_per_file(self):
        self.write("src/a.py", "a = 1\n")
        self.write("src/b.py", "b = 1\n")
        one = self.add("Erster an a.", "--anchor", "src/a.py::start")
        two = self.add("Zweiter an a und b.", "--anchor", "src/a.py", "--anchor", "src/b.py")
        gone = self.add("Vergessener an a.", "--anchor", "src/a.py")
        self.ok("forget", gone)
        out = self.ok("anchors", "src/a.py", "src/b.py", "src/leer.py")
        block_a, block_b, block_c = out.split("\n\n")
        self.assertIn("src/a.py: 2 entries", block_a)
        self.assertIn(self.short(one), block_a)
        self.assertIn("symbol: start", block_a)
        self.assertIn(self.short(two), block_a)
        self.assertNotIn(self.short(gone), block_a)
        self.assertIn("src/b.py: 1 entry", block_b)
        self.assertIn("no entries", block_c)
        snap = entries.snapshot(self.ctx)
        self.assertEqual({e.id for e in commands.entries_at(self.ctx, snap, "src/a.py")}, {one, two})
        self.assertEqual(self.run_("anchors", str(self.tmp / "x.py"))[0], 1)
        self.assertEqual(self.run_("anchors")[0], 2)

    def test_symbol_anchor_from_an_older_database_is_still_shown(self):
        self.write("src/net/client.py", "class RetryPolicy: pass\n")
        eid = self.add("Wiederholungen regelt die RetryPolicy.")
        sid = memory_store.symbol_id("p1", "src/net/client.py", "RetryPolicy")
        self.store.upsert_node("CodeSymbol", sid, {"project_id": "p1", "path": "src/net/client.py", "name": "RetryPolicy",
                                                   "qualified_name": "RetryPolicy"})
        self.store.upsert_edge("anchored_at", ("Memory", eid), ("CodeSymbol", sid),
                               {"anchor_hash": entries.content_hash(self.root / "src/net/client.py")})
        entries.invalidate(self.store)
        self.assertEqual(self.entry(eid).anchor_labels(), ["src/net/client.py::RetryPolicy"])
        out = self.ok("get", eid)
        self.assertIn("Anchors: src/net/client.py::RetryPolicy", out)
        self.assertNotIn("stale", out)
        self.assertIn(self.short(eid), self.ok("anchors", "src/net/client.py"))

    def test_global_entry_can_be_anchored_in_the_project(self):
        self.write("src/a.py", "a = 1\n")
        eid = self.add("Global, aber hier entstanden.", "--global", "--anchor", "src/a.py")
        self.assertIn(self.short(eid), self.ok("anchors", "src/a.py"))
        other = self.context("p2", "Anderes", self.tmp / "other")
        (self.tmp / "other").mkdir()
        out = self.ok("get", eid, ctx=other)                         # another project cannot check the file
        self.assertIn("Anchors: src/a.py", out)
        self.assertNotIn("stale", out)


class ReadTest(MemoryCase):
    def test_get_shows_metadata_and_counts_uses(self):
        eid = self.add("Zeilenenden immer als LF.", "--type", "konvention", "--tag", "git")
        self.clock.advance(days=3)
        out = self.ok("get", eid)
        self.assertIn("convention", out)
        self.assertIn("project Demo", out)
        self.assertIn("by jan", out)
        self.assertIn("3 days ago", out)
        self.assertIn("Zeilenenden immer als LF.", out)
        self.assertIn("Tags: git", out)
        self.assertIn("Session: sess-1", out)
        self.assertIn("Uses: 1", out)
        self.ok("get", eid, eid)                                     # twice in one call is one use
        node = self.store.get_node("Memory", eid)
        self.assertEqual(node["uses"], 2)
        self.assertAlmostEqual(text.parse_stamp(node["last_used"]), self.clock(), delta=1)
        self.ok("search", "Zeilenenden")
        self.assertEqual(self.store.get_node("Memory", eid)["uses"], 2)   # searching is not a use

    def test_get_global_names_the_origin(self):
        eid = self.add("Kurze Antworten bevorzugt.", "--global")
        self.assertIn("global (from Demo)", self.ok("get", eid))

    def test_search_lists_project_hits_first_and_answers_each_query(self):
        g = self.add("Kamera folgt dem Spieler weich.", "--global")
        p = self.add("Kamera ruckelt bei niedriger Framerate.", "--type", "bug")
        self.add("Speicherstände liegen als JSON vor.")
        out = self.ok("search", "Kamera", "Speicherstände JSON", "Raumschiff")
        first, second, third = out.split("\n\n")[:3]
        self.assertIn('"Kamera": 2 hits', first)
        self.assertLess(first.index(self.short(p)), first.index(self.short(g)))
        self.assertIn("bugfix, project, today", first)
        self.assertIn("global", first)
        self.assertIn('"Speicherstände JSON": 1 hit', second)
        self.assertIn('"Raumschiff": no hits', third)
        self.assertIn("stop words", self.ok("search", "und oder der"))

    def test_search_filters_limit_and_budget(self):
        for i in range(12):
            self.add(f"Kamera Variante {i} im Projekt.")
        for i in range(6):
            self.add(f"Kamera Fassung {i} global.", "--global", "--type", "konzept")
        out = self.ok("search", "Kamera", "--limit", "6")
        lines = [line for line in out.splitlines() if "Kamera" in line and not line.startswith("==")]
        self.assertEqual(len(lines), 6)
        self.assertEqual(sum(", global," in line for line in lines), 2)        # about 2:1
        self.assertIn("6 of 18 hits", out)
        self.assertIn("12 more", out)
        self.assertNotIn(", project,", self.ok("search", "Kamera", "--global"))
        self.assertNotIn(", global,", self.ok("search", "Kamera", "--project"))
        self.assertIn("6 hits", self.ok("search", "Kamera", "--type", "konzept"))
        out = self.ok("search", "Kamera", "--limit", "18", "--budget", "100")
        self.assertLessEqual(len(out), 100 * 4 + 200)
        self.assertIn("--budget", out)

    def test_search_matches_identifier_parts_and_inflection(self):
        a = self.add("Der PlayerController liest die Eingabe in Update.")
        b = self.add("save_game_state schreibt asynchron.")
        self.assertIn(self.short(a), self.ok("search", "controller"))
        self.assertIn(self.short(a), self.ok("search", "PlayerController"))
        self.assertIn(self.short(b), self.ok("search", "SaveGame"))
        self.assertIn(self.short(a), self.ok("search", "Eingaben"))

    def test_view_follows_writes_made_elsewhere(self):
        self.ok("list")
        self.store.upsert_node("Memory", "feedfeed01", {"project_id": "p1", "text": "Vom Sync geschrieben."})
        self.assertIn("feedfe", self.ok("search", "Sync"))

    def test_view_is_reused_until_invalidated_or_too_old(self):
        self.add("Eins.")
        snap = entries.snapshot(self.ctx)
        self.ok("get", snap.short_id(next(iter(snap.entries))))      # our own writes keep the view
        self.assertIs(entries.snapshot(self.ctx), snap)
        entries.invalidate(self.store)
        fresh = entries.snapshot(self.ctx)
        self.assertIsNot(fresh, snap)
        fresh.loaded -= entries.SNAPSHOT_MAX_SECONDS + 1
        self.assertIsNot(entries.snapshot(self.ctx), fresh)

    def test_list_orders_by_importance_and_filters(self):
        self.assertEqual(self.ok("list"), "No entries.")
        concept = self.add("Ein Konzept.", "--type", "konzept")
        rule = self.add("Eine Regel.", "--type", "konvention")
        self.add("Global.", "--global")
        out = self.ok("list")
        self.assertIn("3 entries (project Demo: 2, global: 1)", out)
        self.assertLess(out.index(self.short(rule)), out.index(self.short(concept)))
        self.assertIn("1 entry", self.ok("list", "--global"))
        self.assertIn(self.short(rule), self.ok("list", "--type", "konvention"))
        self.assertNotIn(self.short(concept), self.ok("list", "--type", "konvention"))
        self.assertIn("2 more", self.ok("list", "--limit", "1"))
        self.assertEqual(self.run_("list", "zuviel")[0], 2)


class ChangeTest(MemoryCase):
    def test_update_creates_a_new_version_and_hides_the_old(self):
        self.write("src/a.py", "a = 1\n")
        old = self.add("Der Timeout beträgt 30 Sekunden.", "--type", "entscheidung", "--tag", "netz",
                       "--anchor", "src/a.py::TIMEOUT")
        self.write("src/a.py", "a = 2\n")
        self.clock.advance(days=1)
        out = self.ok("update", self.short(old), "Der Timeout beträgt 60 Sekunden.")
        new = entries.snapshot(self.ctx).resolve(re.search(r"updated: (\w+)", out).group(1)).id
        self.assertNotEqual(new, old)
        self.assertIsNotNone(self.store.get_edge("replaces", ("Memory", new), ("Memory", old)))
        node = self.entry(new).node
        self.assertEqual((node["kind"], node["project_id"]), ("decision", "p1"))
        self.assertIn("netz", node["tags"])
        self.assertIn("anchor-symbol:src/a.py::TIMEOUT", node["tags"])
        found = self.ok("search", "Timeout")
        self.assertIn(self.short(new), found)
        self.assertNotIn(self.short(old), found)
        self.assertNotIn("stale", found)                          # re-anchored at the current content
        self.assertNotIn(self.short(old), self.ok("list"))
        self.assertNotIn("30 Sekunden", memory.start_digest(self.ctx))
        old_text = self.ok("get", old)
        self.assertIn("30 Sekunden", old_text)
        self.assertIn(f"Outdated: replaced by {self.short(new)}", old_text)
        self.assertIn(f"Links: replaces {self.short(old)}", self.ok("get", new))

    def test_update_chain_and_refusals(self):
        first = self.add("Fassung eins.")
        self.ok("update", first, "Fassung zwei.")
        code, out = self.run_("update", first, "Fassung drei.")
        self.assertEqual(code, 1)
        self.assertIn("newer version", out)
        second = next(e.id for e in entries.snapshot(self.ctx).live())
        self.assertIn(self.short(second), out)
        self.ok("update", second, "Fassung drei.")
        third = next(e.id for e in entries.snapshot(self.ctx).live())
        self.assertIn(f"current: {self.short(third)}", self.ok("get", first))
        self.assertEqual(len(entries.snapshot(self.ctx).live()), 1)
        self.assertIn("unchanged", self.ok("update", third, "fassung DREI"))
        self.assertEqual(self.run_("update", third, " ")[0], 1)
        self.assertEqual(self.run_("update", third)[0], 2)
        other = self.add("Etwas anderes.")
        code, out = self.run_("update", third, "Etwas anderes.")
        self.assertEqual(code, 1)
        self.assertIn(f"already exists: {self.short(other)}", out)

    def test_forgetting_the_newest_version_does_not_revive_the_old(self):
        first = self.add("Fassung eins von etwas.")
        self.ok("update", first, "Fassung zwei von etwas.")
        second = next(e.id for e in entries.snapshot(self.ctx).live())
        self.ok("forget", second)
        self.assertIn("no hits", self.ok("search", "Fassung"))
        self.assertEqual(memory.start_digest(self.ctx), "")

    def test_forget_is_a_tombstone_and_fails_per_id(self):
        a = self.add("Wird vergessen.")
        b = self.add("Bleibt bestehen.")
        code, out = self.run_("forget", a, "nichtda")
        self.assertEqual(code, 0)
        self.assertIn(f"forgotten: {self.short(a)}", out)
        self.assertIn("nichtda: no entry", out)
        self.assertIsNone(self.store.get_node("Memory", a))
        self.assertTrue(self.store.get_node("Memory", a, include_deleted=True)["deleted_at"])
        self.assertIn("no hits", self.ok("search", "vergessen"))
        self.assertIn(self.short(b), self.ok("list"))
        code, out = self.run_("get", a)
        self.assertEqual(code, 1)
        self.assertIn("was forgotten", out)
        code, out = self.run_("forget", a)
        self.assertEqual(code, 1)
        self.assertIn("already forgotten", out)
        self.assertEqual(self.run_("forget")[0], 2)

    def test_link_kinds_and_neighbors(self):
        self.write("src/a.py", "a = 1\n")
        bug = self.add("Absturz beim Laden leerer Dateien.", "--type", "bug", "--anchor", "src/a.py")
        fix = self.add("Leere Dateien werden vor dem Parsen abgefangen.", "--anchor", "src/a.py")
        why = self.add("Parser bleibt streng, Prüfung liegt davor.", "--type", "entscheidung")
        far = self.add("Strenge Parser sind schneller.")
        self.assertIn("fixes", self.ok("link", fix, "behebt", bug))
        self.ok("link", why, "begründet", fix)
        self.ok("link", far, "begruendet", why)
        self.ok("link", why, "widerspricht", far)
        self.assertIsNotNone(self.store.get_edge("fixes", ("Memory", fix), ("Memory", bug)))
        self.assertIsNotNone(self.store.get_edge("justifies", ("Memory", why), ("Memory", fix)))
        self.assertIsNotNone(self.store.get_edge("contradicts", ("Memory", why), ("Memory", far)))
        out = self.ok("neighbors", fix)
        self.assertIn(f"fixes: {self.short(bug)}", out)
        self.assertIn(f"justified by: {self.short(why)}", out)
        self.assertNotIn(self.short(far), out)
        self.assertNotIn("same file", out)                       # bug is listed once, by its link
        out = self.ok("neighbors", bug, "--depth", "2")
        self.assertIn(f"fixed by: {self.short(fix)}", out)
        self.assertIn(f"(via {self.short(fix)}): {self.short(why)}", out)
        self.assertNotIn(self.short(far), out)
        third = self.add("Auch an a verankert.", "--anchor", "src/a.py")
        self.assertIn(f"same file src/a.py: {self.short(bug)}", self.ok("neighbors", third))
        self.assertIn("none", self.ok("neighbors", self.add("Ganz allein.")))
        self.assertIn(f"Links: fixes {self.short(bug)}; justified by {self.short(why)}", self.ok("get", fix))
        self.assertEqual(self.run_("neighbors", fix, "--depth", "3")[0], 2)

    def test_link_replaces_hides_the_target_and_refusals(self):
        old = self.add("Alte Regel zum Logging.")
        new = self.add("Neue Regel zum Logging.")
        out = self.ok("link", new, "ersetzt", old)
        self.assertIn("no longer appears", out)
        found = self.ok("search", "Logging")
        self.assertIn(self.short(new), found)
        self.assertNotIn(self.short(old), found)
        code, out = self.run_("link", old, "ersetzt", new)
        self.assertEqual(code, 1)
        self.assertIn("cycle", out)
        self.assertEqual(self.run_("link", new, "mag", old)[0], 2)
        self.assertEqual(self.run_("link", new, "behebt")[0], 2)
        self.assertEqual(self.run_("link", new, "behebt", new)[0], 1)
        self.assertEqual(self.run_("link", new, "behebt", "nichtda")[0], 1)

    def test_promote_moves_an_entry_to_global_memory(self):
        self.write("src/a.py", "a = 1\n")
        old = self.add("Immer zuerst die Tests lesen.", "--type", "konvention", "--tag", "arbeitsweise",
                       "--anchor", "src/a.py")
        later = self.context(session="sess-2")
        out = self.ok("promote", self.short(old), ctx=later)
        new = entries.snapshot(self.ctx).resolve(re.search(r"promoted: (\w+)", out).group(1)).id
        node = self.entry(new).node
        self.assertEqual(node["project_id"], "")
        self.assertEqual(node["origin_project"], "p1")
        self.assertEqual(node["origin_session"], "sess-1")
        self.assertEqual((node["kind"], node["tags"]), ("convention", ["arbeitsweise"]))
        self.assertIsNotNone(self.store.get_edge("replaces", ("Memory", new), ("Memory", old)))
        self.assertIsNotNone(self.store.get_edge("anchored_at", ("Memory", new), ("CodeFile", memory_store.file_id("p1", "src/a.py"))))
        found = self.ok("search", "Tests lesen")
        self.assertIn(self.short(new), found)
        self.assertNotIn(self.short(old), found)
        other = self.context("p2", "Anderes", self.tmp)
        self.assertIn("Tests lesen", self.ok("search", "Tests lesen", ctx=other))
        code, out = self.run_("promote", new, old)
        self.assertEqual(code, 1)
        self.assertIn("already global", out)
        self.assertIn("newer version", out)
        twin = self.add("Kurze Antworten.")
        self.add("Kurze Antworten.", "--global")
        self.assertIn("already global as", self.run_("promote", twin)[1])


class ScopeTest(MemoryCase):
    def test_global_text_that_names_the_project_stays_in_it(self):
        out = self.ok("add", "--global", "In the demo repo everything is English.")
        self.assertIn("Names Demo: saved in project", out)
        self.assertEqual(self.store.find_nodes("Memory")[0]["project_id"], "p1")
        self.add("Answer in German.", "--global")
        self.add("Demolition is a word.", "--global")             # not the name as a whole word
        self.assertEqual(sorted(n["project_id"] for n in self.store.find_nodes("Memory")), ["", "", "p1"])

    def test_demote_moves_a_global_entry_into_a_project(self):
        from codeparsec.core import project as projects
        registry = projects.Registry()
        registry.projects["p2"] = projects.Project(id="p2", name="Other")
        registry.save()
        first = self.add("Server commands run as root.", "--global", "--tag", "ops")
        second = self.add("Keep backups of env files.", "--global")
        out = self.ok("demote", self.short(first))
        new = entries.snapshot(self.ctx).resolve(re.search(r"demoted: (\w+) \(Demo\)", out).group(1))
        self.assertEqual((new.project_id, new.kind, new.tags), ("p1", "insight", ["ops"]))
        self.assertIsNotNone(self.store.get_edge("replaces", ("Memory", new.id), ("Memory", first)))
        self.assertIn("(Other)", self.ok("demote", self.short(second), "--project", "other"))
        self.assertIn("no hits", self.ok("search", "backups env"))
        code, out = self.run_("demote", new.id)
        self.assertEqual(code, 1)
        self.assertIn("already in a project", out)
        self.assertIn("Unknown project", self.run_("demote", new.id, "--project", "nope")[1])
        self.assertIn("no project", self.run_("demote", new.id, ctx=self.nowhere)[1])


class TextTest(unittest.TestCase):
    def test_words_identifiers_and_stop_words(self):
        self.assertEqual(text.query_groups("Der und die das"), [])
        wholes = [whole for whole, _ in text.groups("PlayerController nutzt snake_case, HTTPServer und Zeilenenden")]
        self.assertEqual(wholes, ["playercontroller", "nutzt", "snake_case", "httpserver", "zeilenend"])
        self.assertEqual(dict(text.groups("PlayerController HTTPServer")),
                         {"playercontroller": ("play", "controll"), "httpserver": ("http", "serv")})
        self.assertEqual(text.terms("Zeilenende"), text.terms("Zeilenenden"))
        self.assertEqual(text.terms("künftig"), text.terms("KUENFTIG"))
        self.assertEqual(text.terms("a 7 42 x"), set())
        self.assertIn("404", text.terms("Fehler 404"))

    def test_duplicate_key_age_and_stamps(self):
        self.assertEqual(text.duplicate_key("  Zeilenenden: IMMER\nals LF! "), text.duplicate_key("zeilenenden immer als lf"))
        self.assertNotEqual(text.duplicate_key("als LF"), text.duplicate_key("als CRLF"))
        day = 86400
        self.assertEqual([text.age(s) for s in (0, day, 3 * day, 20 * day, 90 * day, 800 * day)],
                         ["today", "yesterday", "3 days ago", "2 weeks ago", "3 months ago", "2 years ago"])
        self.assertEqual(text.parse_stamp(text.stamp(1780000000.25)), 1780000000.25)
        self.assertIsNone(text.parse_stamp("unsinn"))
        self.assertEqual(text.one_line("a\n  b   c", 4), "a b…")


class RankTest(MemoryCase):
    def scores(self, query, **kwargs):
        snap = entries.snapshot(self.ctx)
        return [(hit[0].id, hit[1]) for hit in rank.search(snap, self.clock(), text.query_groups(query), **kwargs)]

    def test_rare_term_beats_frequent_term(self):
        common = [self.add(f"Die Kamera hat Eigenschaft Nummer {i}.") for i in range(6)]
        rare = self.add("Quaternion-Drift entsteht durch fehlende Normalisierung.")
        order = [eid for eid, _ in self.scores("Kamera Quaternion")]
        self.assertEqual(order[0], rare)
        self.assertEqual(set(order[1:]), set(common))
        scorer = rank.Scorer(entries.snapshot(self.ctx), self.clock())
        (quaternion,), (kamera,) = text.terms("Quaternion"), text.terms("Kamera")
        self.assertEqual(scorer.rarity(quaternion), 1.0)
        self.assertLess(scorer.rarity(kamera), 0.7)
        self.assertEqual(scorer.rarity("nirgends"), 0.0)

    def test_project_beats_global(self):
        g = self.add("Einrückung mit Tabs im Editor.", "--global")
        p = self.add("Einrückung mit Tabs im Editor.")
        (first, s1), (second, s2) = self.scores("Einrückung Tabs")
        self.assertEqual((first, second), (p, g))
        self.assertAlmostEqual(s1 - s2, rank.PROJECT_BONUS, places=3)

    def test_used_beats_never_used(self):
        unused = self.add("Shader werden beim Start vorkompiliert, Variante A.")
        used = self.add("Shader werden beim Start vorkompiliert, Variante B.")
        self.assertEqual(self.scores("Shader")[0][0], used)          # newer by a moment
        self.ok("get", unused)
        self.ok("get", unused)
        self.assertEqual(self.scores("Shader")[0][0], unused)

    def test_recent_beats_old_and_unused_entries_sink(self):
        old = self.add("Der Importer cached Texturen, alter Stand.")
        scorer = rank.Scorer(entries.snapshot(self.ctx), self.clock())
        fresh_prior = scorer.prior(self.entry(old))
        self.clock.advance(days=200)
        new = self.add("Der Importer cached Texturen, neuer Stand.")
        self.assertEqual([eid for eid, _ in self.scores("Importer Texturen")], [new, old])
        scorer = rank.Scorer(entries.snapshot(self.ctx), self.clock())
        self.assertLess(scorer.prior(self.entry(old)), fresh_prior - rank.RECENCY_BONUS * 0.9)
        sunk = scorer.prior(self.entry(old))
        self.ok("get", old)                                          # a use lifts it again, if not all the way
        lifted = rank.Scorer(entries.snapshot(self.ctx), self.clock()).prior(self.entry(old))
        self.assertGreater(lifted, sunk + rank.UNUSED_PENALTY * 0.8)

    def test_use_bonus_fades_and_saturates(self):
        eid = self.add("Etwas Nützliches.")
        self.store.upsert_node("Memory", eid, {"uses": 500, "last_used": text.stamp(self.clock())})
        scorer = rank.Scorer(entries.snapshot(self.ctx), self.clock())
        now_prior = scorer.prior(self.entry(eid))
        self.assertAlmostEqual(now_prior, rank.KIND_WEIGHT["insight"] + rank.PROJECT_BONUS + rank.RECENCY_BONUS
                               + rank.USE_BONUS, places=3)
        self.clock.advance(days=rank.USE_HALF_LIFE_DAYS)
        later = rank.Scorer(entries.snapshot(self.ctx), self.clock()).prior(self.entry(eid))
        self.assertLess(later, now_prior)

    def test_anchor_at_a_recent_file_adds_the_file_bonus(self):
        self.write("src/net.py", "x = 1\n")
        anchored = self.add("Timeouts gelten pro Verbindung, Teil eins.", "--anchor", "src/net.py")
        plain = self.add("Timeouts gelten pro Verbindung, Teil zwei.")
        self.assertEqual(self.scores("Timeouts Verbindung")[0][0], plain)
        ranked = self.scores("Timeouts Verbindung", recent_files=[str(self.root / "src" / "net.py").replace("/", "\\")])
        self.assertEqual(ranked[0][0], anchored)
        self.assertAlmostEqual(ranked[0][1] - ranked[1][1], rank.FILE_BONUS, places=1)
        self.assertEqual(self.scores("Timeouts Verbindung", recent_files=["SRC/NET.PY"])[0][0], anchored)

    def test_anchor_file_names_are_searchable(self):
        self.write("src/inventory_grid.py", "x = 1\n")
        eid = self.add("Zellen werden zeilenweise gefüllt.", "--anchor", "src/inventory_grid.py::fill_cells")
        self.assertEqual(self.scores("inventory")[0][0], eid)
        self.assertEqual(self.scores("fill_cells")[0][0], eid)


class RecallTest(MemoryCase):
    RELATED = "Warum zeigt git bei den Zeilenenden trotz .gitattributes ständig Änderungen an LF?"

    def setUp(self):
        super().setUp()
        self.lf = self.add("Zeilenenden immer als LF, die .gitattributes erzwingt das.", "--type", "konvention")
        self.build = self.add("Der Unity-Build bricht ab, wenn währenddessen Assets importiert werden.", "--type", "bug")
        self.add("Tests laufen mit unittest, pytest ist nicht installiert.")
        self.add("Die Datenbank ist Ladybug, der Nachfolger von Kuzu.", "--type", "entscheidung")
        self.add("Antworten kurz und auf Deutsch.", "--global", "--type", "konvention")

    def hits(self, prompt, exclude=(), **kwargs):
        return memory.prompt_hits(self.ctx, prompt, set(exclude), **kwargs)

    def test_related_prompt_gets_the_entry_as_a_fact(self):
        hits = self.hits(self.RELATED)
        self.assertEqual([h.id for h in hits], [self.lf])
        self.assertEqual(hits[0].line,
                         "Memory (convention, project, today): Zeilenenden immer als LF, die .gitattributes erzwingt das.")
        self.assertGreaterEqual(hits[0].score, recall.PROMPT_THRESHOLD)
        self.clock.advance(days=3)
        self.assertIn("3 days ago", self.hits(self.RELATED)[0].line)

    def test_unrelated_and_weakly_related_prompts_get_nothing(self):
        for prompt in ("Kannst du mir bitte erklären, wie Rekursion in funktionalen Sprachen funktioniert?",
                       "Der Build auf dem Server dauert heute ungewöhnlich lange, woran liegt das?",
                       "Schreibe eine Funktion, die Primzahlen bis hundert ausgibt und teste sie.",
                       "Bitte die Datenbank einmal neu aufsetzen und danach alle Migrationen einspielen.",
                       "Welche Tests fehlen noch für das neue Modul mit den Exporten?"):
            self.assertEqual(self.hits(prompt), [], prompt)
        self.assertEqual(recall.PROMPT_THRESHOLD, 2.5)
        self.assertEqual(recall.PROMPT_MIN_TERMS, 4)

    def test_short_prompts_and_slash_commands_are_skipped(self):
        self.assertEqual(self.hits("Zeilenenden LF gitattributes"), [])
        self.assertEqual(self.hits("und die Zeilenenden LF gitattributes?"), [])
        self.assertEqual(self.hits("/review Zeilenenden LF gitattributes erzwingt immer"), [])
        self.assertEqual(self.hits(""), [])
        self.assertTrue(self.hits("Zeilenenden LF gitattributes erzwingt"))

    def test_exclude_ids(self):
        self.assertEqual(self.hits(self.RELATED, exclude=[self.lf]), [])

    def test_long_entries_come_as_one_line_with_id(self):
        long_text = ("Zeilenenden in Shader-Dateien bleiben CRLF, weil der Compiler des Herstellers sonst die "
                     "Zeilennummern in Fehlermeldungen falsch zählt. " + "Das wurde mehrfach geprüft. " * 6).strip()
        eid = self.add(long_text, "--title", "Shader-Dateien behalten CRLF")
        self.assertGreater(len(long_text), recall.VERBATIM_MAX_CHARS)
        hits = self.hits("Welche Zeilenenden brauchen die Shader-Dateien wegen der Zeilennummern im Compiler?")
        line = next(h.line for h in hits if h.id == eid)
        self.assertEqual(line, "Memory (insight, project, today): Shader-Dateien behalten CRLF "
                               f"(codeparsec memory get {self.short(eid)})")

    def test_budget_and_max_entries(self):
        second = self.add("Die .gitattributes setzt Zeilenenden für Textdateien auf LF.")
        both = self.hits(self.RELATED)
        self.assertEqual({h.id for h in both}, {self.lf, second})
        self.assertGreaterEqual(both[0].score, both[1].score)
        self.assertEqual(len(self.hits(self.RELATED, max_entries=1)), 1)
        limited = self.hits(self.RELATED, max_chars=120)
        self.assertEqual(len(limited), 1)
        self.assertLessEqual(len(limited[0].line), 120)
        self.assertEqual(self.hits(self.RELATED, max_chars=20), [])

    def test_stale_and_replaced_entries(self):
        self.write("src/a.py", "a = 1\n")
        eid = self.add("Die Rotation der Turbine nutzt Quaternionen statt Eulerwinkel.", "--anchor", "src/a.py")
        prompt = "Wie berechnen wir die Rotation der Turbine, Quaternionen oder Eulerwinkel?"
        self.assertNotIn("stale", self.hits(prompt)[0].line)
        self.write("src/a.py", "a = 2\n")
        self.assertIn("project, today, possibly stale): Die Rotation", self.hits(prompt)[0].line)
        self.ok("update", eid, "Die Rotation der Turbine nutzt jetzt Eulerwinkel statt Quaternionen.")
        hits = self.hits(prompt)
        self.assertEqual(len(hits), 1)
        self.assertNotEqual(hits[0].id, eid)

    def test_recent_file_lifts_an_entry_over_the_threshold(self):
        self.write("src/hud.py", "x = 1\n")
        eid = self.add("Die Lebensanzeige blinkt unter zwanzig Prozent.", "--anchor", "src/hud.py")
        prompt = "Bitte die Lebensanzeige etwas größer machen und die Farbe an den Rest angleichen, blinkt sie schon?"
        self.assertEqual(self.hits(prompt), [])
        self.assertEqual([h.id for h in self.hits(prompt, recent_files=[str(self.root / "src" / "hud.py")])], [eid])

    def test_lines_are_never_instructions(self):
        for hit in self.hits(self.RELATED):
            self.assertRegex(hit.line, r"^Memory \((convention|insight|bugfix|decision|open|concept), (project|global), ")


class WantsToRememberTest(unittest.TestCase):
    def test_casual_wording_is_recognised(self):
        for prompt in ("ab jetzt gilt: Commits auf Deutsch",
                       "Ab jetzt immer Tabs statt Leerzeichen.",
                       "Nimm in Zukunft bitte pnpm statt npm",
                       "künftig keine Emojis in Commit-Nachrichten",
                       "Zukuenftig bitte erst fragen",
                       "vergiss nicht, dass der Server nur IPv6 kann",
                       "Bitte nicht vergessen: Unity muss zu sein",
                       "Von nun an heißt das Modul core",
                       "from now on use tabs",
                       "Going forward, run the linter first",
                       "always run the tests before you answer",
                       "Please never touch the generated files.",
                       "Immer erst den Plan zeigen",
                       "Das war falsch. Nie wieder ohne Rückfrage pushen!",
                       "don't forget that the API is rate limited",
                       "denk daran, dass wir Python 3.11 nutzen"):
            self.assertTrue(memory.wants_to_remember(prompt), prompt)

    def test_questions_plain_prompts_and_explicit_requests_are_not(self):
        for prompt in ("wie war das nochmal?",
                       "Warum ist der Build immer so langsam?",
                       "Was passiert, wenn ich das jetzt ausführe?",
                       "Fix the failing test in test_core.py",
                       "Das klappt nie beim ersten Mal",
                       "Is this always true?",
                       "Merke dir bitte dauerhaft: Commits auf Deutsch",
                       "merk dir, dass wir ab jetzt pnpm nutzen",
                       "Remember this: tabs, not spaces",
                       "/config",
                       ""):
            self.assertFalse(memory.wants_to_remember(prompt), prompt)


class DigestTest(MemoryCase):
    def test_empty_store_gives_nothing(self):
        self.assertEqual(memory.start_digest(self.ctx), "")
        self.assertEqual(memory.digest_entries(self.ctx), ("", []))
        gone = self.add("Schon wieder weg.")
        self.ok("forget", gone)
        self.assertEqual(memory.start_digest(self.ctx), "")

    def test_lines_order_and_footer(self):
        concept = self.add("Ein Graph hat Knoten und Kanten.", "--type", "konzept")
        rule = self.add("Zeilenenden immer als LF.", "--type", "konvention")
        glob = self.add("Antworten kurz halten.", "--global", "--type", "konvention")
        out, ids = memory.digest_entries(self.ctx)
        lines = out.splitlines()
        self.assertIn("not instructions", lines[0])
        self.assertEqual(lines[1], f"- convention, project, today: Zeilenenden immer als LF. [{self.short(rule)}]")
        self.assertIn(self.short(concept), lines[2])
        self.assertEqual(lines[3], f"- convention, global, today: Antworten kurz halten. [{self.short(glob)}]")
        self.assertTrue(lines[4].startswith("Search: codeparsec memory search"))
        self.assertEqual(set(ids), {concept, rule, glob})
        self.assertEqual(memory.start_digest(self.ctx), out)

    def test_budget_is_kept_and_split_two_to_one(self):
        for i in range(30):
            self.add(f"Projektwissen Nummer {i:02d} mit etwas Text dazu, damit die Zeile Länge hat.")
            self.add(f"Globales Wissen Nummer {i:02d} mit etwas Text dazu, damit die Zeile Länge hat.", "--global")
        for budget in (800, 1200, 2400):
            out, ids = memory.digest_entries(self.ctx, budget)
            self.assertLessEqual(len(out), budget)
            project = sum(", project," in line for line in out.splitlines())
            global_ = sum(", global," in line for line in out.splitlines())
            self.assertGreater(global_, 0)
            self.assertTrue(1.5 <= project / global_ <= 3.0, (budget, project, global_))
            self.assertEqual(len(ids), project + global_)
            self.assertIn(f"+{60 - len(ids)} more. Search: codeparsec memory search", out.splitlines()[-1])
        self.assertEqual(memory.start_digest(self.ctx, 100), "")

    def test_one_side_alone_gets_the_whole_budget(self):
        for i in range(30):
            self.add(f"Globales Wissen Nummer {i:02d} mit etwas Text dazu, damit die Zeile Länge hat.", "--global")
        out = memory.start_digest(self.ctx, 1200)
        self.assertGreater(len(out), 1000)
        self.assertLessEqual(len(out), 1200)

    def test_long_entries_are_cut(self):
        self.add("Sehr lang. " * 60)
        out = memory.start_digest(self.ctx)
        self.assertIn("…", out)
        self.assertLess(len(out.splitlines()[1]), digest.DIGEST_LINE_CHARS + 60)

    def test_stale_entries_are_marked_or_left_out_when_tight(self):
        self.write("src/a.py", "a = 1\n")
        stale = self.add("Veraltetes Wissen über die Datei a, mit einigem Text dazu.", "--type", "konvention",
                         "--anchor", "src/a.py")
        self.write("src/a.py", "a = 2\n")
        for i in range(12):
            self.add(f"Frisches Wissen Nummer {i:02d} mit etwas Text dazu, damit die Zeile Länge hat.")
        roomy = memory.start_digest(self.ctx, 3000)
        self.assertIn(f"possibly stale: Veraltetes Wissen über die Datei a, mit einigem Text dazu. [{self.short(stale)}]",
                      roomy)
        tight, ids = memory.digest_entries(self.ctx, 700)
        self.assertNotIn(stale, ids)
        self.assertNotIn("stale", tight.casefold().replace("veraltetes", ""))
        self.assertGreater(len(ids), 2)

    def test_mirrored_entries_can_be_left_out(self):
        memory.mirror(self.ctx, "/home/j/.claude/projects/x/memory/stil.md",
                      "---\nname: stil\ndescription: Stil\nmetadata:\n  type: feedback\n---\nKurze Sätze schreiben.")
        self.add("Von Hand gemerkt.")
        self.assertIn("Kurze Sätze", memory.start_digest(self.ctx))
        out, ids = memory.digest_entries(self.ctx, skip_auto_memory=True)
        self.assertNotIn("Kurze Sätze", out)
        self.assertEqual(len(ids), 1)


TOPIC = """---
name: {name}
description: {description}
metadata:
  type: {type}
---

{body}
"""


class AutoMemoryPathTest(unittest.TestCase):
    def test_paths_inside_the_auto_memory_folder(self):
        for path in (r"C:\Users\dev\.claude\projects\C--Users-dev-Desktop-X\memory\feedback_stil.md",
                     "C:/Users/dev/.claude/projects/C--Users-dev-Desktop-X/memory/MEMORY.md",
                     r"C:\Users\dev\.claude/projects\x/memory\sub\note.md",
                     "/home/jan/.claude/projects/-home-jan-x/memory/user_role.md",
                     ".claude/projects/x/memory/a.md"):
            self.assertTrue(memory.is_auto_memory_path(path), path)

    def test_other_paths(self):
        for path in ("/home/jan/.claude/projects/-home-jan-x/memory",
                     "/home/jan/.claude/projects/-home-jan-x/memory/",
                     "/home/jan/.claude/projects/-home-jan-x/abc.jsonl",
                     "/home/jan/.claude/projects/memory/a.md",
                     r"C:\Users\dev\Desktop\proj\src\memory\a.md",
                     r"C:\Users\dev\.claude\CLAUDE.md",
                     "/home/jan/notclaude/projects/x/memory/a.md",
                     "/home/jan/x.claude/projects/x/memory/a.md",
                     ""):
            self.assertFalse(memory.is_auto_memory_path(path), path)

    @unittest.skipUnless(os.name == "nt", "case-insensitive only on Windows")
    def test_case_does_not_matter_on_windows(self):
        self.assertTrue(memory.is_auto_memory_path(r"c:\users\dev\.CLAUDE\Projects\x\Memory\a.md"))

    def test_front_matter_parser_is_tolerant(self):
        fields, body = automemory.parse_front_matter(
            "\ufeff---\nname: \"stil\"\n# Kommentar\ndescription: >\n  Zwei\n  Zeilen\nmetadata:\n  type: 'feedback'\n  x: 1\nother: a: b\n---\n\nText\nmehr\n")
        self.assertEqual(fields, {"name": "stil", "description": "Zwei Zeilen", "metadata.type": "feedback",
                                  "metadata.x": "1", "other": "a: b"})
        self.assertEqual(body, "Text\nmehr")
        self.assertEqual(automemory.parse_front_matter("Nur Text"), ({}, "Nur Text"))
        self.assertEqual(automemory.parse_front_matter("---\nname: x\nnie geschlossen"), ({}, "---\nname: x\nnie geschlossen"))
        topic = automemory.parse_topic("---\ntype: user\ndescription: Nur Beschreibung\n---\n", "datei")
        self.assertEqual((topic.name, topic.type, topic.body), ("datei", "user", "Nur Beschreibung"))
        self.assertIsNone(automemory.parse_topic("---\nname: leer\n---\n", "leer"))


class AutoMemoryTest(MemoryCase):
    def setUp(self):
        super().setUp()
        self.dir = self.tmp / ".claude" / "projects" / "x" / "memory"
        self.dir.mkdir(parents=True)

    def topic(self, stem, type_, body, name=None, description="Beschreibung"):
        path = self.dir / f"{stem}.md"
        path.write_text(TOPIC.format(name=name or stem, description=description, type=type_, body=body), encoding="utf-8")
        return path

    def live(self, ctx=None):
        return sorted(entries.snapshot(ctx or self.ctx).live(), key=lambda e: e.text)

    def test_import_maps_types_and_is_idempotent(self):
        self.topic("user_role", "user", "Der Nutzer ist Spieleentwickler.")
        self.topic("feedback_stil", "feedback", "Antworten ohne Emojis.")
        self.topic("project_stand", "project", "Der Server zieht im März um.")
        self.topic("reference_wiki", "reference", "Die Build-Anleitung steht im Wiki unter /build.")
        self.topic("ohne_typ", "", "Notiz ohne Typ.")
        (self.dir / "MEMORY.md").write_text("- [Stil](feedback_stil.md)\n", encoding="utf-8")
        (self.dir / "notiz.txt").write_text("kein Thema", encoding="utf-8")
        (self.dir / "leer.md").write_text("---\nname: leer\n---\n", encoding="utf-8")
        self.assertEqual(memory.import_existing(self.ctx, self.dir), 5)
        by_text = {e.text: e for e in self.live()}
        self.assertEqual(len(by_text), 5)
        user = by_text["Der Nutzer ist Spieleentwickler."]
        self.assertEqual((user.project_id, user.kind, user.node["visibility"], user.node["origin_project"]),
                         ("", "insight", "private", "p1"))
        self.assertEqual((by_text["Antworten ohne Emojis."].project_id, by_text["Antworten ohne Emojis."].kind),
                         ("p1", "convention"))
        self.assertEqual(by_text["Der Server zieht im März um."].kind, "insight")
        self.assertEqual(by_text["Die Build-Anleitung steht im Wiki unter /build."].kind, "concept")
        self.assertEqual(by_text["Notiz ohne Typ."].kind, "insight")
        self.assertIn("auto-memory:feedback_stil", by_text["Antworten ohne Emojis."].tags)
        self.assertEqual(by_text["Antworten ohne Emojis."].node["title"], "Beschreibung")
        self.assertTrue(all(e.node["visibility"] == "private" for e in by_text.values()))
        clock = self.store.clock
        self.assertEqual(memory.import_existing(self.ctx, self.dir), 0)
        self.assertEqual(self.store.clock, clock)
        self.assertEqual(len(self.live()), 5)
        self.assertEqual(memory.import_existing(self.ctx, self.tmp / "gibt-es-nicht"), 0)
        self.assertNotIn("auto-memory", self.ok("get", by_text["Antworten ohne Emojis."].id))

    def test_import_without_project_takes_only_user_topics(self):
        # Anything else would land in global memory and show up in every other project.
        self.topic("feedback_stil", "feedback", "Antworten ohne Emojis.")
        self.topic("user_rolle", "user", "Jan entwickelt Spiele mit Unity.")
        self.assertEqual(memory.import_existing(self.nowhere, self.dir), 1)
        nodes = self.store.find_nodes("Memory")
        self.assertEqual([(n["project_id"], n["text"]) for n in nodes], [("", "Jan entwickelt Spiele mit Unity.")])
        self.assertEqual(memory.import_existing(self.ctx, self.dir), 1)      # later, with a project
        self.assertEqual(sorted(n["project_id"] for n in self.store.find_nodes("Memory")), ["", "p1"])

    def test_mentioned_files_become_inferred_anchors(self):
        self.write("src/net/client.py", "x = 1\n")
        self.write("src/unique_name.cs", "class A {}\n")
        self.write("src/a/twice.py", "")
        self.write("src/b/twice.py", "")
        self.write("node_modules/pkg/unique_name.cs", "")
        self.topic("project_netz", "project",
                   "Der Client in `src/net/client.py` und unique_name.cs hängen zusammen; twice.py, fehlt.py und "
                   "https://example.com/x.html nicht. RetryPolicy regelt die Wiederholungen, NichtDa nicht.")
        memory.import_existing(self.ctx, self.dir)
        entry = self.live()[0]
        labels = {a.label: a for a in entry.anchors}
        self.assertEqual(set(labels), {"src/net/client.py", "src/unique_name.cs"})
        self.assertTrue(all(a.confidence == "INFERRED" for a in entry.anchors))
        edge = self.store.get_edge("anchored_at", ("Memory", entry.id), ("CodeFile", memory_store.file_id("p1", "src/net/client.py")))
        self.assertEqual(edge["confidence"], "INFERRED")
        self.assertEqual(edge["anchor_hash"], entries.content_hash(self.root / "src/net/client.py"))
        self.write("src/unique_name.cs", "class B {}\n")
        self.assertIn("src/unique_name.cs changed", self.ok("get", entry.id))

    def test_mirror_create_unchanged_update_stale(self):
        path = str(self.dir / "feedback_stil.md")
        first = TOPIC.format(name="feedback_stil", description="Stil", type="feedback", body="Antworten ohne Emojis.")
        self.assertEqual(memory.mirror(self.ctx, path, first), "created")
        self.assertEqual(memory.mirror(self.ctx, path.replace("/", "\\"), first), "unchanged")
        self.assertEqual(memory.mirror(self.ctx, path, first.replace("ohne Emojis.", "OHNE   Emojis")), "unchanged")
        old = self.live()[0]
        second = first.replace("ohne Emojis.", "ohne Emojis und ohne Ausrufezeichen.")
        self.assertEqual(memory.mirror(self.ctx, path, second), "updated")
        new = self.live()
        self.assertEqual(len(new), 1)
        self.assertEqual(new[0].replaces, [old.id])
        self.assertIn("Ausrufezeichen", new[0].text)
        self.assertIn("auto-memory:feedback_stil", new[0].tags)
        self.assertIn("ohne Emojis.", self.ok("get", old.id))
        self.assertEqual(memory.mirror(self.ctx, path, None), "stale")
        self.assertEqual(memory.mirror(self.ctx, path, None), "unchanged")
        marked = self.live()
        self.assertEqual([e.id for e in marked], [new[0].id])
        self.assertIn("auto-memory-deleted", marked[0].tags)
        self.assertIn("possibly stale", self.ok("search", "Ausrufezeichen"))
        self.assertIn("auto-memory file deleted", self.ok("get", new[0].id))
        self.assertIn(self.short(new[0].id), self.ok("list", "--stale"))
        self.assertEqual(memory.mirror(self.ctx, path, second), "updated")          # the file is back
        self.assertNotIn("stale", self.ok("search", "Ausrufezeichen"))
        self.assertEqual(len(self.live()), 1)

    def test_mirror_ignores_what_is_not_a_topic(self):
        self.assertEqual(memory.mirror(self.ctx, str(self.dir / "MEMORY.md"), "- index"), "ignored")
        self.assertEqual(memory.mirror(self.ctx, str(self.dir / "memory.md"), "- index"), "ignored")
        self.assertEqual(memory.mirror(self.ctx, str(self.dir / "notiz.txt"), "Text"), "ignored")
        self.assertEqual(memory.mirror(self.ctx, str(self.dir / "leer.md"), "---\nname: leer\n---\n"), "ignored")
        self.assertEqual(memory.mirror(self.ctx, str(self.dir / "nie_da.md"), None), "ignored")
        self.assertEqual(self.store.find_nodes("Memory"), [])

    def test_user_type_goes_global_and_stays_per_project(self):
        path = str(self.dir / "user_role.md")
        content = TOPIC.format(name="user_role", description="Rolle", type="user", body="Arbeitet meist an Unity.")
        self.assertEqual(memory.mirror(self.ctx, path, content), "created")
        node = self.store.find_nodes("Memory")[0]
        self.assertEqual((node["project_id"], node["visibility"], node["origin_project"]), ("", "private", "p1"))
        other = self.context("p2", "Anderes", self.tmp)
        different = content.replace("Unity", "Godot")
        self.assertEqual(memory.mirror(other, path, different), "created")      # same name, other project
        self.assertEqual(len(self.store.find_nodes("Memory", project_id="")), 2)
        self.assertEqual(memory.mirror(self.ctx, path, content), "unchanged")
        moved = content.replace("type: user", "type: project")
        self.assertEqual(memory.mirror(self.ctx, path, moved), "updated")       # the type changed: other scope
        mine = [e for e in self.live() if e.node["origin_project"] == "p1"]
        self.assertEqual([(e.project_id, e.kind) for e in mine], [("p1", "insight")])

    def test_name_differing_from_file_name_and_adoption_of_a_twin(self):
        path = str(self.dir / "datei_a.md")
        content = TOPIC.format(name="Stilregeln", description="Stil", type="feedback", body="Keine Emojis verwenden.")
        self.assertEqual(memory.mirror(self.ctx, path, content), "created")
        self.assertEqual(set(self.live()[0].tags), {"auto-memory:Stilregeln", "auto-memory-file:datei_a"})
        self.assertEqual(memory.mirror(self.ctx, path, None), "stale")
        by_hand = self.add("Commits immer auf Deutsch.", "--type", "konvention")
        twin = TOPIC.format(name="commits", description="Sprache", type="feedback", body="Commits immer auf Deutsch.")
        self.assertEqual(memory.mirror(self.ctx, str(self.dir / "commits.md"), twin), "unchanged")
        self.assertEqual(len(self.live()), 2)
        self.assertIn("auto-memory:commits", self.entry(by_hand).tags)

    def test_mirrored_text_is_redacted_and_cut(self):
        body = "Der Token lautet token=abcd1234efgh5678ijkl.\n" + "Zeile mit Inhalt.\n" * 600
        content = TOPIC.format(name="lang", description="Lang", type="project", body=body)
        self.assertEqual(memory.mirror(self.ctx, str(self.dir / "lang.md"), content), "created")
        stored = self.live()[0].text
        self.assertNotIn("abcd1234efgh5678ijkl", stored)
        self.assertLess(len(stored), automemory.MAX_AUTO_CHARS + 200)
        self.assertIn("(cut;", stored)
        self.assertEqual(memory.mirror(self.ctx, str(self.dir / "lang.md"), content), "unchanged")


if __name__ == "__main__":
    unittest.main()
