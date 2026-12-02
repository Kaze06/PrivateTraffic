import threading
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone
import run_detector_worker as worker
from app import video_stream


def test_slow_submission_does_not_block_frames_and_preserves_order(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    sent, frames = [], []
    def post(url, json, **kw):
        entered.set()
        assert release.wait(2)
        sent.append(json.copy())
        return SimpleNamespace(raise_for_status=lambda: None)
    sender = worker.MeasurementSender(lambda: SimpleNamespace(post=post, close=lambda: None))
    detector = SimpleNamespace(reset=lambda: None, process_frame=lambda image: (image, 1, SimpleNamespace(tracker_id=[1])))
    processor = worker.ObservationProcessor('test', detector, None, 'system_received', sender=sender)
    monkeypatch.setattr(worker, 'write_shm_frame', lambda *args: frames.append(args))
    try:
        processor.submit({'timestamp': datetime.now(timezone.utc).isoformat(), 'vehicle_count': 1}, False)
        assert entered.wait(1)
        processor.submit({'timestamp': datetime.now(timezone.utc).isoformat(), 'vehicle_count': 2}, False)
        base = datetime.now(timezone.utc) - timedelta(seconds=3)
        for i in range(3):
            processor.process(worker.SourceFrame(object(), base + timedelta(milliseconds=i + 1), i, False))
        assert len(frames) == 3
    finally:
        release.set()
        sender.close()
    assert [p['vehicle_count'] for p in sent] == [1, 2]


def test_slow_control_poll_does_not_block_cached_reads(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    def focus(session):
        entered.set()
        assert release.wait(2)
        return 'new', 'new', True
    monkeypatch.setattr(worker, 'get_focus_state', focus)
    monkeypatch.setattr(worker, 'get_camera_status', lambda cid, session: {'id': cid})
    poller = worker.ControlPoller('old', session_factory=lambda: SimpleNamespace(close=lambda: None))
    try:
        assert entered.wait(1)
        assert poller.snapshot() is None
        release.set()
        assert poller.ready.wait(1)
        assert poller.snapshot() == ('new', {'id': 'new'}, False)
    finally:
        release.set()
        poller.close()


def test_frame_write_jitter_tolerates_eight_seconds_but_not_stale_observation(monkeypatch, tmp_path):
    import json, time
    monkeypatch.setattr(video_stream, 'SHM_DIR', tmp_path)
    path = video_stream.get_shm_frame_path('test')
    path.write_bytes(b'jpeg')
    meta = {'usable': True, 'written_at': time.time()-6, 'observed_at': datetime.now(timezone.utc).isoformat(), 'is_replay': False}
    path.with_suffix('.json').write_text(json.dumps(meta))
    assert video_stream.frame_metadata('test')
    assert video_stream.stream_manager.has_active_stream('test')
    meta['written_at'] = time.time()-9
    path.with_suffix('.json').write_text(json.dumps(meta))
    assert video_stream.frame_metadata('test') is None
    meta.update(written_at=time.time(), observed_at=(datetime.now(timezone.utc)-timedelta(seconds=61)).isoformat())
    path.with_suffix('.json').write_text(json.dumps(meta))
    assert video_stream.frame_metadata('test') is None


def test_stalled_websocket_send_is_cancelled(monkeypatch, tmp_path):
    import asyncio
    from app.routers import cameras
    frame = tmp_path / 'frame.jpg'
    frame.write_bytes(b'\xff\xd8jpeg\xff\xd9')
    monkeypatch.setattr(cameras, 'get_shm_frame_path', lambda _: frame)
    monkeypatch.setattr(cameras, 'frame_metadata', lambda _: {'sequence': '1'})
    monkeypatch.setattr(cameras, 'SHUTDOWN_REQUESTED', False)
    timeouts = []
    original = asyncio.wait_for
    async def fast_timeout(awaitable, timeout):
        timeouts.append(timeout)
        return await original(awaitable, timeout=0.01)
    monkeypatch.setattr(cameras.asyncio, 'wait_for', fast_timeout)
    cancelled = []
    class Socket:
        async def accept(self): pass
        async def receive(self): await asyncio.Event().wait()
        async def send_bytes(self, data):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.append(True)
    asyncio.run(cameras.websocket_video_stream(Socket(), 'test'))
    assert timeouts == [2.0] and cancelled == [True]


def test_canvas_decoder_and_reconnect_behavior():
    import shutil, subprocess
    from pathlib import Path
    node = shutil.which('node')
    if not node:
        import pytest
        pytest.skip('Node is unavailable for the Canvas regression test')
    subprocess.run([node, str(Path(__file__).with_name('test_detection_canvas.cjs'))], check=True)


def test_control_request_failure_keeps_selected_camera(monkeypatch):
    calls = []
    monkeypatch.setattr(worker, 'get_focus_state', lambda _: ('selected', 'selected', True) if not calls else (None, None, False))
    def status(cid, session):
        calls.append(cid)
        return {'id': cid}
    monkeypatch.setattr(worker, 'get_camera_status', status)
    poller = worker.ControlPoller('default', session_factory=lambda: SimpleNamespace(close=lambda: None))
    try:
        assert poller.ready.wait(1)
        assert poller.refresh_at_eof() == ('selected', {'id': 'selected'}, False)
        assert calls == ['selected', 'selected']
    finally:
        poller.close()


def test_sender_drains_all_replay_windows_and_reports_failure():
    sent = []
    def post(url, json, **kw):
        if json.get('validity') != 'invalid':
            sent.append(json['window'])
        if json['window'] == 2:
            raise RuntimeError('HTTP failure')
        return SimpleNamespace(raise_for_status=lambda: None)
    sender = worker.MeasurementSender(lambda: SimpleNamespace(post=post, close=lambda: None))
    for number in range(5):
        sender.submit({'window': number})
    assert not sender.close()
    assert sent == [0,1,2,3,4]
    assert not sender.thread.is_alive()


def test_failed_delivery_resets_baseline_before_next_valid():
    posted = []
    def post(url, json, **kw):
        posted.append(json.copy())
        if len(posted) == 1:
            raise RuntimeError('connection lost')
        return SimpleNamespace(raise_for_status=lambda: None)
    sender = worker.MeasurementSender(lambda: SimpleNamespace(post=post, close=lambda: None))
    sender.submit({'camera_id': 'test', 'is_replay': False, 'validity': 'invalid'})
    sender.submit({'camera_id': 'test', 'is_replay': False, 'validity': 'valid'})
    assert not sender.close()
    assert [p['validity'] for p in posted] == ['invalid', 'invalid', 'valid']
    assert posted[1]['no_measurement_reason'] == 'measurement_delivery_interrupted'
    assert posted[1]['timestamp'] is None


def test_future_overflow_cannot_hide_earlier_invalid_failure():
    entered, release = threading.Event(), threading.Event()
    posted = []
    def post(url, json, **kw):
        posted.append(json.copy())
        if len(posted) == 1:
            entered.set()
            assert release.wait(2)
            raise RuntimeError('first invalid lost')
        return SimpleNamespace(raise_for_status=lambda: None)
    sender = worker.MeasurementSender(lambda: SimpleNamespace(post=post, close=lambda: None))
    base = {'camera_id': 'test', 'is_replay': False}
    try:
        sender.submit(dict(base, validity='invalid'))
        assert entered.wait(1)
        for number in range(17):
            sender.submit(dict(base, validity='valid', vehicle_count=number))
    finally:
        release.set()
        assert not sender.close()
    assert posted[1]['validity'] == 'invalid'
    assert posted[1]['no_measurement_reason'] == 'measurement_delivery_interrupted'
    assert posted[2]['validity'] == 'valid'


def test_eof_refresh_waits_for_poll_started_after_request(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    calls = []
    def focus(session):
        calls.append(True)
        if len(calls) == 1:
            entered.set()
            assert release.wait(2)
            return 'old', 'old', True
        return 'new', 'new', True
    monkeypatch.setattr(worker, 'get_focus_state', focus)
    monkeypatch.setattr(worker, 'get_camera_status', lambda cid, _: {'id': cid})
    poller = worker.ControlPoller('old', session_factory=lambda: SimpleNamespace(close=lambda: None))
    result = []
    try:
        assert entered.wait(1)
        waiter = threading.Thread(target=lambda: result.append(poller.refresh_at_eof()))
        waiter.start()
        assert poller._wake.wait(1)
        release.set()
        waiter.join(2)
        assert result == [('new', {'id': 'new'}, False)]
    finally:
        release.set()
        poller.close()
