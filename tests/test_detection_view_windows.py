import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import video_stream
from app.detector_manager import DetectorManager
from app.routers import cameras
import run_detector_worker as worker


class _NoFinallyProcess:
    def __init__(self):
        self.returncode = None
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 1

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.returncode = -9


def test_manager_stop_clears_stale_shm_frames_when_worker_killed(monkeypatch, tmp_path):
    monkeypatch.delenv("FRAME_DIR", raising=False)
    monkeypatch.setattr(video_stream, "FRAME_ROOT", tmp_path)
    monkeypatch.setattr(video_stream, "SHM_DIR", tmp_path)
    monkeypatch.setattr("app.detector_manager.configure_worker_frame_dir",
                        lambda: video_stream.configure_worker_frame_dir(4321))
    monkeypatch.setattr("app.detector_manager.subprocess.Popen",
                        lambda *args, **kwargs: _NoFinallyProcess())

    manager = DetectorManager()
    manager.start("camera-win", "http://127.0.0.1:8000")

    frame_path = video_stream.get_shm_frame_path("camera-win")
    frame_path.write_bytes(b"\xff\xd8valid\xff\xd9")
    frame_path.with_suffix(".json").write_text(json.dumps({
        "usable": True,
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "is_replay": False,
        "written_at": time.time(),
        "sequence": "seq-1",
    }))
    assert frame_path.is_file()

    manager.stop()

    assert not frame_path.exists()
    assert not frame_path.with_suffix(".json").exists()


def test_websocket_survives_shm_switch_partial_jpeg_and_oserror(monkeypatch, tmp_path):
    monkeypatch.setattr(video_stream, "FRAME_ROOT", tmp_path)
    monkeypatch.setattr(video_stream, "SHM_DIR", tmp_path)

    app = FastAPI()
    app.include_router(cameras.router)

    seq_counter = {"n": 0}
    valid_jpeg = b"\xff\xd8\xff\xe0VALID_JPEG_DATA\xff\xd9"

    def fake_write_switch():
        switched_dir = tmp_path / "9999"
        switched_dir.mkdir(parents=True, exist_ok=True)
        video_stream.SHM_DIR = switched_dir
        path = video_stream.get_shm_frame_path("cam-1")
        # First write a truncated/partial JPEG
        path.write_bytes(b"\xff\xd8PARTIAL_NO_EOI")
        path.with_suffix(".json").write_text(json.dumps({
            "usable": True,
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "is_replay": False,
            "written_at": time.time(),
            "sequence": "seq-1",
        }))

    real_read_bytes = Path.read_bytes
    read_calls = {"count": 0}

    def flaky_read_bytes(self):
        if self.name.startswith("pt_frame_") and self.suffix == ".jpg":
            read_calls["count"] += 1
            if read_calls["count"] == 1:
                # First attempt sees partial JPEG
                return real_read_bytes(self)
            if read_calls["count"] == 2:
                # Second attempt hits transient Windows lock, then file completes
                self.write_bytes(valid_jpeg)
                raise PermissionError("locked by writer")
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", flaky_read_bytes)

    with TestClient(app) as client:
        with client.websocket_connect("/api/cameras/cam-1/ws") as ws:
            fake_write_switch()
            payload = ws.receive_bytes()
            assert payload == valid_jpeg
            assert read_calls["count"] >= 3


def test_write_shm_frame_skips_gracefully_on_persistent_permission_error(monkeypatch, tmp_path):
    import cv2

    monkeypatch.setattr(video_stream, "SHM_DIR", tmp_path)
    monkeypatch.setattr(cv2, "imencode", lambda *args, **kwargs: (True, SimpleNamespace(tobytes=lambda: b"\xff\xd8jpeg\xff\xd9")))
    monkeypatch.setattr(Path, "write_bytes", lambda *args, **kwargs: (_ for _ in ()).throw(PermissionError("locked")))
    monkeypatch.setattr(worker.time, "sleep", lambda *_: None)

    packet = worker.SourceFrame(object(), datetime.now(timezone.utc), 1, False)
    # Should not raise
    worker.write_shm_frame("cam-lock", object(), packet)


