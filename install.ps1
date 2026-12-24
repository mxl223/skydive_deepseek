#requires -Version 5.1
<#
SkyDive DeepSeek - one-command installer for Windows 11.

Examples:
  # Run from a downloaded/cloned repository:
  .\install.ps1

  # Or run directly from GitHub (no git needed):
  powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://raw.githubusercontent.com/MXL223/skydive_deepseek/main/install.ps1 | iex"

Optional parameters when run as a file:
  -InstallDir <path>   installation folder (default: %LOCALAPPDATA%\SkyDiveDeepSeek)
  -SkipModels          do not download the ~380 MB local ASR/TTS/VAD models
  -NoShortcut          do not create Desktop/Start Menu shortcuts
  -NoLaunch            do not launch SkyDive after installation
#>
param(
    [string]$InstallDir = "",
    [switch]$SkipModels,
    [switch]$NoShortcut,
    [switch]$NoLaunch
)

$ErrorActionPreference = "Stop"
$RepoOwner = "MXL223"
$RepoName = "skydive_deepseek"
$RepoBranch = "main"
$RepoUrl = if ($env:SKYDIVE_REPO_URL) { $env:SKYDIVE_REPO_URL.TrimEnd("/") } else { "https://github.com/$RepoOwner/$RepoName" }

function Say([string]$Text) { Write-Host "[SkyDive] $Text" -ForegroundColor Cyan }
function Fail([string]$Text) { Write-Host "[SkyDive] ERROR: $Text" -ForegroundColor Red; exit 1 }

function Find-Python313 {
    $candidates = @()
    $pyCmd = Get-Command py -ErrorAction SilentlyContinue
    if ($pyCmd) {
        try {
            $p = & py -3.13 -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $p) { $candidates += $p.Trim() }
        } catch { }
    }
    $pythonCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pythonCmd) { $candidates += $pythonCmd.Source }
    $candidates += @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe"),
        (Join-Path $env:ProgramFiles "Python313\python.exe")
    )
    foreach ($c in $candidates) {
        if (-not $c -or -not (Test-Path -LiteralPath $c)) { continue }
        try {
            $ver = & $c -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
            if ($LASTEXITCODE -eq 0 -and $ver.Trim() -eq "3.13") { return $c }
        } catch { }
    }
    return $null
}

function Get-AppSource([string]$AppDir) {
    # If this script is being run from a checkout, use it directly.
    if ($PSScriptRoot -and (Test-Path -LiteralPath (Join-Path $PSScriptRoot "backend\requirements.txt"))) {
        return (Resolve-Path -LiteralPath $PSScriptRoot).Path
    }
    # Otherwise download the repository ZIP from GitHub (no git required).
    if (Test-Path -LiteralPath (Join-Path $AppDir "backend\requirements.txt")) {
        Say "Existing SkyDive installation found at $AppDir (keeping its files)."
        return $AppDir
    }
    $zipUrl = "$RepoUrl/archive/refs/heads/$RepoBranch.zip"
    $tmpZip = Join-Path $env:TEMP ("skydive-" + [guid]::NewGuid().ToString("N") + ".zip")
    $tmpDir = Join-Path $env:TEMP ("skydive-" + [guid]::NewGuid().ToString("N"))
    Say "Downloading SkyDive source from $zipUrl"
    try {
        Invoke-WebRequest -Uri $zipUrl -OutFile $tmpZip -UseBasicParsing
        Expand-Archive -LiteralPath $tmpZip -DestinationPath $tmpDir -Force
    } catch {
        Fail "Could not download/unzip source: $($_.Exception.Message)"
    }
    $root = Get-ChildItem -LiteralPath $tmpDir -Directory | Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName "backend\requirements.txt") } | Select-Object -First 1
    if (-not $root) { Fail "Downloaded archive did not contain a SkyDive checkout." }
    if (Test-Path -LiteralPath $AppDir) {
        # Only safe when AppDir is empty or a previous partial download.
        if (Get-ChildItem -LiteralPath $AppDir -Force | Select-Object -First 1) {
            Fail "InstallDir exists and is not empty: $AppDir. Choose an empty directory with -InstallDir."
        }
        Remove-Item -LiteralPath $AppDir -Force
    }
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $AppDir) | Out-Null
    Move-Item -LiteralPath $root.FullName -Destination $AppDir
    Remove-Item -LiteralPath $tmpZip -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $tmpDir -Recurse -Force -ErrorAction SilentlyContinue
    return $AppDir
}

