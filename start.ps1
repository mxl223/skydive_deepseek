# SkyDive DeepSeek desktop launcher (native PySide6 desktop UI, no browser/server needed)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = Join-Path $root ".venv\Scripts\python.exe"
$pyw = Join-Path $root ".venv\Scripts\pythonw.exe"
if (-not (Test-Path -LiteralPath $py)) {
    Write-Host "Python venv not found: $py"
    Write-Host "Run install.cmd (or .\install.ps1) first to install dependencies and local models."
    exit 1
}
if (Test-Path -LiteralPath $pyw) { $launch = $pyw } else { $launch = $py }
$env:PYTHONUTF8 = "1"
$env:PYTHONUNBUFFERED = "1"
Start-Process -FilePath $launch -ArgumentList "-m", "desktop.main" -WorkingDirectory $root -WindowStyle Normal
Write-Host "SkyDive desktop starting... first local model load takes about 7-10 seconds."
Write-Host "Log: $root\logs\desktop.log"
