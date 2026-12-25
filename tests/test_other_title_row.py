from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lol_assistant.meta import DATA_DIR, MetaRepository  # noqa: E402
from lol_assistant.selection_auto import (  # noqa: E402
    OTHER_SCREEN_EVIDENCE_MAX_AGE,
    other_screen_evidence_fresh,
)
from lol_assistant.state import OfferInfo, SharedState  # noqa: E402
from lol_assistant.vision import (  # noqa: E402
    AugmentVision,
    TITLE_ROI,
    TitleCell,
    find_other_title_row,
)

# 2026-12-25 22:34:54.971 实机帧的OCR文字、置信度和归一化中心。
ATTRIBUTE_CELLS = [
    TitleCell("技能急速碎片", 0.996, 0.3084, 0.4112),
    TitleCell("法术强度碎片", 0.996, 0.5000, 0.4112),
    TitleCell("坚不可摧碎片", 0.996, 0.6914, 0.4116),
    TitleCell("属性锻造器", 0.985, 0.3080, 0.4349),
    TitleCell("属性锻造器", 0.996, 0.4998, 0.4349),
    TitleCell("属性锻造器", 0.954, 0.6912, 0.4349),
]
ATTRIBUTE_TITLES = ("技能急速碎片", "法术强度碎片", "坚不可摧碎片")


def _rows(cells, frame_size=(2560, 1440), roi_shape=(93, 1792)):
    """把归一化标题格转换成 RapidOCR 的放大后文字框，供 _recognize 离线回放。"""
    rx, ry, rw, rh = TITLE_ROI
    h, w = roi_shape[:2]
    scale = 2.0  # 1792 * 2 = 3584 = OCR_TARGET_WIDTH
    rows = []
    for cell in cells:
        cx = ((cell.gx - rx) / rw) * w * scale
        cy = ((cell.gy - ry) / rh) * h * scale
        box = [[cx - 30, cy - 8], [cx + 30, cy - 8], [cx + 30, cy + 8], [cx - 30, cy + 8]]
        rows.append([box, cell.text, cell.score])
    return rows


def _vision_returning(rows):
    vision = object.__new__(AugmentVision)  # 跳过 RapidOCR 模型加载，只测识别后处理。
    vision.meta = MetaRepository(DATA_DIR)
    vision.ocr = lambda *args, **kwargs: (rows, None)
    return vision


