"""Memory and session recall as wired into the daemon: commands, start digest, prompt hook, auto memory."""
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
from codeparsec.engine import client, daemon  # noqa: E402
from codeparsec.engine.state import Engine  # noqa: E402

def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self._env = {k: os.environ.get(k) for k in ("CODEPARSEC_HOME", "CODEPARSEC_PORT", "CODEPARSEC_TRANSCRIPTS")}
        os.environ["CODEPARSEC_HOME"] = str(self.tmp / "home")
        os.environ["CODEPARSEC_PORT"] = str(free_port())
        self.transcripts = self.tmp / "transcripts"
        self.transcripts.mkdir()
        os.environ["CODEPARSEC_TRANSCRIPTS"] = str(self.transcripts)
        paths.ensure_dir(paths.data_home())
        self.engine = Engine()
        self.engine.secret = client.ensure_secret()
        self.engine.ready = True
        self.server = daemon.Server(self.engine)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.work = self.tmp / "work"
        self.work.mkdir()
        self.run_cli("project", "assign", "--new", "Testprojekt")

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

    def run_cli(self, *argv):
        return client.request("/cli", {"argv": list(argv), "cwd": str(self.work)})

    def hook(self, event: str, payload: dict):
        url = f"http://127.0.0.1:{paths.port()}/hook/{event}"
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}, method="POST")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=5) as resp:
                return json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            exc.close()
            return {"http": exc.code}

    def start(self, session: str, **extra) -> str:
        answer = client.request("/session/register", {"session_id": session, "cwd": str(self.work), **extra})
        return answer.get("hookSpecificOutput", {}).get("additionalContext", "")

    def prompt(self, session: str, text: str) -> str:
        answer = self.hook("UserPromptSubmit", {"session_id": session, "cwd": str(self.work), "prompt": text})
        return answer.get("hookSpecificOutput", {}).get("additionalContext", "")


class MemoryWiringTest(Base):
    def test_add_then_digest_and_prompt_hit(self):
        self.start("s1")
        added = self.run_cli("memory", "add", "--type", "konvention", "Die Netzwerk-Synchronisation der Spielerposition läuft immer über den PositionBroadcaster")
        self.assertEqual(added["code"], 0, added["text"])
        self.assertIn("PositionBroadcaster", self.run_cli("memory", "search", "Spielerposition Synchronisation")["text"])

        digest = self.start("s2")                                   # a new session gets the entry in its start digest
        self.assertIn("PositionBroadcaster", digest)
        self.assertEqual(self.prompt("s2", "Wie läuft die Netzwerk-Synchronisation der Spielerposition im Detail ab?"), "")   # already shown

        self.start("s3", source="compact")                          # after a compaction the digest comes again
        fresh = "s4"
        self.engine.register(fresh, str(self.work))                 # registered without a digest
        hit = self.prompt(fresh, "Wie läuft die Netzwerk-Synchronisation der Spielerposition im Detail ab?")
        self.assertIn("PositionBroadcaster", hit)
        self.assertIn("Memory", hit)
        self.assertEqual(self.prompt(fresh, "Wie läuft die Netzwerk-Synchronisation der Spielerposition im Detail ab?"), "")  # only once
        self.assertEqual(self.prompt(fresh, "Bitte formatiere die README etwas hübscher und kürzer als bisher"), "")

    def test_casual_rule_gets_a_pointer_to_the_skill(self):
        self.start("s1")
        text = self.prompt("s1", "Ab jetzt gilt bei uns: Kommentare im Code schreiben wir immer auf Englisch.")
        self.assertIn("codeparsec memory add", text)
        self.assertEqual(self.prompt("s1", "Wie spät ist es gerade ungefähr bei dir dort drüben?"), "")

    def test_switches(self):
        self.start("s1")
        self.run_cli("memory", "add", "Der Importer cached Texturen im Ordner Library/TexturCache dauerhaft")
        self.run_cli("config", "set", "auto_search.memory", "off")
        self.engine.register("s2", str(self.work))
        self.assertEqual(self.prompt("s2", "Wo cached der Importer die Texturen im Ordner Library dauerhaft?"), "")
        self.run_cli("config", "set", "auto_search.memory", "on")
        self.assertIn("TexturCache", self.prompt("s2", "Wo cached der Importer die Texturen im Ordner Library dauerhaft?"))
        self.run_cli("config", "set", "memory", "off")
        self.assertIn("switched off", self.run_cli("memory", "list")["text"])
        self.assertEqual(self.start("s5"), "")

    def test_auto_memory_writes_are_turned_away_or_mirrored(self):
        self.start("s1")
        mem_dir = self.tmp / ".claude" / "projects" / "C--x" / "memory"
        mem_dir.mkdir(parents=True)
        target = mem_dir / "zeilenenden.md"
        call = {"session_id": "s1", "cwd": str(self.work), "tool_name": "Write",
                "tool_input": {"file_path": str(target), "content": "x"}}
        out = self.hook("PreToolUse", call)["hookSpecificOutput"]
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("codeparsec memory add", out["permissionDecisionReason"])
        other = {**call, "tool_input": {"file_path": str(self.work / "notiz.md"), "content": "x"}}
        self.assertEqual(self.hook("PreToolUse", other), {})                     # ordinary writes pass

        self.run_cli("config", "set", "memory.auto_memory", "mirror")
        self.assertEqual(self.hook("PreToolUse", call), {})
        target.write_text("---\nname: zeilenenden\ndescription: Zeilenenden\nmetadata:\n  type: feedback\n---\n\nZeilenenden schreiben wir immer als LF.\n", encoding="utf-8")
        self.hook("PostToolUse", {**call, "tool_response": {"type": "create", "filePath": str(target)}})
        found = self.run_cli("memory", "search", "Zeilenenden")["text"]
        self.assertIn("1 hit", found)                                      # mirrored into memory
        self.assertIn("convention", found)

        self.run_cli("config", "set", "memory.auto_memory", "aus")
        self.assertEqual(self.hook("PreToolUse", call), {})


