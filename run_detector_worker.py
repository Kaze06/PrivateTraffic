#!/usr/bin/env python3
"""Live vehicle windows with source-observation or explicit receipt time.

By default, --timestamp-adapter module:function supplies a timezone-aware source
time for (stream_url, frame_index, media_position_ms). --receipt-time instead
uses the local UTC time when each frame is read. Replay uses recording_time plus
the original media position.
"""
import sys
import os
import time
import argparse
import importlib
import threading
import queue
import json
import logging
import math
from dataclasses import dataclass
from pathlib import Path
from datetime import datetime, timezone, timedelta

os.environ.setdefault("OPENCV_LOG_LEVEL", "SILENT")
os.environ.setdefault("OPENCV_FFMPEG_LOGLEVEL", "-8")
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", (
    "reconnect;1|"
    "reconnect_at_eof;1|"
    "reconnect_streamed;1|"
    "reconnect_delay_max;3|"
    "rw_timeout;10000000|"
    "stimeout;10000000|"
    "http_persistent;1|"
    "user_agent;Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
))

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR / "backend"))
from app.detector import VehicleDetector, InferenceUnavailable
from app.video_stream import get_shm_frame_path, clear_frame
from app.health_monitor import MAX_SOURCE_GAP_SECONDS

logger = logging.getLogger("RFDETR-Worker")
API_BASE_URL = os.getenv("API_BASE_URL", "http://127.0.0.1:8000")
NATIVE_WIDTH = 720
NATIVE_HEIGHT = 480
TARGET_FPS = 30.0
FRAME_INTERVAL = 1.0 / TARGET_FPS


def parse_source_time(value):
    result = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(result, datetime) or result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("Source time must include a timezone")
    return result.astimezone(timezone.utc)


@dataclass
class SourceFrame:
    image: object
    observed_at: object
    sequence: object
    is_replay: bool
    reason: str = None
    timestamp_basis: str = "source_observation"


