"""Pointers to the data and the diff reader that the prompt hook gives, each once per session."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "lib"))

from codeparsec.core import config  # noqa: E402
from codeparsec.engine import hooks  # noqa: E402


class PatternTest(unittest.TestCase):
    def hints(self, prompt, given=None, cfg=None):
        return hooks.reader_hints(cfg or config.Config(config.copy.deepcopy(config.DEFAULTS)), prompt, set() if given is None else given)

    def test_unity_files_get_the_data_reader(self):
        for prompt in ("Drei Fragen zur Unity-Szene Assets/Scenes/Warehouse.unity.",
                       "Welche Felder überschreibt die Prefab-Instanz Forklift_Night?",
                       "Schau in Assets/Prefabs/Door.prefab nach dem Collider."):
            got = self.hints(prompt)
            self.assertEqual(len(got), 1, prompt)
            self.assertIn("codeparsec data", got[0])

    def test_commit_review_and_comparison_get_the_diff_reader(self):
        for prompt in ("Sieh dir den letzten Commit dieses Repositorys an (HEAD) und mach ein Review.",
                       "Vergleiche die Stände v1.0 und v1.1 dieses Repositorys (das sind Tags).",
                       "Was hat sich seit gestern im Branch geändert?",
                       "Please review the last commit.", "What changed between the two releases?"):
            got = self.hints(prompt)
            self.assertEqual(len(got), 1, prompt)
            self.assertIn("codeparsec diff", got[0])

    def test_other_prompts_get_nothing(self):
        for prompt in ("data/shipments_export.json ist ein Export aus dem Versandsystem. Wie viele Sendungen enthält die Liste?",
                       "data/stock_movements.csv enthält Lagerbewegungen. Wie viele Zeilen haben den Status rejected?",
                       "Behebe den Fehler in ReleaseExpiredReservations mit der kleinstmöglichen Änderung.",
                       "Führe python tools/build.py aus und sag mir, warum der Build fehlschlägt."):
            self.assertEqual(self.hints(prompt), [], prompt)

    def test_once_per_session_and_per_reader(self):
        given = set()
        self.assertEqual(len(self.hints("Assets/Scenes/A.unity und der letzte Commit", given)), 2)
        self.assertEqual(given, {"data", "diff"})
        self.assertEqual(self.hints("Assets/Scenes/B.unity und der letzte Commit", given), [])

    def test_switched_off_reader_is_not_mentioned(self):
        values = config.copy.deepcopy(config.DEFAULTS)
        values["switches"]["data_reader"] = False
        cfg = config.Config(values)
        self.assertEqual(self.hints("Assets/Scenes/A.unity", cfg=cfg), [])
        self.assertEqual(len(self.hints("Review für den letzten Commit", cfg=cfg)), 1)

    def test_hints_stay_short(self):
        for text in hooks.READER_HINTS.values():
            self.assertLess(len(text), 400)


from test_phase2 import Base  # noqa: E402


class HookTest(Base):
    def test_prompt_hook_gives_the_pointer_once_and_again_after_a_compaction(self):
        self.start("s1")
        prompt = "Drei Fragen zur Unity-Szene Assets/Scenes/Warehouse.unity: welche Objekte tragen DockGate?"
        self.assertIn("codeparsec data", self.prompt("s1", prompt))
        self.assertNotIn("codeparsec data", self.prompt("s1", prompt))
        self.start("s1", source="compact")
        self.assertIn("codeparsec data", self.prompt("s1", prompt))


if __name__ == "__main__":
    unittest.main()
