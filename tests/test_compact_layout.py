from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lol_assistant.compact_layout import (  # noqa: E402
    COMPACT_SAFETY_GAP,
    blue_button_roi,
    brightness_sampling_rect,
    compact_rect_safe,
    compact_scale,
    compact_width,
    detection_obstacles,
    expand_rect,
    four_card_slots,
    intersect_area,
    intersect_rect,
    nearest_safe_position,
    ocr_title_band,
    three_card_slots,
)
from lol_assistant.display_layout import Monitor  # noqa: E402
from lol_assistant.ui import CoachWindow  # noqa: E402


class CompactGeometryTests(unittest.TestCase):
    def setUp(self):
        self.game = (0, 0, 1920, 1080)
        self.work = (0, 0, 1920, 1040)
        self.monitor = Monitor(self.game, self.work, True)

    def test_1920_detection_rectangles_match_current_algorithms(self):
        self.assertEqual(ocr_title_band(self.game), (288, 405, 1632, 475))
        self.assertEqual(blue_button_roi(self.game), (748, 756, 1171, 928))
        self.assertEqual(three_card_slots(self.game), ((467, 285, 722, 660), (831, 285, 1086, 660),
                                                       (1195, 285, 1450, 660)))
        self.assertEqual(four_card_slots(self.game), ((280, 285, 535, 660), (649, 285, 904, 660),
                                                      (1016, 285, 1271, 660), (1383, 285, 1638, 660)))
        self.assertEqual(brightness_sampling_rect(self.game), (280, 285, 1638, 660))

    def test_four_card_slots_scale_with_client_geometry_and_use_gx_centers(self):
        game_2k = (0, 0, 2560, 1440)
        four = four_card_slots(game_2k)
        self.assertEqual(four, ((374, 380, 714, 880), (865, 380, 1205, 880),
                                (1354, 380, 1694, 880), (1845, 380, 2185, 880)))
        # 四卡中心与实测标题中心对齐（容差来自整数像素取整）。
        for (left, _t, right, _b), gx in zip(four, (0.212626, 0.404561, 0.595615, 0.787198)):
            self.assertAlmostEqual((left + right) / 2, gx * 2560, delta=1.0)

    def test_intersection_is_positive_area_only(self):
        self.assertEqual(intersect_rect((0, 0, 10, 10), (9, 9, 20, 20)), (9, 9, 10, 10))
        self.assertIsNone(intersect_rect((0, 0, 10, 10), (10, 0, 20, 10)))
        self.assertEqual(intersect_area((0, 0, 10, 10), (5, 5, 20, 20)), 25)

    def test_compact_size_scales_by_game_height_not_system_dpi(self):
        # 1080p与完整面板同宽464；2K/4K保持同样比例随游戏画面高度放大。
        self.assertEqual(compact_width(self.monitor, compact_scale(self.monitor, self.game)), 464)
        monitor_2k = Monitor((0, 0, 2560, 1440), (0, 0, 2560, 1392), True)
        self.assertEqual(compact_width(monitor_2k, compact_scale(monitor_2k, (0, 0, 2560, 1440))), 619)
        monitor_4k = Monitor((0, 0, 3840, 2160), (0, 0, 3840, 2112), True)
        self.assertEqual(compact_width(monitor_4k, compact_scale(monitor_4k, (0, 0, 3840, 2160))), 928)

    def test_top_panel_at_1080_avoids_ocr_blue_and_brightness(self):
        obstacles = detection_obstacles(self.game)
        rect = (60, 6, 1860, 274)
        self.assertTrue(compact_rect_safe(rect, self.work, obstacles, COMPACT_SAFETY_GAP))
        self.assertTrue(compact_rect_safe((60, 6, 1860, 277), self.work, obstacles, 8))
        # 伸进亮度采样区/OCR带/蓝按钮区都必须被拒绝。
        self.assertFalse(compact_rect_safe((60, 6, 1860, 280), self.work, obstacles, 8))
        self.assertFalse(compact_rect_safe((60, 200, 1860, 470), self.work, obstacles, 8))
        self.assertFalse(compact_rect_safe((60, 700, 1860, 1000), self.work, obstacles, 8))
        # 超出工作区底部同样不允许。
        self.assertFalse(compact_rect_safe((60, 800, 1860, 1044), self.work, obstacles, 8))

    def test_expand_rect_and_old_right_side_position_are_relocated_to_safe_top(self):
        obstacles = detection_obstacles(self.game)
        self.assertEqual(expand_rect((10, 20, 30, 40), 8), (2, 12, 38, 48))
        # 旧完整面板保存的右侧位置x=1439,y=58不适用于1800宽面板：最近安全点为顶部。
        pos = nearest_safe_position(1439, 58, 1800, 268, self.work, obstacles, 8, step=1)
        self.assertIsNotNone(pos)
        x, y = pos
        self.assertLessEqual(x + 1800, 1920)
        self.assertLessEqual(y + 268, 277)
        self.assertTrue(compact_rect_safe((x, y, x + 1800, y + 268), self.work, obstacles, 8))

    def test_no_position_when_requested_height_cannot_fit_above_slots(self):
        obstacles = detection_obstacles(self.game)
        self.assertIsNone(nearest_safe_position(60, 6, 1800, 300, self.work, obstacles, 8, step=1))
        # 窄面板还可放在左右两侧；宽面板放不下时明确返回None，交给UI记录而不是假装安全。
        narrow = nearest_safe_position(1600, 400, 250, 300, self.work, obstacles, 8, step=1)
        self.assertIsNotNone(narrow)
        x, y = narrow
        self.assertTrue(compact_rect_safe((x, y, x + 250, y + 300), self.work, obstacles, 8))

    def test_464px_panel_fits_bottom_left_between_brightness_and_taskbar(self):
        obstacles = detection_obstacles(self.game)
        # 464px比顶部安全带高，宽面板落在游戏左下方：亮度采样区下方、蓝按钮区左侧。
        pos = nearest_safe_position(48, self.work[3] - 361 - 8, 464, 361, self.work, obstacles, 8, step=1)
        self.assertIsNotNone(pos)
        x, y = pos
        rect = (x, y, x + 464, y + 361)
        self.assertTrue(compact_rect_safe(rect, self.work, obstacles, 8))
        self.assertLessEqual(rect[2], 748)  # 位于蓝按钮区（从x=748开始）左侧。
        self.assertGreaterEqual(rect[1], 660 + 8)
        self.assertLessEqual(rect[3], self.work[3] - 8)

    def test_free_drop_snaps_to_nearest_safe_place_not_fixed_left_corner(self):
        obstacles = detection_obstacles(self.game)
        # 松手时已合法：保持在用户放下位置，不强制吸回默认角落。
        self.assertEqual(nearest_safe_position(1300, 700, 464, 319, self.work, obstacles, 8), (1300, 700))
        self.assertEqual(nearest_safe_position(1200, 700, 464, 319, self.work, obstacles, 8), (1200, 700))
        # 落在蓝按钮区：最近的是右下安全区，而不是默认左下。
        self.assertEqual(nearest_safe_position(900, 760, 464, 299, self.work, obstacles, 8, step=1), (1179, 741))
        # 落在左侧亮度采样区上：向下吸附到最近左下位置，保持用户选择的大致x。
        self.assertEqual(nearest_safe_position(100, 500, 464, 319, self.work, obstacles, 8, step=1), (100, 668))
        # 拖出工作区右缘：吸附回可完全显示的最右位置。
        self.assertEqual(nearest_safe_position(1600, 700, 464, 319, self.work, obstacles, 8, step=1), (1456, 700))


