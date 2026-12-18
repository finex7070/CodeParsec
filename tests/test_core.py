"""Tests for the core package: TOML files, settings, redaction, project identity."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "lib"))

from codeparsec.core import config, project, redaction, tomlio  # noqa: E402


class TempHome(unittest.TestCase):
    """Gives every test its own data home so nothing touches the real one."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self._old_home = os.environ.get("CODEPARSEC_HOME")
        os.environ["CODEPARSEC_HOME"] = str(self.tmp / "home")

    def tearDown(self):
        if self._old_home is None:
            os.environ.pop("CODEPARSEC_HOME", None)
        else:
            os.environ["CODEPARSEC_HOME"] = self._old_home
        self._tmp.cleanup()

    def git(self, cwd: Path, *args: str) -> str:
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid", GIT_CONFIG_GLOBAL=os.devnull)
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout.strip()

    def make_repo(self, name: str, remote: str | None = None) -> Path:
        repo = self.tmp / name
        repo.mkdir()
        self.git(repo, "init", "-q")
        (repo / "a.txt").write_text(name, encoding="utf-8")
        self.git(repo, "add", "a.txt")
        self.git(repo, "commit", "-q", "-m", "erster Commit")
        if remote:
            self.git(repo, "remote", "add", "origin", remote)
        return repo


class TomlTest(TempHome):
    def test_round_trip(self):
        data = {"none_paths": ["C:\\a\\b", "x"], "flag": True, "n": 3,
                "project": [{"id": "1", "name": 'Mit "Anführung"', "remotes": ["a/b"]}, {"id": "2", "name": "Zwei", "remotes": []}],
                "switches": {"memory": False}}
        path = self.tmp / "t.toml"
        tomlio.save(path, data)
        self.assertEqual(tomlio.load(path), data)

    def test_missing_or_broken_file_is_empty(self):
        self.assertEqual(tomlio.load(self.tmp / "fehlt.toml"), {})
        broken = self.tmp / "kaputt.toml"
        broken.write_text("das ist [kein toml", encoding="utf-8")
        self.assertEqual(tomlio.load(broken), {})


