"""Tests for the diff reader: parsing, grouping, trimming, budget, and the `codeparsec diff` command."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "lib"))

from codeparsec.engine.diff import commands, reader  # noqa: E402

_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_DATE": "2026-12-01T10:00:00+0000", "GIT_COMMITTER_DATE": "2026-12-01T10:00:00+0000"}
_LFS = "version https://git-lfs.github.com/spec/v1\noid sha256:{}\nsize {}\n"
LONG_OLD = "Ein langer Absatz. " + "alt " * 300
LONG_NEW = "Ein langer Absatz. " + "neu " * 300


def numbered(prefix: str, count: int, **changes: str) -> str:
    lines = [f"{prefix} {i}" for i in range(1, count + 1)]
    for key, value in changes.items():
        lines[int(key[1:]) - 1] = value
    return "\n".join(lines) + "\n"


class RepoCase(unittest.TestCase):
    """One temporary repository for the whole class. Tests only read it."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name).resolve()
        cls._old_env = {k: os.environ.get(k) for k in (*_ENV, "CODEPARSEC_HOME", "CLAUDE_PLUGIN_DATA")}
        os.environ.update(_ENV)
        os.environ["CODEPARSEC_HOME"] = str(cls.tmp / "home")
        os.environ.pop("CLAUDE_PLUGIN_DATA", None)
        (cls.tmp / "home").mkdir()
        cls.repo = cls.tmp / "repo"
        cls.repo.mkdir()
        cls.build()

    @classmethod
    def tearDownClass(cls):
        for key, value in cls._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        cls._tmp.cleanup()

    @classmethod
    def git(cls, *args: str) -> str:
        done = subprocess.run(["git", *args], cwd=cls.repo, capture_output=True)
        if done.returncode != 0:
            raise AssertionError(f"git {' '.join(args)}: {done.stderr.decode('utf-8', 'replace')}")
        return done.stdout.decode("utf-8", "replace")

    @classmethod
    def write(cls, name: str, content: str | bytes) -> None:
        path = cls.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))

    @classmethod
    def commit(cls, message: str) -> str:
        cls.git("add", "-A")
        cls.git("commit", "-q", "-m", message)
        return cls.git("rev-parse", "HEAD").strip()

    @classmethod
    def build(cls):
        cls.git("init", "-q", "-b", "main")
        cls.git("config", "core.autocrlf", "false")
        # 1: the base
        cls.write("src/app.py", numbered("zeile", 40))
        cls.write("src/util.cs", numbered("// util", 30))
        cls.write("src/old.py", numbered("alt", 20))
        cls.write("src/move_me.py", numbered("bewegt", 12))
        cls.write("src/rename_edit.cs", numbered("// umbenannt", 30))
        cls.write("src/ws.cs", "class A {\n    void F() {\n        Run();\n    }\n}\n")
        cls.write("src/ws.py", "def f():\n    if x:\n        run()\n    done()\n")
        cls.write("src/conflict.py", numbered("konflikt", 10))
        cls.write("docs/long.md", f"# Titel\n\n{LONG_OLD}\n\nEnde\n")
        cls.write("logo.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\x01" + bytes(range(256)))
        cls.write("package-lock.json", json.dumps({"lockfileVersion": 3, "packages": {f"p{i}": i for i in range(30)}}, indent=1) + "\n")
        cls.write("Assets/Thing.cs.meta", "fileFormatVersion: 2\nguid: 1111\n")
        cls.write("Assets/Scene.unity", "%YAML 1.1\n--- !u!1 &1\nGameObject:\n  m_Name: A\n")
        cls.write("Assets/tex.psd", _LFS.format("a" * 64, 100))
        cls.write("web/app.min.js", "var a=1;" * 200 + "\n")
        cls.write("dist/bundle.js", "bundle 1\n")
        cls.write("script.sh", "#!/bin/sh\necho hi\n")
        cls.c1 = cls.commit("Basis")
        # 2: one commit with every kind of change
        cls.write("src/app.py", numbered("zeile", 40, z5="geändert fünf", z30="geändert dreißig") + "angehängt\n")
        cls.write("src/new.py", numbered("neu", 8))
        (cls.repo / "src/old.py").unlink()
        cls.git("mv", "src/move_me.py", "src/moved.py")
        cls.git("mv", "src/rename_edit.cs", "src/renamed.cs")
        cls.write("src/renamed.cs", numbered("// umbenannt", 30, z10="// neu in Zeile zehn"))
        cls.write("src/ws.cs", "class A {\n  void F() {\n\tRun( );\n  }\n}\n")
        cls.write("src/ws.py", "def f():\n    if x:\n        run()\n        done()\n")
        cls.write("docs/long.md", f"# Titel\n\n{LONG_NEW}\n\nEnde\n")
        cls.write("logo.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\x02" + bytes(range(255, -1, -1)))
        cls.write("package-lock.json", json.dumps({"lockfileVersion": 3, "packages": {f"p{i}": i + 1 for i in range(30)}}, indent=1) + "\n")
        cls.write("Assets/Thing.cs.meta", "fileFormatVersion: 2\nguid: 2222\n")
        cls.write("Assets/Scene.unity", "%YAML 1.1\n--- !u!1 &1\nGameObject:\n  m_Name: B\n  m_Layer: 3\n")
        cls.write("Assets/tex.psd", _LFS.format("b" * 64, 200))
        cls.write("web/app.min.js", "var b=2;" * 200 + "\n")
        cls.write("dist/bundle.js", "bundle 2\n")
        cls.git("update-index", "--chmod=+x", "script.sh")
        cls.c2 = cls.commit("Viele Änderungen\n\nZweite Zeile der Nachricht.")
        # 3: a small commit, with a secret
        cls.write("src/app.py", numbered("zeile", 40, z5="geändert fünf", z20="kleiner Fix", z30="geändert dreißig") + "angehängt\n")
        cls.write("config.ini", "[server]\napi_key = abcdef1234567890abcd\n")
        cls.c3 = cls.commit("Kleiner Fix")
        # 4: a merge with a conflict, resolved with a third text
        cls.git("checkout", "-q", "-b", "feature")
        cls.write("src/conflict.py", numbered("konflikt", 10, z5="vom feature"))
        cls.write("src/feature_only.py", "nur im feature\n")
        cls.c_feature = cls.commit("Feature ändert Zeile 5")
        cls.git("checkout", "-q", "main")
        cls.write("src/conflict.py", numbered("konflikt", 10, z5="vom main"))
        cls.c_main = cls.commit("Main ändert Zeile 5")
        done = subprocess.run(["git", "merge", "-q", "feature"], cwd=cls.repo, capture_output=True)
        assert done.returncode != 0, "the merge should conflict"
        cls.write("src/conflict.py", numbered("konflikt", 10, z5="aufgelöst: beides"))
        cls.c_merge = cls.commit("Merge feature")
        # Work in progress: one staged and one unstaged change
        cls.write("src/util.cs", numbered("// util", 30, z3="// im Index"))
        cls.git("add", "src/util.cs")
        cls.write("src/app.py", numbered("zeile", 40, z5="geändert fünf", z20="kleiner Fix", z30="geändert dreißig", z38="im Arbeitsbaum")
                  + "angehängt\n")

    def run_diff(self, *args: str, code: int = 0) -> str:
        got, text = commands.run(list(args), str(self.repo))
        self.assertEqual(got, code, text)
        return text


