"""游戏客户区分辨率自动识别与支持配置。

所有游戏画面标定均相对实际客户区尺寸；本机2560×1440为实机标定分辨率，
1920×1080与3840×2160按同一16:9布局缩放，并用真实截图缩放做过离线校验。
"""
from __future__ import annotations

from dataclasses import dataclass


KNOWN_16_9 = {
    (1280, 720): "720p HD",
    (1920, 1080): "1080p Full HD",
    (2560, 1440): "1440p QHD",
    (3840, 2160): "4K UHD",
}


@dataclass(frozen=True)
class GameResolution:
    width: int
    height: int
    profile: str
    aspect: str
    supported: bool
    scale_vs_1440p: float

    def as_dict(self) -> dict:
        return {"width": self.width, "height": self.height, "profile": self.profile,
                "aspect": self.aspect, "supported": self.supported,
                "scale_vs_1440p": round(self.scale_vs_1440p, 4)}


def detect_game_resolution(width: int, height: int) -> GameResolution:
    """自动识别实际游戏客户区；不依赖主显示器尺寸或窗口位置。"""
    w, h = max(0, int(width)), max(0, int(height))
    if w < 320 or h < 180:
        return GameResolution(w, h, "无效或过小", "unknown", False, 0.0)
    ratio = w / h
    known = KNOWN_16_9.get((w, h))
    if known is not None:
        return GameResolution(w, h, known, "16:9", True, h / 1440.0)
    if abs(ratio - 16.0 / 9.0) <= 0.015:
        return GameResolution(w, h, f"{h}p 16:9自动缩放", "16:9", True, h / 1440.0)
    return GameResolution(w, h, "非标准比例", f"{ratio:.3f}:1", False, h / 1440.0)
