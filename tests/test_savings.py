"""What the plugin saved in the last sessions (engine/savings.py)."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "lib"))

from codeparsec.engine import savings  # noqa: E402


def line(kind, ts, content=None, usage=None, mid=None, **extra):
    message = {"content": content if content is not None else "x"}
    if usage is not None:
        message.update(id=mid or f"m{ts}", usage=usage)
    return json.dumps({"type": kind, "timestamp": f"2026-12-{ts}Z", "message": message, **extra}, separators=(",", ":"))


USAGE = {"input_tokens": 10, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 1000, "output_tokens": 20}


class SavingsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self._env = {k: os.environ.get(k) for k in ("CODEPARSEC_HOME", "CODEPARSEC_TRANSCRIPTS", "CLAUDE_PLUGIN_DATA")}
        os.environ["CODEPARSEC_HOME"] = str(self.tmp / "home")
        os.environ["CODEPARSEC_TRANSCRIPTS"] = str(self.tmp / "projects")
        os.environ.pop("CLAUDE_PLUGIN_DATA", None)
        (self.tmp / "projects" / "p").mkdir(parents=True)
        (self.tmp / "home").mkdir()

    def tearDown(self):
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()

    def session(self, name="s1", day="08", result="y" * 2000, command="dotnet build", **extra):
        rows = [
            line("user", f"{day}T10:00:00", "Please check the build", cwd="C:/work/Demo"),
            line("assistant", f"{day}T10:00:05", [{"type": "text", "text": "a"}], USAGE, mid="a1"),
            line("assistant", f"{day}T10:00:06", [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": command}}],
                 USAGE, mid="a1"),                                                       # same message, streamed
            line("user", f"{day}T10:00:08", [{"type": "tool_result", "tool_use_id": "t1", "content": result, **extra}]),
            line("assistant", f"{day}T10:00:20", [{"type": "text", "text": "b"}], USAGE, mid="a2"),
            line("assistant", f"{day}T10:00:30", [{"type": "text", "text": "c"}], USAGE, mid="a3"),
            json.dumps({"type": "system", "subtype": "compact_boundary", "timestamp": f"2026-12-{day}T10:01:00Z"}),
            line("assistant", f"{day}T10:02:00", [{"type": "text", "text": "d"}], USAGE, mid="a4"),
            line("assistant", f"{day}T10:02:01", "aside", USAGE, mid="side", isSidechain=True),
        ]
        (self.tmp / "projects" / "p" / f"{name}.jsonl").write_text("\n".join(rows) + "\nnot json\n", encoding="utf-8")

    def measured(self, *events):
        start = {"t": savings.timestamp("2026-12-05T00:00:00Z"), "event": "hook"}
        rows = [start] + [{"t": savings.timestamp(f"2026-12-{ts}Z"), **rest} for ts, rest in events]
        (self.tmp / "home" / "metrics.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    OWN = savings.SKILL_CHARS / 4            # the skill descriptions: 4 calls, a compaction after the third

    def test_a_shortened_output_counts_until_the_compaction(self):
        self.session()
        self.measured(("08T10:00:07", {"event": "compress", "tool": "Bash", "before": 10000, "after": 2000}))
        s, = savings.collect()
        self.assertEqual((s.title, s.project, s.calls), ("Please check the build", "Demo", 4))
        self.assertEqual(s.saved, {"outputs": 2000})
        self.assertAlmostEqual(s.saved_weighted, 2000 * (1.25 + 0.1))        # two calls before the compaction, none after
        self.assertEqual(s.net, 2000 - self.OWN)
        self.assertAlmostEqual(s.actual, 4 * (10 + 125 + 100 + 100))
        self.assertAlmostEqual(savings.share([s]), s.net_weighted / (s.actual + s.net_weighted))

    def test_originals_are_capped_at_what_claude_code_lets_through(self):
        self.session()
        self.measured(("08T10:00:07", {"event": "compress", "tool": "Bash", "before": 800000, "after": 2000}))
        self.assertEqual(savings.collect()[0].saved, {"outputs": 7000})

    def test_events_of_other_calls_do_not_count(self):
        self.session()
        self.measured(("08T10:00:07", {"event": "compress", "tool": "Grep", "before": 10000, "after": 2000}),
                      ("08T10:00:07", {"event": "compress", "tool": "Bash", "before": 10000, "after": 5000}),
                      ("08T11:00:00", {"event": "compress", "tool": "Bash", "before": 10000, "after": 2000}))
        self.assertEqual(savings.collect()[0].saved, {})

    def test_outline_minus_the_symbols_read(self):
        self.session(command="codeparsec code outline A.cs && codeparsec code read A.cs::Run")
        self.measured(("08T10:00:07", {"event": "code_outline", "files": 1, "raw_chars": 20000, "out_chars": 2000}),
                      ("08T10:00:07", {"event": "code_read", "symbols": 1, "out_chars": 6000}))
        self.assertEqual(savings.collect()[0].saved, {"code": 3000})

    def test_a_scaled_image_counts_for_its_read(self):
        self.session(result=[{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "x"}}])
        path = self.tmp / "projects" / "p" / "s1.jsonl"
        path.write_text(path.read_text(encoding="utf-8").replace('"name":"Bash"', '"name":"Read"'), encoding="utf-8")
        self.measured(("08T10:00:07", {"event": "image_scaled", "tokens_before": 4976, "tokens_after": 1843, "tokens_saved": 3133}),
                      ("08T10:00:07", {"event": "code_outline", "files": 1, "raw_chars": 20000, "out_chars": 2000}))
        self.assertEqual(savings.collect()[0].saved, {"images": 3133})              # a reader event of the call is no image

    def test_a_pdf_as_text_counts_for_its_read(self):
        self.session(result="1\t--- page 1 ---")
        path = self.tmp / "projects" / "p" / "s1.jsonl"
        path.write_text(path.read_text(encoding="utf-8").replace('"name":"Bash"', '"name":"Read"'), encoding="utf-8")
        self.measured(("08T10:00:07", {"event": "pdf_text", "pages": 4, "visual_pages": 1, "tokens_before": 7753,
                                       "tokens_after": 1370, "tokens_saved": 6383}))
        self.assertEqual(savings.collect()[0].saved, {"pdf": 6383})

    def test_own_costs_are_taken_off(self):
        self.session(result="x" * 4000, command="codeparsec get 67bf1409")
        self.measured()
        s, = savings.collect()
        self.assertEqual(s.overhead, self.OWN + 1000)
        self.assertLess(s.net, 0)
        self.session(result="CodeParsec: large file (20,000 chars). Use:", is_error=True)
        turned_away, = savings.collect()
        self.assertGreater(turned_away.overhead_weighted, 1110 * 0.1)        # one extra call re-read the context

    def test_subagents_belong_to_their_session(self):
        self.session()
        self.session("x", command="dotnet test")
        sub = self.tmp / "projects" / "p" / "s1" / "subagents"
        sub.mkdir(parents=True)
        (self.tmp / "projects" / "p" / "x.jsonl").replace(sub / "agent-1.jsonl")
        self.measured(("08T10:00:07", {"event": "compress", "tool": "Bash", "before": 10000, "after": 2000}))
        s, = savings.collect()
        self.assertEqual(s.calls, 9)                                          # the subagent file counts its side chain
        self.assertEqual(s.saved, {"outputs": 2000})                          # once, not in both

    def test_report_lists_the_last_sessions_and_caches(self):
        self.assertEqual(savings.report()[0], 1)                              # nothing installed yet
        self.session("s1", "07")
        self.session("s2", "08")
        self.measured(("08T10:00:07", {"event": "compress", "tool": "Bash", "before": 10000, "after": 2000}))
        code, text = savings.report()
        self.assertEqual(code, 0)
        self.assertIn("last 2 sessions", text)
        self.assertNotIn("before", text)
        self.assertIn("last 1 sessions", savings.report(1)[1])
        with mock.patch.object(savings, "read_session", side_effect=AssertionError("cache not used")):
            self.assertEqual(savings.report()[1], text)


if __name__ == "__main__":
    unittest.main()
