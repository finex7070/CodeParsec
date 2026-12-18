"""Regression tests for the fixes from the code review of 10.12.2026."""
import io
import sys
import threading
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "lib"))

from codeparsec.engine import cli, hooks  # noqa: E402


class CliTimeoutTest(unittest.TestCase):
    def test_a_timeout_does_not_send_the_command_again(self):
        calls = []

        def slow(path, payload, timeout):
            calls.append(payload["argv"])
            raise TimeoutError("timed out")
        err = io.StringIO()
        with mock.patch.object(cli.client, "port_is_free", lambda: False), mock.patch.object(cli.client, "request", slow), \
                redirect_stderr(err):
            code = cli._forward(["sessions", "search", "build"])
        self.assertEqual(code, 1)
        self.assertEqual(len(calls), 1)
        self.assertIn("Do not repeat it", err.getvalue())

    def test_a_refused_connection_still_starts_the_daemon(self):
        answers = iter([ConnectionRefusedError("refused"), {"code": 0, "text": ""}])

        def flaky(path, payload, timeout):
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return answer
        started = []
        fake_launcher = SimpleNamespace(ensure_daemon=lambda: started.append(1) or (True, ""))
        with mock.patch.object(cli.client, "port_is_free", lambda: False), mock.patch.object(cli.client, "request", flaky), \
                mock.patch.dict(sys.modules, {"codeparsec.engine.launcher": fake_launcher}):
            self.assertEqual(cli._forward(["status"]), 0)
        self.assertEqual(started, [1])


class MultiEditTest(unittest.TestCase):
    def test_post_tool_use_sees_multi_edit(self):
        import json
        hooks_file = Path(__file__).resolve().parents[1] / "plugin" / "hooks" / "hooks.json"
        matchers = [g.get("matcher", "") for g in json.loads(hooks_file.read_text(encoding="utf-8"))["hooks"]["PostToolUse"]]
        self.assertTrue(any("MultiEdit" in m.split("|") for m in matchers))
        seen = []
        engine = SimpleNamespace(known=lambda sid: SimpleNamespace(id="s1", cwd="C:/p", resolution=None, delta=None,
                                                                      note_edit=lambda path: None),
                                 config_for_session=lambda s: SimpleNamespace(enabled=lambda name: name == "delta_reads", get=lambda *a: ""),
                                 lock=threading.RLock())
        with mock.patch.object(hooks.delta, "note_write", lambda state, path: seen.append(path)):
            hooks.post_tool_use(engine, {"session_id": "s1", "tool_name": "MultiEdit", "tool_input": {"file_path": "C:/p/A.cs"}})
        self.assertEqual(seen, ["C:/p/A.cs"])


if __name__ == "__main__":
    unittest.main()
