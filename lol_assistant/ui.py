"""Windows 置顶的「海克斯助手」外观与状态渲染（Tkinter，仅本地）。"""
from __future__ import annotations

import logging
import queue
import time
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from typing import Any

from .compact_layout import (COMPACT_SAFETY_GAP, compact_rect_safe, compact_scale, compact_width,
                             detection_obstacles, nearest_safe_position)
from .context import ContextAdvice, analyze_context
from .display_layout import (DEFAULT_DOCK_SIZE, dock_position, enabled_monitors, game_client_rect,
                             monitor_for_point, monitor_for_rect, screen_relation)
from .live_client import GameInfo
from .loadout import LoadoutAdvice, PlannedItem, build_loadout
from .meta import BuildPlan, ChampionBundle, MetaRepository, RankedAugment, pct, short_effect
from .reroll import RerollAdvice, assess_reroll
from .state import OfferInfo, SharedState
from .window_settings import (CONFIG_FILE, DEFAULT_POSITION, clamp_position, fit_window_position,
                              load_position, save_position)

BG = "#0B1220"
PANEL = "#121C2E"
PANEL_LIGHT = "#18253A"
BORDER = "#2A3A54"
GOLD = "#F3C969"
GOLD_DARK = "#2A1E0B"
REROLL = "#FFAA61"
REROLL_DARK = "#2A170B"
CYAN = "#78D7FF"
TEXT = "#F3F6FC"
MUTED = "#93A4BE"
SUBTLE = "#B9C7DC"
GREEN = "#6EE7A8"
WIDTH = 464
FONT = "Microsoft YaHei UI"
AUTO_RETRACT_SECONDS = 3.0
DOCK_WIDTH, DOCK_HEIGHT = DEFAULT_DOCK_SIZE


def _font(size: int, weight: str = "normal") -> tuple[str, int, str]:
    return (FONT, size, weight)


def _px_font(px: int, weight: str = "normal") -> tuple[str, int, str]:
    """像素字号（Tk 负 size），单屏宽面板不随系统 DPI 放大而溢出安全区。"""
    return (FONT, -max(1, int(round(px))), weight)


def _offset(value: int) -> str:
    """Tk geometry 的带符号偏移：正数 +24，负数 -24。"""
    return f"+{value}" if value >= 0 else str(value)


class ShowDock:
    """浮窗隐藏时贴附在游戏屏幕边缘的小型「显示助手」按钮。"""

    def __init__(self, master: tk.Misc, command):
        self.command = command
        self.visible = False
        self.rect: tuple[int, int, int, int] | None = None
        self.window = tk.Toplevel(master)
        self.window.withdraw()
        self.window.title("显示海克斯助手")
        self.window.overrideredirect(True)
        self.window.configure(bg=GOLD)
        try:
            self.window.attributes("-topmost", True)
        except tk.TclError:
            pass
        normal_bg = "#101C2E"
        self.label = tk.Label(self.window, text="显\n示\n助\n手", font=_font(10, "bold"),
                              fg=GOLD, bg=normal_bg, cursor="hand2", padx=7, pady=9)
        self.label.pack(fill="both", expand=True, padx=1, pady=1)
        self.label.bind("<Button-1>", lambda _event: self.command())
        self.label.bind("<Enter>", lambda _event: self.label.configure(fg=TEXT, bg=PANEL_LIGHT))
        self.label.bind("<Leave>", lambda _event: self.label.configure(fg=GOLD, bg=normal_bg))

    def show(self, x: int, y: int, width: int = DOCK_WIDTH, height: int = DOCK_HEIGHT) -> None:
        rect = (int(x), int(y), int(width), int(height))
        try:
            if self.rect != rect:
                self.window.geometry(f"{width}x{height}{_offset(x)}{_offset(y)}")
                self.rect = rect
            if not self.visible:
                self.window.deiconify()
                self.window.attributes("-topmost", True)
                self.window.lift()
                self.visible = True
        except tk.TclError:
            self.visible = False

    def hide(self) -> None:
        if not self.visible:
            return
        try:
            self.window.withdraw()
        except tk.TclError:
            pass
        self.visible = False


