"""Fail-fast runtime check for the one-command local deployment."""
from importlib.util import find_spec
from pathlib import Path
import argparse
import sys

parser = argparse.ArgumentParser()
parser.add_argument("--require-gpu", action="store_true")
args = parser.parse_args()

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

import torch
cuda_available = bool(torch.cuda.is_available())
print(f"Torch: {torch.__version__}")
print(f"CUDA available: {cuda_available}")
if cuda_available:
    print(f"CUDA device: {torch.cuda.get_device_name(0)}")
if args.require_gpu and not cuda_available:
    print("Expected a CUDA-enabled PyTorch installation, but CUDA is unavailable.")
    print("Check the NVIDIA driver, then rerun tools/setup.ps1.")
    raise SystemExit(3)
