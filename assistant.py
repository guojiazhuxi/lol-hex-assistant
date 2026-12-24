"""海克斯大乱斗实时推荐助手入口。

用法：
    pythonw assistant.py                 # 后台只读监控，进入对局后自动出现
    python  assistant.py --demo offer    # 预览「海克斯弹出」界面（不监控真实游戏）
    python  assistant.py --scan-image x.png  # 离线 OCR 测试
"""
from __future__ import annotations

import argparse
import atexit
import ctypes
import json
import logging
import os
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lol_assistant.live_client import EnemyView, GameInfo, GameMonitor  # noqa: E402
from lol_assistant.candidate_presence import candidate_presence_worker  # noqa: E402
from lol_assistant.hud_research import HudResearchCollector  # noqa: E402
from lol_assistant.selection_auto import SelectionAnimationDetector  # noqa: E402
from lol_assistant.meta import DATA_DIR, MetaRepository  # noqa: E402
from lol_assistant.paths import logs_dir  # noqa: E402
from lol_assistant.state import OfferInfo, SharedState  # noqa: E402
from lol_assistant.tencent_source import TencentAutoDetector  # noqa: E402
from lol_assistant.ui import CoachWindow  # noqa: E402
from lol_assistant.vision import (  # noqa: E402
    AugmentVision,
    enable_dpi_awareness,
    vision_worker,
)
from lol_assistant.window_settings import (  # noqa: E402
    DEFAULT_POSITION,
    clamp_position,
    load_position,
)

APP_NAME = "LoLHexAssistant"
LOGS = logs_dir()
_MUTEX_HANDLE = None


def setup_logging(verbose: bool = False) -> logging.Logger:
    LOGS.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(APP_NAME)
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    fh = RotatingFileHandler(LOGS / "assistant.log", maxBytes=1_500_000, backupCount=2, encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)
    if verbose:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        logger.addHandler(sh)
    return logger


def _single_instance() -> bool:
    """同一时间只运行一个真实监控进程；预览模式不占用互斥量。"""
    global _MUTEX_HANDLE
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        handle = kernel32.CreateMutexW(None, False, "Local\\DSH_LoL_HexAssistant_Singleton")
        if not handle:
            return True
        _MUTEX_HANDLE = handle
        # CreateMutex 已存在时 GetLastError == ERROR_ALREADY_EXISTS(183)。
        err = ctypes.get_last_error()
        return err != 183
    except Exception:
        return True


def _write_pid() -> None:
    LOGS.mkdir(parents=True, exist_ok=True)
    (LOGS / "assistant.pid").write_text(str(os.getpid()), encoding="ascii")
    def _cleanup():
        try:
            if (LOGS / "assistant.pid").read_text(encoding="ascii").strip() == str(os.getpid()):
                (LOGS / "assistant.pid").unlink(missing_ok=True)
        except OSError:
            pass
    atexit.register(_cleanup)


