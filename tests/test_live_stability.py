from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import numpy as np
import pytest
import run_detector_worker as worker
from app.detector import DirectVehicleTracker
from test_detector_tracking import DetectionBatch


@pytest.mark.parametrize("sample_fps", [4, 5, 6])
def test_three_hits_and_fast_motion_prediction(sample_fps):
    tracker = DirectVehicleTracker(adaptive=True)
    ids = []
    step = 300 / sample_fps
    for x in (0, step, step*2, step*3):
        ids.append(tracker.update_with_detections(DetectionBatch([[x, 0, x+60, 40]])).tracker_id[0])
    assert ids[0] <= 0 and ids[1] <= 0
    assert ids[2] > 0 and ids[3] == ids[2]
    tracker.update_with_detections(DetectionBatch([]))
    assert tracker.update_with_detections(DetectionBatch([[step*5,0,step*5+60,40]])).tracker_id[0] == ids[2]


def test_seed_confirmation_and_thirty_second_window():
    tracker = DirectVehicleTracker()
    window = worker.ReceiptTimeWindow()
    start = datetime.now(timezone.utc)
    for second in range(34):
        boxes = [[0,0,40,40]]
        if second >= 5:
            boxes.append([200,0,240,40])
        ids = tracker.update_with_detections(DetectionBatch(boxes)).tracker_id
        result = window.add(start + timedelta(seconds=second), ids)
        if second < 33:
            assert result is None
    assert window.seed_track_ids == {1}
    assert result['vehicle_count'] == 1
    assert result['window_seconds'] == 30
    assert result['flow_per_minute'] == 2


@pytest.mark.parametrize('consume', [False, True])
@pytest.mark.parametrize('fps,expected', [(30,30),(60,30),(2,5),(float('nan'),15)])
def test_live_sampling_stays_paced_bounded_and_fresh(monkeypatch, fps, expected, consume):
    import cv2
    clock = SimpleNamespace(now=0.0, last_consume=0.0)
    start = datetime.now(timezone.utc)
    consumed = []
    enqueued = []
    reader = None
    class ClockDateTime:
        @staticmethod
        def now(tz): return start + timedelta(seconds=clock.now)
    def sleep(seconds):
        clock.now += seconds
        if consume and clock.now - clock.last_consume >= 0.6:
            packet = reader.get_paced_frame()
            if packet is not None:
                consumed.append((packet, clock.now))
            clock.last_consume = clock.now
    monkeypatch.setattr(worker, 'time', SimpleNamespace(monotonic=lambda:clock.now, sleep=sleep))
    monkeypatch.setattr(worker, 'datetime', ClockDateTime)
    monkeypatch.setattr(worker.threading.Thread, 'start', lambda _: None)
    reader = worker.MonotonicPacedReader('fixture', receipt_time=True, live_sample_fps=5)
    assert reader.frame_queue.maxsize == 8
    original_put = reader.frame_queue.put_nowait
    def put(packet):
        original_put(packet)
        enqueued.append((packet.sequence, clock.now))
        assert reader.frame_queue.qsize() <= 8
    monkeypatch.setattr(reader.frame_queue, 'put_nowait', put)
    class Capture:
        count = 0
        def set(self,*args): pass
        def get(self,key): return fps if key == cv2.CAP_PROP_FPS else 0
        def isOpened(self): return True
        def release(self): pass
        def read(self):
            self.count += 1
            if self.count > 601:
                reader.running=False
                return False,None
            return True,np.zeros((worker.NATIVE_HEIGHT,worker.NATIVE_WIDTH,3),dtype=np.uint8)
    monkeypatch.setattr(cv2,'VideoCapture',lambda _:Capture())
    reader._capture_thread()
    assert reader.failure_reason is None
    assert clock.now >= 600/expected - 1e-8
    assert len(enqueued) <= clock.now * 5 + 1
    assert all(b[1]-a[1] >= 0.2-1e-8 for a,b in zip(enqueued,enqueued[1:]))
    latest = reader.get_paced_frame()
    assert latest.sequence == enqueued[-1][0]
    assert 601-latest.sequence <= expected/5 + 1
    consumed.append((latest,clock.now))
    assert all(0 <= now-(packet.observed_at-start).total_seconds() < 0.5
               for packet,now in consumed)
    assert reader.frame_queue.empty()


def test_live_sample_rate_configuration_and_replay_queue(monkeypatch):
    monkeypatch.setattr(worker.threading.Thread, 'start', lambda _: None)
    monkeypatch.setenv('LIVE_SAMPLE_FPS', '4')
    live = worker.MonotonicPacedReader('fixture', receipt_time=True)
    assert live.live_sample_fps == 4
    replay = worker.MonotonicPacedReader('fixture', is_replay=True, receipt_time=True)
    assert not replay.receipt_time
    assert replay.frame_queue.maxsize == 180
    for sequence in (1,2,3):
        replay.frame_queue.put(sequence)
    assert [replay.get_paced_frame() for _ in range(3)] == [1,2,3]


def test_live_stale_sample_is_not_reused(monkeypatch):
    monkeypatch.setattr(worker.threading.Thread, 'start', lambda _: None)
    reader = worker.MonotonicPacedReader('fixture', receipt_time=True)
    reader.frame_queue.put(worker.SourceFrame(object(), datetime.now(timezone.utc)-timedelta(seconds=61), 1, False))
    assert reader.get_paced_frame() is None
    assert reader.get_paced_frame() is None


@pytest.mark.parametrize('value', ['0', '-1', 'nan', 'inf', '31'])
def test_invalid_live_sample_rate_is_rejected(monkeypatch, value):
    monkeypatch.setenv('LIVE_SAMPLE_FPS', value)
    with pytest.raises(ValueError, match='LIVE_SAMPLE_FPS'):
        worker.MonotonicPacedReader('fixture', receipt_time=True)
