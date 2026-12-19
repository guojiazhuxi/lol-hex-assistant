"""Windows 系统托盘控制：后台常驻可看见，支持显示浮窗、暂停识别、正常退出。"""
from __future__ import annotations

import threading

from PIL import Image, ImageDraw


def toggle_recognition(shared, pause_event: threading.Event, logger) -> bool:
    """在托盘菜单或控制台窗口切换OCR/自动识别；返回True表示当前已暂停。"""
    if pause_event.is_set():
        pause_event.clear()
        shared.set_auto_status("待机", priority=0)
        shared.set_auto_status("屏幕卡位确认监听中 · 腾讯日志已关闭", priority=0)
        shared.set_vision_status("对局监控中 · 等待海克斯")
        logger.info("control: recognition resumed")
        return False
    pause_event.set()
    shared.set_auto_status("识别已暂停 · 可手动标记", priority=3)
    shared.set_vision_status("已暂停 · 可在控制台恢复")
    logger.info("control: recognition paused")
    return True


def _make_tray_image(size: int = 64) -> Image.Image:
    """程序化绘制一个简洁的深色六边形图标，不依赖外部图片资源。"""
    scale = 4
    n = size * scale
    im = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    pad = int(n * 0.06)
    d.rounded_rectangle((pad, pad, n - pad, n - pad), radius=int(n * 0.20),
                        fill=(11, 18, 32, 255), outline=(243, 201, 105, 255), width=int(n * 0.035))
    cx = cy = n / 2
    r = n * 0.29
    import math
    pts = [(cx + r * math.cos(math.radians(60 * i - 30)), cy + r * math.sin(math.radians(60 * i - 30)))
           for i in range(6)]
    d.polygon(pts, fill=(18, 43, 68, 255), outline=(120, 215, 255, 255))
    # 中央小菱形：代表“选中的强化符文”
    r2 = n * 0.105
    d.polygon([(cx, cy - r2 * 1.35), (cx + r2, cy), (cx, cy + r2 * 1.35), (cx - r2, cy)],
              fill=(243, 201, 105, 255))
    return im.resize((size, size), Image.Resampling.LANCZOS)