try {
    if (-not $InstallDir) {
        if ($env:SKYDIVE_INSTALL_DIR) { $InstallDir = $env:SKYDIVE_INSTALL_DIR } else { $InstallDir = Join-Path $env:LOCALAPPDATA "SkyDiveDeepSeek" }
    }
    $resolvedApp = Get-AppSource -AppDir $InstallDir
    $InstallDir = $resolvedApp
    Say "Install directory: $InstallDir"

    $python = Find-Python313
    if (-not $python) {
        $winget = Get-Command winget -ErrorAction SilentlyContinue
        if (-not $winget) {
            Fail "Python 3.13 is required. Install it from https://www.python.org/downloads/ (check 'Add python.exe to PATH') and re-run this script."
        }
        Say "Python 3.13 not found. Installing it for the current user with winget..."
        & winget install --id Python.Python.3.13 -e --scope user --silent --accept-package-agreements --accept-source-agreements
        $python = Find-Python313
        if (-not $python) {
            Fail "Python 3.13 installation did not complete. Install Python 3.13 manually and re-run install.ps1."
        }
    }
    Say "Using Python: $python"

    $env:PYTHONUTF8 = "1"
    $venvDir = Join-Path $InstallDir ".venv"
    $venvPython = Join-Path $venvDir "Scripts\python.exe"
    if (-not (Test-Path -LiteralPath $venvPython)) {
        Say "Creating virtual environment..."
        & $python -m venv $venvDir
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $venvPython)) { Fail "Could not create the virtual environment." }
    }

    Say "Installing Python dependencies (may take a few minutes on first run)..."
    & $venvPython -m pip install --disable-pip-version-check --upgrade pip
    if ($LASTEXITCODE -ne 0) { Fail "pip upgrade failed." }
    & $venvPython -m pip install --disable-pip-version-check -r (Join-Path $InstallDir "backend\requirements.txt")
    if ($LASTEXITCODE -ne 0) { Fail "Dependency installation failed." }

    if (-not $SkipModels) {
        Say "Downloading/unpacking local speech models (~380 MB; first run only)..."
        & $venvPython (Join-Path $InstallDir "scripts\setup_models.py")
        if ($LASTEXITCODE -ne 0) { Fail "Model setup failed. Check your network and re-run install.ps1." }
    } else {
        Say "Skipping model download (-SkipModels). Run scripts\setup_models.py later."
    }

    $pythonw = Join-Path $venvDir "Scripts\pythonw.exe"
    if (-not (Test-Path -LiteralPath $pythonw)) { $pythonw = $venvPython }

    if (-not $NoShortcut) {
        try {
            $icon = Join-Path $InstallDir "assets\skydive.ico"
            $shell = New-Object -ComObject WScript.Shell
            $targets = @(
                (Join-Path ([Environment]::GetFolderPath("Desktop")) "SkyDive DeepSeek.lnk"),
                (Join-Path ([Environment]::GetFolderPath("Programs")) "SkyDive DeepSeek.lnk")
            )
            foreach ($lnk in $targets) {
                $shortcut = $shell.CreateShortcut($lnk)
                $shortcut.TargetPath = $pythonw
                $shortcut.Arguments = "-m desktop.main"
                $shortcut.WorkingDirectory = $InstallDir
                $shortcut.IconLocation = "$icon,0"
                $shortcut.Description = "SkyDive DeepSeek - local voice + desktop AI assistant"
                $shortcut.Save()
            }
            Say "Desktop/Start Menu shortcuts created (SkyDive DeepSeek)."
        } catch {
            Write-Host "[SkyDive] Warning: could not create shortcuts: $($_.Exception.Message)" -ForegroundColor Yellow
        }
    }

    Say "Installation complete."
    Write-Host ""
    Write-Host "Next steps:"
    Write-Host "  1. Launch SkyDive from the Desktop shortcut (or run .\start.cmd in $InstallDir)."
    Write-Host "  2. Open Settings (gear icon) -> API Settings, paste your own DeepSeek API Key, and click Save."
    Write-Host "     (Or set DEEPSEEK_API_KEY in a local .env; never commit .env.)"
    Write-Host "  3. The first launch loads local models in ~10-20 seconds; wait for the Idle status."
    Write-Host "Log: $InstallDir\logs\desktop.log"
    if (-not $NoLaunch) {
        try { Start-Process -FilePath $pythonw -ArgumentList "-m", "desktop.main" -WorkingDirectory $InstallDir }
        catch { Write-Host "[SkyDive] Could not launch automatically: $($_.Exception.Message)" -ForegroundColor Yellow }
    }
    exit 0
} catch {
    Write-Host "[SkyDive] ERROR: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
