"""Bare role codes used by hostlist and ratings must resolve to normal portraits."""
import json
from pathlib import Path
import unittest


class NormalCharacterPortraitTest(unittest.TestCase):
    def test_all_base_roles_have_unique_normal_portrait_aliases(self):
        folder = Path(__file__).resolve().parents[1] / "src/SokuMod"
        entries = json.loads((folder / "assets/emotes/list.json").read_text(encoding="utf-8"))
        codes = ("reimu marisa sakuya alice patchouli youmu remilia yuyuko yukari suika "
                 "reisen aya komachi iku tenshi sanae cirno meiling utsuho suwako").split()
        for code in codes:
            with self.subTest(character=code):
                matches = [entry for entry in entries if code in entry["alias"]]
                self.assertEqual(1, len(matches))
                self.assertEqual("assets/emotes/normal/" + code + ".png", matches[0]["path"])
                self.assertTrue((folder / matches[0]["path"]).is_file())


if __name__ == "__main__":
    unittest.main()
