@echo off
setlocal
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1"
if errorlevel 1 (
    echo.
    echo [PrivateTraffic] Startup failed. Press any key to exit.
    pause >nul
    exit /b 1
)
