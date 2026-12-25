from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lol_assistant.meta import DATA_DIR, MetaRepository  # noqa: E402


class AugmentOcrConfusionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.meta = MetaRepository(DATA_DIR)

    def test_real_missed_left_card_one_glyph_confusion_is_corrected(self):
        # 2026-12-25实局截图：OCR识别「生机迸发」的置信度0.9991，但把“迸”读成“进”。
        aid, score = self.meta.match_augment_text("生机进发")
        self.assertIsNotNone(aid)
        self.assertEqual(self.meta.augments_by_id[aid]["name"], "生机迸发")
        self.assertEqual(aid, 1401)
        self.assertAlmostEqual(score, 0.80)

    def test_exact_known_names_still_score_one(self):
        self.assertEqual(self.meta.match_augment_text("生机迸发"), (1401, 1.0))
        self.assertEqual(self.meta.match_augment_text("吸元秘术")[0], 3129)
        self.assertEqual(self.meta.match_augment_text("踢踏舞")[0], 1081)

    def test_ambiguous_one_glyph_names_are_not_guessed(self):
        # 与原字“三重射击/多重射击”都只差一个字，不能擅自选其中一个。
        self.assertEqual(self.meta.match_augment_text("二重射击"), (None, 0.0))
        # 与“更万用的瞄准镜/最万用的瞄准镜”都只差一个字，也不能猜。
        self.assertEqual(self.meta.match_augment_text("极万用的瞄准镜"), (None, 0.0))

    def test_non_augment_label_and_short_words_not_corrected_as_titles(self):
        self.assertEqual(self.meta.match_augment_text("伤害复原力"), (None, 0.0))
        self.assertEqual(self.meta.match_augment_text("功能"), (None, 0.0))
        # 三字名不做单字纠错，避免把短标签误当海克斯。
        self.assertEqual(self.meta.match_augment_text("踢踏无"), (None, 0.0))

    def test_live_title_trio_all_three_match(self):
        raw_titles = ["生机进发", "吸元秘术", "踢踏舞"]
        matched = [self.meta.match_augment_text(text) for text in raw_titles]
        names = [self.meta.augments_by_id[aid]["name"] if aid is not None else None for aid, _ in matched]
        self.assertEqual(names, ["生机迸发", "吸元秘术", "踢踏舞"])


if __name__ == "__main__":
    unittest.main()
