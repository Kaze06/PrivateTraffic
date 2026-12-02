import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
from app import camera_service
from app.database import Base
from app.models import CameraSourceModel
from app.health_monitor import calibration_valid
from app.routers.measurements import submit_measurement
from app.routers.cameras import get_camera_current_status
from app.schemas import MeasurementCreate

CODES = ['C8351', 'C1628', 'C825', 'C631']
THRESHOLDS = {'C8351': (33,142), 'C1628': (28,170), 'C631': (10,135), 'C825': (15,146)}

def test_all_pilot_configurations_valid():
    entries = camera_service.load_pilot_codes()
    for code in CODES:
        entry = entries[code]
        assert (entry["calibration_t1"], entry["calibration_t2"]) == THRESHOLDS[code]
        assert calibration_valid(SimpleNamespace(**{k: entry.get(k) for k in
            ('calibration_t1', 'calibration_t2', 'calibration_note')}))

@pytest.fixture
def database(tmp_path):
    path = tmp_path / 'traffic.db'
    engine = create_engine(f'sqlite:///{path}')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        for code in CODES + ['OTHER', 'CUSTOM']:
            db.add(CameraSourceModel(id=code, camera_code=code, title=code,
                latitude=0, longitude=0, current_status='initializing'))
        db.commit()
    yield engine, path
    engine.dispose()

@pytest.mark.parametrize('replay', [False, True])
@pytest.mark.parametrize('boundary,level', [(0, 'clear'), (1, 'normal'), (2, 'normal'), (3, 'congested')])
def test_existing_database_backfill_and_measurement_status(database, replay, boundary, level):
    engine, _ = database
    with Session(engine) as db:
        assert camera_service.initialize_camera_database(db) == 6
        for code in CODES + ['OTHER']:
            cam = db.get(CameraSourceModel, code)
            assert calibration_valid(cam) == (code in CODES)
            low, high = THRESHOLDS.get(code, (33,142))
            flow = (low-1,low,high-1,high)[boundary]
            stamp = datetime.now(timezone.utc) - timedelta(seconds=1)
            if replay:
                cam.current_status = 'replay_not_live'
                cam.recording_time = stamp - timedelta(seconds=60)
                cam.stream_url = '/uploads/test.mp4'
                cam.replay_run_id = 'test-run'
                db.commit()
            result = submit_measurement(MeasurementCreate(camera_id=code, timestamp=stamp,
                vehicle_count=flow, flow_per_minute=flow, is_replay=replay,
                source_status='replay_not_live' if replay else 'live',
                replay_run_id='test-run' if replay else None), db)
            expected = level if code in CODES else 'unable_to_determine'
            assert result['traffic_level'] == expected
            status = get_camera_current_status(code, db=db)
            assert status.traffic_level == expected
            assert status.no_measurement_reason == (None if code in CODES else 'calibration_unavailable')

def test_backfill_preserves_custom_and_fills_partial(database, monkeypatch):
    engine, _ = database
    with Session(engine) as db:
        custom = db.get(CameraSourceModel, 'C8351')
        custom.calibration_t1, custom.calibration_t2, custom.calibration_note = 12, 70, 'Road evidence'
        partial = db.get(CameraSourceModel, 'C631')
        partial.calibration_t1, partial.calibration_t2, partial.calibration_note = 10, 50, ' '
        db.commit()
        for _ in range(2):
            camera_service.initialize_camera_database(db)
            assert (custom.calibration_t1, custom.calibration_t2, custom.calibration_note) == (12, 70, 'Road evidence')
            assert (partial.calibration_t1, partial.calibration_t2) == (10, 135)
            assert calibration_valid(partial)

def test_all_script_applies_every_configured_camera(database):
    engine, path = database
    result = subprocess.run([sys.executable, '-X', 'utf8', str(ROOT / 'python_code/apply_camera_calibration.py'),
        '--database', str(path), '--pilot-config', str(ROOT / 'pilot_cameras.json'), '--all'],
        capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr
    assert {r['camera_code'] for r in json.loads(result.stdout)} == set(CODES)
    with Session(engine) as db:
        assert all(calibration_valid(db.get(CameraSourceModel, code)) for code in CODES)
        assert not calibration_valid(db.get(CameraSourceModel, 'OTHER'))

@pytest.mark.parametrize('change', [{'calibration_t1': None}, {'calibration_t2': 0},
    {'calibration_t1': 'bad'}, {'calibration_note': ''}])
def test_invalid_configuration_does_not_backfill(database, monkeypatch, change):
    engine, _ = database
    config = dict(calibration_t1=33, calibration_t2=142, calibration_note='test')
    config.update(change)
    monkeypatch.setattr(camera_service, 'load_pilot_codes', lambda: {'C631': config})
    with Session(engine) as db:
        camera_service.initialize_camera_database(db)
        assert db.get(CameraSourceModel, 'C631').calibration_t1 is None

def test_batch_failure_rolls_back_all_updates(database):
    from apply_camera_calibration import apply_all_camera_calibrations, CalibrationUpdateError
    engine, path = database
    with Session(engine) as db:
        db.delete(db.get(CameraSourceModel, 'C8351'))
        db.commit()
    with pytest.raises(CalibrationUpdateError, match='expected one C8351'):
        apply_all_camera_calibrations(path, ROOT / 'pilot_cameras.json')
    with Session(engine) as db:
        assert db.get(CameraSourceModel, 'C631').calibration_t1 is None
