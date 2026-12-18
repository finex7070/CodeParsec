"""`codeparsec stats --discover`: large tool results per kind, from transcripts."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "lib"))

from codeparsec.engine import discover  # noqa: E402


def use(i, name, inp):
    return json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"t{i}", "name": name, "input": inp}]}})


def result(i, text):
    return json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{i}", "content": text}]}})


class DiscoverTest(unittest.TestCase):
    def test_families_sizes_and_shares(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "proj"
            folder.mkdir()
            rows = [use(1, "Bash", {"command": "cd src && dotnet build -c Release"}), result(1, "x" * 5000),
                    use(2, "Bash", {"command": "cat big.log"}), result(2, "y" * 3000),
                    use(3, "Read", {"file_path": "C:/p/A.cs"}), result(3, "z" * 4000),
                    use(4, "Grep", {"pattern": "a"}), result(4, "short"),
                    use(5, "Bash", {"command": "python -m pytest -q"}), result(5, "w" * 2500 + "\n[CodeParsec: Ausgabe gekürzt]")]
            (folder / "s.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"CODEPARSEC_TRANSCRIPTS": tmp}):
                found, sessions, results = discover.scan(14)
                code, text = discover.report(14)
        self.assertEqual((sessions, results), (1, 5))
        self.assertEqual(set(found), {"Bash: dotnet build", "Bash: cat", "Read .cs", "Bash: python -m pytest"})
        self.assertEqual(found["Bash: cat"].verbatim_calls, 1)
        self.assertEqual(found["Bash: python -m pytest"].shortened_calls, 1)
        self.assertEqual(code, 0)
        self.assertLess(text.index("Bash: dotnet build"), text.index("Bash: cat"))     # most unshortened first
        self.assertNotIn("xxxx", text)                                                # numbers only


if __name__ == "__main__":
    unittest.main()
