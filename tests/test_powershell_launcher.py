"""plugin/bin/codeparsec.ps1: PowerShell reaches the engine with the arguments as typed."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / "plugin" / "bin"
SHELLS = [s for s in ("pwsh", "powershell") if shutil.which(s)]

# Stands in for the engine: prints what arrived and ends with a code of its own.
FAKE = """import json, sys
sys.stdout.reconfigure(encoding="utf-8")
print(json.dumps({"args": sys.argv[1:], "stdin": sys.stdin.read() if "-" in sys.argv else ""}, ensure_ascii=False))
sys.exit(3)
"""


@unittest.skipUnless(SHELLS, "no PowerShell")
class PowerShellLauncherTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "with space"
        engine = self.root / "lib" / "codeparsec" / "engine"
        engine.mkdir(parents=True)
        (engine / "cli.py").write_text(FAKE, encoding="utf-8")
        (self.root / "bin").mkdir()
        for name in ("codeparsec", "codeparsec.ps1"):              # the Bash script lies next to it, as installed
            shutil.copy(BIN / name, self.root / "bin" / name)
        self.env = {**os.environ, "CODEPARSEC_HOME": str(self.root / "home"),
                    "PATH": os.pathsep.join([str(self.root / "bin"), str(Path(sys.executable).parent), os.environ["PATH"]])}

    def run_line(self, shell, line):
        line = "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); " + line + "; exit $LASTEXITCODE"
        policy = ["-ExecutionPolicy", "Bypass"] if os.name == "nt" else []
        proc = subprocess.run([shell, "-NoProfile", "-NonInteractive", *policy, "-Command", line], capture_output=True, env=self.env)
        self.assertEqual(proc.returncode, 3, proc.stderr.decode("utf-8", "replace"))
        return json.loads(proc.stdout.decode("utf-8"))

    def test_arguments_arrive_as_typed(self):
        cases = {
            "codeparsec code outline A.cs B.cs --public": ["code", "outline", "A.cs", "B.cs", "--public"],
            "codeparsec diff show HEAD --grep 'A|--b c'": ["diff", "show", "HEAD", "--grep", "A|--b c"],
            "codeparsec data x.csv --columns a,b": ["data", "x.csv", "--columns", "a,b"],
            "codeparsec run -- dotnet test -p:X=1 -v:q --nologo -- a": ["run", "--", "dotnet", "test", "-p:X=1", "-v:q", "--nologo", "--", "a"],
            "codeparsec run -p:X=1 -v:q": ["run", "-p:X=1", "-v:q"],
            "$f = 'A.cs', 'B.cs'; codeparsec code outline $f": ["code", "outline", "A.cs", "B.cs"],
            "codeparsec memory add 'Grö\u00dfe'": ["memory", "add", "Grö\u00dfe"],
            "if (1) { codeparsec diff show HEAD -- a.py 2>&1 | Select-Object -First 5 }": ["diff", "show", "HEAD", "--", "a.py"],
        }
        for shell in SHELLS:
            for line, want in cases.items():
                with self.subTest(shell=shell, line=line):
                    self.assertEqual(self.run_line(shell, line)["args"], want)

    def test_piped_input_arrives(self):
        for shell in SHELLS:
            with self.subTest(shell=shell):
                self.assertEqual(self.run_line(shell, "'Grö\u00dfe' | codeparsec logs -")["stdin"].strip("\ufeff\r\n"), "Grö\u00dfe")


if __name__ == "__main__":
    unittest.main()
