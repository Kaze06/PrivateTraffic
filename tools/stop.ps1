$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$listener = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
if ($listener) {
    $api = Get-CimInstance Win32_Process -Filter "ProcessId=$($listener[0].OwningProcess)"
    if ($api.CommandLine -like '*uvicorn app.main:app*') {
        Stop-Process -Id $api.ProcessId
        Write-Host "PrivateTraffic API stopped."
    } else {
        throw "Port 8000 belongs to another process; left running."
    }
} else {
    Write-Host "PrivateTraffic API is not running."
}

Get-CimInstance Win32_Process | Where-Object {
    $_.CommandLine -like "*$root*run_detector_worker.py*"
} | ForEach-Object {
    Stop-Process -Id $_.ProcessId -ErrorAction SilentlyContinue
    Write-Host "Detector worker stopped (PID $($_.ProcessId))."
}
