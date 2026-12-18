"""Tests for the daemon: started in-process on a test port with its own data home."""
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "lib"))

from codeparsec.core import paths  # noqa: E402
from codeparsec.engine import client, daemon, hooks  # noqa: E402
from codeparsec.engine.state import Engine  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# Real code: the read guard turns away only when the outline finds something in the file.
BIG_CS = "namespace A { public class B {\n" + "".join(f"  public void M{i}() {{ var x = {i}; }}\n" for i in range(700)) + "} }\n"


class DaemonTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self._env = {k: os.environ.get(k) for k in ("CODEPARSEC_HOME", "CODEPARSEC_PORT", "CODEPARSEC_TRANSCRIPTS")}
        os.environ["CODEPARSEC_TRANSCRIPTS"] = str(self.tmp / "transcripts")       # never the real transcripts
        (self.tmp / "transcripts").mkdir()
        os.environ["CODEPARSEC_HOME"] = str(self.tmp / "home")
        os.environ["CODEPARSEC_PORT"] = str(free_port())
        paths.ensure_dir(paths.data_home())
        self.engine = Engine()
        self.engine.secret = client.ensure_secret()
        self.engine.ready = True
        self.server = daemon.Server(self.engine)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.work = self.tmp / "work"
        self.work.mkdir()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.engine.close_store()
        self.engine.close_sessions_index()
        self.thread.join(2)
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()

    def raw(self, path: str, payload=None, headers=None):
        url = f"http://127.0.0.1:{paths.port()}{path}"
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", **(headers or {})},
                                     method="POST" if data is not None else "GET")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            exc.close()
            return exc.code, {}

    def test_health(self):
        info = client.health()
        self.assertEqual((info["app"], info["ready"]), ("codeparsec", True))

    def test_second_daemon_cannot_bind_the_port(self):
        self.assertFalse(client.port_is_free())
        with self.assertRaises(OSError):
            daemon.Server(Engine())

    def test_secret_is_required(self):
        self.assertEqual(self.raw("/cli", {"argv": ["status"], "cwd": str(self.work)})[0], 403)
        self.assertEqual(self.raw("/session/register", {"session_id": "s1", "cwd": str(self.work)})[0], 403)
        wrong = {client.SECRET_HEADER: "falsch"}
        self.assertEqual(self.raw("/cli", {"argv": ["status"], "cwd": str(self.work)}, wrong)[0], 403)

    def test_browser_requests_are_refused(self):
        secret = {client.SECRET_HEADER: self.engine.secret}
        self.assertEqual(self.raw("/cli", {"argv": ["status"]}, {**secret, "Origin": "https://example.org"})[0], 403)
        self.assertEqual(self.raw("/health", headers={"Host": "evil.example.org"})[0], 403)

    def test_hooks_only_for_registered_sessions(self):
        self.assertEqual(self.raw("/hook/SessionEnd", {"session_id": "fremd"}), (200, {}))      # empty answer, no effect
        client.request("/session/register", {"session_id": "s1", "cwd": str(self.work)})
        self.assertIn("s1", self.engine.sessions)
        self.assertEqual(self.raw("/hook/SessionEnd", {"session_id": "s1"})[0], 200)
        self.assertNotIn("s1", self.engine.sessions)

    def test_registrations_survive_a_restart(self):
        client.request("/session/register", {"session_id": "bleibt", "cwd": str(self.work)})
        self.assertIn("bleibt", Engine().sessions)

    def test_session_start_asks_for_unassigned_folder_only(self):
        answer = client.request("/session/register", {"session_id": "s1", "cwd": str(self.work)})
        text = answer["hookSpecificOutput"]["additionalContext"]
        self.assertIn("has no CodeParsec project yet", text)
        self.assertIn("project assign --new", text)
        code = client.request("/cli", {"argv": ["project", "assign", "--new", "Testprojekt"], "cwd": str(self.work)})
        self.assertEqual(code["code"], 0)
        self.assertEqual(self.engine.sessions["s1"].resolution.kind, "project")     # running session sees it
        self.assertEqual(client.request("/session/register", {"session_id": "s2", "cwd": str(self.work)}), {})

    def test_cli_commands(self):
        run = lambda *argv: client.request("/cli", {"argv": list(argv), "cwd": str(self.work)})
        self.assertIn("not assigned yet", run("project", "show")["text"])
        self.assertEqual(run("project", "assign")["code"], 2)
        self.assertEqual(run("project", "assign", "Unbekannt")["code"], 1)
        self.assertEqual(run("project", "assign", "--none")["code"], 0)
        self.assertIn("no project", run("project", "show")["text"])
        self.assertEqual(run("project", "assign", "--new", "Mein", "Projekt")["code"], 0)
        self.assertIn("Mein Projekt", run("project", "list")["text"])
        status = run("status")["text"]
        self.assertIn("Mein Projekt", status)
        self.assertIn("read_guard", status)
        self.assertEqual(run("gibtesnicht")["code"], 2)
        for argv in (("project", "assign", "--help"), ("project", "assign", "--new", "--help"), ("code", "outline", "--help"),
                     ("logs", "--help"), ("get", "--help"), ("project", "assign", "--unsinn")):
            answer = run(*argv)
            self.assertNotIn("Assigned", answer["text"], argv)
        self.assertNotIn("--help", run("project", "list")["text"])
        self.assertIn("codeparsec logs", run("logs", "--help")["text"])

    def test_pre_tool_use_turns_a_large_raw_read_away_once(self):
        big = self.work / "Big.cs"
        big.write_text(BIG_CS, encoding="utf-8")
        client.request("/session/register", {"session_id": "s1", "cwd": str(self.work)})
        call = {"session_id": "s1", "cwd": str(self.work), "tool_name": "Read", "tool_input": {"file_path": str(big)}}
        status, answer = self.raw("/hook/PreToolUse", call)
        out = answer["hookSpecificOutput"]
        self.assertEqual((status, out["permissionDecision"]), (200, "deny"))
        self.assertIn("codeparsec code outline", out["permissionDecisionReason"])
        self.assertEqual(self.raw("/hook/PreToolUse", call), (200, {}))
        self.assertEqual(self.raw("/hook/PreToolUse", {**call, "tool_name": "Bash", "tool_input": {"command": "ls"}}), (200, {}))
        self.assertEqual(self.raw("/hook/PreToolUse", {**call, "session_id": "fremd"}), (200, {}))   # not turned away

    def test_auto_memory_is_replaced_only_in_a_project(self):
        # Without a project an entry could only go global and would show up in every other project.
        client.request("/session/register", {"session_id": "s1", "cwd": str(self.work)})
        target = str(self.tmp / ".claude" / "projects" / "x" / "memory" / "feedback_style.md")
        call = {"session_id": "s1", "cwd": str(self.work), "tool_name": "Write",
                "tool_input": {"file_path": target, "content": "short answers"}}
        self.assertEqual(self.raw("/hook/PreToolUse", call), (200, {}))
        answer = client.request("/cli", {"argv": ["project", "assign", "--new", "Work"], "cwd": str(self.work),
                                         "session_id": "s1"})
        self.assertEqual(answer["code"], 0, answer)
        client.request("/session/register", {"session_id": "s2", "cwd": str(self.work)})
        status, answer = self.raw("/hook/PreToolUse", {**call, "session_id": "s2"})
        self.assertEqual(answer["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_code_command_respects_the_switch(self):
        run = lambda *argv: client.request("/cli", {"argv": list(argv), "cwd": str(self.work)})
        self.assertEqual(run("code")["code"], 2)
        (paths.data_home() / "config.toml").write_text("[switches]\ncode_outline = false\n", encoding="utf-8")
        self.assertIn("switched off", run("code", "outline", "x.cs")["text"])

    def test_logs_command(self):
        log = self.work / "app.log"
        log.write_text("\n".join(["2024-05-01 10:00:00 ERROR Verbindung verloren"] * 30 + ["2024-05-01 10:00:09 INFO fertig"]), encoding="utf-8")
        run = lambda *argv: client.request("/cli", {"argv": list(argv), "cwd": str(self.work)})
        answer = run("logs", "app.log")
        self.assertEqual(answer["code"], 0)
        self.assertIn("Verbindung verloren", answer["text"])
        self.assertIn("×30", answer["text"])
        self.assertEqual(run("logs")["code"], 2)
        (paths.data_home() / "config.toml").write_text("[switches]\nlog_reader = false\n", encoding="utf-8")
        self.assertIn("switched off", run("logs", "app.log")["text"])

    def test_config_and_stats_commands(self):
        run = lambda *argv: client.request("/cli", {"argv": list(argv), "cwd": str(self.work)})
        self.assertIn("read_guard = on  (default)", run("config", "show")["text"])
        self.assertEqual(run("config", "set", "read_guard", "off")["code"], 0)
        shown = run("config", "show")["text"]
        self.assertIn("read_guard = off  (global)", shown)
        self.assertEqual(run("config", "set", "read_guard.min_chars", "123")["code"], 0)
        self.assertIn("read_guard.min_chars = 123  (global)", run("config", "show")["text"])
        self.assertEqual(run("config", "set", "read_guard", "vielleicht")["code"], 1)
        self.assertEqual(run("config", "set", "read_guard")["code"], 2)
        self.assertEqual(run("config", "set", "memory", "off", "--project")["code"], 1)            # folder has no project
        run("project", "assign", "--new", "P")
        self.assertEqual(run("config", "set", "memory", "off", "--project")["code"], 0)
        self.assertIn("memory = off  (project)", run("config", "show")["text"])
        self.assertIn("No measurements yet", run("stats")["text"])
        big = self.work / "Big.cs"
        big.write_text(BIG_CS, encoding="utf-8")
        run("config", "set", "read_guard", "on")
        client.request("/session/register", {"session_id": "s9", "cwd": str(self.work)})
        self.raw("/hook/PreToolUse", {"session_id": "s9", "cwd": str(self.work), "tool_name": "Read", "tool_input": {"file_path": str(big)}})
        self.assertIn("Read guard: turned away 1x", run("stats")["text"])
        self.assertEqual(run("stats", "--days")["code"], 2)

    def test_plugin_options_from_the_session_start(self):
        client.request("/session/register", {"session_id": "s1", "cwd": str(self.work), "plugin_options": {"read_guard": False}})
        big = self.work / "Big.cs"
        big.write_text(BIG_CS, encoding="utf-8")
        call = {"session_id": "s1", "cwd": str(self.work), "tool_name": "Read", "tool_input": {"file_path": str(big)}}
        self.assertEqual(self.raw("/hook/PreToolUse", call), (200, {}))             # guard switched off in the dialog
        client.request("/session/register", {"session_id": "s1", "cwd": str(self.work), "plugin_options": {"read_guard": True}})
        self.assertEqual(self.raw("/hook/PreToolUse", call)[1]["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_projects_get_a_node_in_the_memory_database_and_can_be_removed(self):
        run = lambda *argv: client.request("/cli", {"argv": list(argv), "cwd": str(self.work)})
        self.assertIn("Memory: 0 projects", run("status")["text"])
        run("project", "assign", "--new", "Graphprojekt")
        self.assertIn("Memory: 1 projects", run("status")["text"])                         # written on assignment
        client.request("/session/register", {"session_id": "s1", "cwd": str(self.work)})
        self.assertIn("Memory: 1 projects", run("status")["text"])
        pid = self.engine.sessions["s1"].resolution.project.id
        self.assertEqual(self.engine.store().get_node("Project", pid)["name"], "Graphprojekt")
        self.assertEqual(run("project", "remove", "Graphprojekt")["code"], 1)             # needs --confirm
        self.assertIsNotNone(self.engine.store().get_node("Project", pid))
        self.assertEqual(run("project", "remove", "Graphprojekt", "--confirm")["code"], 0)
        self.assertIsNone(self.engine.store().get_node("Project", pid))
        self.assertEqual(run("project", "remove", "Unbekannt", "--confirm")["code"], 1)
        self.engine.close_store()

    def test_delta_reads_are_on_by_default_and_stop_when_switched_off(self):
        path = str(self.work / "Big.cs")
        text = "\n".join(f"// zeile {i} mit etwas inhalt darin" for i in range(400))
        changed = text.replace("zeile 200 mit", "ZEILE 200 mit")

        def read(content, session="s1", **extra):
            response = {"type": "text", "file": {"filePath": path, "content": content, "numLines": content.count("\n") + 1,
                                                 "startLine": 1, "totalLines": content.count("\n") + 1}}
            return self.raw("/hook/PostToolUse", {"session_id": session, "cwd": str(self.work), "tool_name": "Read",
                                                  "tool_input": {"file_path": path}, "tool_response": response, **extra})[1]

        client.request("/session/register", {"session_id": "s1", "cwd": str(self.work)})
        self.assertEqual(read(text), {})                                                      # first read
        again = read(text)["hookSpecificOutput"]["updatedToolOutput"]["file"]["content"]
        self.assertIn("unchanged", again)
        diff = read(changed)["hookSpecificOutput"]["updatedToolOutput"]["file"]["content"]
        self.assertIn("ZEILE 200", diff)
        self.assertLess(len(diff), len(changed) // 4)
        self.assertEqual(read(changed, agent_id="sub-1"), {})                                 # a subagent has its own context
        client.request("/session/register", {"session_id": "s1", "cwd": str(self.work), "source": "compact"})
        self.assertEqual(read(changed), {})                                                   # after compaction: full file again
        client.request("/cli", {"argv": ["config", "set", "delta_reads", "off"], "cwd": str(self.work)})
        self.assertEqual((read(changed), read(changed)), ({}, {}))                            # switched off: nothing happens

    def plain(self, path: str, payload) -> tuple[int, str]:
        """A hook read by curl in a command hook: plain body instead of JSON."""
        req = urllib.request.Request(f"http://127.0.0.1:{paths.port()}{path}", data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8")

    def test_pre_compact_guidance_lists_what_the_session_did(self):
        run = lambda *argv: client.request("/cli", {"argv": list(argv), "cwd": str(self.work)})
        run("project", "assign", "--new", "Compactprojekt")
        client.request("/session/register", {"session_id": "s1", "cwd": str(self.work)})
        edit = lambda tool, name, **extra: self.raw("/hook/PostToolUse", {
            "session_id": "s1", "cwd": str(self.work), "tool_name": tool,
            "tool_input": {"file_path": str(self.work / name)}, **extra})
        edit("Edit", "a.py")
        edit("Write", "src/b.py")
        edit("MultiEdit", "a.py")                                                   # again: moves to the front
        edit("Edit", "sub.py", agent_id="sub-1")                                    # a subagent's edit is not listed
        self.assertEqual(run("memory", "add", "--type", "decision", "--title", "Store in SQLite",
                             "Memory lives in SQLite, not in a graph database.")["code"], 0)
        self.engine.remember_archived("abcd1234", "s1", "sig")
        self.engine.remember_archived("ffff0000", "other", "sig")
        status, text = self.plain("/hook/PreCompact", {"session_id": "s1", "cwd": str(self.work), "trigger": "manual",
                                                       "custom_instructions": None, "hook_event_name": "PreCompact"})
        self.assertEqual(status, 200)
        lines = text.splitlines()
        self.assertTrue(lines[0].startswith("CodeParsec compaction notes"))
        self.assertIn("newest first: a.py, src/b.py", text)
        self.assertNotIn("sub.py", text)
        self.assertRegex(text, r"Memory entries saved this session: [0-9a-f]+ \"Store in SQLite\"")
        self.assertIn("`codeparsec get <id>`: abcd1234", text)
        self.assertNotIn("ffff0000", text)
        self.assertIn("latest instructions verbatim", lines[-1])
        self.assertLessEqual(len(text), hooks.COMPACT_GUIDANCE_MAX)
        self.assertLessEqual(len(lines), 10)
        events = [json.loads(l) for l in (paths.data_home() / "metrics.jsonl").read_text(encoding="utf-8").splitlines()]
        fired = [e for e in events if e["event"] == "compact_guidance"]
        self.assertEqual((fired[-1]["trigger"], fired[-1]["chars"], fired[-1]["files"]), ("manual", len(text), 2))

    def test_pre_compact_guidance_stays_short_with_many_files(self):
        client.request("/session/register", {"session_id": "s1", "cwd": str(self.work)})
        for i in range(30):
            self.raw("/hook/PostToolUse", {"session_id": "s1", "cwd": str(self.work), "tool_name": "Edit",
                                           "tool_input": {"file_path": str(self.work / ("deep/" * 12) / f"file{i}.py")}})
        for i in range(9):
            self.engine.remember_archived(f"0000000{i}", "s1", "sig")
        text = self.plain("/hook/PreCompact", {"session_id": "s1", "cwd": str(self.work), "trigger": "auto"})[1]
        self.assertIn("file29.py", text)                                            # newest first
        self.assertNotIn("file21.py", text)                                         # at most eight files
        self.assertIn("00000008", text)
        self.assertNotIn("00000003", text)                                          # at most five ids
        self.assertLessEqual(len(text), hooks.COMPACT_GUIDANCE_MAX)

    def test_pre_compact_says_nothing_without_data_or_when_switched_off(self):
        call = {"session_id": "s1", "cwd": str(self.work), "trigger": "auto", "custom_instructions": None}
        self.assertEqual(self.plain("/hook/PreCompact", call), (200, ""))           # unknown session
        client.request("/session/register", {"session_id": "s1", "cwd": str(self.work)})
        self.assertEqual(self.plain("/hook/PreCompact", call), (200, ""))           # nothing known yet
        self.raw("/hook/PostToolUse", {"session_id": "s1", "cwd": str(self.work), "tool_name": "Write",
                                       "tool_input": {"file_path": str(self.work / "a.py")}})
        self.assertIn("a.py", self.plain("/hook/PreCompact", call)[1])
        client.request("/cli", {"argv": ["config", "set", "token_saving", "off"], "cwd": str(self.work)})
        self.assertEqual(self.plain("/hook/PreCompact", call), (200, ""))           # switched off
        original = hooks.HANDLERS["PreCompact"]
        hooks.HANDLERS["PreCompact"] = lambda engine, data: 1 / 0
        try:
            import logging
            logging.disable(logging.CRITICAL)
            self.assertEqual(self.plain("/hook/PreCompact", call), (200, ""))       # an error never reaches the summary
        finally:
            logging.disable(logging.NOTSET)
            hooks.HANDLERS["PreCompact"] = original

    def test_data_command(self):
        (self.work / "a.json").write_text('{"name": "x", "liste": [1, 2, 3]}', encoding="utf-8")
        run = lambda *argv: client.request("/cli", {"argv": list(argv), "cwd": str(self.work)})
        answer = run("data", "a.json")
        self.assertEqual(answer["code"], 0)
        self.assertIn("liste", answer["text"])
        self.assertEqual(run("data")["code"], 2)
        self.assertIn("codeparsec data", run("data", "--help")["text"])

    def test_diff_command(self):
        run = lambda *argv: client.request("/cli", {"argv": list(argv), "cwd": str(self.work)})
        self.assertIn("codeparsec diff", run("diff", "--help")["text"])
        self.assertNotEqual(run("diff", "--gibtsnicht")["code"], 0)
        (paths.data_home() / "config.toml").write_text("[switches]\ndiff_reader = false\n", encoding="utf-8")
        self.assertIn("switched off", run("diff")["text"])

    def test_handler_errors_do_not_break_the_hook(self):
        original = hooks.HANDLERS["SessionEnd"]
        hooks.HANDLERS["SessionEnd"] = lambda engine, data: 1 / 0
        try:
            client.request("/session/register", {"session_id": "s1", "cwd": str(self.work)})
            import logging
            logging.disable(logging.CRITICAL)
            self.assertEqual(self.raw("/hook/SessionEnd", {"session_id": "s1"}), (200, {}))
        finally:
            logging.disable(logging.NOTSET)
            hooks.HANDLERS["SessionEnd"] = original


if __name__ == "__main__":
    unittest.main()
