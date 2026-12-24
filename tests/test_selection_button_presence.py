from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lol_assistant.selection_auto import (  # noqa: E402
    BUTTON_RESTORE_THRESHOLD,
    select_window_hover,
    update_button_presence,
)


def _state() -> dict:
    return {"seen_at": None, "lost_at": None, "last_score": None, "low_checks": 0, "checks": 0}


class SelectionButtonPresenceTests(unittest.TestCase):
    def test_weak_rebound_keeps_first_lost_time_and_tank_engine_window(self):
        """2026-12-24 R13：0.3675弱反弹不能清掉坦克引擎点击时的lost_at。"""
        state = _state()
        self.assertEqual(update_button_presence(state, 0.9985, 40.207), "seen")
        # 点击后连续两次低分确认消失；hover_window从43.163往前1秒。
        self.assertIsNone(update_button_presence(state, 0.1658, 43.038))
        self.assertEqual(update_button_presence(state, 0.1700, 43.163), "disappeared")
        self.assertEqual(state["lost_at"], 43.163)
        # 关闭动画期间曾出现0.3675，只比活动门槛0.36高一点，远低于正常0.997。
        # 它只能算弱反弹，不能撤销第一次真实消失时间。
        self.assertEqual(BUTTON_RESTORE_THRESHOLD, 0.50)
        self.assertEqual(update_button_presence(state, 0.3675, 45.274), "weak-rebound")
        self.assertEqual(state["lost_at"], 43.163)
        self.assertIsNone(update_button_presence(state, 0.1809, 45.544))
        self.assertEqual(state["lost_at"], 43.163)
        # 与真实debug记录一致的已接受悬停事件。
        events = [
            {"at": 41.622, "index": 0, "gain": 4.029, "peak_value": 124.9},
            {"at": 42.524, "index": 1, "gain": 3.949, "peak_value": 151.7},
            {"at": 42.662, "index": 1, "gain": 5.273, "peak_value": 202.5},
            {"at": 42.787, "index": 1, "gain": 4.506, "peak_value": 173.0},
            {"at": 42.914, "index": 1, "gain": 3.034, "peak_value": 116.5},
            {"at": 43.040, "index": 1, "gain": 2.839, "peak_value": 109.0},
        ]
        chosen, basis = select_window_hover(events, state["lost_at"], 45.665)
        self.assertEqual(basis, "button_window")
        self.assertEqual(chosen["index"], 1)
        self.assertEqual(chosen["peak_value"], 202.5)
        final_ids = (2096, 1353, 1373)
        self.assertEqual(final_ids[chosen["index"]], 1353)  # 坦克引擎

    def test_repeated_or_borderline_weak_rebounds_never_reset_lost_time(self):
        state = _state()
        update_button_presence(state, 0.997, 0.0)
        self.assertIsNone(update_button_presence(state, 0.20, 1.0))
        self.assertEqual(update_button_presence(state, 0.18, 1.1), "disappeared")
        original_lost = state["lost_at"]
        for now, score in enumerate((0.3675, 0.3946, 0.4076, 0.4999, 0.45, 0.499), 2):
            self.assertEqual(update_button_presence(state, score, float(now)), "weak-rebound")
            self.assertEqual(state["lost_at"], original_lost)
        # 中间夹低分也不改变首次消失时间，不重复产生新的消失事件。
        self.assertIsNone(update_button_presence(state, 0.18, 20.0))
        self.assertEqual(state["lost_at"], original_lost)

    def test_strong_real_reappearance_still_restores_sampling_like_r12(self):
        state = _state()
        self.assertEqual(update_button_presence(state, 0.9981, 0.0), "seen")
        self.assertIsNone(update_button_presence(state, 0.2572, 1.0))
        self.assertEqual(update_button_presence(state, 0.2572, 1.125), "disappeared")
        # 真实回升到0.9925：撤销第一次消失，允许继续采样。
        self.assertEqual(update_button_presence(state, 0.9925, 1.40), "reappeared")
        self.assertIsNone(state["lost_at"])
        # 再次消失必须重新连续确认两次，并记录新的lost_at。
        self.assertIsNone(update_button_presence(state, 0.2338, 2.5))
        self.assertEqual(state["lost_at"], None)  # 才一次低分
        self.assertEqual(update_button_presence(state, 0.2200, 2.64), "disappeared")
        self.assertEqual(state["lost_at"], 2.64)

    def test_single_active_dip_does_not_mark_button_lost(self):
        state = _state()
        self.assertEqual(update_button_presence(state, 0.997, 0.0), "seen")
        self.assertIsNone(update_button_presence(state, 0.34, 0.125))
        self.assertEqual(state["low_checks"], 1)
        # 展开动画的短暂低分后又回升，连续低分计数清零。
        self.assertIsNone(update_button_presence(state, 0.40, 0.25))
        self.assertEqual(state["low_checks"], 0)
        self.assertIsNone(state["lost_at"])
        # 真正关闭：连续两次低于0.36才确认。
        self.assertIsNone(update_button_presence(state, 0.30, 1.0))
        self.assertEqual(update_button_presence(state, 0.20, 1.125), "disappeared")
        self.assertEqual(state["lost_at"], 1.125)

    def test_r11_like_weak_rebound_keeps_earlier_correct_slot(self):
        state = _state()
        update_button_presence(state, 0.9972, 0.0)
        self.assertIsNone(update_button_presence(state, 0.1783, 23.4))
        self.assertEqual(update_button_presence(state, 0.1700, 23.577), "disappeared")
        self.assertEqual(update_button_presence(state, 0.3946, 24.452), "weak-rebound")
        self.assertEqual(state["lost_at"], 23.577)
        events = [
            {"at": 22.702, "index": 0, "gain": 5.432, "peak_value": 216.2},
            {"at": 22.952, "index": 2, "gain": 3.372, "peak_value": 121.4},
            {"at": 23.202, "index": 2, "gain": 4.372, "peak_value": 157.4},
        ]
        chosen, _ = select_window_hover(events, state["lost_at"], 24.6)
        self.assertEqual(chosen["index"], 0)  # 尖端发明家，原轮次正确结果仍保留


if __name__ == "__main__":
    unittest.main()
