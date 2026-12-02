# First-release shared contract

This contract describes the current implementation. Task2 and Task3 are historical design references.

## Measurements and status
The RF-DETR worker counts distinct vehicle track IDs in each 60-second source-time window. In `system_received` mode it first collects a three-second startup snapshot and excludes those track IDs until reset. Counting starts at the snapshot completion frame. After at least 30 seconds of counting, it publishes a rolling trailing-minute count every 5 seconds, normalizing the actual window (up to 60 seconds) to vehicles per minute. Frames continue to stream throughout snapshot and warm-up; the first result normally arrives about 33 seconds after the first processed frame. The Y4M bridge can submit line-crossing counts as replay; use matching counting rules when comparing results. Adaptive tracking is enabled in live receipt-time mode and is also available in the offline recording evaluator.
Existing POST /api/measurements payload names remain: camera_id, timestamp, vehicle_count, flow_per_minute, is_replay, source_status. `timestamp_basis` defaults to `source_observation`. Source-observation and replay measurements retain the 60-second window and flow equals count. Live measurements may use `system_received` when the worker is started with `--receipt-time`; this records the UTC time the worker reads each frame, uses windows up to 60 seconds, and sets flow to `vehicle_count * 60 / window_seconds`. Live timestamps must be timezone-aware, increasing, not future and <=60 seconds old. Invalid input cannot advance last valid time or fire an alert. A late/duplicate submission should be rejected rather than overwrite a valid result.

Detection view calls `POST /api/detection/start` with the selected live camera ID. The API checks detector packages before starting one `run_detector_worker.py --receipt-time` process; repeated starts for the same active camera reuse it. A request for another camera stops and replaces the child under the manager lock, so an EOF-bound replay cannot accept a switch and then abandon it. `GET /api/detection/status` reports idle, starting, running, waiting_for_frame, completed or failed, including the last worker error on failure. Switching to Raw video and API shutdown stop the process. The supported deployment uses one Uvicorn worker.

Detection view also accepts a configured replay with a nonempty stream URL and original recording_time. Browser upload success selects Detection view and starts the same managed process. The worker disables receipt-time mode for replay and uses SourceWindow with source_observation timestamps. Normal replay EOF drains buffered frames, preserves the last complete-window result, and exits; detection status then reports completed with exit_code=0. Clips shorter than one complete source minute yield no valid count. An unopenable or empty recording terminates with an explicit error. The worker checks pending focus/run changes at EOF before leaving, so a camera selected during completion is not abandoned.

Each replay upload and inactive/restarted detection run assigns camera.replay_run_id. MeasurementCreate and TrafficMeasurementModel carry the optional same field; CurrentStatusResponse exposes the active value. Status and replay duplicate rejection are scoped to this run, while historical rows remain intact. A supplied retired run ID is rejected with 409. Legacy clients that omit the field bind to the active run for compatibility and cannot provide retired-run protection; the managed worker always supplies the ID. The schema migration only adds nullable columns, leaving existing rows unchanged. Replay never updates camera.last_measurement_time and cannot trigger live alerts. Upload replacement and purge stop the managed worker before source mutation/file deletion to release Windows handles.

Camera fields: calibration_t1/t2 nullable, calibration_note nullable (a genuine evidence reference), recording_time nullable, permission_reference nullable. Classification requires valid recorded calibration; arbitrary GET t1/t2 overrides do not establish calibration. Existing GET query parameters can remain accepted but cannot bypass it. Status adds is_replay, recording_time, calibrated, no_measurement_reason. Replay mode is explicit, not inferred solely from filename; legacy uploads remain recognized. Frame freshness is based on usable observations, never writing an overlay file.

Measurement fields add window_seconds, validity, no_measurement_reason. Alert evaluator called from measurement route:
`evaluate_threshold_crossing(db, camera_id, flow_vpm, source_status, is_replay, *, measurement_id=None, measurement_time=None, validity='valid')`.
No event without a valid referenced fresh live measurement and an active page session.

## Alerts
Rules add session_id, last_seen_at and nullable was_above; events add measurement_id. Old rule clients may still create/read/delete rules without session_id, but sessionless rules cannot emit page-session live alerts (Task3 correction). Alert owner defines and documents session open/heartbeat/close transport, scopes all operations by session, and handles disconnect. Prefer explicit connection liveness over unload-only cleanup; document bounded network-loss detection. First baseline is persisted per rule rather than a camera-global in-memory flag. Existing rule/event endpoint paths stay.

Shared schema owner is coordinator. Children may request additional fields before editing shared files. Existing SQLite databases receive additive migration; never delete their data. Application does not certify source permission: pending evidence remains explicit.

## Acceptance
Normal error <=10%, peak <=15%, live freshness <=60s, visible alert <=30s. Real source/sample results are external acceptance dependencies; synthetic UI checks prove only software behavior. Replay recording time and mode are always visible. The first release requires only one active source.


## Local deployment
The page-session registry uses one API process. The supported startup runs one Uvicorn worker; multiple processes need shared session liveness before deployment. WebSocket heartbeat is every 5 seconds with a 20-second network-loss timeout. Clean disconnect removes eligibility immediately; a lost network can only be detected within that bound. The browser closes the socket when leaving the page. Restoring a connection requires enabling a new session rule.

## Migration and demo correction
Additive schema migration runs on startup and preserves existing rows. Existing sessionless rules remain readable but are not eligible for live page alerts. Existing measurements receive a 60-second window default; their historical validity has not been retrospectively established.
`seed_mock_data.py` now defaults to demo-history.db and writes only a separately labelled replay camera. `tools/demo_server.py` is a local synthetic scenario harness, uses demo-session.db, and is never the production launch command.

