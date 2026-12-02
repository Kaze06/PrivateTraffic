# PrivateTraffic

PrivateTraffic is a GPS-free public-camera traffic monitoring dashboard. It provides live MnDOT camera mapping, real-time RF-DETR vehicle detection and flow estimation, timestamped MP4 replay counting, calibrated road congestion levels, and page-session threshold alerts without collecting user location data.

## Quick Start (Windows)

**Prerequisites:** [Python 3.10–3.12](https://www.python.org/downloads/) installed with **Add Python to PATH** checked.

1. Download the latest release ZIP (or clone this repository).
2. Double-click **`start.bat`** (or run `.\start.ps1` in PowerShell).
3. On the first launch, the script automatically creates `.venv`, detects an NVIDIA GPU (if present) for CUDA PyTorch, installs runtime dependencies, starts the server on `http://127.0.0.1:8000` (or the next free port), and opens your browser.

Model weights are downloaded automatically into `.cache/models/` on first use. Close the terminal window (or press `Ctrl+C`) to stop the server and detector.

## Key Features

- **GPS-Free Live Map**: Browse and filter MnDOT pilot cameras (`C631`, `C825`, `C1628`, `C8351`) without requesting browser geolocation.
- **Detection View**: Switch any camera to **Detection view** to start RF-DETR Nano vehicle tracking and rolling 60-second flow estimation.
- **Backup MP4 Replay**: Expand **Manage Backup Videos & Replays** to upload a local MP4 clip with its recording timestamp and run automated 60-second window counting, then use **Purge All Backups & Reset to Live** to restore live feeds.
- **Page-Session Alerts**: Set a threshold (`veh/min`) to receive crossing alerts while the dashboard tab remains open.

## Development & Testing

Install test dependencies and run the test suite (no model weights required):

```powershell
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -B -m pytest -q
```

For architecture contracts, acceptance records, and manual CLI worker options, see [`docs/CONTRACT.md`](docs/CONTRACT.md) and [`docs/ACCEPTANCE.md`](docs/ACCEPTANCE.md).

## Team

- Zian Song `1240008286` (leader): integration and acceptance coordination
- Jiajun Chen `1240000551`: source and failure-state acceptance
- Ziyan Yao `1230020566`: measurement and calibration acceptance
