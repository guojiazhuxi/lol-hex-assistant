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
        "long_display": False,
        "_same_screen": True,
        "_stopped": False,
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

    def test_long_display_stays_visible_between_offers_and_after_clear(self):
        win = _window(long_display=True)
        self.assertTrue(win._update_presence(False, 0.0))
        win.visible = True
        self.assertTrue(win._update_presence(True, 1.0))
        self.assertTrue(win._update_presence(False, 2.0))
        self.assertIsNone(win._retract_at)
        self.assertTrue(win._update_presence(False, 100.0))
        self.assertFalse(win.manual_show)

    def test_long_display_on_manual_hide_persists_until_manual_show(self):
        win = _window(long_display=True, visible=True, _offer_active=True)
        win._hide = lambda: setattr(win, "visible", False)
        win._show = lambda: setattr(win, "visible", True)
        win.toggle_from_tray()
        self.assertTrue(win.tray_force_hidden)
        self.assertFalse(win.manual_show)
        self.assertFalse(win.visible)
        self.assertFalse(win._update_presence(True, 1.0))
        self.assertFalse(win._update_presence(False, 2.0))
        # 长显开启时手动隐藏持续有效，新一轮候选也不抢回。
        self.assertFalse(win._update_presence(True, 3.0))
        self.assertTrue(win.tray_force_hidden)
        # 手动恢复后持续显示，候选结束不收回。
        win.toggle_from_tray()
        self.assertTrue(win.visible)
        self.assertTrue(win.manual_show)
        self.assertFalse(win.tray_force_hidden)
        self.assertTrue(win._update_presence(False, 4.0))
        self.assertIsNone(win._retract_at)
        self.assertTrue(win._update_presence(False, 100.0))

    def test_long_display_on_taskbar_minimize_persists_until_restore(self):
        win = _window(long_display=True, visible=True, _taskbar_ready=True, _offer_active=True)
        win._native_iconic = lambda: True
        win._sync_native_minimize_state()
        self.assertFalse(win.visible)
        self.assertTrue(win._user_minimized)
        self.assertFalse(win._update_presence(True, 1.0))
        self.assertFalse(win._update_presence(False, 2.0))
        self.assertFalse(win._update_presence(True, 3.0))
        self.assertTrue(win._user_minimized)
        # 点击任务栏恢复即主动查看，不受候选结束影响。
        win._native_iconic = lambda: False
        win._sync_native_minimize_state()
        self.assertTrue(win.visible)
        self.assertTrue(win.manual_show)
        self.assertFalse(win._user_minimized)
        self.assertTrue(win._update_presence(False, 4.0))
        self.assertTrue(win._update_presence(False, 100.0))

    def test_disabling_long_display_returns_to_offer_driven_and_retracts(self):
        win = _window(long_display=True, visible=True)
        self.assertTrue(win._update_presence(False, 0.0))
        win._toggle_long_display()
        self.assertFalse(win.long_display)
        # 无候选且非手动查看：下一次tick收回。
        self.assertFalse(win._update_presence(False, 0.1))
        # 候选出现自动显示，清空后3秒收回。
        self.assertTrue(win._update_presence(True, 1.0))
        self.assertTrue(win._update_presence(False, 2.0))
        self.assertEqual(win._retract_at, 5.0)
        self.assertFalse(win._update_presence(False, 5.0))

    def test_enabling_long_display_keeps_candidate_and_cancels_retract(self):
        win = _window(visible=True)
        self.assertTrue(win._update_presence(True, 0.0))
        self.assertTrue(win._update_presence(False, 1.0))
        self.assertEqual(win._retract_at, 4.0)
        win._toggle_long_display()
        self.assertTrue(win.long_display)
        self.assertIsNone(win._retract_at)
        self.assertTrue(win._update_presence(False, 4.0))
        self.assertTrue(win._update_presence(False, 100.0))

    def test_enabling_long_display_while_candidate_open_persists_after_clear(self):
        win = _window(visible=True)
        self.assertTrue(win._update_presence(True, 0.0))
        win._toggle_long_display()
        self.assertTrue(win._update_presence(True, 1.0))
        self.assertTrue(win._update_presence(False, 2.0))
        self.assertIsNone(win._retract_at)
        self.assertTrue(win._update_presence(False, 50.0))

    def test_taskbar_restore_manual_view_is_ended_by_clicking_long_display(self):
        """实际反馈：关闭长显自动收起→任务栏恢复→再点长显应重新控制是否常显。"""
        # 用户点击长显:开→关，无候选、无手动查看，窗口被自动最小化。
        win = _window(long_display=True, _same_screen=False, visible=True)
        self.assertTrue(win._update_presence(False, 0.0))
        win._toggle_long_display()
        self.assertFalse(win.long_display)
        self.assertFalse(win._update_presence(False, 0.1))
        win.visible = False
        # 模拟Windows任务栏恢复：原生按钮把窗口还原，同步逻辑记为手动查看。
        win._taskbar_ready = True
        win._self_iconified = True
        win._native_iconic = lambda: False
        win._sync_native_minimize_state()
        self.assertTrue(win.visible)
        self.assertTrue(win.manual_show)
        self.assertFalse(win.long_display)
        self.assertTrue(win._update_presence(False, 2.0))
        # 恢复后第一次点长显：关→开，结束临时手动查看，由长显本身保持显示。
        win._toggle_long_display()
        self.assertTrue(win.long_display)
        self.assertFalse(win.manual_show)
        self.assertTrue(win._update_presence(False, 3.0))
        # 第二次点长显：开→关，不再被旧manual_show钉住，应立即回到隐藏。
        win._toggle_long_display()
        self.assertFalse(win.long_display)
        self.assertFalse(win.manual_show)
        self.assertFalse(win._update_presence(False, 4.0))

    def test_long_display_toggle_clears_dock_manual_pin_so_off_really_hides(self):
        win = _window(manual_show=True, long_display=False, visible=True)
        self.assertTrue(win._update_presence(False, 0.0))
        # 长显关、手动查看中：点一次变长显开，仍可见但不再依赖手动查看。
        win._toggle_long_display()
        self.assertTrue(win.long_display)
        self.assertFalse(win.manual_show)
        self.assertTrue(win._update_presence(False, 1.0))
        # 再点一次关掉长显：无候选时应隐藏。
        win._toggle_long_display()
        self.assertFalse(win.long_display)
        self.assertFalse(win.manual_show)
        self.assertFalse(win._update_presence(False, 2.0))
        # 若当时有候选界面打开，则关长显后仍按候选显示到关闭再3秒收回。
        win._toggle_long_display()
        self.assertTrue(win._update_presence(True, 3.0))
        win._toggle_long_display()
        self.assertFalse(win.long_display)
        self.assertTrue(win._update_presence(True, 4.0))
        self.assertTrue(win._update_presence(False, 5.0))
        self.assertEqual(win._retract_at, 8.0)
        self.assertFalse(win._update_presence(False, 8.0))

    def test_dock_click_shows_temporary_manual_view_without_enabling_long_display(self):
        class StubDock:
            hidden = 0

            def hide(self):
                self.hidden += 1

        win = _window(visible=False, manual_show=False, long_display=False,
                      tray_force_hidden=True, _auto_suppressed=True, _user_minimized=True)
        win._dock = StubDock()
        win._show = lambda: setattr(win, "visible", True)
        win.show_from_dock()
        self.assertTrue(win.visible)
        self.assertTrue(win.manual_show)
        self.assertFalse(win.long_display)
        self.assertFalse(win.tray_force_hidden)
        self.assertFalse(win._auto_suppressed)
        self.assertFalse(win._user_minimized)
        self.assertEqual(win._dock.hidden, 1)
        # 仅本次手动查看：候选结束不收回，保持到再次隐藏/最小化。
        self.assertTrue(win._update_presence(True, 1.0))
        self.assertTrue(win._update_presence(False, 2.0))
        self.assertIsNone(win._retract_at)
        self.assertTrue(win._update_presence(False, 100.0))

    def test_same_to_different_screen_auto_enables_long_display_only_on_transition(self):
        win = _window(long_display=False, _same_screen=True)
        self.assertTrue(win._apply_screen_relation(False))
        self.assertTrue(win.long_display)
        self.assertFalse(win._same_screen)
        self.assertEqual(win._last_rev, -1)
        # 人工随后关闭长显：仍处在不同屏，自动逻辑不能反复把它打开。
        win._toggle_long_display()
        self.assertFalse(win.long_display)
        self.assertFalse(win._apply_screen_relation(False))
        self.assertFalse(win.long_display)
        # 只有关系真的切回同屏，才自动设为关闭；之后人工打开也尊重。
        self.assertFalse(win._apply_screen_relation(True))
        self.assertFalse(win.long_display)
        self.assertTrue(win._same_screen)
        win._toggle_long_display()
        self.assertTrue(win.long_display)
        self.assertFalse(win._apply_screen_relation(True))
        self.assertTrue(win.long_display)

    def test_different_to_same_screen_auto_disables_long_display_but_not_manual_override(self):
        win = _window(long_display=True, _same_screen=False)
        self.assertTrue(win._apply_screen_relation(True))
        self.assertFalse(win.long_display)
        self.assertTrue(win._same_screen)
        # 自动关闭后，用户仍在同屏手动打开：保持打开，不按屏幕关系反复纠正。
        win._toggle_long_display()
        self.assertTrue(win.long_display)
        self.assertFalse(win._apply_screen_relation(True))
        self.assertTrue(win.long_display)
        # 切到不同屏自动目标为开，原本已人工开，不重复改动但更新时间基准。
        self.assertFalse(win._apply_screen_relation(False))
        self.assertFalse(win._same_screen)
        self.assertTrue(win.long_display)
        # 再切回同屏才重新自动关闭。
        self.assertTrue(win._apply_screen_relation(True))
        self.assertFalse(win.long_display)

    def test_screen_relation_auto_changes_long_display_and_retract_behavior(self):
        # 同屏自动收回倒计时中移到不同屏：自动长显并取消收回。
        win = _window(long_display=False, _same_screen=True, visible=True)
        self.assertTrue(win._update_presence(True, 0.0))
        self.assertTrue(win._update_presence(False, 1.0))
        self.assertEqual(win._retract_at, 4.0)
        self.assertTrue(win._apply_screen_relation(False))
        self.assertTrue(win.long_display)
        self.assertIsNone(win._retract_at)
        self.assertTrue(win._update_presence(False, 100.0))
        # 从不同屏移回同屏：自动关闭长显，之后回到候选题驱动/3秒收回。
        self.assertTrue(win._apply_screen_relation(True))
        self.assertFalse(win.long_display)
        self.assertFalse(win._update_presence(False, 101.0))
        self.assertTrue(win._update_presence(True, 102.0))
        self.assertTrue(win._update_presence(False, 103.0))
        self.assertEqual(win._retract_at, 106.0)
        self.assertFalse(win._update_presence(False, 106.0))

    def test_demo_always_show_is_not_changed_by_screen_relation(self):
        win = _window(always_show=True, long_display=True, _same_screen=False)
        self.assertFalse(win._apply_screen_relation(True))
        self.assertTrue(win.long_display)
        self.assertFalse(win._same_screen)  # 演示不跟踪/不覆盖此设置


if __name__ == "__main__":
    unittest.main()
