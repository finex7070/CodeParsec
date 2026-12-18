"""Safety net for output shortening: realistic tool outputs and what must survive them.

Each case in tests/fixtures/shortening/ is a raw output (`<name>.txt`) and a spec (`<name>.toml`):
  tool              Bash, PowerShell, Grep or run
  command           the command (for Grep: the pattern)
  must_keep         substrings that must appear in the shortened text
  must_keep_regex   regular expressions that must match the shortened text
  must_not_keep     noise that must be gone (used sparingly)
  max_ratio         upper limit for shortened / original length
  shortened         false when the output must pass through unchanged (default true)
  exit_code         exit code handed to `codeparsec run`
  stderr_file       file with stderr for Bash/PowerShell
  archive_must_not_contain   strings the redacted archive must not hold
  expected_failure  reason, for a known gap that is not fixed yet
Every case runs through the same entry point as in real use: `compress.process` (what the
PostToolUse hook calls) for Bash, PowerShell and Grep, `runner.command` for `codeparsec run`.
"""
import os
import re
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "lib"))

from codeparsec.core import config, redaction  # noqa: E402
from codeparsec.engine import archive, compress, runner  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "shortening"
_COMPRESS_MARKER = re.compile(
    r"\[CodeParsec: (?:shortened \(|\w+ summarised\.).*?"
    r"Original: codeparsec get (?P<id>[0-9a-f]{8})\b")
_RUN_MARKER = re.compile(
    r"\[CodeParsec run: Exit (?P<exit>-?\d+), (?P<lines>\d+) lines, (?P<hidden>\d+) hidden;.*?"
    r"Original: codeparsec get (?P<id>[0-9a-f]{8})\b")


def _read(path: Path) -> str:
    with path.open(encoding="utf-8", newline="") as fh:      # keep CRLF as it is in the file
        return fh.read()


def _cases() -> list[tuple[str, dict]]:
    cases = []
    for spec_path in sorted(FIXTURES.glob("*.toml")):
        with spec_path.open("rb") as fh:
            spec = tomllib.load(fh)
        spec["stdout"] = _read(FIXTURES / spec.get("output", f"{spec_path.stem}.txt"))
        spec["stderr"] = _read(FIXTURES / spec["stderr_file"]) if spec.get("stderr_file") else ""
        cases.append((spec_path.stem, spec))
    return cases


class ShorteningFixtureTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        old = {k: os.environ.get(k) for k in ("CODEPARSEC_HOME", "CLAUDE_PLUGIN_DATA")}
        self.addCleanup(self._restore, old)
        os.environ["CODEPARSEC_HOME"] = str(Path(self._tmp.name) / "home")
        os.environ.pop("CLAUDE_PLUGIN_DATA", None)
        Path(os.environ["CODEPARSEC_HOME"]).mkdir()
        self.cfg = config.load()

    @staticmethod
    def _restore(old):
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    # -- running a case --------------------------------------------------------------------------

    def _shorten(self, spec: dict) -> tuple[str, str, bool]:
        """(shown text, the original as the archive should hold it before redaction, shortened?)."""
        tool, command = spec["tool"], spec["command"]
        stdout, stderr = spec["stdout"], spec["stderr"]
        if tool == "run":
            path = Path(self._tmp.name) / "output.log"
            path.write_bytes(stdout.encode("utf-8"))
            code, shown = runner.command(self.cfg, ["--file", str(path), "--exit", str(spec.get("exit_code", 0)), "--", command])
            self.assertEqual(code, spec.get("exit_code", 0), "the exit code is passed on")
            return shown, stdout.replace("\r\n", "\n"), "codeparsec get " in shown
        if tool == "Grep":
            response = {"mode": "content", "numFiles": 0, "filenames": [], "content": stdout, "numLines": stdout.count("\n")}
            updated = compress.process(self.cfg, "Grep", {"pattern": command, "output_mode": "content"}, response)
            return (stdout if updated is None else updated["content"]), stdout.replace("\r\n", "\n"), updated is not None
        response = {"stdout": stdout, "stderr": stderr, "interrupted": False, "isImage": False, "noOutputExpected": False}
        updated = compress.process(self.cfg, tool, {"command": command}, response)
        filled = {f: v.replace("\r\n", "\n") for f, v in (("stdout", stdout), ("stderr", stderr)) if v}
        original = "\n".join(f"--- {f} ---\n{v}" for f, v in filled.items()) if len(filled) > 1 else next(iter(filled.values()))
        if updated is None:
            return "\n".join(v for v in (stdout, stderr) if v), original, False
        return "\n".join(updated[f] for f in ("stdout", "stderr") if updated.get(f)), original, True

    def _check(self, name: str, spec: dict) -> None:
        shown, original, shortened = self._shorten(spec)
        where = f"[{name}]"
        if not spec.get("shortened", True):
            self.assertFalse(shortened, f"{where} the output should pass through unchanged")
        else:
            self.assertTrue(shortened, f"{where} the output should have been shortened")
        for needle in spec.get("must_keep", []):
            self.assertIn(needle, shown, f"{where} missing after shortening: {needle!r}")
        for pattern in spec.get("must_keep_regex", []):
            self.assertRegex(shown, pattern, f"{where} no match after shortening: {pattern!r}")
        for needle in spec.get("must_not_keep", []):
            self.assertNotIn(needle, shown, f"{where} noise should be gone: {needle!r}")
        if "max_ratio" in spec:
            ratio = len(shown) / len(spec["stdout"] + spec["stderr"])
            self.assertLessEqual(ratio, spec["max_ratio"], f"{where} shortened only to {ratio:.2f} of the original")
        if not shortened:
            return
        self.assertNotIn("codeparsec get <ID>", shown, f"{where} placeholder pointer left in the text")
        if spec["tool"] == "run":
            m = _RUN_MARKER.search(shown)
            self.assertIsNotNone(m, f"{where} no run marker with line count and pointer")
            self.assertEqual(int(m["lines"]), original.count("\n") + 1, f"{where} marker states the wrong original size")
        else:
            m = _COMPRESS_MARKER.search(shown)
            self.assertIsNotNone(m, f"{where} no marker with pointer")
        stored = archive.load(m["id"])
        self.assertIsNotNone(stored, f"{where} archive entry {m['id']} not found")
        self.assertEqual(stored, redaction.redact(original)[0], f"{where} archived original differs from the input")
        for secret in spec.get("archive_must_not_contain", []):
            self.assertNotIn(secret, stored, f"{where} archive holds unredacted {secret!r}")


def _make_test(name: str, spec: dict):
    def test(self):
        self._check(name, spec)
    test.__doc__ = spec.get("description")
    if spec.get("expected_failure"):
        test = unittest.expectedFailure(test)
    return test


for _name, _spec in _cases():
    setattr(ShorteningFixtureTest, f"test_{_name}", _make_test(_name, _spec))


class FixtureFilesTest(unittest.TestCase):
    def test_there_are_enough_cases_and_every_spec_has_a_known_tool(self):
        cases = _cases()
        self.assertGreaterEqual(len(cases), 20)
        for name, spec in cases:
            self.assertIn(spec.get("tool"), ("Bash", "PowerShell", "Grep", "run"), name)
            self.assertTrue(spec.get("command"), name)

    def test_crlf_fixtures_really_contain_crlf(self):
        crlf = list(FIXTURES.glob("*crlf*.txt"))
        self.assertTrue(crlf)
        for path in crlf:
            self.assertIn(b"\r\n", path.read_bytes(), f"{path.name} lost its CRLF line ends (check .gitattributes)")


if __name__ == "__main__":
    unittest.main()