class SessionsWiringTest(Base):
    def write_transcript(self, session: str, lines: list[tuple[str, str]], day: int = 1):
        folder = self.transcripts / "C--work"
        folder.mkdir(exist_ok=True)
        out = []
        for i, (role, text) in enumerate(lines):
            content = text if role == "user" else [{"type": "text", "text": text}]
            out.append(json.dumps({"type": role, "sessionId": session, "cwd": str(self.work), "uuid": f"{session}-{i}",
                                   "timestamp": f"2026-12-{day:02d}T10:{i:02d}:00.000Z", "message": {"role": role, "content": content}}))
        (folder / f"{session}.jsonl").write_text("\n".join(out) + "\n", encoding="utf-8")

    def test_commands_and_continue_intent(self):
        self.write_transcript("aaaaaaaa-1111-2222-3333-444444444444", [
            ("user", "Der Addressables-Build bricht mit einem Fehler in der Gruppe LokaleSzenen ab, bitte untersuchen."),
            ("assistant", "Die Ursache war ein fehlender Eintrag in der Gruppe LokaleSzenen. Offen ist noch der Test auf der Konsole."),
        ])
        self.engine.sessions_index().update()
        self.assertIn("1", self.run_cli("sessions", "status")["text"])
        found = self.run_cli("sessions", "search", "Addressables LokaleSzenen")
        self.assertEqual(found["code"], 0, found["text"])
        self.assertIn("aaaaaaaa", found["text"])
        shown = self.run_cli("sessions", "show", "aaaaaaaa")
        self.assertIn("fehlender Eintrag", shown["text"])

        digest = self.start("neue-session")
        self.assertIn("Addressables", digest)                        # line about the last session in this project
        resume = self.prompt("neue-session", "Mach bitte da weiter, wo wir in der letzten Session aufgehört haben.")
        self.assertIn("Konsole", resume)
        self.assertEqual(self.prompt("neue-session", "Schreibe mir ein kurzes Gedicht über den Herbst im Wald"), "")
        self.run_cli("config", "set", "sessions", "off")
        self.assertIn("switched off", self.run_cli("sessions", "status")["text"])


if __name__ == "__main__":
    unittest.main()
