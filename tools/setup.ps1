param(
    [switch]$CpuOnly
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$venv = Join-Path $root ".venv"
$python = Join-Path $venv "Scripts\python.exe"

if (-not (Test-Path $python)) {
    Write-Host "Creating project-local virtual environment at $venv"
    python -m venv $venv
}

Write-Host "Installing runtime dependencies into the project-local environment..."
& $python -m pip install --upgrade pip
& $python -m pip install -r (Join-Path $root "requirements.txt")

$hasNvidia = $false
$gpuReady = $false
if (-not $CpuOnly) {
    try {
        & nvidia-smi --query-gpu=name --format=csv,noheader 2>$null | Out-Null
        $hasNvidia = ($LASTEXITCODE -eq 0)
    } catch {
        $hasNvidia = $false
    }
}

if ($hasNvidia) {
    Write-Host "NVIDIA GPU detected. Installing the tested CUDA 12.8 PyTorch profile..."
    try {
        & $python -m pip install -r (Join-Path $root "requirements-gpu-cu128.txt")
        if ($LASTEXITCODE -ne 0) { throw "CUDA PyTorch installation failed" }
        & $python -c "import torch; raise SystemExit(0 if torch.cuda.is_available() else 1)"
        $gpuReady = ($LASTEXITCODE -eq 0)
    } catch {
        $gpuReady = $false
    }
    if (-not $gpuReady) {
        Write-Host "CUDA is unavailable with the detected hardware/driver. Falling back to the CPU profile."
        & $python -m pip install -r (Join-Path $root "requirements-cpu.txt")
    }
} else {
    Write-Host "No NVIDIA GPU detected. Installing the CPU fallback profile. Detection view will be slower."
    & $python -m pip install -r (Join-Path $root "requirements-cpu.txt")
}

Write-Host "Checking the complete runtime..."
& $python (Join-Path $root "tools\check_runtime.py")
Write-Host "Setup complete. Start the application with: powershell -File tools\start.ps1"