class ConfigTest(TempHome):
    def test_defaults(self):
        cfg = config.load()
        self.assertTrue(cfg.enabled("read_guard"))
        self.assertFalse(cfg.enabled("team_sync"))
        self.assertEqual(cfg.get("read_guard", "rearm_hours"), 5)

    def test_global_then_project_override(self):
        tomlio.save(Path(os.environ["CODEPARSEC_HOME"]) / "config.toml", {"switches": {"memory": False}, "read_guard": {"min_chars": 100}})
        root = self.tmp / "proj"
        tomlio.save(root / ".codeparsec" / "config.toml", {"switches": {"memory": True}})
        self.assertFalse(config.load().enabled("memory"))
        cfg = config.load(root)
        self.assertTrue(cfg.enabled("memory"))
        self.assertEqual(cfg.get("read_guard", "min_chars"), 100)

    def test_unknown_keys_and_wrong_types_are_ignored(self):
        tomlio.save(Path(os.environ["CODEPARSEC_HOME"]) / "config.toml",
                    {"switches": {"memory": "nein", "gibt_es_nicht": True}, "unbekannt": {"x": 1}})
        cfg = config.load()
        self.assertTrue(cfg.enabled("memory"))
        self.assertNotIn("gibt_es_nicht", cfg.as_dict()["switches"])

    def test_settings_of_the_removed_code_graph_are_ignored(self):
        old = {"switches": {"code_graph": True, "memory": False}, "code_graph": {"exclude": "Library", "wait_minutes": 5}}
        tomlio.save(Path(os.environ["CODEPARSEC_HOME"]) / "config.toml", old)
        tomlio.save(config.plugin_options_file(), {"switches": {"code_graph": True}})
        cfg = config.load()
        self.assertFalse(cfg.enabled("memory"))
        self.assertNotIn("code_graph", cfg.as_dict())
        self.assertNotIn("code_graph", cfg.as_dict()["switches"])
        self.assertFalse(cfg.enabled("code_graph"))
        with self.assertRaises(ValueError):
            config.parse_value("code_graph", "exclude", "x")
        self.assertTrue(config.store_plugin_options({"code_graph": True, "memory": True}))     # the stale key is dropped
        self.assertEqual(tomlio.load(config.plugin_options_file()), {"switches": {"memory": True}})


    def test_plugin_options_sit_between_defaults_and_files(self):
        self.assertTrue(config.store_plugin_options({"read_guard": False, "log_reader": False, "team_sync": True, "unsinn": True}))
        self.assertFalse(config.store_plugin_options({"read_guard": False, "log_reader": False}))        # unchanged
        cfg = config.load()
        self.assertFalse(cfg.enabled("read_guard"))
        self.assertFalse(cfg.enabled("team_sync"))                              # not offered in the dialog, so ignored
        self.assertEqual(cfg.source("switches", "read_guard"), "plugin options")
        config.set_value("switches", "read_guard", True)                          # the global file wins
        cfg = config.load()
        self.assertTrue(cfg.enabled("read_guard"))
        self.assertEqual((cfg.source("switches", "read_guard"), cfg.source("switches", "log_reader"), cfg.source("switches", "memory")),
                         ("global", "plugin options", "default"))

    def test_settings_with_fixed_words(self):
        self.assertEqual(config.load().get("memory", "auto_memory"), "replace")
        self.assertEqual(config.parse_value("memory", "auto_memory", "Mirror"), "mirror")
        self.assertEqual(config.parse_value("memory", "auto_memory", "spiegeln"), "mirror")        # earlier German value
        with self.assertRaises(ValueError):
            config.parse_value("memory", "auto_memory", "irgendwas")
        config.set_value("memory", "auto_memory", "aus")                                       # written by an earlier version
        self.assertEqual(config.load().get("memory", "auto_memory"), "off")
        tomlio.save(Path(os.environ["CODEPARSEC_HOME"]) / "config.toml", {"memory": {"auto_memory": "kaputt"}, "auto_search": {"sessions": False}})
        cfg = config.load()
        self.assertEqual(cfg.get("memory", "auto_memory"), "replace")             # an unknown word in the file is ignored
        self.assertFalse(cfg.get("auto_search", "sessions"))
        self.assertTrue(cfg.get("auto_search", "memory"))

    def test_parse_and_set_value(self):
        self.assertIs(config.parse_value("switches", "memory", "off"), False)
        self.assertIs(config.parse_value("switches", "memory", "AN"), True)
        self.assertEqual(config.parse_value("read_guard", "min_chars", "12000"), 12000)
        for bad in (("switches", "gibtsnicht", "on"), ("switches", "memory", "vielleicht"), ("read_guard", "min_chars", "viel"),
                    ("read_guard", "min_chars", "-1"), ("nix", "x", "1")):
            with self.assertRaises(ValueError):
                config.parse_value(*bad)
        root = self.tmp / "proj"
        path = config.set_value("read_guard", "min_chars", 500, root)
        self.assertEqual(path, root / ".codeparsec" / "config.toml")
        config.set_value("switches", "memory", False, root)                       # keeps the other table
        self.assertEqual(config.load(root).get("read_guard", "min_chars"), 500)
        self.assertEqual(config.load().get("read_guard", "min_chars"), 8000)


