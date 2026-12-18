"""Tests for shortening tool outputs and for the archive."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "lib"))

from codeparsec.core import config  # noqa: E402
from codeparsec.engine import archive, compress  # noqa: E402

ESC = chr(27)
CR = chr(13)


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = {k: os.environ.get(k) for k in ("CODEPARSEC_HOME", "CLAUDE_PLUGIN_DATA")}
        os.environ["CODEPARSEC_HOME"] = str(Path(self._tmp.name) / "home")
        os.environ.pop("CLAUDE_PLUGIN_DATA", None)
        Path(os.environ["CODEPARSEC_HOME"]).mkdir()
        self.cfg = config.load()

    def tearDown(self):
        for key, value in self._old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()

    def bash(self, command: str, stdout: str, stderr: str = ""):
        response = {"stdout": stdout, "stderr": stderr, "interrupted": False, "isImage": False, "noOutputExpected": False}
        return compress.process(self.cfg, "Bash", {"command": command}, response)


class ShortenTest(unittest.TestCase):
    def shorten(self, text, **kw):
        return compress.shorten(text, max_chars=kw.pop("max_chars", 6000), max_line=kw.pop("max_line", 400), **kw)

    def test_unchanged_text_returns_none(self):
        self.assertIsNone(self.shorten("eine Zeile\nnoch eine\n" * 20))

    def test_colour_codes_and_progress_updates(self):
        text = f"{ESC}[32mgrün{ESC}[0m\n10%{CR}50%{CR}100% fertig\nEnde"
        result = self.shorten(text)
        self.assertEqual(result.text, "grün\n100% fertig\nEnde")

    def test_overlong_lines_are_cut(self):
        result = self.shorten("\n".join(["eine gewöhnliche Zeile mit etwas Text"] * 40) + "\n" + "x" * 1000 + "\nkurz")
        self.assertIn("x" * 400 + " … [+600 chars]", result.text)

    def test_long_lines_that_are_the_output_stay(self):
        self.assertIsNone(self.shorten("kurz\n" + "x" * 9000 + "\nkurz"))

    def test_windows_line_ends_alone_are_no_change(self):
        self.assertIsNone(self.shorten("eins\r\nzwei\r\ndrei"))

    def test_similar_lines_fold_but_short_runs_stay(self):
        lines = [f"Lade Datei {i} von 50 (0x{i:04x})" for i in range(50)] + ["a 1", "a 2", "a 3", "fertig"]
        result = self.shorten("\n".join(lines))
        out = result.text.split("\n")
        self.assertEqual(out[:3], ["Lade Datei 0 von 50 (0x0000)", "  … 48 similar lines hidden", "Lade Datei 49 von 50 (0x0031)"])
        self.assertEqual(out[3:], ["a 1", "a 2", "a 3", "fertig"])

    def test_passed_tests_fold_failures_stay(self):
        lines = [f"tests/test_a.py::test_{i} PASSED" for i in range(30)]
        lines[12] = "tests/test_a.py::test_12 FAILED"
        lines += ["E   AssertionError: 1 != 2", "==== 1 failed, 29 passed in 0.5s ===="]
        result = self.shorten("\n".join(lines), is_test=True)
        self.assertIn("  … 12 passed tests hidden", result.text)
        self.assertIn("test_12 FAILED", result.text)
        self.assertIn("AssertionError", result.text)
        self.assertIn("1 failed, 29 passed", result.text)
        self.assertNotIn("test_5 PASSED", result.text)

    def test_middle_is_elided_but_errors_survive(self):
        lines = [f"Schritt {chr(97 + i % 26)}{chr(97 + i % 7)} läuft gut und unauffällig weiter" for i in range(400)]
        lines[200] = "ERROR: Verbindung zur Datenbank verloren"
        lines[250] = "warning: veraltete Option"
        result = self.shorten("\n".join(lines), max_chars=3000)
        self.assertLess(len(result.text), 3600)
        self.assertIn("201: ERROR: Verbindung zur Datenbank verloren", result.text)
        self.assertIn("251: warning: veraltete Option", result.text)
        self.assertTrue(result.text.startswith(lines[0]))
        self.assertTrue(result.text.endswith(lines[-1]))
        self.assertRegex(result.text, r"… lines \d+-\d+ cut: \d+ hidden")

    def test_search_hits_only_get_long_lines_cut(self):
        lines = [f"src/a.js:{i}: treffer nummer {i} in einer gewöhnlichen Zeile" for i in range(300)] + ["min.js:1: " + "y" * 5000]
        result = self.shorten("\n".join(lines), structural=False)
        self.assertEqual(result.text.count("\n"), 300)              # no line removed
        self.assertIn("[+", result.text)


class ProcessTest(Base):
    def test_small_output_is_left_alone(self):
        self.assertIsNone(self.bash("npm run build", "ok\n" * 100))

    def test_long_noisy_output_is_replaced_and_archived(self):
        stdout = "\n".join(f"Kompiliere Modul {i} von 900" for i in range(900)) + "\nerror CS1002: ; erwartet\nBuild fehlgeschlagen"
        updated = self.bash("dotnet build", stdout)
        self.assertIsNotNone(updated)
        self.assertEqual(set(updated), {"stdout", "stderr", "interrupted", "isImage", "noOutputExpected"})   # same shape
        self.assertIn("error CS1002", updated["stdout"])
        self.assertLess(len(updated["stdout"]), len(stdout) // 5)
        ident = updated["stdout"].split("codeparsec get ")[1].split()[0]
        self.assertEqual(archive.load(ident), stdout)
        self.assertIn("[CodeParsec: shortened (", updated["stdout"])

    def test_verbatim_commands_are_never_touched(self):
        big = "\n".join(f"Zeile {i}" for i in range(2000))
        for command in ("cat big.txt", "sed -n '1,2000p' a.cs", "git diff HEAD~1", "git --no-pager show abc", "ls | head -500",
                        "codeparsec code outline a.cs", "cd x && tail -n 900 log.txt", "git log -p -3", "curl -s x | jq ."):
            self.assertIsNone(self.bash(command, big), command)

    def test_git_diff_output_goes_through_the_diff_reader(self):
        hunks = []
        for i in range(60):
            hunks.append(f"diff --git a/Assets/a{i}.prefab b/Assets/a{i}.prefab\nindex 1111111..2222222 100644\n--- a/Assets/a{i}.prefab\n+++ b/Assets/a{i}.prefab\n"
                         f"@@ -1,4 +1,4 @@\n %YAML 1.1\n-  m_LocalPosition: {{x: {i}, y: 0, z: 0}}\n+  m_LocalPosition: {{x: {i}, y: 1, z: 0}}\n   m_Name: Ding\n")
        hunks.append("diff --git a/src/Player.cs b/src/Player.cs\nindex 3333333..4444444 100644\n--- a/src/Player.cs\n+++ b/src/Player.cs\n"
                     "@@ -10,3 +10,3 @@ class Player\n     void Run()\n-        speed = 1;\n+        speed = 2;\n     }\n")
        stdout = "".join(hunks)
        updated = self.bash("git diff HEAD~1", stdout)
        self.assertIsNotNone(updated)
        self.assertIn("+        speed = 2;", updated["stdout"])                 # source changes stay
        self.assertNotIn("m_LocalPosition", updated["stdout"])                # assets are only counted
        self.assertIn("Diff summarised", updated["stdout"])
        ident = updated["stdout"].split("codeparsec get ")[1].split("]")[0].strip()
        self.assertEqual(archive.load(ident), stdout)
        off = config.Config({**self.cfg.as_dict(), "switches": {**self.cfg.as_dict()["switches"], "diff_reader": False}})
        response = {"stdout": stdout, "stderr": "", "interrupted": False, "isImage": False}
        self.assertIsNone(compress.process(off, "Bash", {"command": "git diff HEAD~1"}, response))
        self.assertIsNone(self.bash("git diff HEAD~1 | head -50", stdout))       # piped: the model asked for exactly that
        self.assertIsNone(self.bash("git show abc:README.md", "kein diff\n" * 900))

    def test_structured_output_goes_through_the_data_reader(self):
        import json as _json
        payload = _json.dumps({"items": [{"id": i, "name": f"Eintrag {i}", "tags": ["a", "b"], "preis": i * 1.5} for i in range(400)], "total": 400})
        updated = self.bash("curl -s https://example.invalid/api", payload)
        self.assertIsNotNone(updated)
        self.assertLess(len(updated["stdout"]), len(payload) // 5)
        self.assertIn("items", updated["stdout"])
        self.assertIn("data as structure", updated["stdout"])
        ident = updated["stdout"].split("codeparsec get ")[1].split()[0]
        self.assertEqual(archive.load(ident), payload)
        off = config.Config({**self.cfg.as_dict(), "switches": {**self.cfg.as_dict()["switches"], "data_reader": False}})
        response = {"stdout": payload, "stderr": "", "interrupted": False, "isImage": False}
        self.assertIsNone(compress.process(off, "Bash", {"command": "curl -s x"}, response))      # data is never cut like text

    def test_log_lines_in_brackets_are_not_structured_data(self):
        stdout = "\n".join(f"[{i:04d}] Verarbeite {'abcdefg'[i % 7] * 6} und {'hijklmn'[i % 5] * 5} gründlich" for i in range(600))
        self.assertIsNotNone(self.bash("python build.py", stdout))
        off = config.Config({**self.cfg.as_dict(), "switches": {**self.cfg.as_dict()["switches"], "data_reader": False}})
        ndjson = "\n".join('{"level": "info", "n": %d, "msg": "alles gut und schön hier"}' % i for i in range(300))
        xml = "<?xml version='1.0'?>\n<root>" + "<a>1</a>\n" * 600 + "</root>"
        for text in (ndjson, xml):                                   # data is recognised and, without the data reader, left alone
            response = {"stdout": text, "stderr": "", "interrupted": False, "isImage": False}
            self.assertIsNone(compress.process(off, "Bash", {"command": "python tool.py"}, response))

    def test_output_that_claude_code_stored_in_a_file_is_read_in_full(self):
        lines = [f"Schritt {'abcdefghij'[i % 10] * 4}{'klmnop'[i % 6] * 3} läuft ohne Auffälligkeiten weiter" for i in range(1500)]
        lines[1200] = "error CS0246: Typ nicht gefunden (Nav.cs:88)"
        full = "\n".join(lines)
        stored = Path(self._tmp.name) / "tool-result.txt"
        stored.write_text(full, encoding="utf-8")
        response = {"stdout": full[:30000], "stderr": "", "interrupted": False, "isImage": False, "noOutputExpected": False,
                    "persistedOutputPath": str(stored), "persistedOutputSize": len(full)}
        self.assertNotIn("CS0246", response["stdout"])               # the error lies beyond what Claude Code passes on
        updated = compress.process(self.cfg, "Bash", {"command": "dotnet build"}, response)
        self.assertIn("1201: error CS0246", updated["stdout"])
        self.assertNotIn("persistedOutputPath", updated)
        self.assertNotIn("persistedOutputSize", updated)
        self.assertLess(len(updated["stdout"]), 7000)
        ident = updated["stdout"].split("codeparsec get ")[1].split()[0]
        self.assertEqual(archive.load(ident), full)
        missing = {**response, "persistedOutputPath": str(stored) + ".fehlt"}
        self.assertIn("persistedOutputPath", compress.process(self.cfg, "Bash", {"command": "dotnet build"}, missing))

    def test_numbers_in_the_note_match_the_archive(self):
        stdout = "\r\n".join(f"Schritt {'abcdefghij'[i % 10] * 4}{'klmnop'[i % 6] * 3} läuft unauffällig weiter" for i in range(900))
        updated = self.bash("python build.py", stdout)
        ident = updated["stdout"].split("codeparsec get ")[1].split()[0]
        original = archive.load(ident)
        self.assertNotIn("\r", original)
        self.assertIn("[CodeParsec: shortened (", updated["stdout"])
        self.assertIn(f"{len(original)} chars)", archive.command([ident, "--lines", "1-1"])[1])

    def test_small_gain_is_not_worth_it(self):
        stdout = "\n".join(f"{chr(97 + i % 26) * 8} eintrag nummer {'abcdefghij'[i % 10]}" for i in range(120)) + "\n" + "x" * 500
        self.assertIsNone(self.bash("python tool.py", stdout))      # only one line to cut: under 20 % gain

    def test_secrets_are_redacted_in_the_archive_only(self):
        stdout = "DB_PASSWORD=sehrgeheim123\n" + "\n".join(f"Lade {i}" for i in range(800))
        updated = self.bash("python deploy.py", stdout)
        ident = updated["stdout"].split("codeparsec get ")[1].split()[0]
        self.assertNotIn("sehrgeheim123", archive.load(ident))
        self.assertIn("DB_PASSWORD=<redacted>", archive.load(ident))

    def test_grep_content_mode(self):
        hits = [f"src/datei{i}.js:{i}: ein gewöhnlicher Treffer mit etwas Text darum herum" for i in range(200)]
        content = "\n".join(hits + [f"a.min.js:{i}:" + "z" * 3000 for i in range(3)])
        response = {"mode": "content", "numFiles": 0, "filenames": [], "content": content, "numLines": 203}
        updated = compress.process(self.cfg, "Grep", {"pattern": "z"}, response)
        self.assertEqual(updated["content"].count("a.min.js:"), 3)
        self.assertEqual(updated["content"].count("src/datei"), 200)
        self.assertLess(len(updated["content"]), len(content) - 5000)
        files = {"mode": "files_with_matches", "filenames": ["a"] * 900, "numFiles": 900}
        self.assertIsNone(compress.process(self.cfg, "Grep", {"pattern": "z"}, files))

    def test_switch_and_other_tools(self):
        stdout = "\n".join(f"Lade {i}" for i in range(900))
        off = config.Config({**self.cfg.as_dict(), "switches": {**self.cfg.as_dict()["switches"], "token_saving": False}})
        self.assertIsNone(compress.process(off, "Bash", {"command": "x"}, {"stdout": stdout, "stderr": ""}))
        self.assertIsNone(compress.process(self.cfg, "Read", {"file_path": "a"}, {"type": "text", "file": {"content": stdout}}))
        self.assertIsNone(compress.process(self.cfg, "Bash", {"command": "x"}, "kein dict"))


class ArchiveTest(Base):
    def test_get_command(self):
        text = "\n".join(f"zeile {i}" + (" FEHLER" if i % 50 == 0 else "") for i in range(1, 301))
        a, b = archive.store(text), archive.store("kurz")
        code, out = archive.command([a, b, "ffffffff"])
        self.assertEqual(code, 0)
        self.assertEqual(out.count("== "), 3)
        self.assertIn("(300 lines", out)
        self.assertIn("No original with this id", out)
        self.assertEqual(archive.command([a, "--lines", "10-12"])[1].split("\n")[1:], ["10: zeile 10", "11: zeile 11", "12: zeile 12"])
        grep = archive.command([a, "--grep", "fehler"])[1]
        self.assertEqual(grep.count("FEHLER"), 6)
        self.assertIn("50: zeile 50 FEHLER", grep)
        cut = archive.command([a, "--budget", "50"])[1]
        self.assertIn(f"Continue: codeparsec get {a} --lines", cut)
        self.assertEqual(archive.command(["ffffffff"])[0], 1)
        self.assertEqual(archive.command([])[0], 2)
        self.assertEqual(archive.command([a, "--lines", "x"])[0], 2)
        self.assertIsNone(archive.load("../secret"))

    def test_prune(self):
        old, new = archive.store("alt"), archive.store("neu")
        path = archive._dir() / f"{old}.txt"
        stamp = time.time() - 10 * 86400
        os.utime(path, (stamp, stamp))
        self.assertEqual(archive.prune(7), 1)
        self.assertIsNone(archive.load(old))
        self.assertEqual(archive.load(new), "neu")


if __name__ == "__main__":
    unittest.main()