class CoachWindow:
    def __init__(
        self,
        root: tk.Tk,
        meta: MetaRepository,
        shared: SharedState,
        logger: logging.Logger,
        *,
        always_show: bool = False,
        position: tuple[int, int] | None = None,
        persist_position: bool = True,
        position_file: Path | str = CONFIG_FILE,
    ):
        self.root = root
        self.meta = meta
        self.shared = shared
        self.logger = logger
        self._offer_history: tuple[OfferInfo, ...] = ()
        self._presence_offer: OfferInfo | None = None
        self.always_show = always_show
        self.persist_position = persist_position and not always_show
        self.position_file = Path(position_file)
        loaded_position = None
        if position is None:
            loaded_position = load_position(self.position_file)
            position = loaded_position or DEFAULT_POSITION
        self.pos = list(clamp_position(int(position[0]), int(position[1])))
        self.display_pos = list(self.pos)
        self.collapsed = False
        # 单屏宽面板：与完整竖面板分开的内容页和实测几何缓存。
        self._compact_tab = "offer"
        self._compact_scale = 1.0
        self._compact_width = 464
        self._compact_height = 268
        self._compact_work: tuple[int, int, int, int] = (0, 0, 1920, 1040)
        self._compact_obstacles: tuple[tuple[int, int, int, int], ...] = ()
        self._compact_monitor: Any = None
        self._compact_monitors: list[Any] = []
        self._compact_game_rect: tuple[int, int, int, int] | None = None
        # 配置文件里记住的落点视为用户选过的位置；首次运行才用默认左下安全区。
        self._compact_position_set = loaded_position is not None
        self.visible = False
        self._last_rev = -1
        self._last_active = False
        self._last_topmost = 0.0
        self._drag: tuple[int, int, int, int] | None = None
        self._stopped = False
        self._auto_status = "待机"
        self._ui_actions: queue.Queue = queue.Queue()
        self.tray_force_hidden = False
        self.manual_show = False
        self.visibility_callback = None
        self._taskbar_hwnd = 0
        self._taskbar_ready = False
        self._self_iconified = False
        self._user_minimized = False
        self._offer_active = False
        self._auto_suppressed = False
        self._retract_at: float | None = None
        # 启动时只按当前屏幕关系初始化长显：单屏/与游戏同屏=关，多屏且与游戏不同屏=开。
        monitors = enabled_monitors()
        same_screen, overlay_monitor, game_monitor = screen_relation(
            (self.pos[0], self.pos[1]), game_client_rect(), monitors)
        self._same_screen = same_screen
        self.long_display = True if always_show else not same_screen
        self.logger.info("ui: startup placement monitors=%s overlay_screen=%s game_screen=%s same_screen=%s long_display=%s",
                         len(monitors), overlay_monitor.bounds, game_monitor.bounds, same_screen,
                         "on" if self.long_display else "off")

        self.root.title("海克斯助手")
        self.root.overrideredirect(True)
        self.root.configure(bg=BORDER)
        try:
            self.root.attributes("-topmost", True)
            self.root.attributes("-alpha", 0.985)
        except tk.TclError:
            pass
        self.outer = tk.Frame(self.root, bg=BORDER)
        self.outer.pack(fill="both", expand=True)
        self.surface = tk.Frame(self.outer, bg=BG)
        self.surface.pack(fill="both", expand=True, padx=1, pady=1)
        self._dock = ShowDock(self.root, self.show_from_dock)
        self._last_dock_refresh = 0.0
        self._enable_taskbar_entry()
        self.root.withdraw()
        self.root.after(120, self._minimize_initial_to_taskbar)
        self.root.after(80, self._tick)

    # ---------- lifecycle ----------
    def _enable_taskbar_entry(self) -> None:
        """保留无边框外观，但让同一个浮窗成为正常任务栏按钮（不是另开窗口）。"""
        try:
            import ctypes
            from ctypes import wintypes
            self.root.update_idletasks()
            hwnd = int(self.root.wm_frame(), 16)
            user32 = ctypes.windll.user32
            get_long = user32.GetWindowLongPtrW
            get_long.argtypes = [wintypes.HWND, ctypes.c_int]
            get_long.restype = ctypes.c_ssize_t
            set_long = user32.SetWindowLongPtrW
            set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
            set_long.restype = ctypes.c_ssize_t
            # 去掉工具窗口样式、强制作为应用窗口；增加最小化/系统菜单能力。
            ex = int(get_long(hwnd, -20))
            ex = (ex & ~0x00000080) | 0x00040000
            set_long(hwnd, -20, ex)
            style = int(get_long(hwnd, -16))
            set_long(hwnd, -16, style | 0x00020000 | 0x00080000)
            user32.SetWindowPos(wintypes.HWND(hwnd), None, 0, 0, 0, 0, 0x37)
            self._taskbar_hwnd = hwnd
            self.logger.info("ui: taskbar entry attached to overlay hwnd=%s", hwnd)
        except Exception as exc:
            self.logger.warning("ui: taskbar entry unavailable: %s", type(exc).__name__)

    def _native_iconic(self) -> bool:
        if not self._taskbar_hwnd:
            return False
        try:
            import ctypes
            return bool(ctypes.windll.user32.IsIconic(self._taskbar_hwnd))
        except Exception:
            return False

    def _native_minimize(self) -> bool:
        if not self._taskbar_hwnd:
            return False
        try:
            import ctypes
            # SW_MINIMIZE=6：按原生窗口最小化，任务栏保留按钮。
            return bool(ctypes.windll.user32.ShowWindow(self._taskbar_hwnd, 6))
        except Exception:
            return False

    def _notify_visibility(self) -> None:
        callback = self.visibility_callback
        if callback is not None:
            try:
                callback()
            except Exception:
                pass

    def _minimize_initial_to_taskbar(self) -> None:
        if self._stopped or self._taskbar_ready or self.visible:
            return
        try:
            self.root.deiconify()
            self.root.update_idletasks()
            self._native_minimize()
            self._taskbar_ready = True
            self._self_iconified = True
            self.visible = False
        except tk.TclError:
            pass

    def _sync_native_minimize_state(self) -> None:
        """任务栏点击最小化/恢复由Windows直接改窗口状态，这里同步逻辑状态。"""
        if not self._taskbar_ready:
            return
        iconic = self._native_iconic()
        if self.visible and iconic:
            # 用户通过任务栏把可见浮窗最小化：保持最小化，不自动弹回。
            self.visible = False
            self._self_iconified = False
            self._user_minimized = True
            self.manual_show = False
            self._retract_at = None
            if self._offer_active:
                # 本轮候选不再自动弹回；下一轮新候选仍会重新出现。
                self._auto_suppressed = True
            self.logger.info("ui: minimized by user")
            self._notify_visibility()
        elif not self.visible and not iconic and (self._self_iconified or self._user_minimized):
            # 用户点任务栏按钮恢复了最小化窗口：直接作为浮窗显示。
            self.visible = True
            self._self_iconified = False
            self._user_minimized = False
            self.manual_show = True
            self.tray_force_hidden = False
            self._auto_suppressed = False
            self._retract_at = None
            self._last_rev = -1
            self.logger.info("ui: restored by user; keeping overlay visible")
            self._notify_visibility()

    def close(self) -> None:
        self._stopped = True
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def post_action(self, action) -> None:
        """托盘线程只投递动作，由Tk主线程的下一次tick执行。"""
        self._ui_actions.put(action)

    def toggle_from_tray(self) -> None:
        if self.visible:
            self.tray_force_hidden = True
            self.manual_show = False
            self._auto_suppressed = True
            self._retract_at = None
            self._hide()
            self.logger.info("ui: hidden by user")
        else:
            self.tray_force_hidden = False
            self.manual_show = True
            self._auto_suppressed = False
            self._retract_at = None
            self._last_rev = -1
            self._show()
            self.logger.info("ui: shown by user; keeping overlay visible")

    def _hide(self) -> None:
        if self.visible:
            if not self._native_minimize():
                try:
                    self.root.withdraw()
                except tk.TclError:
                    pass
            self.visible = False
            self._self_iconified = True
            self._user_minimized = False
            self._taskbar_ready = True
            self._notify_visibility()

    def _show(self) -> None:
        if not self.visible:
            self.root.deiconify()
            if self._taskbar_hwnd and self._native_iconic():
                try:
                    import ctypes
                    ctypes.windll.user32.ShowWindow(self._taskbar_hwnd, 9)  # SW_RESTORE
                except Exception:
                    pass
            self.root.attributes("-topmost", True)
            self.visible = True
            self._taskbar_ready = True
            self._self_iconified = False
            self._user_minimized = False
            self._notify_visibility()
        self.root.lift()

    def _compact_mode(self) -> bool:
        """单显示器，或浮窗与游戏处在同一块屏幕时，只允许使用宽面板。"""
        return bool(self._same_screen)

    def _refresh_compact_metrics(self) -> None:
        """刷新当前游戏客户区、所在显示器、缩放和检测禁区；几何只用物理像素。"""
        monitors = enabled_monitors()
        game_rect = game_client_rect()
        if game_rect is not None:
            monitor = monitor_for_rect(game_rect, monitors)
        else:
            monitor = monitor_for_point(self.pos[0] + 80, self.pos[1] + 32, monitors)
        work = monitor.work if monitor.work[2] > monitor.work[0] and monitor.work[3] > monitor.work[1] else monitor.bounds
        scale = compact_scale(monitor, game_rect)
        self._compact_monitors = monitors
        self._compact_monitor = monitor
        self._compact_game_rect = game_rect
        self._compact_work = tuple(int(v) for v in work)
        self._compact_scale = scale
        self._compact_width = compact_width(monitor, scale)
        self._compact_obstacles = detection_obstacles(game_rect)

    def _compact_gap(self) -> int:
        return max(1, int(round(COMPACT_SAFETY_GAP * self._compact_scale)))

    def _set_compact_tab(self, tab: str) -> None:
        if tab not in {"offer", "build", "analysis"} or tab == self._compact_tab:
            return
        self._compact_tab = tab
        self._last_rev = -1

    def _sync_dock(self, now: float, *, force: bool = False) -> None:
        """浮窗不可见时，在游戏所在屏幕右缘显示可点击的「显示助手」吸附按钮。"""
        if self._stopped:
            return
        if self.visible:
            self._dock.hide()
            return
        if not force and now - self._last_dock_refresh < 0.35:
            return
        self._last_dock_refresh = now
        monitors = enabled_monitors()
        game_rect = game_client_rect()
        x, y, target = dock_position(game_rect, (self.pos[0], self.pos[1]), monitors, (DOCK_WIDTH, DOCK_HEIGHT))
        was_visible = self._dock.visible
        self._dock.show(x, y, DOCK_WIDTH, DOCK_HEIGHT)
        if not was_visible and self._dock.visible:
            overlay_screen = monitor_for_point(self.pos[0] + 80, self.pos[1] + 32, monitors)
            self.logger.info("ui: dock button shown x=%s y=%s w=%s h=%s game_screen=%s overlay_screen=%s",
                             x, y, DOCK_WIDTH, DOCK_HEIGHT, target.bounds, overlay_screen.bounds)

    def show_from_dock(self) -> None:
        """点击吸附按钮：仅本次手动显示，不改变长显开关；隐藏后按钮消失。"""
        if self._stopped:
            return
        self.tray_force_hidden = False
        self.manual_show = True
        self._auto_suppressed = False
        self._user_minimized = False
        self._retract_at = None
        self._last_rev = -1
        self._dock.hide()
        self._show()
        self.logger.info("ui: shown from dock button; temporary manual view (long_display=%s)", self.long_display)

    def _toggle_long_display(self) -> None:
        """人工切换长显；之后保持这个选择，直到屏幕同屏/不同屏关系发生切换。

        点击长显本身即明确指定后续显示策略，因此同时结束任务栏/托盘/吸附按钮
        带来的临时“手动查看”保持；否则关掉长显后窗口仍会被manual_show钉住。
        """
        self.manual_show = False
        self.long_display = not self.long_display
        if self.long_display:
            self._retract_at = None
        self._last_rev = -1
        self.logger.info("ui: long display=%s (manual)", "on" if self.long_display else "off")

    def _apply_screen_relation(self, same_screen: bool, *, overlay_screen=None, game_screen=None) -> bool:
        """仅当浮窗与游戏的同屏关系发生切换时自动改长显；平时不修正人工选择。

        同屏→不同屏：自动打开长显；不同屏→同屏：自动关闭长显。返回长显是否真的改变。
        """
        same_screen = bool(same_screen)
        if same_screen == self._same_screen or self.always_show:
            return False
        old_relation = "same" if self._same_screen else "different"
        new_relation = "same" if same_screen else "different"
        self._same_screen = same_screen
        new_long_display = not same_screen
        changed = self.long_display != new_long_display
        self.long_display = new_long_display
        if new_long_display:
            self._retract_at = None
        else:
            self._compact_tab = "offer"
        self._last_rev = -1
        self.logger.info("ui: screen relation changed %s->%s overlay_screen=%s game_screen=%s; long_display auto=%s%s",
                         old_relation, new_relation, overlay_screen, game_screen,
                         "on" if new_long_display else "off", "" if changed else " (already set)")
        return changed

    def _sync_screen_relation(self) -> None:
        """拖动结束后检测浮窗相对游戏是否换屏；只在同屏↔不同屏切换时更新长显。"""
        if self.always_show or self._drag is not None:
            return
        same_screen, overlay_monitor, game_monitor = screen_relation(
            (self.pos[0], self.pos[1]), game_client_rect(), enabled_monitors())
        self._apply_screen_relation(same_screen, overlay_screen=overlay_monitor.bounds,
                                    game_screen=game_monitor.bounds)

    def _persistent_view_requested(self) -> bool:
        """长显开启或主动查看时不随候选结束收回；手动隐藏/最小化优先。"""
        return bool((self.always_show or self.manual_show or self.long_display)
                    and not self.tray_force_hidden and not self._user_minimized)

    def _update_presence(self, candidate_active: bool, now: float) -> bool:
        """按蓝方块确认的候选界面状态显示，关闭后仅为自动弹出的浮窗保留3秒。

        长显开启时持续显示，手动隐藏/最小化仍优先且不会被新一轮候选打断；
        长显关闭时无论哪块屏幕都按候选题驱动，新轮次会重新允许自动弹出。
        """
        retracting = self._retract_at is not None
        if candidate_active:
            self._retract_at = None
            if retracting:
                self.logger.info("ui: candidate screen reappeared; auto-retract canceled")
            if not self._offer_active:
                # 长显关闭时，新一轮候选清除上一轮的手动抑制，允许重新自动弹出。
                self._compact_tab = "offer"
                self._auto_suppressed = False
                if not self.long_display:
                    self.tray_force_hidden = False
                    self._user_minimized = False
                self.logger.info("ui: candidate screen active (blue button); long_display=%s",
                                 "on" if self.long_display else "off")
            self._offer_active = True
        elif self._offer_active:
            self._offer_active = False
            self._auto_suppressed = False
            if self.visible and not self._persistent_view_requested():
                self._retract_at = now + AUTO_RETRACT_SECONDS
                self.logger.info("ui: candidate screen closed; auto-retract in %.1fs", AUTO_RETRACT_SECONDS)
            else:
                self._retract_at = None

        if self._retract_at is not None and not candidate_active:
            if now >= self._retract_at:
                self._retract_at = None
                self.logger.info("ui: auto-retract timer elapsed; minimizing")
            elif not self.visible or self.tray_force_hidden or self._user_minimized:
                # 收回期内用户已手动最小化/隐藏，不再保留或自动恢复。
                self._retract_at = None

        persistent = self._persistent_view_requested()
        auto_offer = bool(candidate_active and not self._auto_suppressed
                          and not self.tray_force_hidden and not self._user_minimized)
        grace = bool(self._retract_at is not None and self.visible
                     and not self.tray_force_hidden and not self._user_minimized)
        return persistent or auto_offer or grace

    def _tick(self) -> None:
        if self._stopped:
            return
        try:
            while True:
                action = self._ui_actions.get_nowait()
                try:
                    action()
                except Exception:
                    self.logger.exception("ui action failed")
                if self._stopped:
                    return
        except queue.Empty:
            pass
        self._sync_native_minimize_state()
        try:
            rev, game, offer, vision, _, selected_ids, last_offer, auto_status, offer_history = self.shared.snapshot()
            self._auto_status = auto_status
            self._offer_history = offer_history
            now = time.monotonic()
            self._sync_screen_relation()
            # 显隐由独立蓝方块监测驱动；OCR只负责补全候选内容。
            # 蓝方块监测不可用时回退到旧的OCR候选触发，保证仍可显示。
            presence_available = self.shared.presence_available()
            presence_open = self.shared.candidate_screen_open()
            candidate_active = presence_open if presence_available else (offer is not None)
            if candidate_active and offer is not None:
                self._presence_offer = offer
            if not candidate_active:
                self._presence_offer = None
            display_offer = self._presence_offer if candidate_active else None
            candidate_pending = bool(candidate_active and display_offer is None)
            active = self._update_presence(candidate_active, now)
            if active:
                was_visible = self.visible
                if not was_visible:
                    self.collapsed = False
                    self._show()
                if not self._last_active:
                    # 新一轮显示：强制展开并刷新一次。
                    self.collapsed = False
                    rev = -1
                if candidate_active and self.collapsed:
                    self.collapsed = False
                    rev = -1
                if rev != self._last_rev:
                    self._render(game, display_offer, vision, selected_ids, last_offer,
                                 candidate_pending=candidate_pending)
                    self._last_rev = rev
                now = time.monotonic()
                if now - self._last_topmost > 1.5:
                    try:
                        self.root.attributes("-topmost", True)
                    except tk.TclError:
                        pass
                    self._last_topmost = now
                self._last_active = True
            else:
                if self.visible:
                    self._hide()
                self._last_active = False
                self._last_rev = -2
            self._last_active = bool(active)
            self._sync_dock(now)
        except Exception:
            self.logger.exception("ui tick failed")
        if not self._stopped:
            self.root.after(90, self._tick)

    def _apply_geometry(self) -> None:
        self.root.update_idletasks()
        if self._compact_mode():
            self._refresh_compact_metrics()
            width = int(self._compact_width)
            height = max(56, int(self.surface.winfo_reqheight()) + 2)
            gap = self._compact_gap()
            if self._drag is not None:
                # 自由拖动期间即使OCR/选择状态刷新触发重排，也保持鼠标正在拖动的位置；
                # 松手时才统一吸附到最近安全位置。
                x, y = int(self.display_pos[0]), int(self.display_pos[1])
                self._compact_height = height
                self.root.geometry(f"{width}x{height}{_offset(x)}{_offset(y)}")
                self.root.update_idletasks()
                return
            x, y = int(self.display_pos[0]), int(self.display_pos[1])
            rect = (x, y, x + width, y + height)
            position_set = bool(getattr(self, "_compact_position_set", False))
            if not position_set:
                # 未由用户拖动过时，默认贴在游戏屏左下安全区底部；高度变化时保持底边稳定，
                # 避免“待识别在顶部、候选出来后突然跳到左下”的视觉跳动。
                margin = int(round(8 * self._compact_scale))
                work = self._compact_work
                desired_x = int(work[0]) + int(round(48 * self._compact_scale))
                desired_y = int(work[3]) - height - margin
                pos = nearest_safe_position(desired_x, desired_y, width, height,
                                            work, self._compact_obstacles, gap)
                if pos is not None:
                    x, y = int(pos[0]), int(pos[1])
                    self.pos = [x, y]
                    self.display_pos = [x, y]
                else:
                    if not getattr(self, "_compact_layout_warned", False):
                        self.logger.warning("ui: compact panel has no safe position work=%s size=%sx%s obstacles=%s",
                                            self._compact_work, width, height, list(self._compact_obstacles))
                        self._compact_layout_warned = True
                    x, y = int(work[0]), int(work[1])
                    self.pos = [x, y]
                    self.display_pos = [x, y]
            elif not compact_rect_safe(rect, self._compact_work, self._compact_obstacles, gap):
                pos = nearest_safe_position(int(self.pos[0]), int(self.pos[1]), width, height,
                                            self._compact_work, self._compact_obstacles, gap)
                if pos is None:
                    if not getattr(self, "_compact_layout_warned", False):
                        self.logger.warning("ui: compact panel has no safe position work=%s size=%sx%s obstacles=%s",
                                            self._compact_work, width, height, list(self._compact_obstacles))
                        self._compact_layout_warned = True
                    pos = (int(self._compact_work[0]), int(self._compact_work[1]))
                x, y = int(pos[0]), int(pos[1])
                self.pos = [x, y]
                self.display_pos = [x, y]
            if compact_rect_safe((x, y, x + width, y + height), self._compact_work,
                                 self._compact_obstacles, gap):
                self._compact_layout_warned = False
            self._compact_height = height
            self.root.geometry(f"{width}x{height}{_offset(x)}{_offset(y)}")
            self.root.update_idletasks()
            return
        h = max(56, self.surface.winfo_reqheight() + 2)
        self.display_pos = list(fit_window_position(self.pos[0], self.pos[1], h))
        self.root.geometry(f"{WIDTH}x{h}{_offset(self.display_pos[0])}{_offset(self.display_pos[1])}")
        self.root.update_idletasks()

    # ---------- dragging / buttons ----------
    def _drag_start(self, event) -> None:
        if self._compact_mode():
            # 拖动开始前刷新一次游戏窗口/显示器禁区，避免窗口刚移动或换分辨率后使用旧禁区。
            self._refresh_compact_metrics()
        self._drag = (event.x_root, event.y_root, self.display_pos[0], self.display_pos[1])

    def _drag_move(self, event) -> None:
        if not self._drag:
            return
        x0, y0, px, py = self._drag
        nx = px + event.x_root - x0
        ny = py + event.y_root - y0
        if self._compact_mode():
            height = max(56, int(self.root.winfo_height()))
            # 拖动中自由跟手：允许经过OCR/蓝按钮/亮度采样禁区，也允许拖去其他屏幕。
            # 不在这里吸附或拒绝；松手时由 _drag_end 统一找最近合法落点。
            nx, ny = fit_window_position(nx, ny, height)
            self.pos = [nx, ny]
            self.display_pos = [nx, ny]
            self.root.geometry(f"{_offset(nx)}{_offset(ny)}")
            return
        # 允许跨屏拖动，但不要把标题栏拖到屏幕最上方之外而无法抓回。
        nx, ny = fit_window_position(nx, ny, max(56, self.root.winfo_height()))
        self.pos = [nx, ny]
        self.display_pos = [nx, ny]
        self.root.geometry(f"{_offset(nx)}{_offset(ny)}")

    def _drag_end(self, _event=None) -> None:
        drag = self._drag
        if drag is None:
            return
        _, _, old_x, old_y = drag
        moved = bool((self.display_pos[0], self.display_pos[1]) != (old_x, old_y))
        was_compact = self._compact_mode()
        self._drag = None
        self._sync_screen_relation()
        if moved and self._compact_mode():
            # 松手后吸附：合法落点保持不动；落在禁区/越界处则移动到最近可放置点。
            self._compact_position_set = True
            if was_compact:
                self._refresh_compact_metrics()
                width = max(1, int(self.root.winfo_width()))
                height = max(56, int(self.root.winfo_height()))
                gap = self._compact_gap()
                raw_x, raw_y = int(self.display_pos[0]), int(self.display_pos[1])
                pos = nearest_safe_position(raw_x, raw_y, width, height, self._compact_work,
                                            self._compact_obstacles, gap)
                if pos is None:
                    # 面板高度在拖动期间变化/屏幕刚变化时，回退到拖动开始前的合法位置附近。
                    pos = nearest_safe_position(int(old_x), int(old_y), width, height, self._compact_work,
                                                self._compact_obstacles, gap)
                if pos is None:
                    if not getattr(self, "_compact_layout_warned", False):
                        self.logger.warning("ui: compact panel has no safe snap position work=%s size=%sx%s obstacles=%s",
                                            self._compact_work, width, height, list(self._compact_obstacles))
                        self._compact_layout_warned = True
                    pos = (int(self._compact_work[0]), int(self._compact_work[1]))
                x, y = int(pos[0]), int(pos[1])
                self.pos = [x, y]
                self.display_pos = [x, y]
                self.root.geometry(f"{_offset(x)}{_offset(y)}")
                self.root.update_idletasks()
                if (x, y) != (raw_x, raw_y):
                    self.logger.info("ui: compact snapped drop=(%s,%s) to=(%s,%s)", raw_x, raw_y, x, y)
        if moved and self.persist_position and (self.display_pos[0], self.display_pos[1]) != (old_x, old_y):
            ok = save_position(self.display_pos[0], self.display_pos[1], self.position_file)
            if ok:
                self.logger.info("ui: position saved x=%s y=%s", self.display_pos[0], self.display_pos[1])
            else:
                self.logger.warning("ui: position save failed")

    def _bind_drag(self, widget) -> None:
        widget.bind("<ButtonPress-1>", self._drag_start)
        widget.bind("<B1-Motion>", self._drag_move)
        widget.bind("<ButtonRelease-1>", self._drag_end)

    def _toggle_collapse(self) -> None:
        if self._compact_mode():
            return
        self.collapsed = not self.collapsed
        self._last_rev = -1

    # ---------- small builders ----------
    def _label(self, parent, text: str, *, size: int = 10, weight: str = "normal", fg: str = TEXT,
               bg: str = BG, **kw) -> tk.Label:
        return tk.Label(parent, text=text, font=_font(size, weight), fg=fg, bg=bg, **kw)

    def _button(self, parent, text: str, command, **kw) -> tk.Label:
        normal_fg = kw.pop("fg", MUTED)
        lab = tk.Label(parent, text=text, font=_font(11), fg=normal_fg, bg=BG, cursor="hand2",
                       padx=6, pady=1, **kw)
        lab.bind("<Button-1>", lambda _e: command())
        lab.bind("<Enter>", lambda _e: lab.configure(fg=TEXT))
        lab.bind("<Leave>", lambda _e: lab.configure(fg=normal_fg))
        return lab

    def _section_header(self, parent, title: str, subtitle: str = "", bg: str = BG) -> tk.Frame:
        row = tk.Frame(parent, bg=bg)
        self._label(row, title, size=11, weight="bold", fg=TEXT, bg=bg).pack(side="left")
        if subtitle:
            self._label(row, subtitle, size=9, fg=MUTED, bg=bg).pack(side="right")
        return row

    def _status_chip(self, parent, text: str, fg: str, bg: str) -> tk.Label:
        return tk.Label(parent, text=text, font=_font(9, "bold"), fg=fg, bg=bg, padx=9, pady=3)

    # ---------- 单屏宽面板（像素字号，固定避开检测区域） ----------
    def _clabel(self, parent, text: str, *, px: float = 12, weight: str = "normal",
                fg: str = TEXT, bg: str = BG, **kw) -> tk.Label:
        return tk.Label(parent, text=text, font=_px_font(px, weight), fg=fg, bg=bg, **kw)

    def _cbutton(self, parent, text: str, command, *, px: float = 12, weight: str = "normal",
                 fg: str = MUTED, bg: str = BG, padx: float = 6, pady: float = 1) -> tk.Label:
        lab = tk.Label(parent, text=text, font=_px_font(px, weight), fg=fg, bg=bg,
                       padx=max(0, int(round(padx))), pady=max(0, int(round(pady))), cursor="hand2")
        lab.bind("<Button-1>", lambda _e: command())
        return lab

    def _render_compact(self, game: GameInfo, offer: OfferInfo | None, vision: str,
                        selected_ids: tuple[int, ...], last_offer: OfferInfo | None = None,
                        *, candidate_pending: bool = False) -> None:
        for child in self.surface.winfo_children():
            child.destroy()
        self._refresh_compact_metrics()
        s = float(self._compact_scale)
        width = int(self._compact_width)
        pad = int(round(14 * s))
        candidate_visual = bool(offer is not None or candidate_pending)
        self.outer.configure(bg=GOLD if candidate_visual else BORDER)
        self.surface.configure(bg=BG)
        bundle = self.meta.champion(game.champion_id) if game.champion_id is not None else None
        loadout = (build_loadout(self.meta, bundle, selected_ids, game.enemies, own_item_ids=game.own_item_ids)
                   if bundle is not None else None)
        advice = (loadout.context if loadout is not None else
                  analyze_context(self.meta, None, game.enemies) if game.enemies else None)
        ranked = self.meta.rank_offer_for_champion(bundle.id if bundle else None, list(offer.names)) if offer else []
        reroll = assess_reroll(bundle.name if bundle else "", ranked, offer.detected_count) if offer and ranked else None
        if self._compact_tab not in {"offer", "build", "analysis"}:
            self._compact_tab = "offer"

        header = tk.Frame(self.surface, bg=BG)
        header.pack(fill="x", padx=pad, pady=(int(round(3 * s)), 0))
        self._bind_drag(header)
        brand = self._clabel(header, "◆ 海克斯助手", px=15 * s, weight="bold", fg=GOLD, bg=BG)
        brand.pack(side="left")
        self._bind_drag(brand)
        if bundle is not None:
            who = self._clabel(header, f"  {bundle.name} · 已选 {len(selected_ids)} 个",
                               px=12 * s, fg=SUBTLE, bg=BG)
            who.pack(side="left")
            self._bind_drag(who)
        elif game.in_game:
            who = self._clabel(header, "  正在识别英雄", px=12 * s, fg=SUBTLE, bg=BG)
            who.pack(side="left")
            self._bind_drag(who)

        close_btn = self._cbutton(header, "✕", self.close, px=13 * s, fg=MUTED, bg=BG,
                                  padx=4 * s, pady=0)
        close_btn.pack(side="right")
        hide_btn = self._cbutton(header, "隐藏", self.toggle_from_tray, px=12 * s, fg=MUTED, bg=BG,
                                 padx=5 * s, pady=0)
        hide_btn.pack(side="right", padx=(0, int(round(3 * s))))
        long_btn = self._cbutton(header, "长显:开" if self.long_display else "长显:关", self._toggle_long_display,
                                 px=12 * s, weight="bold", fg=GOLD if self.long_display else MUTED,
                                 bg=BG, padx=5 * s, pady=0)
        long_btn.pack(side="right", padx=(0, int(round(4 * s))))
        if offer:
            status_text, status_fg, status_bg = "◆ 海克斯已弹出", GOLD, GOLD_DARK
        elif candidate_pending:
            status_text, status_fg, status_bg = "◆ 正在识别候选", GOLD, GOLD_DARK
        elif game.in_game:
            status_text, status_fg, status_bg = "● 对局监控中", GREEN, "#123428"
        elif game.phase == "champ_select":
            status_text, status_fg, status_bg = "● 选人阶段", "#8BD5FF", "#12304A"
        else:
            status_text, status_fg, status_bg = "● 待命中", SUBTLE, PANEL_LIGHT
        self._clabel(header, status_text, px=11 * s, weight="bold", fg=status_fg, bg=status_bg,
                     padx=int(round(8 * s)), pady=int(round(1 * s))).pack(
            side="right", padx=(0, int(round(8 * s))))

        tabs = tk.Frame(self.surface, bg=BG)
        tabs.pack(fill="x", padx=pad, pady=(int(round(2 * s)), int(round(2 * s))))
        for key, label in (("offer", "候选"), ("build", "出装"), ("analysis", "分析")):
            active = self._compact_tab == key
            self._cbutton(tabs, label, lambda k=key: self._set_compact_tab(k), px=12 * s, weight="bold",
                          fg="#1D1607" if active else SUBTLE, bg=GOLD if active else PANEL,
                          padx=13 * s, pady=2 * s).pack(side="left", padx=(0, int(round(5 * s))))
        summary_text, summary_fg = "", GOLD
        if offer and ranked:
            if reroll is not None and reroll.is_reroll:
                summary_text = "◆ 建议刷新 · 本次候选整体偏弱"
            elif reroll is not None and reroll.verdict == "unknown":
                summary_text = f"◆ 暂定最高顺位「{ranked[0].name}」"
            else:
                summary_text = f"◆ 优先拿「{ranked[0].name}」"
            summary_text += f" · 已识别 {offer.detected_count} 张"
        elif offer:
            summary_text = "◆ 已检测到候选，正在匹配统计"
        elif candidate_pending:
            summary_text = "◆ 已检测到海克斯候选，正在识别文字…"
        elif self._auto_status and self._auto_status != "待机":
            summary_text, summary_fg = "● " + self._auto_status, SUBTLE
        if summary_text:
            self._clabel(tabs, summary_text, px=12 * s, weight="bold", fg=summary_fg, bg=BG).pack(
                side="right", padx=(int(round(6 * s)), 0))

        body = tk.Frame(self.surface, bg=BG)
        body.pack(fill="x", padx=pad)
        inner_w = max(200, width - 2 * pad)
        if self._compact_tab == "build":
            self._render_compact_build(body, bundle, loadout, selected_ids, inner_w, s)
        elif self._compact_tab == "analysis":
            self._render_compact_analysis(body, bundle, offer, ranked, reroll, advice, loadout,
                                          inner_w, s)
        else:
            self._render_compact_offer_tab(body, game, bundle, offer, ranked, reroll,
                                           selected_ids, loadout, inner_w, s,
                                           candidate_pending=candidate_pending)
        self._apply_geometry()

    def _compact_selected_chips(self, parent, selected_ids: tuple[int, ...], inner_w: int, s: float,
                                *, in_row: bool = True) -> None:
        """已选海克斯用可点击撤销的流式小标签；宽度不足时自动换行。"""
        px = 9 * s
        padx, pady = int(round(3 * s)), int(round(1 * s))
        font = tkfont.Font(root=self.root, family=FONT, size=-max(1, int(round(px))), weight="bold")
        gap = int(round(2 * s))
        container = tk.Frame(parent, bg=BG)
        if in_row:
            container.pack(side="left", fill="x", expand=True)
        else:
            container.pack(fill="x")
        row = tk.Frame(container, bg=BG)
        row.pack(side="top", fill="x")
        used = 0
        for aid in selected_ids:
            aug = self.meta.augments_by_id.get(aid)
            nm = aug.get("name", f"#{aid}") if aug else f"#{aid}"
            text = f"✓ {nm} ×"
            chip_w = font.measure(text) + 2 * padx
            if used and used + gap + chip_w > inner_w:
                row = tk.Frame(container, bg=BG)
                row.pack(side="top", fill="x")
                used = 0
            self._cbutton(row, text, lambda a=aid: self._remove_selected(a), px=px, weight="bold",
                          fg="#B4F5D3", bg="#15372F", padx=padx, pady=pady).pack(
                side="left", padx=(0, gap), pady=(0, int(round(1 * s))))
            used += gap + chip_w

    def _compact_summary_rows(self, parent, selected_ids: tuple[int, ...],
                              loadout: LoadoutAdvice | None, inner_w: int, s: float) -> None:
        """宽面板底部的已选/推荐出装各占一行；空间不足由 Tk 自动换行，不截断。"""
        tk.Frame(parent, bg=BORDER, height=1).pack(fill="x", pady=(int(round(4 * s)), int(round(3 * s))))
        title_px = 11 * s
        title_w = int(round(50 * s))

        selected_row = tk.Frame(parent, bg=BG)
        selected_row.pack(fill="x", pady=(0, int(round(2 * s))))
        holder = tk.Frame(selected_row, bg=BG, width=title_w, height=max(16, int(round(20 * s))))
        holder.pack_propagate(False)
        holder.pack(side="left", anchor="n")
        self._clabel(holder, "已选", px=title_px, weight="bold", fg=GREEN, bg=BG).pack(side="left", anchor="n")
        if selected_ids:
            self._compact_selected_chips(selected_row, selected_ids, inner_w - title_w, s)
        else:
            self._clabel(selected_row, "尚未记录", px=title_px, fg=MUTED, bg=BG).pack(side="left")

        item_row = tk.Frame(parent, bg=BG)
        item_row.pack(fill="x")
        holder = tk.Frame(item_row, bg=BG, width=title_w, height=max(16, int(round(20 * s))))
        holder.pack_propagate(False)
        holder.pack(side="left", anchor="n")
        self._clabel(holder, "推荐出装", px=title_px, weight="bold", fg=CYAN, bg=BG).pack(side="left", anchor="n")
        items = list(loadout.items) if loadout is not None else []
        text = " › ".join(item.name for item in items) if items else "暂无推荐"
        self._clabel(item_row, text, px=11 * s, fg=TEXT if items else MUTED, bg=BG,
                     wraplength=max(80, inner_w - title_w - int(round(8 * s))),
                     justify="left", anchor="w").pack(side="left", fill="x", expand=True, anchor="w")

    def _compact_offer_row(self, parent, index: int, aug: RankedAugment,
                           reroll: RerollAdvice | None, selected_ids: tuple[int, ...],
                           inner_w: int, count: int, s: float) -> tk.Frame:
        """464px宽面板的纵向候选行。三卡保留两行效果摘要；四卡压成两行总量以守住高度。"""
        is_best = index == 0
        reroll_mode = bool(reroll is not None and reroll.is_reroll)
        if is_best and reroll_mode:
            card_bg, border = "#2A2118", REROLL
        elif is_best:
            card_bg, border = "#14282C", aug.rarity_fg
        else:
            card_bg, border = PANEL, BORDER
        card = tk.Frame(parent, bg=card_bg, highlightbackground=border,
                        highlightthickness=max(1, int(round(s))))
        inner = tk.Frame(card, bg=card_bg)
        inner.pack(fill="x", padx=int(round(8 * s)), pady=int(round(1 * s)))
        top = tk.Frame(inner, bg=card_bg)
        top.pack(fill="x")
        if is_best and reroll_mode:
            badge_text, badge_bg, badge_fg = "相对最好", REROLL, "#261406"
        elif is_best:
            badge_text, badge_bg, badge_fg = "首选", GOLD, "#1D1607"
        else:
            badge_text, badge_bg, badge_fg = f"第{index + 1}顺位", "#2A3A54", "#D5E0EE"
        self._clabel(top, badge_text, px=10 * s, weight="bold", fg=badge_fg, bg=badge_bg,
                     padx=int(round(6 * s)), pady=int(round(1 * s))).pack(side="left")
        name_fg = aug.rarity_fg if is_best and not reroll_mode else (GOLD if is_best else TEXT)
        self._clabel(top, " " + aug.name, px=14 * s, weight="bold", fg=name_fg, bg=card_bg).pack(side="left")
        self._clabel(top, aug.rarity_label, px=9.5 * s, weight="bold", fg=aug.rarity_fg, bg=aug.rarity_bg,
                     padx=int(round(5 * s)), pady=0).pack(side="left", padx=(int(round(5 * s)), 0))
        already = aug.id in selected_ids
        if already:
            self._clabel(top, "✓ 已选这张", px=10 * s, weight="bold", fg=GREEN, bg="#173B31",
                         padx=int(round(6 * s)), pady=int(round(1 * s))).pack(side="right")
        else:
            self._cbutton(top, "我选了这张", lambda a=aug.id: self._mark_selected(a),
                          px=10 * s, weight="bold", fg="#D9E5F5", bg="#233550",
                          padx=6 * s, pady=1 * s).pack(side="right")

        bits = []
        if aug.rank is not None:
            bits.append(f"本命榜 #{aug.rank}/{aug.total or '—'}")
        else:
            bits.append("本命样本不足")
        if aug.win_rate is not None:
            bits.append(f"胜率 {pct(aug.win_rate)}")
        stats = " · ".join(bits)
        wrap = max(120, inner_w - int(round(20 * s)))
        # 464px宽时空间只够每张卡两行细节：统计与效果摘要合在一个自动换行的标签里。
        # 三卡允许细节自然换成两行；四卡用更短的统计和效果，固定只占一行。
        if count <= 3:
            text = stats
            if aug.description:
                text += " · 效果：" + short_effect(aug.description, limit=48)
            self._clabel(inner, text, px=10 * s, fg=SUBTLE, bg=card_bg,
                         wraplength=wrap, justify="left", anchor="w").pack(
                anchor="w", pady=0)
        else:
            short_bits = [f"本命#{aug.rank}/{aug.total or '—'}" if aug.rank is not None else "本命样本不足"]
            if aug.win_rate is not None:
                short_bits.append(f"胜率 {pct(aug.win_rate)}")
            text = " · ".join(short_bits)
            if aug.description:
                text += " · 效果：" + short_effect(aug.description, limit=24)
            self._clabel(inner, text, px=10 * s, fg=SUBTLE, bg=card_bg,
                         justify="left", anchor="w").pack(
                anchor="w", pady=0)
        return card

    def _render_compact_offer_tab(self, parent, game: GameInfo, bundle: ChampionBundle | None,
                                  offer: OfferInfo | None, ranked: list[RankedAugment],
                                  reroll: RerollAdvice | None, selected_ids: tuple[int, ...],
                                  loadout: LoadoutAdvice | None, inner_w: int, s: float,
                                  *, candidate_pending: bool = False) -> None:
        if offer is not None:
            if not ranked:
                self._clabel(parent, "检测到海克斯候选，但暂时未能匹配到统计，请看清游戏内卡牌。",
                             px=13 * s, fg=GOLD, bg=BG).pack(anchor="w", pady=int(round(8 * s)))
            else:
                n = len(ranked)
                for i, aug in enumerate(ranked):
                    self._compact_offer_row(parent, i, aug, reroll, selected_ids, inner_w, n, s).pack(
                        fill="x", pady=(0, int(round(1 * s))) if i < n - 1 else 0)
            self._compact_summary_rows(parent, selected_ids, loadout, inner_w, s)
            return
        if candidate_pending:
            banner = tk.Frame(parent, bg=GOLD_DARK)
            banner.pack(fill="x", pady=(0, int(round(5 * s))))
            self._clabel(banner, "◆ 已检测到海克斯候选，正在识别候选文字…", px=15 * s, weight="bold",
                         fg=GOLD, bg=GOLD_DARK, padx=int(round(12 * s)), pady=int(round(5 * s))).pack(anchor="w")
            self._compact_summary_rows(parent, selected_ids, loadout, inner_w, s)
            return
        if bundle is not None and game.in_game:
            rows = self.meta.top_augments(bundle.id, limit=5)
            self._clabel(parent, "当前没有待选海克斯 · 本命适配推荐 Top 5", px=13 * s, weight="bold",
                         fg=GOLD, bg=BG).pack(anchor="w", pady=(0, int(round(4 * s))))
            if rows:
                for i, aug in enumerate(rows, 1):
                    row = tk.Frame(parent, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
                    row.pack(fill="x", pady=(0, int(round(2 * s))))
                    bx = tk.Frame(row, bg=PANEL)
                    bx.pack(fill="x", padx=int(round(7 * s)), pady=int(round(2 * s)))
                    self._clabel(bx, f"{i}.", px=11 * s, weight="bold",
                                 fg=GOLD if i == 1 else MUTED, bg=PANEL).pack(side="left")
                    self._clabel(bx, aug.name, px=12.5 * s, weight="bold",
                                 fg=GOLD if i == 1 else TEXT, bg=PANEL).pack(side="left", padx=(int(round(3 * s)), 0))
                    self._clabel(bx, aug.rarity_label, px=9.5 * s, weight="bold", fg=aug.rarity_fg,
                                 bg=aug.rarity_bg, padx=int(round(4 * s)), pady=0).pack(
                        side="left", padx=(int(round(5 * s)), 0))
                    bits = []
                    if aug.rank is not None:
                        bits.append(f"本命#{aug.rank}")
                    if aug.win_rate is not None:
                        bits.append(f"胜率 {pct(aug.win_rate)}")
                    self._clabel(bx, " · ".join(bits), px=10 * s, fg=SUBTLE, bg=PANEL).pack(side="right")
            self._compact_summary_rows(parent, selected_ids, loadout, inner_w, s)
            return

        if game.in_game:
            message = "等待识别本局英雄与推荐数据…"
        elif game.phase == "champ_select":
            message = "选人阶段，进入对局后会在海克斯弹出时显示建议。"
        else:
            message = "等待开局，进入海克斯大乱斗后会自动显示建议。"
        self._clabel(parent, message, px=14 * s, weight="bold", fg=SUBTLE, bg=BG,
                     wraplength=inner_w, justify="left").pack(anchor="w", pady=int(round(10 * s)))
        self._compact_summary_rows(parent, selected_ids, loadout, inner_w, s)

    def _compact_scroll_host(self, parent, inner_w: int, s: float) -> tuple[tk.Frame, int, tk.Canvas]:
        """固定高度的可滚动详情区域；宽面板本身不会因为展开详情而变高。"""
        height = max(96, int(round(198 * s)))
        holder = tk.Frame(parent, bg=BG)
        holder.pack(fill="x")
        canvas = tk.Canvas(holder, bg=BG, highlightthickness=0, bd=0, height=height, width=inner_w)
        scrollbar = tk.Scrollbar(holder, orient="vertical", command=canvas.yview,
                                 width=max(8, int(round(10 * s))), bg=PANEL_LIGHT, troughcolor=BG,
                                 activebackground=BORDER, relief="flat", borderwidth=0, highlightthickness=0)
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        content_w = max(120, inner_w - max(12, int(round(17 * s))))
        inner = tk.Frame(canvas, bg=BG)
        window_id = canvas.create_window((0, 0), window=inner, anchor="nw", width=content_w)

        def _scroll_region(_event=None):
            canvas.configure(scrollregion=canvas.bbox("all"))

        def _wheel(event):
            delta = -1 if event.delta > 0 else 1
            canvas.yview_scroll(delta * 3, "units")

        inner.bind("<Configure>", _scroll_region)
        canvas.bind("<MouseWheel>", _wheel)
        return inner, content_w, canvas

    def _bind_compact_wheel(self, widget: tk.Misc, canvas: tk.Canvas) -> None:
        """详情页中指针在任意文字上时，滚轮也能滚动当前详情区域。"""
        def _wheel(event):
            canvas.yview_scroll(-3 if event.delta > 0 else 3, "units")

        try:
            widget.bind("<MouseWheel>", _wheel)
            for child in widget.winfo_children():
                self._bind_compact_wheel(child, canvas)
        except tk.TclError:
            pass

    def _render_compact_build(self, parent, bundle: ChampionBundle | None, loadout: LoadoutAdvice | None,
                              selected_ids: tuple[int, ...], inner_w: int, s: float) -> None:
        inner, content_w, canvas = self._compact_scroll_host(parent, inner_w, s)
        pad = int(round(10 * s))
        content = tk.Frame(inner, bg=BG)
        content.pack(fill="x", padx=pad, pady=(int(round(2 * s)), pad))
        wrap = max(120, content_w - 2 * pad - int(round(6 * s)))

        self._clabel(content, "本局已选海克斯", px=14 * s, weight="bold", fg=GREEN, bg=BG).pack(
            anchor="w", pady=(0, int(round(2 * s))))
        if selected_ids:
            self._compact_selected_chips(content, selected_ids, wrap, s, in_row=False)
        else:
            self._clabel(content, "尚未记录。候选页可点每张卡的「我选了这张」手动补记。",
                         px=11 * s, fg=SUBTLE, bg=BG, wraplength=wrap, justify="left").pack(anchor="w")
        if self._auto_status:
            self._clabel(content, "● " + self._auto_status, px=10 * s, fg=MUTED, bg=BG).pack(
                anchor="w", pady=(int(round(1 * s)), 0))

        if loadout is None:
            self._clabel(content, "等待识别英雄后生成推荐出装。", px=12 * s, fg=MUTED, bg=BG).pack(
                anchor="w", pady=(int(round(10 * s)), 0))
            self._bind_compact_wheel(inner, canvas)
            return
        title_row = tk.Frame(content, bg=BG)
        title_row.pack(fill="x", pady=(int(round(6 * s)), int(round(3 * s))))
        self._clabel(title_row, "本局推荐出装", px=14 * s, weight="bold", fg=TEXT, bg=BG).pack(side="left")
        self._clabel(title_row, f"6格 · {loadout.style_label}", px=11 * s, fg=CYAN, bg=BG).pack(side="right")
        box_bg = "#101A2B"
        box = tk.Frame(content, bg=box_bg, highlightbackground="#36506F", highlightthickness=1)
        box.pack(fill="x")
        bx = tk.Frame(box, bg=box_bg)
        bx.pack(fill="x", padx=pad, pady=int(round(7 * s)))
        if loadout.adjusted:
            if loadout.purchase_signals and loadout.evidence_text:
                cause = "已购装备与已选海克斯"
            elif loadout.purchase_signals:
                cause = "已购装备"
            else:
                cause = "已选海克斯"
            self._clabel(bx, f"◆ 已按{cause}调整路线：{loadout.baseline_label} → {loadout.style_label}",
                         px=11 * s, weight="bold", fg=REROLL, bg=box_bg, wraplength=wrap, justify="left").pack(
                anchor="w", pady=(0, int(round(1 * s))))
            if loadout.purchase_signals:
                self._clabel(bx, "装备依据：" + "；".join(loadout.purchase_signals[:2]), px=10 * s,
                             fg=CYAN, bg=box_bg, wraplength=wrap, justify="left").pack(anchor="w")
        elif loadout.purchase_signals:
            self._clabel(bx, f"已购装备倾向：{'；'.join(loadout.purchase_signals[:2])}；沿用「{loadout.style_label}」",
                         px=10 * s, fg=GREEN, bg=box_bg, wraplength=wrap, justify="left").pack(anchor="w")
        elif loadout.evidence_text:
            self._clabel(bx, f"已选海克斯倾向：{loadout.evidence_text}；沿用「{loadout.style_label}」",
                         px=10 * s, fg=GREEN, bg=box_bg, wraplength=wrap, justify="left").pack(anchor="w")
        elif selected_ids:
            self._clabel(bx, f"已选海克斯未触发路线变化，沿用「{loadout.style_label}」",
                         px=10 * s, fg=MUTED, bg=box_bg).pack(anchor="w")
        for line in loadout.synergy_lines:
            self._clabel(bx, "◆ 装备联动优先级↑ " + line, px=10 * s, weight="bold", fg="#E8B4FF",
                         bg=box_bg, wraplength=wrap, justify="left").pack(anchor="w")

        source_colors = {"核心": GOLD, "鞋子": CYAN, "针对": REROLL, "补装": SUBTLE, "已有": GREEN,
                         "联动": "#E8B4FF", "命运": "#FF8FD8"}
        for idx, item in enumerate(loadout.items, 1):
            row = tk.Frame(bx, bg=box_bg)
            row.pack(fill="x", pady=(0, int(round(1 * s))))
            color = source_colors.get(item.source, SUBTLE)
            self._clabel(row, f"{idx}.", px=11 * s, weight="bold", fg=color, bg=box_bg).pack(side="left")
            self._clabel(row, item.name, px=13 * s, weight="bold", fg=TEXT, bg=box_bg).pack(
                side="left", padx=(int(round(4 * s)), 0))
            self._clabel(row, item.source_text, px=10 * s, fg=color, bg=PANEL_LIGHT,
                         padx=int(round(5 * s)), pady=0).pack(side="left", padx=(int(round(6 * s)), 0))
            if item.source in {"针对", "联动"} and item.early:
                self._clabel(row, item.early, px=10 * s, fg=MUTED, bg=box_bg).pack(side="right")
            if item.source in {"针对", "联动", "命运"} and item.why:
                self._clabel(bx, "　　" + item.why, px=10 * s, fg="#B8C6D9", bg=box_bg,
                             wraplength=max(120, wrap - int(round(20 * s))), justify="left").pack(anchor="w")
        if loadout.alternatives:
            alt_bits = []
            for alt in loadout.alternatives:
                alt_bits.append(f"{alt.name}（针对{alt.tag}）" if alt.source == "针对" and alt.tag else alt.name)
            self._clabel(bx, "备选/可替换：" + " · ".join(alt_bits), px=10 * s, fg=MUTED, bg=box_bg,
                         wraplength=wrap, justify="left").pack(anchor="w", pady=(int(round(4 * s)), 0))
        for note in loadout.notes:
            self._clabel(bx, note, px=10 * s, fg="#F2C17D", bg=box_bg, wraplength=wrap,
                         justify="left").pack(anchor="w", pady=(int(round(3 * s)), 0))
        extras = []
        if loadout.spells:
            extras.append("召唤师技能 " + " + ".join(loadout.spells))
        if loadout.skill_text:
            extras.append("加点 " + loadout.skill_text)
        if extras:
            self._clabel(bx, " · ".join(extras), px=10 * s, fg=SUBTLE, bg=box_bg,
                         wraplength=wrap, justify="left").pack(anchor="w", pady=(int(round(4 * s)), 0))
        self._bind_compact_wheel(inner, canvas)

    def _render_compact_analysis(self, parent, bundle: ChampionBundle | None, offer: OfferInfo | None,
                                 ranked: list[RankedAugment], reroll: RerollAdvice | None,
                                 advice: ContextAdvice | None, loadout: LoadoutAdvice | None,
                                 inner_w: int, s: float) -> None:
        inner, content_w, canvas = self._compact_scroll_host(parent, inner_w, s)
        pad = int(round(10 * s))
        content = tk.Frame(inner, bg=BG)
        content.pack(fill="x", padx=pad, pady=(int(round(2 * s)), pad))
        wrap = max(120, content_w - 2 * pad - int(round(6 * s)))

        def block(title: str, text: str, color: str = GOLD, bg: str = PANEL_LIGHT) -> None:
            box = tk.Frame(content, bg=bg)
            box.pack(fill="x", pady=(0, int(round(5 * s))))
            self._clabel(box, title, px=11 * s, weight="bold", fg=color, bg=bg,
                         padx=int(round(9 * s)), pady=int(round(5 * s))).pack(side="left", anchor="n")
            self._clabel(box, text, px=11 * s, fg=TEXT, bg=bg, wraplength=max(120, wrap - int(round(104 * s))),
                         justify="left", padx=0, pady=int(round(5 * s))).pack(side="left", anchor="w")

        if self._auto_status:
            self._clabel(content, "● 自动识别状态：" + self._auto_status, px=10.5 * s, fg=SUBTLE, bg=BG).pack(
                anchor="w", pady=(0, int(round(3 * s))))
        if offer is not None and ranked and reroll is not None:
            if reroll.is_reroll:
                block("刷新建议", reroll.detail + " 刷新次数以游戏内为准，助手不会代点。", REROLL, "#2A1C14")
            elif reroll.verdict == "unknown":
                block("识别提示", reroll.detail, GOLD)
            else:
                block("选择结论", self._conclusion_text(bundle, ranked), GOLD)
        elif offer is not None:
            self._clabel(content, "候选已经识别，等待统计匹配后给出选择结论。", px=12 * s, fg=SUBTLE, bg=BG,
                         wraplength=wrap, justify="left").pack(anchor="w", pady=(0, int(round(4 * s))))
        else:
            self._clabel(content, "当前没有待分析的海克斯候选。", px=12 * s, fg=MUTED, bg=BG).pack(anchor="w")

        if loadout is not None:
            bits = []
            if loadout.adjusted:
                bits.append(f"路线由「{loadout.baseline_label}」调整为「{loadout.style_label}」")
            else:
                bits.append(f"沿用「{loadout.style_label}」路线")
            if loadout.evidence_text:
                bits.append("已选倾向：" + loadout.evidence_text)
            if loadout.purchase_signals:
                bits.append("已购装备：" + "；".join(loadout.purchase_signals[:2]))
            block("出装路线", "；".join(bits), CYAN, "#0F1B2D")
        if advice is not None and advice.enemy_count > 0:
            box = tk.Frame(content, bg="#0F1B2D", highlightbackground="#29405C", highlightthickness=1)
            box.pack(fill="x", pady=(0, int(round(5 * s))))
            bx = tk.Frame(box, bg="#0F1B2D")
            bx.pack(fill="x", padx=int(round(10 * s)), pady=int(round(6 * s)))
            self._clabel(bx, f"阵容研判依据 · 敌方 {advice.enemy_count} 人 · 规则估算", px=11 * s,
                         weight="bold", fg=CYAN, bg="#0F1B2D").pack(anchor="w")
            self._clabel(bx, advice.summary, px=11 * s, fg=SUBTLE, bg="#0F1B2D", wraplength=wrap,
                         justify="left").pack(anchor="w", pady=(int(round(2 * s)), 0))
            if advice.threat_lines:
                self._clabel(bx, "  ·  ".join(advice.threat_lines), px=10 * s, fg="#F2C17D", bg="#0F1B2D",
                             wraplength=wrap, justify="left").pack(anchor="w", pady=(int(round(2 * s)), 0))
            for note in advice.notes:
                self._clabel(bx, "提示：" + note, px=10 * s, fg="#F2C17D", bg="#0F1B2D",
                             wraplength=wrap, justify="left").pack(anchor="w", pady=(int(round(2 * s)), 0))
        self._clabel(content, self.meta.data_footer() + " · 只读本地数据", px=10 * s, fg=MUTED, bg=BG).pack(
            anchor="w", pady=(int(round(2 * s)), 0))
        self._bind_compact_wheel(inner, canvas)

    # ---------- render ----------
    def _render(self, game: GameInfo, offer: OfferInfo | None, vision: str,
                selected_ids: tuple[int, ...] = (), last_offer: OfferInfo | None = None,
                *, candidate_pending: bool = False) -> None:
        if self._compact_mode():
            self._render_compact(game, offer, vision, selected_ids, last_offer,
                                 candidate_pending=candidate_pending)
            return
        for child in self.surface.winfo_children():
            child.destroy()
        candidate_visual = bool(offer is not None or candidate_pending)
        self.outer.configure(bg=GOLD if candidate_visual else BORDER)
        self.surface.configure(bg=BG)
        bundle = self.meta.champion(game.champion_id) if game.champion_id is not None else None
        top = tk.Frame(self.surface, bg=BG)
        top.pack(fill="x", padx=18, pady=(12, 0))
        brand = self._label(top, "◆ 海克斯助手", size=11, weight="bold", fg=GOLD)
        brand.pack(side="left")
        self._bind_drag(top)
        self._bind_drag(brand)
        close_btn = self._button(top, "✕", self.close)
        close_btn.pack(side="right", padx=(0, 0))
        hide_btn = self._button(top, "隐藏", self.toggle_from_tray)
        hide_btn.pack(side="right", padx=(0, 4))
        long_btn = self._button(top, "长显:开" if self.long_display else "长显:关", self._toggle_long_display,
                                fg=GOLD if self.long_display else MUTED)
        long_btn.pack(side="right", padx=(0, 4))
        collapse_btn = self._button(top, "＋" if self.collapsed else "－", self._toggle_collapse)
        collapse_btn.pack(side="right", padx=(0, 4))

        if self.collapsed:
            status = f"{bundle.name} · 对局监控中" if bundle else "对局监控中"
            if candidate_visual:
                status = "海克斯已弹出"
            self._label(top, f"  {status}", size=9, fg=SUBTLE).pack(side="left")
            self._apply_geometry()
            return

        if offer:
            self._status_chip(top, "◆ 海克斯已弹出", GOLD, GOLD_DARK).pack(side="right", padx=(0, 10))
        elif candidate_pending:
            self._status_chip(top, "◆ 正在识别候选", GOLD, GOLD_DARK).pack(side="right", padx=(0, 10))
        elif game.in_game:
            self._status_chip(top, "● 对局监控中", GREEN, "#123428").pack(side="right", padx=(0, 10))
        elif game.phase == "champ_select":
            self._status_chip(top, "● 选人阶段", "#8BD5FF", "#12304A").pack(side="right", padx=(0, 10))
        else:
            self._status_chip(top, "● 待命中", SUBTLE, PANEL_LIGHT).pack(side="right", padx=(0, 10))

        if bundle is not None:
            self._render_hero(bundle, candidate_visual, game)
        elif game.in_game:
            self._render_unknown_hero()

        loadout = (build_loadout(self.meta, bundle, selected_ids, game.enemies, own_item_ids=game.own_item_ids)
                   if bundle is not None else None)
        advice = loadout.context if loadout is not None else analyze_context(self.meta, None, game.enemies) if game.enemies else None
        if offer is not None:
            self._render_offer(bundle, offer, advice, loadout, selected_ids)
        elif candidate_pending:
            self._render_offer_pending()
        elif bundle is not None:
            self._render_game_plan(bundle, advice, loadout, selected_ids, last_offer,
                                   from_lcu=(game.phase == "champ_select"))
        else:
            self._render_idle()
        self._apply_geometry()

    def _render_hero(self, bundle: ChampionBundle, offer_mode: bool, game: GameInfo) -> None:
        wrap = tk.Frame(self.surface, bg=BG)
        wrap.pack(fill="x", padx=18, pady=(10, 8))
        left = tk.Frame(wrap, bg=BG)
        left.pack(side="left", fill="x", expand=True)
        name_row = tk.Frame(left, bg=BG)
        name_row.pack(anchor="w")
        name = self._label(name_row, bundle.name, size=22, weight="bold", fg=TEXT)
        name.pack(side="left")
        self._bind_drag(name_row)
        self._bind_drag(name)
        self._label(left, bundle.title or bundle.alias, size=9, fg=MUTED).pack(anchor="w", pady=(0, 0))
        right = tk.Frame(wrap, bg=PANEL_LIGHT)
        right.pack(side="right", anchor="n", pady=(4, 0))
        tier = {1: "T1", 2: "T2", 3: "T3", 4: "T4", 5: "T5"}.get(bundle.stats.get("tier"), "")
        wr = bundle.stats.get("winRate")
        bits = []
        if tier:
            bits.append(tier)
        if wr is not None:
            bits.append(f"胜率 {pct(wr)}")
        if bits:
            self._label(right, " · ".join(bits), size=9, weight="bold", fg=GOLD, bg=PANEL_LIGHT,
                        padx=10, pady=5).pack()
        line = tk.Frame(self.surface, bg=BORDER, height=1)
        line.pack(fill="x", padx=18, pady=(0, 8 if offer_mode else 10))

    def _render_unknown_hero(self) -> None:
        tk.Frame(self.surface, bg=BORDER, height=1).pack(fill="x", padx=18, pady=(10, 6))
        box = tk.Frame(self.surface, bg=BG)
        box.pack(fill="x", padx=20, pady=4)
        self._label(box, "正在识别本局英雄…", size=15, weight="bold").pack(anchor="w")
        self._label(box, "已连接本地实时接口，正在等待英雄数据。", size=9, fg=MUTED).pack(anchor="w", pady=(4, 0))

    def _render_idle(self) -> None:
        body = tk.Frame(self.surface, bg=BG)
        body.pack(fill="x", padx=20, pady=(16, 18))
        self._label(body, "等待开局", size=20, weight="bold").pack(anchor="w")
        self._label(body, "进入海克斯大乱斗后会自动出现，无需切屏。", size=10, fg=SUBTLE).pack(anchor="w", pady=(4, 12))
        for n, text in (
            ("01", "自动读取你本局使用的英雄"),
            ("02", "卡牌弹出时识别三选一 / 四选一"),
            ("03", "按本命适配榜排序，并同步展示出装"),
        ):
            row = tk.Frame(body, bg=BG)
            row.pack(fill="x", pady=2)
            self._label(row, n, size=9, weight="bold", fg=GOLD).pack(side="left", padx=(0, 10))
            self._label(row, text, size=10, fg=SUBTLE).pack(side="left")
        self._label(body, "只读屏幕与 Riot 本地接口 · 不点击游戏、不读取内存", size=8, fg=MUTED).pack(anchor="w", pady=(12, 0))

    # ---------- normal game view ----------
    def _render_game_plan(self, bundle: ChampionBundle, advice: ContextAdvice | None = None,
                          loadout: LoadoutAdvice | None = None, selected_ids: tuple[int, ...] = (),
                          last_offer: OfferInfo | None = None, from_lcu: bool = False) -> None:
        body = tk.Frame(self.surface, bg=BG)
        body.pack(fill="x", padx=18, pady=(0, 12))
        prefix = "已从选人识别英雄 · " if from_lcu else ""
        row = self._section_header(body, "推荐海克斯", f"{prefix}本命适配 Top 5")
        row.pack(fill="x", pady=(0, 5))
        rows = self.meta.top_augments(bundle.id, limit=5)
        if not rows:
            self._label(body, "该英雄的统计暂未收录。", size=10, fg=MUTED).pack(anchor="w", pady=6)
        for i, aug in enumerate(rows, 1):
            self._top_row(body, i, aug).pack(fill="x", pady=2)
        if loadout is not None:
            self._render_loadout(body, loadout, selected_ids, last_offer, offer_mode=False)
        if advice is not None:
            self._render_context_summary(body, advice)
        footer = self._label(
            self.surface,
            f"{self.meta.data_footer()} · 对局中弹出卡牌时自动给出选择建议",
            size=8, fg=MUTED,
        )
        footer.pack(pady=(2, 10))

    def _top_row(self, parent, index: int, aug: RankedAugment) -> tk.Frame:
        bg = PANEL
        row = tk.Frame(parent, bg=bg)
        bar = tk.Frame(row, bg=aug.rarity_fg, width=3, height=28)
        bar.pack(side="left", fill="y")
        bar.pack_propagate(False)
        self._label(row, f"{index}", size=10, weight="bold", fg=GOLD if index == 1 else MUTED, bg=bg,
                    width=2).pack(side="left", padx=(7, 3), pady=4)
        self._label(row, aug.name, size=10, weight="bold", fg=TEXT, bg=bg).pack(side="left", pady=5)
        self._label(row, aug.rarity_label, size=8, weight="bold", fg=aug.rarity_fg, bg=aug.rarity_bg,
                    padx=5, pady=1).pack(side="left", padx=(7, 0), pady=5)
        bits = []
        if aug.rank is not None:
            bits.append(f"#{aug.rank}")
        if aug.win_rate is not None:
            bits.append(f"胜 {pct(aug.win_rate)}")
        if aug.pick_rate is not None:
            bits.append(f"选 {pct(aug.pick_rate)}")
        self._label(row, " · ".join(bits), size=8, fg=SUBTLE, bg=bg).pack(side="right", padx=(3, 8), pady=5)
        return row

    def _mark_selected(self, aug_id: int) -> None:
        if self.shared.select_augment(aug_id):
            self.logger.info("ui: augment selected id=%s", aug_id)

    def _remove_selected(self, aug_id: int) -> None:
        if self.shared.remove_selected(aug_id):
            self.logger.info("ui: augment selection removed id=%s", aug_id)

    def _chip_button(self, parent, text: str, command, *, bg: str, fg: str, size: int = 9) -> tk.Label:
        lab = tk.Label(parent, text=text, font=_font(size, "bold"), fg=fg, bg=bg, padx=8, pady=3, cursor="hand2")
        lab.bind("<Button-1>", lambda _e: command())
        return lab

    def _render_selected_area(self, parent, selected_ids: tuple[int, ...], last_offer: OfferInfo | None,
                              offer_mode: bool) -> None:
        title_row = tk.Frame(parent, bg=BG)
        title_row.pack(fill="x", pady=(10, 3))
        self._label(title_row, "本局已选海克斯", size=10, weight="bold", fg=GREEN, bg=BG).pack(side="left")
        if selected_ids:
            self._label(title_row, f"已记录 {len(selected_ids)} 个 · 点 ✕ 可撤销", size=8, fg=MUTED, bg=BG).pack(side="right")
        auto_text = self._auto_status or "待机"
        if auto_text.startswith("自动识别：") or auto_text.startswith("腾讯日志已"):
            auto_color = "#F2C17D" if any(x in auto_text for x in ("未收到", "映射失败", "断开", "未出现")) else GREEN
        elif any(x in auto_text for x in ("不可用", "断开", "失败", "未出现")):
            auto_color = "#F2C17D"
        else:
            auto_color = MUTED
        self._label(parent, "● " + auto_text, size=8, fg=auto_color, bg=BG).pack(anchor="w", pady=(0, 2))
        if selected_ids:
            for aid in selected_ids:
                aug = self.meta.augments_by_id.get(aid)
                nm = aug.get("name", f"#{aid}") if aug else f"#{aid}"
                row = tk.Frame(parent, bg=BG)
                row.pack(fill="x", pady=1)
                chip = self._chip_button(row, f"✓ {nm}   ✕", lambda a=aid: self._remove_selected(a),
                                         bg="#15372F", fg="#B4F5D3", size=9)
                chip.pack(side="left")
        else:
            hint = ("还没有记录。弹出卡牌时点卡片右侧「我选了这张」，六件推荐会立即随它重算。"
                    if offer_mode else "还没有记录。卡牌弹出时点「我选了这张」，也可从下方历史候选或手动补记。")
            self._label(parent, hint, size=8, fg=SUBTLE, bg=BG, wraplength=WIDTH - 40, justify="left").pack(anchor="w", pady=(0, 2))
        if offer_mode:
            return
        # 按实际轮次列出所有“整轮都还没有记录”的候选，供玩家直接点选。
        round_names = ["第一轮", "第二轮", "第三轮", "第四轮", "第五轮", "第六轮",
                       "第七轮", "第八轮", "第九轮", "第十轮", "第十一轮", "第十二轮"]
        for round_index, off in enumerate(self._offer_history):
            if any(aid in selected_ids for aid in off.ids):
                continue
            label = round_names[round_index] if round_index < len(round_names) else f"第{round_index + 1}轮"
            self._label(parent, f"{label}还没记录？点选你实际拿到的那张：", size=8, fg=GOLD, bg=BG).pack(anchor="w", pady=(4, 1))
            row = tk.Frame(parent, bg=BG)
            row.pack(fill="x")
            for aid in off.ids:
                aug = self.meta.augments_by_id.get(aid)
                nm = aug.get("name", f"#{aid}") if aug else f"#{aid}"
                btn = self._chip_button(row, f"＋ {nm}", lambda a=aid: self._mark_selected(a),
                                        bg=PANEL_LIGHT, fg=SUBTLE, size=8)
                btn.pack(side="left", padx=(0, 4), pady=1)

    def _render_loadout(self, parent, loadout: LoadoutAdvice, selected_ids: tuple[int, ...],
                        last_offer: OfferInfo | None, offer_mode: bool) -> None:
        """一个框里给出本局六件：统计核心/鞋 + 已选海克斯路线 + 敌方针对装。"""
        self._render_selected_area(parent, selected_ids, last_offer, offer_mode)
        title_row = tk.Frame(parent, bg=BG)
        title_row.pack(fill="x", pady=(8, 4))
        self._label(title_row, "本局推荐出装", size=11, weight="bold", fg=TEXT, bg=BG).pack(side="left")
        self._label(title_row, f"6格 · {loadout.style_label}", size=9, fg=CYAN, bg=BG).pack(side="right")
        box_bg = "#101A2B"
        box = tk.Frame(parent, bg=box_bg, highlightbackground="#36506F", highlightthickness=1)
        box.pack(fill="x")
        inner = tk.Frame(box, bg=box_bg)
        inner.pack(fill="x", padx=12, pady=8)
        if loadout.adjusted:
            if loadout.purchase_signals and loadout.evidence_text:
                cause = "已购装备与已选海克斯"
            elif loadout.purchase_signals:
                cause = "已购装备"
            else:
                cause = "已选海克斯"
            self._label(inner, f"◆ 已按{cause}调整路线：{loadout.baseline_label} → {loadout.style_label}",
                        size=8, weight="bold", fg=REROLL, bg=box_bg,
                        wraplength=WIDTH - 62, justify="left").pack(anchor="w", pady=(0, 1))
            if loadout.purchase_signals:
                self._label(inner, "装备依据：" + "；".join(loadout.purchase_signals[:2]), size=8,
                            fg=CYAN, bg=box_bg, wraplength=WIDTH - 62,
                            justify="left").pack(anchor="w", pady=(0, 1))
        elif loadout.purchase_signals:
            self._label(inner, f"已购装备倾向：{'；'.join(loadout.purchase_signals[:2])}；沿用「{loadout.style_label}」",
                        size=8, fg=GREEN, bg=box_bg, wraplength=WIDTH - 62,
                        justify="left").pack(anchor="w", pady=(0, 1))
        elif loadout.evidence_text:
            self._label(inner, f"已选海克斯倾向：{loadout.evidence_text}；沿用「{loadout.style_label}」",
                        size=8, fg=GREEN, bg=box_bg).pack(anchor="w", pady=(0, 1))
        elif selected_ids:
            self._label(inner, f"已选海克斯未触发路线变化，沿用「{loadout.style_label}」",
                        size=8, fg=MUTED, bg=box_bg).pack(anchor="w", pady=(0, 1))
        for line in loadout.synergy_lines:
            self._label(inner, "◆ 装备联动优先级↑ " + line, size=8, weight="bold", fg="#E8B4FF",
                        bg=box_bg, wraplength=WIDTH - 62, justify="left").pack(anchor="w", pady=(1, 0))

        source_colors = {"核心": GOLD, "鞋子": CYAN, "针对": REROLL, "补装": SUBTLE, "已有": GREEN,
                         "联动": "#E8B4FF", "命运": "#FF8FD8"}
        for idx, item in enumerate(loadout.items, 1):
            row = tk.Frame(inner, bg=box_bg)
            row.pack(fill="x", pady=1)
            self._label(row, f"{idx}", size=9, weight="bold", fg=source_colors.get(item.source, SUBTLE),
                        bg=box_bg, width=2).pack(side="left")
            self._label(row, item.name, size=9, weight="bold", fg=TEXT, bg=box_bg).pack(side="left")
            self._label(row, item.source_text, size=8, fg=source_colors.get(item.source, SUBTLE),
                        bg=PANEL_LIGHT, padx=5, pady=1).pack(side="left", padx=(7, 0))
            if item.source in {"针对", "联动"} and item.early:
                self._label(row, item.early, size=8, fg=MUTED, bg=box_bg).pack(side="right")
            if item.source in {"针对", "联动", "命运"} and item.why:
                self._label(inner, "　" + item.why, size=8, fg="#B8C6D9", bg=box_bg,
                            wraplength=WIDTH - 68, justify="left").pack(anchor="w")
        if loadout.alternatives:
            alt_bits = []
            for alt in loadout.alternatives:
                if alt.source == "针对" and alt.tag:
                    alt_bits.append(f"{alt.name}（针对{alt.tag}）")
                else:
                    alt_bits.append(alt.name)
            self._label(inner, "备选/可替换：" + " · ".join(alt_bits), size=8, fg=MUTED, bg=box_bg,
                        wraplength=WIDTH - 62, justify="left").pack(anchor="w", pady=(5, 0))
        for note in loadout.notes:
            self._label(inner, note, size=8, fg="#F2C17D", bg=box_bg, wraplength=WIDTH - 62,
                        justify="left").pack(anchor="w", pady=(4, 0))
        extras = []
        if loadout.spells:
            extras.append("召唤师技能 " + " + ".join(loadout.spells))
        if loadout.skill_text:
            extras.append("加点 " + loadout.skill_text)
        if extras:
            self._label(inner, " · ".join(extras), size=8, fg=SUBTLE, bg=box_bg).pack(anchor="w", pady=(5, 0))

    def _render_context_summary(self, parent, advice: ContextAdvice) -> None:
        """威胁画像与判断依据；具体针对装已经并入上面的本局六件。"""
        if advice.enemy_count <= 0:
            return
        bg = "#0F1B2D"
        box = tk.Frame(parent, bg=bg, highlightbackground="#29405C", highlightthickness=1)
        box.pack(fill="x", pady=(9, 0))
        inner = tk.Frame(box, bg=bg)
        inner.pack(fill="x", padx=12, pady=8)
        title_row = tk.Frame(inner, bg=bg)
        title_row.pack(fill="x")
        self._label(title_row, "阵容研判依据", size=10, weight="bold", fg=CYAN, bg=bg).pack(side="left")
        self._label(title_row, f"敌方 {advice.enemy_count} 人 · 规则估算", size=8, fg=MUTED, bg=bg).pack(side="right")
        self._label(inner, advice.summary, size=8, fg=SUBTLE, bg=bg, wraplength=WIDTH - 62,
                    justify="left").pack(anchor="w", pady=(4, 0))
        if advice.threat_lines:
            self._label(inner, "  ·  ".join(advice.threat_lines), size=8, fg="#F2C17D", bg=bg,
                        wraplength=WIDTH - 62, justify="left").pack(anchor="w", pady=(3, 0))
        for note in advice.notes:
            self._label(inner, "提示：" + note, size=8, fg="#F2C17D", bg=bg, wraplength=WIDTH - 62,
                        justify="left").pack(anchor="w", pady=(3, 0))

    # ---------- live augment offer view ----------
    def _render_offer_pending(self) -> None:
        """蓝方块已确认候选存在，但OCR尚未返回卡名时的即时占位视图。"""
        body = tk.Frame(self.surface, bg=BG)
        body.pack(fill="x", padx=18, pady=(0, 14))
        banner = tk.Frame(body, bg=GOLD_DARK)
        banner.pack(fill="x", pady=(0, 8))
        self._label(banner, "◆ 已检测到海克斯候选", size=12, weight="bold", fg=GOLD, bg=GOLD_DARK,
                    padx=12, pady=10).pack(anchor="w")
        self._label(body, "正在识别候选文字，请稍候…", size=11, weight="bold", fg=TEXT).pack(anchor="w", pady=(4, 0))
        self._label(body, "识别完成后会自动显示推荐。", size=9, fg=SUBTLE).pack(anchor="w", pady=(4, 0))

    def _render_offer(self, bundle: ChampionBundle | None, offer: OfferInfo,
                      advice: ContextAdvice | None = None, loadout: LoadoutAdvice | None = None,
                      selected_ids: tuple[int, ...] = ()) -> None:
        body = tk.Frame(self.surface, bg=BG)
        body.pack(fill="x", padx=18, pady=(0, 0))
        ranked = self.meta.rank_offer_for_champion(bundle.id if bundle else None, list(offer.names))
        if not ranked:
            self._label(body, "检测到候选，但暂未匹配到统计，请看清游戏内卡牌。", size=10, fg=GOLD,
                        wraplength=WIDTH - 40, justify="left").pack(anchor="w", pady=10)
            return
        best = ranked[0]
        reroll = assess_reroll(bundle.name if bundle else "", ranked, offer.detected_count)
        reroll_mode = reroll.is_reroll
        accent = REROLL if reroll_mode else GOLD
        accent_fg = "#231305" if reroll_mode else "#1D1607"
        accent_sub = "#48280D" if reroll_mode else "#3A2B0F"
        if reroll_mode:
            banner_text = "◆  建议刷新 · 本次候选整体偏弱"
        elif reroll.verdict == "unknown":
            banner_text = f"◆  暂定最高顺位「{best.name}」"
        else:
            banner_text = f"◆  优先拿「{best.name}」"

        banner = tk.Frame(body, bg=accent)
        banner.pack(fill="x", pady=(0, 7))
        self._label(banner, banner_text, size=13, weight="bold", fg=accent_fg, bg=accent,
                    padx=12, pady=7).pack(side="left")
        self._label(banner, f"已识别 {offer.detected_count} 张", size=8, weight="bold", fg=accent_sub,
                    bg=accent).pack(side="right", padx=10)

        for i, aug in enumerate(ranked):
            self._offer_card(body, i, aug, hero=bundle, reroll_mode=reroll_mode,
                             selected_ids=selected_ids).pack(fill="x", pady=(0, 6))

        if reroll_mode:
            note_title, note_accent = "刷新建议", REROLL
            conclusion = reroll.detail + " 刷新次数以游戏内为准，助手不会代点。"
            note_bg = "#2A1C14"
        elif reroll.verdict == "unknown":
            note_title, note_accent = "识别提示", GOLD
            conclusion = reroll.detail
            note_bg = PANEL_LIGHT
        else:
            note_title, note_accent = "选择结论", GOLD
            conclusion = self._conclusion_text(bundle, ranked)
            note_bg = PANEL_LIGHT
        note = tk.Frame(body, bg=note_bg)
        note.pack(fill="x", pady=(3, 0))
        self._label(note, note_title, size=9, weight="bold", fg=note_accent, bg=note_bg, padx=12, pady=7).pack(side="left", anchor="n")
        self._label(note, conclusion, size=9, fg=TEXT, bg=note_bg, wraplength=WIDTH - 112, justify="left",
                    padx=0, pady=7).pack(side="left", anchor="w")

        if loadout is not None:
            self._render_loadout(body, loadout, selected_ids, None, offer_mode=True)
        if advice is not None:
            self._render_context_summary(body, advice)

        footer_text = f"OCR {offer.ocr_ms} ms · {self.meta.data_footer()}"
        if bundle is None:
            footer_text = "未识别英雄，暂按全服数据参考 · " + footer_text
        self._label(self.surface, footer_text, size=8, fg=MUTED).pack(pady=(7, 9))

    def _offer_card(self, parent, index: int, aug: RankedAugment, hero: ChampionBundle | None,
                    reroll_mode: bool = False, selected_ids: tuple[int, ...] = ()) -> tk.Frame:
        is_best = index == 0
        if is_best and reroll_mode:
            card_bg, border = "#2A2118", REROLL
        elif is_best:
            card_bg, border = "#14282C", aug.rarity_fg
        else:
            card_bg, border = PANEL, BORDER
        card = tk.Frame(parent, bg=card_bg, highlightbackground=border, highlightthickness=1)
        inner = tk.Frame(card, bg=card_bg)
        inner.pack(fill="x", padx=13, pady=8)
        top = tk.Frame(inner, bg=card_bg)
        top.pack(fill="x")
        if is_best and reroll_mode:
            badge_text, badge_bg, badge_fg = "相对最好", REROLL, "#261406"
        elif is_best:
            badge_text, badge_bg, badge_fg = "首选", GOLD, "#1D1607"
        else:
            badge_text, badge_bg, badge_fg = f"第{index + 1}顺位", "#2A3A54", "#D5E0EE"
        self._label(top, badge_text, size=8, weight="bold", fg=badge_fg, bg=badge_bg, padx=7, pady=2).pack(side="left")
        self._label(top, "  " + aug.name, size=15, weight="bold", fg=(aug.rarity_fg if is_best and not reroll_mode else (GOLD if is_best else TEXT)),
                    bg=card_bg).pack(side="left")
        self._label(top, aug.rarity_label, size=8, weight="bold", fg=aug.rarity_fg, bg=aug.rarity_bg,
                    padx=6, pady=1).pack(side="left", padx=(8, 0))
        already = aug.id in selected_ids
        pick_btn = tk.Label(
            top,
            text="✓ 已选这张" if already else "我选了这张",
            font=_font(8, "bold"),
            fg=GREEN if already else "#D9E5F5",
            bg="#173B31" if already else "#233550",
            padx=7, pady=2,
            cursor="arrow" if already else "hand2",
        )
        pick_btn.pack(side="right")
        if not already:
            pick_btn.bind("<Button-1>", lambda _e, a=aug.id: self._mark_selected(a))
        # 统计行
        stat_bits = []
        if aug.rank is not None:
            stat_bits.append(f"{(hero.name if hero else '全服')}适配榜 第 {aug.rank} / {aug.total or '—'} 名")
        else:
            stat_bits.append("本命样本不足")
        if aug.tier is not None:
            stat_bits.append(f"梯度 {aug.tier_label}")
        if aug.win_rate is not None:
            stat_bits.append(f"胜率 {pct(aug.win_rate)}")
        if aug.pick_rate is not None:
            stat_bits.append(f"选取率 {pct(aug.pick_rate)}")
        if aug.games is not None:
            stat_bits.append(f"{aug.games:,} 局样本")
        if aug.confidence_note:
            stat_bits.append(aug.confidence_note)
        self._label(inner, " · ".join(stat_bits), size=8, fg=SUBTLE, bg=card_bg, wraplength=WIDTH - 62,
                    justify="left").pack(anchor="w", pady=(4, 1))
        if aug.description:
            self._label(inner, "效果  " + aug.description, size=9, fg="#C3D0E2", bg=card_bg,
                        wraplength=WIDTH - 62, justify="left").pack(anchor="w", pady=(1, 0))
        return card

    def _conclusion_text(self, hero: ChampionBundle | None, ranked: list[RankedAugment]) -> str:
        best = ranked[0]
        hero_name = hero.name if hero else "该英雄"
        if len(ranked) == 1:
            return f"当前只稳定识别到「{best.name}」。请以游戏画面最终显示的卡牌为准。"
        second = ranked[1]
        if best.rank is not None and second.rank is not None:
            gap = second.rank - best.rank
            if gap > 0:
                return (f"「{best.name}」是{hero_name}本命适配榜第 {best.rank} 名，"
                        f"比「{second.name}」（第 {second.rank} 名）更靠前。")
            return f"「{best.name}」与「{second.name}」本命排名接近，优先选画面中更契合当前阵容的一张。"
        wr_b, wr_s = best.win_rate, second.win_rate
        if wr_b is not None and wr_s is not None:
            diff = (wr_b - wr_s) * 100
            if diff >= 0:
                return f"缺少本命排名，暂按全服数据：{best.name} 胜率比 {second.name} 高 {diff:.1f} 个百分点。"
            return f"本命样本不足，暂按全服数据：两者差距很小，请结合卡牌效果与当前阵容选择。"
        return "样本不足，请结合卡牌效果和当前阵容选择。"