class OtherTitleRowDetectionTests(unittest.TestCase):
    def test_real_attribute_row_is_evidence_despite_one_weak_augment_match(self):
        meta = MetaRepository(DATA_DIR)
        # 实测模糊匹配的误命中：属性标题“坚不可摧碎片”会弱匹配到海克斯“坚不可破”。
        matched_id, matched_score = meta.match_augment_text("坚不可摧碎片")
        self.assertEqual(matched_id, 3265)
        self.assertLess(matched_score, 0.90)
        self.assertEqual(meta.match_augment_text("技能急速碎片")[0], None)
        self.assertEqual(meta.match_augment_text("法术强度碎片")[0], None)
        # 行内只算一次弱误配，达不到“至少两张不同海克斯”的候选门槛；整行仍是后续界面证据。
        self.assertEqual(find_other_title_row(ATTRIBUTE_CELLS), ATTRIBUTE_TITLES)

    def test_labels_low_confidence_and_incomplete_rows_are_not_evidence(self):
        labels_only = [
            TitleCell("伤害", 0.99, 0.3080, 0.4349),
            TitleCell("复原力", 0.99, 0.4998, 0.4349),
            TitleCell("功能", 0.99, 0.6912, 0.4349),
        ]
        self.assertEqual(find_other_title_row(labels_only), ())
        low_confidence = [TitleCell(c.text, 0.70, c.gx, c.gy) for c in ATTRIBUTE_CELLS[:3]]
        self.assertEqual(find_other_title_row(low_confidence), ())
        two_columns = ATTRIBUTE_CELLS[:2]
        self.assertEqual(find_other_title_row(two_columns), ())
        repeated = [TitleCell("属性锻造器", 0.99, c.gx, 0.4112) for c in ATTRIBUTE_CELLS[:3]]
        self.assertEqual(find_other_title_row(repeated), ())

    def test_shop_row_and_non_card_layout_are_not_evidence(self):
        # 实机商店帧：OCR置信度很高，但位置偏低、间距不均匀，还混有纯数字价格。
        shop = [
            TitleCell("yuu", 0.922, 0.2655, 0.3811),
            TitleCell("核心装备", 0.997, 0.2730, 0.4197),
            TitleCell("500", 0.999, 0.5898, 0.4204),
            TitleCell("500", 0.999, 0.6544, 0.4204),
            TitleCell("100", 0.998, 0.7186, 0.4200),
        ]
        self.assertEqual(find_other_title_row(shop), ())
        # 即使挪到标题行高度，非等距的商店式布局也不能冒充三张卡牌标题。
        unbalanced = [
            TitleCell("核心装备", 0.997, 0.2730, 0.4112),
            TitleCell("攻击速度", 0.999, 0.5898, 0.4112),
            TitleCell("法术强度", 0.998, 0.7186, 0.4112),
        ]
        self.assertEqual(find_other_title_row(unbalanced), ())
        numeric = [
            TitleCell("500", 0.999, 0.3084, 0.4112),
            TitleCell("600", 0.999, 0.5000, 0.4112),
            TitleCell("700", 0.999, 0.6914, 0.4112),
        ]
        self.assertEqual(find_other_title_row(numeric), ())

    def test_recognize_attribute_frame_has_no_offer_but_exposes_evidence(self):
        vision = _vision_returning(_rows(ATTRIBUTE_CELLS))
        obs = vision._recognize(np.zeros((93, 1792, 3), dtype=np.uint8), (2560, 1440))
        self.assertEqual(obs.names, ())
        self.assertEqual(obs.ids, ())
        self.assertEqual(obs.other_title_row, ATTRIBUTE_TITLES)
        self.assertIn("属性锻造器", obs.raw_texts)

    def test_recognize_normal_offer_and_recognized_new_batch_never_yield_evidence(self):
        normal = [
            TitleCell("升级：耀光", 0.997, 0.3088, 0.4119),
            TitleCell("自然即是治愈", 0.990, 0.4998, 0.4116),
            TitleCell("将他们放倒倒倒", 0.976, 0.6914, 0.4112),
            TitleCell("伤害", 0.94, 0.3084, 0.4346),
            TitleCell("复原力", 0.98, 0.5002, 0.4346),
            TitleCell("功能", 0.95, 0.6911, 0.4342),
        ]
        obs = _vision_returning(_rows(normal))._recognize(
            np.zeros((93, 1792, 3), dtype=np.uint8), (2560, 1440))
        self.assertEqual(obs.ids, (1996, 2043, 3116))
        self.assertEqual(obs.other_title_row, ())
        # 换一批后只要三张都能认出，就是新的合格候选组，不产生后续界面证据。
        new_batch = [
            TitleCell("夜狩", 0.99, 0.3088, 0.4119),
            TitleCell("超强大脑", 0.99, 0.4998, 0.4116),
            TitleCell("生机迸发", 0.99, 0.6914, 0.4112),
        ]
        obs = _vision_returning(_rows(new_batch))._recognize(
            np.zeros((93, 1792, 3), dtype=np.uint8), (2560, 1440))
        self.assertEqual(len(obs.ids), 3)
        self.assertEqual(obs.other_title_row, ())

    def test_single_strong_augment_match_suppresses_evidence(self):
        # OCR只读出一张新海克斯、另两张没认出时，不能把这一行当成后续属性界面而错记上一轮。
        cells = [
            TitleCell("夜狩", 0.99, 0.3088, 0.4119),
            TitleCell("技能急速碎片", 0.99, 0.4998, 0.4116),
            TitleCell("法术强度碎片", 0.99, 0.6914, 0.4112),
        ]
        obs = _vision_returning(_rows(cells))._recognize(
            np.zeros((93, 1792, 3), dtype=np.uint8), (2560, 1440))
        self.assertEqual(obs.names, ())
        self.assertEqual(obs.other_title_row, ())


class OtherTitleEvidenceStateTests(unittest.TestCase):
    def test_evidence_is_fresh_only_within_current_round_and_ttl(self):
        titles = ATTRIBUTE_TITLES
        self.assertTrue(other_screen_evidence_fresh(titles, 99.9, 90.0, 100.0))
        self.assertTrue(other_screen_evidence_fresh(titles, 100.0 - OTHER_SCREEN_EVIDENCE_MAX_AGE, 90.0, 100.0))
        self.assertFalse(other_screen_evidence_fresh(titles, 100.0 - OTHER_SCREEN_EVIDENCE_MAX_AGE - 0.01, 90.0, 100.0))
        self.assertFalse(other_screen_evidence_fresh(titles, 89.9, 90.0, 100.0))
        self.assertFalse(other_screen_evidence_fresh((), 99.9, 90.0, 100.0))

    def test_shared_state_evidence_is_cleared_by_valid_offer_and_explicit_clear(self):
        st = SharedState(runtime_file=None, restore_recent=False)
        st.set_other_title_row(ATTRIBUTE_TITLES)
        titles, at = st.other_title_row_evidence()
        self.assertEqual(titles, ATTRIBUTE_TITLES)
        self.assertGreater(at, 0.0)
        offer = OfferInfo(names=("夜狩", "超强大脑", "生机迸发"), ids=(1, 2, 3),
                          scores=(0.99, 0.99, 0.99), captured_at=0.0, ocr_ms=0, detected_count=3)
        st.set_offer(offer)
        self.assertEqual(st.other_title_row_evidence(), ((), 0.0))
        st.set_other_title_row(ATTRIBUTE_TITLES)
        st.clear_other_title_row()
        self.assertEqual(st.other_title_row_evidence(), ((), 0.0))


if __name__ == "__main__":
    unittest.main()
