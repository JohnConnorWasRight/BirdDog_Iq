@echo off
cd /d "%~dp0.."
if not exist ".venv\Scripts\bench.exe" (
  echo Run scripts\install_win.ps1 first.
  exit /b 1
)
".venv\Scripts\bench.exe" --host 127.0.0.1 --port 4747