class MonotonicPacedReader:
    def __init__(self, stream_url, is_local_file=False, *, is_replay=False,
                 recording_time=None, timestamp_adapter=None, receipt_time=False,
                 live_sample_fps=None):
        self.stream_url = stream_url
        self.is_local_file = is_local_file
        self.is_replay = is_replay or is_local_file
        self.recording_time = parse_source_time(recording_time) if recording_time else None
        self.timestamp_adapter = timestamp_adapter
        self.receipt_time = receipt_time and not self.is_replay
        self.target_fps = 15.0 if not self.is_replay else TARGET_FPS
        self.running = True
        self.ended = False
        self.failure_reason = None
        self.live_sample_fps = float(live_sample_fps if live_sample_fps is not None
                                     else os.getenv("LIVE_SAMPLE_FPS", "8")) if self.receipt_time else 5.0
        if not math.isfinite(self.live_sample_fps) or not 0 < self.live_sample_fps <= 30:
            raise ValueError("LIVE_SAMPLE_FPS must be between 0 (exclusive) and 30")
        self.frame_queue = queue.Queue(maxsize=8 if self.receipt_time else 180)
        self.thread = threading.Thread(target=self._capture_thread, daemon=True)
        self.thread.start()

    def _capture_thread(self):
        import cv2
        cap = cv2.VideoCapture(self.stream_url)
        if not self.is_replay:
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 4)
            raw_fps = cap.get(cv2.CAP_PROP_FPS)
            if math.isfinite(raw_fps) and raw_fps > 0:
                self.target_fps = min(30.0, max(5.0, float(raw_fps)))
        sequence = 0
        fail_count = 0
        pace_start = time.monotonic()
        previous_position = None
        last_receipt_time = None
        last_paced_at = None
        last_sample_at = None
        fps = cap.get(cv2.CAP_PROP_FPS) if self.is_local_file else 0
        try:
            while self.running:
                if not cap.isOpened() or fail_count >= 10:
                    if self.is_replay:
                        self.failure_reason = "replay_open_failed"
                        self.ended = True
                        break
                    cap.release()
                    time.sleep(0.5)
                    if not self.running:
                        break
                    cap = cv2.VideoCapture(self.stream_url)
                    if not self.is_replay:
                        cap.set(cv2.CAP_PROP_BUFFERSIZE, 4)
                        raw_fps = cap.get(cv2.CAP_PROP_FPS)
                        if math.isfinite(raw_fps) and raw_fps > 0:
                            self.target_fps = min(30.0, max(5.0, float(raw_fps)))
                    fail_count = 0
                    continue
                try:
                    ret, frame = cap.read()
                except Exception:
                    ret, frame = False, None
                if not ret or frame is None:
                    if self.is_replay:
                        if sequence == 0:
                            self.failure_reason = "replay_decode_failed"
                        self.ended = True
                        break
                    fail_count += 1
                    time.sleep(0.04)
                    continue
                fail_count = 0
                h, w = frame.shape[:2]
                if (w, h) != (NATIVE_WIDTH, NATIVE_HEIGHT):
                    frame = cv2.resize(frame, (NATIVE_WIDTH, NATIVE_HEIGHT), interpolation=cv2.INTER_LINEAR)
                sequence += 1
                position = cap.get(cv2.CAP_PROP_POS_MSEC)
                if self.is_local_file and math.isfinite(fps) and fps > 0 and (
                    not math.isfinite(position) or position < 0
                    or (previous_position is not None and position <= previous_position)
                ):
                    # Local decoders can omit POS_MSEC even while frame indices advance.
                    position = (sequence - 1) * 1000 / fps
                observed = None
                reason = None
                try:
                    if self.is_replay:
                        if self.recording_time is None:
                            reason = "replay_recording_time_unavailable"
                        elif not math.isfinite(position) or position < 0 or (previous_position is not None and position <= previous_position):
                            reason = "replay_media_timestamp_not_increasing"
                        else:
                            observed = self.recording_time + timedelta(milliseconds=position)
                        previous_position = position
                        delay = pace_start + position / 1000 - time.monotonic()
                        if 0 < delay < 5:
                            time.sleep(delay)
                    elif self.receipt_time:
                        # Never catch up in a burst after network or inference stalls.
                        if last_paced_at is not None:
                            delay = last_paced_at + 1.0 / self.target_fps - time.monotonic()
                            if delay > 0:
                                time.sleep(delay)
                        last_paced_at = time.monotonic()
                        observed = datetime.now(timezone.utc)
                        if last_receipt_time is not None and observed <= last_receipt_time:
                            observed = last_receipt_time + timedelta(microseconds=1)
                        last_receipt_time = observed
                    elif self.timestamp_adapter:
                        observed = parse_source_time(self.timestamp_adapter(self.stream_url, sequence, position))
                    else:
                        reason = "live_capture_timestamp_unavailable"
                except Exception:
                    reason = "source_timestamp_unavailable"
                if self.receipt_time:
                    # Read every source frame at source pace, but infer uniformly sampled frames.
                    if last_sample_at is not None and last_paced_at - last_sample_at < 1.0 / self.live_sample_fps - 1e-9:
                        continue
                    last_sample_at = last_paced_at
                basis = "source_observation" if self.is_replay else ("system_received" if self.receipt_time else "source_observation")
                packet = SourceFrame(frame, observed, sequence, self.is_replay, reason, basis)
                while self.running:
                    try:
                        if self.receipt_time:
                            self.frame_queue.put_nowait(packet)
                        else:
                            self.frame_queue.put(packet, timeout=0.1)
                        break
                    except queue.Full:
                        if not self.is_replay:
                            try:
                                self.frame_queue.get_nowait()
                            except queue.Empty:
                                pass
        finally:
            cap.release()

    def get_paced_frame(self):
        try:
            packet = self.frame_queue.get(timeout=FRAME_INTERVAL)
            if self.receipt_time:
                # After an inference stall, resume at the newest sampled image.
                for _ in range(self.frame_queue.maxsize):
                    try:
                        packet = self.frame_queue.get_nowait()
                    except queue.Empty:
                        break
                if packet.observed_at is not None and (datetime.now(timezone.utc) - packet.observed_at).total_seconds() > 60:
                    return None
            return packet
        except queue.Empty:
            return None

    def stop(self):
        self.running = False
        self.thread.join(timeout=2)


