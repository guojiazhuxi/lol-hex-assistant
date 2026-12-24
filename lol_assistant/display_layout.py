"""显示器、游戏窗口位置与隐藏时吸附按钮的纯几何/Windows查询。"""
from __future__ import annotations

from dataclasses import dataclass
import re

Rect = tuple[int, int, int, int]
DEFAULT_DOCK_SIZE = (34, 112)
_GAME_TITLE_RE = re.compile(r"^(League of Legends( \(TM\) Client)?|英雄联盟( \(TM\) 客户端)?)$", re.I)


@dataclass(frozen=True)
class Monitor:
    bounds: Rect
    work: Rect
    primary: bool = False


def _valid_rect(rect) -> Rect | None:
    try:
        left, top, right, bottom = (int(v) for v in rect)
    except (TypeError, ValueError):
        return None
    if right <= left or bottom <= top:
        return None
    return left, top, right, bottom


def _fallback_monitor() -> Monitor:
    try:
        import win32api

        width = int(win32api.GetSystemMetrics(0))
        height = int(win32api.GetSystemMetrics(1))
        if width > 0 and height > 0:
            return Monitor((0, 0, width, height), (0, 0, width, height), True)
    except Exception:
        pass
    return Monitor((0, 0, 1920, 1080), (0, 0, 1920, 1040), True)


def enabled_monitors() -> list[Monitor]:
    """按Windows当前桌面枚举显示器边界与工作区（含负坐标的左侧/上方副屏）。"""
    result: list[Monitor] = []
    try:
        import win32api

        for handle, _, default_rect in win32api.EnumDisplayMonitors():
            try:
                info = win32api.GetMonitorInfo(handle)
            except Exception:
                info = {}
            bounds = _valid_rect(info.get("Monitor", default_rect))
            if bounds is None:
                continue
            work = _valid_rect(info.get("Work", bounds)) or bounds
            primary = bool(int(info.get("Flags", 0)) & 1)
            result.append(Monitor(bounds, work, primary))
    except Exception:
        result = []
    return result or [_fallback_monitor()]


def game_client_rect() -> Rect | None:
    """返回当前可见、未最小化的LoL游戏窗口客户区；大厅窗口不计入。"""
    try:
        import win32gui
    except Exception:
        return None
    found: list[tuple[int, int, Rect]] = []

    def callback(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
                return True
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            if not _GAME_TITLE_RE.match(title):
                return True
            _, _, width, height = win32gui.GetClientRect(hwnd)
            if width < 800 or height < 500:
                return True
            x, y = win32gui.ClientToScreen(hwnd, (0, 0))
            rect: Rect = (int(x), int(y), int(x) + int(width), int(y) + int(height))
            # 优先真正的游戏画面窗口，而不是LeagueClient大厅。
            prefer = 0 if ("Client" in title or "客户端" in title) else 1
            found.append((prefer, -(int(width) * int(height)), rect))
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(callback, None)
    except Exception:
        return None
    return min(found, key=lambda item: (item[0], item[1]))[2] if found else None


def _intersection_area(a: Rect, b: Rect) -> int:
    width = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    height = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    return width * height


def _distance_sq_to_point(rect: Rect, x: float, y: float) -> float:
    dx = max(rect[0] - x, 0, x - rect[2])
    dy = max(rect[1] - y, 0, y - rect[3])
    return dx * dx + dy * dy


def monitor_for_point(x: float, y: float, monitors: list[Monitor]) -> Monitor:
    """坐标所在显示器；不在任何显示器内时取最近的一块。"""
    if not monitors:
        return _fallback_monitor()
    for monitor in monitors:
        left, top, right, bottom = monitor.bounds
        if left <= x < right and top <= y < bottom:
            return monitor
    return min(monitors, key=lambda monitor: _distance_sq_to_point(monitor.bounds, x, y))


def monitor_for_rect(rect: Rect, monitors: list[Monitor]) -> Monitor:
    """窗口矩形重叠面积最大的显示器；无重叠时按中心点取最近。"""
    if not monitors:
        return _fallback_monitor()
    ranked = [(monitor, _intersection_area(rect, monitor.bounds)) for monitor in monitors]
    best, area = max(ranked, key=lambda pair: pair[1])
    if area > 0:
        return best
    return monitor_for_point((rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2, monitors)


def screen_relation(
    overlay_pos: tuple[int, int],
    game_rect: Rect | None,
    monitors: list[Monitor],
) -> tuple[bool, Monitor, Monitor]:
    """返回(浮窗是否与游戏同屏, 浮窗所在屏, 游戏所在屏)。

    单屏必然同屏。多屏但尚未发现游戏窗口时，以主屏作为游戏所在屏的默认值；
    游戏窗口出现/换屏后会按真实位置重新判断。
    """
    if not monitors:
        monitor = _fallback_monitor()
        return True, monitor, monitor
    overlay_monitor = monitor_for_point(overlay_pos[0] + 80, overlay_pos[1] + 32, monitors)
    if len(monitors) <= 1:
        return True, overlay_monitor, overlay_monitor
    if game_rect is not None:
        game_monitor = monitor_for_rect(game_rect, monitors)
    else:
        game_monitor = next((monitor for monitor in monitors if monitor.primary), monitors[0])
    return overlay_monitor == game_monitor, overlay_monitor, game_monitor


def dock_position(
    game_rect: Rect | None,
    overlay_pos: tuple[int, int],
    monitors: list[Monitor],
    size: tuple[int, int] = DEFAULT_DOCK_SIZE,
) -> tuple[int, int, Monitor]:
    """把吸附显示按钮放在游戏屏幕工作区的右缘、垂直居中。

    游戏窗口不可用时退回浮窗记住的逻辑位置，而不是Windows最小化后的-32000坐标。
    """
    if game_rect is not None:
        target = monitor_for_rect(game_rect, monitors)
    else:
        # 浮窗隐藏后仍保留最后可见位置；取窗口上半部附近判别原显示器。
        target = monitor_for_point(overlay_pos[0] + 80, overlay_pos[1] + 32, monitors)
    work = target.work if _valid_rect(target.work) else target.bounds
    width = max(1, min(int(size[0]), work[2] - work[0]))
    height = max(1, min(int(size[1]), work[3] - work[1]))
    x = work[2] - width
    y = work[1] + max(0, (work[3] - work[1] - height) // 2)
    return int(x), int(y), target
