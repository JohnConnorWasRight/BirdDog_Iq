# Install plc-bench into a local virtualenv.
# Standalone diagnostics only: no model runtime and no network call while Bird Dog is running.
# From an offline bundle, wheels\ is used and nothing is downloaded.
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

py -3 -m venv .venv
$pip = ".\.venv\Scripts\pip.exe"
$offline = (Test-Path wheels) -and [bool](Get-ChildItem wheels -ErrorAction SilentlyContinue)
if ($offline) {
  Write-Host "Offline bundle: installing plc-bench from wheels. No network."
  & $pip install --no-index --find-links wheels .
} else {
  & $pip install .
}

Write-Host "Bird Dog is installed."
Write-Host "Standalone. The page runs deterministic diagnostics on this computer."
Write-Host "Start it with: scripts\run_win.bat"
Write-Host "Then open the page on this computer, port 4747."
