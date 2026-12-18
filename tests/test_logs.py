"""Tests for the log reader. All samples are invented."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "lib"))

from codeparsec.engine.logs import bundle, commands, detect, entries, formats, locations, render, timeparse  # noqa: E402

UNITY = """Mono path[0] = 'C:/Game/Managed'
Initialize engine version: 2022.3.10f1 (abc123def456)
Loading level 3 took 31 ms
Loading level 4 took 48 ms
Player ready
UnityEngine.Debug:Log (object)
Game.Boot:Start () (at Assets/Scripts/Boot.cs:12)

NullReferenceException: Object reference not set to an instance of an object
  at Game.Player.Update () [0x00012] in <abcdef0123456789>:0
  at Game.Loop.Tick () [0x00001] in <abcdef0123456789>:0

Shader fallback used
UnityEngine.Debug:LogWarning (object)
Game.Gfx:Load () (at Assets/Scripts/Gfx.cs:40)

(Filename: Assets/Scripts/Gfx.cs Line: 40)

NullReferenceException: Object reference not set to an instance of an object
  at Game.Player.Update () [0x00012] in <abcdef0123456789>:0
  at Game.Loop.Tick () [0x00001] in <abcdef0123456789>:0

Save failed
UnityEngine.Debug:LogError (object)
Game.Save:Write () (at Assets/Scripts/Save.cs:7)

Assets/Scripts/Hud.cs(14,9): error CS0103: The name 'scroe' does not exist in the current context
Assets/Scripts/Hud.cs(20,5): warning CS0618: 'Old.Call()' is obsolete
Error while loading the nice picture
"""

PHP = """[01-May-2024 10:00:00 Europe/Berlin] PHP Warning:  Undefined variable $user in /var/www/shop/cart.php on line 12
[01-May-2024 10:00:01 Europe/Berlin] PHP Notice:  Trying to access array offset on null in /var/www/shop/cart.php on line 20
[01-May-2024 10:00:02 Europe/Berlin] PHP Fatal error:  Uncaught RuntimeException: Kein Lager in /var/www/shop/stock.php:44
Stack trace:
#0 /var/www/shop/cart.php(31): Stock->reserve(7)
#1 /var/www/shop/index.php(9): Cart->checkout()
#2 {main}
  thrown in /var/www/shop/stock.php on line 44
[01-May-2024 10:00:05 Europe/Berlin] PHP Warning:  Undefined variable $user in /var/www/shop/cart.php on line 12
[01-May-2024 10:00:06 Europe/Berlin] Eigene Meldung ohne Stufe
[01-May-2024 10:00:07 Europe/Berlin] PHP Parse error:  syntax error, unexpected '}' in /var/www/shop/a.php on line 3
"""

ACCESS = """192.168.1.10 - - [01/May/2024:10:00:00 +0200] "GET /index.html HTTP/1.1" 200 5123 "-" "Mozilla/5.0"
192.168.1.11 - - [01/May/2024:10:00:01 +0200] "GET /item/17 HTTP/1.1" 404 312 "-" "Mozilla/5.0"
192.168.1.12 - frank [01/May/2024:10:00:02 +0200] "GET /item/18 HTTP/1.1" 404 312 "-" "curl/8.0"
192.168.1.10 - - [01/May/2024:10:00:03 +0200] "POST /api/order HTTP/1.1" 500 87 "-" "Mozilla/5.0"
192.168.1.10 - - [01/May/2024:10:00:04 +0200] "GET /index.html HTTP/1.1" 200 5123 "-" "Mozilla/5.0"
"""

APACHE_ERROR = """[Wed May 01 10:00:00.123456 2024] [core:notice] [pid 1234:tid 5678] AH00094: Command line: '/usr/sbin/apache2'
[Wed May 01 10:00:01.000001 2024] [php:error] [pid 1234:tid 5678] [client 10.0.0.5:51234] script '/var/www/x.php' not found or unable to stat
[Wed May 01 10:00:02.000001 2024] [ssl:warn] [pid 1234:tid 5678] AH01909: server certificate does NOT include an ID which matches the server name
[Wed May 01 10:00:03.000001 2024] [mpm_event:crit] [pid 1] AH00000: out of threads
"""

NGINX_ERROR = """2024/05/01 10:00:00 [notice] 1234#1234: signal process started
2024/05/01 10:00:01 [error] 1234#1234: *9 open() "/var/www/html/favicon.ico" failed (2: No such file or directory), client: 10.0.0.7, server: example.test
2024/05/01 10:00:02 [warn] 1234#1234: *10 an upstream response is buffered to a temporary file
2024/05/01 10:00:03 [emerg] 1234#1234: bind() to 0.0.0.0:80 failed (98: Address already in use)
"""

LOGCAT = """--------- beginning of main
05-01 10:00:00.100  1234  1234 I ActivityManager: Start proc 4321:com.example.game/u0a99
05-01 10:00:00.200  4321  4321 D GameView: surface created 1080x1920
05-01 10:00:00.300  4321  4350 W Billing : connection slow, 1200 ms
05-01 10:00:01.000  4321  4321 E AndroidRuntime: FATAL EXCEPTION: main
05-01 10:00:01.000  4321  4321 E AndroidRuntime: java.lang.IllegalStateException: Spielstand fehlt
05-01 10:00:01.000  4321  4321 E AndroidRuntime: \tat com.example.game.Save.load(Save.java:42)
05-01 10:00:01.000  4321  4321 E AndroidRuntime: \tat com.example.game.Main.onCreate(Main.java:17)
05-01 10:00:01.000  4321  4321 E AndroidRuntime: Caused by: java.io.FileNotFoundException: save.dat
05-01 10:00:01.000  4321  4321 E AndroidRuntime: \t... 12 more
05-01 10:00:01.100  1234  1300 F libc    : Fatal signal 11 (SIGSEGV)
"""

LOGCAT_BRIEF = """I/ActivityManager( 1234): Start proc 4321:com.example.game/u0a99
E/AndroidRuntime( 4321): java.lang.IllegalStateException: Spielstand fehlt
E/AndroidRuntime( 4321): \tat com.example.game.Save.load(Save.java:42)
W/Billing ( 4321): connection slow
"""

PYTHON = """2024-05-01 10:00:00,123 INFO shop.app: Server gestartet auf Port 8000
2024-05-01 10:00:01,456 WARNING shop.db: Abfrage langsam: 950 ms
2024-05-01 10:00:02,001 ERROR shop.app: Bestellung fehlgeschlagen
Traceback (most recent call last):
  File "/srv/shop/app.py", line 88, in order
    stock.reserve(item)
  File "/srv/shop/stock.py", line 12, in reserve
    raise ValueError("kein Bestand")