def test_upload_replay_defaults_recording_time_to_now_when_omitted(monkeypatch, tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app.database import Base, get_db
    from app.models import CameraSourceModel

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    with factory() as db:
        db.add(CameraSourceModel(
            id="cam-upload",
            camera_code="TEST",
            title="Test",
            latitude=0,
            longitude=0,
            stream_url="https://example.test/live.m3u8",
            current_status="initializing",
        ))
        db.commit()

    app = FastAPI()
    app.include_router(cameras.router)

    def db_override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = db_override
    monkeypatch.setattr(cameras, "UPLOAD_DIR", str(tmp_path))

    with TestClient(app) as client:
        response = client.post(
            "/api/cameras/upload-replay",
            data={"camera_code": "TEST"},
            files={"video_file": ("clip.mp4", b"fixture-bytes", "video/mp4")},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "replay_not_live"
    assert body["recording_time"] is not None
    parsed = datetime.fromisoformat(body["recording_time"].replace("Z", "+00:00"))
    assert parsed.tzinfo is not None
    engine.dispose()


def test_detector_manager_warm_up_start_and_pause_lifecycle(monkeypatch):
    manager = DetectorManager()
    proc = _NoFinallyProcess()
    spawns = []

    monkeypatch.setattr("app.detector_manager.missing_detector_dependencies", lambda: [])
    monkeypatch.setattr("app.detector_manager.subprocess.Popen",
                        lambda *args, **kwargs: spawns.append(args) or proc)
    monkeypatch.setattr("app.detector_manager.frame_metadata", lambda camera_id: None)

    manager.warm_up("http://127.0.0.1:8001")
    assert len(spawns) == 1
    assert manager.is_running()
    assert manager.status("cam-1") == {"state": "idle", "camera_id": "cam-1"}

    started = manager.start("cam-1", "http://127.0.0.1:8001")
    assert started == {"state": "starting", "camera_id": "cam-1"}
    assert len(spawns) == 1

    paused = manager.pause()
    assert paused == {"state": "idle", "camera_id": None}
    assert manager.is_running()
    assert not proc.terminated

    manager.stop()
    assert proc.terminated


def test_purge_replays_resets_camera_to_live_even_when_unlink_is_locked(monkeypatch, tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app.database import Base, get_db
    from app.models import CameraSourceModel

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    replay_file = tmp_path / "locked_replay.mp4"
    replay_file.write_bytes(b"mp4-bytes")

    with factory() as db:
        db.add(CameraSourceModel(
            id="cam-purge",
            camera_code="TEST",
            title="Test",
            latitude=0,
            longitude=0,
            stream_url="/uploads/locked_replay.mp4",
            original_stream_url="https://example.test/live.m3u8",
            current_status="replay_not_live",
            recording_time=datetime(2020, 1, 1, tzinfo=timezone.utc),
            replay_run_id="run-123",
        ))
        db.commit()

    app = FastAPI()
    app.include_router(cameras.router)

    def db_override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = db_override
    monkeypatch.setattr(cameras, "UPLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(cameras.time, "sleep", lambda *_: None)

    original_unlink = Path.unlink

    def locked_unlink(self, *args, **kwargs):
        if self == replay_file:
            raise PermissionError("locked by browser")
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", locked_unlink)

    with TestClient(app) as client:
        response = client.post("/api/cameras/purge-replays")
        status_res = client.get("/api/cameras/cam-purge/status")

    assert response.status_code == 200
    body = response.json()
    assert body["cameras_reset"] == 1
    assert body["failed_camera_ids"] == ["cam-purge"]
    assert status_res.status_code == 200
    status_body = status_res.json()
    assert status_body["is_replay"] is False
    assert status_body["stream_url"] == "https://example.test/live.m3u8"
    engine.dispose()


def test_unified_alert_triggers_immediately_for_both_live_and_replay(monkeypatch):
    from datetime import timedelta
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app.database import Base, get_db
    from app.models import CameraSourceModel
    from app.routers import alerts, measurements

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    rec_start = datetime(2020, 1, 1, tzinfo=timezone.utc)
    with factory() as db:
        db.add_all([
            CameraSourceModel(
                id="cam-live", camera_code="LIVE1", title="Live", latitude=0, longitude=0,
                stream_url="https://example.test/live.m3u8", current_status="initializing",
            ),
            CameraSourceModel(
                id="cam-replay", camera_code="REP1", title="Replay", latitude=0, longitude=0,
                stream_url="/uploads/clip.mp4", current_status="replay_not_live",
                recording_time=rec_start, replay_run_id="run-1",
            ),
        ])
        db.commit()

    app = FastAPI()
    app.include_router(alerts.router)
    app.include_router(measurements.router)

    def db_override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = db_override
    monkeypatch.setattr(measurements, "evaluate_threshold_crossing", alerts.evaluate_threshold_crossing)

    with TestClient(app) as client:
        with client.websocket_connect("/api/alerts/session") as ws:
            sid = ws.receive_json()["session_id"]
            assert client.post("/api/alerts/rules", json={"camera_id": "cam-live", "session_id": sid, "threshold_vpm": 25}).status_code == 201
            assert client.post("/api/alerts/rules", json={"camera_id": "cam-replay", "session_id": sid, "threshold_vpm": 25}).status_code == 201

            now = datetime.now(timezone.utc)
            # Live: first observation >= 25 triggers immediately, sustained does not spam, drop+rise re-triggers
            assert client.post("/api/measurements", json={"camera_id": "cam-live", "timestamp": (now - timedelta(seconds=20)).isoformat(), "vehicle_count": 30, "flow_per_minute": 30}).json()["alert_triggered"] is True
            assert client.post("/api/measurements", json={"camera_id": "cam-live", "timestamp": (now - timedelta(seconds=15)).isoformat(), "vehicle_count": 35, "flow_per_minute": 35}).json()["alert_triggered"] is False
            assert client.post("/api/measurements", json={"camera_id": "cam-live", "timestamp": (now - timedelta(seconds=10)).isoformat(), "vehicle_count": 10, "flow_per_minute": 10}).json()["alert_triggered"] is False
            assert client.post("/api/measurements", json={"camera_id": "cam-live", "timestamp": (now - timedelta(seconds=5)).isoformat(), "vehicle_count": 25, "flow_per_minute": 25}).json()["alert_triggered"] is True
            assert len(client.get("/api/alerts/events", params={"camera_id": "cam-live", "session_id": sid}).json()) == 2

            # Replay: identical behavior!
            assert client.post("/api/measurements", json={"camera_id": "cam-replay", "timestamp": (rec_start + timedelta(seconds=60)).isoformat(), "vehicle_count": 30, "flow_per_minute": 30, "is_replay": True, "replay_run_id": "run-1"}).json()["alert_triggered"] is True
            assert client.post("/api/measurements", json={"camera_id": "cam-replay", "timestamp": (rec_start + timedelta(seconds=120)).isoformat(), "vehicle_count": 40, "flow_per_minute": 40, "is_replay": True, "replay_run_id": "run-1"}).json()["alert_triggered"] is False
            assert client.post("/api/measurements", json={"camera_id": "cam-replay", "timestamp": (rec_start + timedelta(seconds=180)).isoformat(), "vehicle_count": 10, "flow_per_minute": 10, "is_replay": True, "replay_run_id": "run-1"}).json()["alert_triggered"] is False
            assert client.post("/api/measurements", json={"camera_id": "cam-replay", "timestamp": (rec_start + timedelta(seconds=240)).isoformat(), "vehicle_count": 25, "flow_per_minute": 25, "is_replay": True, "replay_run_id": "run-1"}).json()["alert_triggered"] is True
            assert len(client.get("/api/alerts/events", params={"camera_id": "cam-replay", "session_id": sid}).json()) == 2

    engine.dispose()
