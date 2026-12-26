from __future__ import annotations

import logging
import sys
import threading
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lol_assistant.selection_auto import (  # noqa: E402
    SelectionAnimationDetector,
    reset_incompatible_baseline,
)
from lol_assistant.state import SharedState  # noqa: E402


class BaselineShapeTests(unittest.TestCase):
    def test_three_card_baseline_is_cleared_before_four_card_values(self):
        history = deque([[31.6, 32.8, 31.9], [31.7, 32.8, 31.8], [31.8, 32.9, 31.9]], maxlen=9)
        self.assertFalse(reset_incompatible_baseline(history, 3))
        self.assertEqual(len(history), 3)
        # 2026-12-26实局：OCR短暂报出四张，下一帧values长度为4，旧三列基线若保留会在x[3]崩溃。
        self.assertTrue(reset_incompatible_baseline(history, 4))
        self.assertEqual(len(history), 0)
        # 清理后诊断基线为None，后续四列values不会索引旧三列行。
        self.assertIsNone(history[0] if history else None)
        history.append([30.0, 31.0, 32.0, 33.0])
        self.assertFalse(reset_incompatible_baseline(history, 4))

    def test_four_card_baseline_is_also_cleared_when_layout_returns_to_three(self):
        history = deque([[30.0, 31.0, 32.0, 33.0], [30.1, 31.1, 32.1, 33.1]], maxlen=9)
        # 四列位置的亮度不能当作三列位置的基线；双向变化都必须清理。
        self.assertTrue(reset_incompatible_baseline(history, 3))
        self.assertEqual(len(history), 0)
        self.assertFalse(reset_incompatible_baseline(history, 3))
        self.assertFalse(reset_incompatible_baseline(deque(), 4))


class ThreadResilienceTests(unittest.TestCase):
    def test_worker_logs_exception_and_restarts_sampling_loop(self):
        events = []

        class Capture(logging.Handler):
            def emit(self, record):
                events.append(record.getMessage())

        class DummyDebug:
            def emit(self, event, **fields):
                events.append(f"debug:{event}:{fields.get('error', '')}")

        logger = logging.getLogger("test-selection-resilience")
        logger.setLevel(logging.INFO)
        logger.handlers.clear()
        logger.addHandler(Capture())
        stop = threading.Event()
        detector = SelectionAnimationDetector(SharedState(runtime_file=None, restore_recent=False), stop, logger)
        calls = []

        def flaky_loop():
            calls.append(len(calls) + 1)
            if len(calls) == 1:
                raise IndexError("synthetic stale-baseline failure")
            stop.set()

        detector._run_loop = flaky_loop
        with patch("lol_assistant.selection_auto.SelectionDebugLog", DummyDebug):
            detector.run()
        # 第一次异常被记录，随后同一线程重新进入采样循环，而不是整局失效。
        self.assertEqual(calls, [1, 2])
        self.assertTrue(any("sampling loop failed" in m and "IndexError" in m for m in events))
        self.assertTrue(any(m.startswith("debug:worker-restart:IndexError") for m in events))


if __name__ == "__main__":
    unittest.main()
