"""常驻蓝方块检测：独立于OCR，快速判断海克斯候选界面是否仍处于打开/待选状态。"""
from __future__ import annotations

import threading
import time

import cv2
import mss
import numpy as np

from .selection_auto import BUTTON_TEMPLATE_PATH, minimized_button_score
from .vision import enable_dpi_awareness, find_game_client_rect

# 候选展开/最小化待选时蓝方块稳定为高分（实局约0.997）；
# 选完关闭后的低分约0.10–0.30，偶有0.37–0.41的弱反弹。
BUTTON_PRESENCE_OPEN_THRESHOLD = 0.50
BUTTON_PRESENCE_CLOSE_THRESHOLD = 0.32
BUTTON_PRESENCE_OPEN_CHECKS = 2
BUTTON_PRESENCE_CLOSE_CHECKS = 2
BUTTON_PRESENCE_INTERVAL = 0.10


class CandidateButtonTracker:
    """带滞回的蓝方块存在状态，隔离闭合弱反弹，不依赖OCR候选名称。"""

    def __init__(self) -> None:
        self.active = False
        self.open_streak = 0
        self.close_streak = 0

    def reset(self) -> None:
        self.active = False
        self.open_streak = 0
        self.close_streak = 0

    def update(self, score: float) -> str | None:
        score = float(score)
        if not self.active:
            self.close_streak = 0
            if score >= BUTTON_PRESENCE_OPEN_THRESHOLD:
                self.open_streak += 1
                if self.open_streak >= BUTTON_PRESENCE_OPEN_CHECKS:
                    self.active = True
                    self.open_streak = 0
                    return "opened"
            else:
                # 关闭状态不响应0.50以下的弱反弹/中等模板相关。
                self.open_streak = 0
            return None

        self.open_streak = 0
        if score < BUTTON_PRESENCE_CLOSE_THRESHOLD:
            self.close_streak += 1
            if self.close_streak >= BUTTON_PRESENCE_CLOSE_CHECKS:
                self.active = False
                self.close_streak = 0
                return "closed"
        else:
            # 展开动画中0.40–0.48的低分仍保持打开；单次异常低分不关闭。
            self.close_streak = 0
        return None


def sample_button_score(sct, rect: tuple[int, int, int, int], template) -> float:
    """从mss截图对象取底部ROI并评分；ScreenShot必须先转numpy才能切片。"""
    l, t, w, h = rect
    # 与自动选卡共享同一账号实机标定的底部蓝按钮区域。
    bx0, bx1 = int(w * 0.39), int(w * 0.61)
    by0, by1 = int(h * 0.70), int(h * 0.86)
    shot = sct.grab({"left": l + bx0, "top": t + by0,
                     "width": max(1, bx1 - bx0), "height": max(1, by1 - by0)})
    broi = np.asarray(shot)
    bgr = np.ascontiguousarray(broi[:, :, :3])
    return float(minimized_button_score(bgr, template, client_size=(w, h)))


def candidate_presence_worker(shared, stop_event: threading.Event, logger,
                              pause_event: threading.Event | None = None) -> None:
    """游戏内持续采样底部中央蓝色方块，变化时立即写入共享状态。"""
    armed = False
    try:
        enable_dpi_awareness()
        template = cv2.imread(str(BUTTON_TEMPLATE_PATH), cv2.IMREAD_COLOR)
        if template is None:
            raise FileNotFoundError(f"blue button template unavailable: {BUTTON_TEMPLATE_PATH}")
        try:
            sct = mss.MSS()
        except Exception:
            sct = mss.mss()
        tracker = CandidateButtonTracker()
        cached_rect: tuple[int, int, int, int] | None = None
        rect_checked_at = 0.0
        sample_error_logged = False
        shared.set_presence_available(True)
        armed = True
        logger.info("presence: blue-button monitor started interval_ms=%s open_threshold=%.2f close_threshold=%.2f",
                    int(BUTTON_PRESENCE_INTERVAL * 1000), BUTTON_PRESENCE_OPEN_THRESHOLD,
                    BUTTON_PRESENCE_CLOSE_THRESHOLD)
        while not stop_event.is_set():
            if pause_event is not None and pause_event.is_set():
                # 暂停识别期间保持当前状态不变，不采样、不发布。
                stop_event.wait(0.12)
                continue
            if not shared.game().in_game:
                if tracker.active or shared.candidate_screen_open():
                    tracker.reset()
                    shared.set_candidate_screen(False, 0.0)
                stop_event.wait(0.16)
                continue
            cycle = time.perf_counter()
            now = time.monotonic()
            if cached_rect is None or now - rect_checked_at >= 0.5:
                cached_rect = find_game_client_rect()
                rect_checked_at = now
            score = 0.0
            if cached_rect is not None:
                try:
                    score = sample_button_score(sct, cached_rect, template)
                    sample_error_logged = False
                except Exception as exc:
                    if not sample_error_logged:
                        logger.warning("presence: blue-button sampling failed: %s: %s", type(exc).__name__, exc)
                        sample_error_logged = True
                    cached_rect = None
                    score = 0.0
            event = tracker.update(score)
            if event == "opened":
                shared.set_candidate_screen(True, score)
                logger.info("presence: blue button appeared score=%.3f; candidate screen active", score)
            elif event == "closed":
                shared.set_candidate_screen(False, score)
                logger.info("presence: blue button gone score=%.3f; candidate screen closed", score)
            elapsed = time.perf_counter() - cycle
            stop_event.wait(max(0.03, BUTTON_PRESENCE_INTERVAL - elapsed))
    except Exception:
        logger.exception("presence: blue-button monitor failed")
    finally:
        try:
            shared.set_candidate_screen(False, 0.0)
            shared.set_presence_available(False)
        except Exception:
            pass
        if armed:
            logger.info("presence: blue-button monitor stopped")