class RedactionTest(unittest.TestCase):
    def assert_masked(self, text: str, secret: str):
        out, count = redaction.redact(text)
        self.assertNotIn(secret, out, text)
        self.assertGreaterEqual(count, 1)

    def test_known_formats(self):
        self.assert_masked("key AKIAIOSFODNN7EXAMPLE end", "AKIAIOSFODNN7EXAMPLE")
        self.assert_masked("token ghp_" + "a" * 36, "ghp_" + "a" * 36)
        self.assert_masked("Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345", "abcdefghijklmnopqrstuvwxyz012345")
        self.assert_masked("postgres://admin:s3hrGeheim@db.example.org:5432/app", "s3hrGeheim")
        self.assert_masked("-----BEGIN RSA PRIVATE KEY-----\nMIIEow\nabc\n-----END RSA PRIVATE KEY-----", "MIIEow")

    def test_assignments_keep_the_key(self):
        out, count = redaction.redact('DB_PASSWORD="hunter2secret"\napi_key: abcd1234efgh\nname = "Alex"')
        self.assertEqual(count, 2)
        self.assertIn("DB_PASSWORD=", out)
        self.assertIn("api_key: ", out)
        self.assertIn('name = "Alex"', out)
        self.assertNotIn("hunter2secret", out)

    def test_harmless_text_stays(self):
        text = "password: ${DB_PASSWORD}\ntoken = null\nDie Methode GetToken() liefert den Wert.\nsecret: <redacted>"
        out, count = redaction.redact(text)
        self.assertEqual((out, count), (text, 0))


class ProjectTest(TempHome):
    def test_normalize_remote(self):
        same = {project.normalize_remote(u) for u in (
            "git@GitHub.com:acme/tool.git", "https://github.com/acme/tool", "https://user@github.com/acme/tool.git/",
            "ssh://git@github.com:22/acme/tool.git")}
        self.assertEqual(same, {"github.com/acme/tool"})

    def test_unassigned_then_new_project_writes_marker(self):
        folder = self.tmp / "ohne-git"
        folder.mkdir()
        reg = project.Registry()
        self.assertEqual(project.resolve(folder, reg).kind, "unassigned")
        res = project.assign(folder, reg, new="Alpha")
        self.assertEqual((res.kind, res.project.name, res.persisted), ("project", "Alpha", True))
        self.assertTrue(project.marker_path(folder).exists())
        again = project.resolve(folder / "tief" / "unten", project.Registry())
        self.assertEqual((again.kind, again.project.id, again.how), ("project", res.project.id, "marker"))

    def test_marker_in_subfolder_is_its_own_project(self):
        top = self.tmp / "mono"
        (top / "paket").mkdir(parents=True)
        reg = project.Registry()
        a = project.assign(top, reg, new="Oben").project
        project.write_marker(top / "paket", project.Project(id="feste-id", name="Paket"))
        res = project.resolve(top / "paket" / "src", reg)
        self.assertEqual((res.project.id, res.project.name), ("feste-id", "Paket"))      # unknown id is adopted
        self.assertIn("feste-id", project.Registry().projects)
        self.assertEqual(project.resolve(top, reg).project.id, a.id)

    def test_recognised_by_root_commit_and_marker_written(self):
        repo = self.make_repo("eins", "git@example.org:team/eins.git")
        reg = project.Registry()
        first = project.assign(repo, reg, new="Eins").project
        project.marker_path(repo).unlink()
        # A clone at another place has the same root commit.
        clone = self.tmp / "klon"
        self.git(self.tmp, "clone", "-q", str(repo), str(clone))
        res = project.resolve(clone, project.Registry())
        self.assertEqual((res.kind, res.project.id, res.how), ("project", first.id, "root-commit"))
        self.assertTrue(project.marker_path(clone).exists())

    def test_recognised_by_remote_when_history_differs(self):
        repo = self.make_repo("zwei", "https://example.org/team/zwei.git")
        reg = project.Registry()
        first = project.assign(repo, reg, new="Zwei").project
        other = self.make_repo("zwei-neu", "git@example.org:team/zwei.git")     # other root commit, same remote
        res = project.resolve(other, project.Registry())
        self.assertEqual((res.project.id, res.how), (first.id, "remote"))

    def test_none_choice_and_nearer_marker(self):
        top = self.tmp / "frei"
        (top / "sub").mkdir(parents=True)
        reg = project.Registry()
        project.assign(top, reg, none=True)
        self.assertEqual(project.resolve(top / "sub", project.Registry()).kind, "none")
        project.write_marker(top / "sub", project.Project(id="sub-id", name="Sub"))
        self.assertEqual(project.resolve(top / "sub", project.Registry()).kind, "project")
        self.assertEqual(project.resolve(top, project.Registry()).kind, "none")
        # Assigning later lifts the "no project" choice.
        project.assign(top, project.Registry(), new="Doch")
        self.assertEqual(project.resolve(top, project.Registry()).kind, "project")

    def test_assign_existing_and_errors(self):
        a, b = self.tmp / "a", self.tmp / "b"
        a.mkdir(), b.mkdir()
        reg = project.Registry()
        first = project.assign(a, reg, new="Gemeinsam").project
        self.assertEqual(project.assign(b, reg, existing="gemeinsam").project.id, first.id)
        with self.assertRaises(ValueError):
            project.assign(b, reg, new="Gemeinsam")
        with self.assertRaises(ValueError):
            project.assign(b, reg, existing="gibt es nicht")


