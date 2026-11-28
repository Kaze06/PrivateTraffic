$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    throw "Project environment is missing. Run powershell -File tools/setup.ps1 first."
}

& $python (Join-Path $root "tools\check_runtime.py")

$existing = Get-NetTCPConnection -State Listen -LocalPort 8000 -ErrorAction SilentlyContinue
if ($existing) {
    throw "Port 8000 is already in use. Stop the existing process before starting PrivateTraffic."
}

$logs = Join-Path $root "artifacts\runtime"
New-Item -ItemType Directory -Force -Path $logs | Out-Null
$modelCache = Join-Path $logs 'model-cache'
New-Item -ItemType Directory -Force -Path $modelCache | Out-Null
$env:RF_HOME = $modelCache
$env:ROBOFLOW_HOME = $modelCache

$apiOut = Join-Path $logs "api.out.log"
$apiErr = Join-Path $logs "api.err.log"
$workerOut = Join-Path $logs "worker.out.log"
$workerErr = Join-Path $logs "worker.err.log"

$api = Start-Process -FilePath $python `
    -ArgumentList "-m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000" `
    -WorkingDirectory $root -WindowStyle Hidden `
    -RedirectStandardOutput $apiOut -RedirectStandardError $apiErr -PassThru

try {
    $ready = $false
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Seconds 1
        try {
            $response = Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8000/api/cameras -TimeoutSec 2
            if ($response.StatusCode -eq 200) { $ready = $true; break }
        } catch {}
    }
    if (-not $ready) { throw "API did not become ready. See $apiErr" }

    $worker = Start-Process -FilePath $python `
        -ArgumentList "run_detector_worker.py" `
        -WorkingDirectory $root -WindowStyle Hidden `
        -RedirectStandardOutput $workerOut -RedirectStandardError $workerErr -PassThru
} catch {
    if ($api -and -not $api.HasExited) { Stop-Process -Id $api.Id }
    throw
}

Write-Host "PrivateTraffic is running at http://127.0.0.1:8000/"
Write-Host "API PID: $($api.Id); detector PID: $($worker.Id)"
Write-Host "Logs: $logs"
