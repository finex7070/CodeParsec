"""Context size hint, Claude Code's auto-compact window, Markdown sections, the overwrite guard, and prompts
that are not the user's words."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "lib"))

from codeparsec.core import config, paths  # noqa: E402
from codeparsec.engine import context, guard, hooks  # noqa: E402
from codeparsec.engine.code import outline  # noqa: E402
from codeparsec.engine.state import Engine  # noqa: E402


class TempHome(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self.addCleanup(self._tmp.cleanup)
        for patcher in (mock.patch.dict(os.environ, {"CODEPARSEC_HOME": str(self.tmp / "home"),
                                                     "CLAUDE_CONFIG_DIR": str(self.tmp / "claude")}),
                        mock.patch.object(Path, "home", lambda: self.tmp / "userhome")):
            patcher.start()
            self.addCleanup(patcher.stop)
        (self.tmp / "userhome").mkdir()
        paths.ensure_dir(paths.data_home())


def _transcript(path: Path, sizes: list[int], sidechain_last: int | None = None) -> None:
    lines = [json.dumps({"type": "user", "message": {"content": "hi"}})]
    for n in sizes:
        lines.append(json.dumps({"type": "assistant", "message": {"usage": {
            "input_tokens": 10, "cache_read_input_tokens": n - 110, "cache_creation_input_tokens": 100}}}))
    if sidechain_last:
        lines.append(json.dumps({"type": "assistant", "isSidechain": True,
                                 "message": {"usage": {"input_tokens": sidechain_last}}}))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class ContextHintTest(TempHome):
    def setUp(self):
        super().setUp()
        config.set_value("context", "hint_tokens", 400000, None)     # the cases below are written for these steps
        config.set_value("context", "repeat_tokens", 100000, None)

    def test_defaults_hint_from_300k_every_50k(self):
        cfg = config.DEFAULTS["context"]
        self.assertEqual((cfg["hint_tokens"], cfg["repeat_tokens"], cfg["compact_tokens"]), (300000, 50000, 400000))
        self.assertEqual(context.hint_mark(370000, 300000, 50000), 350000)

    def test_reads_the_last_main_thread_call(self):
        t = self.tmp / "t.jsonl"
        _transcript(t, [5000, 420000], sidechain_last=999)
        self.assertEqual(context.current_tokens(str(t)), 420000)
        self.assertIsNone(context.current_tokens(str(self.tmp / "missing.jsonl")))

    def test_stop_hints_once_and_again_after_compaction(self):
        engine = Engine()
        engine.register("s1", str(self.tmp))
        t = self.tmp / "t.jsonl"
        data = {"session_id": "s1", "cwd": str(self.tmp), "transcript_path": str(t)}
        _transcript(t, [399000])
        self.assertEqual(hooks.stop(engine, data), {})
        _transcript(t, [401000])
        out = hooks.stop(engine, data)
        self.assertIn("401k", out["systemMessage"])
        self.assertIn("/compact", out["systemMessage"])
        self.assertEqual(hooks.stop(engine, data), {})          # once
        _transcript(t, [390000])                                 # a small dip is no compaction
        self.assertEqual(hooks.stop(engine, data), {})
        _transcript(t, [410000])
        self.assertEqual(hooks.stop(engine, data), {})
        sub = self.tmp / "sub.jsonl"
        _transcript(sub, [20000])                                # a subagent's stop does not re-arm
        self.assertEqual(hooks.stop(engine, {**data, "transcript_path": str(sub), "agent_id": "a1"}), {})
        self.assertEqual(hooks.stop(engine, data), {})
        _transcript(t, [60000])                                  # compacted
        self.assertEqual(hooks.stop(engine, data), {})
        _transcript(t, [450000])
        self.assertIn("systemMessage", hooks.stop(engine, data))

    def _marks(self, sizes):
        engine = Engine()
        engine.register("s1", str(self.tmp))
        t = self.tmp / "t.jsonl"
        hinted = []
        for n in sizes:
            _transcript(t, [n])
            if hooks.stop(engine, {"session_id": "s1", "cwd": str(self.tmp), "transcript_path": str(t)}):
                hinted.append(n)
        return hinted

    def test_hint_repeats_at_every_further_step(self):
        self.assertEqual(self._marks([430000, 499000, 501000, 490000, 510000, 750000, 790000, 800000]),
                         [430000, 501000, 750000, 800000])

    def test_step_is_configurable_and_zero_means_once(self):
        config.set_value("context", "repeat_tokens", 50000, None)
        self.assertEqual(self._marks([400000, 449000, 450000]), [400000, 450000])
        config.set_value("context", "repeat_tokens", 0, None)
        self.assertEqual(self._marks([400000, 600000, 900000]), [400000])

    def test_next_user_prompt_tells_the_model_once(self):
        for switch in ("sessions", "memory"):          # keeps databases closed for the cleanup
            config.set_value("switches", switch, False, None)
        engine = Engine()
        engine.register("s1", str(self.tmp))
        t = self.tmp / "t.jsonl"
        _transcript(t, [430000])
        hooks.stop(engine, {"session_id": "s1", "cwd": str(self.tmp), "transcript_path": str(t)})
        notice = {"session_id": "s1", "cwd": str(self.tmp), "prompt": "<task-notification>x</task-notification>"}
        self.assertEqual(hooks.user_prompt_submit(engine, notice), {})       # waits for the user's own prompt
        out = hooks.user_prompt_submit(engine, {"session_id": "s1", "cwd": str(self.tmp), "prompt": "weiter"})
        text = out["hookSpecificOutput"]["additionalContext"]
        self.assertTrue(text.startswith("CodeParsec: context 430k tokens. End reply with one line"), text)
        again = hooks.user_prompt_submit(engine, {"session_id": "s1", "cwd": str(self.tmp), "prompt": "weiter"})
        self.assertNotIn("430k", json.dumps(again))

    def test_threshold_zero_never_hints(self):
        config.set_value("context", "hint_tokens", 0, None)
        engine = Engine()
        engine.register("s1", str(self.tmp))
        t = self.tmp / "t.jsonl"
        _transcript(t, [900000])
        self.assertEqual(hooks.stop(engine, {"session_id": "s1", "cwd": str(self.tmp), "transcript_path": str(t)}), {})


class CompactWindowTest(TempHome):
    def test_writes_global_and_per_model_values_with_backup(self):
        folder = self.tmp / "claude"
        folder.mkdir()
        (folder / "settings.json").write_text(json.dumps({
            "model": "opus[1m]", "modelSettings": {"claude-opus-5-5": {"autoCompactWindow": 1000000, "x": 1}}}),
            encoding="utf-8")
        msg = context.apply_compact_window(700000)
        self.assertIn("700,000", msg)
        data = json.loads((folder / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(data["autoCompactWindow"], 700000)
        self.assertEqual(data["modelSettings"]["claude-opus-5-5"], {"autoCompactWindow": 700000, "x": 1})
        self.assertEqual(data["model"], "opus[1m]")
        self.assertTrue((folder / "settings.json.codeparsec.bak").exists())
        self.assertIn("already", context.apply_compact_window(700000))

    def test_zero_leaves_settings_alone_and_small_values_are_refused(self):
        self.assertIn("left alone", context.apply_compact_window(0))
        self.assertFalse((self.tmp / "claude" / "settings.json").exists())
        with self.assertRaises(ValueError):
            context.apply_compact_window(50000)

    def _first_start(self, settings):
        os.environ.pop("CODEPARSEC_HOME")                    # restored by the patcher; Path.home() is the temp folder
        file = self.tmp / "claude" / "settings.json"
        file.parent.mkdir(exist_ok=True)
        file.write_text(json.dumps(settings), encoding="utf-8")
        line = context.apply_on_install()
        return line, json.loads(file.read_text(encoding="utf-8")), file

    def test_first_start_applies_it_once(self):
        line, data, file = self._first_start({"modelSettings": {"a": {"autoCompactWindow": 1000000}, "b": {"autoCompactWindow": 200000},
                                                                "c": {"autoCompactWindow": "auto"}}})
        self.assertIn("400k", line)
        self.assertNotIn("autoCompactWindow", data)                # unset: that is Claude Code's auto already
        self.assertEqual([m["autoCompactWindow"] for m in data["modelSettings"].values()], [400000, 200000, "auto"])
        file.write_text(json.dumps({"autoCompactWindow": 900000}), encoding="utf-8")      # the user's later choice stays
        self.assertEqual(context.apply_on_install(), "")
        self.assertEqual(json.loads(file.read_text(encoding="utf-8")), {"autoCompactWindow": 900000})

    def test_first_start_without_any_window_changes_nothing(self):
        line, data, file = self._first_start({"theme": "dark"})
        self.assertEqual((line, data), ("", {"theme": "dark"}))
        self.assertFalse(file.with_name("settings.json.codeparsec.bak").exists())

    def test_first_start_keeps_a_smaller_window_and_is_silent(self):
        line, data, _ = self._first_start({"autoCompactWindow": 300000})
        self.assertEqual((line, data), ("", {"autoCompactWindow": 300000}))

    def test_first_start_does_nothing_with_a_moved_data_folder(self):
        self.assertEqual(context.apply_on_install(), "")
        self.assertFalse((self.tmp / "claude" / "settings.json").exists())

    def test_config_set_applies_it(self):
        from codeparsec.engine import commands
        engine = Engine()
        code, text = commands.cmd_config(engine, ["set", "context.compact_tokens", "600000"], str(self.tmp))
        self.assertEqual(code, 0, text)
        data = json.loads((self.tmp / "claude" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(data["autoCompactWindow"], 600000)
        self.assertNotIn("compact_tokens", (self.tmp / "home" / "config.toml").read_text(encoding="utf-8")
                         if (self.tmp / "home" / "config.toml").exists() else "")            # kept in Claude Code only
        code, text = commands.cmd_config(engine, ["show"], str(self.tmp))
        self.assertIn("context.compact_tokens = 600,000  (Claude Code settings.json)", text)
        self.assertEqual(commands.cmd_config(engine, ["set", "context.compact_tokens", "auto"], str(self.tmp))[0], 0)
        self.assertNotIn("autoCompactWindow", json.loads((self.tmp / "claude" / "settings.json").read_text(encoding="utf-8")))
        self.assertIn("auto (400k)", commands.cmd_config(engine, ["show"], str(self.tmp))[1])
        self.assertEqual(commands.cmd_config(engine, ["set", "context.compact_tokens", "50000"], str(self.tmp))[0], 1)

    def test_reading_the_window_claude_code_uses(self):
        folder = self.tmp / "claude"
        folder.mkdir()
        file = folder / "settings.json"
        self.assertEqual(context.claude_window(), (None, False))
        file.write_text(json.dumps({"autoCompactWindow": 500000}), encoding="utf-8")
        self.assertEqual(context.claude_window(), (500000, False))
        file.write_text(json.dumps({"autoCompactWindow": 500000, "modelSettings": {
            "a": {"autoCompactWindow": 600000}, "b": {"autoCompactWindow": 600000}, "c": {"autoCompactWindow": "auto"}}}),
            encoding="utf-8")
        self.assertEqual(context.claude_window(), (600000, True))          # a model's own value wins over the global one
        self.assertEqual(context.describe_window(), "600,000 (models differ)")
        context.reset_compact_window()
        self.assertEqual(json.loads(file.read_text(encoding="utf-8")), {"modelSettings": {"a": {}, "b": {}, "c": {}}})

    def test_parse_window(self):
        self.assertEqual([context.parse_window(t) for t in ("auto", "0", "600k", "600000", "600,000")],
                         [None, None, 600000, 600000, 600000])
        for bad in ("99999", "lots", "-5"):
            with self.assertRaises(ValueError):
                context.parse_window(bad)


class MarkdownTest(TempHome):
    DOC = ("# Title\n\nintro\n\n## Setup (Windows)\n\nstep one\n\n```bash\n# not a heading\n```\n\n"
           "### Details\n\nmore\n\n## Usage\n\nuse it\n\nOther\n-----\n\nsetext body\n")

    def test_sections_and_reading_one(self):
        f = self.tmp / "README.md"
        f.write_text(self.DOC, encoding="utf-8")
        parsed = outline.parse(f)
        sigs = [e.sig for e in parsed.entries]
        self.assertEqual(sigs, ["# Title", "## Setup (Windows)", "### Details", "## Usage", "## Other"])
        hit = outline.find(parsed, "Setup (Windows)")
        self.assertEqual(len(hit), 1)
        body = outline.render_symbol(parsed, hit[0], 10000)
        self.assertIn("### Details", body)
        self.assertIn("# not a heading", body)
        self.assertNotIn("## Usage", body)
        self.assertEqual(outline.find(parsed, "usage")[0].sig, "## Usage")
        self.assertEqual(outline.find(parsed, "Title/Setup (Windows)/Details")[0].sig, "### Details")

    def test_guard_turns_a_large_markdown_read_away(self):
        f = self.tmp / "TDD.md"
        f.write_text("# TDD\n" + "".join(f"## Part {i}\n" + "text " * 80 + "\n" for i in range(40)), encoding="utf-8")
        reason = guard.check(guard.GuardState(), config.load(None), "Read", {"file_path": str(f)}, str(self.tmp))
        self.assertIn("codeparsec code outline", reason)
        self.assertIn("::<Heading>", reason)


class OverwriteGuardTest(TempHome):
    def test_first_rewrite_of_a_large_file_is_turned_away_once(self):
        cfg = config.load(None)
        state = guard.GuardState()
        big = self.tmp / "Program.cs"
        big.write_text("x" * 9000, encoding="utf-8")
        reason = guard.check_overwrite(state, cfg, {"file_path": str(big)}, str(self.tmp))
        self.assertIn("Use Edit", reason)
        self.assertIsNone(guard.check_overwrite(state, cfg, {"file_path": str(big)}, str(self.tmp)))

    def test_new_and_small_files_pass(self):
        cfg = config.load(None)
        small = self.tmp / "a.cs"
        small.write_text("x" * 100, encoding="utf-8")
        self.assertIsNone(guard.check_overwrite(guard.GuardState(), cfg, {"file_path": str(small)}, str(self.tmp)))
        self.assertIsNone(guard.check_overwrite(guard.GuardState(), cfg, {"file_path": str(self.tmp / "new.cs")}, str(self.tmp)))

    def test_switch_off(self):
        config.set_value("read_guard", "overwrite", False, None)
        big = self.tmp / "Program.cs"
        big.write_text("x" * 9000, encoding="utf-8")
        self.assertIsNone(guard.check_overwrite(guard.GuardState(), config.load(None), {"file_path": str(big)}, str(self.tmp)))


class UserWordsTest(unittest.TestCase):
    def test_notices_and_command_echoes_are_not_user_words(self):
        for prompt in ("<task-notification><summary>letzte Session, mach da weiter</summary></task-notification>",
                       "<command-name>/codeparsec:open</command-name><command-message>open</command-message><command-args></command-args>",
                       "<local-command-stdout>ok</local-command-stdout>",
                       '<agent-message from="a1">[Subagent hand-back] letzte Session, mach da weiter</agent-message>',
                       "This session is being continued from a previous conversation that ran out of context."):
            self.assertEqual(hooks.user_words(prompt), "", prompt)

    def test_user_text_next_to_ide_context_stays(self):
        self.assertEqual(hooks.user_words("<ide_opened_file>The user opened a.cs</ide_opened_file> weiter wie letzte Session"),
                         "weiter wie letzte Session")


if __name__ == "__main__":
    unittest.main()
