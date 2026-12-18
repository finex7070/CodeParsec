"""Archive search, lost bets, the guard's ready command and `codeparsec run`."""
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "lib"))

from codeparsec.core import config, paths  # noqa: E402
from codeparsec.engine import archive, cli, commands, guard, hooks, runner  # noqa: E402
from codeparsec.engine.state import Engine  # noqa: E402


class HomeCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        patcher = mock.patch.dict(os.environ, {"CODEPARSEC_HOME": str(self.tmp / "home")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)
        paths.ensure_dir(paths.data_home())


class ArchiveSearchTest(HomeCase):
    def test_grep_with_context_marks_gaps(self):
        ident = archive.store("\n".join(f"zeile {i}" for i in range(1, 31)).replace("zeile 10", "ERROR hier").replace("zeile 25", "error dort"))
        code, text = archive.command([ident, "--grep", "error", "--context", "1"])
        self.assertEqual(code, 0)
        self.assertIn("9: zeile 9\n10: ERROR hier\n11: zeile 11\n--\n24: zeile 24\n25: error dort", text)

    def test_grep_takes_alternatives_and_falls_back_to_text(self):
        ident = archive.store("alpha\nbeta\ngamma (x\n")
        self.assertIn("2: beta", archive.command([ident, "--grep", "beta|gamma"])[1])
        self.assertIn("3: gamma (x", archive.command([ident, "--grep", "(x"])[1])

    def test_grep_without_id_searches_recent_originals(self):
        archive.store("nichts\n")
        hit = archive.store("eins\nNullReferenceException in Foo\n")
        code, text = archive.command(["--grep", "nullreference"])
        self.assertEqual(code, 0)
        self.assertIn(f"== {hit}", text)
        self.assertNotIn("nichts", text)
        self.assertEqual(archive.command(["--grep", "gibtsnicht"])[0], 1)

    def test_full_fetch_is_only_without_filters(self):
        self.assertEqual(archive.is_full_fetch(["0123abcd"]), ["0123abcd"])
        self.assertEqual(archive.is_full_fetch(["0123abcd", "--grep", "x"]), [])
        self.assertEqual(archive.is_full_fetch(["0123abcd", "--lines", "1-5"]), [])


class LostBetTest(HomeCase):
    def test_a_full_fetch_stops_shortening_the_same_call(self):
        engine = Engine()
        engine.register("s1", str(self.tmp))
        long_output = "\n".join(f"build step {i} compiling module number {i} of the project" for i in range(400))
        data = {"session_id": "s1", "tool_name": "Bash", "tool_input": {"command": "python   build.py"},
                "tool_response": {"stdout": long_output, "stderr": ""}}
        first = hooks.post_tool_use(engine, data)
        updated = first["hookSpecificOutput"]["updatedToolOutput"]["stdout"]
        ident = updated.rsplit("codeparsec get ", 1)[1][:8]
        code, _ = commands.run(engine, ["get", ident, "--grep", "step 3"], str(self.tmp))
        self.assertEqual(code, 0)
        self.assertNotEqual(hooks.post_tool_use(engine, data), {}, "a targeted search is no lost bet")
        commands.run(engine, ["get", ident], str(self.tmp))
        again = dict(data, tool_input={"command": "python build.py"})          # same call, other spacing
        self.assertEqual(hooks.post_tool_use(engine, again), {})
        other = dict(data, tool_input={"command": "python other.py"})
        self.assertNotEqual(hooks.post_tool_use(engine, other), {})


class GuardReadyCommandTest(unittest.TestCase):
    def test_the_ready_command_stands_on_its_own_line(self):
        for kind, start in (("code", "codeparsec code outline"), ("data", "codeparsec data"), ("log", "codeparsec logs")):
            text = guard._reason(guard.Target(Path("C:/p/Big File.cs"), kind, ".cs"), 40000, "Read")
            second = text.split("\n")[1].strip()
            self.assertTrue(second.startswith(start), text)
            self.assertTrue(second.endswith('Big File.cs"'), second)


class RunnerTest(HomeCase):
    def test_condense_keeps_errors_with_context_summary_and_end(self):
        lines = [f"Compiling unit {i}" for i in range(200)]
        lines[50] = "src/A.cs(12,5): error CS1002: ; expected"
        lines[120] = "Build summary: 1 errors, 0 warnings"
        shown, hidden = runner.condense("\n".join(lines), 1, max_chars=6000, max_line=1000)
        self.assertIn("Compiling unit 49\nsrc/A.cs(12,5): error CS1002", shown)
        self.assertIn("Build summary", shown)
        self.assertIn("Compiling unit 199", shown)
        self.assertNotIn("Compiling unit 100\n", shown)
        self.assertGreater(hidden, 150)

    def test_short_output_is_shown_as_is(self):
        shown, hidden = runner.condense("ok\nfertig", 0, max_chars=6000, max_line=1000)
        self.assertEqual((shown, hidden), ("ok\nfertig", 0))

    def test_daemon_side_passes_the_exit_code_and_archives(self):
        out = self.tmp / "out.log"
        out.write_text("\n".join(["noise line number %d with some text" % i for i in range(300)] + ["FAILED: 2 tests"]), encoding="utf-8")
        code, text = runner.command(config.load(None), ["--file", str(out), "--exit", "3", "--", "pytest"])
        self.assertEqual(code, 3)
        self.assertIn("FAILED: 2 tests", text)
        self.assertIn("[CodeParsec run: Exit 3", text)
        ident = text.rsplit("codeparsec get ", 1)[1][:8]
        self.assertIn("noise line number 150", archive.load(ident))

    def test_client_runs_the_command_and_returns_its_exit_code(self):
        seen = {}

        def fake_forward(argv, hide=None):
            seen["argv"] = argv
            seen["output"] = Path(argv[2]).read_text(encoding="utf-8", errors="replace")
            return int(argv[4])
        with mock.patch.object(cli, "_forward", fake_forward), redirect_stdout(io.StringIO()):
            code = cli.main(["run", "--", sys.executable, "-c", "import sys; print('hallo'); sys.exit(4)"])
        self.assertEqual(code, 4)
        self.assertIn("hallo", seen["output"])
        self.assertEqual(seen["argv"][:5], ["run", "--file", seen["argv"][2], "--exit", "4"])
        self.assertFalse(Path(seen["argv"][2]).exists(), "the parked output is removed")


class DiffKeyLinesTest(unittest.TestCase):
    def test_a_file_over_budget_still_shows_its_key_lines(self):
        from codeparsec.engine.diff import reader
        body = ["+# filler line %d" % i for i in range(400)]
        body[10] = '+WEIGHTS = {"input": 1.0, "output": 5.0}'
        body[20] = "+def report(days: int) -> str:"
        body[30] = '+    if "--sessions" in args:'
        head = ["diff --git a/src/savings.py b/src/savings.py", "new file mode 100644", "--- /dev/null",
                "+++ b/src/savings.py", f"@@ -0,0 +1,{len(body)} @@"]
        diff = "\n".join(head + body) + "\n"
        text = reader.render(diff, reader.Options(max_chars=3000, context=1, only_files=[], show_all=False, stat_only=False,
                                                  hint="codeparsec diff show X")).text
        self.assertIn("key lines only", text)
        self.assertIn('11: WEIGHTS = {"input": 1.0, "output": 5.0}', text)
        self.assertIn("21: def report(days: int) -> str:", text)
        self.assertIn('31: if "--sessions" in args:', text)
        self.assertNotIn("filler line 200", text)

    def test_tests_get_the_budget_last(self):
        from codeparsec.engine.diff.reader import _TEST_PATH
        self.assertTrue(_TEST_PATH.search("tests/test_a.py") and _TEST_PATH.search("Assets/Tests/X.cs"))
        self.assertFalse(_TEST_PATH.search("src/latest.py"))


class GrepEverywhereTest(HomeCase):
    def _diff(self):
        body = ["+# filler %d" % i for i in range(300)]
        body[5] = '+WEIGHTS = {"input": 1.0}'
        body[200] = '+    if "--sessions" in args:'
        head = ["diff --git a/src/s.py b/src/s.py", "index 1111111..2222222 100644", "--- a/src/s.py", "+++ b/src/s.py",
                f"@@ -1,1 +1,{len(body) + 1} @@", "-old weights line", *body, " unchanged"]
        return "\n".join(head) + "\n"

    def test_diff_grep_shows_only_matching_changed_lines(self):
        from codeparsec.engine.diff import reader
        text = reader.render(self._diff(), reader.Options(max_chars=12000, context=0, grep="weights|--sessions",
                                                          hint="codeparsec diff show X")).text
        self.assertIn("src/s.py", text)
        self.assertIn("3 matching lines", text)
        self.assertIn("-1: old weights line", text)
        self.assertIn('+6: WEIGHTS = {"input": 1.0}', text)
        self.assertIn('+201:     if "--sessions" in args:', text)
        self.assertNotIn("filler 100", text)

    def test_diff_grep_without_hits_says_so(self):
        from codeparsec.engine.diff import reader
        text = reader.render(self._diff(), reader.Options(max_chars=12000, grep="gibtsnicht")).text
        self.assertIn("No changed line matches", text)

    def test_code_read_grep_in_a_symbol_and_in_the_whole_file(self):
        from codeparsec.engine.code import commands as code
        src = self.tmp / "m.py"
        src.write_text("def a():\n    x = 1\n    return x\n\n\ndef b():\n    y = 2\n    return y\n", encoding="utf-8")
        code_, text = code.read([f"{src}::b", "--grep", "return", "--context", "0"], str(self.tmp))
        self.assertEqual(code_, 0)
        self.assertIn("1 matching lines", text)
        self.assertIn("8:     return y", text)
        self.assertNotIn("return x", text)
        code_, text = code.read([str(src), "--grep", "return", "--context", "0"], str(self.tmp))
        self.assertIn("function a", text)
        self.assertIn("3:     return x", text)
        self.assertIn("function b", text)
        self.assertIn("8:     return y", text)

    def test_grep_is_an_alias_where_a_search_has_its_own_name(self):
        self.assertEqual(commands._grep_alias("logs", ["a.log", "--grep", "x"]), ["a.log", "--match", "x"])
        self.assertEqual(commands._grep_alias("data", ["a.json", "--grep", "x"]), ["a.json", "--find", "x"])
        self.assertEqual(commands._grep_alias("code", ["outline", "a.cs", "--grep", "x"]), ["outline", "a.cs", "--match", "x"])
        self.assertEqual(commands._grep_alias("code", ["read", "a.cs", "--grep", "x"]), ["read", "a.cs", "--grep", "x"])

    def test_run_grep_keeps_extra_lines(self):
        lines = [f"step {i}" for i in range(200)]
        lines[77] = "Using SDK version 9.0.1"
        shown, _ = runner.condense("\n".join(lines), 0, max_chars=6000, max_line=1000, grep="sdk version")
        self.assertIn("Using SDK version 9.0.1", shown)
        self.assertEqual(runner.split_client_args(["--grep", "sdk", "dotnet", "build"]), (["--grep", "sdk"], ["dotnet", "build"]))


if __name__ == "__main__":
    unittest.main()