def changed_lines(raw: str) -> dict[str, list[str]]:
    """Added and removed lines per file of a raw unified git diff, found without the reader."""
    out: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in raw.split("\n"):
        if line.startswith("diff --git "):
            current = out.setdefault(line.rsplit(" b/", 1)[1], [])
        elif current is not None and line[:1] in ("+", "-") and not line.startswith(("+++ ", "--- ")):
            current.append(line)
    return out


def shown(line: str) -> str:
    """A diff line as the reader prints it: cut after 400 characters, with a marker."""
    return line if len(line) <= 400 else f"{line[:400]} … [+{len(line) - 400} chars]"


class ShowCommitTest(RepoCase):
    """`codeparsec diff show` on the commit that contains every kind of change."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.out = commands.run(["show", cls.c2], str(cls.repo))[1]
        cls.lines = cls.out.split("\n")

    def test_header_with_subject_and_stats(self):
        self.assertEqual(self.lines[0], f"== Commit {self.c2[:12]}: Viele Änderungen (t, 2026-12-01) [message: +1 lines]")
        self.assertTrue(self.lines[1].startswith("16 files, +54 −64 (raw "), self.lines[1])

    def test_overview_lists_source_files_with_status(self):
        for line in ("  src/app.py  +3 −2", "  src/new.py  +8  (new)", "  src/old.py  −20  (deleted, content not shown)",
                     "  src/move_me.py → src/moved.py  (renamed, content unchanged)",
                     "  src/rename_edit.cs → src/renamed.cs  +1 −1  (renamed, 95% similar)",
                     "  src/ws.cs  +3 −3  (whitespace-only change, not shown)",
                     "  script.sh  (mode 100644 → 100755)", "  docs/long.md  +1 −1"):
            self.assertIn(line, self.lines)

    def test_groups_are_counted_not_shown(self):
        for line in ("  1 lock file, +30 −30, not shown: package-lock.json",
                     "  1 .meta file, +1 −1, not shown: Assets/Thing.cs.meta",
                     "  1 Unity asset, +2 −1, not shown: Assets/Scene.unity",
                     "  1 LFS pointer, +2 −2, not shown: Assets/tex.psd",
                     "  1 binary file, ±0, not shown: logo.png",
                     "  2 generated/minified files, +2 −2, not shown: dist/bundle.js, web/app.min.js"):
            self.assertIn(line, self.lines)
        for hidden in ("guid: 2222", "m_Layer", "oid sha256", '"p3"', "var b=2", "bundle 2"):
            self.assertNotIn(hidden, self.out)

    def test_deleted_renamed_and_whitespace_only_have_no_body(self):
        self.assertNotIn("-alt 3", self.lines)
        self.assertNotIn("bewegt 1", self.out)
        self.assertNotIn("Run( )", self.out)
        for name in ("src/old.py", "src/moved.py", "src/ws.cs", "script.sh"):
            self.assertFalse(any(l.startswith(f"== {name}") for l in self.lines), name)

    def test_whitespace_change_in_python_is_shown(self):
        self.assertIn("-    done()", self.lines)
        self.assertIn("+        done()", self.lines)

    def test_context_is_one_line_and_hunks_are_renumbered(self):
        start = self.lines.index("== src/app.py  +3 −2")
        self.assertEqual(self.lines[start + 1:start + 12], [
            "@@ -4,3 +4,3 @@ zeile 1", " zeile 4", "-zeile 5", "+geändert fünf", " zeile 6",
            "@@ -29,3 +29,3 @@ zeile 26", " zeile 29", "-zeile 30", "+geändert dreißig", " zeile 31",
            "@@ -40,1 +40,2 @@ zeile 37"])
        self.assertNotIn(" zeile 3", self.lines)

    def test_renamed_file_with_changes_names_the_old_path(self):
        start = self.lines.index("== src/renamed.cs (was src/rename_edit.cs)  +1 −1")
        self.assertEqual(self.lines[start + 1:start + 5],
                         ["@@ -9,3 +9,3 @@", " // umbenannt 9", "-// umbenannt 10", "+// neu in Zeile zehn"])

    def test_long_lines_are_cut_with_a_note(self):
        self.assertIn(shown("+" + LONG_NEW), self.lines)
        self.assertIn(shown("-" + LONG_OLD), self.lines)
        self.assertTrue(shown("+" + LONG_NEW).endswith(f"… [+{len(LONG_NEW) + 1 - 400} chars]"))
        self.assertLess(max(len(l) for l in self.lines), 440)

    def test_every_changed_line_of_shown_source_files_is_there(self):
        raw = changed_lines(self.git("show", "--no-color", "-M", self.c2))
        collapsed = {"src/old.py": "deleted", "src/ws.cs": "whitespace only"}
        source = [p for p in raw if p.startswith(("src/", "docs/")) and p not in collapsed and raw[p]]
        self.assertEqual(sorted(source), ["docs/long.md", "src/app.py", "src/new.py", "src/renamed.cs", "src/ws.py"])
        for path in source:
            for line in raw[path]:
                self.assertIn(shown(line), self.lines, f"{path}: {line[:60]}")

    def test_all_shows_the_groups_and_stays_complete(self):
        out = self.run_diff("show", self.c2, "--all").split("\n")
        self.assertIn("  Assets/Scene.unity  +2 −1  [Unity asset]", out)
        self.assertIn("  logo.png  [binary file]  (binary)", out)
        self.assertFalse(any(l.startswith("Counted only") for l in out))
        raw = changed_lines(self.git("show", "--no-color", "-M", self.c2))
        for path, lines in raw.items():
            if path in ("src/old.py", "src/ws.cs"):
                continue
            for line in lines:
                self.assertIn(shown(line), out, f"{path}: {line[:60]}")
        self.assertNotIn("-alt 3", out)                 # deleted files stay collapsed

    def test_stat_is_only_the_overview(self):
        out = self.run_diff("show", self.c2, "--stat")
        self.assertIn("  src/app.py  +3 −2", out)
        self.assertIn("1 Unity asset", out)
        self.assertNotIn("@@", out)
        self.assertNotIn("geändert fünf", out)

    def test_context_option(self):
        none = self.run_diff("show", self.c2, "--context", "0").split("\n")
        self.assertIn("@@ -5,1 +5,1 @@ zeile 1", none)
        self.assertIn("@@ -40,0 +41,1 @@ zeile 37", none)
        self.assertNotIn(" zeile 4", none)
        five = self.run_diff("show", self.c2, "--context=5").split("\n")
        self.assertIn(" zeile 10", five)
        self.assertNotIn(" zeile 11", five)

    def test_file_shows_the_full_diff_of_one_file(self):
        out = self.run_diff("show", self.c2, "--file", "src/app.py").split("\n")
        self.assertIn("== src/app.py  +3 −2", out)
        self.assertIn(" zeile 2", out)                  # git's own three context lines
        self.assertIn("+geändert fünf", out)
        self.assertFalse(any("src/new.py" in l for l in out))

    def test_file_reaches_hidden_deleted_and_collapsed_files(self):
        out = self.run_diff("show", self.c2, "--file", "Assets/Scene.unity", "--file", "src/old.py", "--file", "ws.cs",
                            "--file", "logo.png").split("\n")
        self.assertIn("== Assets/Scene.unity  +2 −1  [Unity asset]", out)
        self.assertIn("+  m_Layer: 3", out)
        self.assertIn("== src/old.py  −20  (deleted)", out)
        self.assertIn("-alt 20", out)
        self.assertIn("+\tRun( );", out)                # found by its file name, whitespace change shown
        self.assertIn("(binary file, no text diff)", out)

    def test_file_by_old_name_and_unknown_file(self):
        out = self.run_diff("show", self.c2, "--file", "src/rename_edit.cs")
        self.assertIn("+// neu in Zeile zehn", out)
        missing = self.run_diff("show", self.c2, "--file", "src/app.cs", code=1)
        self.assertIn("== src/app.cs\nNot in this diff.", missing)

    def test_file_with_context_trims(self):
        out = self.run_diff("show", self.c2, "--file", "src/app.py", "--context", "0").split("\n")
        self.assertNotIn(" zeile 4", out)
        self.assertIn("-zeile 5", out)

    def test_pathspec_is_passed_through(self):
        out = self.run_diff("show", self.c2, "--", "src/new.py", "docs")
        self.assertIn("2 files", out)
        self.assertIn("+neu 8", out)
        self.assertNotIn("src/app.py", out)


class CommandTest(RepoCase):
    def test_working_tree_and_staged(self):
        out = self.run_diff()
        self.assertTrue(out.startswith("== git diff: 1 file, +1 −1 (raw "), out)
        self.assertIn("+im Arbeitsbaum", out)
        self.assertNotIn("im Index", out)
        for flag in ("--staged", "--cached"):
            staged = self.run_diff(flag)
            self.assertTrue(staged.startswith("== git diff --staged: 1 file, +1 −1"), staged)
            self.assertIn("+// im Index", staged)
            self.assertNotIn("im Arbeitsbaum", staged)

    def test_one_revision_compares_with_the_working_tree(self):
        out = self.run_diff("HEAD")
        self.assertIn("+im Arbeitsbaum", out)
        self.assertIn("+// im Index", out)

    def test_two_revisions_and_the_range_form(self):
        two = self.run_diff(self.c2, self.c3)
        self.assertIn(f"== git diff {self.c2} {self.c3}: 2 files, +3 −1", two)
        self.assertIn("+kleiner Fix", two)
        ranged = self.run_diff(f"{self.c2}..{self.c3}")
        self.assertEqual(ranged.split("\n")[1:], two.split("\n")[1:])
        self.assertIn("+neu 8", self.run_diff(self.c1, self.c2, "--", "src"))

    def test_no_changes(self):
        self.assertEqual(self.run_diff("HEAD", "HEAD"), "== git diff HEAD HEAD\nNo changes.")

    def test_show_several_commits_each_under_its_header(self):
        out = self.run_diff("show", self.c3, self.c2, self.c_merge)
        heads = [l for l in out.split("\n") if l.startswith("== Commit ")]
        self.assertEqual([h[:22] for h in heads], [f"== Commit {c[:12]}" for c in (self.c3, self.c2, self.c_merge)])
        self.assertIn("Kleiner Fix (t, 2026-12-01)", heads[0])
        self.assertIn("\n2 files, +3 −1 (raw ", out)
        self.assertIn("+kleiner Fix", out)
        self.assertIn("+geändert fünf", out)

    def test_show_without_commit_is_head(self):
        self.assertIn(f"== Commit {self.c_merge[:12]}: Merge feature", self.run_diff("show"))

    def test_one_bad_commit_does_not_stop_the_others(self):
        out = self.run_diff("show", "gibt-es-nicht", self.c3)
        self.assertIn("== git show gibt-es-nicht\ngit reports an error (code 128):", out)
        self.assertIn("gibt-es-nicht", out.split("\n")[2])
        self.assertIn("+kleiner Fix", out)
        self.run_diff("show", "gibt-es-nicht", code=1)

    def test_merge_commit_is_trimmed_like_a_normal_diff(self):
        out = self.run_diff("show", self.c_merge).split("\n")
        self.assertTrue(out[1].startswith("Merge of "), out[1])
        self.assertIn("  src/conflict.py  +1 −2  (merge, combined diff)", out)
        start = out.index("== src/conflict.py  +1 −2")
        self.assertEqual(out[start + 1:], ["@@@ -4,3 -4,3 +4,3 @@@ konflikt ", "  konflikt 4", "- vom main", " -vom feature",
                                           "++aufgelöst: beides", "  konflikt 6"])
        wide = self.run_diff("show", self.c_merge, "--file", "src/conflict.py").split("\n")
        self.assertIn("  konflikt 2", wide)
        self.assertIn("@@@ -2,7 -2,7 +2,7 @@@ konflikt ", wide)

    def test_redaction(self):
        out = self.run_diff("show", self.c3)
        self.assertIn("+api_key = <redacted>", out)
        self.assertNotIn("abcdef1234567890abcd", out)
        self.assertNotIn("abcdef1234567890abcd", self.run_diff("show", self.c3, "--file", "config.ini"))

    def test_git_error_is_reported(self):
        out = self.run_diff("keine-revision", code=1)
        self.assertIn("git reports an error (code 128):", out)
        self.assertIn("keine-revision", out)
        hint = self.run_diff("src/app.py", "HEAD~9999", code=1)
        self.assertIn("Paths go after --: codeparsec diff -- src/app.py", hint)
        self.assertIn("+im Arbeitsbaum", self.run_diff("--", "src/app.py"))

    def test_outside_a_repository(self):
        with tempfile.TemporaryDirectory() as plain:
            code, text = commands.run(["show", "HEAD"], plain)
        self.assertEqual(code, 1)
        self.assertIn("git reports an error", text)

    def test_missing_git_and_timeout(self):
        with mock.patch.object(commands.subprocess, "run", side_effect=FileNotFoundError()):
            self.assertIn("git not found", self.run_diff(code=1))
        with mock.patch.object(commands.subprocess, "run", side_effect=subprocess.TimeoutExpired("git", 60)):
            self.assertIn("within 60 seconds", self.run_diff(code=1))

    def test_git_is_called_without_shell_and_with_safe_options(self):
        real = subprocess.run
        with mock.patch.object(commands.subprocess, "run", side_effect=real) as run:
            self.run_diff("HEAD", "--", "-seltsam.txt")
            self.run_diff("show", self.c3)
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            argv = call.args[0]
            self.assertIsInstance(argv, list)
            self.assertNotIn("shell", call.kwargs)
            self.assertEqual(call.kwargs["timeout"], commands.GIT_TIMEOUT)
            for option in ("--no-color", "--no-ext-diff", "--no-pager"):
                self.assertIn(option, argv)
        first = run.call_args_list[0].args[0]
        self.assertEqual(first[first.index("HEAD"):], ["HEAD", "--", "-seltsam.txt"])

    def test_unknown_options_are_rejected_before_git_runs(self):
        with mock.patch.object(commands.subprocess, "run") as run:
            for args in (["-x"], ["--output=/tmp/x"], ["HEAD", "--ext-diff"], ["show", "-p", "HEAD"], ["--no-index", "a", "b"],
                         ["-U5"], ["show", "--format=%H"], ["-", "x.diff", "--textconv"], ["-c", "core.pager=x"]):
                code, text = commands.run(args, str(self.repo))
                self.assertEqual(code, 2, args)
                self.assertIn("Unknown option", text)
            run.assert_not_called()

    def test_usage_errors(self):
        with mock.patch.object(commands.subprocess, "run") as run:
            for args, expect in ((["a", "b", "c"], "At most two revisions"), (["--staged", "a", "b"], "at most one revision"),
                                 (["--context", "x"], "--context needs a number"), (["--context", "-1"], "at least 0"),
                                 (["--budget", "0"], "at least 1"), (["--budget"], "Missing value after --budget"),
                                 (["--file"], "Missing value after --file"), (["show", "HEAD:src/app.py"], "not a commit"),
                                 (["show", "--staged"], "not for show"), (["-"], "Exactly one file"),
                                 (["-", "a", "b"], "Exactly one file"), (["-", "a", "--staged"], "--staged"),
                                 (["--stat", "--file", "a"], "exclude each other"), (["HEAD\nx"], "control characters"),
                                 (["HEAD", "--", ""], "Empty values")):
                code, text = commands.run(args, str(self.repo))
                self.assertEqual(code, 2, args)
                self.assertIn(expect, text)
            run.assert_not_called()

    def test_help(self):
        self.assertEqual(self.run_diff("--help"), commands.USAGE)
        for word in ("--staged", "--stat", "--file", "--all", "--context", "--budget", "show", "diff - <file>"):
            self.assertIn(word, commands.USAGE)

    def test_diff_text_from_a_file(self):
        raw = self.git("show", "--no-color", self.c2, self.c3)
        path = self.tmp / "stdin.diff"
        path.write_text(raw, encoding="utf-8", newline="\n")
        out = self.run_diff("-", str(path))
        self.assertIn(f"== Commit {self.c2[:12]}: Viele Änderungen", out)
        self.assertIn(f"== Commit {self.c3[:12]}: Kleiner Fix", out)
        self.assertIn("+geändert fünf", out)
        self.assertIn("1 Unity asset", out)
        one = self.run_diff("-", str(path), "--file", "src/new.py")
        self.assertIn("+neu 8", one)
        self.assertNotIn("geändert fünf", one)
        stat = self.run_diff("--stat", "-", str(path))
        self.assertNotIn("@@", stat)

    def test_diff_text_from_a_utf16_file_with_windows_line_ends(self):
        raw = self.git("diff", "--no-color", self.c2, self.c3)
        path = self.tmp / "stdin16.diff"
        path.write_bytes(raw.replace("\n", "\r\n").encode("utf-16"))
        out = self.run_diff("-", str(path))
        self.assertIn("== diff from file: 2 files, +3 −1", out)
        self.assertIn("+kleiner Fix", out.split("\n"))

    def test_file_input_that_is_missing_or_no_diff(self):
        self.assertIn("Unreadable: fehlt.diff", self.run_diff("-", "fehlt.diff", code=1))
        path = self.tmp / "text.txt"
        path.write_text("nur Text\nohne Diff\n", encoding="utf-8")
        self.assertIn("No diff found", self.run_diff("-", str(path), code=1))

    def test_budget_shows_whole_files_and_lists_the_rest(self):
        out = self.run_diff("show", self.c2, "--budget", "330")
        lines = out.split("\n")
        note = next(l for l in lines if l.startswith("Not shown, budget too small"))
        self.assertIn(f"Load: codeparsec diff show {self.c2} --file <path>", out)
        raw = changed_lines(self.git("show", "--no-color", "-M", self.c2))
        seen = {"shown": 0, "listed": 0}
        for path in ("docs/long.md", "src/app.py", "src/new.py", "src/renamed.cs", "src/ws.py"):
            if any(l.startswith(f"== {path}") for l in lines):
                seen["shown"] += 1
                for line in raw[path]:                  # a shown file is complete
                    self.assertIn(shown(line), lines)
            else:
                seen["listed"] += 1
                self.assertIn(path, note)
                self.assertFalse(any(shown(line) in lines for line in raw[path]), path)
        self.assertGreater(seen["shown"], 0)
        self.assertGreater(seen["listed"], 0)
        self.assertIn("  src/app.py  +3 −2", lines)      # the overview stays complete
        self.assertLess(len(out), 330 * 4 + 400)
        again = self.run_diff("show", self.c2, "--file", "src/new.py", "--file", "src/app.py")
        self.assertIn("+neu 8", again)
        self.assertIn("+angehängt", again)

    def test_budget_is_shared_between_commits(self):
        out = self.run_diff("show", self.c2, self.c3, "--budget", "600")
        self.assertIn("Not shown, budget too small", out)
        self.assertIn("+kleiner Fix", out)               # the small commit still fits its share

    def test_metrics(self):
        metrics_file = Path(os.environ["CODEPARSEC_HOME"]) / "metrics.jsonl"
        before = len(metrics_file.read_text(encoding="utf-8").splitlines()) if metrics_file.exists() else 0
        out = self.run_diff("show", self.c2)
        events = [json.loads(l) for l in metrics_file.read_text(encoding="utf-8").splitlines()[before:]]
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual((event["event"], event["files"], event["shown"], event["hidden"], event["omitted"]), ("diff", 16, 5, 7, 0))
        self.assertEqual(event["out_chars"], len(out))
        self.assertGreater(event["raw_chars"], event["out_chars"])


PLAIN = """--- alt/a.c\t2024-01-01 10:00:00
+++ neu/a.c\t2024-01-02 10:00:00
@@ -1,4 +1,4 @@
 int main() {
-  return 0;
+  return 1;
 }