def run_demo(args, meta: MetaRepository, logger: logging.Logger) -> int:
    import tkinter as tk
    from lol_assistant.ui import BG

    enable_dpi_awareness()
    root = tk.Tk()
    state = SharedState()
    state.set_auto_status("演示模式 · 未连接真实日志")
    bundle = meta.champion(args.champion) or meta.champion("Teemo")
    assert bundle is not None
    mode = args.demo
    def demo_enemies() -> tuple[EnemyView, ...]:
        specs = [
            ("DrMundo", (3083, 3065)),
            ("Soraka", ()),
            ("Jinx", (3031, 3085)),
            ("Zed", ()),
            ("Seraphine", (6655,)),
        ]
        out = []
        for alias, items in specs:
            b = meta.champion(alias)
            if not b:
                continue
            out.append(EnemyView(
                champion_id=b.id, name=b.name, alias=b.alias,
                roles=tuple(b.roles), item_ids=tuple(i for i in items if i in meta.items_by_id),
            ))
        return tuple(out)

    if mode == "idle":
        state.update_game(GameInfo())
        state.set_vision_status("待命")
    else:
        state.update_game(GameInfo(in_game=True, champion_id=bundle.id, champion_token=bundle.alias,
                                   phase="in_game", game_time=42.0, source="demo", detail="DEMO",
                                   enemies=demo_enemies()))
        # 模拟“本局已选海克斯”：offer/reroll 展示一个法系已选仍走本命 AP；
        # game 展示提莫拿到攻击特效/攻速类后，六件出装整体切到 on_hit 路线。
        selected_demo = {
            "offer": ["超凡邪恶"],
            "reroll": ["超凡邪恶"],
            "game": ["双刀流", "秘术冲拳"],
            "synergy": ["升级：风暴狂涌"],
            "fate": ["命运之武器"],
        }.get(mode, [])
        for aug_name in selected_demo:
            aid = meta.augments_by_norm.get(__import__("lol_assistant.meta", fromlist=["_norm_key"])._norm_key(aug_name))
            if aid is not None:
                state.select_augment(aid)
        if mode == "offer":
            # 从提莫 16.24 真实候选中取推荐展示：三个均在数据库中。
            desired = ["缩小引擎", "虚幻武器", "大法师"]
            ids = tuple(meta.augments_by_norm[n] for n in desired)
            state.set_offer(OfferInfo(names=tuple(desired), ids=ids, scores=(0.99, 0.99, 0.99),
                                      captured_at=time.time(), ocr_ms=386, detected_count=3,
                                      frame_size=(2560, 1440)))
            state.set_vision_status("已识别 3 张候选")
        elif mode == "reroll":
            by_rank = sorted(bundle.raw.get("augments", []), key=lambda a: a["stats"].get("rank") or 9999)
            picks = [by_rank[-8], by_rank[-18], by_rank[-28]]
            offered = tuple(a["name"] for a in picks)
            ids = tuple(int(a["id"]) for a in picks)
            state.set_offer(OfferInfo(names=offered, ids=ids, scores=(0.99, 0.98, 0.99),
                                      captured_at=time.time(), ocr_ms=412, detected_count=3,
                                      frame_size=(2560, 1440)))
            state.set_vision_status("已识别 3 张候选")
        else:
            state.set_vision_status("对局监控中 · 等待海克斯")
    win = CoachWindow(root, meta, state, logger, always_show=True, position=(args.x, args.y))
    root.after(900, lambda: _log_geometry(win))
    logger.info("demo: started mode=%s champion=%s pid=%s", mode, bundle.name, os.getpid())
    try:
        root.mainloop()
    finally:
        logger.info("demo: closed")
    return 0


def _log_geometry(win: CoachWindow) -> None:
    try:
        y = win.surface.winfo_rooty() - 1
        x = win.surface.winfo_rootx() - 1
        h = win.surface.winfo_height() + 2
        w = win.surface.winfo_width() + 2
        win.logger.info("ui: geometry x=%s y=%s w=%s h=%s", x, y, w, h)
    except Exception:
        pass


def run_live(args, meta: MetaRepository, logger: logging.Logger) -> int:
    import tkinter as tk

    if not _single_instance():
        logger.info("launch skipped: another monitor is already running")
        return 0
    _write_pid()
    # OCR 是后台只读辅助，绝不应压过游戏/鼠标输入。设为低于正常优先级，Windows 会先调度前台交互。
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        handle = kernel32.GetCurrentProcess()
        ok = kernel32.SetPriorityClass(ctypes.c_void_p(handle), 0x00004000)  # BELOW_NORMAL_PRIORITY_CLASS
    except Exception:
        ok = 0
    logger.info("assistant: background priority=%s", bool(ok))
    enable_dpi_awareness()
    stop_event = threading.Event()
    runtime_file = LOGS / "runtime.json"
    state = SharedState(runtime_file=runtime_file)
    # gameId恢复时_restore已经放置了暂存对局信息；不要用空GameInfo把它清掉。
    if not state.game().in_game:
        state.update_game(GameInfo())
    state.set_vision_status("启动中")
    pause_event = threading.Event()
    debug_dir = str(LOGS / "vision-debug") if args.debug_vision else None
    monitor = GameMonitor(meta, state, stop_event, logger)
    vision = threading.Thread(
        target=vision_worker,
        args=(state, meta, stop_event, logger, debug_dir, pause_event),
        name="augment-vision",
        daemon=True,
    )
    monitor.start()
    vision.start()
    # 蓝方块快速存在检查独立常驻：不等OCR；OCR只负责候选名称、推荐和最终映射。
    presence = threading.Thread(
        target=candidate_presence_worker,
        args=(state, stop_event, logger, pause_event),
        name="candidate-presence",
        daemon=True,
    )
    presence.start()
    auto_detector: TencentAutoDetector | None = None
    # 本机 iCreate 0.7.1 实测没有游戏海克斯事件，默认不再读取/解密其日志或额外访问 LCU。
    # 仅保留纯截屏 OCR 与手动确认；如上游以后适配，可显式设 LOL_COACH_TENCENT_AUTO=1 重新实验。
    if os.environ.get("LOL_COACH_TENCENT_AUTO", "0") == "1":
        auto_detector = TencentAutoDetector(meta, state, stop_event, logger)
        auto_detector.start()
    else:
        state.set_auto_status("屏幕卡位确认监听中 · 腾讯日志已关闭")
    hud_research: HudResearchCollector | None = None
    if os.environ.get("LOL_COACH_HUD_RESEARCH", "0") == "1":
        hud_research = HudResearchCollector(state, stop_event, logger, LOGS / "hud-research")
        hud_research.start()
    selection_auto: SelectionAnimationDetector | None = None
    # 实局确认：悬停只用于定位；蓝按钮存在则否决收起；最终候选表映射ID。
    # 2026-12-18 22:09-22:22 连续四轮（双生火焰/尤里卡/质变：黄金阶/玻璃大炮）
    # 经用户确认全部正确，默认开启。
    if os.environ.get("LOL_COACH_SELECTION_AUTO", "1") == "1":
        selection_auto = SelectionAnimationDetector(state, stop_event, logger, pause_event=pause_event)
        selection_auto.start()
    root = tk.Tk()
    win = CoachWindow(root, meta, state, logger, always_show=False, position=(args.x, args.y))
    tray = None
    try:
        from lol_assistant.tray import TrayController
        tray = TrayController(win, state, pause_event, logger)
        if tray.start():
            logger.info("tray: started")
        else:
            tray = None
    except Exception as exc:
        logger.warning("tray: init failed: %s", type(exc).__name__)
        tray = None
    try:
        from PIL import ImageTk
        from lol_assistant.tray import _make_tray_image
        # 同一图标用于窗口/任务栏，保持存活避免PhotoImage被回收。
        win._app_icon = ImageTk.PhotoImage(_make_tray_image(64))
        root.iconphoto(True, win._app_icon)
    except Exception as exc:
        logger.warning("ui: app icon unavailable: %s", type(exc).__name__)
    logger.info("assistant: started pid=%s data=%s/%s", os.getpid(), meta.patch, meta.data_version)
    try:
        root.mainloop()
    finally:
        stop_event.set()
        if tray is not None:
            tray.stop()
        monitor.join(timeout=2.0)
        vision.join(timeout=3.0)
        presence.join(timeout=2.0)
        if auto_detector is not None:
            auto_detector.join(timeout=2.0)
        if hud_research is not None:
            hud_research.join(timeout=2.0)
        if selection_auto is not None:
            selection_auto.join(timeout=2.0)
        logger.info("assistant: exiting pid=%s", os.getpid())
    return 0


