from __future__ import annotations

import sys
import unittest
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lol_assistant.candidate_presence import CandidateButtonTracker, sample_button_score  # noqa: E402
from lol_assistant.live_client import GameInfo  # noqa: E402
from lol_assistant.selection_auto import BUTTON_TEMPLATE_PATH  # noqa: E402
from lol_assistant.state import SharedState  # noqa: E402


class CandidateButtonTrackerTests(unittest.TestCase):
    def test_blue_button_requires_two_strong_frames_to_open(self):
        tracker = CandidateButtonTracker()
        self.assertIsNone(tracker.update(0.997))
        self.assertFalse(tracker.active)
        self.assertEqual(tracker.update(0.992), "opened")
        self.assertTrue(tracker.active)
        # 一轮已经打开后，不会每帧重复返回opened。
        self.assertIsNone(tracker.update(0.996))

    def test_low_or_borderline_scores_cannot_trigger_popup(self):
        tracker = CandidateButtonTracker()
        for score in (0.30, 0.3675, 0.3946, 0.4076, 0.48, 0.4999):
            for _ in range(4):
                self.assertIsNone(tracker.update(score))
                self.assertFalse(tracker.active)

    def test_open_holds_on_dimmer_active_animation_scores(self):
        tracker = CandidateButtonTracker()
        tracker.update(0.997)
        self.assertEqual(tracker.update(0.997), "opened")
        for score in (0.48, 0.40, 0.3675, 0.33, 0.32, 0.45, 0.997):
            self.assertIsNone(tracker.update(score))
            self.assertTrue(tracker.active)
        self.assertEqual(tracker.close_streak, 0)

    def test_single_low_score_or_weak_rebound_does_not_close(self):
        tracker = CandidateButtonTracker()
        tracker.update(0.997)
        tracker.update(0.997)
        self.assertIsNone(tracker.update(0.18))
        self.assertEqual(tracker.close_streak, 1)
        self.assertIsNone(tracker.update(0.3675))
        self.assertTrue(tracker.active)
        self.assertEqual(tracker.close_streak, 0)
        self.assertIsNone(tracker.update(0.20))
        self.assertEqual(tracker.update(0.17), "closed")
        self.assertFalse(tracker.active)

    def test_after_close_weak_rebounds_do_not_reopen_until_sustained_high(self):
        tracker = CandidateButtonTracker()
        tracker.update(0.997)
        tracker.update(0.997)
        tracker.update(0.1658)
        self.assertEqual(tracker.update(0.1809), "closed")
        # 类似关闭动画中的弱相关反弹，即使连续多次也不能重弹。
        for score in (0.3675, 0.3946, 0.4076, 0.499, 0.18, 0.45):
            self.assertIsNone(tracker.update(score))
            self.assertFalse(tracker.active)
        # 真正的新一轮高分出现，仍需连续两帧确认。
        self.assertIsNone(tracker.update(0.997))
        self.assertFalse(tracker.active)
        self.assertEqual(tracker.update(0.992), "opened")
        self.assertTrue(tracker.active)

    def test_r13_logged_button_sequence_opens_then_closes_before_ocr(self):
        tracker = CandidateButtonTracker()
        observations = [
            (0.9985, None),
            (0.997, "opened"),
            # 真正点击后两次低分；无需等OCR约2.5秒后才清空。
            (0.170, None),
            (0.1658, "closed"),
            # 此时即便背景出现0.3675弱匹配，也不能重新弹出。
            (0.3675, None),
            (0.1809, None),
        ]
        for score, expected in observations:
            self.assertEqual(tracker.update(score), expected, score)
        self.assertFalse(tracker.active)

    def test_mss_screenshot_conversion_returns_real_high_score(self):
        """回归2026-12-25：mss ScreenShot不可直接切片；漏np.asarray会使线程永远0分。"""
        template = cv2.imread(str(BUTTON_TEMPLATE_PATH), cv2.IMREAD_COLOR)
        self.assertIsNotNone(template)
        w, h = 2560, 1440
        roi_w = int(w * 0.61) - int(w * 0.39)
        roi_h = int(h * 0.86) - int(h * 0.70)
        canvas = np.zeros((roi_h, roi_w, 4), dtype=np.uint8)
        th, tw = template.shape[:2]
        canvas[:th, :tw, :3] = template

        class ScreenShotLike:
            # 与当前mss一致：支持np.asarray，但本身不可下标切片。
            def __array__(self, dtype=None):
                return np.asarray(canvas, dtype=dtype)

            def __getitem__(self, item):
                raise TypeError("'ScreenShot' object is not subscriptable")

        class FakeMss:
            def __init__(self):
                self.regions = []

            def grab(self, region):
                self.regions.append(region)
                return ScreenShotLike()

        sct = FakeMss()
        score = sample_button_score(sct, (0, 0, w, h), template)
        self.assertGreater(score, 0.95)
        self.assertLessEqual(score, 1.000001)
        self.assertEqual(len(sct.regions), 1)
        self.assertEqual(sct.regions[0]["width"], roi_w)
        self.assertEqual(sct.regions[0]["height"], roi_h)


class SharedPresenceStateTests(unittest.TestCase):
    def test_presence_state_transitions_revision_and_cleanup(self):
        state = SharedState()
        state.update_game(GameInfo(in_game=True, champion_id=36, phase="in_game", game_id=998877))
        self.assertFalse(state.presence_available())
        self.assertFalse(state.candidate_screen_open())
        state.set_presence_available(True)
        self.assertTrue(state.presence_available())
        rev = state.revision()
        self.assertTrue(state.set_candidate_screen(True, 0.997))
        self.assertTrue(state.candidate_screen_open())
        self.assertEqual(state.revision(), rev + 1)
        # 重复发布相同状态不额外触发重绘。
        self.assertFalse(state.set_candidate_screen(True, 0.995))
        self.assertEqual(state.revision(), rev + 1)
        # 新局/离局清理候选存在状态。
        state.update_game(GameInfo())
        self.assertFalse(state.candidate_screen_open())
        self.assertTrue(state.presence_available())

    def test_monitor_unavailable_clears_presence_for_ocr_fallback(self):
        state = SharedState()
        state.update_game(GameInfo(in_game=True, champion_id=36, phase="in_game", game_id=998878))
        state.set_presence_available(True)
        state.set_candidate_screen(True, 0.99)
        self.assertTrue(state.presence_available())
        self.assertTrue(state.candidate_screen_open())
        self.assertTrue(state.set_presence_available(False))
        self.assertFalse(state.presence_available())
        self.assertFalse(state.candidate_screen_open())


if __name__ == "__main__":
    unittest.main()
