@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  echo Python environment .venv is missing. See README.md.
  pause
  exit /b 1
)
rem Do not launch .venv pythonw.exe directly: files under the workspace inherit
rem a Low Integrity label on this machine, and Windows blocks tray registration
rem from Low Integrity processes. Use the base interpreter named in pyvenv.cfg;
rem run_assistant.py adds the venv site-packages without changing any ACL.
set "HEX_PY="
for /f "tokens=2 delims== " %%A in ('findstr /b "home " ".venv\pyvenv.cfg"') do set "HEX_PY=%%A"
if not defined HEX_PY (
  echo Cannot find base Python in .venv\pyvenv.cfg.
  pause
  exit /b 1
)
if not exist "%HEX_PY%\pythonw.exe" (
  echo Base Python not found: %HEX_PY%\pythonw.exe
  pause
  exit /b 1
)
start "" /D "%~dp0" "%HEX_PY%\pythonw.exe" "%~dp0run_assistant.py"
exit /b 0
