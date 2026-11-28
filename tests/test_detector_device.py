import sys
from types import SimpleNamespace

import torch

from app import detector


class FakeModel:
    def __init__(self, device):
        self.device = device


def install_fake_rfdetr(monkeypatch, factory):
    monkeypatch.setitem(sys.modules, "rfdetr", SimpleNamespace(RFDETRNano=factory))


def test_auto_selects_cuda_when_available(monkeypatch):
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    created = []

    def factory(device):
        created.append(device)
        return FakeModel(device)

    install_fake_rfdetr(monkeypatch, factory)
    vehicle_detector = detector.VehicleDetector()

    assert vehicle_detector.device == "cuda"
    assert vehicle_detector.model.device == "cuda"
    assert created == ["cuda"]


def test_auto_falls_back_to_cpu_when_cuda_model_initialization_fails(monkeypatch):
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    created = []

    def factory(device):
        created.append(device)
        if device == "cuda":
            raise RuntimeError("CUDA initialization failed")
        return FakeModel(device)

    install_fake_rfdetr(monkeypatch, factory)
    vehicle_detector = detector.VehicleDetector()

    assert vehicle_detector.device == "cpu"
    assert vehicle_detector.model.device == "cpu"
    assert created == ["cuda", "cpu"]


def test_explicit_cuda_does_not_silently_change_requested_device(monkeypatch):
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    created = []

    def factory(device):
        created.append(device)
        raise RuntimeError("CUDA initialization failed")

    install_fake_rfdetr(monkeypatch, factory)
    vehicle_detector = detector.VehicleDetector(device="cuda")

    assert vehicle_detector.device == "cuda"
    assert vehicle_detector.model is None
    assert created == ["cuda"]
