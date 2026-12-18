"""Tests for the code reader and the read guard."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "lib"))

from codeparsec.core import config  # noqa: E402
from codeparsec.engine import guard  # noqa: E402
from codeparsec.engine.code import commands as code_commands  # noqa: E402
from codeparsec.engine.code import outline  # noqa: E402

try:
    import tree_sitter  # noqa: F401
    HAVE_TS = True
except ImportError:
    HAVE_TS = False

CS = """using System;

namespace Shop.Data
{
    /// <summary>Speichert Dinge.</summary>
    public interface IRepository
    {
        void Save(string item);
    }

    public class FileRepository : IRepository
    {
        [SerializeField] private int retries = 3;
        public const int Max = 10;
        public string Name { get; private set; }
        public event Action<string> Saved;

        public FileRepository(string name) { Name = name; }

        /// <summary>Schreibt einen Eintrag.</summary>
        public void Save(string item)
        {
            Console.WriteLine(item);
        }

        public void Save(string item, int times)
        {
            for (var i = 0; i < times; i++) Save(item);
        }

        private bool Check() => retries > 0;

        public enum Mode { Fast, Safe }
    }
}
"""

PY = '''import os


def helper(x: int, *rest) -> int:
    return x


class Service(Base):
    """Doc."""
    limit = 3

    def __init__(self, repo):
        self.repo = repo

    @staticmethod
    def create() -> "Service":
        def inner():
            return 1
        return Service(None)

    def _hidden(self):
        pass
'''

PHP = """<?php
namespace App;

interface Repository { public function save(string $item): bool; }

final class Service extends Base implements Repository
{
    use Loggable;
    const LIMIT = 3;
    private Repository $repo;

    public function __construct(Repository $repo) { $this->repo = $repo; }

    public function save(string $item): bool
    {
        return $this->repo->save($item);
    }

    protected static function make(): self { return new self(new FileRepository()); }
}

