from __future__ import annotations

import logging
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lol_assistant.ui import AUTO_RETRACT_SECONDS, CoachWindow  # noqa: E402


def _window(**overrides) -> CoachWindow:
    """只构造显隐状态所需的字段，不创建Tk窗口，也不触碰真实任务栏。"""
    win = CoachWindow.__new__(CoachWindow)
    fields = {
        "always_show": False,
        "manual_show": False,
        "tray_force_hidden": False,
        "visible": False,
        "collapsed": False,
        "_user_minimized": False,
        "_self_iconified": False,
        "_taskbar_ready": False,
        "_offer_active": False,
        "_auto_suppressed": False,
        "_retract_at": None,
        "_last_rev": -1,
        "_last_active": False,
        "visibility_callback": None,
        "logger": logging.getLogger("test-overlay-presence"),
    }
    fields.update(overrides)
    for key, value in fields.items():
        setattr(win, key, value)
    return win


class OverlayPresenceTests(unittest.TestCase):
    def test_startup_and_normal_game_stay_minimized(self):
        win = _window()
        self.assertFalse(win._update_presence(False, 0.0))
        self.assertIsNone(win._retract_at)
        self.assertEqual(AUTO_RETRACT_SECONDS, 3.0)

    def test_offer_shows_then_retracts_exactly_three_seconds_after_clear(self):
        win = _window()
        self.assertTrue(win._update_presence(True, 10.0))
        win.visible = True  # _tick随后恢复并显示浮窗。
        self.assertTrue(win._update_presence(True, 11.0))
        # 候选关闭：继续显示，并从检测到清空时开始3秒计时。
        self.assertTrue(win._update_presence(False, 12.0))
        self.assertAlmostEqual(win._retract_at, 15.0)
        self.assertTrue(win._update_presence(False, 14.999))
        self.assertFalse(win._update_presence(False, 15.0))
        self.assertIsNone(win._retract_at)
        self.assertFalse(win._update_presence(False, 16.0))

    def test_reappearing_offer_cancels_pending_retract(self):
        win = _window()
        self.assertTrue(win._update_presence(True, 0.0))
        win.visible = True
        self.assertTrue(win._update_presence(False, 1.0))
        self.assertEqual(win._retract_at, 4.0)
        self.assertTrue(win._update_presence(True, 2.0))
        self.assertIsNone(win._retract_at)
        # 新出现的候选持续显示，不会沿用上一次的收回期限。
        self.assertTrue(win._update_presence(True, 6.0))
        self.assertTrue(win._update_presence(False, 10.0))
        self.assertEqual(win._retract_at, 13.0)
        self.assertFalse(win._update_presence(False, 13.0))

    def test_manual_show_does_not_auto_retract(self):
        win = _window(manual_show=True, visible=True)
        self.assertTrue(win._update_presence(False, 0.0))
        self.assertTrue(win._update_presence(True, 1.0))
        self.assertTrue(win._update_presence(False, 2.0))
        self.assertIsNone(win._retract_at)
        self.assertTrue(win._update_presence(False, 100.0))

    def test_demo_always_show_stays_visible(self):
        win = _window(always_show=True)
        self.assertTrue(win._update_presence(False, 0.0))
        self.assertTrue(win._update_presence(True, 1.0))
        self.assertTrue(win._update_presence(False, 2.0))
        self.assertTrue(win._update_presence(False, 60.0))

    def test_taskbar_minimize_suppresses_only_current_round(self):
        win = _window(visible=True, _taskbar_ready=True, _offer_active=True)
        win._native_iconic = lambda: True
        win._sync_native_minimize_state()
        self.assertFalse(win.visible)
        self.assertTrue(win._user_minimized)
        self.assertTrue(win._auto_suppressed)
        self.assertFalse(win.manual_show)
        # 同一轮OCR刷新不会让用户刚最小化的浮窗弹回来。
        self.assertFalse(win._update_presence(True, 1.0))
        self.assertFalse(win._update_presence(True, 2.0))
        # 候选清空后计时，期间保持隐藏。
        self.assertFalse(win._update_presence(False, 3.0))
        self.assertIsNone(win._retract_at)
        self.assertFalse(win._update_presence(False, 4.0))
        # 下轮候选自动弹出，不需要用户先恢复窗口。
        self.assertTrue(win._update_presence(True, 5.0))
        self.assertFalse(win._user_minimized)
        self.assertFalse(win._auto_suppressed)
        self.assertFalse(win.manual_show)

    def test_taskbar_restore_during_grace_stays_visible(self):
        win = _window(visible=True, _taskbar_ready=True)
        self.assertTrue(win._update_presence(True, 0.0))
        self.assertTrue(win._update_presence(False, 1.0))
        win._native_iconic = lambda: True
        win._sync_native_minimize_state()
        self.assertTrue(win._user_minimized)
        self.assertIsNone(win._retract_at)
        # 用户期间手动恢复了窗口，作为主动查看持续显示。
        win._native_iconic = lambda: False
        win._sync_native_minimize_state()
        self.assertTrue(win.visible)
        self.assertTrue(win.manual_show)
        self.assertFalse(win._user_minimized)
        self.assertTrue(win._update_presence(False, 2.0))
        self.assertIsNone(win._retract_at)
        self.assertTrue(win._update_presence(False, 30.0))

    def test_tray_hide_during_offer_suppresses_current_round_and_next_round_returns(self):
        win = _window(visible=True, _offer_active=True)
        win._hide = lambda: setattr(win, "visible", False)
        win.toggle_from_tray()
        self.assertTrue(win.tray_force_hidden)
        self.assertTrue(win._auto_suppressed)
        self.assertFalse(win.visible)
        self.assertFalse(win._update_presence(True, 1.0))
        self.assertFalse(win._update_presence(False, 2.0))
        self.assertFalse(win._update_presence(False, 10.0))
        self.assertTrue(win._update_presence(True, 11.0))
        self.assertFalse(win.tray_force_hidden)
        self.assertFalse(win._auto_suppressed)
        self.assertFalse(win.manual_show)

    def test_tray_show_overrides_hide_and_next_round(self):
        win = _window()
        shown = []
        win._show = lambda: (setattr(win, "visible", True), shown.append(True))
        win._hide = lambda: setattr(win, "visible", False)
        win.toggle_from_tray()
        self.assertEqual(shown, [True])
        self.assertTrue(win.visible)
        self.assertTrue(win.manual_show)
        self.assertTrue(win._update_presence(False, 1.0))
        # 手动显示时新候选不会把窗口占为自动视图；候选结束仍保持显示。
        self.assertTrue(win._update_presence(True, 2.0))
        self.assertTrue(win._update_presence(False, 3.0))
        self.assertIsNone(win._retract_at)
        self.assertTrue(win._update_presence(False, 50.0))
        win.toggle_from_tray()
        self.assertFalse(win.visible)
        self.assertTrue(win.tray_force_hidden)
        self.assertFalse(win.manual_show)
        # 用户主动隐藏后，下一轮新候选仍可自动出现。
        self.assertTrue(win._update_presence(True, 51.0))
        self.assertFalse(win.tray_force_hidden)

    def test_manual_minimize_during_grace_ends_retract_and_next_offer_reshows(self):
        win = _window(visible=True, _taskbar_ready=True)
        self.assertTrue(win._update_presence(True, 0.0))
        self.assertTrue(win._update_presence(False, 1.0))
        self.assertIsNotNone(win._retract_at)
        win._native_iconic = lambda: True
        win._sync_native_minimize_state()
        self.assertFalse(win.visible)
        self.assertTrue(win._user_minimized)
        self.assertIsNone(win._retract_at)
        self.assertFalse(win._update_presence(False, 1.1))
        self.assertFalse(win._update_presence(False, 20.0))
        self.assertTrue(win._update_presence(True, 21.0))
        self.assertFalse(win._user_minimized)


if __name__ == "__main__":
    unittest.main()
