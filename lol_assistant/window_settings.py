"""保存置顶窗口拖动后的位置，下次启动自动恢复。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .paths import app_home, config_file

ROOT = app_home()
CONFIG_FILE = config_file()
DEFAULT_POSITION = (24, 96)
WINDOW_WIDTH = 464


def monitor_count() -> int:
    """当前虚拟桌面上的显示器数量；查询失败时按单屏处理。"""
    try:
        import ctypes

        count = int(ctypes.windll.user32.GetSystemMetrics(80))  # SM_CMONITORS
    except Exception:
        try:
            import win32api

            count = int(win32api.GetSystemMetrics(80))
        except Exception:
            return 1
    return max(1, count)


def _virtual_bounds() -> tuple[int, int, int, int]:
    """整个虚拟桌面的 (left, top, width, height)，多屏时包含负坐标。"""
    try:
        import win32api

        left = int(win32api.GetSystemMetrics(76))    # SM_XVIRTUALSCREEN
        top = int(win32api.GetSystemMetrics(77))     # SM_YVIRTUALSCREEN
        width = int(win32api.GetSystemMetrics(78))   # SM_CXVIRTUALSCREEN
        height = int(win32api.GetSystemMetrics(79))  # SM_CYVIRTUALSCREEN
        if width > 0 and height > 0:
            return left, top, width, height
    except Exception:
        pass
    return 0, 0, 2560, 1440


def clamp_position(x: int, y: int, bounds: tuple[int, int, int, int] | None = None) -> tuple[int, int]:
    """让标题栏至少保留一块可抓回的区域，避免换显示器后窗口完全消失。"""
    vx, vy, vw, vh = bounds or _virtual_bounds()
    if vw <= 0 or vh <= 0:
        return DEFAULT_POSITION
    # 水平方向允许贴着屏幕边缘，但至少保留约 120px 窗口在可见区域。
    min_x = vx - WINDOW_WIDTH + 120
    max_x = vx + vw - 120
    min_y = vy
    max_y = vy + vh - 48
    x = max(min_x, min(max_x, int(x)))
    y = max(min_y, min(max_y, int(y)))
    return x, y


def fit_window_position(
    x: int, y: int, height: int, bounds: tuple[int, int, int, int] | None = None
) -> tuple[int, int]:
    """在保留水平位置的前提下，避免当前较高的面板底部超出虚拟桌面。

    只影响本次显示位置，不改写用户保存的落点；内容变矮后会回到保存的位置。
    """
    vx, vy, vw, vh = bounds or _virtual_bounds()
    x, y = clamp_position(x, y, (vx, vy, vw, vh))
    if height > vh or height <= 0:
        return x, max(vy, min(y, vy + vh - max(1, height)))
    y = min(y, vy + vh - height - 1)
    return x, max(vy, y)


def load_position(path: Path | str = CONFIG_FILE) -> tuple[int, int] | None:
    """读取上次拖动保存的位置；文件不存在、损坏或格式不对则返回 None。"""
    p = Path(path)
    try:
        data: Any = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        x, y = data.get("x"), data.get("y")
        if isinstance(x, bool) or isinstance(y, bool):
            return None
        x, y = int(x), int(y)
        # 拒绝明显不是像素坐标的异常值（例如误写的小数或超大数）；正常多屏坐标均在此范围。
        if not (-20000 <= x <= 20000 and -20000 <= y <= 20000):
            return None
        return clamp_position(x, y)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


def save_position(x: int, y: int, path: Path | str = CONFIG_FILE) -> bool:
    """原子写入窗口坐标，返回是否成功。不会抛出文件异常影响界面。"""
    p = Path(path)
    try:
        x, y = clamp_position(int(x), int(y))
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"x": x, "y": y}, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(p)
        return True
    except (OSError, ValueError, TypeError):
        return False
