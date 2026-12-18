"""bench/run.py with a real project as source, and the measurements per run."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))

import run  # noqa: E402


class SourceTreeTest(unittest.TestCase):
    def test_changes_by_hash_and_lazy_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, work = Path(tmp) / "src", Path(tmp) / "work"
            (src / "a").mkdir(parents=True)
            (src / "a" / "x.cs").write_bytes(b"class X {}\n")
            (src / "lib.dll").write_bytes(b"\x00\xff binary")
            (src / ".git").mkdir()
            (src / ".git" / "HEAD").write_text("ref", encoding="utf-8")
            tree = run.SourceTree(src, run.snapshot(src))
            self.assertEqual(sorted(tree), ["a/x.cs", "lib.dll"])               # .git is left out
            self.assertEqual(tree["a/x.cs"], "class X {}\n")
            import shutil
            shutil.copytree(src, work)
            self.assertEqual(run.source_changes(tree, work), {})
            (work / "a" / "x.cs").write_text("class Y {}\n", encoding="utf-8")
            (work / "lib.dll").unlink()
            (work / "new.txt").write_text("n", encoding="utf-8")
            (work / "obj").mkdir()
            (work / "obj" / "restore.json").write_text("{}", encoding="utf-8")   # build output does not count
            self.assertEqual(run.source_changes(tree, work), {"a/x.cs": "modified", "lib.dll": "deleted", "new.txt": "added"})


class FeatureTest(unittest.TestCase):
    def test_features_of_events(self):
        events = [
            {"t": 1, "event": "code_outline", "raw_chars": 4000, "out_chars": 400},
            {"t": 1, "event": "command", "name": "code", "ms": 12.5},
            {"t": 2, "event": "compress", "before": 10000, "after": 2000},
            {"t": 3, "event": "auto_search", "chars": 400, "ms": 1},
            {"t": 3, "event": "command", "name": "memory", "sub": "search", "ms": 7},
            {"t": 4, "event": "hook", "name": "PostToolUse", "ms": 3.5},
            {"t": 4, "event": "guard_turn_away", "size": 50000},
        ]
        f = run.features_of(events)
        self.assertEqual(f["code"], {"calls": 1, "raw_chars": 4000, "out_chars": 400, "saved_tokens": 900, "ms": 12.5})
        self.assertEqual(f["compress"]["saved_tokens"], 2000)
        self.assertEqual(f["auto_search"]["saved_tokens"], -100)               # injected text costs
        self.assertEqual(f["memory"]["ms"], 7)
        self.assertEqual((f["hooks"]["calls"], f["hooks"]["ms"]), (1, 3.5))
        self.assertEqual((f["guard"]["calls"], f["guard"]["saved_tokens"]), (1, 0))

    def test_attach_by_time_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            metrics = Path(tmp) / "metrics.jsonl"
            metrics.write_text("\n".join(json.dumps(e) for e in [
                {"t": 5, "event": "compress", "before": 800, "after": 400},      # before the first run: nobody's
                {"t": 11, "event": "compress", "before": 800, "after": 400},
                {"t": 25, "event": "compress", "before": 400, "after": 0},       # after run 1 ended, before run 2: still run 1
                {"t": 31, "event": "code_outline", "raw_chars": 400, "out_chars": 0},
            ]) + "\n", encoding="utf-8")
            records = [{"name": "ohne"}, {"name": "a", "window_start": 10}, {"name": "b", "window_start": 30}]
            run.attach_features(records, metrics)
        self.assertNotIn("features", records[0])
        self.assertEqual(records[1]["features"]["compress"]["saved_tokens"], 200)
        self.assertEqual(records[2]["features"]["code"]["saved_tokens"], 100)


if __name__ == "__main__":
    unittest.main()