function format_message(string $msg): string { return trim($msg); }
"""


class Files(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name).resolve()
        self._old_home = os.environ.get("CODEPARSEC_HOME")
        os.environ["CODEPARSEC_HOME"] = str(self.dir / "home")
        (self.dir / "home").mkdir()
        for name, text in (("Repo.cs", CS), ("svc.py", PY), ("Service.php", PHP)):
            (self.dir / name).write_text(text, encoding="utf-8")

    def tearDown(self):
        if self._old_home is None:
            os.environ.pop("CODEPARSEC_HOME", None)
        else:
            os.environ["CODEPARSEC_HOME"] = self._old_home
        self._tmp.cleanup()


@unittest.skipUnless(HAVE_TS, "tree-sitter is not installed")
class OutlineTest(Files):
    def outline(self, name: str, **opts) -> str:
        return outline.render_outline(outline.parse(self.dir / name), outline.OutlineOptions(**opts))[0]

    def test_csharp(self):
        text = self.outline("Repo.cs")
        for expected in ("3-35 namespace Shop.Data", "6-9 public interface IRepository", "8 void Save(string item)",
                         "[SerializeField] private int retries", "public const int Max = 10",
                         "public string Name { get; private set; }", "public event Action<string> Saved",
                         "public FileRepository(string name)", "21-24 public void Save(string item)",
                         "31 private bool Check()", "public enum Mode { Fast, Safe }"):
            self.assertIn(expected, text)
        self.assertNotIn("Console.WriteLine", text)                 # no bodies
        self.assertNotIn("Schreibt einen Eintrag", text)            # no doc comments

    def test_csharp_filters(self):
        public = self.outline("Repo.cs", public_only=True)
        self.assertNotIn("Check()", public)
        self.assertNotIn("retries", public)
        self.assertIn("void Save(string item)", public)             # interface members count as public
        types = self.outline("Repo.cs", types_only=True)
        self.assertIn("public class FileRepository", types)
        self.assertNotIn("Save(", types)
        self.assertEqual([l.strip().split(" ", 1)[1] for l in self.outline("Repo.cs", match="times").splitlines() if "Save" in l],
                         ["public void Save(string item, int times)"])

    def test_python_and_php(self):
        py = self.outline("svc.py")
        for expected in ("4-5 def helper(x: int, *rest) -> int", "8-22 class Service(Base)", "  12-13 def __init__(self, repo)",
                         '@staticmethod def create() -> "Service"', "def _hidden(self)"):
            self.assertIn(expected, py)
        self.assertNotIn("inner", py)                                # nested functions are bodies
        self.assertNotIn("_hidden", self.outline("svc.py", public_only=True))
        php = self.outline("Service.php")
        for expected in ("namespace App", "interface Repository", "final class Service extends Base implements Repository",
                         "const LIMIT = 3", "private Repository $repo", "public function save(string $item): bool",
                         "protected static function make(): self", "function format_message(string $msg): string"):
            self.assertIn(expected, php)
        self.assertNotIn("make()", self.outline("Service.php", public_only=True))

    def test_budget_cuts_and_continues(self):
        parsed = outline.parse(self.dir / "Repo.cs")
        text, cont = outline.render_outline(parsed, outline.OutlineOptions(max_chars=150))
        self.assertIsNotNone(cont)
        rest, cont2 = outline.render_outline(parsed, outline.OutlineOptions(from_line=cont))
        self.assertIsNone(cont2)
        self.assertIn("private bool Check()", rest)
        self.assertNotIn("public interface IRepository", rest)

    def test_find_and_read(self):
        parsed = outline.parse(self.dir / "Repo.cs")
        self.assertEqual(len(outline.find(parsed, "Save")), 3)
        self.assertEqual([e.names[0] for e in outline.find(parsed, "FileRepository.Save(string,int)")], ["FileRepository.Save"])
        self.assertEqual([e.start for e in outline.find(parsed, "Save:27")], [26])
        self.assertEqual([e.kind for e in outline.find(parsed, "FileRepository")], ["class"])      # not the constructor
        text = outline.render_symbol(parsed, outline.find(parsed, "Save(string)")[1], 5000)
        self.assertTrue(text.startswith("# 20-24 method FileRepository.Save"))                     # doc comment included
        self.assertIn("Console.WriteLine(item);", text)
        self.assertIn("cut at line", outline.render_symbol(parsed, outline.find(parsed, "FileRepository")[0], 200))

    def test_commands_batch(self):
        cwd = str(self.dir)
        code, text = code_commands.run(["outline", "Repo.cs", "svc.py", "fehlt.cs", "notes.txt"], cwd)
        self.assertEqual(code, 0)
        self.assertEqual(text.count("== "), 4)
        self.assertIn("== Repo.cs (36 lines", text)
        self.assertIn("Unreadable", text)
        self.assertIn("No outline for files", text)
        code, text = code_commands.run(["read", "Repo.cs::Check", "svc.py::Service.create", "Repo.cs::Save", "Repo.cs::Nix"], cwd)
        self.assertEqual(code, 0)
        self.assertIn("private bool Check() => retries > 0;", text)
        self.assertIn("return Service(None)", text)
        self.assertIn("3 matches", text)
        self.assertIn("No symbol with this name", text)
        code, text = code_commands.run(["read", "Repo.cs", "Check", "Mode"], cwd)                   # file once, then symbols
        self.assertEqual((code, text.count("== Repo.cs::")), (0, 2))
        self.assertEqual(code_commands.run(["read", "Repo.cs::Nix"], cwd)[0], 1)
        self.assertEqual(code_commands.run(["outline"], cwd)[0], 2)
        self.assertEqual(code_commands.run(["outline", "Repo.cs", "--budget"], cwd)[0], 2)


class GuardTest(Files):
    def setUp(self):
        super().setUp()
        self.big = self.dir / "Big.cs"
        # Real code: the guard turns away only when the outline finds something in the file.
        cs = "namespace A { public class B {\n" + "".join(f"  public void M{i}() {{ var x = {i}; }}\n" for i in range(700)) + "} }\n"
        self.big.write_text(cs, encoding="utf-8")
        self.big2 = self.dir / "Big2.cs"
        self.big2.write_text(cs.replace("class B", "class C"), encoding="utf-8")
        self.bigpy = self.dir / "big.py"
        self.bigpy.write_text("".join(f"def f{i}():\n    return {i}\n\n" for i in range(900)), encoding="utf-8")
        self.cfg = config.load()
        self.state = guard.GuardState()

    def read(self, path, now, **extra):
        return guard.check(self.state, self.cfg, "Read", {"file_path": str(path), **extra}, str(self.dir), now=now)

    def test_first_raw_read_of_a_type_is_turned_away_once(self):
        reason = self.read(self.big, 1000.0)
        self.assertIn("codeparsec code outline", reason)
        self.assertIn(str(self.big), reason)
        self.assertIsNone(self.read(self.big, 1010.0))          # deliberate repeat passes
        self.assertIsNone(self.read(self.big2, 1020.0))         # same type, later: passes
        self.assertIsNotNone(self.read(self.bigpy, 1030.0))     # other type: its own first time

    def test_several_reads_in_one_step_are_all_turned_away(self):
        self.assertIsNotNone(self.read(self.big, 1000.0))
        self.assertIsNotNone(self.read(self.big2, 1000.4))      # sent together, hint not seen yet
        self.assertIsNone(self.read(self.big, 1001.0))          # repeat inside the window still passes
        self.assertIsNone(self.read(self.big2, 1030.0))

    def test_a_repeat_closes_the_window_for_other_files(self):
        third = self.dir / "Big3.cs"
        third.write_text("// z\n" * 4000, encoding="utf-8")
        self.assertIsNotNone(self.read(self.big, 1000.0))
        self.assertIsNone(self.read(self.big, 1000.5))          # the model saw the hint and repeats on purpose
        self.assertIsNone(self.read(self.big2, 1000.9))         # so its next reads are no longer "the same step"
        self.assertIsNone(self.read(third, 1001.2))

    def test_reads_of_the_next_step_pass_without_a_repeat(self):
        self.assertIsNotNone(self.read(self.big, 1000.0))
        self.assertIsNone(self.read(self.big2, 1003.0))         # a model round trip later: once per file type

    def test_rearms_after_the_configured_hours(self):
        self.assertIsNotNone(self.read(self.big, 0.0))
        self.assertIsNone(self.read(self.big2, 4 * 3600.0))
        self.assertIsNotNone(self.read(self.big2, 5 * 3600.0 + 1))
        self.assertIsNone(self.read(self.big2, 5 * 3600.0 + 60))

    def test_never_turned_away(self):
        self.assertIsNone(self.read(self.dir / "Repo.cs", 1.0))                 # small
        self.assertIsNone(self.read(self.big, 1.0, offset=10, limit=50))        # partial
        self.assertIsNone(self.read(self.dir / "fehlt.cs", 1.0))                # missing
        notes = self.dir / "notes.txt"
        notes.write_text("x" * 50000, encoding="utf-8")
        self.assertIsNone(self.read(notes, 1.0))                                # no reader for this type
        self.assertEqual(self.state.turned_away_at, {})

    def test_switches(self):
        off = config.Config({**self.cfg.as_dict(), "switches": {**self.cfg.as_dict()["switches"], "read_guard": False}})
        self.assertIsNone(guard.check(self.state, off, "Read", {"file_path": str(self.big)}, str(self.dir), now=1.0))
        no_outline = config.Config({**self.cfg.as_dict(), "switches": {**self.cfg.as_dict()["switches"], "code_outline": False}})
        self.assertIsNone(guard.check(self.state, no_outline, "Read", {"file_path": str(self.big)}, str(self.dir), now=1.0))

    def test_shell_reads(self):
        bash = lambda cmd, now: guard.check(self.state, self.cfg, "Bash", {"command": cmd}, str(self.dir), now=now)
        for harmless in ("cat Big.cs | head -5", "sed -n '1,50p' Big.cs", "sed -n '1,100p;200,240p' Big.cs", "head -100 Big.cs",
                         "head -n 150 Big.cs", "cat Big.cs > out.txt", "cat > Big.cs <<'EOF'", "cd x && cat Big.cs",
                         "grep foo Big.cs", "cat $(ls)", "cat $F", "cat ${F}", "sed -n '/foo/p' Big.cs", "sed -i 's/a/b/' Big.cs",
                         "tail -f Big.cs", "codeparsec code outline Big.cs", "cat -A Big.cs"):
            self.assertIsNone(bash(harmless, 1.0), harmless)
        self.assertEqual(self.state.turned_away_at, {})
        reason = bash('cat "Big.cs"', 2.0)
        self.assertIn("Use Read only to edit", reason)
        self.assertIsNone(bash("cat Big2.cs", 60.0))

    def test_shell_reads_of_long_stretches_and_several_files(self):
        for cmd in ("cat Big.cs Big2.cs", "cat -n Big.cs", f'cd "{self.dir}" && cat -n Big.cs', "cd sub; cd .. && cat Big.cs",
                    "sed -n '1,400p' Big.cs", "sed -n '100,$p' Big.cs", "sed -n '1,100p;200,300p' Big.cs",
                    "head -n 300 Big.cs", "head -200 Big.cs", "tail -n 151 Big.cs", "ls; cat small.txt Big.cs"):
            reason = guard.check(guard.GuardState(), self.cfg, "Bash", {"command": cmd}, str(self.dir), now=1.0)
            self.assertIn("codeparsec code outline", reason or "", cmd)
        ps = guard.check(guard.GuardState(), self.cfg, "PowerShell", {"command": f'Set-Location "{self.dir}"; gc -Raw Big.cs'},
                         str(self.dir.parent), now=1.0)
        self.assertIn("codeparsec code outline", ps or "")

    def test_large_logs_are_turned_away_once_for_all_logs(self):
        lines = "\n".join(f"2024-05-01 10:00:{i % 60:02d} INFO worker {i} hat seine Arbeit erledigt" for i in range(400))
        a, b = self.dir / "server.log", self.dir / "worker-2024.log"
        a.write_text(lines, encoding="utf-8")
        b.write_text(lines, encoding="utf-8")
        reason = self.read(a, 1000.0)
        self.assertIn("codeparsec logs", reason)
        self.assertIn("--level warning", reason)
        self.assertIsNone(self.read(b, 1100.0))                                  # one turn-away covers all logs
        self.assertIsNotNone(self.read(self.big, 1200.0))                        # code is its own type
        off = config.Config({**self.cfg.as_dict(), "switches": {**self.cfg.as_dict()["switches"], "log_reader": False}})
        self.assertIsNone(guard.check(guard.GuardState(), off, "Read", {"file_path": str(a)}, str(self.dir), now=1.0))

    def test_large_data_files_are_turned_away_once_per_type(self):
        import json as _json
        big_json = self.dir / "daten.json"
        big_json.write_text(_json.dumps([{"id": i, "wert": "x" * 20} for i in range(600)]), encoding="utf-8")
        other_json = self.dir / "mehr.json"
        other_json.write_text(big_json.read_text(encoding="utf-8"), encoding="utf-8")
        reason = self.read(big_json, 1000.0)
        self.assertIn("codeparsec data", reason)
        self.assertIn("--path", reason)
        self.assertIsNone(self.read(other_json, 1100.0))                         # once per file type
        off = config.Config({**self.cfg.as_dict(), "switches": {**self.cfg.as_dict()["switches"], "data_reader": False}})
        self.assertIsNone(guard.check(guard.GuardState(), off, "Read", {"file_path": str(big_json)}, str(self.dir), now=1.0))

    def test_powershell_reads(self):
        ps = lambda cmd, now: guard.check(self.state, self.cfg, "PowerShell", {"command": cmd}, str(self.dir), now=now)
        for harmless in ("Get-Content Big.cs -TotalCount 50", "Get-Content Big.cs | Select-Object -First 5", "Get-ChildItem", "gc Big.cs -Tail 20"):
            self.assertIsNone(ps(harmless, 1.0), harmless)
        reason = ps(f'Get-Content "{self.big}"', 2.0)
        self.assertIn("codeparsec code outline", reason)
        self.assertIsNone(ps("gc Big2.cs", 60.0))

    def test_raw_read_paths(self):
        self.assertEqual(guard.raw_read_paths("Read", {"file_path": "a/b.cs"}, "C:/w"), [Path("C:/w") / "a/b.cs"])
        self.assertEqual(guard.raw_read_paths("Read", {"file_path": "b.cs", "limit": 10}, "."), [])
        self.assertEqual(guard.raw_read_paths("Edit", {"file_path": "b.cs"}, "."), [])
        if os.name == "nt":
            self.assertEqual(guard.raw_read_paths("Bash", {"command": "cat /c/Users/x/b.cs"}, "."), [Path("C:/Users/x/b.cs")])


if __name__ == "__main__":
    unittest.main()
