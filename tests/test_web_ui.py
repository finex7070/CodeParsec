"""The local web interface against a real daemon: login, protection, pages and actions."""
import http.client
import json
import sys
import unittest
from pathlib import Path
from urllib.parse import unquote, urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "lib"))

from test_phase2 import Base  # noqa: E402

from codeparsec.core import config, paths  # noqa: E402

class WebUiTest(Base):
    def setUp(self):
        super().setUp()
        self.start("s1")
        self.pid = next(iter(self.engine.registry.projects))
        self.cookie = None

    def call(self, method, path, form=None, origin=True, cookie=True):
        conn = http.client.HTTPConnection("127.0.0.1", paths.port(), timeout=20)
        headers = {}
        body = None
        if form is not None:
            body = urlencode(form)
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        if origin and method == "POST":
            headers["Origin"] = f"http://127.0.0.1:{paths.port()}"
        if cookie and self.cookie:
            headers["Cookie"] = self.cookie
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        data = resp.read().decode("utf-8", "replace")
        out = (resp.status, dict(resp.getheaders()), data)
        conn.close()
        return out

    def login(self):
        url = self.run_cli("open")["text"]
        self.assertTrue(url.startswith(f"http://127.0.0.1:{paths.port()}/ui/login?t="), url)
        status, headers, _ = self.call("GET", url.split(str(paths.port()), 1)[1], cookie=False)
        self.assertEqual(status, 303)
        self.cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.assertIn("SameSite=Strict", headers["Set-Cookie"])
        return url

    def test_without_login_nothing_is_shown_and_a_key_works_once(self):
        self.assertEqual(self.call("GET", "/ui/")[0], 401)
        url = self.login()
        self.assertEqual(self.call("GET", url.split(str(paths.port()), 1)[1], cookie=False)[0], 403)   # used up
        status, headers, body = self.call("GET", "/ui/")
        self.assertEqual(status, 200)
        self.assertIn("script-src 'self'", headers["Content-Security-Policy"])
        self.assertIn("Testprojekt", body)

    def test_changes_need_the_own_origin(self):
        self.login()
        form = {"do": "config.set", "scope": "", "name": "read_guard", "value": "off"}
        self.assertEqual(self.call("POST", "/ui/action", form, origin=False)[0], 403)
        self.assertTrue(config.load(None).enabled("read_guard"))
        status, headers, _ = self.call("POST", "/ui/action", form)
        self.assertEqual(status, 303)
        self.assertFalse(config.load(None).enabled("read_guard"))

    def test_settings_save_without_reload_and_reset(self):
        self.login()
        status, _, body = self.call("GET", "/ui/settings")
        self.assertIn("Stop when idle after", body)                     # readable names, not only keys
        self.assertNotIn("team_sync", body)                              # hidden until the team server exists
        status, headers, body = self.call("POST", "/ui/action", {"do": "config.set", "scope": "", "name": "daemon.idle_minutes",
                                                                 "value": "31", "ajax": "1"})
        self.assertEqual((status, json.loads(body)["source"]), (200, "global"))
        self.assertEqual(config.load(None).get("daemon", "idle_minutes"), 31)
        status, _, body = self.call("POST", "/ui/action", {"do": "config.set", "scope": "", "name": "delta_reads", "ajax": "1"})
        self.assertFalse(config.load(None).enabled("delta_reads"))       # an unticked switch sends no value: off
        status, _, body = self.call("POST", "/ui/action", {"do": "config.unset", "scope": "", "name": "daemon.idle_minutes", "ajax": "1"})
        self.assertTrue(json.loads(body)["ok"])
        self.assertEqual(config.load(None).get("daemon", "idle_minutes"), 30)
        self.assertEqual(config.load(None).source("daemon", "idle_minutes"), "default")
        status, _, body = self.call("POST", "/ui/action", {"do": "config.set", "scope": "", "name": "daemon.idle_minutes",
                                                           "value": "viele", "ajax": "1"})
        self.assertEqual(status, 400)

    def test_foreign_host_is_refused(self):
        conn = http.client.HTTPConnection("127.0.0.1", paths.port(), timeout=10)
        conn.request("GET", "/ui/", headers={"Host": "evil.example"})
        self.assertEqual(conn.getresponse().status, 403)
        conn.close()

    def test_every_page_renders(self):
        self.login()
        for path in ("/ui/", f"/ui/project/{self.pid}", "/ui/memory", f"/ui/memory?scope={self.pid}",
                     "/ui/stats", "/ui/settings", f"/ui/settings?scope={self.pid}", "/ui/static/app.css",
                     "/ui/static/vendor/htmx.min.js", "/ui/part/sessions", "/ui/part/discover?days=1"):
            status, _, body = self.call("GET", path)
            self.assertEqual(status, 200, f"{path}: {body[:300]}")
        self.assertEqual(self.call("GET", "/ui/static/../../lib/codeparsec/__init__.py")[0], 404)
        self.assertEqual(self.call("GET", f"/ui/graph/{self.pid}")[0], 404)                 # the code graph view is gone
        _, _, page_ = self.call("GET", "/ui/")
        self.assertRegex(page_, r'/ui/static/app\.css\?v=\d+')                       # a new version gets a new address

    def test_memory_is_edited_and_forgotten(self):
        self.run_cli("memory", "add", "--type", "convention", "Line endings always LF.")
        self.login()
        _, _, body = self.call("GET", f"/ui/memory?scope={self.pid}")
        self.assertIn("Line endings always LF.", body)
        from codeparsec.engine.memory import entries as en
        ctx = self.engine.memory_context(str(self.work))
        entry = next(x for x in en.snapshot(ctx).live() if "Line endings" in x.text)
        status, headers, _ = self.call("POST", "/ui/action", {"do": "memory.update", "scope": self.pid, "id": entry.id,
                                                              "text": "Line endings always LF, also in scripts.", "type": "convention"})
        self.assertEqual(status, 303)
        self.assertIn("/ui/memory?scope=", unquote(headers["Location"]))
        _, _, body = self.call("GET", f"/ui/memory?scope={self.pid}")
        self.assertIn("also in scripts", body)
        updated = next(x for x in en.snapshot(ctx).live() if "Line endings" in x.text)
        self.assertEqual((updated.text, updated.kind), ("Line endings always LF, also in scripts.", "convention"))

    def test_rewrite_hook_says_nothing_when_nothing_changes(self):
        # An empty object made the desktop app report "a hook gave no usable answer"; no output is the clean answer.
        for session in ("s1", "unknown"):
            conn = http.client.HTTPConnection("127.0.0.1", paths.port(), timeout=10)
            conn.request("POST", "/hook/PreToolUseRewrite", body=json.dumps({"session_id": session, "tool_name": "Bash",
                         "cwd": str(self.work), "tool_input": {"command": "ls"}}), headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            self.assertEqual((resp.status, resp.read()), (200, b""), session)
            conn.close()

    def test_project_rename_and_delete(self):
        self.login()
        self.call("POST", "/ui/action", {"do": "project.rename", "pid": self.pid, "name": "Renamed project"})
        self.assertEqual(self.engine.registry.projects[self.pid].name, "Renamed project")
        status, headers, _ = self.call("POST", "/ui/action", {"do": "project.delete", "pid": self.pid, "confirm": "wrong"})
        self.assertIn(self.pid, self.engine.registry.projects)
        status, headers, _ = self.call("POST", "/ui/action", {"do": "project.delete", "pid": self.pid, "confirm": "Renamed project"})
        self.assertEqual((status, headers["Location"].split("?", 1)[0]), (303, "/ui/"))
        # The running session finds the marker file at once and creates the project again, as the CLI documents.
        self.assertEqual(self.engine.registry.projects.get(self.pid, None) is None or
                         self.engine.registry.projects[self.pid].name != "Renamed project", True)


if __name__ == "__main__":
    unittest.main()
