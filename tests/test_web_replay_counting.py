"""Browser upload lifecycle and real MP4 replay clock integration."""
import itertools
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import requests

import run_detector_worker as worker
from app.detector_manager import DetectorManager
from app.models import AlertEventModel, CameraSourceModel, TrafficMeasurementModel
from app.routers import alerts, cameras, detection, measurements
from test_data_time_gate import api
from test_data_validity import attach_cameras
from test_detection_lifecycle import FakeProcess


def configured_camera(sessions):
    with sessions() as db:
        camera = db.get(CameraSourceModel, "test")
        camera.camera_code = "TEST"
        camera.stream_url = "https://example.test/live.m3u8"
        db.commit()


def managed_process(monkeypatch):
    manager = DetectorManager()
    process = FakeProcess()
    monkeypatch.setattr("app.detector_manager.subprocess.Popen", lambda *a, **kw: process)
    monkeypatch.setattr(cameras, "detector_manager", manager, raising=False)
    manager.start("test", "http://testserver")
    return manager, process


def test_upload_stops_the_old_managed_worker_before_replacing_camera_source(api, monkeypatch, tmp_path):
    client, sessions, _ = attach_cameras(api, monkeypatch, tmp_path)
    configured_camera(sessions)
    manager, process = managed_process(monkeypatch)
    try:
        response = client.post("/api/cameras/upload-replay", data={
            "camera_code": "TEST", "recording_time": "2020-01-01T00:00:00Z",
        }, files={"video_file": ("clip.mp4", b"isolated upload fixture")})
        assert response.status_code == 200
        assert manager.active_camera_id() is None
        assert manager.status()["state"] == "idle"
        with sessions() as db:
            camera = db.get(CameraSourceModel, "test")
            assert camera.current_status == "replay_not_live"
            assert camera.original_stream_url == "https://example.test/live.m3u8"
    finally:
        manager.stop()


def test_purge_stops_worker_before_unlinking_its_open_recording(api, monkeypatch, tmp_path):
    client, sessions, _ = attach_cameras(api, monkeypatch, tmp_path)
    configured_camera(sessions)
    response = client.post("/api/cameras/upload-replay", data={
        "camera_code": "TEST", "recording_time": "2020-01-01T00:00:00Z",
    }, files={"video_file": ("clip.mp4", b"isolated upload fixture")})
    clip = tmp_path / Path(response.json()["stream_url"]).name
    manager, process = managed_process(monkeypatch)
    original_unlink = Path.unlink

    def unlink_after_stop(path, *args, **kwargs):
        if path == clip:
            assert process.terminated, "Windows cannot delete an MP4 still held by the worker"
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink_after_stop)
    try:
        response = client.post("/api/cameras/purge-replays")
        assert response.status_code == 200
        assert response.json()["deleted_files"] == 1
        assert not clip.exists()
        with sessions() as db:
            camera = db.get(CameraSourceModel, "test")
            assert camera.stream_url == "https://example.test/live.m3u8"
            assert camera.recording_time is None
    finally:
        manager.stop()


