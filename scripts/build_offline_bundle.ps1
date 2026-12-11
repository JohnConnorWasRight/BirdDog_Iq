# Build a folder you can copy to an air-gapped Windows PC on a USB stick.
# Run this on a Windows PC while it still has internet. Wheels are specific
# to Windows and the CPU.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$out = Join-Path $root "dist\plc-bench-offline"
if (Test-Path $out) { Remove-Item -Recurse -Force $out }
New-Item -ItemType Directory -Path (Join-Path $out "wheels") | Out-Null
$exclude = @(".venv", "dist", "data", ".git", "__pycache__", "wheels")
Get-ChildItem $root -Force | Where-Object { $exclude -notcontains $_.Name } | ForEach-Object {
  Copy-Item $_.FullName -Destination $out -Recurse -Force
}
py -3 -m pip download $root "pylogix>=1.0" "python-snap7>=3.2" "asyncua>=1.1" "pymodbus>=3.6" "fastmcp>=2.0" "acd-tools>=0.1" -d (Join-Path $out "wheels")
$zip = Join-Path $root "dist\plc-bench-offline.zip"
if (Test-Path $zip) { Remove-Item -Force $zip }
Compress-Archive -Path $out -DestinationPath $zip
Write-Host "Wrote $zip"
Write-Host "Before you disconnect, pull the local model this agent will use:"
Write-Host "  ollama pull qwen2.5-coder:7b"
Write-Host "On the air-gapped PC: unpack the archive, then run scripts\install_win.ps1"
