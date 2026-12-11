@echo off
setlocal EnableExtensions
title Bird Dog - install and run
cd /d "%~dp0"

echo.
echo  ============================================
echo   Bird Dog - standalone read-only PLC diagnostics
echo  ============================================
echo.
echo  No model. No internet connection while it runs.
echo  Python 3.11 or newer must already be installed.
echo.

rem ---------- 1. Find Python 3.11+ ----------
set "PYEXE="
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)" >nul 2>&1
if not errorlevel 1 set "PYEXE=py -3"
if not defined PYEXE (
  python -c "import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)" >nul 2>&1
  if not errorlevel 1 set "PYEXE=python"
)
if not defined PYEXE (
  echo Python 3.11 or newer was not found on PATH.
  echo Install Python on this PC first, then double-click install-and-run.bat again.
  echo.
  pause
  exit /b 1
)
echo Using Python: %PYEXE%

rem ---------- 2. Virtual environment ----------
if not exist ".venv\Scripts\python.exe" (
  echo Creating .venv ...
  %PYEXE% -m venv .venv
  if errorlevel 1 (
    echo Could not create .venv.
    pause
    exit /b 1
  )
)

rem ---------- 3. Install Bird Dog. Prefer the offline wheels folder. ----------
echo Installing Bird Dog and the optional PLC read drivers...
if exist "wheels\*" (
  echo Offline bundle: installing from wheels. No network.
  ".venv\Scripts\python.exe" -m pip install --no-index --find-links wheels -e ".[rockwell,siemens,modbus,opcua]"
) else (
  ".venv\Scripts\python.exe" -m pip install -e ".[rockwell,siemens,modbus,opcua]"
)
if errorlevel 1 (
  echo.
  echo Install failed. On an air-gapped PC, use the offline bundle so the wheels folder is present.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -c "print('Bird Dog is installed. Standalone diagnostics, read-only PLC drivers when present.')"

rem ---------- 4. Start Bird Dog ----------
echo.
echo Starting Bird Dog on this computer, port 4747 ...
start "Bird Dog" /min ".venv\Scripts\bench.exe" --host 127.0.0.1 --port 4747
timeout /t 4 /nobreak >nul
start "" http://127.0.0.1:4747
echo.
echo Bird Dog is running. Close the minimized Bird Dog window to stop it.
echo.
pause
endlocal
