import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app import health_monitor
from app.database import Base, get_db
from app.detector import DirectVehicleTracker, InferenceUnavailable, VehicleDetector
from app.models import CameraSourceModel, TrafficMeasurementModel
from app.routers import alerts, detection, measurements


@pytest.fixture
def test_app(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    with factory() as db:
        db.add_all([
            CameraSourceModel(
                id="test", camera_code="TEST", title="Test Cam", latitude=0, longitude=0,
                stream_url="https://example.test/live.m3u8", current_status="initializing",
                calibration_t1=20, calibration_t2=45, calibration_note="Calibrated fixture",
            ),
            CameraSourceModel(
                id="replay-cam", camera_code="REP", title="Replay Cam", latitude=0, longitude=0,
                stream_url="/uploads/clip.mp4", current_status="replay_not_live",
                recording_time=datetime(2020, 1, 1, tzinfo=timezone.utc),
            ),
        ])
        db.commit()

    app = FastAPI()
    app.include_router(measurements.router)
    app.include_router(alerts.router)
    app.include_router(detection.router)

    def db_override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = db_override
    with TestClient(app) as client:
        yield client, factory
    engine.dispose()


def test_health_monitor_all_source_state_branches_and_loop(monkeypatch):
    now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    assert health_monitor.source_state(
        SimpleNamespace(current_status="live", stream_url="/uploads/x.mp4", last_measurement_time=now), now
    ) == "replay_not_live"
    assert health_monitor.source_state(
        SimpleNamespace(current_status="initializing", stream_url=None, last_measurement_time=None), now
    ) == "initializing"
    assert health_monitor.source_state(
        SimpleNamespace(current_status="live", stream_url=None, last_measurement_time=None), now
    ) == "offline"
    assert health_monitor.source_state(
        SimpleNamespace(current_status="recovering", stream_url=None, last_measurement_time=None), now
    ) == "recovering"
    assert health_monitor.source_state(
        SimpleNamespace(current_status="live", stream_url=None, last_measurement_time=now + timedelta(seconds=5)), now
    ) == "offline"
    assert health_monitor.source_state(
        SimpleNamespace(current_status="live", stream_url=None, last_measurement_time=now - timedelta(seconds=181)), now
    ) == "offline"
    assert health_monitor.source_state(
        SimpleNamespace(current_status="live", stream_url=None, last_measurement_time=now - timedelta(seconds=61)), now
    ) == "stale"
    assert health_monitor.source_state(
        SimpleNamespace(current_status="live", stream_url=None, last_measurement_time=now - timedelta(seconds=10)), now
    ) == "live"

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    with factory() as db:
        db.add(CameraSourceModel(
            id="c1", title="C1", latitude=0, longitude=0, current_status="live",
            last_measurement_time=datetime.now(timezone.utc) - timedelta(seconds=90),
        ))
        db.commit()

    calls = {"sleep": 0, "session": 0}

    async def fake_sleep(_):
        calls["sleep"] += 1
        if calls["sleep"] >= 3:
            raise asyncio.CancelledError()

    def fake_session_local():
        calls["session"] += 1
        if calls["session"] == 2:
            raise RuntimeError("transient db error")
        return factory()

    monkeypatch.setattr(health_monitor.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(health_monitor, "SessionLocal", fake_session_local)
    asyncio.run(health_monitor.start_staleness_monitor(poll_interval=0))
    with factory() as db:
        assert db.get(CameraSourceModel, "c1").current_status == "stale"
    engine.dispose()


def test_measurements_defensive_branches_and_history_filters(test_app):
    client, factory = test_app
    now = datetime.now(timezone.utc)

    assert client.post("/api/measurements", json={
        "camera_id": "unknown", "timestamp": now.isoformat(), "vehicle_count": 5, "flow_per_minute": 5,
    }).status_code == 404

    assert client.post("/api/measurements", json={
        "camera_id": "test", "timestamp": now.isoformat(), "vehicle_count": 5, "flow_per_minute": 5,
        "timestamp_basis": "invalid_basis",
    }).status_code == 422

    assert client.post("/api/measurements", json={
        "camera_id": "replay-cam", "timestamp": "2020-01-01T00:01:00Z", "vehicle_count": 5,
        "flow_per_minute": 5, "is_replay": True, "timestamp_basis": "system_received",
    }).status_code == 422

    assert client.post("/api/measurements", json={
        "camera_id": "replay-cam", "timestamp": "2019-12-31T23:59:00Z", "vehicle_count": 5,
        "flow_per_minute": 5, "is_replay": True, "source_status": "replay_not_live",
    }).status_code == 422

    with factory() as db:
        db.get(CameraSourceModel, "replay-cam").recording_time = None
        db.commit()
    assert client.post("/api/measurements", json={
        "camera_id": "replay-cam", "timestamp": "2020-01-01T00:01:00Z", "vehicle_count": 5,
        "flow_per_minute": 5, "is_replay": True, "source_status": "replay_not_live",
    }).status_code == 422

    assert client.post("/api/measurements", json={
        "camera_id": "test", "timestamp": now.isoformat(), "vehicle_count": 5, "flow_per_minute": 5,
        "source_status": "stale",
    }).status_code == 422

    assert client.post("/api/measurements", json={
        "camera_id": "test", "timestamp": None, "vehicle_count": 0, "flow_per_minute": 0,
        "validity": "invalid", "no_measurement_reason": "   ",
    }).status_code == 422

    assert client.post("/api/measurements", json={
        "camera_id": "test", "timestamp": now.isoformat(), "vehicle_count": 12, "flow_per_minute": 12,
    }).status_code == 201

    empty_hist = client.get("/api/history", params={
        "camera_id": "test",
        "start_time": (now + timedelta(hours=1)).isoformat(),
        "end_time": (now + timedelta(hours=2)).isoformat(),
    })
    assert empty_hist.status_code == 200 and not empty_hist.json()["has_data"]

    found_hist = client.get("/api/history", params={
        "camera_id": "test",
        "start_time": (now - timedelta(minutes=5)).isoformat(),
        "end_time": (now + timedelta(minutes=5)).isoformat(),
    })
    assert found_hist.status_code == 200 and len(found_hist.json()["records"]) == 1


def test_alerts_defensive_branches_and_active_rule_lookup(test_app):
    client, factory = test_app
    with client.websocket_connect("/api/alerts/session") as ws:
        session_id = ws.receive_json()["session_id"]
        assert client.post("/api/alerts/rules", json={
            "camera_id": "missing-cam", "session_id": session_id, "threshold_vpm": 10,
        }).status_code == 404
        assert client.post("/api/alerts/rules", json={
            "camera_id": "test", "session_id": session_id, "threshold_vpm": 15,
        }).status_code == 201
        active = client.get("/api/alerts/rules", params={"camera_id": "test", "session_id": session_id})
        assert active.status_code == 200 and active.json()["threshold_vpm"] == 15

        with factory() as db:
            m = TrafficMeasurementModel(
                camera_id="test", timestamp=datetime.now(timezone.utc), vehicle_count=20,
                flow_per_minute=20, traffic_level="normal", source_status="live",
                is_replay=False, window_seconds=60, validity="valid", timestamp_basis="other",
            )
            db.add(m)
            db.commit()
            assert alerts.evaluate_threshold_crossing(
                db, "test", 20, "live", False, measurement_id=m.id, measurement_time=None, validity="valid"
            ) is None

        ws.send_text("unexpected-message")
        assert ws.receive()["code"] == 1008


def test_detection_router_status_stop_and_switch(test_app, monkeypatch):
    client, _ = test_app
    assert client.post("/api/detection/start", json={"camera_id": "unknown"}).status_code == 404

    stopped = []
    monkeypatch.setattr(detection, "missing_detector_dependencies", lambda: [])
    monkeypatch.setattr(detection, "set_active_focus", lambda *_: None)
    monkeypatch.setattr(detection.detector_manager, "active_camera_id", lambda: "replay-cam")
    monkeypatch.setattr(detection.detector_manager, "stop", lambda: stopped.append(True))
    monkeypatch.setattr(detection.detector_manager, "start", lambda cid, url: {"state": "starting", "camera_id": cid})
    monkeypatch.setattr(detection.detector_manager, "status", lambda cid: {"state": "running", "camera_id": cid})
    monkeypatch.setattr(detection.detector_manager, "pause", lambda: {"state": "idle", "camera_id": None})

    assert client.post("/api/detection/start", json={"camera_id": "test"}).status_code == 200
    assert stopped == [True]
    assert client.get("/api/detection/status", params={"camera_id": "test"}).json()["state"] == "running"
    assert client.post("/api/detection/stop").json()["state"] == "idle"


class FakeDetections:
    def __init__(self, xyxy, confidence, class_id):
        self.xyxy = xyxy
        self.confidence = confidence
        self.class_id = class_id
        self.tracker_id = None

    def __len__(self):
        return len(self.xyxy)


def test_detector_validation_and_process_frame(monkeypatch):
    with pytest.raises(ValueError, match="min_hits"):
        DirectVehicleTracker(min_hits=0)

    monkeypatch.setattr(VehicleDetector, "_load_rfdetr", lambda self: None)
    det = VehicleDetector(device="cpu")
    with pytest.raises(InferenceUnavailable, match="invalid_frame"):
        det.process_frame(None)

    fake_detections = FakeDetections(
        xyxy=np.array([[10.0, 10.0, 70.0, 70.0]], dtype=np.float32),
        confidence=np.array([0.9], dtype=np.float32),
        class_id=np.array([3], dtype=int),
    )
    monkeypatch.setattr("app.detector.predict_vehicles", lambda *a, **kw: fake_detections)
    det.tracker = DirectVehicleTracker(min_hits=1)
    frame = np.zeros((100, 100, 3), dtype=np.uint8)
    annotated, count, tracked = det.process_frame(frame)
    assert count == 1
    assert annotated.shape == (100, 100, 3)
    assert tracked.tracker_id.tolist() == [1]
    det.reset()
    assert det.tracker.tracks == {}
