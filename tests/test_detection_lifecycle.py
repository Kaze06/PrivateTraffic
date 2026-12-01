import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.detector_manager import DetectorManager
from app.models import CameraSourceModel
from app.routers import detection
from app import video_stream


class FakeProcess:
    def __init__(self, returncode=None):
        self.returncode = returncode
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.returncode = -9


def test_manager_reuses_same_camera_and_warm_process_across_switches(monkeypatch):
    manager = DetectorManager()
    process = FakeProcess()
    calls = []

    def fake_popen(args, **kwargs):
        calls.append((args, kwargs))
        return process if len(calls) == 1 else FakeProcess()

    monkeypatch.setattr("app.detector_manager.subprocess.Popen", fake_popen)
    monkeypatch.setattr("app.detector_manager.frame_metadata", lambda camera_id: None)

    first = manager.start("camera-a", "http://127.0.0.1:8002/")
    repeated = manager.start("camera-a", "http://127.0.0.1:8002/")
    second = manager.start("camera-b", "http://127.0.0.1:8002/")

    assert first == {"state": "starting", "camera_id": "camera-a"}
    assert repeated == first
    assert second == {"state": "starting", "camera_id": "camera-b"}
    assert len(calls) == 1
    assert not process.terminated
    assert calls[0][0][-1] == "--receipt-time"
    assert calls[0][1]["env"]["API_BASE_URL"] == "http://127.0.0.1:8002"
    assert Path(calls[0][1]["env"]["FRAME_DIR"]) == video_stream.SHM_DIR
    monkeypatch.setattr("app.detector_manager.frame_metadata", lambda camera_id: {"usable": True})
    assert manager.status("camera-b")["state"] == "running"
    assert manager.pause() == {"state": "idle", "camera_id": None}
    assert not process.terminated
    assert manager.stop() == {"state": "idle", "camera_id": None}
    assert process.terminated


def test_manager_reports_worker_exit(monkeypatch):
    manager = DetectorManager()
    process = FakeProcess()
    calls = []
    monkeypatch.setattr("app.detector_manager.subprocess.Popen",
                        lambda *args, **kwargs: calls.append(kwargs) or process)
    manager.start("camera-a", "http://127.0.0.1:8000")
    calls[0]["stdout"].write(
        "Traceback (most recent call last)\n"
        "PermissionError: [WinError 5] Access is denied\n"
        "[https @ 000001] Error reading HTTP response: End of file\n"
    )
    calls[0]["stdout"].flush()
    process.returncode = 2

    assert manager.status() == {
        "state": "failed", "camera_id": "camera-a", "exit_code": 2,
        "detail": "PermissionError: [WinError 5] Access is denied",
    }


def test_worker_frame_directories_are_isolated_by_api_process(monkeypatch, tmp_path):
    monkeypatch.delenv("FRAME_DIR", raising=False)
    monkeypatch.setattr(video_stream, "FRAME_ROOT", tmp_path)
    monkeypatch.setattr(video_stream, "SHM_DIR", tmp_path)
    first = video_stream.configure_worker_frame_dir(1001)
    second = video_stream.configure_worker_frame_dir(1002)

    assert first == tmp_path / "1001"
    assert second == tmp_path / "1002"
    assert first.is_dir() and second.is_dir()


def test_detection_start_selects_live_and_dated_replay_and_rejects_missing_source_metadata(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    with factory() as db:
        db.add_all([
            CameraSourceModel(id="live-camera", title="Live", latitude=0, longitude=0,
                              stream_url="https://example.test/live.m3u8", current_status="initializing"),
            CameraSourceModel(id="replay-camera", title="Replay", latitude=0, longitude=0,
                              stream_url="/uploads/clip.mp4", current_status="replay_not_live",
                              recording_time=datetime(2020, 1, 1, tzinfo=timezone.utc)),
            CameraSourceModel(id="undated-replay", title="Undated replay", latitude=0, longitude=0,
                              stream_url="/uploads/undated.mp4", current_status="replay_not_live"),
            CameraSourceModel(id="missing-source", title="Missing source", latitude=0, longitude=0),
        ])
        db.commit()

    app = FastAPI()
    app.include_router(detection.router)

    def db_override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = db_override
    selected = []
    starts = []
    monkeypatch.setattr(detection, "set_active_focus", lambda payload: selected.append(payload["camera_id"]))
    monkeypatch.setattr(detection, "missing_detector_dependencies", lambda: [])
    monkeypatch.setattr(detection.detector_manager, "start",
                        lambda camera_id, api_base_url: starts.append((camera_id, api_base_url))
                        or {"state": "starting", "camera_id": camera_id})

    with TestClient(app) as client:
        response = client.post("/api/detection/start", json={"camera_id": "live-camera"})
        replay = client.post("/api/detection/start", json={"camera_id": "replay-camera"})
        undated = client.post("/api/detection/start", json={"camera_id": "undated-replay"})
        missing = client.post("/api/detection/start", json={"camera_id": "missing-source"})

    assert response.status_code == 200
    assert response.json() == {"state": "starting", "camera_id": "live-camera"}
    assert replay.status_code == 200
    assert replay.json() == {"state": "starting", "camera_id": "replay-camera"}
    assert selected == ["live-camera", "replay-camera"]
    assert starts == [("live-camera", "http://testserver"), ("replay-camera", "http://testserver")]
    assert undated.status_code == 409
    assert undated.json()["detail"] == "Replay camera requires recording_time"
    assert missing.status_code == 409
    assert missing.json()["detail"] == "Camera source has no stream URL"
    engine.dispose()


def test_detection_start_explains_missing_detector_dependencies(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    with factory() as db:
        db.add(CameraSourceModel(id="live-camera", title="Live", latitude=0, longitude=0,
                                 stream_url="https://example.test/live.m3u8", current_status="initializing"))
        db.commit()

    app = FastAPI()
    app.include_router(detection.router)

    def db_override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = db_override
    monkeypatch.setattr(detection, "missing_detector_dependencies", lambda: ["torch", "rfdetr"])
    monkeypatch.setattr(detection.detector_manager, "start",
                        lambda *args: (_ for _ in ()).throw(AssertionError("worker must not start")))

    with TestClient(app) as client:
        response = client.post("/api/detection/start", json={"camera_id": "live-camera"})

    assert response.status_code == 503
    assert "torch, rfdetr" in response.json()["detail"]
    assert "Install the project requirements" in response.json()["detail"]
    engine.dispose()
