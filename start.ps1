$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

function Find-Python310Plus {
    foreach ($candidate in @(
        @{ Exe = "python"; Args = @() },
        @{ Exe = "py"; Args = @("-3") }
    )) {
        $cmd = Get-Command $candidate.Exe -ErrorAction SilentlyContinue
        if (-not $cmd) { continue }
        try {
            $ok = & $candidate.Exe @($candidate.Args + @("-c", "import sys; print(int(sys.version_info >= (3, 10)))")) 2>$null
            if ($LASTEXITCODE -eq 0 -and $ok -eq "1") {
                return $candidate
            }
        } catch {}
    }
    return $null
}

$VenvDir = Join-Path $Root ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$DepsMarker = Join-Path $VenvDir ".deps_ready"

if (-not (Test-Path $VenvPython)) {
    $py = Find-Python310Plus
    if (-not $py) {
        throw "Python 3.10 or newer is required. Install Python from https://www.python.org/downloads/ and check 'Add Python to PATH'."
    }
    Write-Host "[PrivateTraffic] Creating virtual environment (.venv)..."
    & $py.Exe @($py.Args + @("-m", "venv", $VenvDir))
    if ($LASTEXITCODE -ne 0) { throw "Failed to create virtual environment." }
}

if (-not (Test-Path $DepsMarker)) {
    Write-Host "[PrivateTraffic] Installing dependencies (first run only)..."
    & $VenvPython -m pip install --upgrade pip
    if ($LASTEXITCODE -ne 0) { throw "Failed to upgrade pip." }

    $hasNvidiaGpu = $false
    if (Get-Command "nvidia-smi" -ErrorAction SilentlyContinue) {
        & nvidia-smi -L 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) { $hasNvidiaGpu = $true }
    }

    if ($hasNvidiaGpu) {
        Write-Host "[PrivateTraffic] NVIDIA GPU detected; installing CUDA-enabled PyTorch..."
        & $VenvPython -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cu128
        if ($LASTEXITCODE -ne 0) {
            Write-Warning "CUDA wheel install failed; falling back to default PyPI index."
        }
    }

    & $VenvPython -m pip install -r (Join-Path $Root "requirements.txt")
    if ($LASTEXITCODE -ne 0) { throw "Failed to install requirements.txt." }

    New-Item -ItemType File -Force -Path $DepsMarker | Out-Null
}

$ModelCache = Join-Path $Root ".cache\models"
New-Item -ItemType Directory -Force -Path $ModelCache | Out-Null
$env:RF_HOME = $ModelCache
$env:ROBOFLOW_HOME = $ModelCache

$Port = $null
for ($p = 8000; $p -le 8010; $p++) {
    $busy = Get-NetTCPConnection -State Listen -LocalPort $p -ErrorAction SilentlyContinue
    if (-not $busy) {
        $Port = $p
        break
    }
}
if (-not $Port) { throw "No free port found between 8000 and 8010." }

$Url = "http://127.0.0.1:$Port"
Write-Host "[PrivateTraffic] Starting server at $Url (press Ctrl+C or close this window to stop)..."

$OpenBrowserScript = @"
for (`$i = 0; `$i -lt 120; `$i++) {
    Start-Sleep -Milliseconds 500
    try {
        `$r = Invoke-WebRequest -UseBasicParsing "$Url/api/cameras" -TimeoutSec 2
        if (`$r.StatusCode -eq 200) {
            Start-Process "$Url"
            break
        }
    } catch {}
}
"@
Start-Process -FilePath "powershell" -ArgumentList @("-NoProfile", "-WindowStyle", "Hidden", "-Command", $OpenBrowserScript) | Out-Null

& $VenvPython -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port $Port --workers 1
exit $LASTEXITCODE
