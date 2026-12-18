"""Tests for the memory store (SQLite) and the one-time takeover from the former Ladybug database."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "lib"))

from codeparsec.core import paths  # noqa: E402
from codeparsec.core import store as memory_store  # noqa: E402
from codeparsec.core.store import ladybug_migration, schema, store  # noqa: E402

try:
    ladybug_migration.load_ladybug()
    HAVE_LADYBUG, WHY_NOT = True, ""
except ladybug_migration.LadybugUnavailable as error:
    HAVE_LADYBUG, WHY_NOT = False, str(error)

needs_ladybug = unittest.skipUnless(HAVE_LADYBUG, f"Ladybug cannot be imported: {WHY_NOT[:120]}")
StoreError = memory_store.StoreError


class FakeTime:
    """A wall clock the test moves by hand."""

    def __init__(self):
        self.now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

    def __call__(self):
        self.now += timedelta(seconds=1)
        return self.now

    def advance(self, **delta):
        self.now += timedelta(**delta)


class StoreCase(unittest.TestCase):
    """A fresh database in a temporary data home for every test."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self._old_home = os.environ.get("CODEPARSEC_HOME")
        os.environ["CODEPARSEC_HOME"] = str(self.tmp / "home")
        self._stores = []
        self.time = FakeTime()
        self.g = self.open()

    def tearDown(self):
        for opened in self._stores:
            opened.close()
        if self._old_home is None:
            os.environ.pop("CODEPARSEC_HOME", None)
        else:
            os.environ["CODEPARSEC_HOME"] = self._old_home
        self._tmp.cleanup()

    def open(self, path=None, **kwargs):
        opened = memory_store.MemoryStore(path, now=self.time, **kwargs)
        self._stores.append(opened)
        return opened


# ---------------------------------------------------------------------------
# schema
# ---------------------------------------------------------------------------

class SchemaTest(unittest.TestCase):
    def test_every_table_carries_the_common_fields(self):
        common = ["id", "project_id", "confidence", "author", "created_at", "updated_at", "origin_session",
                  "origin_project", "visibility", "valid_from_commit", "version", "unsent", "server_pos", "deleted_at"]
        for columns in (*schema.NODE_COLUMNS.values(), *schema.EDGE_COLUMNS.values()):
            self.assertEqual([c.name for c in columns][:len(common)], common)
            names = [c.name for c in columns]
            self.assertEqual(len(names), len(set(names)))

    def test_tables_and_edge_kinds(self):
        self.assertEqual(set(memory_store.NODE_TABLES), {"Project", "Memory", "CodeFile", "CodeSymbol"})
        self.assertEqual(set(memory_store.EDGE_KINDS), {"touches", "justifies", "replaces", "contradicts", "fixes",
                                                        "anchored_at", "depends_on"})
        for pairs in memory_store.EDGE_PAIRS.values():
            for src, dst in pairs:
                self.assertIn(src, memory_store.NODE_TABLES)
                self.assertIn(dst, memory_store.NODE_TABLES)
        self.assertEqual(set(memory_store.EDGE_PAIRS["anchored_at"]), {("Memory", "CodeFile"), ("Memory", "CodeSymbol")})

    def test_ids(self):
        sid = memory_store.symbol_id("p1", "src\\a.py", "A.run")
        self.assertEqual(sid, memory_store.symbol_id("p1", "./src/a.py", "A.run"))
        self.assertNotEqual(sid, memory_store.symbol_id("p2", "src/a.py", "A.run"))
        self.assertNotEqual(memory_store.symbol_id("p", "a#b", "c"), memory_store.symbol_id("p", "a", "b#c"))
        self.assertNotEqual(memory_store.file_id("p1", "src/a.py"), sid)
        self.assertNotEqual(memory_store.new_memory_id(), memory_store.new_memory_id())
        a, b = ("Memory", "m"), ("CodeSymbol", sid)
        self.assertEqual(memory_store.edge_id("anchored_at", a, b), memory_store.edge_id("anchored_at", a, b))
        self.assertNotEqual(memory_store.edge_id("anchored_at", a, b), memory_store.edge_id("touches", a, b))

    def test_default_path_is_in_the_data_home(self):
        with mock.patch.dict(os.environ, {"CODEPARSEC_HOME": "/x/home"}):
            self.assertEqual(memory_store.default_db_path(), Path("/x/home") / "memory.sqlite3")
            self.assertEqual(paths.graph_dir(), Path("/x/home") / "graph")


# ---------------------------------------------------------------------------
# the store
# ---------------------------------------------------------------------------

