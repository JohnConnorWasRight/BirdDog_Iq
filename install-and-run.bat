@echo off
setlocal EnableExtensions EnableDelayedExpansion
title Bird Dog - install and run
cd /d "%~dp0"

echo.
echo  ============================================
echo   Bird Dog - local read-only PLC agent
echo  ============================================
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
  echo Python 3.11 or newer was not found.
  echo Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
  echo Then double-click install-and-run.bat again.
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

rem ---------- 3. Install Bird Dog + all 4 live PLC drivers ----------
echo Installing Bird Dog and the PLC drivers ^(Rockwell, Siemens, Modbus, OPC UA^)...
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul 2>&1
".venv\Scripts\python.exe" -m pip install -e ".[rockwell,siemens,modbus,opcua]"
if errorlevel 1 (
  echo.
  echo Install failed. Check your internet connection and try again.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -c "import pylogix, snap7, pymodbus, asyncua; print('PLC drivers OK: pylogix, snap7, pymodbus, asyncua')"

rem ---------- 4. Ollama ----------
set "OLLAMA="
where ollama >nul 2>&1
if not errorlevel 1 set "OLLAMA=ollama"
if not defined OLLAMA if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" set "OLLAMA=%LOCALAPPDATA%\Programs\Ollama\ollama.exe"

if not defined OLLAMA (
  echo.
  echo Ollama is not installed. Bird Dog needs it to answer in plain English.
  echo Download it from https://ollama.com/download , install it, then run:
  echo     ollama pull qwen2.5-coder:7b
  echo Bird Dog will still start now; it shows an honest notice until Ollama is ready.
) else (
  curl -s -o nul -m 3 http://127.0.0.1:11434/api/tags >nul 2>&1
  if errorlevel 1 (
    echo Starting Ollama ...
    start "" /min "!OLLAMA!" serve
    timeout /t 5 /nobreak >nul
  )
  set "HASMODEL="
  for /f "skip=1 tokens=1" %%M in ('"!OLLAMA!" list 2^>nul') do set "HASMODEL=1"
  if not defined HASMODEL (
    echo.
    echo Ollama is installed but no model has been pulled yet.
    set "ANS=Y"
    set /p "ANS=Pull qwen2.5-coder:7b now? About 4.7 GB. [Y/n] "
    if /i not "!ANS!"=="n" "!OLLAMA!" pull qwen2.5-coder:7b
  ) else (
    echo Ollama models found:
    "!OLLAMA!" list
  )
)

rem ---------- 5. Start Bird Dog ----------
echo.
echo Starting Bird Dog on http://127.0.0.1:4747 ...
start "Bird Dog" /min ".venv\Scripts\bench.exe" --host 127.0.0.1 --port 4747
timeout /t 4 /nobreak >nul
start "" http://127.0.0.1:4747
echo.
echo Bird Dog is running at http://127.0.0.1:4747
echo Close the minimized "Bird Dog" window to stop it.
echo.
pause
endlocal