if __name__ == "__main__":
    unittest.main()


class BootstrapTest(TempHome):
    def test_an_existing_environment_is_kept_when_only_the_packages_change(self):
        from unittest import mock
        from codeparsec.core import paths
        from codeparsec.engine import bootstrap
        venv = paths.venv_dir()
        python = bootstrap.venv_python()
        python.parent.mkdir(parents=True)
        python.write_text("")
        (venv / "pyvenv.cfg").write_text(f"home = x\nversion_info = {sys.version_info.major}.{sys.version_info.minor}.9\n")
        calls = []
        with mock.patch.object(bootstrap, "_run", side_effect=lambda cmd: calls.append(cmd)), \
                mock.patch.object(bootstrap, "has_uv", return_value=True):
            bootstrap.create()
            self.assertEqual([c[:2] for c in calls], [["uv", "pip"]])     # no `uv venv`: it would overwrite the running python.exe
            (venv / "pyvenv.cfg").write_text("version_info = 2.7.18\n")
            calls.clear()
            bootstrap.create()
            self.assertEqual([c[:2] for c in calls], [["uv", "venv"], ["uv", "pip"]])


class CacheHomeTest(TempHome):
    def test_one_cache_place_and_former_names_moved(self):
        from codeparsec.core import paths
        old_plugin_data = self.tmp / "plugin-data"
        (old_plugin_data / "archiv").mkdir(parents=True)
        (old_plugin_data / "archiv" / "0123abcd.txt").write_text("old output")
        (old_plugin_data / "sessions").mkdir()
        os.environ["CLAUDE_PLUGIN_DATA"] = str(old_plugin_data)
        try:
            self.assertEqual(paths.cache_home(), paths.data_home() / "cache")      # the same for hooks and shells
            self.assertEqual(paths.merge_former_caches(), 1)
        finally:
            del os.environ["CLAUDE_PLUGIN_DATA"]
        self.assertEqual(list(old_plugin_data.iterdir()), [])                   # emptied, left for Claude Code
        (paths.cache_home() / "archiv").mkdir()
        (paths.cache_home() / "archiv" / "4567cdef.txt").write_text("older name")
        self.assertEqual(paths.merge_former_caches(), 0)
        self.assertEqual((paths.cache_home() / "archive" / "4567cdef.txt").read_text(), "older name")
        self.assertFalse((paths.cache_home() / "archiv").exists())
        self.assertEqual((paths.cache_home() / "archive" / "0123abcd.txt").read_text(), "old output")
        (paths.data_home() / "projekte.toml").write_text("x = 1\n")
        self.assertEqual(paths.registry_file().name, "projects.toml")
        self.assertEqual(paths.registry_file().read_text(), "x = 1\n")
