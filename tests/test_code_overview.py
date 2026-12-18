"""An unfiltered outline of a huge file shows the types with member counts instead of thousands of lines."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "lib"))

from codeparsec.engine.code import commands, outline  # noqa: E402

try:
    outline._parser_for(".cs")
    HAVE = True
except outline.Unsupported:
    HAVE = False


@unittest.skipUnless(HAVE, "tree-sitter-c-sharp missing")
class OverviewTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self._home = mock.patch.dict(os.environ, {"CODEPARSEC_HOME": str(self.tmp / "home")})
        self._home.start()
        methods = "\n".join(f"        public bool CheckNumber{i}(int value, string label) {{ return value > {i}; }}" for i in range(300))
        self.big = self.tmp / "Big.cs"
        self.big.write_text(f"namespace Game {{\n    public class Big {{\n{methods}\n    }}\n    class Small {{ void A() {{ }} }}\n}}\n",
                            encoding="utf-8")
        self.small = self.tmp / "Small.cs"
        self.small.write_text("namespace Game { public class S { public void Run() { } } }\n", encoding="utf-8")

    def tearDown(self):
        self._home.stop()
        self._tmp.cleanup()

    def test_huge_file_gets_the_overview(self):
        code, text = commands.run(["outline", str(self.big)], ".")
        self.assertEqual(code, 0)
        self.assertLess(len(text), 1500)
        self.assertIn("[300 members]", text)
        self.assertIn("[1 member]", text)
        self.assertIn("--match <text>", text)
        self.assertNotIn("CheckNumber17", text)

    def test_filters_and_small_files_keep_the_full_outline(self):
        code, text = commands.run(["outline", str(self.big), "--match", "CheckNumber17("], ".")
        self.assertIn("CheckNumber17", text)
        self.assertNotIn("members]", text)
        code, text = commands.run(["outline", str(self.small)], ".")
        self.assertIn("public void Run()", text)
        code, text = commands.run(["outline", str(self.big), "--budget", "20000"], ".")    # asked for it in full
        self.assertIn("CheckNumber299", text)


if __name__ == "__main__":
    unittest.main()