class HLSSegmentReader:
    """Decode an anchored media segment directly; never use OpenCV's playlist cursor."""
    def __init__(self, stream_url, *, trust_pdt=False):
        from app.hls_timestamp import SegmentClock
        self.clock = SegmentClock(stream_url, trust_pdt=trust_pdt)
        self.is_replay = self.ended = False
        self.running = True
        self.frame_queue = queue.Queue(maxsize=180)
        self.thread = threading.Thread(target=self._capture_thread, daemon=True)
        self.thread.start()

    def _capture_thread(self):
        import cv2
        sequence = 0
        while self.running:
            for kind, value in self.clock.poll():
                sequence += 1
                if kind == "frame":
                    image, observed, identity = value
                    if image is not None:
                        h, w = image.shape[:2]
                        if (w, h) != (NATIVE_WIDTH, NATIVE_HEIGHT):
                            image = cv2.resize(image, (NATIVE_WIDTH, NATIVE_HEIGHT), interpolation=cv2.INTER_LINEAR)
                    packet = SourceFrame(image, observed, identity, False)
                else:
                    packet = SourceFrame(None, None, ("invalid", sequence), False, value)
                while self.running:
                    try:
                        self.frame_queue.put(packet, timeout=0.1)
                        break
                    except queue.Full:
                        pass
                if not self.running:
                    break
            time.sleep(0.5)

    def get_paced_frame(self):
        try:
            return self.frame_queue.get(timeout=FRAME_INTERVAL)
        except queue.Empty:
            return None

    def stop(self):
        self.running = False
        self.thread.join(timeout=2)


def create_source_reader(source, local, replay, recording, adapter, hls_pdt=False, receipt_time=False):
    if hls_pdt and not replay:
        return HLSSegmentReader(source, trust_pdt=True)
    return MonotonicPacedReader(source, local, is_replay=replay,
                                recording_time=recording, timestamp_adapter=adapter,
                                receipt_time=receipt_time)


class SourceWindow:
    """Count distinct tracks observed in the preceding 60 source seconds."""
    def __init__(self):
        self.reset()

    def reset(self):
        self.start = None
        self.last_time = None
        self.ids = {}

    def add(self, observed_at, tracker_ids):
        if self.last_time is not None:
            gap = (observed_at - self.last_time).total_seconds()
            if gap <= 0:
                self.reset()
                raise ValueError("source_timestamp_not_increasing")
            if gap > MAX_SOURCE_GAP_SECONDS:
                self.reset()
                raise ValueError("source_window_interrupted")
        result = None
        if self.start is None:
            self.start = observed_at
        self.last_time = observed_at
        for tid in tracker_ids:
            if int(tid) > 0:
                self.ids[int(tid)] = observed_at
        if (observed_at - self.start).total_seconds() >= 60:
            cutoff = observed_at - timedelta(seconds=60)
            self.ids = {tid: seen for tid, seen in self.ids.items() if seen > cutoff}
            result = {"timestamp": observed_at.isoformat(), "vehicle_count": len(self.ids),
                      "flow_per_minute": float(len(self.ids)), "window_seconds": 60, "validity": "valid"}
            self.start = observed_at
            self.ids.clear()
        return result


