"""Rewriting build and test commands, grouping build messages and search hits, the read guard's reader check."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "lib"))

from codeparsec.core import config, paths  # noqa: E402
from codeparsec.engine import compress, diagnostics, grepgroup, hooks, rewrite  # noqa: E402
from codeparsec.engine.state import Engine  # noqa: E402


class TempHome(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self.addCleanup(self._tmp.cleanup)
        for patcher in (mock.patch.dict(os.environ, {"CODEPARSEC_HOME": str(self.tmp / "home")}),
                        mock.patch.object(Path, "home", lambda: self.tmp / "userhome")):
            patcher.start()
            self.addCleanup(patcher.stop)
        (self.tmp / "userhome").mkdir()
        paths.ensure_dir(paths.data_home())

    def rules(self, deny=(), ask=()):
        folder = self.tmp / "userhome" / ".claude"
        folder.mkdir(exist_ok=True)
        (folder / "settings.json").write_text(json.dumps({"permissions": {"deny": list(deny), "ask": list(ask)}}), encoding="utf-8")


class RewriteTest(TempHome):
    def rw(self, command, tool="Bash"):
        out = rewrite.rewrite(tool, {"command": command, "description": "d", "timeout": 5}, str(self.tmp))
        return out and out["command"]

    def test_plain_build_and_test_commands_are_rewritten(self):
        self.assertEqual(self.rw("dotnet test --filter Foo"), "codeparsec run -- dotnet test --filter Foo")
        self.assertEqual(self.rw("cd src && npm test"), "cd src && codeparsec run -- npm test")
        self.assertEqual(self.rw("python -m pytest -q", "PowerShell"), "codeparsec run -- python -m pytest -q")
        self.assertEqual(self.rw("python -m unittest discover -s tests -v 2>&1 | tail -n 400"),
                         "codeparsec run -- python -m unittest discover -s tests -v")
        self.assertEqual(self.rw("dotnet build 2>&1 | Select-Object -Last 30", "PowerShell"), "codeparsec run -- dotnet build")
        out = rewrite.rewrite("Bash", {"command": "cargo build", "description": "d", "timeout": 5}, str(self.tmp))
        self.assertEqual((out["description"], out["timeout"]), ("d", 5))          # the whole input is kept

    def test_anything_else_stays_as_it_is(self):
        for command in ("dotnet test | grep FAIL", "npm test > out.txt", "git status", "pytest; echo done",
                        "codeparsec run -- pytest", "echo $(pytest)", "dotnet test && dotnet build", "dotnet --info"):
            self.assertIsNone(self.rw(command), command)

    def test_a_deny_or_ask_rule_for_the_program_stops_the_rewrite(self):
        self.rules(deny=["Bash(dotnet test:*)"])
        self.assertIsNone(self.rw("dotnet test"))
        self.assertIsNotNone(self.rw("pytest"))
        self.rules(ask=["Bash"])
        self.assertIsNone(self.rw("pytest"))

    def test_the_hook_returns_the_changed_input_without_a_permission_decision(self):
        engine = Engine()
        engine.register("s1", str(self.tmp))
        call = {"session_id": "s1", "tool_name": "Bash", "cwd": str(self.tmp),
                "tool_input": {"command": "pytest -x", "description": "Tests"}}
        self.assertEqual(hooks.pre_tool_use(engine, call), {}, "the http hook never rewrites (auto mode refuses that)")
        on = config.load(None)
        on._values["token_saving"]["rewrite_builds"] = True
        engine.config_for_session = lambda session: on
        answer = hooks.dispatch(engine, "PreToolUseRewrite", call)
        out = answer["hookSpecificOutput"]
        self.assertEqual(out["updatedInput"], {"command": "codeparsec run -- pytest -x", "description": "Tests"})
        self.assertNotIn("permissionDecision", out)
        off = config.load(None)
        off._values["token_saving"]["rewrite_builds"] = False
        engine.config_for_session = lambda session: off
        self.assertEqual(hooks.dispatch(engine, "PreToolUseRewrite", call), {})

    def test_the_command_hook_is_registered_for_the_shells(self):
        data = json.loads((Path(__file__).resolve().parents[1] / "plugin" / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        entry = [e for e in data["hooks"]["PreToolUse"] if e["hooks"][0]["type"] == "command"][0]
        self.assertEqual(entry["matcher"], "Bash|PowerShell")
        self.assertIn("/hook/PreToolUseRewrite", entry["hooks"][0]["command"])
        self.assertIn("|| true", entry["hooks"][0]["command"])                  # no daemon: no error, no change
        self.assertTrue(config.load(None).get("token_saving", "rewrite_builds"))


class GuardReaderCheckTest(TempHome):
    def test_a_code_file_the_outline_cannot_read_passes(self):
        from codeparsec.engine import guard
        cfg = config.load(None)
        good = self.tmp / "Big.cs"
        good.write_text("namespace A { public class B {\n" + "".join(f"  public void M{i}() {{ }}\n" for i in range(800)) + "} }\n",
                        encoding="utf-8")
        empty = self.tmp / "Empty.cs"
        empty.write_text("// nur Kommentar\n" * 2000, encoding="utf-8")
        self.assertIsNotNone(guard.check(guard.GuardState(), cfg, "Read", {"file_path": str(good)}, str(self.tmp)))
        self.assertIsNone(guard.check(guard.GuardState(), cfg, "Read", {"file_path": str(empty)}, str(self.tmp)))


class DiagnosticsTest(unittest.TestCase):
    def test_spread_warnings_become_one_line_errors_stay(self):
        lines = ["Build started"]
        lines += [f"src/F{i % 7}.cs({i + 3},9): warning CS0618: 'Foo.Bar{i}' is obsolete [A.csproj]" for i in range(60)]
        lines += ["src/B.cs(5,1): error CS1002: ; expected [A.csproj]"]
        lines += lines[1:20]                                                      # MSBuild repeats them
        lines += ["Build FAILED."]
        out, removed = diagnostics.group(lines)
        self.assertEqual(len([l for l in out if "CS0618" in l]), 1)
        self.assertIn("warning CS0618 ×60 in 7 files", "\n".join(out))
        self.assertIn("src/B.cs(5,1): error CS1002: ; expected [A.csproj]", out)
        self.assertEqual(out[-1], "Build FAILED.")
        self.assertEqual(removed, 59 + 19)

    def test_small_groups_and_other_lines_are_untouched(self):
        lines = ["a.c:1:2: warning: unused variable 'x' [-Wunused-variable]", "hello", "b.py:3:1: E501 line too long"]
        self.assertEqual(diagnostics.group(lines), (lines, 0))

    def test_compress_reports_the_step(self):
        text = "\n".join([f"src/F{i}.cs({i},1): warning CS0168: The variable 'e{i}' is declared but never used" for i in range(80)])
        result = compress.shorten(text, max_chars=6000, max_line=1000)
        self.assertTrue(any("grouped" in s for s in result.steps))


class GrepGroupTest(TempHome):
    def test_paths_become_headings(self):
        text = "\n".join(f"C:\\p\\Assets\\Scripts\\Player{i // 10}.cs:{i}:    Foo({i});" for i in range(30))
        grouped = grepgroup.group(text)
        self.assertEqual(grouped.count("Player0.cs"), 1)
        self.assertIn("C:\\p\\Assets\\Scripts\\Player2.cs\n  20:     Foo(20);", grouped)
        self.assertEqual(grouped.count("Foo("), 30)                              # no hit is lost

    def test_other_shapes_are_left_alone(self):
        self.assertIsNone(grepgroup.group("just some text\nwithout hits\n"))
        self.assertIsNone(grepgroup.group("a.py:1:x\nb.py:2:y"))                 # nothing to save

    def test_grep_tool_output_is_grouped_by_compress(self):
        content = "\n".join(f"C:\\Users\\x\\Project\\Assets\\Scripts\\Gameplay\\Player{i // 20}.cs:{i}:        var value = Compute({i});"
                            for i in range(60))
        out = compress.process(config.load(None), "Grep", {"pattern": "Compute"}, {"mode": "content", "content": content})
        self.assertIn("hits grouped by file", out["content"])
        self.assertEqual(out["content"].count("Player0.cs"), 1)


class LimitedTestOutputTest(TempHome):
    def test_a_tail_after_a_test_command_does_not_make_it_verbatim(self):
        out = "\n".join([f"test_{i} (m.T.test_{i}) ... ok" for i in range(300)] + ["", "Ran 300 tests", "OK"])
        cfg = config.load(None)
        shortened = compress.process(cfg, "Bash", {"command": "python -m unittest -v 2>&1 | tail -n 400"}, {"stdout": out, "stderr": ""})
        self.assertIn("passed tests", shortened["stdout"])
        self.assertIsNone(compress.process(cfg, "Bash", {"command": "cat big.log | tail -n 400"}, {"stdout": out, "stderr": ""}))


if __name__ == "__main__":
    unittest.main()
