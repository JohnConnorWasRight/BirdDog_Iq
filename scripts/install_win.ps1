# Install plc-bench into a local virtualenv and prepare a local Ollama model.
# From an offline bundle, wheels\ is used and nothing is downloaded.
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

py -3 -m venv .venv
$pip = ".\.venv\Scripts\pip.exe"
$offline = (Test-Path wheels) -and [bool](Get-ChildItem wheels -ErrorAction SilentlyContinue)
if ($offline) {
  & $pip install --no-index --find-links wheels .
} else {
  & $pip install .
}

Write-Host "Bird Dog is installed. Start it with: scripts\run_win.bat"
Write-Host "Then open http://127.0.0.1:4747"

if ($env:PLC_BENCH_SKIP_OLLAMA -eq "1") {
  Write-Host "Skipping Ollama setup (PLC_BENCH_SKIP_OLLAMA=1)."
  exit 0
}

$model = if ($env:OLLAMA_MODEL) { $env:OLLAMA_MODEL } else { "qwen2.5-coder:7b" }
$ollama = Get-Command ollama -ErrorAction SilentlyContinue

if (-not $ollama) {
  Write-Host "Ollama is not installed. The agent needs it on this PC for local tool-calling."
  if ($offline) {
    Write-Host "This copy was built for an air-gapped PC, so Ollama was not downloaded."
    Write-Host "Install Ollama from a USB copy of https://ollama.com/download/windows"
    Write-Host "The model should already have been pulled before disconnecting:"
    Write-Host "  ollama pull $model"
    exit 0
  }
  $install = $env:PLC_BENCH_INSTALL_OLLAMA -eq "1"
  if (-not $install) {
    try {
      if (-not [Console]::IsInputRedirected) {
        $answer = Read-Host "Install Ollama now with winget? [y/N]"
        if ($answer -match '^(y|yes)$') { $install = $true }
      }
    } catch {
      $install = $false
    }
  }
  if ($install) {
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if (-not $winget) {
      Write-Host "winget is not available. Install Ollama from https://ollama.com/download/windows"
      Write-Host "Then run: ollama pull $model"
      exit 0
    }
    winget install --id Ollama.Ollama -e --accept-package-agreements --accept-source-agreements
    $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path", "User")
    $ollama = Get-Command ollama -ErrorAction SilentlyContinue
  } else {
    Write-Host "Install Ollama from https://ollama.com/download/windows"
    Write-Host "Then run: ollama pull $model"
    Write-Host "Or re-run with `$env:PLC_BENCH_INSTALL_OLLAMA='1'"
    exit 0
  }
}

if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
  Write-Host "Ollama is still not on PATH. Open a new terminal after installing it, then run: ollama pull $model"
  exit 0
}

if ($offline) {
  Write-Host "Offline bundle: not pulling a model. If $model is not already in Ollama, copy it before you disconnect."
  exit 0
}

Write-Host "Pulling $model so this PC can run the agent with the network disconnected."
Write-Host "A larger option, when memory allows: ollama pull qwen2.5-coder:14b"
try {
  ollama pull $model
} catch {
  Write-Host "Could not pull $model. When this PC is online, run: ollama pull $model"
}
