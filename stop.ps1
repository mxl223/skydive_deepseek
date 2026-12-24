# Stop SkyDive native desktop app (and the legacy web backend if it is still running).
$stopped = 0
$procs = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match 'desktop\.main' }
foreach ($p in $procs) {
    Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    $stopped++
}
if ($stopped -gt 0) { Write-Host "Stopped SkyDive desktop ($stopped process(es))." } else { Write-Host "SkyDive desktop is not running." }

$conn = Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($conn) {
    $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$($conn.OwningProcess)" -ErrorAction SilentlyContinue
    if ($proc -and $proc.CommandLine -match 'uvicorn' -and $proc.CommandLine -match 'app.server:app') {
        Stop-Process -Id $conn.OwningProcess -Force -ErrorAction SilentlyContinue
        Write-Host "Stopped legacy web backend (PID $($conn.OwningProcess))."
    }
}