ValueError: kein Bestand
2024-05-01 10:00:03,456 WARNING shop.db: Abfrage langsam: 1210 ms
2024-05-01 10:00:04,000 CRITICAL shop.app: Datenbank weg
"""

JSONL = "\n".join(json.dumps(obj) for obj in (
    {"time": "2024-05-01T10:00:00Z", "level": "info", "msg": "listening", "port": 8080},
    {"time": "2024-05-01T10:00:01Z", "level": "warn", "msg": "slow request", "ms": 950},
    {"time": "2024-05-01T10:00:02Z", "level": "error", "msg": "unhandled",
     "stack": "Error: boom\n    at handler (/srv/app.js:10:5)\n    at next (/srv/router.js:22:3)"},
    {"time": "2024-05-01T10:00:03Z", "level": "warn", "msg": "slow request", "ms": 1200},
    {"time": "2024-05-01T10:00:04Z", "level": 30, "msg": "numeric level"},
)) + "\n"

GENERIC = """2024-05-01 10:00:00 [INFO] worker started
2024-05-01 10:00:01 [WARN] queue length 31
2024-05-01 10:00:02 [ERROR] job 17 failed
    at Worker.run (worker.js:10)
    at Queue.next (queue.js:4)
2024-05-01 10:00:03 [WARN] queue length 48
2024-05-01 10:00:04 plain line without level
2024-05-01 10:00:05 found no error in module
"""

SAMPLES = {
    "unity": ("Player.log", UNITY), "php": ("php_errors.log", PHP), "apache-access": ("access.log", ACCESS),
    "apache-error": ("error.log", APACHE_ERROR), "nginx-error": ("nginx-error.log", NGINX_ERROR),
    "logcat": ("device.txt", LOGCAT), "python": ("app.log", PYTHON), "jsonl": ("events.jsonl", JSONL),
    "generic": ("worker.log", GENERIC),
}


def split(text: str, name: str) -> list[entries.Entry]:
    fmt = next(f for f in formats.builtin() if f.name == name)
    return list(entries.read(enumerate(text.splitlines(), 1), fmt))


class Files(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name).resolve()
        self._old_home = os.environ.get("CODEPARSEC_HOME")
        os.environ["CODEPARSEC_HOME"] = str(self.dir / "home")
        (self.dir / "home").mkdir()

    def tearDown(self):
        if self._old_home is None:
            os.environ.pop("CODEPARSEC_HOME", None)
        else:
            os.environ["CODEPARSEC_HOME"] = self._old_home
        self._tmp.cleanup()

    def write(self, name: str, text: str, encoding: str = "utf-8") -> Path:
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding=encoding, newline="\n")
        return path

    def logs(self, *args: str, code: int = 0) -> str:
        got, out = commands.run(list(args), str(self.dir))
        self.assertEqual(got, code, out)
        return out


class SplitTest(unittest.TestCase):
    """Entries, not lines; and levels only with evidence."""

    def test_unity_stack_traces_and_levels(self):
        got = [(e.start, e.end, e.level) for e in split(UNITY, "unity")]
        self.assertEqual(got, [
            (1, 1, "unknown"), (2, 2, "unknown"), (3, 3, "unknown"), (4, 4, "unknown"),
            (5, 7, "info"),                 # Debug:Log in the stack
            (9, 11, "error"),               # exception line followed by a stack
            (13, 17, "warning"),            # Debug:LogWarning, trailer after a blank line
            (19, 21, "error"),
            (23, 25, "error"),              # Debug:LogError
            (27, 27, "error"), (28, 28, "warning"),     # compiler messages name their level
            (29, 29, "unknown"),            # "Error while ..." is no evidence
        ])

    def test_unity_multi_line_message_above_a_stack(self):
        text = "\nArgumentNullException: Value cannot be null.\nParameter name: source\n  at Game.Inv.Add () [0x0] in <ab>:0\n\nnext\n"
        got = split(text, "unity")
        self.assertEqual([(e.start, e.end, e.n_msg, e.level) for e in got], [(2, 4, 2, "error"), (6, 6, 1, "unknown")])

    def test_php_stack_trace(self):
        got = split(PHP, "php")
        self.assertEqual([(e.start, e.end, e.level) for e in got], [
            (1, 1, "warning"), (2, 2, "info"), (3, 8, "fatal"), (9, 9, "warning"), (10, 10, "unknown"), (11, 11, "fatal")])
        self.assertEqual(got[2].n_msg, 1)
        self.assertEqual(got[2].time, "01-May-2024 10:00:02")

    def test_python_traceback(self):
        got = split(PYTHON, "python")
        self.assertEqual([(e.start, e.end, e.level) for e in got], [
            (1, 1, "info"), (2, 2, "warning"), (3, 9, "error"), (10, 10, "warning"), (11, 11, "fatal")])
        self.assertTrue(got[2].traceback)
        self.assertEqual(got[2].lines[-1], "ValueError: kein Bestand")

    def test_python_default_layout(self):
        got = split("WARNING:root:Platte fast voll\nERROR:shop.db:weg\n", "python")
        self.assertEqual([(e.level, e.tag, e.message) for e in got],
                         [("warning", "root", "Platte fast voll"), ("error", "shop.db", "weg")])

    def test_logcat_java_stack_is_one_entry(self):
        got = split(LOGCAT, "logcat")
        self.assertEqual([(e.start, e.end, e.level) for e in got], [
            (1, 1, "unknown"), (2, 2, "info"), (3, 3, "debug"), (4, 4, "warning"), (5, 5, "error"), (6, 10, "error"),
            (11, 11, "fatal")])
        self.assertEqual(got[5].tag, "AndroidRuntime")
        self.assertEqual(got[5].lines[1], "\tat com.example.game.Save.load(Save.java:42)")
        self.assertEqual(got[3].tag, "Billing")

    def test_logcat_brief(self):
        got = split(LOGCAT_BRIEF, "logcat")
        self.assertEqual([(e.start, e.end, e.level, e.tag) for e in got], [
            (1, 1, "info", "ActivityManager"), (2, 3, "error", "AndroidRuntime"), (4, 4, "warning", "Billing")])

    def test_access_status_becomes_level(self):
        for name in ("apache-access", "nginx-access"):
            self.assertEqual([e.level for e in split(ACCESS, name)], ["info", "warning", "warning", "error", "info"])

    def test_error_logs_of_web_servers(self):
        self.assertEqual([e.level for e in split(APACHE_ERROR, "apache-error")], ["info", "error", "warning", "fatal"])
        self.assertEqual([e.level for e in split(NGINX_ERROR, "nginx-error")], ["info", "error", "warning", "fatal"])
        self.assertEqual(split(APACHE_ERROR, "apache-error")[1].tag, "php")

    def test_jsonl(self):
        got = split(JSONL + "not json\n", "jsonl")
        self.assertEqual([e.level for e in got], ["info", "warning", "error", "warning", "unknown", "unknown"])
        self.assertEqual(got[2].lines[1:], ["Error: boom", "    at handler (/srv/app.js:10:5)", "    at next (/srv/router.js:22:3)"])
        self.assertEqual(got[0].lines[0], '2024-05-01T10:00:00Z info listening {"port":8080}')
        self.assertEqual(got[4].level_raw, None)        # a number is not a level name

    def test_generic(self):
        got = split(GENERIC, "generic")
        self.assertEqual([(e.start, e.end, e.level) for e in got], [
            (1, 1, "info"), (2, 2, "warning"), (3, 5, "error"), (6, 6, "warning"), (7, 7, "unknown"), (8, 8, "unknown")])

    def test_generic_without_timestamps(self):
        text = "starting up\nERROR: disk full\n  detail one\n  detail two\n[warn] retry\nTraceback (most recent call last):\n" \
               '  File "a.py", line 1, in <module>\n    run()\nKeyError: 7\ndone\n'
        got = split(text, "generic")
        self.assertEqual([(e.start, e.end, e.level) for e in got], [
            (1, 1, "unknown"), (2, 4, "error"), (5, 9, "warning"), (10, 10, "unknown")])    # the traceback belongs to the line above

    def test_very_long_entry_is_capped(self):
        text = "2024-05-01 10:00:00 ERROR dump\n" + "payload\n" * 5000 + "2024-05-01 10:00:01 INFO next\n"
        got = split(text, "generic")
        self.assertEqual([(e.start, e.end) for e in got], [(1, 5001), (5002, 5002)])
        self.assertEqual(len(got[0].lines), entries.MAX_ENTRY_LINES)


class DetectTest(Files):
    def test_formats_are_detected(self):
        for name, (file, text) in SAMPLES.items():
            path = self.write(file, text)
            fmt = detect.detect_format(detect.sample(path), str(path), formats.builtin())
            self.assertEqual(fmt.name, name, file)

    def test_access_log_by_path(self):
        path = self.write("nginx/access.log", ACCESS)
        self.assertIn("format nginx-access)", self.logs("nginx/access.log"))
        self.assertEqual(detect.detect_format(detect.sample(path), "other.log", formats.builtin()).name, "apache-access")

    def test_logcat_brief_and_format_override(self):
        self.write("brief.txt", LOGCAT_BRIEF)
        self.assertIn("format logcat)", self.logs("brief.txt"))
        self.assertIn("format generic)", self.logs("brief.txt", "--format", "generic"))
        self.assertIn("Unknown format nix", self.logs("brief.txt", "--format", "nix", code=2))

    def test_utf16_with_bom(self):
        self.write("ps.log", GENERIC, encoding="utf-16")
        out = self.logs("ps.log")
        self.assertIn("format generic)", out)
        self.assertIn("job 17 failed", out)

    def test_looks_like_log(self):
        for name, (file, text) in SAMPLES.items():
            self.assertTrue(detect.looks_like_log(self.write(file, text)), file)
        self.assertTrue(detect.looks_like_log(self.write("out.txt", GENERIC)))
        self.assertTrue(detect.looks_like_log(self.write("server.log.1", "anything\n")))
        cs = "using System;\n\npublic class Player\n{\n    void Update()\n    {\n        Debug.LogError(\"x\");\n    }\n}\n"
        config = json.dumps({"level": "info", "message": "x", "time": 1, "nested": {"a": [1, 2]}}, indent=2)
        notes = "Einkauf\nMilch und Brot\nAm Dienstag um 10:00:00 zum Arzt\nWARNUNG: nicht vergessen\nBlumen\nPost\n"
        self.assertFalse(detect.looks_like_log(self.write("Player.cs", cs)))
        self.assertFalse(detect.looks_like_log(self.write("settings.json", config)))
        self.assertFalse(detect.looks_like_log(self.write("settings.txt", config)))
        self.assertFalse(detect.looks_like_log(self.write("notes.txt", notes)))
        self.assertFalse(detect.looks_like_log(self.write("empty.log", "")))
        self.assertFalse(detect.looks_like_log(self.dir / "missing.log"))
        (self.dir / "blob.log").write_bytes(b"\x00\x01\x02" * 100)
        self.assertFalse(detect.looks_like_log(self.dir / "blob.log"))


class BundleTest(Files):
    def test_identical_and_similar(self):
        self.write("Player.log", UNITY)
        out = self.logs("Player.log", "--no-fold")
        self.assertIn("[U3] Loading level 3 took 31 ms (line 3; ×2 similar, last line 4)", out)
        self.assertIn("[E1] NullReferenceException: Object reference not set to an instance of an object "
                      "(lines 9–11; ×2, last line 19)", out)
        self.assertIn("  UnityEngine.Debug:LogWarning (object)", out)
        self.assertIn("File: 12 entries; error 4, warning 2, info 1, unknown 5", out)

    def test_exact(self):
        self.write("Player.log", UNITY)
        out = self.logs("Player.log", "--no-fold", "--exact")
        self.assertIn("Loading level 3 took 31 ms (line 3)", out)
        self.assertIn("Loading level 4 took 48 ms (line 4)", out)
        self.assertIn("(lines 9–11; ×2, last line 19)", out)      # identical entries still bundle

    def test_timestamps_of_first_and_last(self):
        self.write("app.log", PYTHON)
        out = self.logs("app.log")
        self.assertIn("[W1] 2024-05-01 10:00:01,456 WARNING shop.db: Abfrage langsam: 950 ms "
                      "(line 2; ×2 similar, last line 10, 2024-05-01 10:00:03,456)", out)
        self.assertIn("↻ W1 (line 10, until 2024-05-01 10:00:03,456)", out)

    def test_status_and_stack_keep_bundles_apart(self):
        self.write("access.log", ACCESS)
        out = self.logs("access.log")
        self.assertIn('[W1] 192.168.1.11 - - [01/May/2024:10:00:01 +0200] "GET /item/17 HTTP/1.1" 404', out)
        self.assertIn("×2 similar, last line 3", out)
        self.assertIn("Sum: E1 ×1, W1 ×2, I1 ×2 (5 entries in 3 bundles)", out)
        same_message = ("boom\n  at A.One () [0x0] in <a>:0\n\n" "boom\n  at B.Two () [0x0] in <a>:0\n\n") * 2
        keys = bundle.Keys()
        self.assertEqual(len({keys.of(e) for e in split(same_message, "unity")}), 2)

    def test_python_tracebacks_compare_their_end(self):
        def trace(error: str) -> str:
            return ("2024-05-01 10:00:02,001 ERROR app: failed\nTraceback (most recent call last):\n"
                    '  File "/srv/main.py", line 5, in main\n    run()\n  File "/srv/run.py", line 9, in run\n    step()\n'
                    f"{error}\n")
        keys = bundle.Keys()
        got = [keys.of(e) for e in split(trace("ValueError: a") + trace("KeyError: b") + trace("ValueError: a"), "python")]
        self.assertEqual(got[0], got[2])
        self.assertNotEqual(got[0], got[1])

    def test_masks(self):
        keys = bundle.Keys()
        same = [
            ("Timeout nach 31 ms", "Timeout nach 48 ms"),
            ("id 3f2504e0-4f89-11d3-9a0c-0305e82c3301 fertig", "id 00000000-4f89-11d3-9a0c-0305e82c3302 fertig"),
            ("peer 10.0.0.5:8080 weg", "peer 192.168.1.20:443 weg"),
            ("ptr 0x7ffde4a1 frei", "ptr 0x1b frei"),
            ("lade C:\\Spiel\\Daten\\a.bin", "lade C:\\Spiel\\Daten\\b.bin"),
            ("lade /home/kim/spiel/a.bin", "lade /home/lee/b.bin"),
            ("um 2024-05-01 10:00:00 neu", "um 2024-06-02T11:30:10.5Z neu"),
            ("12.5 MB gelesen in 1.2 s", "900 KB gelesen in 14 s"),
        ]
        for a, b in same:
            self.assertEqual(keys.mask(a), keys.mask(b), a)
        self.assertNotEqual(keys.mask("lade Assets/a.png"), keys.mask("lade Assets/b.png"))
        self.assertNotEqual(keys.mask("Shader 'Foo' fehlt"), keys.mask("Shader 'Bar' fehlt"))
        paths = bundle.Keys(mask_paths=True)
        self.assertEqual(paths.mask("lade Assets/a.png"), paths.mask("lade Assets/Sub/b.png"))
        self.assertEqual(paths.mask("Shader 'Foo' fehlt"), paths.mask("Shader 'Bar' fehlt"))

    def test_mask_paths_option(self):
        text = "".join(f"Import von Assets/Tex/bild{i}.png fertig\nUnityEngine.Debug:Log (object)\n\n" for i in range(5))
        self.write("Editor.log", "Mono path[0] = 'x'\n\n" + text)
        self.assertIn("6 entries in 6 bundles", self.logs("Editor.log"))
        self.assertIn("×5 similar", self.logs("Editor.log", "--mask-paths"))

    def test_markers_and_sum(self):
        lines = ["10:02:11 ERROR NullReference in PlayerController.Update", "10:02:11 WARN Shader fehlt, nutze Fallback"]
        lines += [f"10:{2 + i // 100:02d}:{i % 60:02d} ERROR NullReference in PlayerController.Update" for i in range(412)]
        lines += ["10:07:56 ERROR Verbindung zu 10.0.0.5 verloren"]
        lines += ["10:08:00 WARN Shader fehlt, nutze Fallback"] * 3
        lines += ["10:08:30 ERROR NullReference in PlayerController.Update"] * 57
        self.write("game.log", "\n".join(lines) + "\n")
        out = self.logs("game.log").splitlines()
        self.assertEqual(out[0], f"== game.log (475 lines, {sum(len(l) + 1 for l in lines)} chars, format generic)")
        self.assertEqual(out[1], "[E1] 10:02:11 ERROR NullReference in PlayerController.Update (line 1; ×470, last line 475, 10:08:30)")
        self.assertEqual(out[2], "[W1] 10:02:11 WARN Shader fehlt, nutze Fallback (line 2; ×4, last line 418, 10:08:00)")
        self.assertEqual(out[3], "↻ E1 ×412 (lines 3–414, until 10:06:51)")
        self.assertEqual(out[4], "[E2] 10:07:56 ERROR Verbindung zu 10.0.0.5 verloren (line 415)")
        self.assertEqual(out[5], "↻ W1 ×3, ↻ E1 ×57 (lines 416–475, until 10:08:30)")
        self.assertEqual(out[6], "Sum: E1 ×470, E2 ×1, W1 ×4 (475 entries in 3 bundles)")
        self.assertEqual(out[7], "File: 475 entries; error 471, warning 4")

    def test_marker_right_after_first_is_left_out(self):
        self.write("a.log", "10:00:00 ERROR x\n" * 5 + "10:00:01 INFO y\n")
        out = self.logs("a.log")
        self.assertIn("(line 1; ×5, last line 5, 10:00:00)", out)
        self.assertNotIn("↻", out)

    def test_folding(self):
        imports = [f"Start importing Assets/Tex/bild_{chr(97 + i)}.png using Importer(TextureImporter)" for i in range(20)]
        text = "Mono path[0] = 'x'\n" + "\n".join(imports) + "\nSave failed\nUnityEngine.Debug:LogError (object)\n\nlast line\n"
        self.write("Editor.log", text)
        out = self.logs("Editor.log")
        self.assertIn('… 21 lines without level hidden (lines 1–21), e.g. "Mono path[0] = \'x\'"', out)
        self.assertIn("[E1] Save failed (lines 22–23)", out)
        self.assertIn("last line (line 25)", out)                      # a short run stays
        self.assertIn("Folded: 21 lines in 1 section;", out)
        self.assertNotIn("bild_c.png", out)
        self.assertIn("bild_c.png", self.logs("Editor.log", "--no-fold"))
        self.assertIn("bild_c.png", self.logs("Editor.log", "--match", "bild_c"))
        self.assertIn("bild_c.png", self.logs("Editor.log", "--only", "unknown"))
        self.assertEqual(bundle.FOLD_MIN_RUN, 8)
        self.assertEqual(len(render.fold(_firsts(7))[0]), 7)
        self.assertEqual(len(render.fold(_firsts(8))[0]), 1)

    def test_folding_takes_markers_between_unique_lines_along(self):
        lines = []
        for i in range(16):
            lines += [f"Refresh took {i} ms", f"Importing Assets/Tex/bild_{chr(97 + i)}.png"]
        lines += ["Odd line", "Odd line", "Save failed", "UnityEngine.Debug:LogError (object)", "", "Odd line", ""]
        self.write("Editor.log", "Mono path[0] = 'x'\n\n" + "\n".join(lines) + "\n")
        out = self.logs("Editor.log").splitlines()
        self.assertEqual(out[1:7], [
            "[U1] Mono path[0] = 'x' (line 1)",
            "[U2] Refresh took 0 ms (line 3; ×16 similar, last line 33)",                 # frequent: stays visible
            '… 33 lines without level hidden (lines 4–36), e.g. "Importing Assets/Tex/bild_a.png"',
            "[E1] Save failed (lines 37–38)",
            "  UnityEngine.Debug:LogError (object)",
            "↻ ×1 from folded lines (line 40)",                                        # its first occurrence is folded
        ])
        self.assertIn("[U19] Odd line (line 35; ×3, last line 40)", self.logs("Editor.log", "--no-fold"))

    def test_frame_cap(self):
        frames = "".join(f"  at Game.Deep.Level{i} () [0x0] in <ab>:0\n" for i in range(30))
        self.write("Player.log", "Mono path[0] = 'x'\n\nInvalidOperationException: zu tief\n" + frames + "\nend\n")
        out = self.logs("Player.log")
        self.assertIn("Level11 ()", out)
        self.assertNotIn("Level12 ()", out)
        self.assertIn("  … +18 lines of stack trace (lines 16–33)", out)
        out = self.logs("Player.log", "--max-frames", "3")
        self.assertNotIn("Level3 ()", out)
        self.assertIn("… +27 lines of stack trace (lines 7–33)", out)
        out = self.logs("Player.log", "--max-frames", "0")
        self.assertIn("Level29 ()", out)
        self.assertNotIn("lines of stack trace", out)

    def test_frame_cap_keeps_python_error_line(self):
        frames = "".join(f'  File "/srv/m{i}.py", line {i}, in f{i}\n    go()\n' for i in range(20))
        self.write("app.log", "2024-05-01 10:00:02,001 ERROR app: kaputt\nTraceback (most recent call last):\n" + frames
                   + "RuntimeError: ganz unten\n")
        out = self.logs("app.log")
        self.assertIn("… +29 lines of stack trace (lines 14–43)", out)
        self.assertIn("  RuntimeError: ganz unten", out)

    def test_redaction(self):
        self.write("app.log", "2024-05-01 10:00:00,123 INFO app: Verbinde mit password=Hunter2Geheim99 zum Server\n"
                              "2024-05-01 10:00:01,123 ERROR app: Token ghp_" + "a1B2" * 9 + " abgelehnt\n")
        for args in ((), ("--overview",), ("--match", "token")):
            out = self.logs("app.log", *args)
            self.assertNotIn("Hunter2Geheim99", out)
            self.assertNotIn("a1B2a1B2", out)
        self.assertIn("password=<redacted>", self.logs("app.log"))

    def test_long_lines_are_cut(self):
        self.write("a.log", "10:00:00 ERROR " + "x" * 3000 + "\n")
        out = self.logs("a.log")
        self.assertIn("… (+2615 chars)", out)
        self.assertLess(len(out), 700)


def _firsts(count: int) -> bundle.Bundler:
    fmt = next(f for f in formats.builtin() if f.name == "generic")
    bundler = bundle.Bundler()
    for entry in entries.read(enumerate((f"line number {chr(65 + i)}" for i in range(count)), 1), fmt):
        bundler.add(entry)
    return bundler


class FilterTest(Files):
    def setUp(self):
        super().setUp()
        for file, text in SAMPLES.values():
            self.write(file, text)

    def ids(self, *args: str) -> list[str]:
        """Line numbers of the first occurrences shown."""
        out = self.logs(*args, "--no-fold")
        return [line.rsplit("(line", 1)[1].split(";")[0].split(")")[0].lstrip("s ") for line in out.splitlines()
                if line.startswith("[")]

    def test_level_and_above(self):
        self.assertEqual(self.ids("php_errors.log", "--level", "warning"), ["1", "3–8", "11"])
        self.assertEqual(self.ids("php_errors.log", "--level", "fatal"), ["3–8", "11"])
        self.assertEqual(self.ids("php_errors.log", "--level", "debug"), ["1", "2", "3–8", "11"])   # without the unknown one
        self.assertIn("--level needs a level", self.logs("php_errors.log", "--level", "laut", code=2))
        self.assertIn("--only unknown", self.logs("php_errors.log", "--level", "unknown", code=2))

    def test_level_filter_names_unknown_entries(self):
        out = self.logs("Player.log", "--level", "warning")
        self.assertIn("Note: 5 of 12 entries have no recognizable level and are missing here.", out)
        self.assertIn("--match", out)
        self.assertNotIn("Loading level", out)
        self.assertNotIn("Note:", self.logs("Player.log"))
        self.assertNotIn("Note:", self.logs("php_errors.log", "--level", "warning"))        # 1 of 6 is below a fifth

    def test_only(self):
        self.assertEqual(self.ids("php_errors.log", "--only", "warning"), ["1"])
        self.assertEqual(self.ids("php_errors.log", "--only", "unknown"), ["10"])
        self.assertEqual(self.ids("device.txt", "--only", "debug"), ["3"])

    def test_match_and_exclude(self):
        self.assertEqual(self.ids("php_errors.log", "--match", "UNDEFINED variable"), ["1"])
        self.assertEqual(self.ids("php_errors.log", "--match", "stock->reserve"), ["3–8"])        # inside the stack
        self.assertEqual(self.ids("php_errors.log", "--match", "notice", "--match", "parse"), ["2", "11"])
        self.assertEqual(self.ids("php_errors.log", "--exclude", "cart.php"), ["10", "11"])
        self.assertEqual(self.ids("php_errors.log", "--match", "line 1.$"), [])
        self.assertEqual(self.ids("php_errors.log", "--match", "line 1.$", "--regex"), ["1"])
        self.assertEqual(self.ids("php_errors.log", "--exclude", "^.*(Warning|Notice)", "--regex"), ["3–8", "10", "11"])
        self.assertIn("invalid regex", self.logs("php_errors.log", "--match", "(", "--regex", code=2))
        self.assertIn("(no matching entries)", self.logs("php_errors.log", "--match", "gibt es nicht"))

    def test_context(self):
        self.assertEqual(self.ids("device.txt", "--match", "billing", "--context", "1"), ["3", "4", "5"])
        self.assertEqual(self.ids("device.txt", "--level", "fatal", "--context", "2"), ["5", "6–10", "11"])

    def test_since_and_until(self):
        self.assertEqual(self.ids("app.log", "--since", "10:00:02"), ["3–9", "10", "11"])
        self.assertEqual(self.ids("app.log", "--until", "10:00:01"), ["1"])
        self.assertEqual(self.ids("app.log", "--since", "2024-05-01T10:00:01", "--until", "2024-05-01 10:00:03"), ["2", "3–9"])
        self.assertEqual(self.ids("app.log", "--since", "2024-05-02"), [])
        self.assertEqual(self.ids("app.log", "--until", "2024-05-01"), ["1", "2", "3–9", "11"])
        self.assertEqual(self.ids("access.log", "--since", "10:00:03"), ["4", "5"])
        self.assertEqual(self.ids("php_errors.log", "--since", "10:00:06"), ["10", "11"])
        self.assertEqual(self.ids("error.log", "--since", "10:00:02"), ["3", "4"])
        self.assertEqual(self.ids("nginx-error.log", "--until", "2024-05-01T10:00:00"), ["1"])
        self.assertEqual(self.ids("device.txt", "--since", "10:00:01.05"), ["11"])
        self.assertEqual(self.ids("events.jsonl", "--since", "10:00:03"), ["4", "5"])
        self.assertIn("--since needs a time", self.logs("app.log", "--since", "gestern", code=2))
        self.assertIn("no recognizable timestamps", self.logs("Player.log", "--since", "10:00"))

    def test_head_and_tail(self):
        self.assertEqual(self.ids("php_errors.log", "--head", "2"), ["1", "2"])
        self.assertEqual(self.ids("php_errors.log", "--tail", "2"), ["10", "11"])
        self.assertEqual(self.ids("php_errors.log", "--tail", "1", "--level", "warning"), ["11"])
        self.assertEqual(self.ids("php_errors.log", "--head", "1", "--only", "fatal"), ["3–8"])

    def test_tag(self):
        self.assertEqual(self.ids("device.txt", "--tag", "androidruntime"), ["5", "6–10"])
        self.assertEqual(self.ids("error.log", "--tag", "ssl"), ["3"])

    def test_overview(self):
        out = self.logs("php_errors.log", "--overview").splitlines()
        self.assertTrue(out[1].startswith("[W1] ×2 lines 1–9: [01-May-2024 10:00:00 Europe/Berlin] PHP Warning:"), out[1])
        self.assertTrue(out[3].startswith("[F1] ×1 line 3: "), out[3])
        self.assertEqual(out[4], "    @ #0 /var/www/shop/cart.php(31): Stock->reserve(7)")
        self.assertFalse(any(line.startswith("↻") for line in out))
        self.write("many.log", "".join(f"10:00:00 ERROR Fehler {chr(65 + i // 26)}{chr(65 + i % 26)}\n" for i in range(45))
                   + "10:00:01 ERROR Fehler AA\n")
        out = self.logs("many.log", "--overview").splitlines()
        self.assertEqual(len([line for line in out if line.startswith("[")]), render.OVERVIEW_TOP)
        self.assertTrue(out[1].startswith("[E1] ×2 lines 1–46"))
        self.assertIn("… 15 more bundles with 15 entries in total", out[-2])

    def test_usage_errors(self):
        self.assertEqual(commands.run([], str(self.dir)), (2, commands.USAGE))
        self.assertIn("Unknown option --nix", self.logs("app.log", "--nix", code=2))
        self.assertIn("Missing value after --match", self.logs("app.log", "--match", code=2))
        self.assertIn("--context needs a number", self.logs("app.log", "--context", "viel", code=2))
        self.assertIn("--unity needs one of", self.logs("--unity", "console", code=2))


class OutputTest(Files):
    def test_budget_cut_and_continuation(self):
        text = "".join(f"2024-05-01 10:00:{i % 60:02d} ERROR Fehler im Modul {chr(65 + i // 26)}{chr(65 + i % 26)} beim Laden\n"
                       for i in range(300))
        self.write("big.log", text)
        seen: list[str] = []
        args = ["big.log", "--level", "error", "--budget", "400"]
        for _ in range(40):
            out = self.logs(*args)
            self.assertLess(len(out), 400 * 4 + 600)
            seen += [line for line in out.splitlines() if line.startswith("[")]
            hint = [line for line in out.splitlines() if line.startswith("… cut.")]
            if not hint:
                break
            self.assertIn("Continue: codeparsec logs big.log --level error --budget 400 --from-entry ", hint[0])
            args = hint[0].split("codeparsec logs ")[1].split("  (")[0].split()
        else:
            self.fail("continuation does not end")
        self.assertEqual(len(seen), 300)
        self.assertIn("(line 300)", seen[-1])
        self.assertIn("(line 1)", seen[0])
        self.assertEqual(len({line.split("(line")[1] for line in seen}), 300)

    def test_from_entry_counts_entries_not_lines(self):
        self.write("app.log", PYTHON)
        out = self.logs("app.log", "--from-entry", "4")
        self.assertNotIn("Traceback", out)
        self.assertIn("(line 10)", out)
        self.assertIn("(line 11)", out)

    def test_batch_with_missing_file(self):
        self.write("app.log", PYTHON)
        self.write("php.log", PHP)
        out = self.logs("app.log", "missing.log", "php.log", "--level", "error")
        blocks = out.split("\n\n")
        self.assertEqual(len(blocks), 3)
        self.assertTrue(blocks[0].startswith("== app.log (11 lines, "))
        self.assertTrue(blocks[1].startswith("== missing.log\nUnreadable: "))
        self.assertTrue(blocks[2].startswith(f"== php.log (11 lines, {len(PHP)} chars, format php)"))
        self.assertIn("Kein Lager", blocks[2])
        self.assertIn("Unreadable", self.logs("missing.log", "also-missing.log", code=1))
        self.assertIn("This is a folder", self.logs("home", code=1))

    def test_budget_is_split_across_targets(self):
        text = "".join(f"10:00:00 ERROR Fehler {chr(65 + i // 26)}{chr(65 + i % 26)} " + "x" * 60 + "\n" for i in range(200))
        self.write("a.log", text)
        self.write("b.log", text)
        one = self.logs("a.log", "--budget", "1000")
        two = self.logs("a.log", "b.log", "--budget", "1000")
        self.assertLess(len(two), len(one) + 1500)
        self.assertEqual(two.count("… cut. Continue: codeparsec logs"), 2)

    def test_pattern_as_target(self):
        self.write("logs/a.log", GENERIC)
        self.write("logs/b.log", PYTHON)
        out = self.logs("logs/*.log")
        self.assertIn("== logs/a.log (", out)
        self.assertIn("== logs/b.log (", out)
        self.assertIn("== logs/*.txt\nNo file matches this pattern.", self.logs("logs/*.txt", code=1))

    def test_absolute_path(self):
        path = self.write("app.log", PYTHON)
        self.assertIn(f"== {path} (11 lines", self.logs(str(path)))

    def test_metrics_event(self):
        self.write("app.log", PYTHON)
        self.logs("app.log", "missing.log")
        events = [json.loads(line) for line in (self.dir / "home" / "metrics.jsonl").read_text(encoding="utf-8").splitlines()]
        event = events[-1]
        self.assertEqual((event["event"], event["files"], event["failed"], event["entries"], event["bundles"]),
                         ("logs", 2, 1, 5, 4))
        self.assertEqual(event["raw_chars"], len(PYTHON))
        self.assertGreater(event["out_chars"], 100)
        self.assertEqual(set(event), {"t", "event", "files", "failed", "raw_chars", "out_chars", "entries", "bundles"})

    def test_large_file_is_streamed(self):
        path = self.dir / "large.log"
        with path.open("w", encoding="utf-8", newline="\n") as fh:
            for i in range(200_000):
                second = i // 40
                stamp = f"2024-05-01 {10 + second // 3600:02d}:{second // 60 % 60:02d}:{second % 60:02d}"
                kind = i % 10
                if kind < 6:
                    fh.write(f"{stamp} [INFO] request {i} served in {i % 900} ms\n")
                elif kind < 8:
                    fh.write(f"{stamp} [DEBUG] cache hit for key {i:08x}00ff\n")
                elif kind == 8:
                    fh.write(f"{stamp} [WARN] queue length {i % 500}\n")
                else:
                    fh.write(f"{stamp} [ERROR] upstream 10.0.{i % 200}.{i % 250}:8080 timed out after {i % 30} s\n")
        started = time.perf_counter()
        out = self.logs("large.log")
        elapsed = time.perf_counter() - started
        self.assertIn("== large.log (200000 lines, ", out)
        self.assertIn("File: 200000 entries; error 20000, warning 20000, info 120000, debug 40000", out)
        self.assertIn("200000 entries in 4 bundles", out)
        self.assertLess(len(out), 2000)
        self.assertLess(elapsed, 20, f"{elapsed:.1f} s")        # a couple of seconds in practice; generous for slow machines

    def test_bundle_cap_bounds_memory(self):
        old = bundle.MAX_LOW_BUNDLES
        bundle.MAX_LOW_BUNDLES = 50
        try:
            self.write("a.log", "".join(f"einmalige Zeile {chr(65 + i // 26)}{chr(65 + i % 26)}\n" for i in range(120))
                       + "10:00:00 ERROR doch noch ein Fehler\n")
            out = self.logs("a.log", "--no-fold", "--budget", "100000")
        finally:
            bundle.MAX_LOW_BUNDLES = old
        self.assertIn("… 70 more distinct entries not listed one by one (lines 51–120)", out)
        self.assertIn("[E1] 10:00:00 ERROR doch noch ein Fehler (line 121)", out)


class UserFormatTest(Files):
    TOML = r'''
name = "kasse"
detect = ['^\d{8}T\d{6} [A-Z]{3} ']
start = ['^(?P<time>\d{8}T\d{6}) (?P<level>[A-Z]{3}) (?P<tag>\w+) (?P<message>.*)$']

[levels]
HIN = "info"
ACH = "warning"
OHA = "error"

[[level_rules]]
where = "message"
pattern = '^Kasse brennt'
level = "fatal"
'''
    LOG = ("20240501T100000 HIN Bon Verkauf 17 gebucht\n20240501T100001 ACH Bon Papier fast leer\n"
           "20240501T100002 OHA Lade Schublade klemmt\n  Sensor 4 meldet 0\n20240501T100003 XXX Bon Kasse brennt\n")

    def test_project_format(self):
        project = self.dir / "projekt"
        self.write("projekt/.codeparsec/logformats/kasse.toml", self.TOML)
        self.write("projekt/sub/kasse.log", self.LOG)
        got, out = commands.run(["kasse.log"], str(project / "sub"))
        self.assertEqual(got, 0)
        self.assertIn("format kasse)", out)
        self.assertIn("File: 4 entries; fatal 1, error 1, warning 1, info 1", out)
        self.assertIn("[E1] 20240501T100002 OHA Lade Schublade klemmt (lines 3–4)", out)
        got, out = commands.run(["kasse.log", "--tag", "bon", "--level", "warning"], str(project / "sub"))
        self.assertNotIn("Schublade", out)
        self.assertIn("Papier", out)
        self.assertIn("format generic)", self.logs("projekt/sub/kasse.log"))        # outside the project: unknown there

    def test_global_format_and_broken_definitions(self):
        self.write("home/logformats/kasse.toml", self.TOML)
        self.write("home/logformats/kaputt.toml", 'start = ["(unclosed"]\n')
        self.write("home/logformats/leer.toml", "kein toml [[[\n")
        self.write("kasse.log", self.LOG)
        out = self.logs("kasse.log")
        self.assertIn("format kasse)", out)
        self.assertIn("kaputt.toml skipped: start: invalid regex", out)
        self.assertIn("leer.toml skipped: empty or not valid TOML", out)
        self.assertIn("format kasse)", self.logs("kasse.log", "--format", "kasse"))

    def test_project_overrides_builtin(self):
        self.write(".codeparsec/logformats/python.toml", "start = ['^(?P<message>.*)$']\ncontinuation = \"none\"\n")
        self.write("app.log", PYTHON)
        self.assertIn("File: 11 entries; unknown 11", self.logs("app.log", "--format", "python"))

    def test_prefix_and_validation(self):
        fmt = formats.from_dict({"prefix": r"^\w+-\d+ +\| ", "start": [r"^(?P<level>[A-Z]+) (?P<message>.*)$"]}, "wrap", "test")
        text = "web-1  | ERROR kaputt\nweb-1  |   Detail\ndb-1   | INFO bereit\n"
        got = list(entries.read(enumerate(text.splitlines(), 1), fmt))
        self.assertEqual([(e.start, e.end, e.level, e.message) for e in got], [(1, 2, "error", "kaputt"), (3, 3, "info", "bereit")])
        for bad in ({"kind": "xml"}, {"continuation": "until-start"}, {"start": ["x"], "levels": {"A": "laut"}},
                    {"start": ["x"], "level_rules": [{"pattern": "x", "level": "error", "where": "nirgends"}]},
                    {"name": "a b"}, {"detect_share": 2}):
            with self.assertRaises(formats.FormatError, msg=str(bad)):
                formats.from_dict(bad, "x", "test")


class UnityLocationTest(Files):
    def test_windows(self):
        env = {"LOCALAPPDATA": str(self.dir / "Local"), "USERPROFILE": str(self.dir)}
        with self.assertRaises(locations.NotFound):
            locations.unity_log("editor", "win32", env, self.dir)
        editor = self.write("Local/Unity/Editor/Editor.log", "x")
        prev = self.write("Local/Unity/Editor/Editor-prev.log", "x")
        old = self.write("AppData/LocalLow/Studio/Altes Spiel/Player.log", "x")
        new = self.write("AppData/LocalLow/Studio/Neues Spiel/Player.log", "x")
        os.utime(old, (1_000_000, 1_000_000))
        self.assertEqual(locations.unity_log("editor", "win32", env, self.dir), editor)
        self.assertEqual(locations.unity_log("editor-prev", "win32", env, self.dir), prev)
        self.assertEqual(locations.unity_log("player", "win32", env, self.dir), new)

    def test_macos_and_linux(self):
        mac = self.write("Library/Logs/Unity/Editor.log", "x")
        mac_player = self.write("Library/Logs/Studio/Spiel/Player.log", "x")
        linux = self.write(".config/unity3d/Editor.log", "x")
        linux_player = self.write(".config/unity3d/Studio/Spiel/Player.log", "x")
        self.assertEqual(locations.unity_log("editor", "darwin", {}, self.dir), mac)
        self.assertEqual(locations.unity_log("player", "darwin", {}, self.dir), mac_player)
        self.assertEqual(locations.unity_log("editor", "linux", {}, self.dir), linux)
        self.assertEqual(locations.unity_log("player", "linux", {}, self.dir), linux_player)
        with self.assertRaises(locations.NotFound) as caught:
            locations.unity_log("editor-prev", "linux", {}, self.dir)
        self.assertIn("Editor-prev.log", str(caught.exception))

    def test_command_reports_missing_log(self):
        original = locations.unity_log

        def fake(kind, *args, **kwargs):
            return original(kind, "linux", {}, self.dir)
        locations.unity_log = fake
        try:
            out = self.logs("--unity", "player", code=1)
            self.assertIn("== --unity player\nNo Unity log found: ", out)
            self.write(".config/unity3d/Studio/Spiel/Player.log", UNITY)
            self.write("app.log", PYTHON)
            out = self.logs("app.log", "--unity", "player", "--unity", "editor")
            self.assertIn("== --unity player (29 lines, ", out)
            self.assertIn("format unity)", out)
            self.assertIn("== --unity editor\nNo Unity log found", out)
        finally:
            locations.unity_log = original


class TimeTest(unittest.TestCase):
    def test_layouts(self):
        for raw, expected in (
            ("2024-05-01 10:00:02,500", (2024, 5, 1, 36002.5)), ("2024-05-01T10:00:02Z", (2024, 5, 1, 36002.0)),
            ("2024/05/01 10:00:02", (2024, 5, 1, 36002.0)), ("01/May/2024:10:00:02 +0200", (2024, 5, 1, 36002.0)),
            ("01-May-2024 10:00:02", (2024, 5, 1, 36002.0)), ("Wed May 01 10:00:02.123456 2024", (2024, 5, 1, 36002.123456)),
            ("05-01 10:00:02.250", (None, 5, 1, 36002.25)), ("May  1 10:00:02", (None, 5, 1, 36002.0)),
            ("10:00:02", (None, None, None, 36002.0)), ("10:00", (None, None, None, 36000.0)),
        ):
            self.assertEqual(timeparse.parse(raw), expected, raw)
        self.assertIsNone(timeparse.parse("irgendwann"))
        self.assertEqual(timeparse.parse("1714550402")[0], 2024)
        self.assertEqual(timeparse.parse("1714550402123")[0], 2024)

    def test_compare_uses_common_parts(self):
        full, no_year, clock = (2024, 5, 1, 100.0), (None, 5, 2, 50.0), (None, None, None, 70.0)
        self.assertEqual(timeparse.compare(full, (2024, 5, 1, 100.0)), 0)
        self.assertEqual(timeparse.compare(full, no_year), -1)
        self.assertEqual(timeparse.compare(full, clock), 1)
        self.assertEqual(timeparse.compare(no_year, clock), -1)
        self.assertIsNone(timeparse.parse_bound("05-01 10:00:00", upper=False))
        self.assertEqual(timeparse.parse_bound("2024-05-01", upper=True), (2024, 5, 1, timeparse.END_OF_DAY))


if __name__ == "__main__":
    unittest.main()