class ReceiptTimeWindow:
    """Estimate arrival rate after excluding a three-second startup snapshot."""
    def __init__(self, publish_interval=5, min_window_seconds=30):
        if not 0 < min_window_seconds <= 60 or not 0 < publish_interval <= 60:
            raise ValueError("receipt_window_intervals_must_be_between_0_and_60")
        self.publish_interval = publish_interval
        self.min_window_seconds = min_window_seconds
        self.reset()

    def reset(self):
        self.start = None
        self.last_received = None
        self.last_emitted = None
        self.tracks = {}
        self.snapshot_started = None
        self.seed_track_ids = set()

    def add(self, received_at, tracker_ids):
        if self.last_received is not None and received_at <= self.last_received:
            self.reset()
            raise ValueError("receipt_time_not_increasing")
        self.last_received = received_at
        ids = {int(tid) for tid in tracker_ids if int(tid) > 0}
        if self.snapshot_started is None:
            self.snapshot_started = received_at
        if self.start is None:
            self.seed_track_ids.update(ids)
            if (received_at - self.snapshot_started).total_seconds() >= 3:
                self.start = received_at
            return None
        self.tracks.update({tid: received_at for tid in ids - self.seed_track_ids})
        cutoff = received_at - timedelta(seconds=60)
        self.tracks = {tid: seen for tid, seen in self.tracks.items() if seen > cutoff}
        elapsed = min(60.0, (received_at - self.start).total_seconds())
        if elapsed < self.min_window_seconds:
            return None
        if self.last_emitted and (received_at - self.last_emitted).total_seconds() < self.publish_interval:
            return None
        window_seconds = elapsed
        vehicle_count = len(self.tracks)
        result = {
            "timestamp": received_at.isoformat(),
            "vehicle_count": vehicle_count,
            "flow_per_minute": vehicle_count * 60.0 / window_seconds,
            "window_seconds": window_seconds,
            "validity": "valid",
            "timestamp_basis": "system_received",
        }
        self.last_emitted = received_at
        return result