def scan_image(args, meta: MetaRepository, logger: logging.Logger) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    vision = AugmentVision(meta, logger)
    obs = vision.analyze_image(args.scan_image)
    result = {
        "names": list(obs.names),
        "ids": list(obs.ids),
        "scores": [round(s, 3) for s in obs.scores],
        "ocr_ms": obs.ocr_ms,
        "raw_texts": list(obs.raw_texts),
    }
    if args.champion:
        b = meta.champion(args.champion)
        if b:
            ranked = meta.rank_offer_for_champion(b.id, list(obs.names))
            result["champion"] = b.name
            result["recommendation"] = [
                {"name": a.name, "rank": a.rank, "win_rate": a.win_rate, "pick_rate": a.pick_rate}
                for a in ranked
            ]
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if obs.names else 2


def main() -> int:
    parser = argparse.ArgumentParser(description="海克斯大乱斗实时推荐助手（只读）")
    parser.add_argument("--demo", choices=["idle", "game", "offer", "reroll", "synergy", "fate"], help="预览界面，不监控真实游戏")
    parser.add_argument("--champion", default="Teemo", help="预览或离线测试使用的英雄")
    parser.add_argument("--x", type=int, default=None, help="临时覆盖窗口左上角 X；不给则恢复上次拖动位置（首次为 24）")
    parser.add_argument("--y", type=int, default=None, help="临时覆盖窗口左上角 Y；不给则恢复上次拖动位置（首次为 96）")
    parser.add_argument("--scan-image", help="离线 OCR 测试一张游戏截图后退出")
    parser.add_argument("--debug-vision", action="store_true", help="把标题带截图保存到 logs/vision-debug（仅排查）")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    saved = load_position() or DEFAULT_POSITION
    args.x = saved[0] if args.x is None else args.x
    args.y = saved[1] if args.y is None else args.y
    args.x, args.y = clamp_position(args.x, args.y)
    logger = setup_logging(args.verbose)
    try:
        meta = MetaRepository(DATA_DIR)
    except Exception as exc:
        logger.exception("加载数据失败：%s", exc)
        if args.verbose:
            print(f"无法加载数据：{exc}", file=sys.stderr)
        return 1
    if args.scan_image:
        return scan_image(args, meta, logger)
    if args.demo:
        return run_demo(args, meta, logger)
    return run_live(args, meta, logger)


if __name__ == "__main__":
    raise SystemExit(main())
