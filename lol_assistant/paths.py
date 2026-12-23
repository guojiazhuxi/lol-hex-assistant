"""应用路径：源码运行时写项目目录，PyInstaller便携版运行时写本机应用数据目录。"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def bundle_root() -> Path:
    """只读资源所在目录。PyInstaller单文件版为临时解包目录_MEIPASS。"""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parents[1]


def app_home() -> Path:
    """可写运行数据目录。

    源码运行保持项目目录，便于调试与测试。
    冻结版使用%LOCALAPPDATA%\\HexAssistant，不往桌面/Program Files或临时解包目录写日志。
    可用HEX_ASSISTANT_HOME指定独立目录（便携/测试）。
    """
    override = os.environ.get("HEX_ASSISTANT_HOME")
    if override:
        return Path(override).expanduser().resolve()
    if is_frozen():
        local = os.environ.get("LOCALAPPDATA")
        base = Path(local) if local else Path.home() / "AppData" / "Local"
        return (base / "HexAssistant").resolve()
    return Path(__file__).resolve().parents[1]


def logs_dir() -> Path:
    return app_home() / "logs"


def config_file() -> Path:
    return app_home() / "config" / "window.json"
