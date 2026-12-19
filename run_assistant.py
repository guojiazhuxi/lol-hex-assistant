"""以普通桌面权限启动助手。

`.venv\\Scripts\\pythonw.exe` 位于工作区，继承了低完整性标签；Windows 会因此把
该启动器创建的进程降为 Low Integrity，并拒绝它向任务栏注册通知图标。
这里直接使用 pyvenv.cfg 指向的原生 Python（不携带低完整性标签），再显式加入
虚拟环境依赖目录。无需修改任何系统或文件ACL设置。
"""
from __future__ import annotations

import os
import runpy
import site
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
site_packages = ROOT / ".venv" / "Lib" / "site-packages"
if not site_packages.is_dir():
    raise SystemExit("虚拟环境依赖目录不存在：" + str(site_packages))
site.addsitedir(str(site_packages))
os.environ.setdefault("VIRTUAL_ENV", str(ROOT / ".venv"))
sys.argv[0] = str(ROOT / "assistant.py")
runpy.run_path(str(ROOT / "assistant.py"), run_name="__main__")