class OpenTest(StoreCase):
    def test_default_location_and_schema_twice(self):
        self.assertEqual(self.g.path, self.tmp / "home" / "memory.sqlite3")
        self.assertTrue(self.g.path.exists())
        self.assertEqual(self.g.schema_version(), memory_store.SCHEMA_VERSION)
        self.g.upsert_node("Memory", "m1", {"title": "bleibt"})
        self.assertEqual(self.g.ensure_schema(), memory_store.SCHEMA_VERSION)
        self.assertEqual(self.g.ensure_schema(), memory_store.SCHEMA_VERSION)
        self.assertEqual(self.g.get_node("Memory", "m1")["title"], "bleibt")
        tables = {row[0] for row in self.g._run("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertEqual(tables, {"meta", "node", "edge"})
        self.assertEqual(self.g._run("PRAGMA journal_mode")[0][0], "wal")
        self.assertFalse(paths.graph_dir().exists())

    def test_context_manager_closes(self):
        with memory_store.MemoryStore(self.tmp / "other" / "m.sqlite3") as other:
            other.upsert_node("Memory", "m1")
            self.assertFalse(other.closed)
        self.assertTrue(other.closed)
        other.close()
        with self.assertRaises(StoreError):
            other.get_node("Memory", "m1")
        with memory_store.open_store(self.tmp / "other" / "m.sqlite3") as again:
            self.assertIsNotNone(again.get_node("Memory", "m1"))

    def test_reopen_keeps_clock_and_data(self):
        self.g.upsert_node("Memory", "m1", {"title": "a"})
        self.g.upsert_node("Memory", "m2", {"title": "b"})
        self.assertEqual(self.g.clock, 2)
        self.g.close()
        again = self.open()
        self.assertEqual(again.clock, 2)
        self.assertEqual(again.upsert_node("Memory", "m3")["version"], 3)
        self.assertEqual(again.get_node("Memory", "m1")["title"], "a")

    def test_read_only_second_open_while_writer_is_open(self):
        self.g.upsert_node("Memory", "m1", {"title": "a"})
        reader = self.open(self.g.path, read_only=True)
        self.assertEqual(reader.get_node("Memory", "m1")["title"], "a")
        self.assertEqual(reader.clock, 1)
        for write in (lambda: reader.upsert_node("Memory", "m2"), lambda: reader.mark_deleted("Memory", "m1"),
                      lambda: reader.purge_deleted(), lambda: reader.delete_project("p"),
                      lambda: reader.apply_remote({"type": "node", "table": "Memory", "id": "x", "version": 1}),
                      lambda: reader.set_meta("x", "y"), lambda: reader.import_(self.tmp / "nichts.jsonl")):
            with self.assertRaises(StoreError) as caught:
                write()
            self.assertIn("read-only", str(caught.exception))
        self.g.upsert_node("Memory", "m2", {"title": "b"})          # the writer is not disturbed
        self.assertEqual(len(self.g.find_nodes("Memory")), 2)
        self.assertEqual(len(reader.find_nodes("Memory")), 2)       # and the reader sees the new row
        self.assertEqual(reader.clock, 2)

    def test_read_only_needs_an_existing_database(self):
        with self.assertRaises(StoreError):
            memory_store.MemoryStore(self.tmp / "fehlt" / "m.sqlite3", read_only=True)
        self.assertFalse((self.tmp / "fehlt").exists())

    def test_a_second_writer_keeps_versions_unique(self):
        other = self.open(self.g.path)
        self.assertEqual(self.g.upsert_node("Memory", "m1")["version"], 1)
        self.assertEqual(other.upsert_node("Memory", "m2")["version"], 2)
        self.assertEqual(self.g.upsert_node("Memory", "m3")["version"], 3)
        self.assertEqual((self.g.clock, other.clock), (3, 3))

    def test_meta_markers(self):
        self.assertIsNone(self.g.get_meta("marker"))
        self.g.set_meta("marker", "1")
        self.assertEqual(self.g.get_meta("marker"), "1")
        for key in ("clock", "schema_version", ""):
            with self.assertRaises(StoreError):
                self.g.set_meta(key, "9")
        self.assertEqual(self.g.clock, 0)
        self.assertEqual(self.g.advance_clock(40), 40)
        self.assertEqual(self.g.advance_clock(3), 40)
        self.assertEqual(self.g.upsert_node("Memory", "m1")["version"], 41)

    def test_migration_runs_forward_and_newer_database_is_refused(self):
        self.g._run("UPDATE meta SET value = '0' WHERE key = 'schema_version'")
        self.assertEqual(self.g.ensure_schema(), 1)
        self.assertEqual(self.g.schema_version(), 1)

        runs = []

        def retitle(st):
            runs.append(1)
            st._run("UPDATE node SET props = json_set(props, '$.title', 'neu') WHERE table_name = 'Memory'")
        self.g.upsert_node("Memory", "m1", {"title": "alt"})
        with mock.patch.object(schema, "SCHEMA_VERSION", 2), mock.patch.dict(store.MIGRATIONS, {2: retitle}):
            self.assertEqual(self.g.ensure_schema(), 2)
            self.assertEqual(self.g.ensure_schema(), 2)         # does not run the step again
        self.assertEqual(runs, [1])
        self.assertEqual(self.g.schema_version(), 2)
        self.assertEqual(self.g.get_node("Memory", "m1")["title"], "neu")
        with self.assertRaises(StoreError) as caught:           # back in a plugin that knows the older version only
            self.g.ensure_schema()
        self.assertIn("update the plugin", str(caught.exception))
        self.g.close()
        with self.assertRaises(StoreError):
            memory_store.MemoryStore(self.g.path)


class UpsertTest(StoreCase):
    def test_create_sets_defaults_and_sync_state(self):
        node = self.g.upsert_node("Memory", "m1", {"kind": "decision", "title": "T", "text": "Text mit „Umlauten“ äöü",
                                                   "tags": ["a", "b"], "project_id": "p1", "author": "jan"})
        self.assertEqual(node, self.g.get_node("Memory", "m1"))
        self.assertEqual((node["type"], node["table"], node["id"]), ("node", "Memory", "m1"))
        self.assertEqual(node["version"], 1)
        self.assertIs(node["unsent"], True)
        self.assertEqual(node["server_pos"], 0)
        self.assertEqual(node["deleted_at"], "")
        self.assertEqual(node["created_at"], node["updated_at"])
        self.assertTrue(node["created_at"].startswith("2026-01-01T12:00:0"))
        self.assertEqual((node["confidence"], node["visibility"], node["uses"], node["tags"]), ("EXTRACTED", "private", 0, ["a", "b"]))
        self.assertEqual(self.g.upsert_node("Memory", "m2")["tags"], [])
        self.assertEqual(set(node) - {"type", "table"}, {c.name for c in schema.NODE_COLUMNS["Memory"]})
        code = self.g.upsert_node("CodeFile", "f1", {"uncommitted": True})
        self.assertEqual(code, self.g.get_node("CodeFile", "f1"))
        self.assertIs(code["uncommitted"], True)

    def test_update_bumps_version_and_keeps_other_columns(self):
        first = self.g.upsert_node("Memory", "m1", {"title": "T", "text": "alt"})
        second = self.g.upsert_node("Memory", "m1", {"text": "neu"})
        self.assertEqual((second["title"], second["text"], second["version"]), ("T", "neu", 2))
        self.assertEqual(second["created_at"], first["created_at"])
        self.assertGreater(second["updated_at"], first["updated_at"])
        self.assertEqual(self.g.get_node("Memory", "m1"), second)

    def test_identical_content_is_not_a_write(self):
        first = self.g.upsert_node("Memory", "m1", {"title": "T", "tags": ["x"]})
        self.g.mark_sent([first], [5])
        again = self.g.upsert_node("Memory", "m1", {"title": "T", "tags": ["x"]})
        self.assertEqual((again["version"], again["unsent"], again["updated_at"]), (1, False, first["updated_at"]))
        self.assertEqual(self.g.clock, 1)
        self.assertEqual(self.g.upsert_nodes("Memory", [{"id": "m1", "title": "T"}, {"id": "m2"}]), 1)
        a, b = ("Memory", "m1"), ("Memory", "m2")
        edge = self.g.upsert_edge("replaces", a, b)
        self.assertEqual(self.g.upsert_edge("replaces", a, b)["version"], edge["version"])
        self.assertEqual(self.g.upsert_edges("replaces", [(a, b), (b, a)]), 1)
        self.assertEqual(len(self.g.find_edges("replaces")), 2)

    def test_invalid_input_is_refused(self):
        bad = [
            lambda: self.g.upsert_node("Nope", "x"),
            lambda: self.g.upsert_node("CodeModule", "x"),
            lambda: self.g.upsert_node("Memory", ""),
            lambda: self.g.upsert_node("Memory", "x", {"nope": 1}),
            lambda: self.g.upsert_node("Memory", "x", {"version": 9}),
            lambda: self.g.upsert_node("Memory", "x", {"deleted_at": "x"}),
            lambda: self.g.upsert_node("Memory", "x", {"kind": "gossip"}),
            lambda: self.g.upsert_node("Memory", "x", {"confidence": "SURE"}),
            lambda: self.g.upsert_node("Memory", "x", {"visibility": "public"}),
            lambda: self.g.upsert_node("Memory", "x", {"uses": "viele"}),
            lambda: self.g.upsert_node("Memory", "x", {"tags": "kein-array"}),
            lambda: self.g.upsert_node("Memory'; DROP TABLE node; --", "x"),
            lambda: self.g.find_nodes("Memory", where={"title = '' OR 1 --": "x"}),
            lambda: self.g.find_nodes("Memory", where=[("title", "LIKE", "x")]),
            lambda: self.g.find_nodes("Memory", where={"tags": "x"}),
            lambda: self.g.find_nodes("Memory", order_by="title DESC"),
            lambda: self.g.find_nodes("Memory", limit="1; DELETE FROM node"),
            lambda: self.g.find_edges("calls"),
        ]
        for attempt in bad:
            with self.assertRaises(StoreError):
                attempt()
        self.assertEqual(self.g.find_nodes("Memory", include_deleted=True), [])
        self.assertEqual(self.g.clock, 0)

    def test_values_are_data_not_query_text(self):
        nasty = "x'); DELETE FROM node; -- \" ` :id ? \\ \n {} $.title"
        self.g.upsert_node("Memory", nasty, {"title": nasty, "tags": [nasty]})
        self.g.upsert_node("Memory", "m2", {"title": "harmlos"})
        self.assertEqual(self.g.get_node("Memory", nasty)["title"], nasty)
        self.assertEqual([n["id"] for n in self.g.find_nodes("Memory", where={"title": nasty})], [nasty])
        self.assertEqual([n["id"] for n in self.g.find_nodes("Memory", where={"tags": ("has", nasty)})], [nasty])
        self.assertEqual(len(self.g.find_nodes("Memory")), 2)

    def test_edges_need_existing_nodes_and_an_allowed_pair(self):
        self.g.upsert_node("Memory", "m1", {"project_id": "p1"})
        self.g.upsert_node("CodeFile", "f1", {"project_id": "p1"})
        with self.assertRaises(StoreError) as caught:
            self.g.upsert_edge("anchored_at", ("Memory", "m1"), ("CodeFile", "fehlt"))
        self.assertIn("fehlt", str(caught.exception))
        with self.assertRaises(StoreError):
            self.g.upsert_edge("anchored_at", ("CodeFile", "f1"), ("Memory", "m1"))
        with self.assertRaises(StoreError):
            self.g.upsert_edge("depends_on", ("Memory", "m1"), ("CodeFile", "f1"))
        self.assertEqual(self.g.clock, 2)                           # failed writes do not move the clock
        edge = self.g.upsert_edge("anchored_at", ("Memory", "m1"), ("CodeFile", "f1"), {"anchor_hash": "abc"})
        self.assertEqual((edge["type"], edge["kind"], edge["src_table"], edge["src_id"], edge["dst_table"], edge["dst_id"]),
                         ("edge", "anchored_at", "Memory", "m1", "CodeFile", "f1"))
        self.assertEqual((edge["project_id"], edge["version"], edge["unsent"], edge["anchor_hash"]), ("p1", 3, True, "abc"))
        self.assertEqual(edge["id"], memory_store.edge_id("anchored_at", ("Memory", "m1"), ("CodeFile", "f1")))
        self.assertEqual(self.g.get_edge("anchored_at", ("Memory", "m1"), ("CodeFile", "f1")), edge)
        changed = self.g.upsert_edge("anchored_at", ("Memory", "m1"), ("CodeFile", "f1"), {"anchor_hash": "def"})
        self.assertEqual((changed["version"], changed["created_at"]), (4, edge["created_at"]))
        self.assertEqual(len(self.g.find_edges("anchored_at")), 1)

    def test_failed_batch_changes_nothing(self):
        self.g.upsert_node("Memory", "m1")
        with self.assertRaises(StoreError):
            self.g.upsert_edges("replaces", [(("Memory", "m1"), ("Memory", "m1")), (("Memory", "m1"), ("Memory", "fehlt"))])
        self.assertEqual(self.g.find_edges("replaces"), [])
        self.assertEqual(self.g.clock, 1)
        self.g.close()
        self.assertEqual(self.open().clock, 1)

    def test_transaction_groups_writes_and_rolls_back_together(self):
        with self.assertRaises(RuntimeError):
            with self.g.transaction():
                self.g.upsert_node("Memory", "m1")
                self.g.upsert_node("Memory", "m2")
                raise RuntimeError("abort")
        self.assertEqual(self.g.find_nodes("Memory", include_deleted=True), [])
        self.assertEqual(self.g.clock, 0)
        with self.g.transaction():
            self.g.upsert_node("Memory", "m1")
            self.g.upsert_edge("replaces", ("Memory", "m1"), ("Memory", "m1"))
        self.assertEqual(self.g.clock, 2)

    def test_writes_from_several_threads(self):
        def work(n):
            for i in range(20):
                self.g.upsert_node("Memory", f"m{n}-{i}", {"title": str(i)})
        threads = [threading.Thread(target=work, args=(n,)) for n in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        nodes = self.g.find_nodes("Memory")
        self.assertEqual(len(nodes), 80)
        self.assertEqual(sorted(n["version"] for n in nodes), list(range(1, 81)))
        self.assertEqual(self.g.clock, 80)


class QueryTest(StoreCase):
    def setUp(self):
        super().setUp()
        self.g.upsert_nodes("Memory", [
            {"id": "a", "project_id": "p1", "kind": "decision", "title": "Alpha", "tags": ["db", "sync"], "uses": 3},
            {"id": "b", "project_id": "p1", "kind": "bugfix", "title": "Beta", "tags": ["db"], "uses": 1},
            {"id": "c", "project_id": "p2", "kind": "decision", "title": "Gamma", "uses": 7},
            {"id": "g", "project_id": "", "kind": "convention", "title": "Global", "uses": 0},
        ])

    def ids(self, **kwargs):
        return [n["id"] for n in self.g.find_nodes("Memory", order_by="id", **kwargs)]

    def test_find_nodes(self):
        self.assertEqual(self.ids(), ["a", "b", "c", "g"])
        self.assertEqual(self.ids(project_id="p1"), ["a", "b"])
        self.assertEqual(self.ids(project_id=""), ["g"])
        self.assertEqual(self.ids(project_id=["p1", ""]), ["a", "b", "g"])
        self.assertEqual(self.ids(project_id="p1", where={"kind": "decision"}), ["a"])
        self.assertEqual(self.ids(where={"uses": (">=", 3)}), ["a", "c"])
        self.assertEqual(self.ids(where=[("uses", ">", 0), ("uses", "<", 7)]), ["a", "b"])
        self.assertEqual(self.ids(where={"kind": ("in", ["bugfix", "convention"])}), ["b", "g"])
        self.assertEqual(self.ids(where={"kind": ("in", [])}), [])
        self.assertEqual(self.ids(where={"id": ("in", ["c", "a", "fehlt"])}), ["a", "c"])
        self.assertEqual(self.ids(where={"title": ("starts_with", "Al")}), ["a"])
        self.assertEqual(self.ids(where={"title": ("starts_with", "al")}), [])          # case matters
        self.assertEqual(self.ids(where={"title": ("contains", "amm")}), ["c"])
        self.assertEqual(self.ids(where={"title": ("contains", "%")}), [])              # no wildcards
        self.assertEqual(self.ids(where={"tags": ("has", "db")}), ["a", "b"])
        self.assertEqual(self.ids(where={"kind": ("!=", "decision")}), ["b", "g"])
        self.assertEqual(self.ids(where={"unsent": True}), ["a", "b", "c", "g"])
        self.assertEqual(self.ids(limit=2), ["a", "b"])
        top = self.g.find_nodes("Memory", order_by="uses", descending=True, limit=1)
        self.assertEqual(top[0]["id"], "c")
        self.assertIsNone(self.g.get_node("Memory", "fehlt"))

    def test_tombstones_are_skipped_by_default(self):
        self.assertTrue(self.g.mark_deleted("Memory", "a"))
        self.assertFalse(self.g.mark_deleted("Memory", "a"))
        self.assertFalse(self.g.mark_deleted("Memory", "fehlt"))
        self.assertIsNone(self.g.get_node("Memory", "a"))
        gone = self.g.get_node("Memory", "a", include_deleted=True)
        self.assertTrue(gone["deleted_at"])
        self.assertEqual((gone["version"], gone["unsent"], gone["title"]), (5, True, "Alpha"))
        self.assertEqual(self.ids(), ["b", "c", "g"])
        self.assertEqual(self.ids(include_deleted=True), ["a", "b", "c", "g"])
        self.assertEqual(self.g.node_ids("Memory", "p1"), ["b"])
        self.assertEqual(self.g.node_ids("Memory", "p1", include_deleted=True), ["a", "b"])
        revived = self.g.upsert_node("Memory", "a", {"title": "Alpha"})      # same content, but it was deleted
        self.assertEqual((revived["deleted_at"], revived["version"]), ("", 6))
        self.assertEqual(self.ids(), ["a", "b", "c", "g"])

    def test_edge_tombstones(self):
        a, b = ("Memory", "a"), ("Memory", "b")
        self.g.upsert_edge("contradicts", a, b)
        self.assertTrue(self.g.mark_edge_deleted("contradicts", a, b))
        self.assertFalse(self.g.mark_edge_deleted("contradicts", a, b))
        self.assertIsNone(self.g.get_edge("contradicts", a, b))
        self.assertIsNotNone(self.g.get_edge("contradicts", a, b, include_deleted=True))
        self.assertEqual(self.g.find_edges("contradicts"), [])
        self.assertEqual(len(self.g.find_edges("contradicts", include_deleted=True)), 1)
        self.assertEqual(self.g.upsert_edge("contradicts", a, b)["deleted_at"], "")
        self.assertEqual([e["dst_id"] for e in self.g.find_edges("contradicts", src=a)], ["b"])
        self.assertEqual(len(self.g.find_edges("contradicts", include_deleted=True)), 1)

    def test_find_edges_by_end(self):
        a, b, c = ("Memory", "a"), ("Memory", "b"), ("Memory", "c")
        self.g.upsert_edges("justifies", [(a, b), (a, c), (b, c)])
        self.assertEqual(len(self.g.find_edges("justifies")), 3)
        self.assertEqual({e["dst_id"] for e in self.g.find_edges("justifies", src=a)}, {"b", "c"})
        self.assertEqual({e["src_id"] for e in self.g.find_edges("justifies", dst=c)}, {"a", "b"})
        self.assertEqual(len(self.g.find_edges("justifies", src=a, dst=c)), 1)
        self.assertEqual(len(self.g.find_edges("justifies", project_id="p1")), 3)
        self.assertEqual(len(self.g.find_edges("justifies", project_id=["p2", "p1"])), 3)
        self.assertEqual(self.g.find_edges("justifies", project_id="p2"), [])
        self.assertEqual(len(self.g.find_edges("justifies", limit=2)), 2)
        self.assertEqual(self.g.find_edges("replaces", src=a), [])

    def test_purge_removes_old_tombstones_only(self):
        a, b = ("Memory", "a"), ("Memory", "b")
        self.g.upsert_edge("justifies", a, b)
        self.g.upsert_edge("contradicts", ("Memory", "b"), ("Memory", "c"))
        self.g.mark_deleted("Memory", "a")
        self.g.mark_edge_deleted("contradicts", ("Memory", "b"), ("Memory", "c"))
        self.time.advance(days=100)
        self.g.mark_deleted("Memory", "g")                                   # fresh tombstone
        self.assertEqual(self.g.purge_deleted(older_than_days=90), 2)        # node a and the contradicts edge
        self.assertIsNone(self.g.get_node("Memory", "a", include_deleted=True))
        self.assertEqual(self.g.find_edges("justifies", include_deleted=True), [])   # went with its node
        self.assertEqual(self.g.find_edges("contradicts", include_deleted=True), [])
        self.assertIsNotNone(self.g.get_node("Memory", "g", include_deleted=True))
        self.assertEqual(self.ids(), ["b", "c"])
        self.assertEqual(self.g.purge_deleted(older_than_days=90), 0)
        self.assertEqual(self.g.purge_deleted(older_than_days=0), 1)

    def test_purge_keeps_a_deletion_the_server_has_not_confirmed(self):
        self.g.mark_sent([self.g.get_node("Memory", "b")], [11])
        self.g.mark_deleted("Memory", "b")
        self.time.advance(days=200)
        self.assertEqual(self.g.purge_deleted(90), 0)
        self.g.mark_sent([self.g.get_node("Memory", "b", include_deleted=True)], [12])
        self.assertEqual(self.g.purge_deleted(90), 1)

    def test_stats(self):
        self.g.upsert_edge("justifies", ("Memory", "a"), ("Memory", "b"))
        self.g.mark_sent([self.g.get_node("Memory", "c")], [1])
        self.g.mark_deleted("Memory", "b")
        stats = self.g.stats()
        self.assertEqual(stats["nodes"]["Memory"], {
            "p1": {"alive": 1, "deleted": 1, "unsent": 2}, "p2": {"alive": 1, "deleted": 0, "unsent": 0},
            "": {"alive": 1, "deleted": 0, "unsent": 1}})
        self.assertEqual(stats["nodes"]["CodeSymbol"], {})
        self.assertEqual(stats["edges"]["justifies"], {"p1": {"alive": 1, "deleted": 0, "unsent": 1}})
        self.assertEqual(set(stats["nodes"]), set(memory_store.NODE_TABLES))
        self.assertEqual(set(stats["edges"]), set(memory_store.EDGE_KINDS))
        self.assertEqual((stats["clock"], stats["schema_version"]), (self.g.clock, memory_store.SCHEMA_VERSION))


class SyncTest(StoreCase):
    def remote(self, node_id="m1", version=1, **fields):
        return {"type": "node", "table": "Memory", "id": node_id, "version": version, "server_pos": version * 10,
                "title": "vom Server", "author": "kollegin", "visibility": "team", "created_at": "2025-05-05T00:00:00.000000Z",
                "updated_at": "2025-05-06T00:00:00.000000Z", **fields}

    def test_unsent_and_mark_sent(self):
        self.g.upsert_node("Memory", "m1", {"visibility": "team"})
        self.g.upsert_node("Memory", "m2")
        self.g.upsert_edge("replaces", ("Memory", "m2"), ("Memory", "m1"))
        self.g.mark_deleted("Memory", "m2")
        pending = self.g.unsent()
        self.assertEqual([(i["type"], i["version"]) for i in pending], [("node", 1), ("edge", 3), ("node", 4)])
        self.assertTrue(pending[2]["deleted_at"])
        self.assertEqual(len(self.g.unsent(limit=2)), 2)
        self.assertEqual([i["id"] for i in self.g.unsent(visibility="team")], ["m1"])
        with self.assertRaises(StoreError):
            self.g.unsent(visibility="public")
        self.assertEqual(self.g.max_server_pos(), 0)
        json.dumps(pending)                                             # items are plain data

        self.g.upsert_node("Memory", "m1", {"title": "inzwischen geändert"})    # version 5, after the send
        self.assertEqual(self.g.mark_sent(pending, [101, 102, 103]), 2)
        self.assertEqual([(i["id"], i["version"], i["server_pos"]) for i in self.g.unsent()], [("m1", 5, 101)])
        self.assertEqual(self.g.max_server_pos(), 103)
        edge = self.g.get_edge("replaces", ("Memory", "m2"), ("Memory", "m1"))
        self.assertEqual((edge["unsent"], edge["server_pos"], edge["version"]), (False, 102, 3))
        self.assertEqual(self.g.clock, 5)                               # confirming is not a change
        with self.assertRaises(StoreError):
            self.g.mark_sent(pending, [1])

    def test_remote_row_is_stored_as_sent(self):
        self.assertEqual(self.g.apply_remote(self.remote(version=7, tags=["t"])), "applied")
        node = self.g.get_node("Memory", "m1")
        self.assertEqual((node["title"], node["author"], node["version"], node["server_pos"], node["unsent"], node["tags"]),
                         ("vom Server", "kollegin", 7, 70, False, ["t"]))
        self.assertEqual((node["created_at"], node["updated_at"]), ("2025-05-05T00:00:00.000000Z", "2025-05-06T00:00:00.000000Z"))
        self.assertEqual(self.g.unsent(), [])
        self.assertEqual(self.g.clock, 7)
        self.assertEqual(self.g.upsert_node("Memory", "m2")["version"], 8)      # local writes continue after it
        self.assertEqual(self.g.max_server_pos(), 70)

    def test_conflict_higher_version_wins(self):
        self.g.upsert_node("Memory", "m1", {"title": "lokal 1"})
        self.g.upsert_node("Memory", "m1", {"title": "lokal 2"})
        self.g.upsert_node("Memory", "m1", {"title": "lokal 3"})                # version 3
        self.assertEqual(self.g.apply_remote(self.remote(version=2)), "stale")
        node = self.g.get_node("Memory", "m1")
        self.assertEqual((node["title"], node["version"], node["unsent"]), ("lokal 3", 3, True))
        self.assertEqual(self.g.apply_remote(self.remote(version=4)), "applied")
        node = self.g.get_node("Memory", "m1")
        self.assertEqual((node["title"], node["version"], node["unsent"]), ("vom Server", 4, False))

    def test_conflict_equal_versions_remote_wins(self):
        self.g.upsert_node("Memory", "m1", {"title": "lokal"})
        self.assertEqual(self.g.apply_remote(self.remote(version=1)), "applied")
        node = self.g.get_node("Memory", "m1")
        self.assertEqual((node["title"], node["version"], node["unsent"]), ("vom Server", 1, False))

    def test_stale_remote_still_advances_the_clock(self):
        self.g.apply_remote(self.remote("a", version=50))
        self.g.upsert_node("Memory", "a", {"title": "lokal"})                   # 51
        self.assertEqual(self.g.apply_remote(self.remote("a", version=50)), "stale")
        self.assertEqual(self.g.apply_remote(self.remote("b", version=3)), "applied")
        self.assertEqual(self.g.clock, 51)
        self.g.close()
        self.assertEqual(self.open().clock, 51)

    def test_remote_tombstone_and_revival(self):
        self.g.upsert_node("Memory", "m1", {"title": "lokal"})
        self.assertEqual(self.g.apply_remote(self.remote(version=2, deleted_at="2026-01-01T00:00:00.000000Z")), "applied")
        self.assertIsNone(self.g.get_node("Memory", "m1"))
        self.assertEqual(self.g.unsent(), [])
        self.assertEqual(self.g.apply_remote(self.remote(version=3)), "applied")
        self.assertEqual(self.g.get_node("Memory", "m1")["deleted_at"], "")

    def test_remote_edges(self):
        edge = {"type": "edge", "kind": "contradicts", "src_table": "Memory", "src_id": "m1", "dst_table": "Memory",
                "dst_id": "m2", "version": 9, "server_pos": 90, "project_id": "p1"}
        self.assertEqual(self.g.apply_remote(edge), "dangling")
        self.assertEqual(self.g.clock, 9)
        counts = self.g.apply_remote_many([edge, self.remote("m1", 4), self.remote("m2", 5), self.remote("m2", 3)])
        self.assertEqual(counts, {"applied": 3, "stale": 1, "dangling": 0})
        stored = self.g.get_edge("contradicts", ("Memory", "m1"), ("Memory", "m2"))
        self.assertEqual((stored["version"], stored["server_pos"], stored["unsent"], stored["project_id"]), (9, 90, False, "p1"))
        self.assertEqual(stored["id"], memory_store.edge_id("contradicts", ("Memory", "m1"), ("Memory", "m2")))
        self.g.upsert_edge("contradicts", ("Memory", "m1"), ("Memory", "m2"), {"author": "ich"})     # 10
        self.assertEqual(self.g.apply_remote(edge), "stale")
        self.assertEqual(self.g.apply_remote({**edge, "version": 10, "author": "sie"}), "applied")
        self.assertEqual(self.g.get_edge("contradicts", ("Memory", "m1"), ("Memory", "m2"))["author"], "sie")
        self.assertEqual(len(self.g.find_edges("contradicts", include_deleted=True)), 1)

    def test_malformed_remote_rows_are_refused(self):
        for item in ({"type": "node", "table": "Nope", "id": "x"}, {"type": "row"}, "text",
                     {"type": "node", "table": "Memory", "id": "x", "version": "drei"},
                     {"type": "node", "table": "Memory", "id": "x", "kind": "gossip"},
                     {"type": "edge", "kind": "calls", "src_table": "Memory", "src_id": "a", "dst_table": "Memory", "dst_id": "b"}):
            with self.assertRaises(StoreError):
                self.g.apply_remote(item)
        self.assertEqual(self.g.find_nodes("Memory", include_deleted=True), [])


class ProjectAndExportTest(StoreCase):
    def fill(self):
        """Two projects with an anchored entry each, a global entry, and edges across the scopes."""
        for pid in ("p1", "p2"):
            self.g.upsert_node("Project", pid, {"name": pid.upper()})
            self.g.upsert_node("CodeFile", memory_store.file_id(pid, "src/a.py"), {"project_id": pid, "path": "src/a.py"})
            self.g.upsert_node("Memory", f"m-{pid}", {"project_id": pid, "kind": "decision", "title": f"Entscheidung {pid}",
                                                     "tags": ["x", "ü"]})
            self.g.upsert_edge("anchored_at", ("Memory", f"m-{pid}"), ("CodeFile", memory_store.file_id(pid, "src/a.py")))
        self.g.upsert_edge("depends_on", ("Project", "p1"), ("Project", "p2"))
        self.g.upsert_node("Memory", "m-global", {"kind": "convention", "title": "gilt überall"})
        self.g.upsert_edge("anchored_at", ("Memory", "m-global"), ("CodeFile", memory_store.file_id("p1", "src/a.py")))
        self.g.upsert_edge("justifies", ("Memory", "m-p1"), ("Memory", "m-global"))          # p1 -> global
        self.g.upsert_edge("justifies", ("Memory", "m-global"), ("Memory", "m-p2"), {"project_id": "p1"})
        self.g.upsert_node("Memory", "m-dead", {"project_id": "p2", "title": "weg"})
        self.g.mark_deleted("Memory", "m-dead")
        self.g.mark_sent([self.g.get_node("Memory", "m-p2")], [77])

    def snapshot(self, g):
        nodes = [n for t in memory_store.NODE_TABLES for n in g.find_nodes(t, include_deleted=True, order_by="id")]
        edges = [e for k in memory_store.EDGE_KINDS for e in g.find_edges(k, include_deleted=True)]
        return nodes, sorted(edges, key=lambda e: e["id"])

    def test_delete_project_leaves_the_rest_intact(self):
        self.fill()
        before_p2 = [n for n in self.snapshot(self.g)[0] if n["project_id"] == "p2" or n["id"] in ("p2", "m-global")]
        removed = self.g.delete_project("p1")
        self.assertEqual(removed, {"nodes": 3, "edges": 3})             # file, entry and the Project node
        nodes, edges = self.snapshot(self.g)
        self.assertEqual([n for n in nodes if n["project_id"] == "p1" or n["id"] == "p1"], [])
        self.assertEqual([n for n in nodes if n["project_id"] == "p2" or n["id"] in ("p2", "m-global")], before_p2)
        self.assertEqual([e for e in edges if e["project_id"] == "p1"], [])
        self.assertEqual(self.g.find_edges("depends_on"), [])
        self.assertEqual([e["src_id"] for e in self.g.find_edges("anchored_at")], ["m-p2"])    # m-global's anchor went with the file
        self.assertEqual(self.g.find_edges("justifies"), [])            # one ended in p1, one belonged to p1
        self.assertEqual(self.g.delete_project("p1"), {"nodes": 0, "edges": 0})
        with self.assertRaises(StoreError):
            self.g.delete_project("")
        self.assertIsNotNone(self.g.get_node("Memory", "m-global"))

    def test_export_import_round_trip(self):
        self.fill()
        target = self.tmp / "out" / "memory.jsonl"
        counts = self.g.export(target)
        nodes, edges = self.snapshot(self.g)
        self.assertEqual(counts, {"nodes": len(nodes), "edges": len(edges)})
        lines = [json.loads(line) for line in target.read_text(encoding="utf-8").splitlines()]
        self.assertEqual((lines[0]["type"], lines[0]["format"], lines[0]["schema_version"]),
                         ("header", "codeparsec-memory", memory_store.SCHEMA_VERSION))
        self.assertEqual(len(lines), 1 + len(nodes) + len(edges))
        self.assertIn("gilt überall", target.read_text(encoding="utf-8"))
        self.assertEqual(list(target.parent.iterdir()), [target])

        other = self.open(self.tmp / "copy" / "m.sqlite3")
        self.assertEqual(other.import_(target), {"nodes": len(nodes), "edges": len(edges), "stale": 0, "dangling": 0})
        self.assertEqual(self.snapshot(other), (nodes, edges))          # tombstone, versions, unsent, server_pos
        self.assertEqual(other.clock, self.g.clock)
        self.assertEqual(other.max_server_pos(), 77)
        self.assertEqual(other.stats()["nodes"], self.g.stats()["nodes"])
        self.assertEqual(other.import_(target)["stale"], 0)             # again: ties go to the import, nothing doubles
        self.assertEqual(self.snapshot(other), (nodes, edges))

    def test_import_into_existing_database_resolves_per_row(self):
        self.fill()
        target = self.tmp / "memory.jsonl"
        self.g.export(target)
        self.g.upsert_node("Memory", "m-p1", {"title": "lokal neuer"})
        self.g.upsert_node("Memory", "m-extra", {"title": "nur hier"})
        counts = self.g.import_(target)
        self.assertEqual(counts["stale"], 1)
        self.assertEqual(self.g.get_node("Memory", "m-p1")["title"], "lokal neuer")
        self.assertEqual(self.g.get_node("Memory", "m-extra")["title"], "nur hier")

    def test_export_of_one_project(self):
        self.fill()
        target = self.tmp / "p1.jsonl"
        counts = self.g.export(target, project_id="p1")
        lines = [json.loads(line) for line in target.read_text(encoding="utf-8").splitlines()][1:]
        exported_nodes = [i for i in lines if i["type"] == "node"]
        self.assertTrue(all(n["project_id"] == "p1" or (n["table"], n["id"]) == ("Project", "p1") for n in exported_nodes))
        self.assertIn(("Project", "p1"), {(n["table"], n["id"]) for n in exported_nodes})
        self.assertEqual(counts["nodes"], 3)
        other = self.open(self.tmp / "copy" / "m.sqlite3")
        result = other.import_(target)
        self.assertEqual(result["nodes"], counts["nodes"])
        self.assertEqual(result["dangling"], 3)     # the three edges to or from the global entry
        self.assertEqual(other.find_edges("depends_on"), [])    # between Project nodes: part of global memory
        self.assertEqual(result["edges"] + result["dangling"], counts["edges"])
        self.assertEqual([e["src_id"] for e in other.find_edges("anchored_at")], ["m-p1"])

        only_global = self.tmp / "global.jsonl"
        self.assertEqual(self.g.export(only_global, project_id="")["nodes"], 3)   # two Project nodes and one entry

    def test_broken_import_file(self):
        bad = self.tmp / "bad.jsonl"
        bad.write_text('{"type": "header", "format": "etwas anderes"}\n', encoding="utf-8")
        with self.assertRaises(StoreError):
            self.g.import_(bad)
        bad.write_text('{"type": "node", "table": "Memory", "id": "ok", "version": 1}\nkein json\n', encoding="utf-8")
        with self.assertRaises(StoreError) as caught:
            self.g.import_(bad)
        self.assertIn("line 2", str(caught.exception))

    def test_export_of_the_former_format_is_read(self):
        old = self.tmp / "old.jsonl"
        old.write_text('{"type": "header", "format": "codeparsec-graph", "format_version": 1}\n'
                       '{"type": "node", "table": "Memory", "id": "alt", "version": 4, "title": "von früher"}\n', encoding="utf-8")
        self.assertEqual(self.g.import_(old)["nodes"], 1)
        self.assertEqual(self.g.get_node("Memory", "alt")["title"], "von früher")


class SpeedTest(StoreCase):
    def test_batches_are_fast_enough(self):
        count = 3000
        rows = [{"id": f"m{i}", "project_id": "p1", "title": f"Eintrag {i}", "text": "x" * 200, "tags": ["a", f"t{i % 7}"]}
                for i in range(count)]
        links = [(("Memory", f"m{i}"), ("Memory", f"m{(i * 7 + 1) % count}")) for i in range(count)]

        started = time.perf_counter()
        self.assertEqual(self.g.upsert_nodes("Memory", rows), count)
        self.assertEqual(self.g.upsert_edges("justifies", links), count)
        insert = time.perf_counter() - started

        started = time.perf_counter()
        self.assertEqual(self.g.upsert_nodes("Memory", rows), 0)            # nothing changed, nothing written
        self.assertEqual(self.g.upsert_edges("justifies", links), 0)
        unchanged = time.perf_counter() - started
        self.assertEqual(self.g.clock, 2 * count)

        started = time.perf_counter()
        for i in range(50):
            self.g.upsert_node("Memory", f"m{i}", {"title": f"Neu {i}"})
        single = (time.perf_counter() - started) / 50

        started = time.perf_counter()
        loaded = self.g.find_nodes("Memory", project_id=["p1", ""], include_deleted=True)
        load_all = time.perf_counter() - started
        self.assertEqual(len(loaded), count)

        if os.environ.get("CODEPARSEC_TEST_TIMINGS"):
            print(f"\n  insert {count} + {count}: {insert:.2f} s; unchanged again: {unchanged:.2f} s; "
                  f"single upsert: {single * 1000:.1f} ms; load all: {load_all * 1000:.1f} ms")
        self.assertLess(insert, 10)
        self.assertLess(unchanged, 10)
        self.assertLess(single, 0.25)
        self.assertLess(load_all, 2)


# ---------------------------------------------------------------------------
# taking over the former Ladybug database
# ---------------------------------------------------------------------------

_OLD_DDL = (
    "CREATE NODE TABLE Meta(`key` STRING PRIMARY KEY, `value` STRING)",
    "CREATE NODE TABLE Memory(`id` STRING PRIMARY KEY, `project_id` STRING, `kind` STRING, `title` STRING, `text` STRING, "
    "`tags` STRING[], `version` INT64, `unsent` BOOL, `server_pos` INT64, `deleted_at` STRING, `created_at` STRING)",
    "CREATE NODE TABLE Project(`id` STRING PRIMARY KEY, `project_id` STRING, `name` STRING, `version` INT64)",
    "CREATE NODE TABLE CodeFile(`id` STRING PRIMARY KEY, `project_id` STRING, `path` STRING, `version` INT64)",
    "CREATE NODE TABLE CodeSymbol(`id` STRING PRIMARY KEY, `project_id` STRING, `path` STRING, `name` STRING, `version` INT64)",
    "CREATE NODE TABLE CodeModule(`id` STRING PRIMARY KEY, `project_id` STRING, `name` STRING, `version` INT64)",
    "CREATE REL TABLE anchored_at(FROM Memory TO CodeFile, FROM Memory TO CodeSymbol, `id` STRING, `project_id` STRING, "
    "`anchor_hash` STRING, `version` INT64, `deleted_at` STRING)",
    "CREATE REL TABLE replaces(FROM Memory TO Memory, `id` STRING, `project_id` STRING, `version` INT64)",
    "CREATE REL TABLE justifies(FROM Memory TO Memory, FROM Memory TO CodeModule, `id` STRING, `project_id` STRING, `version` INT64)",
    "CREATE REL TABLE depends_on(FROM Project TO Project, `id` STRING, `project_id` STRING, `version` INT64)",
    "CREATE REL TABLE calls(FROM CodeSymbol TO CodeSymbol, `id` STRING, `project_id` STRING, `version` INT64)",
)

_OLD_ROWS = (
    "CREATE (:Meta {`key`: 'clock', `value`: '40'})",
    "CREATE (:Meta {`key`: 'schema_version', `value`: '2'})",
    "CREATE (:Meta {`key`: 'code_index_removed', `value`: '1'})",
    "CREATE (:Meta {`key`: 'team_note', `value`: 'kept'})",
    "CREATE (:Memory {`id`: 'm1', `project_id`: 'p1', `kind`: 'decision', `title`: 'Retry', `text`: 'Retry with backoff.', "
    "`tags`: ['net'], `version`: 5, `unsent`: true, `server_pos`: 0, `deleted_at`: '', `created_at`: '2025-01-01T00:00:00.000000Z'})",
    "CREATE (:Memory {`id`: 'm2', `project_id`: 'p1', `title`: 'Old', `version`: 6, `unsent`: false, `server_pos`: 3, "
    "`deleted_at`: '2025-02-01T00:00:00.000000Z'})",
    "CREATE (:Memory {`id`: 'g1', `project_id`: '', `kind`: 'convention', `title`: 'Global', `version`: 7})",
    "CREATE (:Project {`id`: 'p1', `project_id`: '', `name`: 'P1', `version`: 1})",
    "CREATE (:Project {`id`: 'p2', `project_id`: '', `name`: 'P2', `version`: 2})",
    "CREATE (:CodeFile {`id`: 'f-anchored', `project_id`: 'p1', `path`: 'src/net.py', `version`: 2})",
    "CREATE (:CodeFile {`id`: 'f-plain', `project_id`: 'p1', `path`: 'src/other.py', `version`: 2})",
    "CREATE (:CodeSymbol {`id`: 's-old', `project_id`: 'p1', `path`: 'src/net.py', `name`: 'RetryPolicy', `version`: 3})",
    "CREATE (:CodeSymbol {`id`: 's-callee', `project_id`: 'p1', `path`: 'src/net.py', `name`: 'send', `version`: 3})",
    "CREATE (:CodeModule {`id`: 'mod', `project_id`: 'p1', `name`: 'net', `version`: 3})",
)

_OLD_EDGES = (
    ("Memory", "m1", "anchored_at", "CodeFile", "f-anchored", "{`project_id`: 'p1', `anchor_hash`: 'h', `version`: 8, `deleted_at`: ''}"),
    ("Memory", "m1", "anchored_at", "CodeSymbol", "s-old", "{`project_id`: 'p1', `version`: 9}"),
    ("Memory", "m1", "replaces", "Memory", "m2", "{`project_id`: 'p1', `version`: 10}"),
    ("Memory", "m2", "justifies", "CodeModule", "mod", "{`project_id`: 'p1', `version`: 11}"),
    ("Project", "p1", "depends_on", "Project", "p2", "{`project_id`: '', `version`: 12}"),
    ("CodeSymbol", "s-old", "calls", "CodeSymbol", "s-callee", "{`project_id`: 'p1', `version`: 13}"),
)


def make_old_database(folder: Path) -> None:
    """A small database in the former Ladybug layout (only some of the columns, as an older version had)."""
    module = ladybug_migration.load_ladybug()
    folder.mkdir(parents=True, exist_ok=True)
    db = module.Database(str(folder / ladybug_migration.OLD_FILE_NAME))
    conn = module.Connection(db)
    try:
        for statement in (*_OLD_DDL, *_OLD_ROWS):
            conn.execute(statement)
        for src_table, src, kind, dst_table, dst, props in _OLD_EDGES:
            conn.execute(f"MATCH (a:{src_table} {{`id`: '{src}'}}), (b:{dst_table} {{`id`: '{dst}'}}) "
                         f"CREATE (a)-[:{kind} {props}]->(b)")
    finally:
        conn.close()
        db.close()


class MigrationTest(StoreCase):
    def test_no_old_database(self):
        self.assertEqual(ladybug_migration.migrate(self.g), "none")
        self.assertIsNone(self.g.get_meta(ladybug_migration.MARKER))
        self.assertEqual(self.g.clock, 0)
        self.assertFalse(paths.graph_dir().exists())

    def test_without_ladybug_the_old_folder_stays_and_memory_starts_empty(self):
        old = paths.graph_dir()
        old.mkdir(parents=True)
        (old / ladybug_migration.OLD_FILE_NAME).write_bytes(b"old")
        unavailable = ladybug_migration.LadybugUnavailable("No module named 'ladybug'")
        with mock.patch.object(ladybug_migration, "load_ladybug", side_effect=unavailable), \
                self.assertLogs("codeparsec.store", level="WARNING") as logged:
            self.assertEqual(ladybug_migration.migrate(self.g), "unavailable")
        self.assertIn("tries again", logged.output[0])
        self.assertTrue((old / ladybug_migration.OLD_FILE_NAME).exists())
        self.assertIsNone(self.g.get_meta(ladybug_migration.MARKER))
        self.assertEqual(self.g.find_nodes("Memory", include_deleted=True), [])

    def test_folder_left_from_an_earlier_takeover_is_renamed(self):
        old = paths.graph_dir()
        old.mkdir(parents=True)
        (old / ladybug_migration.OLD_FILE_NAME).write_bytes(b"old")
        self.g.set_meta(ladybug_migration.MARKER, "earlier")
        with mock.patch.object(ladybug_migration, "load_ladybug", side_effect=AssertionError("not needed")):
            self.assertEqual(ladybug_migration.migrate(self.g), "renamed")
        self.assertFalse(old.exists())
        self.assertTrue((old.with_name("graph.migrated") / ladybug_migration.OLD_FILE_NAME).exists())

    def test_openssl_folder_can_be_set(self):
        with mock.patch.dict(os.environ, {ladybug_migration.OPENSSL_ENV: "X:\\nirgends"}):
            self.assertEqual(ladybug_migration._openssl_dir(), Path("X:\\nirgends"))

    @needs_ladybug
    def test_memory_is_taken_over_once(self):
        from codeparsec.engine.memory import entries
        old = paths.graph_dir()
        make_old_database(old)
        self.assertEqual(ladybug_migration.migrate(self.g), "migrated")

        self.assertEqual(self.g.node_ids("Memory", "p1", include_deleted=True), ["m1", "m2"])
        self.assertEqual(self.g.node_ids("Memory", ""), ["g1"])
        m1 = self.g.get_node("Memory", "m1")
        self.assertEqual((m1["kind"], m1["title"], m1["tags"], m1["version"], m1["unsent"], m1["created_at"], m1["visibility"]),
                         ("decision", "Retry", ["net"], 5, True, "2025-01-01T00:00:00.000000Z", "private"))
        m2 = self.g.get_node("Memory", "m2", include_deleted=True)
        self.assertEqual((m2["deleted_at"], m2["server_pos"], m2["unsent"], m2["kind"]),
                         ("2025-02-01T00:00:00.000000Z", 3, False, "insight"))
        self.assertEqual(self.g.node_ids("Project", ""), ["p1", "p2"])
        self.assertEqual(self.g.node_ids("CodeFile", "p1"), ["f-anchored"])         # unanchored code rows stay behind
        self.assertEqual(self.g.node_ids("CodeSymbol", "p1"), ["s-old"])
        anchors = self.g.find_edges("anchored_at", src=("Memory", "m1"))
        self.assertEqual({(e["dst_table"], e["dst_id"], e["anchor_hash"]) for e in anchors},
                         {("CodeFile", "f-anchored", "h"), ("CodeSymbol", "s-old", "")})
        self.assertEqual(anchors[0]["id"], memory_store.edge_id("anchored_at", ("Memory", "m1"),
                                                                (anchors[0]["dst_table"], anchors[0]["dst_id"])))
        self.assertEqual(len(self.g.find_edges("replaces")), 1)
        self.assertEqual(len(self.g.find_edges("depends_on")), 1)
        self.assertEqual(self.g.find_edges("justifies", include_deleted=True), [])  # it pointed to a code module
        self.assertEqual(self.g.clock, 40)
        self.assertEqual(self.g.get_meta("team_note"), "kept")
        self.assertIsNone(self.g.get_meta("code_index_removed"))
        self.assertTrue(self.g.get_meta(ladybug_migration.MARKER))
        self.assertFalse(old.exists())
        self.assertTrue((old.with_name("graph.migrated") / ladybug_migration.OLD_FILE_NAME).exists())

        snap = entries.Snapshot(self.g, "p1")                     # an old symbol anchor still shows its symbol
        self.assertEqual(sorted((a.table, a.path, a.symbol) for a in snap.entries["m1"].anchors),
                         [("CodeFile", "src/net.py", ""), ("CodeSymbol", "src/net.py", "RetryPolicy")])
        self.assertEqual(self.g.upsert_node("Memory", "m3")["version"], 41)
        self.assertEqual(ladybug_migration.migrate(self.g), "none")

    @needs_ladybug
    def test_engine_takes_over_on_first_open_and_removes_code_index_files(self):
        from codeparsec.engine import state
        make_old_database(paths.graph_dir())
        plugin_data = mock.patch.dict(os.environ)
        plugin_data.start()
        self.addCleanup(plugin_data.stop)
        os.environ.pop("CLAUDE_PLUGIN_DATA", None)                         # keeps the cache inside the temporary home
        leftovers = state.code_index_leftovers()
        for folder in leftovers:
            (folder / "sub").mkdir(parents=True)
            (folder / "sub" / "x.sqlite").write_text("x", encoding="utf-8")
        self.assertTrue(all(str(folder).startswith(str(self.tmp)) for folder in leftovers))
        self.g.close()
        engine = state.Engine()
        try:
            opened = engine.store()
            self.assertIsNotNone(opened, engine.store_error)
            self.assertEqual(opened.node_ids("Memory", "p1"), ["m1"])
            self.assertFalse(any(folder.exists() for folder in leftovers))
            self.assertFalse(paths.graph_dir().exists())
        finally:
            engine.close_store()


if __name__ == "__main__":
    unittest.main()
