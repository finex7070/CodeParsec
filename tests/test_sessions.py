"""Tests for the session recall. Every transcript here is invented and written to a temp folder."""
import json
import os
import random
import re
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "lib"))

from codeparsec.engine.sessions import commands, index as index_module, recall, render, search, textclean, transcript  # noqa: E402
from codeparsec.engine.sessions.index import SessionIndex  # noqa: E402

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc).timestamp()
DAY = 86400.0
SECRET = "sk-ant-abcdefghijklmnopqrstuvwxyz123456"

TOPIC = "3f2a9c1b-0000-4000-8000-000000000001"
FORK = "7e57f0c4-0000-4000-8000-000000000002"
SHADER = "b37a0000-0000-4000-8000-000000000003"
PAIR = "9a1b0000-0000-4000-8000-000000000004"
STRAY_1 = "57a10000-0000-4000-8000-000000000005"
STRAY_2 = "57a20000-0000-4000-8000-000000000006"
SECRET_S = "5ec2e700-0000-4000-8000-000000000007"
TILE_1 = "711e0001-0000-4000-8000-000000000008"
TILE_2 = "711e0002-0000-4000-8000-000000000009"
TILE_3 = "711e0003-0000-4000-8000-00000000000a"
LIVE = "11fe0000-0000-4000-8000-00000000000b"
TWIN_1 = "aaaa1111-1000-4000-8000-00000000000c"
TWIN_2 = "aaaa1111-2000-4000-8000-00000000000d"
TOOLS_ONLY = "70015000-0000-4000-8000-00000000000e"
DELTA = "de17a000-0000-4000-8000-00000000000f"
CURRENT = "c0440000-0000-4000-8000-0000000000ff"       # the running session; has no transcript yet


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def local_day(ts: float) -> str:
    return time.strftime("%d.%m.%Y", time.localtime(ts))


