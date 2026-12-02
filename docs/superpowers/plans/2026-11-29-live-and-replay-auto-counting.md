# Live and replay automatic counting implementation plan

> **For agentic workers:** Use executing-plans and test-driven-development to implement this user-supplied specification inline.

**Goal:** Start detection automatically after a browser recording upload while preserving live receipt-time counting and Windows frame writes.

**Architecture:** Reuse the one managed detector process and the existing replay upload route. The worker selects ReceiptTimeWindow for live input and SourceWindow for replay input. Replay timestamps remain anchored to recording_time and never produce live alerts.

**Tech stack:** FastAPI, SQLAlchemy/SQLite, RF-DETR, OpenCV, native browser JavaScript, pytest.

**Spec:** The user's detailed requirements supplied on 2026-11-29, summarized below.

## Global constraints

- Base: origin/fix/windows-detection-frame-write, commit 882a31b9ba7fe0b69c794c89cedaddeedd1cb98a.
- Only new branch feat/live-and-replay-auto-counting may change. Preserve every existing branch; no merge from feature/rfdetr-core-pipeline-and-alerts.
- Preserve direct Windows JPEG/JSON writes and system_received live behavior.
- Replay uses source_observation plus recording_time; never label it LIVE or change the live last-valid timestamp.
- Retain all existing endpoint paths and one Uvicorn worker.
- Keep raw videos, databases, weights and test logs local.

## Review focus

- Upload replacement and purge must stop the old child before changing a source or deleting its file.
- A buffered replay must drain its final frames before EOF is handled.
- Normal replay completion must not erase the last full-window count or appear as a crashed live worker.
- Local MP4 position metadata must be finite and increasing; a known constant frame rate may supply missing positions.
- Browser upload must select the returned camera even if absent from the current cached list, and clear stale replay state after purge.

## Task 1: API lifecycle and replay clock

Files: backend/app/routers/detection.py, backend/app/routers/cameras.py, run_detector_worker.py, tests/test_detection_lifecycle.py, tests/test_data_validity.py.

Interfaces: preserve POST /api/detection/start, upload-replay and purge-replays; preserve detector_manager.start(camera_id, api_base_url).

- [x] Add route tests for live/replay success and missing time/URL failures; run and observe expected replay rejection.
- [x] Add old-process ownership tests around upload and file deletion; run and observe missing stop behavior.
- [x] Add real MP4 decoding and API submission checks with a deterministic detector, plus missing-position checks.
- [x] Apply minimal route and reader changes; rerun targeted tests.

## Task 2: Browser startup and completion

Files: frontend/js/app.js, frontend/index.html, backend/app/detector_manager.py, run_detector_worker.py, tests/test_detection_lifecycle.py and replay integration tests.

Interfaces: Detection view starts the managed worker for either source mode; exit code zero at completed replay is distinct from a worker failure.

- [x] Add EOF regression checks; keep final complete-window results and reject incomplete clips without fabricating a count.
- [x] Upload success selects Detection view and the returned camera, including a camera-list reload.
- [x] Purge reloads camera state and returns to the raw live source view only on success.
- [x] Verify the real browser upload flow and live flow on Windows with isolated data.

## Task 3: Validation and delivery

- [x] Run bare pytest across tests and python_code/tests and inspect warnings/failures.
- [x] Review the complete diff independently, preserve the Windows fix and clock isolation, address important findings.
- [x] Document manual reproduction, test evidence and the formal-runtime script decision.
- [x] Commit and push only feat/live-and-replay-auto-counting; compare all existing branch tips to the saved snapshot.

## Baseline and integration ruling

Baseline: 160 passed, 12 dependency deprecation warnings. The formal-runtime branch removes the managed worker and receipt-time code. Its start.ps1 also starts a separate old-style detector, which would conflict with dashboard-managed startup. Its setup/check/stop scripts are not needed for this scoped change, so no files or merge commits from that branch will be imported.

## Validation record

Windows browser upload automatically entered Detection view. Real RF-DETR produced count 37 / flow 37.0 at 2026-11-15T10:07:26.026Z with source_observation, replay_not_live and no live alert or live last-valid update. Restart isolated the new run while retaining history. Purge during active MP4 processing removed the configured copy, stopped the complete Windows child process tree, and restored the remote source. Subsequent live detection produced a full 60-second window (14 vehicles / 14.0 vpm) with system_received and a visible LIVE badge.

Review findings addressed: per-run isolation, terminal malformed replay failure, and a worker replacement under lock when the requested camera changes during replay EOF. The same active camera continues to reuse its worker.
