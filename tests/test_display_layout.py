from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lol_assistant.display_layout import (  # noqa: E402
    DEFAULT_DOCK_SIZE,
    Monitor,
    dock_position,
    enabled_monitors,
    game_client_rect,
    monitor_for_point,
    monitor_for_rect,
    screen_relation,
)
from lol_assistant.window_settings import (  # noqa: E402
    monitor_count,
)


class DisplayLayoutTests(unittest.TestCase):
    def setUp(self):
        self.primary = Monitor((0, 0, 2560, 1440), (0, 0, 2560, 1392), True)
        self.secondary = Monitor((2560, 0, 5120, 1440), (2560, 0, 5120, 1392), False)
        self.monitors = [self.primary, self.secondary]

    def test_monitor_for_point_primary_secondary_and_negative_coordinates(self):
        self.assertEqual(monitor_for_point(100, 100, self.monitors), self.primary)
        self.assertEqual(monitor_for_point(2685, 131, self.monitors), self.secondary)
        left = Monitor((-1920, 0, 0, 1080), (-1920, 0, 0, 1040), False)
        self.assertEqual(monitor_for_point(-1840, 40, [self.primary, left]), left)
        # 不在任何屏幕内时取最近的显示器。
        self.assertEqual(monitor_for_point(-50, 100, [self.primary, left]), left)
        self.assertEqual(monitor_for_point(6000, 100, self.monitors), self.secondary)

    def test_monitor_for_rect_uses_largest_overlap(self):
        straddling = (2400, 100, 2800, 800)
        self.assertEqual(monitor_for_rect(straddling, self.monitors), self.secondary)
        mostly_left = (1800, 100, 2700, 800)
        self.assertEqual(monitor_for_rect(mostly_left, self.monitors), self.primary)

    def test_dock_attaches_to_right_edge_of_game_monitor_work_area(self):
        width, height = DEFAULT_DOCK_SIZE
        game_on_primary = (0, 0, 2560, 1440)
        x, y, target = dock_position(game_on_primary, (2685, 131), self.monitors)
        self.assertEqual(target, self.primary)
        self.assertEqual(x, 2560 - width)
        self.assertEqual(y, (1392 - height) // 2)
        game_on_secondary = (2560, 0, 5120, 1440)
        x, y, target = dock_position(game_on_secondary, (24, 96), self.monitors)
        self.assertEqual(target, self.secondary)
        self.assertEqual(x, 5120 - width)
        self.assertEqual(y, (1392 - height) // 2)
        # 按钮贴右缘且不覆盖底部任务栏（工作区底部1392）。
        self.assertLessEqual(y + height, 1392)

    def test_hidden_overlay_uses_saved_logical_position_not_minimized_coordinate(self):
        monitors = [
            self.primary,
            Monitor((-1920, 0, 0, 1080), (-1920, 0, 0, 1040), False),
        ]
        x, y, target = dock_position(None, (-1700, 100), monitors)
        self.assertEqual(target, monitors[1])
        self.assertEqual(x, -DEFAULT_DOCK_SIZE[0])
        self.assertEqual(y, (1040 - DEFAULT_DOCK_SIZE[1]) // 2)

    def test_game_monitor_takes_priority_over_overlay_monitor(self):
        x, y, target = dock_position((2560, 0, 5120, 1440), (24, 96), self.monitors)
        self.assertEqual(target, self.secondary)
        self.assertEqual(x, 5120 - DEFAULT_DOCK_SIZE[0])

    def test_windows_queries_return_valid_geometry(self):
        self.assertGreaterEqual(monitor_count(), 1)
        monitors = enabled_monitors()
        self.assertTrue(monitors)
        for monitor in monitors:
            self.assertLess(monitor.bounds[0], monitor.bounds[2])
            self.assertLess(monitor.bounds[1], monitor.bounds[3])
        game = game_client_rect()
        if game is not None:
            self.assertGreaterEqual(game[2] - game[0], 800)
            self.assertGreaterEqual(game[3] - game[1], 500)

    def test_single_monitor_is_always_same_screen_even_with_other_rect(self):
        single = [self.primary]
        same, overlay, game = screen_relation((100, 100), (0, 0, 2560, 1440), single)
        self.assertTrue(same)
        self.assertEqual(overlay, self.primary)
        self.assertEqual(game, self.primary)

    def test_multimonitor_initial_relation_uses_overlay_and_game_monitor(self):
        # 浮窗在副屏、游戏在主屏：不同屏 -> 初始化长显打开。
        same, overlay, game = screen_relation((2685, 131), (0, 0, 2560, 1440), self.monitors)
        self.assertFalse(same)
        self.assertEqual(overlay, self.secondary)
        self.assertEqual(game, self.primary)
        # 浮窗与游戏都在副屏：同屏 -> 初始化长显关闭。
        same, overlay, game = screen_relation((2685, 131), (2560, 0, 5120, 1440), self.monitors)
        self.assertTrue(same)
        self.assertEqual(overlay, self.secondary)
        self.assertEqual(game, self.secondary)
        # 浮窗在主屏、游戏在副屏：也是不同屏。
        same, overlay, game = screen_relation((24, 96), (2560, 0, 5120, 1440), self.monitors)
        self.assertFalse(same)
        self.assertEqual(overlay, self.primary)
        self.assertEqual(game, self.secondary)

    def test_multimonitor_without_detected_game_uses_primary_as_default(self):
        same, overlay, game = screen_relation((2685, 131), None, self.monitors)
        self.assertFalse(same)
        self.assertEqual(overlay, self.secondary)
        self.assertEqual(game, self.primary)
        same, overlay, game = screen_relation((24, 96), None, self.monitors)
        self.assertTrue(same)
        self.assertEqual(overlay, self.primary)
        self.assertEqual(game, self.primary)

    def test_relation_handles_negative_coordinate_game_monitor(self):
        left = Monitor((-1920, 0, 0, 1080), (-1920, 0, 0, 1040), False)
        monitors = [self.primary, left]
        same, overlay, game = screen_relation((100, 100), (-1920, 0, 0, 1080), monitors)
        self.assertFalse(same)
        self.assertEqual(overlay, self.primary)
        self.assertEqual(game, left)


if __name__ == "__main__":
    unittest.main()