class TrayController:
    """pystray 的图标线程不直接操作 Tk；所有界面动作排队到 Tk 主线程执行。"""

    def __init__(self, window, shared, pause_event: threading.Event, logger):
        self.window = window
        self.shared = shared
        self.pause_event = pause_event
        self.logger = logger
        self.icon = None
        window.visibility_callback = self._refresh_menu

    def _refresh_menu(self) -> None:
        """浮窗显隐会改变菜单文字；不刷新时Windows保留旧的原生菜单。"""
        try:
            icon = self.icon
            if icon is not None:
                icon.update_menu()
        except Exception:
            pass

    def _toggle_window(self) -> None:
        self.window.toggle_from_tray()
        self._refresh_menu()

    def _post(self, action):
        self.window.post_action(action)

    def _on_toggle(self, icon, item):
        self._post(self._toggle_window)

    def _on_pause(self, icon, item):
        self._post(self._toggle_pause)

    def _on_quit(self, icon, item):
        self.logger.info("tray: quit requested")
        self._post(self.window.close)

    def _toggle_pause(self) -> None:
        toggle_recognition(self.shared, self.pause_event, self.logger)
        try:
            if self.icon is not None:
                self.icon.update_menu()
        except Exception:
            pass

    def start(self) -> bool:
        self._last_add_ok = False
        self._last_add_error = 0
        try:
            import ctypes
            import pystray
            # pystray 0.19.5 在 Windows 创建隐藏消息窗口后会调用
            # ChangeWindowMessageFilterEx(WM_TASKBARCREATED)。在部分受限/非提权
            # 桌面会话该调用抛 PermissionError(WinError 5)，线程会直接死掉，
            # 图标从未注册。此过滤只用于接收 explorer 重启广播，允许失败。
            try:
                from pystray._util import win32 as pystray_win32
                original = pystray_win32.ChangeWindowMessageFilterEx
                if not getattr(original, "_hex_safe", False):
                    def _safe_message_filter(*args, **kwargs):
                        try:
                            return original(*args, **kwargs)
                        except OSError:
                            return None
                    _safe_message_filter._hex_safe = True
                    pystray_win32.ChangeWindowMessageFilterEx = _safe_message_filter
                original_notify = pystray_win32.Shell_NotifyIcon
                if not getattr(original_notify, "_hex_logged", False):
                    def _logged_notify(code, data):
                        # pystray 0.19.5 的 ctypes 结构把字段命名为 uID，却以 hID
                        # 关键字传入；hID 只变成普通Python属性，真正的uID仍是0。
                        # 这里补写结构体里的真实uID字段，再调用系统接口。
                        if getattr(data, "uID", 1) == 0 and hasattr(data, "hID"):
                            try:
                                data.uID = int(getattr(data, "hID")) & 0xFFFFFFFF
                            except Exception:
                                pass
                        try:
                            fn = ctypes.WinDLL("shell32", use_last_error=True).Shell_NotifyIconW
                            fn.argtypes = [ctypes.c_uint, ctypes.c_void_p]
                            fn.restype = ctypes.c_int
                            result = fn(code, ctypes.byref(data))
                            err = ctypes.get_last_error()
                        except Exception:
                            result = original_notify(code, data)
                            err = -1
                        if code == 0:  # NIM_ADD：真正向任务栏注册图标
                            self._last_add_ok = bool(result)
                            self._last_add_error = int(err)
                        if not result:
                            self.logger.warning("tray: Shell_NotifyIcon op=%s failed err=%s", code, err)
                        return result
                    _logged_notify._hex_logged = True
                    pystray_win32.Shell_NotifyIcon = _logged_notify
            except Exception:
                pass
            ready = threading.Event()
            self.icon = pystray.Icon(
                "DSH_LoL_HexAssistant_Tray",
                _make_tray_image(),
                "海克斯助手 · 后台运行（点击/双击显示或隐藏，右键菜单）",
                menu=pystray.Menu(
                    pystray.MenuItem(
                        lambda _item: "隐藏浮窗" if self.window.visible else "显示浮窗",
                        self._on_toggle,
                        default=True,
                    ),
                    pystray.MenuItem(
                        lambda _item: "恢复识别" if self.pause_event.is_set() else "暂停识别",
                        self._on_pause,
                    ),
                    pystray.Menu.SEPARATOR,
                    pystray.MenuItem("退出助手", self._on_quit),
                ),
            )
            def _setup(icon):
                icon.visible = True
                ready.set()
            # 独立消息循环线程；等 setup 真正执行后才宣布启动成功。
            self.icon.run_detached(_setup)
            if not ready.wait(2.5):
                raise RuntimeError("tray_setup_timeout")
            if not self._last_add_ok:
                raise RuntimeError("register_failed:%s" % self._last_add_error)
            self._refresh_menu()
            try:
                from ctypes import wintypes
                hwnd = int(getattr(self.icon, "_hwnd", 0) or 0)
                uid = id(self.icon) & 0xFFFFFFFF
                if hwnd:
                    class _Identifier(ctypes.Structure):
                        _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND),
                                    ("uID", wintypes.UINT), ("guidItem", ctypes.c_byte * 16)]
                    ident = _Identifier(ctypes.sizeof(_Identifier), hwnd, uid)
                    rect = wintypes.RECT()
                    hr = ctypes.windll.shell32.Shell_NotifyIconGetRect(ctypes.byref(ident), ctypes.byref(rect))
                    if hr == 0:
                        self.logger.info("tray: registered at x=%s y=%s w=%s h=%s",
                                         rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)
                    else:
                        self.logger.warning("tray: window created but icon rect unavailable hr=%s", hr)
            except Exception as exc:
                self.logger.info("tray: registered (rect check unavailable: %s)", type(exc).__name__)
            return True
        except Exception as exc:
            reason = str(exc) or type(exc).__name__
            if reason == "register_failed:5":
                reason += " (权限不足：请从桌面双击启动，不要由低完整性进程代启)"
            self.logger.warning("tray: unavailable: %s", reason)
            if self.icon is not None:
                try:
                    self.icon.stop()
                except Exception:
                    pass
            self.icon = None
            return False

    def stop(self) -> None:
        icon = self.icon
        if icon is None:
            return
        try:
            icon.visible = False
            icon.stop()
        except Exception:
            pass
