"""第一手 HUD 实验数据采集器（默认关闭，仅在 LOL_COACH_HUD_RESEARCH=1 时启动）。

目的：在不依赖任何第三方识别代码的前提下，自己验证“选完海克斯后底栏图标何时出现、
位置/尺寸/清晰度如何、能否与官方图标对应”。

只保存游戏客户区左下角一小块 HUD 区域（约宽16%×高18%），不保存整屏、聊天区或桌面；
只在 OCR 检测到海克斯候选前后短时间滚动抓取，用于离线校准。所有文件均为本地临时研究数据。
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import cv2
import mss
import numpy as np

from .state import SharedState
from .vision import enable_dpi_awareness, find_game_client_rect

# 相对游戏客户区 (x, y, w, h)。第一局第一手采样发现：本机 HUD 的已选海克斯徽章在
# 英雄头像右侧，而不是参考布局所说的左侧；原采样右边界停在头像边缘，切掉了徽章。
# 扩宽到 28%–52%，只覆盖头像、徽章与少量场景，不包含左下角聊天区。
HUD_ROI = (0.28, 0.82, 0.24, 0.18)
CAPTURE_INTERVAL = 0.16
POST_CLEAR_SECONDS = 9.0


class HudResearchCollector(threading.Thread):
    def __init__(self, shared: SharedState, stop_event: threading.Event, logger,
                 output_root: Path | str, post_clear_seconds: float = POST_CLEAR_SECONDS):
        super().__init__(name="hud-research", daemon=True)
        self.shared = shared
        self.stop_event = stop_event
        self.logger = logger
        self.root = Path(output_root)
        self.post_clear = float(post_clear_seconds)

    def _save_meta(self, event_dir: Path, meta: dict) -> None:
        try:
            tmp = event_dir / "meta.tmp"
            tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(event_dir / "meta.json")
        except OSError:
            pass

    def run(self) -> None:
        enable_dpi_awareness()
        try:
            sct = mss.MSS()
        except Exception:
            sct = mss.mss()
        active = False
        event_dir: Path | None = None
        meta: dict = {}
        round_started = 0.0
        cleared_at: float | None = None
        frame_no = 0
        last_capture = 0.0
        last_offer_names: list[str] = []
        last_offer_ids: list[int] = []
        seen_rounds: dict[tuple, int] = {}
        self.logger.info("hud-research: armed; output=%s", self.root)
        while not self.stop_event.is_set():
            now = time.monotonic()
            game = self.shared.game()
            if not game.in_game:
                active = False
                event_dir = None
                self.stop_event.wait(0.2)
                continue
            offer = self.shared.offer()
            if offer is not None:
                names = list(offer.names)
                ids = list(offer.ids)
                if not active:
                    active = True
                    cleared_at = None
                    round_started = now
                    stamp = time.strftime("%Y%m%d-%H%M%S")
                    key = tuple(ids)
                    occurrence = seen_rounds.get(key, 0) + 1
                    seen_rounds[key] = occurrence
                    event_dir = self.root / f"{stamp}_{game.champion_id or 'unknown'}_{occurrence}"
                    event_dir.mkdir(parents=True, exist_ok=True)
                    meta = {
                        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "champion_id": game.champion_id,
                        "enemy_names": [e.name for e in game.enemies],
                        "offers": [],
                        "cleared_at": None,
                        "frames": [],
                        "note": "raw research capture only; selection ground truth is still provided by user's manual mark if any",
                    }
                else:
                    cleared_at = None
                if names != last_offer_names or ids != last_offer_ids:
                    last_offer_names, last_offer_ids = names, ids
                    if not meta["offers"] or meta["offers"][-1]["names"] != names:
                        meta["offers"].append({
                            "at_monotonic": round(now - round_started, 3),
                            "names": names, "ids": ids,
                            "ocr_ms": offer.ocr_ms,
                        })
            elif active and cleared_at is None:
                cleared_at = now
                meta["cleared_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                meta["cleared_after_s"] = round(now - round_started, 3)
                meta["manually_selected_at_clear"] = list(self.shared.snapshot()[5])
            if active and event_dir is not None:
                if cleared_at is not None and now - cleared_at >= self.post_clear:
                    self._save_meta(event_dir, meta)
                    self.logger.info("hud-research: saved event dir=%s frames=%s", event_dir, frame_no)
                    active = False
                    event_dir = None
                    self.stop_event.wait(0.2)
                    continue
                if now - last_capture >= CAPTURE_INTERVAL:
                    last_capture = now
                    rect = find_game_client_rect()
                    if rect is not None:
                        l, t, w, h = rect
                        rx, ry, rw, rh = HUD_ROI
                        x = int(l + w * rx)
                        y = int(t + h * ry)
                        cw = max(8, int(w * rw))
                        ch = max(8, int(h * rh))
                        try:
                            shot = np.asarray(sct.grab({"left": x, "top": y, "width": cw, "height": ch}))
                            bgr = np.ascontiguousarray(shot[:, :, :3])
                            frame_no += 1
                            phase = "before_clear" if cleared_at is None else "after_clear"
                            name = f"{frame_no:05d}_{phase}_{(now - round_started) * 1000:.0f}ms.png"
                            cv2.imencode(".png", bgr)[1].tofile(str(event_dir / name))
                            meta["frames"].append({
                                "file": name, "phase": phase,
                                "t_rel_ms": int(round((now - round_started) * 1000)),
                                "t_since_clear_ms": int(round((now - cleared_at) * 1000)) if cleared_at is not None else None,
                                "roi_px": [x, y, cw, ch],
                                "game_rect": [l, t, w, h],
                            })
                        except Exception as exc:
                            self.logger.info("hud-research: capture failed %s", type(exc).__name__)
                    if frame_no % 8 == 0:
                        self._save_meta(event_dir, meta)
            self.stop_event.wait(0.06)
        if active and event_dir is not None:
            self._save_meta(event_dir, meta)
        self.logger.info("hud-research: stopped")
