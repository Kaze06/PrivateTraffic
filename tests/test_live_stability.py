from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import queue
import numpy as np
import pytest
import run_detector_worker as worker
from app.detector import DirectVehicleTracker
from test_detector_tracking import DetectionBatch


def test_three_hits_and_fast_motion_prediction():
    tracker = DirectVehicleTracker(adaptive=True)
    ids = []
    for x in (0, 60, 120, 180):
        ids.append(tracker.update_with_detections(DetectionBatch([[x, 0, x+60, 40]])).tracker_id[0])
    assert ids[0] <= 0 and ids[1] <= 0
    assert ids[2] > 0 and ids[3] == ids[2]
    tracker.update_with_detections(DetectionBatch([]))
    assert tracker.update_with_detections(DetectionBatch([[300,0,360,40]])).tracker_id[0] == ids[2]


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


@pytest.mark.parametrize('overloaded', [False, True, 'slow'])
@pytest.mark.parametrize('fps,expected', [(30,30),(60,30),(2,5),(float('nan'),15)])
def test_buffered_live_capture_is_paced_without_queue_drops(monkeypatch, fps, expected, overloaded):
    import cv2
    reader = worker.MonotonicPacedReader.__new__(worker.MonotonicPacedReader)
    reader.__dict__.update(stream_url='fixture', is_replay=False, is_local_file=False,
        receipt_time=True, timestamp_adapter=None, running=True, ended=False, target_fps=15)
    clock = SimpleNamespace(now=0.0)
    def sleep(seconds): clock.now += seconds
    monkeypatch.setattr(worker, 'time', SimpleNamespace(monotonic=lambda:clock.now, sleep=sleep))
    class Capture:
        count = 0
        def set(self,*args): pass
        def get(self,key): return fps if key == cv2.CAP_PROP_FPS else 0
        def isOpened(self): return True
        def release(self): pass
        def read(self):
            self.count += 1
            if self.count > 31:
                reader.running=False
                return False,None
            return True,np.zeros((worker.NATIVE_HEIGHT,worker.NATIVE_WIDTH,3),dtype=np.uint8)
    monkeypatch.setattr(cv2,'VideoCapture',lambda _:Capture())
    class Backpressure:
        packets = []
        blocked = False
        maxsize = 180
        def qsize(self): return 180 if overloaded else 0
        def full(self): return bool(overloaded)
        def put(self,packet,timeout):
            if overloaded == 'slow':
                clock.now += 0.15
                self.packets.append((packet.sequence,clock.now))
                return
            if overloaded:
                clock.now += timeout
                raise queue.Full
            if not self.blocked:
                self.blocked=True
                raise queue.Full
            self.packets.append((packet.sequence,clock.now))
        def get_nowait(self): raise AssertionError('must not discard frames')
    reader.frame_queue=Backpressure()
    reader._capture_thread()
    if overloaded:
        assert reader.failure_reason == "live_inference_backpressure"
        assert not reader.running
        return
    samples=reader.frame_queue.packets
    assert [seq for seq,_ in samples] == list(range(1,32))
    assert samples[-1][1] - samples[0][1] >= 30/expected - 1e-8