def write_shm_frame(camera_id, image, packet):
    import cv2
    ok, encoded = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
    if not ok:
        return
    path = get_shm_frame_path(camera_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = encoded.tobytes()
    meta = path.with_suffix(".json")
    meta_payload = json.dumps({"usable": True, "observed_at": packet.observed_at.isoformat(),
                               "is_replay": packet.is_replay, "written_at": time.time(),
                               "sequence": f"{packet.observed_at.isoformat()}:{packet.sequence}"})
    for attempt in range(3):
        try:
            path.write_bytes(payload)
            meta.write_text(meta_payload)
            return
        except PermissionError:
            if attempt < 2:
                time.sleep(0.005)
    logger.warning("Skipping frame write for %s due to Windows file lock", camera_id)


def get_camera_status(camera_id, session):
    import requests
    try:
        response = session.get(f"{API_BASE_URL}/api/cameras/{camera_id}/status", timeout=2)
        return response.json() if response.status_code == 200 else None
    except requests.RequestException:
        return None


def get_active_focus_camera_id(session):
    import requests
    try:
        response = session.get(f"{API_BASE_URL}/api/cameras/active-focus", timeout=2)
        return response.json().get("active_camera_id") if response.status_code == 200 else None
    except requests.RequestException:
        return None


_DEFAULT_ACTIVE_FOCUS_FN = get_active_focus_camera_id


def get_focus_state(session):
    import requests
    if get_active_focus_camera_id is not _DEFAULT_ACTIVE_FOCUS_FN:
        return get_active_focus_camera_id(session), None, False
    try:
        response = session.get(f"{API_BASE_URL}/api/cameras/active-focus", timeout=2)
        if response.status_code != 200:
            return None, None, False
        data = response.json()
        return (
            data.get("active_camera_id"),
            data.get("detection_camera_id"),
            bool(data.get("managed", False)),
        )
    except requests.RequestException:
        return None, None, False


def get_default_camera(session):
    response = session.get(f"{API_BASE_URL}/api/cameras?pilot_only=true", timeout=3)
    response.raise_for_status()
    cameras = response.json()
    if not cameras:
        raise RuntimeError("No configured camera source")
    return next((c for c in cameras if c.get("is_default")), cameras[0])


def resolve_stream_url(stream_url):
    if not stream_url:
        raise ValueError("source_url_unavailable")
    if stream_url.startswith("/uploads/"):
        root = Path(os.environ.get("UPLOAD_DIR", str(BASE_DIR / "uploads"))).resolve()
        path = (root / stream_url[len("/uploads/"):]).resolve()
        if path.parent != root:
            raise ValueError("invalid_replay_path")
        return (str(path), True) if path.is_file() else (f"{API_BASE_URL}{stream_url}", False)
    return stream_url, Path(stream_url).is_file() if "://" not in stream_url else False


def configure_cli_replay(source, recording_time, camera, session):
    """Register replay mode and original time before submitting any observations."""
    recording = parse_source_time(recording_time)
    if not camera.get("camera_code"):
        raise ValueError("The selected camera needs a camera_code for replay setup")
    resolved, local = resolve_stream_url(source)
    data = {"camera_code": camera["camera_code"], "recording_time": recording.isoformat()}
    endpoint = f"{API_BASE_URL}/api/cameras/upload-replay"
    if local:
        with open(resolved, "rb") as video:
            response = session.post(endpoint, data=data, files={"video_file": (Path(resolved).name, video, "video/mp4")}, timeout=60)
    else:
        data["stream_url"] = resolved
        response = session.post(endpoint, data=data, timeout=10)
    response.raise_for_status()
    return response.json()["stream_url"]


class ControlPoller:
    """Own the control HTTP session; inference only reads immutable snapshots."""
    def __init__(self, camera_id, fixed=False, session_factory=None):
        import requests
        self.camera_id, self.fixed = camera_id, fixed
        self.session_factory = session_factory or requests.Session
        self._snapshot = None
        self._lock = threading.Condition()
        self._revision = 0
        self._started = 0
        self._wake = threading.Event()
        self._stop = threading.Event()
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        session = self.session_factory()
        try:
            while not self._stop.is_set():
                with self._lock:
                    self._wake.clear()
                    self._started += 1
                    generation = self._started
                try:
                    focus, detection, managed = (None, None, False) if self.fixed else get_focus_state(session)
                    paused = managed and detection is None
                    active = (detection if managed else focus) or self.camera_id
                    info = None if paused else get_camera_status(active, session)
                    if not paused and info is None:
                        self._wake.wait(1.5)
                        continue
                    if info is not None:
                        self.camera_id = active
                    with self._lock:
                        self._snapshot = (active, info, paused)
                        self._revision = generation
                        self._lock.notify_all()
                    self.ready.set()
                except Exception:
                    logger.exception("Control poll failed")
                self._wake.wait(1.5)
        finally:
            session.close()

    def snapshot(self):
        with self._lock:
            return self._snapshot

    def refresh_at_eof(self):
        # There are no more frames to render. Recheck focus/run retirement before exit.
        with self._lock:
            target = self._started + 1
            self._wake.set()
            if not self._lock.wait_for(lambda: self._revision >= target, timeout=5):
                raise RuntimeError("Control state unavailable at replay EOF")
            return self._snapshot

    def close(self):
        self._stop.set()
        self._wake.set()
        self.thread.join(timeout=5)


class MeasurementSender:
    """Serialize measurements off the inference thread without reordering crossings."""
    def __init__(self, session_factory=None):
        import requests
        self.session_factory = session_factory or requests.Session
        self.pending = queue.Queue(maxsize=16)
        self.failed = threading.Event()
        self._sequence = 0
        self._gaps = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    @staticmethod
    def _key(payload):
        return (payload.get("camera_id"), payload.get("is_replay"), payload.get("replay_run_id"))

    def _mark_gap(self, sequence, payload):
        with self._lock:
            key = self._key(payload)
            self._gaps.setdefault(key, set()).add(sequence)
        self.failed.set()

    def submit(self, payload):
        payload = dict(payload)
        with self._lock:
            self._sequence += 1
            sequence = self._sequence
        try:
            self.pending.put_nowait((sequence, payload))
        except queue.Full:
            self._mark_gap(sequence, payload)
            logger.error("Measurement queue full; rejecting observation instead of blocking frames")

    def _run(self):
        session = self.session_factory()
        try:
            while not self._stop.is_set() or not self.pending.empty():
                try:
                    sequence, payload = self.pending.get(timeout=0.1)
                except queue.Empty:
                    continue
                try:
                    key = self._key(payload)
                    with self._lock:
                        gaps = {gap for gap in self._gaps.get(key, ()) if gap < sequence}
                    if gaps and payload.get("validity", "valid") == "valid":
                        # A lost invalid/low observation must not leave an old alert baseline armed.
                        reset = dict(payload, timestamp=None, vehicle_count=0, flow_per_minute=0,
                                     window_seconds=60, validity="invalid",
                                     no_measurement_reason="measurement_delivery_interrupted")
                        response = session.post(f"{API_BASE_URL}/api/measurements", json=reset, timeout=5)
                        response.raise_for_status()
                        with self._lock:
                            self._gaps[key].difference_update(gaps)
                            if not self._gaps[key]:
                                del self._gaps[key]
                    response = session.post(f"{API_BASE_URL}/api/measurements", json=payload, timeout=5)
                    response.raise_for_status()
                except Exception:
                    self._mark_gap(sequence, payload)
                    logger.exception("Background measurement submission failed")
                finally:
                    self.pending.task_done()
        finally:
            session.close()

    def close(self):
        self._stop.set()
        # Drain replay's final complete window before a normal worker exit.
        self.thread.join(timeout=(self.pending.qsize() + 1) * 11 + 1)
        if self.thread.is_alive():
            self.failed.set()
            logger.error("Measurement sender did not drain before shutdown")
        return not self.failed.is_set()


class ObservationProcessor:
    def __init__(self, camera_id, detector, session, timestamp_basis="source_observation", replay_run_id=None, *, sender=None):
        self.camera_id, self.detector, self.session = camera_id, detector, session
        self.timestamp_basis = timestamp_basis
        self.replay_run_id = replay_run_id
        self.sender = sender
        self.window = ReceiptTimeWindow() if timestamp_basis == "system_received" else SourceWindow()
        self.last_sequence = None
        self.last_invalid = None
        self.last_invalid_at = 0
        self.completed_windows = 0

    def submit(self, payload, replay):
        payload.update(camera_id=self.camera_id, is_replay=replay,
                       source_status="replay_not_live" if replay else "live",
                       timestamp_basis=("source_observation" if replay else self.timestamp_basis))
        if replay and self.replay_run_id is not None:
            payload["replay_run_id"] = self.replay_run_id
        if self.sender is not None:
            self.sender.submit(payload)
            return
        response = self.session.post(f"{API_BASE_URL}/api/measurements", json=payload, timeout=5)
        response.raise_for_status()

    def invalid(self, reason, replay, observed_at=None):
        self.window.reset()
        self.detector.reset()
        clear_frame(self.camera_id)
        now = time.monotonic()
        if reason == self.last_invalid and now - self.last_invalid_at < 10:
            return
        self.submit({"timestamp": observed_at.isoformat() if observed_at else None,
                     "vehicle_count": 0, "flow_per_minute": 0, "window_seconds": 60,
                     "validity": "invalid", "no_measurement_reason": reason,
                     "timestamp_basis": "source_observation" if replay else self.timestamp_basis}, replay)
        self.last_invalid, self.last_invalid_at = reason, now

    def process(self, packet):
        if packet.sequence == self.last_sequence:
            self.invalid("source_frame_reused", packet.is_replay, packet.observed_at)
            return
        self.last_sequence = packet.sequence
        if packet.observed_at is None:
            self.invalid(packet.reason or "source_timestamp_unavailable", packet.is_replay)
            return
        try:
            observed = parse_source_time(packet.observed_at)
        except ValueError:
            self.invalid("source_timestamp_unavailable", packet.is_replay)
            return
        packet.observed_at = observed
        if not packet.is_replay and not 0 <= (datetime.now(timezone.utc) - observed).total_seconds() <= 60:
            self.invalid("source_observation_not_fresh", False)
            return
        try:
            annotated, _, detections = self.detector.process_frame(packet.image)
            ids = detections.tracker_id if detections.tracker_id is not None else []
            result = self.window.add(observed, ids)
        except Exception as exc:
            reason = str(exc) if isinstance(exc, (InferenceUnavailable, ValueError)) else "vehicle_inference_failed"
            self.invalid(reason, packet.is_replay, observed)
            return
        write_shm_frame(self.camera_id, annotated, packet)
        self.last_invalid = None
        if result:
            self.submit(result, packet.is_replay)
            self.completed_windows += 1


def main():
    import requests
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", help="Fixed source; local files are always replay")
    parser.add_argument("--replay", action="store_true", help="Explicitly mark a remote source as replay")
    parser.add_argument("--recording-time", help="Original timezone-aware recording start, required for replay")
    parser.add_argument("--timestamp-adapter", help="Trusted source metadata adapter module:function")
    parser.add_argument("--receipt-time", action="store_true", help="Use local frame-receipt time for live counts and alerts")
    parser.add_argument("--hls-pdt", action="store_true", help="Decode video-only MPEG-TS media segments with explicit per-segment PDT")
    parser.add_argument("--trust-hls-source-clock", action="store_true", help="Attest PDT denotes the first displayed video sample's UTC observation time")
    args = parser.parse_args()
    if args.hls_pdt and (not args.trust_hls_source_clock or args.timestamp_adapter or args.receipt_time or args.replay):
        parser.error("--hls-pdt requires --trust-hls-source-clock and cannot be combined with replay, receipt time or a custom adapter")
    if args.receipt_time and (args.timestamp_adapter or args.replay):
        parser.error("--receipt-time cannot be combined with --timestamp-adapter or --replay")
    logging.basicConfig(level=logging.INFO)
    adapter = None
    if args.timestamp_adapter:
        module, function = args.timestamp_adapter.split(":", 1)
        adapter = getattr(importlib.import_module(module), function)
    session = requests.Session()
    camera = get_default_camera(session)
    camera_id = camera["id"]
    registered_replay = None
    if args.source:
        _, local = resolve_stream_url(args.source)
        if args.receipt_time and local:
            parser.error("--receipt-time is for live feeds; local video uses recording time")
        if local or args.replay or args.source.startswith("/uploads/"):
            if not args.recording_time:
                parser.error("Replay --source requires --recording-time with its original timezone-aware recording start")
            args.source = configure_cli_replay(args.source, args.recording_time, camera, session)
            registered_replay = (args.source, parse_source_time(args.recording_time))
    detector = VehicleDetector()
    try:
        import numpy as np
        detector.process_frame(np.zeros((NATIVE_HEIGHT, NATIVE_WIDTH, 3), dtype=np.uint8))
        detector.reset()
    except Exception:
        pass
    reader = None
    signature = None
    processor = None
    poller = ControlPoller(camera_id, fixed=bool(args.source))
    sender = MeasurementSender()
    replay_completed = False
    next_focus_check = 0
    last_packet_at = time.monotonic()
    next_frame_time = time.monotonic()
    try:
        while True:
            now = time.monotonic()
            if now >= next_focus_check:
                next_focus_check = now + 0.1
                snapshot = poller.snapshot()
                active_id, info, paused = snapshot if snapshot else (camera_id, None, False)
                if paused:
                    if reader is not None:
                        reader.stop()
                        clear_frame(camera_id)
                        reader = None
                        signature = None
                        processor = None
                    time.sleep(0.05)
                    next_frame_time = time.monotonic()
                    continue
                if info:
                    if registered_replay and (
                        not info.get("is_replay")
                        or info.get("stream_url") != registered_replay[0]
                        or not info.get("recording_time")
                        or parse_source_time(info["recording_time"]) != registered_replay[1]
                    ):
                        logger.info("Registered replay was retired or replaced; stopping fixed replay worker")
                        break
                    source, local = resolve_stream_url(args.source or info.get("stream_url"))
                    replay = bool(args.replay or local or info.get("is_replay") or (args.source or info.get("stream_url", "")).startswith("/uploads/"))
                    recording = args.recording_time or info.get("recording_time")
                    new_signature = (active_id, source, replay, recording, info.get("replay_run_id"))
                    if new_signature != signature:
                        if reader:
                            reader.stop()
                            clear_frame(camera_id)
                        camera_id = active_id
                        receipt_time = args.receipt_time and not replay
                        reader = create_source_reader(source, local, replay, recording, adapter, args.hls_pdt, receipt_time)
                        if not replay and not receipt_time and not isinstance(reader, HLSSegmentReader):
                            for _ in range(30):
                                if reader.frame_queue.qsize() >= 8:
                                    break
                                time.sleep(0.01)
                        detector.reset()
                        if hasattr(detector, "tracker"):
                            detector.tracker.adaptive = receipt_time
                        processor = ObservationProcessor(camera_id, detector, session,
                            "system_received" if receipt_time else "source_observation", info.get("replay_run_id"), sender=sender)
                        signature = new_signature
                        last_packet_at = time.monotonic()
                        next_frame_time = time.monotonic()
            if reader is None:
                time.sleep(0.05)
                next_frame_time = time.monotonic()
                continue
            packet = reader.get_paced_frame()
            try:
                if packet is not None:
                    last_packet_at = time.monotonic()
                    processor.process(packet)
                elif reader.ended and reader.is_replay:
                    snapshot = poller.refresh_at_eof()
                    if snapshot:
                        selected_id, selected, paused = snapshot
                        if paused or selected_id != camera_id or (
                            selected and selected.get("replay_run_id") != processor.replay_run_id
                        ):
                            next_focus_check = 0
                            continue
                    failure = getattr(reader, "failure_reason", None)
                    if failure:
                        processor.invalid(failure, True)
                        raise RuntimeError(failure)
                    if not processor.completed_windows:
                        processor.invalid("replay_ended", True)
                    logger.info("Replay queued %s full measurement windows; draining submissions", processor.completed_windows)
                    replay_completed = True
                    break
                elif time.monotonic() - last_packet_at > (35 if isinstance(reader, HLSSegmentReader) else (15 if not reader.is_replay else 5)):
                    processor.invalid("source_frames_unavailable", reader.is_replay)
            except requests.RequestException:
                logger.exception("Measurement submission failed")
                processor.window.reset()

            if getattr(reader, "receipt_time", False) or (args.receipt_time and not reader.is_replay):
                continue
            if not reader.is_replay and not isinstance(reader, HLSSegmentReader):
                interval = 1.0 / getattr(reader, "target_fps", 15.0)
                qsize = reader.frame_queue.qsize()
                if qsize < 5:
                    interval *= 1.15
                elif qsize > 60:
                    interval *= 0.85
            else:
                interval = FRAME_INTERVAL
            next_frame_time += interval
            sleep_time = next_frame_time - time.monotonic()
            if sleep_time > 0:
                time.sleep(sleep_time)
            elif sleep_time < -0.10:
                next_frame_time = time.monotonic()
    except KeyboardInterrupt:
        pass
    finally:
        if reader:
            reader.stop()
        clear_frame(camera_id)
        poller.close()
        submitted = sender.close()
        session.close()
        if replay_completed and not submitted:
            raise RuntimeError("Replay measurement submission failed")


if __name__ == "__main__":
    main()