class Builder:
    """Writes one synthetic transcript the way Claude Code does: one compact JSON object per line."""

    def __init__(self, root: Path, folder: str, session_id: str, cwd: str, start: float, branch: str = "main"):
        self.path = root / folder / f"{session_id}.jsonl"
        self.session_id, self.cwd, self.branch, self.clock = session_id, cwd, branch, start
        self.lines: list[bytes] = []
        self.count = 0

    def _line(self, kind: str, content, **extra) -> dict:
        self.clock += 60
        self.count += 1
        item = {"parentUuid": None, "isSidechain": False, "type": kind, "uuid": f"{self.session_id[:8]}-line-{self.count}",
                "sessionId": self.session_id, "cwd": self.cwd, "gitBranch": self.branch, "timestamp": iso(self.clock),
                "message": {"role": kind, "content": content}}
        item.update(extra)
        return item

    def add(self, item: dict, spaced: bool = False) -> "Builder":
        separators = (", ", ": ") if spaced else (",", ":")
        self.lines.append(json.dumps(item, ensure_ascii=False, separators=separators).encode("utf-8") + b"\n")
        return self

    def user(self, content, **extra) -> "Builder":
        return self.add(self._line("user", content, **extra))

    def assistant(self, *blocks, **extra) -> "Builder":
        content = [{"type": "text", "text": block} if isinstance(block, str) else block for block in blocks]
        return self.add(self._line("assistant", content, **extra))

    def tool_result(self, text: str) -> "Builder":
        return self.user([{"type": "tool_result", "tool_use_id": "toolu_1", "content": text}], toolUseResult={"stdout": text})

    def other(self, kind: str = "queue-operation", **fields) -> "Builder":
        return self.add({"type": kind, "sessionId": self.session_id, "timestamp": iso(self.clock), **fields})

    def raw(self, data: bytes) -> "Builder":
        self.lines.append(data)
        return self

    def write(self, cut: int = 0) -> Path:
        """Writes the file; `cut` bytes are left off the end, like a line that is still being written."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = b"".join(self.lines)
        self.path.write_bytes(data[:len(data) - cut] if cut else data)
        return self.path


def tool(name: str, **tool_input) -> dict:
    return {"type": "tool_use", "id": "toolu_1", "name": name, "input": tool_input}


class Corpus:
    """Three projects with invented sessions, plus filler so that word frequencies behave like in a real index."""

    def __init__(self, base: Path):
        self.root = base / "claude" / "projects"
        self.alpha = str(base / "work" / "alpha")
        self.beta = str(base / "work" / "beta")
        self.gamma = str(base / "work" / "gamma")
        self.delta = str(base / "work" / "delta")
        self.files: dict[str, Path] = {}
        self.builders: dict[str, Builder] = {}
        self.filler_chunks: list[list[str]] = []
        self._topic()
        self._fork()
        self._others()
        self._filler()

    def builder(self, folder: str, session_id: str, cwd: str, start: float, **extra) -> Builder:
        made = self.builders[session_id] = Builder(self.root, folder, session_id, cwd, start, **extra)
        return made

    def done(self, made: Builder, cut: int = 0) -> None:
        self.files[made.session_id] = made.write(cut)

    def _topic(self) -> None:
        b = self.builder("alpha", TOPIC, self.alpha, NOW - 10 * DAY, branch="feature/katalog")
        b.other("queue-operation", operation="enqueue")
        b.user("Caveat metawort: diese Zeile stammt nicht vom Nutzer", isMeta=True)
        b.user("<command-name>/clear</command-name>\n<command-message>clear</command-message>")
        b.user([
            {"type": "text", "text": "Der Addressables Katalog meldet einen Ladefehler beim Remotebundle, siehe "
                                     "C:\\Users\\Tester\\work\\alpha\\Assets\\Loader.cs und [Image #1]"},
            {"type": "image", "source": {"type": "base64", "data": "bildwort"}},
            {"type": "text", "text": "<system-reminder>reminderwort nur für das Modell</system-reminder>"},
        ])
        b.assistant({"type": "thinking", "thinking": "denkwort: erst den Katalog ansehen"},
                    "Ich prüfe den Katalog und den Ladefehler im Remotebundle.", tool("Bash", command="git status"))
        b.tool_result("toolausgabewort: nothing to commit")
        b.assistant(tool("Edit", file_path="C:\\Users\\Tester\\work\\alpha\\Assets\\Loader.cs", old_string="a", new_string="b"),
                    tool("Read", file_path="C:\\Users\\Tester\\work\\alpha\\Assets\\Other.cs"))
        b.assistant("sidechainwort aus einem Subagenten", isSidechain=True)
        b.raw(b'{"type":"user","message":{"content":"kaputtwort ohne Ende\n')
        b.raw(b"das ist kein JSON, enthaelt aber \"user\"\n")
        b.raw(b'[1, 2, "user"]\n')
        b.add({"type": "user"})
        b.add({"type": "brandneuer-typ", "note": "erwaehnt \"user\" und unbekanntwort"})
        b.add(b._line("user", "Zusammenfassung zusammenfassungswort der bisherigen Unterhaltung", isCompactSummary=True))
        b.cwd = self.beta                               # the session moves to another project
        b.add(b._line("user", "Jetzt weiter mit dem Prüfskript im anderen Ordner"), spaced=True)
        b.assistant(tool("Write", file_path=self.beta + "/tools/notes.md", content="x"),
                    tool("Edit", file_path="C:/Users/Tester/work/alpha/Assets/Loader.cs", old_string="b", new_string="c"))
        b.tool_result("ok")
        b.assistant("Erledigt: Loader.cs angepasst. Offen: den Hash vom Katalog gegen den Server prüfen.")
        self.done(b)
        # a subagent transcript in a subfolder of the project folder
        sub = self.root / "alpha" / TOPIC / "subagents" / "agent-1.jsonl"
        sub.parent.mkdir(parents=True)
        sub.write_text(json.dumps({"type": "user", "timestamp": iso(NOW), "cwd": self.alpha,
                                   "message": {"content": "subagentwort im Unterordner"}}) + "\n", encoding="utf-8")

    def _fork(self) -> None:
        """A forked copy: the first lines of TOPIC unchanged (same timestamps), then its own continuation."""
        origin = self.builders[TOPIC]
        b = self.builder("alpha", FORK, self.alpha, NOW - 9 * DAY)
        for line in origin.lines[:5]:
            b.raw(line)
        b.user("Abzweigung: lieber zuerst den Katalog lokal neu bauen")
        b.assistant("Der Katalog wird lokal neu gebaut, danach sehen wir den Ladefehler vom Remotebundle noch einmal an.")
        self.done(b)

    def _others(self) -> None:
        b = self.builder("beta", SHADER, self.beta, NOW - 3 * DAY)
        b.user("Die Shader Kompilierung leidet unter Variantenexplosion wegen dem Keywordlimit")
        b.assistant("Die Variantenexplosion kommt von den Keywords.", tool("Edit", file_path=self.beta + "/Shaders/Lit.shader"),
                    tool("MultiEdit", file_path=self.beta + "/Editor/Variants.cs"))
        b.assistant("Das Keywordlimit ist jetzt eingehalten.", tool("NotebookEdit", notebook_path=self.beta + "/notes/Messung.ipynb"))
        self.done(b)

        b = self.builder("alpha", PAIR, self.alpha, NOW - 3600)
        b.user("Erkläre das Zwiebelschalenmodell zusammen mit der Quantisierungstabelle")
        b.assistant("Beides hängt über die Ebenen zusammen.")
        self.done(b)
        for session_id, word in ((STRAY_1, "Nebelhorn"), (STRAY_2, "Pfeifenorgel")):
            b = self.builder("gamma", session_id, self.gamma, NOW - 3600)
            b.user(f"Kurze Frage zum {word} im Hafenmuseum")
            self.done(b)

        b = self.builder("alpha", SECRET_S, self.alpha, NOW - 2.5 * DAY)
        b.user(f"Bitte den Paketserver mit api_key={SECRET} einrichten, samt Spiegelkonfiguration und Zertifikatskette")
        b.assistant(f"Der Paketserver läuft. Ich habe den Schlüssel {SECRET} in die Spiegelkonfiguration eingetragen.",
                    tool("Bash", command=f"curl -H 'Authorization: Bearer {SECRET}' https://pakete.example/health"))
        self.done(b)

        for number, session_id in enumerate((TILE_1, TILE_2, TILE_3), start=1):
            b = self.builder("alpha", session_id, self.alpha, NOW - number * DAY)
            b.user(f"Versuch {number}: die Tilemap zeigt an der Chunkgrenze eine Kachelnaht mit Flackern")
            b.assistant("Die Kachelnaht entsteht durch Rundung an der Chunkgrenze.")
            self.done(b)

        b = self.builder("alpha", LIVE, self.alpha, NOW - 600)
        b.user("Laufende Arbeit am Speichersystem mit dem Schnellspeicherslot")
        b.assistant("Ich sehe mir den Schnellspeicherslot an.")
        b.assistant("Halbfertigwort: diese Zeile wird gerade geschrieben und ist noch nicht vollständig.")
        self.done(b, cut=25)

        for session_id in (TWIN_1, TWIN_2):
            b = self.builder("gamma", session_id, self.gamma, NOW - 5 * DAY)
            b.user(f"Zwillingsfrage {session_id[9]} zur Wetterstation am Leuchtturm")
            self.done(b)

        b = self.builder("gamma", TOOLS_ONLY, self.gamma, NOW - 6 * DAY)
        b.assistant(tool("Bash", command="ls"))
        b.tool_result("a b c")
        self.done(b)

        b = self.builder("delta", DELTA, self.delta, NOW - 4 * DAY)
        b.user("Einzige Session dieses Projekts über den Kompassnadelabgleich")
        self.done(b)

    def _filler(self) -> None:
        """Six long sessions of made-up words, so that no word of the invented topics is frequent by accident."""
        rng = random.Random(7)
        words = [f"fuell{n:03d}" for n in range(400)]
        for number in range(6):
            b = self.builder("gamma", f"f111{number:04d}-0000-4000-8000-0000000000aa", self.gamma, NOW - (20 + number) * DAY)
            for _ in range(24):
                for speak in (b.user, b.assistant):
                    chunk = rng.sample(words, 10)
                    self.filler_chunks.append(chunk)
                    speak(" ".join(chunk))
            self.done(b)

    def lonely_filler_words(self, count: int) -> list[str]:
        """Filler words of which no two share a chunk."""
        chosen: list[str] = []
        for chunk in self.filler_chunks:
            for word in chunk:
                if word not in chosen and all(not (word in c and other in c) for other in chosen for c in self.filler_chunks):
                    chosen.append(word)
                    break
            if len(chosen) == count:
                return chosen
        raise AssertionError("filler too dense")


class SessionsCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name).resolve()
        self._old_home = os.environ.get("CODEPARSEC_HOME")
        self._old_plugin_data = os.environ.pop("CLAUDE_PLUGIN_DATA", None)
        os.environ["CODEPARSEC_HOME"] = str(self.dir / "home")
        (self.dir / "home").mkdir()
        self.corpus = Corpus(self.dir)
        self.index = SessionIndex(self.dir / "index" / "index.db", self.corpus.root)
        self.counts = self.index.update()

    def tearDown(self):
        self.index.close()
        if self._old_home is None:
            os.environ.pop("CODEPARSEC_HOME", None)
        else:
            os.environ["CODEPARSEC_HOME"] = self._old_home
        if self._old_plugin_data is not None:
            os.environ["CLAUDE_PLUGIN_DATA"] = self._old_plugin_data
        self._tmp.cleanup()

    # ---- helpers ----

    def sessions_for(self, word: str) -> set[str]:
        return {hit.session for hit in search.find(self.index, search.quoted(textclean.fold(word)))}

    def hint(self, prompt: str, roots=None, session_id: str = CURRENT, already=(), **extra):
        return recall.prompt_hint(self.index, prompt, project_roots=[self.corpus.alpha] if roots is None else roots,
                                  session_id=session_id, already=set(already), now=extra.pop("now", NOW), **extra)

    def run_command(self, *args: str, roots=None, session_id: str = CURRENT) -> tuple[int, str]:
        return commands.run(self.index, list(args), cwd=self.corpus.alpha,
                            project_roots=[self.corpus.alpha] if roots is None else roots, session_id=session_id)

    def append(self, session_id: str, build) -> None:
        made = self.corpus.builders[session_id]
        before = len(made.lines)
        build(made)
        with made.path.open("ab") as handle:
            handle.write(b"".join(made.lines[before:]))

    def metrics_lines(self) -> list[dict]:
        path = self.dir / "home" / "metrics.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


class IndexContentTest(SessionsCase):
    def test_first_update_reads_every_transcript(self):
        self.assertEqual(self.counts, {"indexed": len(self.corpus.files), "removed": 0, "skipped": 0, "pending": 0})
        self.assertEqual(self.index.update(), {"indexed": 0, "removed": 0, "skipped": len(self.corpus.files), "pending": 0})

    def test_prompts_and_answer_texts_are_indexed(self):
        self.assertEqual(self.sessions_for("Addressables"), {TOPIC, FORK})
        self.assertIn(TOPIC, self.sessions_for("Erledigt"))
        self.assertEqual(self.sessions_for("Keywordlimit"), {SHADER})
        self.assertEqual(self.sessions_for("Prüfskript"), {TOPIC})         # the line written with spaced separators

    def test_everything_else_is_not_indexed(self):
        for word in ("metawort", "reminderwort", "denkwort", "toolausgabewort", "sidechainwort", "kaputtwort", "unbekanntwort",
                     "zusammenfassungswort", "bildwort", "subagentwort", "clear", "old_string", "status"):
            self.assertEqual(self.sessions_for(word), set(), word)

    def test_directories_are_stripped_but_file_names_stay(self):
        self.assertIn(TOPIC, self.sessions_for("Loader"))
        for word in ("Tester", "Assets", "Users", "Image"):
            self.assertEqual(self.sessions_for(word), set(), word)

    def test_the_index_cannot_return_the_texts(self):
        self.assertFalse(self.index.stats()["stores_text"])
        self.assertEqual(self.index.query("SELECT text FROM chunk WHERE chunk MATCH 'addressables'")[0][0], None)
        raw = (self.dir / "index" / "index.db").read_bytes()
        self.assertNotIn("meldet einen Ladefehler".encode(), raw)

    def test_rows_point_to_the_line_in_the_file(self):
        rows = self.index.query("SELECT entry, role, ts, pos FROM chunk_meta WHERE session = ? ORDER BY entry", (TOPIC,))
        self.assertEqual([(row[0], row[1]) for row in rows], [(1, "user"), (2, "assistant"), (3, "user"), (4, "assistant")])
        data = self.corpus.files[TOPIC].read_bytes()
        for _, role, ts, pos in rows:
            item = json.loads(data[pos:data.index(b"\n", pos)])
            self.assertEqual(item["type"], role)
            self.assertAlmostEqual(transcript.timestamp(item["timestamp"]), ts, places=3)

    def test_card(self):
        card = self.index.card(TOPIC)
        self.assertEqual(card.first_cwd, self.corpus.alpha)
        self.assertEqual(card.cwds, [self.corpus.alpha, self.corpus.beta])
        self.assertTrue(card.concern.startswith("Der Addressables Katalog meldet einen Ladefehler beim Remotebundle, siehe Loader.cs"))
        self.assertNotIn("reminderwort", card.concern)
        self.assertEqual(card.files, ["notes.md", "Loader.cs"])             # names only; edited again moves to the end
        self.assertEqual(card.branch, "feature/katalog")
        self.assertEqual(card.entries, 4)
        self.assertLess(card.first_ts, card.last_ts)
        self.assertAlmostEqual(card.last_ts, self.corpus.builders[TOPIC].clock, places=3)
        self.assertEqual(self.index.card(SHADER).files, ["Lit.shader", "Variants.cs", "Messung.ipynb"])

    def test_session_without_text_has_a_card_but_no_entries(self):
        card = self.index.card(TOOLS_ONLY)
        self.assertEqual((card.entries, card.concern), (0, ""))

    def test_only_the_last_twenty_edited_files_are_kept(self):
        b = self.corpus.builder("gamma", "ed170000-0000-4000-8000-000000000001", self.corpus.gamma, NOW - DAY)
        b.user("Viele Dateien umbenennen")
        for number in range(25):
            b.assistant(tool("Write", file_path=f"/srv/x/datei{number}.txt"))
        self.corpus.done(b)
        self.index.update()
        files = self.index.card(b.session_id).files
        self.assertEqual(len(files), 20)
        self.assertEqual((files[0], files[-1]), ("datei5.txt", "datei24.txt"))

    def test_long_text_is_split_into_chunks_of_one_entry(self):
        b = self.corpus.builder("gamma", "10460000-0000-4000-8000-000000000001", self.corpus.gamma, NOW - DAY)
        b.user("Anfangswort " + "lorem ipsum dolor sit amet " * 400 + " Schlusswort")
        self.corpus.done(b)
        self.index.update()
        rows = self.index.query("SELECT entry, part, chars FROM chunk_meta WHERE session = ? ORDER BY part", (b.session_id,))
        self.assertGreater(len(rows), 2)
        self.assertEqual({row[0] for row in rows}, {1})
        self.assertTrue(all(row[2] <= index_module.CHUNK_CHARS for row in rows))
        self.assertEqual(self.sessions_for("Schlusswort"), {b.session_id})

    def test_forked_copy_gets_a_parent(self):
        self.assertIsNone(self.index.card(TOPIC).parent)                    # the older one is the origin
        self.assertEqual(self.index.card(FORK).parent, TOPIC)
        self.assertEqual(self.index.relatives(FORK), {TOPIC, FORK})
        self.assertEqual(self.index.relatives(TOPIC), {TOPIC, FORK})
        self.assertEqual(self.index.relatives(SHADER), {SHADER})
        self.assertEqual(self.index.relatives(CURRENT), {CURRENT})

    def test_same_first_prompt_at_another_time_is_no_fork(self):
        for number in (1, 2):
            b = self.corpus.builder("gamma", f"5a3e000{number}-0000-4000-8000-000000000001", self.corpus.gamma, NOW - number * DAY)
            b.user("Sag nur das Wort hallo und nichts weiter")
            self.corpus.done(b)
        self.index.update()
        self.assertEqual(self.index.query("SELECT count(*) FROM session WHERE parent IS NOT NULL")[0][0], 1)   # only FORK

    def test_secrets_do_not_reach_the_index(self):
        self.assertNotIn(SECRET, self.index.card(SECRET_S).concern)
        self.assertIn("<redacted>", self.index.card(SECRET_S).concern)
        self.assertEqual(self.sessions_for("abcdefghijklmnopqrstuvwxyz123456"), set())
        self.assertEqual(self.index.query("SELECT count(*) FROM chunk_v WHERE term LIKE '%abcdefghijklmnop%'")[0][0], 0)

    def test_same_project(self):
        same = index_module.same_project
        self.assertTrue(same(["/work/alpha"], ["/work/alpha"]))
        self.assertTrue(same(["/work/alpha/sub/deeper"], ["/work/alpha/"]))
        self.assertTrue(same(["C:\\work\\alpha\\sub"], ["C:/work/alpha"]))
        self.assertTrue(same(["/x", "/work/alpha"], ["/y", "/work/alpha"]))
        self.assertFalse(same(["/work/alphabet"], ["/work/alpha"]))
        self.assertFalse(same(["/work"], ["/work/alpha"]))
        self.assertFalse(same(["/work/alpha"], []))
        self.assertFalse(same([], ["/work/alpha"]))
        self.assertEqual(same(["C:\\Work\\ALPHA"], ["c:/work/alpha"]), os.name == "nt")
        self.assertEqual(self.index.project_sessions([]), frozenset())
        self.assertIn(TOPIC, self.index.project_sessions([self.corpus.beta]))     # by its second cwd
        self.assertNotIn(SHADER, self.index.project_sessions([self.corpus.alpha]))

    def test_clean(self):
        cleaned = textclean.clean('Fehler in C:\\Users\\dev\\proj\\Player.cs, Bild @"C:\\tmp\\shots\\paste-1.png" und '
                                  'src/engine/boot.py [Image #3] im Jahr 2026, https://example.org/doc/seite')
        self.assertEqual(textclean.tokens(cleaned),
                         ["fehler", "in", "player", "cs", "bild", "und", "boot", "py", "im", "jahr", "example", "org", "doc", "seite"])
        self.assertEqual(textclean.clean("entweder/oder bleibt"), "entweder/oder bleibt")
        started = time.perf_counter()
        textclean.clean("x" * 200_000)                                      # no quadratic search inside one long word
        self.assertLess(time.perf_counter() - started, 2.0)


class UpdateTest(SessionsCase):
    def test_append_reads_only_the_new_part(self):
        offsets = []
        original = transcript.read_open

        def spy(handle, offset=0):
            offsets.append((Path(handle.name).stem, offset))
            return original(handle, offset)

        size = self.corpus.files[SHADER].stat().st_size
        first_rows = self.index.query("SELECT id FROM chunk_meta WHERE session = ?", (SHADER,))
        self.append(SHADER, lambda b: b.user("Nachtrag zum Strippingprofil").assistant("Das Strippingprofil ist ergänzt.",
                                                                                         tool("Write", file_path="/b/Strip.asset")))
        transcript.read_open = spy
        try:
            counts = self.index.update()
        finally:
            transcript.read_open = original
        self.assertEqual((counts["indexed"], counts["skipped"]), (1, len(self.corpus.files) - 1))
        self.assertEqual(offsets, [(SHADER, size)])
        self.assertEqual(self.sessions_for("Strippingprofil"), {SHADER})
        self.assertEqual(self.sessions_for("Keywordlimit"), {SHADER})
        card = self.index.card(SHADER)
        self.assertEqual(card.entries, 5)
        self.assertEqual(card.files[-1], "Strip.asset")
        self.assertTrue(card.concern.startswith("Die Shader Kompilierung"))
        rows = self.index.query("SELECT id, entry FROM chunk_meta WHERE session = ? ORDER BY entry", (SHADER,))
        self.assertEqual([row[1] for row in rows], [1, 2, 3, 4, 5])
        self.assertEqual([(row[0],) for row in rows[:3]], first_rows)        # earlier rows were not rewritten

    def test_line_in_progress_is_left_until_it_is_complete(self):
        self.assertEqual(self.sessions_for("Halbfertigwort"), set())
        self.assertEqual(self.sessions_for("Schnellspeicherslot"), {LIVE})
        self.assertEqual(self.index.card(LIVE).entries, 2)
        self.assertEqual(self.index.update()["indexed"], 0)                  # unchanged: not read again and again
        made = self.corpus.builders[LIVE]
        made.path.write_bytes(b"".join(made.lines))                         # the writer finishes the line
        self.assertEqual(self.index.update()["indexed"], 1)
        self.assertEqual(self.sessions_for("Halbfertigwort"), {LIVE})
        self.assertEqual(self.index.card(LIVE).entries, 3)

    def test_last_line_without_line_end_counts_when_it_is_complete_json(self):
        made = self.corpus.builders[DELTA]
        made.user("Nachsatz mit dem Wort Zeilenendelos")
        made.path.write_bytes(b"".join(made.lines).rstrip(b"\n"))
        self.index.update()
        self.assertEqual(self.sessions_for("Zeilenendelos"), {DELTA})
        self.append(DELTA, lambda b: b.raw(b"\n").user("Und danach kommt Folgezeilenwort"))
        self.index.update()
        self.assertEqual(self.sessions_for("Folgezeilenwort"), {DELTA})
        self.assertEqual(self.index.card(DELTA).entries, 3)

    def test_new_file(self):
        b = self.corpus.builder("beta", "0e300000-0000-4000-8000-000000000001", self.corpus.beta, NOW - 60)
        b.user("Ganz neue Session über den Lichtsondenabstand")
        self.corpus.done(b)
        counts = self.index.update()
        self.assertEqual((counts["indexed"], counts["removed"]), (1, 0))
        self.assertEqual(self.sessions_for("Lichtsondenabstand"), {b.session_id})

    def test_deleted_file_removes_its_rows(self):
        self.corpus.files[SHADER].unlink()
        counts = self.index.update()
        self.assertEqual((counts["indexed"], counts["removed"]), (0, 1))
        self.assertIsNone(self.index.card(SHADER))
        self.assertEqual(self.sessions_for("Keywordlimit"), set())
        self.assertEqual(self.index.query("SELECT count(*) FROM chunk_meta WHERE session = ?", (SHADER,))[0][0], 0)
        self.assertEqual(self.index.doc_freq("keywordlimit"), 0)

    def test_deleted_origin_releases_the_fork(self):
        self.corpus.files[TOPIC].unlink()
        self.index.update()
        self.assertIsNone(self.index.card(FORK).parent)

    def test_shrunk_file_is_read_again_from_the_start(self):
        made = self.corpus.builders[SHADER]
        made.path.write_bytes(made.lines[0])
        self.assertEqual(self.index.update()["indexed"], 1)
        self.assertEqual(self.sessions_for("Keywordlimit"), {SHADER})        # still in the first line
        self.assertEqual(self.sessions_for("eingehalten"), set())
        card = self.index.card(SHADER)
        self.assertEqual((card.entries, card.files), (1, []))

    def test_replaced_file_is_read_again_from_the_start(self):
        b = Builder(self.corpus.root, "beta", SHADER, self.corpus.beta, NOW - DAY)
        b.user("Völlig anderer Inhalt über die Wegfindungskosten " + "und noch viel mehr Text " * 40)
        b.assistant("Antwort zu den Wegfindungskosten")
        self.assertGreater(len(b"".join(b.lines)), self.corpus.files[SHADER].stat().st_size)
        b.write()
        self.assertEqual(self.index.update()["indexed"], 1)
        self.assertEqual(self.sessions_for("Keywordlimit"), set())
        self.assertEqual(self.sessions_for("Wegfindungskosten"), {SHADER})
        self.assertEqual(self.index.card(SHADER).entries, 2)

    def test_budget_takes_the_newest_first_and_reports_the_rest(self):
        self.index.close()
        later = time.time_ns() + 5_000_000_000
        os.utime(self.corpus.files[LIVE], ns=(later, later))
        self.index = SessionIndex(self.dir / "index2" / "index.db", self.corpus.root)
        counts = self.index.update(budget_seconds=0.0)
        self.assertEqual(counts["indexed"], 1)
        self.assertEqual(counts["pending"], len(self.corpus.files) - 1)
        self.assertEqual(self.index.pending(), len(self.corpus.files) - 1)
        self.assertIsNotNone(self.index.card(LIVE))                          # the file changed last
        total = 1
        while counts["pending"]:
            counts = self.index.update(budget_seconds=0.0)
            total += counts["indexed"]
        self.assertEqual(total, len(self.corpus.files))
        self.assertEqual(self.index.card(FORK).parent, TOPIC)

    def test_missing_root_is_an_empty_index(self):
        empty = SessionIndex(self.dir / "index3" / "index.db", self.dir / "nirgends")
        try:
            self.assertEqual(empty.update(), {"indexed": 0, "removed": 0, "skipped": 0, "pending": 0})
            self.assertEqual(recall.prompt_hint(empty, "Addressables Katalog Ladefehler Remotebundle", project_roots=[],
                                                session_id=CURRENT, already=set()), [])
            self.assertEqual(commands.run(empty, ["status"], cwd="", project_roots=[], session_id=CURRENT)[0], 0)
        finally:
            empty.close()

    def test_default_paths(self):
        default = SessionIndex()
        try:
            self.assertEqual(default.db_path, self.dir / "home" / "cache" / "sessions" / "index.db")
            self.assertEqual(default.transcripts_root, Path.home() / ".claude" / "projects")
            self.assertTrue(default.db_path.exists())
        finally:
            default.close()                                                  # never updated: the real transcripts stay unread

    def test_update_after_close_does_nothing(self):
        self.index.close()
        self.index.close()
        self.assertEqual(self.index.update(), {"indexed": 0, "removed": 0, "skipped": 0, "pending": 0})

    def test_other_schema_version_is_rebuilt(self):
        path = self.index.db_path
        self.index.close()
        con = sqlite3.connect(path)
        con.execute("PRAGMA user_version = 99")
        con.execute("CREATE TABLE fremd(x)")
        con.commit()
        con.close()
        self.index = SessionIndex(path, self.corpus.root)
        self.assertEqual(self.index.stats()["sessions"], 0)
        self.assertEqual(self.index.query("SELECT count(*) FROM sqlite_master WHERE name = 'fremd'")[0][0], 0)
        self.assertEqual(self.index.update()["indexed"], len(self.corpus.files))
        self.assertEqual(self.sessions_for("Keywordlimit"), {SHADER})

    def test_prototype_index_without_version_is_rebuilt(self):
        path = self.dir / "alt" / "index.db"
        path.parent.mkdir()
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE session(id TEXT PRIMARY KEY, file TEXT)")
        con.execute("INSERT INTO session VALUES ('x', 'y')")
        con.commit()
        con.close()
        old = SessionIndex(path, self.corpus.root)
        try:
            self.assertEqual(old.update()["indexed"], len(self.corpus.files))
            self.assertIsNone(old.card("x"))
        finally:
            old.close()

    def test_damaged_index_file_is_rebuilt(self):
        path = self.dir / "kaputt" / "index.db"
        path.parent.mkdir()
        path.write_bytes(b"das ist keine Datenbank " * 200)
        damaged = SessionIndex(path, self.corpus.root)
        try:
            self.assertEqual(damaged.update()["indexed"], len(self.corpus.files))
        finally:
            damaged.close()

    def test_fallback_for_old_sqlite_stores_the_text(self):
        class OldSqlite(SessionIndex):
            contentless = False

        old = OldSqlite(self.dir / "old" / "index.db", self.corpus.root)
        try:
            old.update()
            self.assertTrue(old.stats()["stores_text"])
            self.assertEqual({hit.session for hit in search.find(old, '"keywordlimit"')}, {SHADER})
            self.corpus.files[SHADER].unlink()
            old.update()
            self.assertEqual(search.find(old, '"keywordlimit"'), [])
            code, text = commands.run(old, ["status"], cwd="", project_roots=[], session_id=CURRENT)
            self.assertIn("copy of the prompts", text)
        finally:
            old.close()

    def test_update_and_searches_from_two_threads(self):
        errors: list[BaseException] = []
        stop = threading.Event()
        found = [0]

        def writer():
            try:
                for number in range(25):
                    self.append(PAIR, lambda b: b.user(f"Nebenläufig angehängt: Parallelwort{number} Zwiebelschalenmodell")
                                .assistant("Antwort dazu"))
                    self.index.update()
            except BaseException as exc:                                     # noqa: BLE001 - reported by the test
                errors.append(exc)
            finally:
                stop.set()

        def reader():
            try:
                while not stop.is_set():
                    found[0] += len(self.hint("Warum meldet der Addressables Katalog wieder einen Ladefehler beim Remotebundle?"))
                    self.run_command("search", "Zwiebelschalenmodell")
                    self.run_command("show", PAIR[:8], "--tail")
                    self.index.stats()
            except BaseException as exc:                                     # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=writer), threading.Thread(target=reader), threading.Thread(target=reader)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual(errors, [])
        self.assertGreater(found[0], 0)
        self.assertEqual(self.sessions_for("Parallelwort24"), {PAIR})
        self.assertEqual(self.index.card(PAIR).entries, 2 + 50)


class HintTest(SessionsCase):
    PROMPT = "Warum meldet der Addressables Katalog wieder einen Ladefehler beim Remotebundle?"
    TILES = "Die Tilemap hat wieder eine Kachelnaht samt Flackern an der Chunkgrenze"

    def test_hint_line_is_worded_as_a_fact(self):
        hits = self.hint(self.PROMPT)
        self.assertEqual(len(hits), 1)                                       # origin and fork are one conversation
        session_id, line = hits[0]
        self.assertIn(session_id, (TOPIC, FORK))
        short = session_id[:8]
        self.assertRegex(line, r"^Earlier session \d\d\.\d\d\.\d{4} \(ID " + short + r", this project\) on \"Der Addressables "
                               r"Katalog meldet .*\"\. Optional: codeparsec sessions show " + short + "$")
        self.assertNotIn("\n", line)
        self.assertLess(len(line), 220)
        self.assertIsNone(re.search(r"\b(lade|lies|führe|nutze|verwende|du sollst|musst|load|read|run|must|you should)\b", line, re.I))

    def test_concern_is_cut(self):
        b = self.corpus.builder("alpha", "10000000-0000-4000-8000-0000000000c1", self.corpus.alpha, NOW - DAY)
        b.user("Der Wolkenschattenrenderer zeigt Bandartefakte im Dämmerungsverlauf und " + "braucht sehr viele Worte dafür " * 12)
        self.corpus.done(b)
        self.index.update()
        (_, line), = self.hint("Wolkenschattenrenderer Bandartefakte Dämmerungsverlauf Worte braucht")
        topic = re.search('"(.*)"', line).group(1)
        self.assertLessEqual(len(topic), render.CONCERN_CHARS)
        self.assertTrue(topic.endswith("…"))

    def test_unrelated_prompt_gets_nothing(self):
        self.assertEqual(self.hint("Wie stelle ich einen Drucker unter Linux auf doppelseitigen Druck um?"), [])
        words = self.corpus.lonely_filler_words(5)
        self.assertGreaterEqual(len(search.analyse(self.index, " ".join(words)).informative), 4)
        self.assertEqual(self.hint(" ".join(words), roots=[self.corpus.gamma]), [])      # single words in scattered chunks

    def test_short_prompt_and_slash_command_are_skipped(self):
        self.assertEqual(self.hint("Addressables Katalog Ladefehler"), [])
        self.assertEqual(self.hint("ja mach das bitte so"), [])
        self.assertEqual(self.hint(""), [])
        self.assertEqual(self.hint("/sessions " + self.PROMPT), [])
        self.assertEqual(self.hint("   /compact " + self.PROMPT), [])

    def test_frequent_words_are_not_informative(self):
        for number in range(40):
            b = self.corpus.builder("gamma", f"a11e{number:04d}-0000-4000-8000-0000000000d1", self.corpus.gamma, NOW - DAY)
            b.user(f"Allerweltswort Dauerbrenner Standardfloskel Gemeinplatz Nummer{number}")
            self.corpus.done(b)
        self.index.update()
        terms = search.analyse(self.index, "Allerweltswort Dauerbrenner Standardfloskel Gemeinplatz")
        self.assertEqual(len(terms.candidates), 4)
        self.assertEqual(terms.informative, [])
        self.assertEqual(self.hint("Allerweltswort Dauerbrenner Standardfloskel Gemeinplatz", roots=[self.corpus.gamma]), [])

    def test_same_project_bonus_decides(self):
        prompt = "Zwiebelschalenmodell Quantisierungstabelle Nebelhorn Pfeifenorgel"
        self.assertEqual([sid for sid, _ in self.hint(prompt, roots=[self.corpus.alpha])], [PAIR])
        self.assertEqual(self.hint(prompt, roots=[self.corpus.beta]), [])
        self.assertEqual(self.hint(prompt, roots=[]), [])                    # no project known: nothing is "same project"
        hit = search.find(self.index, search.any_of(["zwiebelschalenmodell", "quantisierungstabelle"]))[0]
        search.weigh(self.index, ["zwiebelschalenmodell", "quantisierungstabelle", "nebelhorn"], [hit])
        self.assertEqual(sorted(hit.matched), ["quantisierungstabelle", "zwiebelschalenmodell"])
        self.assertLess(recall.score(hit, False, 0.0), recall.HINT_THRESHOLD)
        self.assertGreaterEqual(recall.score(hit, True, 0.0), recall.HINT_THRESHOLD)
        self.assertAlmostEqual(recall.score(hit, True, 0.0) - recall.score(hit, False, 0.0), recall.SAME_PROJECT_BONUS)

    def test_best_session_by_rank_decides_whether_a_hint_comes(self):
        weak = self.corpus.builder("gamma", "0ea40000-0000-4000-8000-0000000000b1", self.corpus.gamma, NOW - 3600)
        weak.user("Dachziegelraster Giebelwinkel Traufhöhe Dachziegelraster Giebelwinkel Traufhöhe")
        self.corpus.done(weak)
        good = self.corpus.builder("alpha", "600d0000-0000-4000-8000-0000000000b2", self.corpus.alpha, NOW - 3600)
        good.user("Im Bauplan fehlen noch das Dachziegelraster, der Giebelwinkel und die Traufhöhe, " + "sowie etliche andere Angaben " * 4)
        self.corpus.done(good)
        self.index.update()
        prompt = "Dachziegelraster Giebelwinkel Traufhöhe Nebelhorn"
        hits = search.find(self.index, search.any_of(search.analyse(self.index, prompt).query))
        self.assertEqual(hits[0].session, weak.session_id)                   # the short chunk ranks first
        self.assertEqual(self.hint(prompt), [])                              # and it is below the threshold: no hint at all
        self.assertEqual([sid for sid, _ in self.hint(prompt, already={weak.session_id})], [good.session_id])

    def test_other_project_is_named_when_the_match_is_strong(self):
        (session_id, line), = self.hint("Die Shader Kompilierung zeigt wieder Variantenexplosion am Keywordlimit", roots=[self.corpus.alpha])
        self.assertEqual(session_id, SHADER)
        self.assertIn("other project", line)

    def test_age_lowers_the_score(self):
        fresh = self.corpus.builders[TILE_1].clock
        self.assertEqual(len(self.hint(self.TILES, now=fresh + 3600)), 2)
        self.assertEqual(self.hint(self.TILES, now=fresh + 100_000 * DAY), [])
        hit = search.Hit(TILE_1, 1, 1, "user", fresh, 0, -1.0, idf_sum=20.0)
        self.assertAlmostEqual(recall.score(hit, False, 9.0), 20.0 - recall.AGE_WEIGHT)
        self.assertAlmostEqual(recall.score(hit, False, -5.0), 20.0)         # a clock that runs behind is no bonus

    def test_at_most_two_hints_best_first(self):
        hits = self.hint(self.TILES)
        self.assertEqual([sid for sid, _ in hits], [TILE_1, TILE_2])         # three match; the newest score highest
        self.assertEqual([sid for sid, _ in self.hint(self.TILES, max_hits=1)], [TILE_1])
        self.assertEqual(len(self.hint(self.TILES, max_hits=3)), 3)

    def test_already_hinted_sessions_are_left_out(self):
        self.assertEqual([sid for sid, _ in self.hint(self.TILES, already={TILE_1})], [TILE_2, TILE_3])
        self.assertEqual(self.hint(self.TILES, already={TILE_1, TILE_2, TILE_3}), [])

    def test_own_session_and_its_fork_are_left_out(self):
        self.assertEqual(self.hint(self.PROMPT, session_id=TOPIC), [])
        self.assertEqual(self.hint(self.PROMPT, session_id=FORK), [])
        self.assertEqual([sid for sid, _ in self.hint(self.TILES, session_id=TILE_1)], [TILE_2, TILE_3])

    def test_secret_in_the_concern_is_redacted(self):
        (session_id, line), = self.hint("Paketserver mit Spiegelkonfiguration und Zertifikatskette neu einrichten")
        self.assertEqual(session_id, SECRET_S)
        self.assertNotIn(SECRET, line)
        self.assertNotIn("abcdefghij", line)
        self.assertIn("<redacted>", line)

    def test_metrics_hold_counts_only(self):
        self.hint(self.PROMPT)
        self.hint("ja")
        events = [item for item in self.metrics_lines() if item["event"] == "sessions"]
        self.assertEqual([(item["action"], item["hits"], item["skipped"]) for item in events], [("hint", 1, False), ("hint", 0, True)])
        self.assertTrue(all(isinstance(item["ms"], float) for item in events))
        self.assertNotIn("Addressables", (self.dir / "home" / "metrics.jsonl").read_text(encoding="utf-8"))

    def test_hint_is_fast_enough_on_this_index(self):
        self.hint(self.PROMPT)
        started = time.perf_counter()
        for _ in range(20):
            self.hint(self.PROMPT)
        self.assertLess((time.perf_counter() - started) / 20, 0.05)


class ContinueTest(SessionsCase):
    def test_continue_intent(self):
        for prompt in ("Lass uns bei der letzten Session ansetzen", "letzte Session", "Mach weiter, wo wir aufgehört haben",
                       "wo wir gestern aufgehoert haben", "mach da weiter", "Mach bitte da weiter", "weiter wie gestern",
                       "Wo waren wir stehen geblieben?", "continue where we left off", "Please pick up where we left off yesterday",
                       "what did we do in the last session?", "Arbeite dort weiter am Katalog", "da weitermachen"):
            self.assertTrue(recall.continue_intent(prompt), prompt)
        for prompt in ("weiter", "Weiter!", "mach weiter", "ok, weiter so", "continue", "bitte fortfahren", "und weiter?",
                       "die letzte Zeile der Tabelle fehlt", "Wo ist die Session-Verwaltung implementiert?", "",
                       "the last commit broke the build", "weiter mit dem nächsten Schritt"):
            self.assertFalse(recall.continue_intent(prompt), prompt)

    def resume(self, prompt: str, roots=None, session_id: str = CURRENT, **extra):
        return recall.resume_context(self.index, prompt, project_roots=[self.corpus.alpha] if roots is None else roots,
                                     session_id=session_id, **extra)

    def test_without_topic_the_most_recent_session_of_the_project(self):
        text = self.resume("mach da weiter, wo wir aufgehört haben")
        self.assertIn(LIVE[:8], text)
        self.assertIn("(latest)", text)
        self.assertIn("Concern: Laufende Arbeit am Speichersystem", text)
        self.assertIn("Ich sehe mir den Schnellspeicherslot an.", text)
        self.assertIn(f"codeparsec sessions show {LIVE[:8]}", text)
        self.assertNotIn(SHADER[:8], text)

    def test_topic_picks_the_matching_session(self):
        text = self.resume("Mach da weiter beim Paketserver mit der Zertifikatskette")
        self.assertIn(SECRET_S[:8], text)
        self.assertIn("(topic match)", text)
        self.assertIn("Der Paketserver läuft.", text)
        self.assertNotIn(SECRET, text)                                       # redacted in card and in the answers
        self.assertNotIn("abcdefghij", text)

    def test_topic_of_another_project_does_not_win(self):
        text = self.resume("weiter wie gestern bei der Shader Kompilierung mit dem Keywordlimit")
        self.assertNotIn(SHADER[:8], text)
        self.assertIn(LIVE[:8], text)

    def test_end_of_the_session_with_card(self):
        text = self.resume("letzte Session", roots=[self.corpus.beta])
        self.assertIn(SHADER[:8], text)                                      # newer than TOPIC, which only moved here
        self.assertIn("Edited: Lit.shader, Variants.cs, Messung.ipynb", text)
        self.assertIn("Das Keywordlimit ist jetzt eingehalten.", text)
        self.assertLess(text.index("Die Variantenexplosion kommt"), text.index("Das Keywordlimit ist jetzt"))
        self.assertNotIn("[Tool", text)

    def test_budget_keeps_the_end(self):
        b = self.corpus.builder("delta", "10460000-0000-4000-8000-0000000000e1", self.corpus.delta, NOW - 60)
        b.user("Langer Verlauf zum Thema Kartenprojektion")
        for number in range(30):
            b.user(f"Frage Nummer {number} " + "mit einigem Text " * 20)
            b.assistant(f"Antwort Nummer {number} " + "mit noch mehr Text " * 30)
        b.assistant("Schlussbericht: fertig ist die Projektion. " + "Mittelteil " * 400 + " Offen bleibt der Polbereich.")
        self.corpus.done(b)
        self.index.update()
        text = self.resume("mach da weiter", roots=[self.corpus.delta], max_chars=1500)
        self.assertLessEqual(len(text), 1500)
        self.assertIn("Schlussbericht: fertig ist die Projektion.", text)
        self.assertIn("Offen bleibt der Polbereich.", text)
        self.assertIn("Antwort Nummer 29", text)
        self.assertNotIn("Frage Nummer 3 ", text)
        self.assertIn("of 62", text)

    def test_own_session_and_relatives_do_not_count(self):
        self.assertIsNone(self.resume("mach da weiter", roots=[self.corpus.delta], session_id=DELTA))
        text = self.resume("mach da weiter beim Addressables Katalog mit dem Ladefehler", session_id=FORK)
        self.assertNotIn(TOPIC[:8], text)
        self.assertNotIn(FORK[:8], text)

    def test_no_earlier_session(self):
        self.assertIsNone(self.resume("mach da weiter", roots=[str(self.dir / "work" / "neu")]))
        self.assertIsNone(self.resume("mach da weiter", roots=[]))

    def test_transcript_gone_leaves_the_card(self):
        self.corpus.files[LIVE].unlink()                                     # deleted, index not yet updated
        text = self.resume("mach da weiter")
        self.assertIn(LIVE[:8], text)
        self.assertIn("Transcript unreadable", text)

    def test_last_session_line(self):
        line = recall.last_session_line(self.index, project_roots=[self.corpus.beta], session_id=CURRENT)
        self.assertNotIn("\n", line)
        self.assertIn(local_day(self.corpus.builders[SHADER].clock), line)
        self.assertIn(f"ID {SHADER[:8]}", line)
        self.assertIn("about \"Die Shader Kompilierung leidet", line)
        self.assertTrue(line.endswith("last edited: Lit.shader, Variants.cs, Messung.ipynb"))
        other = recall.last_session_line(self.index, project_roots=[self.corpus.beta], session_id=SHADER)
        self.assertIn(f"ID {TOPIC[:8]}", other)
        self.assertIsNone(recall.last_session_line(self.index, project_roots=[self.corpus.delta], session_id=DELTA))
        self.assertIsNone(recall.last_session_line(self.index, project_roots=[], session_id=CURRENT))
        secret = recall.last_session_line(self.index, project_roots=[self.corpus.alpha], session_id=LIVE)
        self.assertNotIn(SECRET, secret)


class CommandTest(SessionsCase):
    def test_usage(self):
        self.assertEqual(self.run_command(), (2, commands.USAGE))
        self.assertEqual(self.run_command("--help"), (0, commands.USAGE))
        code, text = self.run_command("suche", "x")
        self.assertEqual(code, 2)
        self.assertIn("Unknown command", text)
        for args in (("search",), ("search", "x", "--limit"), ("search", "x", "--limit", "viele"), ("search", "x", "--limit", "0"),
                     ("search", "x", "--since", "neulich"), ("search", "x", "--tail"), ("search", "x", "--limit", "1", "--limit", "2"),
                     ("show",), ("show", "abc", "--tail", "--from", "2"), ("show", "abc", "--around", "x", "--from", "2"),
                     ("show", "abc", "--from", "null"), ("show", "abc", "--budget", "-1"), ("last", "abc"), ("status", "abc"),
                     ("last", "--all-projects")):
            self.assertEqual(self.run_command(*args)[0], 2, args)

    def test_search_lists_hits_with_card_and_snippet(self):
        code, text = self.run_command("search", "Tilemap Kachelnaht")
        self.assertEqual(code, 0)
        lines = text.splitlines()
        self.assertEqual(lines[0], "== Search \"Tilemap Kachelnaht\": 3 sessions in this project")
        day = local_day(self.corpus.builders[TILE_1].clock)
        hit = next(line for line in lines if line.startswith(TILE_1[:8]))
        self.assertEqual(hit, f"{TILE_1[:8]}  {local_day(NOW - DAY)}  this project  \"Versuch 1: die Tilemap zeigt an der Chunkgrenze "
                              "eine Kachelnaht mit Flackern\"")
        self.assertEqual(day, local_day(NOW - DAY))
        self.assertIn("    [1] User: Versuch 1: die Tilemap zeigt", lines[lines.index(hit) + 1])
        self.assertIn('codeparsec sessions show <id> --around "Tilemap Kachelnaht"', lines[-1])

    def test_search_stays_in_the_project_unless_asked(self):
        code, text = self.run_command("search", "Keywordlimit")
        self.assertEqual(code, 0)
        self.assertIn("no hits in this project", text)
        self.assertIn("In other projects: 1 session", text)
        code, text = self.run_command("search", "Keywordlimit", "--all-projects")
        self.assertIn("1 session in all projects", text)
        self.assertIn(f"{SHADER[:8]}  {local_day(NOW - 3 * DAY)}  other project", text)
        code, text = self.run_command("search", "Keywordlimit", roots=[])
        self.assertIn("No project is known", text)
        self.assertIn(SHADER[:8], text)
        code, text = self.run_command("search", "Prüfskript", roots=[self.corpus.beta])
        self.assertIn(TOPIC[:8], text)                                       # the session moved into this project

    def test_search_leaves_out_the_running_session(self):
        self.assertNotIn(TILE_1[:8], self.run_command("search", "Tilemap", session_id=TILE_1)[1])
        self.assertIn("no hits", self.run_command("search", "Addressables", session_id=FORK)[1])

    def test_search_limit_and_since(self):
        text = self.run_command("search", "Tilemap", "--limit", "2")[1]
        self.assertIn("3 sessions in this project, 2 shown", text)
        self.assertEqual(sum(1 for line in text.splitlines() if line.startswith("711e")), 2)
        since = time.strftime("%Y-%m-%d", time.localtime(NOW - 2 * DAY))
        text = self.run_command("search", "Tilemap", "--since", since)[1]
        self.assertIn(TILE_1[:8], text)
        self.assertIn(TILE_2[:8], text)
        self.assertNotIn(TILE_3[:8], text)
        german = time.strftime("%d.%m.%Y", time.localtime(NOW - 2 * DAY))
        self.assertEqual(self.run_command("search", "Tilemap", "--since", german)[1], text)
        self.assertAlmostEqual(commands._since("7d", now=NOW), NOW - 7 * DAY)
        self.assertIn("no hits", self.run_command("search", "Tilemap", "--since", "2099-01-01")[1])

    def test_search_several_queries(self):
        code, text = self.run_command("search", "Tilemap", "Zwiebelschalenmodell", "Gibtesnichtwort")
        self.assertEqual(code, 0)
        blocks = text.split("\n\n")
        self.assertEqual(len(blocks), 3)
        self.assertIn(PAIR[:8], blocks[1])
        self.assertIn("no hits", blocks[2])
        self.assertEqual(self.run_command("search", "?!", "--")[0], 2)
        code, text = self.run_command("search", "?!")
        self.assertEqual(code, 1)
        self.assertIn("No searchable terms", text)

    def test_search_all_terms_first_then_any(self):
        text = self.run_command("search", "Katalog Ladefehler")[1]
        self.assertNotIn("einzelnen Begriffen", text)
        text = self.run_command("search", "Katalog Kachelnaht")[1]
        self.assertIn("No section holds all terms", text)
        self.assertIn(TILE_1[:8], text)
        self.assertIn(TOPIC[:8], text)

    def test_search_matches_word_beginnings_and_ignores_case_and_umlauts(self):
        self.assertIn(TILE_1[:8], self.run_command("search", "kachel")[1])
        self.assertIn(TOPIC[:8], self.run_command("search", "PRUFSKRIPT")[1])
        self.assertIn("no hits", self.run_command("search", "til")[1])      # three characters: whole words only

    def test_search_snippet_is_redacted(self):
        text = self.run_command("search", "Paketserver Schlüssel")[1]
        self.assertIn(SECRET_S[:8], text)
        self.assertIn("[2] Claude:", text)
        self.assertNotIn(SECRET, text)
        self.assertNotIn("abcdefghij", text)

    def test_search_snippet_when_the_file_is_gone(self):
        self.corpus.files[PAIR].unlink()
        self.assertIn("(transcript no longer readable)", self.run_command("search", "Zwiebelschalenmodell")[1])

    def test_show_from_the_start(self):
        code, text = self.run_command("show", TOPIC[:8])
        self.assertEqual(code, 0)
        lines = text.splitlines()
        self.assertTrue(lines[0].startswith(f"== {TOPIC[:8]} · "))
        self.assertIn("this project · Branch feature/katalog · 4 entries", lines[0])
        self.assertIn("  Concern: Der Addressables Katalog meldet", lines[1])
        self.assertIn(f"  Folder: {self.corpus.alpha} (and 1 more)", text)
        self.assertIn("  Edited: notes.md, Loader.cs", text)
        self.assertIn("Entries 1 to 4 of 4:", text)
        self.assertRegex(text, r"\[1\] User, \d\d\.\d\d\.\d{4} \d\d:\d\d:\nDer Addressables Katalog meldet")
        self.assertIn("C:\\Users\\Tester\\work\\alpha\\Assets\\Loader.cs", text)   # the section shows the real text
        self.assertIn("[Tool Bash: git status]", text)
        self.assertIn("[Tool Edit: C:\\Users\\Tester\\work\\alpha\\Assets\\Loader.cs]", text)
        self.assertRegex(text, r"\[4\] Claude, [^\n]*:\nErledigt: Loader.cs angepasst")
        order = [text.index(part) for part in ("[1] User", "[2] Claude", "[Tool Bash", "[Tool Edit", "[3] User", "[Tool Write", "[4] Claude")]
        self.assertEqual(order, sorted(order))
        for word in ("toolausgabewort", "denkwort", "reminderwort", "metawort", "sidechainwort", "kaputtwort", "zusammenfassungswort"):
            self.assertNotIn(word, text)
        self.assertNotIn("[cut,", text)

    def test_show_accepts_any_unique_prefix(self):
        for name in (TOPIC, TOPIC[:8], TOPIC[:3], TOPIC[:8].upper()):
            code, text = self.run_command("show", name)
            self.assertEqual(code, 0, name)
            self.assertIn("Erledigt: Loader.cs angepasst", text)

    def test_show_ambiguous_and_unknown_ids(self):
        code, text = self.run_command("show", "aaaa1111")
        self.assertEqual(code, 1)
        self.assertIn("ambiguous: 2 sessions", text)
        self.assertIn("aaaa1111-100", text)
        self.assertIn("aaaa1111-200", text)
        code, text = self.run_command("show", "aaaa1111-2")
        self.assertEqual(code, 0)
        self.assertTrue(text.startswith("== aaaa1111-200 · "))               # the short id grows until it is unique
        self.assertIn("Zwillingsfrage 2", text)
        code, text = self.run_command("show", "ffffffff")
        self.assertEqual(code, 1)
        self.assertIn("No session ID starts with \"ffffffff\"", text)
        self.assertEqual(self.run_command("show", "../x")[0], 1)

    def test_show_several_sessions(self):
        code, text = self.run_command("show", TILE_1[:8], "ffffffff", PAIR[:8])
        self.assertEqual(code, 0)
        blocks = text.split("\n\n== ")
        self.assertEqual(len(blocks), 3)
        self.assertIn("Kachelnaht", blocks[0])
        self.assertIn("No session", blocks[1])
        self.assertIn("Zwiebelschalenmodell", blocks[2])

    def long_session(self) -> str:
        b = self.corpus.builder("alpha", "10460000-0000-4000-8000-0000000000f1", self.corpus.alpha, NOW - 2 * DAY)
        for number in range(1, 21):
            b.user(f"Frage {number}: " + f"wort{number} " * 40)
            b.assistant(f"Antwort {number}: " + f"satz{number} " * 60, *[tool("Bash", command=f"schritt {number}.{n}") for n in range(6)])
            b.tool_result("ausgabe " * 50)
        b.assistant("Schlusswort der langen Session mit dem Kennwort Zielgerade.")
        self.corpus.done(b)
        self.index.update()
        return b.session_id

    def test_show_budget_and_continuation(self):
        session_id = self.long_session()
        short = session_id[:8]
        seen: list[int] = []
        command = ["show", short, "--budget", "600"]
        for _ in range(40):
            code, text = self.run_command(*command)
            self.assertEqual(code, 0)
            self.assertLess(len(text), 600 * 4 + 900)                        # budget plus card and frame lines
            seen += [int(n) for n in re.findall(r"^\[(\d+)\] (?:User|Claude)", text, re.M)]
            follow = re.search(r"… cut\. Continue with: codeparsec sessions (show \S+ --from (\d+))$", text, re.M)
            if follow is None:
                break
            self.assertIn(f"of {41}", text)
            command = [*follow.group(1).split(), "--budget", "600"]
        self.assertEqual(seen, list(range(1, 42)))                           # nothing twice, nothing skipped
        self.assertIn("Zielgerade", text)

    def test_show_collapses_runs_of_tool_calls(self):
        text = self.run_command("show", self.long_session()[:8])[1]
        self.assertIn("[Tool Bash: schritt 1.0]\n[Tool Bash: schritt 1.1]\n[… 3 more tool calls]\n[Tool Bash: schritt 1.5]", text)
        self.assertNotIn("ausgabe ausgabe", text)

    def test_show_from(self):
        session_id = self.long_session()
        code, text = self.run_command("show", session_id[:8], "--from", "39")
        self.assertIn("Entries 39 to 41 of 41:", text)
        self.assertNotIn("[38]", text)
        self.assertIn("[39] User", text)
        self.assertIn("Zielgerade", text)
        code, text = self.run_command("show", session_id[:8], "--from", "99")
        self.assertEqual(code, 1)
        self.assertIn("only 41 entries", text)

    def test_show_tail(self):
        session_id = self.long_session()
        code, text = self.run_command("show", session_id[:8], "--tail", "--budget", "500")
        self.assertEqual(code, 0)
        self.assertLess(len(text), 500 * 4 + 900)
        self.assertTrue(text.rstrip().splitlines()[-1].endswith("--from 1"))
        self.assertIn("Schlusswort der langen Session mit dem Kennwort Zielgerade.", text)
        numbers = [int(n) for n in re.findall(r"^\[(\d+)\] ", text, re.M)]
        self.assertEqual(numbers, list(range(numbers[0], 42)))
        self.assertGreater(numbers[0], 30)
        self.assertIn(f"Entries {numbers[0]} to 41 of 41:", text)
        self.assertIn(f"{numbers[0] - 1} earlier entries", text)
        self.assertNotIn("Continue with", text)
        self.assertIn("Erledigt", self.run_command("show", TOPIC[:8], "--tail")[1])

    def test_show_around(self):
        session_id = self.long_session()
        code, text = self.run_command("show", session_id[:8], "--around", "wort17", "--budget", "500")
        self.assertEqual(code, 0)
        self.assertIn("Entries 32 to", text)                               # one entry before the hit
        self.assertRegex(text, r"\[33\] User, [^\n]*:  ← hit\nFrage 17")
        self.assertEqual(text.count("← hit"), 1)
        code, text = self.run_command("show", session_id[:8], "--around", "Gibtesnichtwort")
        self.assertEqual(code, 1)
        self.assertIn("does not occur in the prompts and answers of this session", text)

    def test_show_cuts_one_huge_entry(self):
        b = self.corpus.builder("alpha", "10460000-0000-4000-8000-0000000000f2", self.corpus.alpha, NOW - DAY)
        b.user("Riesenprompt " + "blindtext " * 3000)
        b.assistant("Kurze Antwort danach")
        self.corpus.done(b)
        self.index.update()
        code, text = self.run_command("show", b.session_id[:8], "--budget", "300")
        self.assertLess(len(text), 2400)
        self.assertRegex(text, r"… \[cut, \d+ characters left out; in full with --from 1 and a larger --budget\]")
        self.assertIn("[2] Claude", text)
        self.assertIn("Kurze Antwort danach", text)

    def test_show_redacts(self):
        text = self.run_command("show", SECRET_S[:8])[1]
        self.assertNotIn(SECRET, text)
        self.assertNotIn("abcdefghij", text)
        self.assertIn("api_key=<redacted>", text)
        self.assertIn("[Tool Bash: curl -H 'Authorization: <redacted>", text)

    def test_show_session_without_text_or_without_file(self):
        code, text = self.run_command("show", TOOLS_ONLY[:8])
        self.assertEqual(code, 0)
        self.assertIn("no conversation text", text)
        self.corpus.files[PAIR].unlink()
        code, text = self.run_command("show", PAIR[:8])
        self.assertEqual(code, 1)
        self.assertIn("no longer exists", text)
        self.assertIn("Concern: Erkläre das Zwiebelschalenmodell", text)

    def test_show_survives_a_file_that_changed_under_the_index(self):
        made = self.corpus.builders[TILE_1]
        made.path.write_bytes(b'{"type":"mode","note":"eine neue erste Zeile verschiebt alles"}\n' + b"".join(made.lines))
        code, text = self.run_command("show", TILE_1[:8], "--from", "2")
        self.assertEqual(code, 0)
        self.assertIn("[2] Claude", text)
        self.assertIn("Die Kachelnaht entsteht durch Rundung", text)
        self.assertNotIn("[1] User", text)

    def test_show_of_the_session_being_written(self):
        code, text = self.run_command("show", LIVE[:8])
        self.assertEqual(code, 0)
        self.assertIn("Entries 1 to 2 of 2:", text)
        self.assertNotIn("Halbfertigwort", text)

    def test_last(self):
        code, text = self.run_command("last")
        self.assertEqual(code, 0)
        heads = [line[:8] for line in text.splitlines() if " · " in line]
        self.assertEqual(heads, [LIVE[:8], PAIR[:8], TILE_1[:8], TILE_2[:8], SECRET_S[:8]])
        self.assertIn("The 5 latest sessions of this project:", text)
        self.assertNotIn(SECRET, text)
        heads = [line[:8] for line in self.run_command("last", "--limit", "2", session_id=LIVE)[1].splitlines() if " · " in line]
        self.assertEqual(heads, [PAIR[:8], TILE_1[:8]])
        text = self.run_command("last", "--limit", "50")[1]
        self.assertIn(f"  Copy (resumed or forked) of {TOPIC[:8]}", text)
        self.assertNotIn(SHADER[:8], text)
        self.assertIn("The latest session of this project:", self.run_command("last", roots=[self.corpus.delta])[1])
        self.assertIn("no earlier session", self.run_command("last", roots=[self.corpus.delta], session_id=DELTA)[1])
        self.assertIn("No project for this folder", self.run_command("last", roots=[])[1])

    def test_status(self):
        code, text = self.run_command("status")
        self.assertEqual(code, 0)
        total = len(self.corpus.files)
        chunks = self.index.query("SELECT count(*) FROM chunk_meta")[0][0]
        self.assertRegex(text.splitlines()[0], rf"^Session search index: {total - 1} sessions with conversation text \(of {total} transcripts\), "
                                               rf"{chunks} chunks, \d+\.\d MB$")
        self.assertRegex(text, r"State: last changed \d\d\.\d\d\.\d{4} \d\d:\d\d, last checked \d\d\.")
        self.assertIn("Not read yet: 0 transcripts", text)
        self.assertIn(str(self.corpus.root), text)
        self.assertIn(str(self.index.db_path), text)
        self.assertNotIn("copy of the prompts", text)
        self.append(PAIR, lambda b: b.user("noch ein Prompt"))
        self.assertIn("Not read yet: 1 transcript (", self.run_command("status")[1])

    def test_commands_record_metrics_without_text(self):
        self.run_command("search", "Tilemap Kachelnaht")
        self.run_command("show", TOPIC[:8])
        self.run_command("last")
        self.run_command("status")
        self.run_command("show")                                             # usage error: nothing recorded
        events = [item for item in self.metrics_lines() if item["event"] == "sessions"]
        self.assertEqual([(item["action"], item["hits"]) for item in events],
                         [("search", 3), ("show", 4), ("last", 5), ("status", len(self.corpus.files) - 1)])
        self.assertTrue(all(item["ms"] >= 0 and item["out_chars"] > 0 for item in events))
        raw = (self.dir / "home" / "metrics.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("Tilemap", raw)
        self.assertNotIn(TOPIC[:8], raw)


if __name__ == "__main__":
    unittest.main()