def test_local_mp4_fallback_clock_yields_full_source_time_window_without_live_side_effects(api, monkeypatch, tmp_path):
    client, sessions, _ = attach_cameras(api, monkeypatch, tmp_path)
    monkeypatch.setattr(measurements, "evaluate_threshold_crossing", alerts.evaluate_threshold_crossing)
    configured_camera(sessions)
    video = tmp_path / "source.mp4"
    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"mp4v"), 1, (64, 48))
    assert writer.isOpened()
    for value in range(61):
        writer.write(np.full((48, 64, 3), value, np.uint8))
    writer.release()
    response = client.post("/api/cameras/upload-replay", data={
        "camera_code": "TEST", "recording_time": "2020-01-01T00:00:00Z",
    }, files={"video_file": ("source.mp4", video.read_bytes())})
    assert response.status_code == 200
    uploaded = tmp_path / Path(response.json()["stream_url"]).name
    original_capture = cv2.VideoCapture

    # Some local MP4 decoders return zero for every POS_MSEC value. Exercise the
    # real decoder and known frame rate while reproducing that metadata failure.
    class MissingPosition:
        def __init__(self, source):
            self.capture = original_capture(source)

        def isOpened(self):
            return self.capture.isOpened()

        def read(self):
            return self.capture.read()

        def get(self, key):
            return 0 if key == cv2.CAP_PROP_POS_MSEC else self.capture.get(key)

        def release(self):
            self.capture.release()

    monkeypatch.setattr(cv2, "VideoCapture", MissingPosition)
    monkeypatch.setattr(worker, "time", SimpleNamespace(monotonic=lambda: 1000, sleep=lambda _: None))
    reader = worker.MonotonicPacedReader(str(uploaded), True, is_replay=True,
                                         recording_time="2020-01-01T00:00:00Z", receipt_time=True)
    reader.thread.join(timeout=10)
    assert not reader.thread.is_alive()
    assert reader.ended
    packets = []
    while not reader.frame_queue.empty():
        packets.append(reader.frame_queue.get_nowait())
    assert len(packets) == 61
    assert all(p.reason is None and p.timestamp_basis == "source_observation" for p in packets)
    assert packets[0].observed_at == datetime(2020, 1, 1, tzinfo=timezone.utc)
    assert packets[-1].observed_at == datetime(2020, 1, 1, 0, 1, tzinfo=timezone.utc)

    monkeypatch.setattr(worker, "write_shm_frame", lambda *args: None)
    detector = SimpleNamespace(process_frame=lambda image: (image, 1, SimpleNamespace(tracker_id=[7])),
                               reset=lambda: None)
    processor = worker.ObservationProcessor("test", detector, client, "source_observation")
    for packet in packets:
        processor.process(packet)
    status = client.get("/api/cameras/test/status").json()
    assert status["vehicle_count"] == 1
    assert status["timestamp_basis"] == "source_observation"
    assert status["is_replay"] and status["status"] == "replay_not_live"
    with sessions() as db:
        measurement = db.query(TrafficMeasurementModel).one()
        assert measurement.is_replay and measurement.validity == "valid"
        assert measurement.timestamp == datetime(2020, 1, 1, 0, 1)
        assert db.get(CameraSourceModel, "test").last_measurement_time is None
        assert db.query(AlertEventModel).count() == 0


def test_clean_replay_worker_exit_is_completed_not_failed(monkeypatch):
    manager = DetectorManager()
    process = FakeProcess()
    monkeypatch.setattr("app.detector_manager.subprocess.Popen", lambda *a, **kw: process)
    manager.start("test", "http://testserver")
    process.returncode = 0
    try:
        assert manager.status() == {"state": "completed", "camera_id": "test", "exit_code": 0}
    finally:
        manager.stop()


def test_dashboard_worker_drains_replay_then_keeps_last_full_window_at_eof(api, monkeypatch, tmp_path):
    client, sessions, _ = attach_cameras(api, monkeypatch, tmp_path)
    monkeypatch.setattr(measurements, "evaluate_threshold_crossing", alerts.evaluate_threshold_crossing)
    configured_camera(sessions)
    upload = client.post("/api/cameras/upload-replay", data={
        "camera_code": "TEST", "recording_time": "2020-01-01T00:00:00Z",
    }, files={"video_file": ("source.mp4", b"isolated media fixture")})
    assert upload.status_code == 200
    sent = []

    class Session:
        def get(self, *args, **kwargs):
            return client.get(*args, **kwargs)

        def post(self, url, **kwargs):
            response = client.post(url, **kwargs)
            sent.append((kwargs["json"], response.status_code))
            result = requests.Response()
            result.status_code = response.status_code
            return result

        def close(self):
            pass

    start = datetime(2020, 1, 1, tzinfo=timezone.utc)

    class BufferedReplay:
        is_replay = True
        ended = True
        stopped = False
        sequence = 0

        def get_paced_frame(self):
            self.sequence += 1
            if self.sequence <= 61:
                return worker.SourceFrame(object(), start + timedelta(seconds=self.sequence - 1),
                                          self.sequence, True)
            assert self.sequence == 62, "Worker did not finish after draining the replay at EOF"
            return None

        def stop(self):
            self.stopped = True

    reader = BufferedReplay()

    def source_reader(source, local, replay, recording, adapter, hls_pdt=False, receipt_time=False):
        assert replay and not receipt_time
        return reader

    monkeypatch.setattr(requests, "Session", Session)
    monkeypatch.setattr(sys, "argv", ["worker", "--receipt-time"])
    monkeypatch.setattr(worker, "get_default_camera", lambda _: {"id": "test"})
    monkeypatch.setattr(worker, "get_active_focus_camera_id", lambda _: "test")
    monkeypatch.setattr(worker, "create_source_reader", source_reader)
    monkeypatch.setattr(worker, "VehicleDetector", lambda: SimpleNamespace(
        process_frame=lambda image: (image, 1, SimpleNamespace(tracker_id=[7])), reset=lambda: None))
    monkeypatch.setattr(worker, "write_shm_frame", lambda *args: None)
    ticks = itertools.count(0, 3)
    monkeypatch.setattr(worker, "time", SimpleNamespace(monotonic=lambda: next(ticks), sleep=lambda _: None))
    worker.main()
    assert reader.stopped
    assert len(sent) == 1 and sent[0][1] == 201
    assert sent[0][0]["timestamp_basis"] == "source_observation"
    assert sent[0][0]["timestamp"] == "2020-01-01T00:01:00+00:00"
    status = client.get("/api/cameras/test/status").json()
    assert status["is_replay"] and status["vehicle_count"] == 1
    assert status["last_valid_time"] is None
    with sessions() as db:
        assert db.query(AlertEventModel).count() == 0


