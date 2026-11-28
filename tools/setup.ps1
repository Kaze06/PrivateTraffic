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

Write-Host "Checking the complete runtime..."
& $python (Join-Path $root "tools\check_runtime.py")
Write-Host "Setup complete. Start the application with: powershell -File tools\start.ps1"
