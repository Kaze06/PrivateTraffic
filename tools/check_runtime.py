"""Fail-fast runtime check for the one-command local deployment."""
from importlib.util import find_spec
from pathlib import Path
import sys

REQUIRED = {
    "fastapi": "API",
    "uvicorn": "API server",
    "sqlalchemy": "database",
    "requests": "detector API client",
    "cv2": "OpenCV frame decoding",
    "torch": "model inference",
    "torchvision": "model inference",
    "rfdetr": "RF-DETR detector",
    "supervision": "tracking and annotations",
    "av": "segment-aligned HLS decoding",
}

missing = [f"{module} ({purpose})" for module, purpose in REQUIRED.items() if find_spec(module) is None]
if missing:
    print("Missing runtime modules:")
    print("  " + "\n  ".join(missing))
    print("Run: powershell -File tools/setup.ps1")
    raise SystemExit(2)

root = Path(__file__).resolve().parents[1]
print(f"Runtime OK: {sys.executable}")
print(f"Project root: {root}")