def _stub_window(**overrides) -> CoachWindow:
    win = CoachWindow.__new__(CoachWindow)
    fields = {"_same_screen": True, "always_show": False, "collapsed": False, "_last_rev": -1,
              "_compact_tab": "offer"}
    fields.update(overrides)
    for key, value in fields.items():
        setattr(win, key, value)
    return win


class CompactModeStateTests(unittest.TestCase):
    def test_single_screen_or_same_screen_always_uses_compact_including_demo(self):
        self.assertTrue(_stub_window(_same_screen=True)._compact_mode())
        self.assertFalse(_stub_window(_same_screen=False)._compact_mode())
        self.assertTrue(_stub_window(_same_screen=True, always_show=True)._compact_mode())

    def test_compact_minus_button_is_disabled_while_full_mode_still_collapses(self):
        compact = _stub_window(_same_screen=True, collapsed=False, _last_rev=7)
        compact._toggle_collapse()
        self.assertFalse(compact.collapsed)
        self.assertEqual(compact._last_rev, 7)
        full = _stub_window(_same_screen=False, collapsed=False, _last_rev=7)
        full._toggle_collapse()
        self.assertTrue(full.collapsed)
        self.assertEqual(full._last_rev, -1)

    def test_compact_tabs_change_only_valid_pages(self):
        win = _stub_window(_compact_tab="offer", _last_rev=5)
        win._set_compact_tab("build")
        self.assertEqual(win._compact_tab, "build")
        self.assertEqual(win._last_rev, -1)
        win._set_compact_tab("bad")
        self.assertEqual(win._compact_tab, "build")


if __name__ == "__main__":
    unittest.main()
