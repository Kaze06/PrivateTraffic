# First-release shared contract

This contract describes the current implementation. Task2 and Task3 are historical design references.

## Measurements and status
The RF-DETR worker counts distinct vehicle track IDs in each 60-second observation-time window. For configured live MnDOT feeds without authoritative capture timestamps, the worker uses frame receipt time as a local observation-time estimate; live freshness and traffic metrics are based on that clock and are labeled estimated. Replay uses the configured recording time plus media position. The Y4M bridge can submit line-crossing counts as replay; use matching counting rules when comparing results. The optional adaptive tracker is only exposed through the offline recording evaluator.
Existing POST /api/measurements payload names remain: camera_id, timestamp, vehicle_count, flow_per_minute, is_replay, source_status. Timestamp is required for valid measurements. For configured live MnDOT feeds, the worker submits local frame-receipt time as an explicitly estimated observation time; it must not be represented as camera capture time. New window_seconds defaults to 60 and validity defaults to valid; no_measurement_reason optional. Accept only finite, consistent count/flow/window data. First-release window is 60 seconds. Live observation timestamps must be timezone-aware, increasing, not future and <=60 seconds old. Estimated live observations use status `live_estimated`; freshness is based on the local observation clock. Invalid input cannot advance last valid time or fire an alert. A late/duplicate submission should be rejected rather than overwrite a valid result.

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

## Migration and historical data
Additive schema migration runs on startup and preserves existing rows. Existing sessionless rules remain readable but are not eligible for live page alerts. Existing measurements receive a 60-second window default; their historical validity has not been retrospectively established.

## Source-window continuity
A current live observation must still be at most 60 seconds old (the live MnDOT reader supplies local frame-receipt observation times). Alert continuity is a different check: consecutive valid source-window endpoints may be at most 65 seconds apart (60-second window plus the worker's maximum 5-second frame gap). Receipt-time jitter and monitor-generated stale state between contiguous windows do not erase the baseline. An invalid/replay report or larger source-time gap resets it. This tolerance does not relax the current-measurement freshness gate.

CLI replay registers recording_time and replay mode through POST /api/cameras/upload-replay before processing. Supply exactly one local video_file or HTTP(S) stream_url, with a timezone-aware recording_time. original_stream_url preserves the previous live source for purge restoration.

## Opt-in HLS source clock
Use --hls-pdt with --trust-hls-source-clock only after the provider confirms per-segment PDT means the first displayed video sample's UTC observation time. The segment-aware reader binds exact segment bytes and frame PTS to that anchor. Supported layout and source evidence are in SOURCE_TIMING.md. The custom --timestamp-adapter and replay entry points remain unchanged. HLS batch silence is detected after 35 seconds to accommodate supported segments up to 30 seconds; per-observation freshness remains <=60 seconds.