"""

TRICKY = """diff --git a/sql/q.sql b/sql/q.sql
index 111..222 100644
--- a/sql/q.sql
+++ b/sql/q.sql
@@ -1,5 +1,5 @@
 select 1

--- alter Kommentar
+++ neuer Kommentar
-diff --git a/x b/x
+@@ -1 +1 @@
 ende
\\ No newline at end of file
diff --git "a/mit leer/\\303\\244.txt" "b/mit leer/\\303\\244.txt"
index 111..222 100644
--- "a/mit leer/\\303\\244.txt"
+++ "b/mit leer/\\303\\244.txt"
@@ -1 +1 @@
-eins
+zwei
diff --git a/leer.txt b/leer.txt
new file mode 100644
index 000..111
diff --git a/Foo.Designer.cs b/Foo.Designer.cs
index 111..222 100644
--- a/Foo.Designer.cs
+++ b/Foo.Designer.cs
@@ -1 +1 @@
-a
+b
"""


class SummarizeTest(unittest.TestCase):
    def test_plain_unified_diff(self):
        out = reader.summarize(PLAIN, max_chars=4000).split("\n")
        self.assertEqual(out[0], f"== Diff: 1 file, +1 −1 (raw {len(PLAIN)} chars)")
        self.assertIn("  neu/a.c  +1 −1", out)
        self.assertEqual(out[-5:], ["@@ -1,3 +1,3 @@", " int main() {", "-  return 0;", "+  return 1;", " }"])

    def test_content_that_looks_like_headers_and_quoted_paths(self):
        out = reader.summarize(TRICKY, max_chars=4000).split("\n")
        self.assertTrue(out[0].startswith("== Diff: 4 files, +4 −4"), out[0])
        for line in ("--- alter Kommentar", "+++ neuer Kommentar", "-diff --git a/x b/x", "+@@ -1 +1 @@", "\\ No newline at end of file"):
            self.assertIn(line, out)
        self.assertIn("  sql/q.sql  +2 −2", out)
        self.assertIn("  mit leer/ä.txt  +1 −1", out)
        self.assertIn("  leer.txt  (new, empty)", out)
        self.assertIn("  1 generated/minified file, +1 −1, not shown: Foo.Designer.cs", out)
        self.assertIn("== mit leer/ä.txt  +1 −1", out)

    def test_only_file(self):
        out = reader.summarize(TRICKY, max_chars=4000, only_file="Foo.Designer.cs").split("\n")
        self.assertEqual(out[1:], ["== Foo.Designer.cs  +1 −1  [generated/minified file]", "@@ -1,1 +1,1 @@", "-a", "+b"])
        full = reader.summarize(TRICKY, max_chars=4000, only_file="sql/q.sql", context=0)
        self.assertIn(" select 1", full.split("\n"))     # context is not trimmed for a single file
        self.assertIn("Not in this diff. Similar: sql/q.sql", reader.summarize(TRICKY, max_chars=4000, only_file="q.sq"))

    def test_context_zero_and_no_text(self):
        out = reader.summarize(TRICKY, max_chars=4000, context=0).split("\n")
        self.assertNotIn(" select 1", out)
        self.assertNotIn(" ende", out)
        self.assertNotIn("\\ No newline at end of file", out)       # it belonged to the context line
        self.assertIn("\\ No newline at end of file", reader.summarize(TRICKY.replace(" ende", "+ende").replace("-1,5 +1,5", "-1,4 +1,5"),
                                                                       max_chars=4000, context=0).split("\n"))
        self.assertIn("No diff found", reader.summarize("hallo\nwelt\n", max_chars=4000))
        self.assertIn("No diff found", reader.summarize("", max_chars=4000))

    def test_groups_by_name_and_path_never_by_line_length(self):
        def category(path, body="@@ -1 +1 @@\n-a\n+b\n"):
            text = f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n{body}"
            return reader.parse(text)[0].files[0].category
        expect = {"lock": ["package-lock.json", "sub/packages-lock.json", "composer.lock", "yarn.lock", "pnpm-lock.yaml",
                           "Cargo.lock", "poetry.lock", "uv.lock", "Gemfile.lock"],
                  "meta": ["Assets/A.cs.meta", "Assets/Folder.meta"],
                  "unity": ["A.unity", "B.prefab", "C.asset", "D.mat", "E.anim", "F.controller"],
                  "generated": ["x.min.js", "x.min.css", "Form.g.cs", "Form.Designer.cs", "Api.generated.ts", "dist/a.js",
                                "pkg/build/a.py", "node_modules/x/index.js", "App/obj/x.cs", "bin/tool.sh", "a.js.map"],
                  "source": ["src/a.cs", "README.md", "locale/de.json", "distribution/a.py", "builder.py", "a.minjs.txt",
                             "designer.cs", "lockfile.py", "metadata.json", "src/dist.py"]}
        for group, paths in expect.items():
            for path in paths:
                self.assertEqual(category(path), group, path)
        long_line = "@@ -1 +1 @@\n-" + "a" * 50000 + "\n+" + "b" * 50000 + "\n"
        self.assertEqual(category("docs/text.md", long_line), "source")
        self.assertEqual(category("i18n/de.json", long_line), "source")

    def test_lfs_pointer_is_found_by_content(self):
        pointer = "version https://git-lfs.github.com/spec/v1\n+oid sha256:" + "a" * 64 + "\n+size 12\n"
        new = "diff --git a/m.fbx b/m.fbx\nnew file mode 100644\n--- /dev/null\n+++ b/m.fbx\n@@ -0,0 +1,3 @@\n+" + pointer
        self.assertEqual(reader.parse(new)[0].files[0].category, "lfs")
        doc = ("diff --git a/doc.md b/doc.md\n--- a/doc.md\n+++ b/doc.md\n@@ -1,2 +1,3 @@\n Ein Zeiger sieht so aus:\n"
               "+version https://git-lfs.github.com/spec/v1\n Ende\n")
        self.assertEqual(reader.parse(doc)[0].files[0].category, "source")
        binary = "diff --git a/a.bin b/a.bin\nindex 1..2 100644\nBinary files a/a.bin and b/a.bin differ\n"
        self.assertEqual(reader.parse(binary)[0].files[0].category, "binary")

    def test_whitespace_only_hunk_collapses_next_to_a_real_change(self):
        body = ["@@ -1,12 +1,12 @@", " a", "-  b", "+    b", *[f" c{i}" for i in range(8)], "-d", "+e"]
        text = "diff --git a/x.cs b/x.cs\n--- a/x.cs\n+++ b/x.cs\n" + "\n".join(body) + "\n"
        out = reader.summarize(text, max_chars=4000).split("\n")
        self.assertIn("@@ -1,3 +1,3 @@ whitespace-only change (+1 −1), not shown", out)
        self.assertNotIn("+    b", out)
        self.assertIn("@@ -10,2 +10,2 @@", out)
        self.assertIn("+e", out)
        self.assertIn("+    b", reader.summarize(text, max_chars=4000, only_file="x.cs").split("\n"))
        self.assertIn("+    b", reader.summarize(text.replace("x.cs", "x.yaml"), max_chars=4000).split("\n"))

    def test_budget_keeps_files_whole(self):
        def file_diff(name, count):
            lines = "".join(f"+{name} Zeile {i} mit etwas Inhalt\n" for i in range(count))
            return f"diff --git a/{name} b/{name}\nnew file mode 100644\n--- /dev/null\n+++ b/{name}\n@@ -0,0 +1,{count} @@\n{lines}"
        text = file_diff("a.py", 10) + file_diff("gross.py", 400) + file_diff("b.py", 10) + file_diff("c.py", 300)
        out = reader.summarize(text, max_chars=3000)
        lines = out.split("\n")
        self.assertLess(len(out), 3000)
        for name, count in (("a.py", 10), ("b.py", 10)):
            for i in range(count):
                self.assertIn(f"+{name} Zeile {i} mit etwas Inhalt", lines)
        self.assertNotIn("gross.py Zeile", out)
        self.assertNotIn("c.py Zeile", out)
        self.assertIn("Not shown, budget too small (2 of 4 changed files): gross.py (~", out)
        self.assertIn("c.py (~", out)
        self.assertIn("--file <path>", lines[-1])
        self.assertIn("  gross.py  +400  (new)", lines)
        # A single file larger than the budget is cut inside its only block, and says so.
        one = reader.summarize(text, max_chars=3000, only_file="gross.py").split("\n")
        self.assertIn("+gross.py Zeile 0 mit etwas Inhalt", one)
        self.assertNotIn("+gross.py Zeile 399 mit etwas Inhalt", one)
        self.assertRegex(one[-1], r"^… Budget reached: this change block is cut after \d+ of 401 lines \(in full with --budget \d+\)$")
        need = int(one[-1].rsplit(" ", 1)[1].rstrip(")"))
        whole = reader.summarize(text, max_chars=need * 4, only_file="gross.py").split("\n")
        self.assertIn("+gross.py Zeile 399 mit etwas Inhalt", whole)
        self.assertFalse(any("Budget reached" in l for l in whole))

    def test_budget_in_file_mode_stops_between_blocks(self):
        hunks = "".join(f"@@ -{i * 100},1 +{i * 100},1 @@\n-alt {i} {'x' * 80}\n+neu {i} {'y' * 80}\n" for i in range(1, 30))
        text = "diff --git a/x.cs b/x.cs\n--- a/x.cs\n+++ b/x.cs\n" + hunks
        out = reader.summarize(text, max_chars=1500, only_file="x.cs").split("\n")
        self.assertRegex(out[-1], r"^… Budget reached: change blocks (\d+)–29 of 29 missing")
        first_missing = int(out[-1].split("change blocks ")[1].split("–")[0])
        self.assertTrue(out[-2].startswith(f"+neu {first_missing - 1} "))     # the last block shown is whole

    def test_many_files_truncate_the_overview_with_a_note(self):
        text = "".join(f"diff --git a/src/datei_{i}.py b/src/datei_{i}.py\n--- a/src/datei_{i}.py\n+++ b/src/datei_{i}.py\n"
                       f"@@ -1 +1 @@\n-a\n+b\n" for i in range(300))
        out = reader.summarize(text, max_chars=2000)
        self.assertRegex(out, r"… \d+ more files, \+\d+ −\d+ \(budget")
        self.assertLess(len(out), 4000)

    def test_several_commits_in_one_text(self):
        commit = ("commit {h}\nAuthor: A B <a@example.invalid>\nDate:   2026-01-01\n\n    Betreff {n}\n\n"
                  "diff --git a/f{n}.py b/f{n}.py\n--- a/f{n}.py\n+++ b/f{n}.py\n@@ -1 +1 @@\n-a\n+b{n}\n")
        text = commit.format(h="a" * 40, n=1) + "\n" + commit.format(h="b" * 40, n=2)
        out = reader.summarize(text, max_chars=4000).split("\n")
        self.assertIn("== Commit aaaaaaaaaaaa: Betreff 1 (A B, 2026-01-01)", out)
        self.assertIn("== Commit bbbbbbbbbbbb: Betreff 2 (A B, 2026-01-01)", out)
        self.assertIn("+b1", out)
        self.assertIn("+b2", out)

    def test_redaction_in_summarize(self):
        text = "diff --git a/c.ini b/c.ini\n--- a/c.ini\n+++ b/c.ini\n@@ -1 +1 @@\n-x\n+password = geheim12345\n"
        self.assertIn("+password = <redacted>", reader.summarize(text, max_chars=2000))


class LooksLikeDiffTest(unittest.TestCase):
    def test_positives(self):
        merge = "commit abc\n\ndiff --cc src/a.py\nindex 1,2..3\n--- a/src/a.py\n+++ b/src/a.py\n@@@ -1,1 -1,1 +1,1 @@@\n- a\n -b\n++c\n"
        for text in (TRICKY, PLAIN, merge, TRICKY.replace("\n", "\r\n"), "Vorspann\n" * 50 + TRICKY,
                     "diff --git a/a.png b/a.png\nBinary files a/a.png and b/a.png differ\n",
                     "diff --git a/a b/b\nsimilarity index 100%\nrename from a\nrename to b\n"):
            self.assertTrue(reader.looks_like_diff(text), text[:60])

    def test_negatives(self):
        for text in ("", "kurz", "ein ganz normaler Text\nmit mehreren Zeilen\n" * 20,
                     "--- Abschnitt ---\n+++ wichtig +++\nkein Hunk danach\n", "- Liste\n- noch ein Punkt\n+ plus\n" * 10,
                     "Man ruft `diff --git a/x b/x` auf, um zu vergleichen.\n" * 5,
                     "diff --git a/x b/x\nsteht hier nur als Beispiel im Text\n" * 3,
                     "x\n" * 500 + TRICKY, None, 42):
            self.assertFalse(reader.looks_like_diff(text), str(text)[:60])


if __name__ == "__main__":
    unittest.main()