def test_new_upload_and_restarted_replay_have_isolated_counts_and_preserve_history(api, monkeypatch, tmp_path):
    client, sessions, _ = attach_cameras(api, monkeypatch, tmp_path)
    configured_camera(sessions)

    def upload(day):
        response = client.post("/api/cameras/upload-replay", data={
            "camera_code": "TEST", "recording_time": f"2020-01-{day:02}T00:00:00Z",
        }, files={"video_file": ("source.mp4", b"isolated media fixture")})
        assert response.status_code == 200
        return response.json()

    def report(day, count, run_id):
        return client.post("/api/measurements", json={
            "camera_id": "test", "timestamp": f"2020-01-{day:02}T00:01:00Z",
            "vehicle_count": count, "flow_per_minute": count, "is_replay": True,
            "timestamp_basis": "source_observation", "replay_run_id": run_id,
        })

    first = upload(2)
    assert report(2, 23, first.get("replay_run_id")).status_code == 201
    second = upload(1)
    pending = client.get("/api/cameras/test/status").json()
    assert pending["vehicle_count"] is None, "New uploads must not display the previous recording's count"
    assert pending["measurement_time"] is None
    assert second["replay_run_id"] != first["replay_run_id"]
    assert report(2, 99, first["replay_run_id"]).status_code == 409
    assert report(1, 4, second["replay_run_id"]).status_code == 201
    assert report(1, 4, second["replay_run_id"]).status_code == 409

    client.app.include_router(detection.router)
    monkeypatch.setattr(detection, "missing_detector_dependencies", lambda: [])
    monkeypatch.setattr(detection.detector_manager, "status",
                        lambda *args: {"state": "completed", "camera_id": "test"})
    monkeypatch.setattr(detection.detector_manager, "start",
                        lambda camera_id, api_base_url: {"state": "starting", "camera_id": camera_id})
    assert client.post("/api/detection/start", json={"camera_id": "test"}).status_code == 200
    restarted = client.get("/api/cameras/test/status").json()
    assert restarted["vehicle_count"] is None
    assert restarted["replay_run_id"] != second["replay_run_id"]
    assert report(1, 5, restarted["replay_run_id"]).status_code == 201
    with sessions() as db:
        rows = db.query(TrafficMeasurementModel).order_by(TrafficMeasurementModel.id).all()
        assert [row.vehicle_count for row in rows] == [23, 4, 5]
        assert all(row.is_replay and row.timestamp_basis == "source_observation" for row in rows)
        assert db.get(CameraSourceModel, "test").last_measurement_time is None


def test_unopenable_replay_ends_instead_of_reconnecting_forever(monkeypatch):
    import queue
    reader = worker.MonotonicPacedReader.__new__(worker.MonotonicPacedReader)
    reader.stream_url = "broken.mp4"
    reader.is_local_file = reader.is_replay = reader.running = True
    reader.ended = False
    reader.failure_reason = None
    reader.frame_queue = queue.Queue()
    opens = []

    class Unopenable:
        def __init__(self, source):
            opens.append(source)

        def isOpened(self):
            return False

        def get(self, key):
            return 0

        def release(self):
            pass

    def stop_legacy_retry(_):
        if len(opens) >= 3:
            reader.running = False

    monkeypatch.setattr(cv2, "VideoCapture", Unopenable)
    monkeypatch.setattr(worker, "time", SimpleNamespace(monotonic=lambda: 0, sleep=stop_legacy_retry))
    reader._capture_thread()
    assert reader.ended and reader.failure_reason == "replay_open_failed"
    assert len(opens) == 1