## Source-window continuity
A current live observation in either time basis must still be at most 60 seconds old. Source-observation alerts retain their 65-second endpoint continuity limit. Receipt-time measurements publish every 5 seconds; a valid report gap is checked against its measurement window plus the worker's 5-second publication interval. An invalid/replay report or a gap beyond that limit resets the alert baseline. Monitor-generated stale state between contiguous reports does not erase it.

CLI replay registers recording_time and replay mode through POST /api/cameras/upload-replay before processing. Supply exactly one local video_file or HTTP(S) stream_url, with a timezone-aware recording_time. original_stream_url preserves the previous live source for purge restoration.

## Opt-in HLS source clock
Use --hls-pdt with --trust-hls-source-clock only after the provider confirms per-segment PDT means the first displayed video sample's UTC observation time. The segment-aware reader binds exact segment bytes and frame PTS to that anchor. Supported layout and source evidence are in SOURCE_TIMING.md. The custom --timestamp-adapter and replay entry points remain unchanged. HLS batch silence is detected after 35 seconds to accommodate supported segments up to 30 seconds; per-observation freshness remains <=60 seconds.

## Pilot calibration defaults (2026-12-01)
C631, C825 and C1628 use provisional T1=33 and T2=142 vehicles/min, borrowed
from the C8351 scale, not from measurements on those three roads. Their config
notes record this limitation; replace these defaults after collecting labelled
60-second samples. C8351's existing thresholds and evidence note are unchanged.
Startup fills missing thresholds or blank notes on existing configured pilot
rows as a complete calibration tuple. Valid custom calibrations, non-pilot
rows, source URLs and historical measurements are preserved. Restart the API
from this branch to backfill an existing database; do not delete the database.

For an explicit replacement of all configured calibrations:
`python python_code/apply_camera_calibration.py --database PATH --pilot-config pilot_cameras.json --all`
This operation is atomic and overwrites selected custom thresholds deliberately.
The default invocation still applies C8351 only; `--camera-code` remains supported.
Startup backfill is the preferred option when custom thresholds must be retained.

Alert baseline correction: an unknown baseline (`was_above is None`), including after interrupted observations or a time-basis change, never fires. Only an explicit below-to-at/above transition fires. The demo branch retains replay alert eligibility; replay counting and source timestamps are unchanged.

## Live stability and measured threshold update (2026-12-01)
User-provided measured thresholds supersede the three provisional defaults:
C1628 28/170, C631 10/135, C825 15/146 vehicles/min. C8351 stays 33/142.
Raw calibration samples were not supplied with these values. Startup still
preserves valid custom calibrations; explicitly apply each selected camera with
`python python_code/apply_camera_calibration.py --database PATH --pilot-config pilot_cameras.json --camera-code CODE`
to replace an existing provisional calibration. This does not rewrite historical measurements.

Receipt-time OpenCV reads are paced at reported FPS clamped to 5-30 (15 when
unknown). No burst catch-up follows a read stall. Receipt-time capture samples
at 8 fps by default (`LIVE_SAMPLE_FPS`, positive and at most 30). Capture keeps
reading intervening source frames at source pace. Only eight sampled frames are
buffered; a full buffer replaces its oldest frame, and inference takes the newest
available sample after a stall. Slow inference reduces the processed sample rate
rather than stopping the worker. Samples older than 60 seconds are discarded.
Receipt timestamps still do not establish the source's original observation time.
Tracks require three hits before publishing a positive ID. Live receipt mode
uses box-size distance gates and bounded velocity prediction for matching.
Replay retains its source-time reader and 60-second counting window, while the
shared tracker also requires three hits. Recorded counts can therefore change.
The three-second snapshot gathers confirmed seed IDs; the following 30-second
warm-up caps the initial normalization multiplier at two. This is not a guarantee
against ID switches or a measured accuracy result.

Live queue saturation no longer sets a fatal failure or exits detection. Replay keeps its 180-frame FIFO, source-time pacing, EOF draining and 60-second windows; it does not use live sampling or newest-frame replacement. Sampling may miss brief vehicle appearances; counting accuracy still needs same-window comparison.


## Detection view I/O isolation (2026-12-01)
A dedicated control thread polls focus and selected camera together every 1.5
seconds. Inference reads cached state without HTTP; at replay EOF only, a fresh
control snapshot is requested before exiting or switching. A separate thread
owns its own HTTP session and sends measurements in FIFO order (16 pending
payloads maximum, 5-second request timeout). This preserves crossing order and
replay timestamps. Submission failures and queue overflow are logged, never
retried with a fabricated new timestamp. After lost delivery, an invalid barrier
is accepted before the next valid observation, resetting the alert baseline. Normal shutdown drains queued submissions with a timeout scaled to the pending
request count. Replay EOF reports failure if a submission failed or did not drain. Slow HTTP must not stall frames.
Receipt-time inference has no extra main-loop pacing penalty; capture sampling
and latest-frame selection govern its rate. Shared JPEG write freshness permits
8 seconds of jitter; live observation freshness still requires <=60 seconds.
WebSocket sends time out after 2 seconds. Canvas permits one bitmap decode at a
time with one latest pending blob; switched-camera bitmaps are closed without
painting. Reconnect begins at 300 ms and backs off to 3 seconds, resetting on a
successfully decoded frame.
