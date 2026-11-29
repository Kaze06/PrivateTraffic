# Windows live and uploaded-recording counting

This change is based on `origin/fix/windows-detection-frame-write` (`882a31b`) and belongs to `feat/live-and-replay-auto-counting`. It keeps the receipt-time live counter and direct JPEG/JSON writes used on Windows.

## Start the local application

Use Python 3.10+ with the root requirements installed and accessible RF-DETR Nano weights. From the repository root, run one Uvicorn worker:

```powershell
python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000 --workers 1
```

Open http://127.0.0.1:8000. The frontend and API must come from the same server. Optional `DATABASE_PATH` and `UPLOAD_DIR` environment variables select persistent local test storage. Keep this server process running during detection.

The supported runtime has one active camera and one managed detector. Use one operating browser page during testing; another page can change the shared focus or stop the detector. This change does not add independent simultaneous-camera processing.

## Live-source test

1. Select a configured live camera. C631 is searchable with `Johnson`; C8351 is searchable with `Chicago`.
2. If the selected camera says `Replay / Not Live`, restore its live source first or select another live camera. Purge removes all configured uploaded replay copies, so retain originals before using it.
3. Check that Raw video plays, then click Detection view.
4. Wait for model loading and detection frames. Count/flow should update about every five seconds; the initial partial window is normalized to vehicles per minute. After a minute, the live window is a trailing 60 seconds.
5. Check `timestamp_basis=system_received`, a current measurement time, and `is_replay=false` in the camera status API. This time is frame receipt time; source delivery delay is unknown.
6. An enabled page-session rule establishes its first baseline, fires on a below-to-at/above crossing, suppresses sustained high flow, and re-arms below the threshold. Keep the page connected.
7. Switching to Raw video stops the managed worker. An uncalibrated camera can have valid counts while its road level is Unavailable.

## Upload and automatic replay-count test

1. Expand Manage Backup Videos & Replays.
2. Enter the target camera code, select a playable MP4 and enter the original recording start in the computer's local timezone. The time input supports seconds. For the known C8351 normal sample, `2026-11-15T04:06:26-06:00` is Beijing time `2026-11-15 18:06:26`, or `2026-11-15T10:06:26Z`.
3. Click Upload & Set as Replay Mode once. The old managed worker stops before the source changes, the uploaded camera is selected, and Detection view starts automatically.
4. Check the purple replay label, visible recording time and absence of LIVE. New-run metrics remain empty until this recording has produced its own valid window.
5. Wait until a full **60 seconds of source video** has been processed. A file lasting exactly 60 seconds may end before the boundary frame is decoded; use a recording longer than 60 seconds. CPU analysis can take several wall-clock minutes per source minute. Detection frames appearing alone do not mean a full window is complete.
6. Check Count and Flow after the first completed window. Source-time flow equals its 60-second count. The measurement time must be anchored to the recording, with `timestamp_basis=source_observation`, `is_replay=true`, and `source_status=replay_not_live`.
7. Let a short recording finish. The process reports completed, the last full-window count stays visible, and an incomplete final tail produces no additional valid minute. A clip shorter than a full window has no valid count and shows the insufficient-window reason.
8. Upload another recording of the same camera, including one with an earlier original time. Previous counts must disappear from the current card; the new run must accept its own increasing timestamps. Old history remains stored. Within one run, duplicate/out-of-order reports still return 409.
9. Switch to Raw video to play the uploaded recording again. Re-entering Detection view starts a new analysis run if the previous process has stopped/completed.

## Restore live input

Use Purge All Backups & Reset to Live and confirm the application prompt. The managed worker stops before uploaded files are unlinked, original source URLs are restored, recording_time/replay_run_id are cleared, and a page reload selects a raw source. Check that the replay label disappears. Start Detection view again to resume live counting with system_received.

Camera status is available at `/api/cameras/camera%2F507269/status` for C8351 and history at `/api/history?camera_id=camera%2F507269`. Source labels in history distinguish replay and live observations. Replay does not advance the live last-valid timestamp or create live alerts.

## Runtime branch decision

`origin/feature/formal-runtime-and-detection-view` was compared with the base. Its overall diff removes the managed detector and receipt-time implementation. Its `tools/start.ps1` starts a separate unmanaged worker without `--receipt-time`, conflicting with dashboard-managed startup. Its setup/check/stop scripts are not required for this change, so none of those files or branch commits were imported. No reverse merge from `feature/rfdetr-core-pipeline-and-alerts` was performed.

## Automated checks

Run `python -B -m pytest -q` from the repository root. Coverage includes live/replay start validation, stopping the old process on upload and before purge, real MP4 decoding with missing position metadata, full replay API submission, EOF result retention, source switching at EOF, repeated-upload/restart isolation, retired generation rejection, malformed input termination and additive schema migration. Existing receipt-time, time-validity, Windows file-ownership and alert tests remain in the full suite.