def test_camera_selected_at_replay_eof_still_starts_live_counting(api, monkeypatch, tmp_path):
    client, sessions, _ = attach_cameras(api, monkeypatch, tmp_path)
    configured_camera(sessions)
    with sessions() as db:
        db.add(CameraSourceModel(id="live", title="Live", latitude=0, longitude=0,
                                 stream_url="https://example.test/live.m3u8", current_status="initializing"))
        db.commit()
    upload = client.post("/api/cameras/upload-replay", data={
        "camera_code": "TEST", "recording_time": "2020-01-01T00:00:00Z",
    }, files={"video_file": ("source.mp4", b"isolated media fixture")})
    assert upload.status_code == 200
    focus = {"id": "test"}

    class Replay:
        is_replay = ended = True
        stopped = False

        def get_paced_frame(self):
            focus["id"] = "live"
            return None

        def stop(self):
            self.stopped = True

    started = datetime.now(timezone.utc) - timedelta(seconds=25)

    class Live:
        is_replay = ended = False
        stopped = False
        frame_queue = SimpleNamespace(qsize=lambda: 25)
        sequence = 0

        def get_paced_frame(self):
            self.sequence += 1
            if self.sequence > 18:
                raise KeyboardInterrupt
            return worker.SourceFrame(object(), started + timedelta(seconds=self.sequence - 1),
                                      self.sequence, False, timestamp_basis="system_received")

        def stop(self):
            self.stopped = True

    opened = []
    replay_reader, live_reader = Replay(), Live()

    def source_reader(source, local, replay, recording, adapter, hls_pdt=False, receipt_time=False):
        opened.append((replay, receipt_time))
        return replay_reader if replay else live_reader

    monkeypatch.setattr(requests, "Session", lambda: SimpleNamespace(
        get=client.get, post=client.post, close=lambda: None))
    monkeypatch.setattr(sys, "argv", ["worker", "--receipt-time"])
    monkeypatch.setattr(worker, "get_default_camera", lambda _: {"id": "test"})
    monkeypatch.setattr(worker, "get_active_focus_camera_id", lambda _: focus["id"])
    monkeypatch.setattr(worker, "create_source_reader", source_reader)
    monkeypatch.setattr(worker, "VehicleDetector", lambda: SimpleNamespace(
        process_frame=lambda image: (image, 1, SimpleNamespace(tracker_id=[7])), reset=lambda: None))
    monkeypatch.setattr(worker, "write_shm_frame", lambda *args: None)
    ticks = itertools.count(0, 3)
    monkeypatch.setattr(worker, "time", SimpleNamespace(monotonic=lambda: next(ticks), sleep=lambda _: None))
    worker.main()
    assert opened == [(True, False), (False, True)]
    assert replay_reader.stopped and live_reader.stopped
    with sessions() as db:
        live = db.query(TrafficMeasurementModel).filter_by(camera_id="live", validity="valid").one()
        assert live.timestamp_basis == "system_received" and not live.is_replay


def test_live_start_during_final_replay_post_gets_its_own_worker(api, monkeypatch, tmp_path):
    client, sessions, _ = attach_cameras(api, monkeypatch, tmp_path)
    configured_camera(sessions)
    with sessions() as db:
        db.add(CameraSourceModel(id="live", title="Live", latitude=0, longitude=0,
                                 stream_url="https://example.test/live.m3u8", current_status="initializing"))
        db.commit()
    assert client.post("/api/cameras/upload-replay", data={
        "camera_code": "TEST", "recording_time": "2020-01-01T00:00:00Z",
    }, files={"video_file": ("short.mp4", b"isolated media fixture")}).status_code == 200
    client.app.include_router(detection.router)
    manager = DetectorManager()
    processes = []

    def popen(*args, **kwargs):
        process = FakeProcess()
        processes.append(process)
        return process

    monkeypatch.setattr("app.detector_manager.subprocess.Popen", popen)
    monkeypatch.setattr("app.detector_manager.frame_metadata", lambda _: None)
    monkeypatch.setattr(detection, "detector_manager", manager)
    monkeypatch.setattr(detection, "missing_detector_dependencies", lambda: [])
    manager.start("test", "http://testserver")

    def final_post(url, **kwargs):
        result = client.post(url, **kwargs)
        assert result.status_code == 201
        response = client.post("/api/detection/start", json={"camera_id": "live"})
        assert response.status_code == 200
        return result

    processor = worker.ObservationProcessor("test", SimpleNamespace(reset=lambda: None),
                                           SimpleNamespace(post=final_post))
    try:
        processor.invalid("replay_ended", True)
        processes[0].returncode = 0  # The old replay exits after its final POST.
        assert len(processes) == 2 and processes[0].terminated
        assert manager.status("live")["state"] == "starting"
    finally:
        manager.stop()
